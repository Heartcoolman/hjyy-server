"""Server-only draft FSMs for the formal TW dungeon bosses.

Client evidence: Monster.rpc_skill_notify(skill_id) reads boss_skill_tips_info and
Avatar.rpc_boss_stage_changed(boss_no, is_pre, stage_no) reads
boss_stage_change_tips_info. Skills, hit geometry, multipliers, buffs and magic
fields come from the TW 63.1.1.79 tables. Animation offsets come from
the matching skill_cues row. The archive ships no server FSM script, so
rotation and target choice remain a server draft.
"""
from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import cache
from types import SimpleNamespace
import math

from . import dungeon_cues
from .battle_range import in_area
from .combat import finish
from .movement import MoveError, movement_delivery
from .tables import positive
from .tw_contracts import sync_event
from .tw_data import TwData, generation_index


# SERVER_DRAFT_POLICY: the archive names the FSM but does not ship the
# server's HP bands, rotation order, or repeat intervals. Keep timing here,
# independent of membership and of the skill -> field graph.
SERVER_DRAFT_POLICY = dict(bands={2: (.50,), 3: (.70, .35)}, mechanic_cooldown=12.,
                           persistent_field=30., rescue=45.)


@dataclass(frozen=True, slots=True)
class BossCatalog:
    plans: dict
    skills: frozenset
    fields: dict
    damage_fields: dict
    cooldowns: dict
    chained: frozenset


@cache
def _default_tables():
    # Compatibility for offline diagnostics without a World. Gameplay
    # always supplies its own table generation.
    return TwData.load()


def __getattr__(name):
    if name in ('SERVER_DRAFT_FSM_SCHEDULE', 'SKILL_MAGIC_FIELDS'):
        catalog = boss_catalog(_default_tables())
        if name == 'SKILL_MAGIC_FIELDS':
            return catalog.fields
        # Historical diagnostics also enumerate the original save format.
        # This view has no role in skill eligibility or rotation.
        from .dungeon import _MONSTER_KEYED_SAVES
        roster = {n for scene in _MONSTER_KEYED_SAVES
                  for n in _default_tables().get('fuben_rewards', scene)['boss_no']}
        return dict(SERVER_DRAFT_POLICY, bosses={n: catalog.plans[n] for n in roster})
    raise AttributeError(name)


def _field_links(tw, triggers, linked, *, unanimated):
    """Prefer the explicit MAGIC, then a creator's typed children. Never
    reverse-attach a field to an ordinary attack solely by use_skill_num.
    """
    rows = tw.rows['magic_fields']
    candidates = {f['no']: f for f in linked}
    direct = []
    for trigger in triggers:
        root = rows.get(f'{trigger}_1')
        if not root:
            continue
        if trigger in candidates:
            direct.append(trigger)
        elif root.get('cs_no') and root.get('cs_num'):
            children = [candidates.get(n) for n in root['cs_no']]
            if all(child and _timers(child)[0] and child.get('movement') == 1 for child in children):
                direct.append(trigger)
    # Numbered segments are distinct damage rows of a visual-only parent.
    # The second supported chain is an attached periodic field then burst.
    segments = [f for f in linked if f.get('name', '').endswith('段')
                and f['name'][-2:-1].isdecimal() and _timers(f)[0]]
    if triggers and segments:
        segments.sort(key=lambda f: int(f['name'][-2]))
        return tuple(f['no'] for f in segments), True
    if direct:
        # Keep linked ground pulses and difficulty variants discoverable.
        # _spawn_fields narrows a cast to the exact trigger in its clip.
        if any(candidates.get(n, {}).get('monster_no_list') for n in direct):
            direct.extend(f['no'] for f in linked if _timers(f)[0] and _area(f))
        return tuple(dict.fromkeys(direct)), False
    if not triggers and not unanimated:
        return (), False
    # A projectile may create another field on expiry. Its child is not
    # independently cast at t=0. Likewise CF launchers are driven by the
    # creator's target list, not replayed as extra ground pulses.
    children = {n for f in linked for n in f.get('cs_no', ())}
    timed = [f for f in linked if f['no'] not in children and _timers(f)[0]
             and (_area(f) or f.get('movement') == 6)]
    chained = (len(timed) > 1 and all(f.get('movement') == 2 and f.get('lifetime')
                                      and f.get('js_type') == 1 for f in timed))
    if not triggers and not chained and (len(timed) != 1 or not timed[0].get('delay_settlement')):
        return (), False
    # Only a creator's own children may replace it. Ignore unrelated
    # fields sharing a skill number (e.g. later affixes and bone piles).
    child_ids = {child for n in triggers for child in rows.get(f'{n}_1', {}).get('cs_no', ())}
    attached = [f for f in timed if f['no'] in child_ids]
    if attached:
        timed = attached
    ground = [f for f in timed if f.get('movement') != 6]
    return tuple(f['no'] for f in ground or timed
                 if f.get('movement') != 6 or f.get('buffs') or f.get('field_magic')), chained


def _damage_fields(tw, action):
    """Only fields reachable from an authored cue or supported fallback
    may supply a high multiplier. Trace creators and launchers separately
    from the actual cast list so their children cannot fire a second time.
    """
    pending = list(dict.fromkeys((*action['fields'], *action['triggers'])))
    visited, linked = set(), []
    while pending:
        number = pending.pop(0)
        if number in visited:
            continue
        visited.add(number)
        row = tw.rows['magic_fields'].get(f'{number}_1')
        if not row:
            continue
        if row.get('use_skill_num') == action['number']:
            linked.append(number)
        pending.extend(row.get('cs_no', ()))
        if row.get('cf_create_type') == 1:
            pending.extend(row.get('cf_create_no', ()))
        if row.get('field_magic'):
            pending.append(row['field_magic'])
        for buff in row.get('buffs', ()):
            entry = tw.rows['buffs'].get(f"{buff.get('no')}_{buff.get('level', 1)}", {})
            pending.extend(n for n, _ in entry.get('add_magic_ids', ()))
    return tuple(linked)


def _action(tw, boss, row, models, linked, points, buff_hits):
    """Resolve all normal-attack variants on the actual stage models.
    A hit cue is evidence only when its key belongs to this level-one skill.
    """
    number = row['id']
    variants = range(row.get('normal_attack_flag') or 1)
    clips = {stage: tuple(c for variant in variants
                          if (c := dungeon_cues.timeline(number, model, variant)))
             for stage, model in enumerate(models) if model}
    available = [stage for stage, actions in clips.items() if actions]
    events = [e for actions in clips.values() for clip in actions for e in clip['events']]
    triggers = tuple(dict.fromkeys(int(data) for _, kind, data in events
                                   if kind == dungeon_cues.MAGIC and data.isdecimal()))
    if not triggers and row.get('magic_start_times'):
        triggers = row.get('magic_ids', ())
    hits = {data.partition(':')[0] for _, kind, data in events if kind == dungeon_cues.HIT}
    bound = [p for p in points if str(p['hit_point']) in hits]
    indirect = any(p['hit_point'] in buff_hits for p in points)
    fields, chained = _field_links(tw, triggers, linked, unanimated=not events)
    if not available and not (fields or indirect):
        return
    name = row.get('name', '')
    tip = tw.rows['boss_skill_tips_info'].get(number, {}).get('solution_hint', '')
    # Exclude alternate difficulty, negative healing, failure/party-wipe
    # branches and actions requiring unimplemented shared damage/targets.
    if ('绝境' in row.get('bianjiqi_name', '') or '失败' in name or '团灭' in tip
            or '全体必杀' in tip or '分摊' in tip and not any(p.get('attack_range') == 2 for p in points)
            or any((p.get('damage_pct') or 0) < 0 for p in points)
            or row.get('target_party') == (5,) or name.startswith('远程普攻')):
        return
    transition = 0
    if '转P' in name and name[-1:].isdecimal():
        transition = int(name[-1])
    elif name == '转阶段' and not tw.get('monsters', boss).get('skill_list'):
        transition = 2
    elif tip.startswith('进入阶段'):
        transition = 3 if '三' in tip else 2
    elif not events and not fields and len(set(models)) > 1 and not points and not triggers:
        transition = 2  # model-only transition before the alternate clip set
    if not transition:
        valid = any(p.get('damage_pct') or p.get('buffs') or
                    p.get('csw_type') == 1 and p.get('csw_no') in tw.rows['monsters']
                    and (number in tw.rows['boss_skill_tips_info'] or len(bound) > 1) for p in bound)
        # End-only clips can be announced, but an unbound hit must never
        # be synthesized. The runtime still requires its exact HIT event.
        announced = (number in tw.rows['boss_skill_tips_info']
                     and any(p.get('damage_pct') for p in points))
        if not (valid or fields or indirect or triggers and points or announced):
            return
        if name == '结算' or '·内' in name or '·外' in name:
            return  # conditional follow-ups are not independently cast
        if row.get('target_party') == (4,) and all(
                not p.get('csw_no') and not any(b.get('target') == 1 for b in p.get('buffs', ()))
                for p in bound):
            return
        if triggers and not points and len(fields) > 1 and not chained and all(
                tw.get('magic_fields', f'{i}_1').get('cf_create_type') for i in triggers):
            return  # compound positional controller without server geometry
    stage = 0 if not available or 0 in available else min(available)
    # An unanimated warning has no independent repeat cue. Its parent
    # phase owns activation; the field owns all subsequent pulses.
    external = (not available and not points and not triggers and fields
                and all(tw.get('magic_fields', f'{n}_1').get('delay_settlement') for n in fields))
    return dict(number=number, name=name, fields=fields, chained=chained, transition=transition,
                stage=stage, points=points, triggers=triggers, tip=tip, external=bool(external))


def _variants(tw, actions, monster):
    """Preserve authored combos. In a prototype shared by difficulties,
    prefer the first equivalent cast over later alternate payloads.
    """
    def signature(group):
        return tuple((p.get('damage_pct'), p.get('buffs')) for p in group['points'])

    def payload(group):
        return {b.get('no') for p in group['points'] for b in p.get('buffs', ())}

    seen = {}
    specific = {a['name'].partition('（')[0] for a in actions if a['name'].endswith('（侠士）')}
    for action in actions:
        name = action['name']
        if name in specific:
            continue
        points = action['points']
        if name in seen and '普攻' not in name:
            previous = seen[name]
            if monster.get('skill_list'):
                if (previous['tip'] or action['tip'] or not points or
                        signature(action) != signature(previous)):
                    continue
            elif action['stage'] == previous['stage']:
                if action['triggers'] and action['triggers'] == previous['triggers']:
                    continue
                if tw.get('skill', f"{action['number']}_1").get('skill_segment'):
                    if bool(action['fields']) == bool(previous['fields']) and (
                            not points or payload(action) != payload(previous)):
                        continue
        seen[name] = action
        yield action


def _rotation(tw, actions, hints):
    """SERVER_DRAFT_POLICY: a base melee action and evenly distributed
    mechanics, overridden by actual stage-only clips and Pn tip text.
    """
    basic, mechanics, transitions = [], [], {}
    for action in actions:
        no, name, points = action['number'], action['name'], action['points']
        if action['transition']:
            transitions[action['transition']] = no
        elif (points and (points[0].get('length') or points[0].get('radius'))
              and (not basic or name == tw.get('skill', f'{basic[0]}_1')['name']
                   and ('普攻' in name and (not mechanics or name == '普攻'))
                   or name.startswith('P') and '阶段普攻' in name)):
            basic.append(no)
        else:
            mechanics.append(action)
    if not basic:
        return
    # Prefer explicit phase transitions, then the names of phase-specific
    # attacks and stage tips. Without those, reserve the last band for
    # an extended rotation. A second ordinary attack starts a new phase.
    phases = {i for i in (2, 3) if i in transitions or hints.get(f'P{i}_pro_hintA')
              or any(f'P{i}' in a['name'] for a in actions)}
    count = max(phases) if phases else (3 if len(mechanics) >= 6 and not any(
        '普攻' in a['name'] for a in mechanics) else 2)
    groups = [[] for _ in range(count)]
    unlocks = {i: text for i in range(2, count + 1)
               if '新增技能' in (text := hints.get(f'P{i}_pro_hintB', ''))}
    # A later variant can share an earlier skill's warning. In a long
    # rotation show warned variants before the unannounced area pulses.
    if count == 3 and not phases and not unlocks:
        mechanics.sort(key=lambda a: a['number'] not in tw.rows['boss_skill_tips_info'])
    enhanced = {a['name'].removesuffix('（强化）') for a in mechanics if a['name'].endswith('（强化）')}
    paired = [a for a in mechanics if a['name'].removesuffix('（强化）') in enhanced]
    if paired:
        mechanics = [a for a in mechanics if a not in paired]
        groups[-1].extend(a['number'] for a in paired)
    for index, action in enumerate(mechanics):
        no, name = action['number'], action['name']
        stage = action['stage'] or math.ceil((index + 1) * count / len(mechanics))
        if unlocks:
            explicit = next((i for i, text in unlocks.items() if name in text), None)
            if count == 3:
                stage = explicit or 1
            elif explicit:
                stage = explicit
                transitions[stage] = no
        if 'P3' in name:
            stage = 3
        groups[min(stage, count) - 1].append(no)
    plan = dict(basic=tuple(basic), thresholds=SERVER_DRAFT_POLICY['bands'][count],
                unlock=tuple(map(tuple, groups)), transition=transitions)
    if external := tuple(a['number'] for a in actions if a['external']):
        plan['phase_actions'] = external
    return plan


def _cooldown(tw, action):
    """SERVER_DRAFT_POLICY. Distinguish a long caster hazard from a
    target's ground patch. A launcher's flight budget is not its cooldown.
    """
    if any(p.get('csw_type') == 1 and p.get('buffs') and not p.get('damage_pct')
           for p in action['points']):
        return SERVER_DRAFT_POLICY['rescue']
    duration = SERVER_DRAFT_POLICY['persistent_field']
    for no in action['fields']:
        row = tw.get('magic_fields', f'{no}_1')
        if (row.get('movement') == 1 and row.get('center') == 1
                and row.get('lifetime', 0) >= duration):
            return duration
        if row.get('cs_start_time') == -1 and row.get('cs_no'):
            return duration
        if row.get('movement') == 6:
            for spec in row.get('buffs', ()):
                buff = tw.rows['buffs'].get(f"{spec['no']}_{spec.get('level', 1)}", {})
                if any(delay < 0 for _, delay in buff.get('add_magic_ids', ())):
                    return duration
    return SERVER_DRAFT_POLICY['mechanic_cooldown']


def _build_catalog(tw):
    from . import dungeon, dungeon_flow
    rows = tw.rows
    roster = set()
    for scene in dungeon.formal_scenes(tw):
        bosses = tw.get('fuben_rewards', scene)['boss_no']
        roster.update(bosses)
        flow = SimpleNamespace(monsters=rows[f'spaces.s{scene}.monster'],
                               events=rows[f'spaces.s{scene}.event'], boss_numbers=bosses)
        for serial, placement in flow.monsters.items():
            if placement['monster_no'] not in roster and dungeon_flow.boss_encounter(flow, serial):
                roster.add(placement['monster_no'])
    fields_by_skill = defaultdict(list)
    for row in rows['magic_fields'].values():
        if row.get('level') == 1 and row.get('use_skill_num'):
            fields_by_skill[row['use_skill_num']].append(row)
    buff_hits = {hit[0] for row in rows['buffs'].values() if row.get('hit_start_times')
                 for hit in row.get('add_hit_ids', ()) if isinstance(hit, tuple) and hit}
    # Alternate difficulties can share an FSM prototype but omit its banners.
    hints = {tw.get('monsters', n)['prototype_id']: row for n in sorted(roster)
             if (row := rows['boss_stage_change_tips_info'].get(n))}
    plans, skills, fields, damage_fields, chained = {}, set(), {}, {}, set()
    cooldowns = {}
    for boss in sorted(roster):
        monster = tw.get('monsters', boss)
        proto = monster['prototype_id']
        model = tw.get('monsters_show', boss)['model_id']
        stages = rows['boss_stage'].get(boss, {}).get('stages', ())
        models = (model, *(stage[0] for stage in stages))
        actions = []
        for number in tw.get('proto_monsters', proto).get('posi_skill', ()):
            row = rows['skill'].get(f'{number}_1')
            if not row or row.get('id') != number:
                continue
            action = _action(tw, boss, row, models, fields_by_skill[number],
                             skill_points(tw, number), buff_hits)
            if action:
                actions.append(action)
        actions = list(_variants(tw, actions, monster))
        plan = _rotation(tw, actions, hints.get(proto, {}))
        if not plan:
            continue
        plans[boss] = plan
        for action in actions:
            number = action['number']
            skills.add(number)
            cooldowns[number] = _cooldown(tw, action)
            if action['fields']:
                fields[number] = action['fields']
                damage_fields[number] = _damage_fields(tw, action)
            if action['chained']:
                chained.add(number)
    return BossCatalog(plans, frozenset(skills), fields, damage_fields, cooldowns, frozenset(chained))


def boss_catalog(tw):
    return generation_index(tw, 'boss_ai', 'catalog', lambda: _build_catalog(tw))


@dataclass(slots=True)
class BossAnimation:
    """One server-owned cast. Read long looping animations incrementally."""
    skill: object
    start: float
    until: float
    target: bytes
    origin: tuple
    yaw: float
    events: tuple
    cursor: int = 0


@dataclass(slots=True)
class PendingBossHit:
    due: float
    skill_id: int
    point: object            # hit_points row, or the damage cue of a magic field
    area: object             # in_area geometry; None means only `target`
    origin: tuple
    yaw: float
    target: bytes = b''
    locked_in: bool = False  # already inside the area while its lock was busy
    index: int = 0           # victim order then, for buffs capped by target_num
    victim: tuple | None = None  # actor generation and subscription, not just a stable wire PID


@dataclass(slots=True)
class BossField:
    skill_id: int
    row: object
    start: float
    timers: tuple
    lifetime: float
    center: tuple | None     # None: taken from the target when the field starts
    yaw: float
    target: bytes = b''
    follow: str = ''         # '', 'caster', 'target', or 'launcher'
    index: int = 0
    seq_id: int = 0
    distance: float = 0.0


@dataclass(slots=True)
class BossState:
    stage: int = 1
    announced: int = 1
    skill_cds: dict = field(default_factory=dict)
    phase_casts: dict = field(default_factory=dict)
    rotation_idx: int = 0
    basic_idx: int = 0
    queued: list = field(default_factory=list)
    active_fields: list = field(default_factory=list)
    field_sequence: int = 0
    mechanics: dict = field(default_factory=dict)
    pending_hits: list = field(default_factory=list)
    animation: BossAnimation | None = None
    variants: dict = field(default_factory=dict)
    retire_after: float | None = None
    epoch: int = 0

    def reset(self):
        self.stage = self.announced = 1
        self.rotation_idx = self.basic_idx = 0
        self.skill_cds.clear()
        self.phase_casts.clear()
        self.queued.clear()
        self.active_fields.clear()
        self.mechanics.clear()
        self.pending_hits.clear()
        self.animation = None
        self.variants.clear()
        self.retire_after = None
        self.epoch += 1


def _plan(boss_no, tw=None):
    return boss_catalog(tw or _default_tables()).plans.get(boss_no)


def _state(body):
    if body.boss_state is None:
        body.boss_state = BossState()
    return body.boss_state


def reset(body):
    state = getattr(body, 'boss_state', None)
    if state is not None:
        state.reset()


def skill_points(tw, skill_id):
    """All cues of the skill. Some skill rows list a stale hitpoint tuple."""
    def build():
        points = defaultdict(list)
        for key, row in tw.rows['hit_points'].items():
            no = row.get('skill_id')
            if key == f"{no}_1_{row.get('hit_point')}":
                points[no].append(row)
        for group in points.values():
            group.sort(key=lambda row: row['hit_point'])
        return points

    return generation_index(tw, 'boss_ai', 'points', build).get(skill_id, ())


def engage_attack(tw, boss_no):
    """Approach to basic-attack reach, not to the first (possibly 40 m) skill."""
    if tw.get('monsters', boss_no).get('base_type') not in ('boss', 'BOSS'):
        return
    plan = _plan(boss_no, tw)
    if plan is None:
        return None
    skill_id = plan['basic'][0]
    row, point = tw.get('skill', f'{skill_id}_1'), skill_points(tw, skill_id)[0]
    offset = point['offset'][-1] if point.get('offset') else 0
    reach = (point.get('radius') or point.get('length')) + offset
    return row, point, reach, row['common_cd']


def in_boss_area(tw, spaceno, boss_no, xyz):
    """XZ ray casting against spaces.s{spaceno}.bossArea airwall_position_list."""
    x, z = xyz[0], xyz[2]
    for row in tw.rows.get(f'spaces.s{spaceno}.bossArea', {}).values():
        if row.get('related_boss_no') != boss_no:
            continue
        corners = [(p[0], p[2]) for p in row['airwall_position_list']]
        inside = False
        for (ax, az), (bx, bz) in zip(corners, corners[1:] + corners[:1]):
            if (az > z) != (bz > z) and x < ax + (z - az) * (bx - ax) / (bz - az):
                inside = not inside
        return inside
    return False


def update_stage(mob, tw=None):
    body, plan = mob.body, _plan(mob.template, tw)
    state = _state(body)
    hp, hp_max = body.attrs['HP'], body.attrs['HP_MAX']
    stage = 1 + sum(hp <= hp_max * limit for limit in plan['thresholds'])
    if hp > 0 and stage > state.stage:
        state.stage = stage
        transition = plan.get('transition', {}).get(stage)
        state.queued = [transition] if transition else []
    return state


def stage_announcement(tw, mob):
    """Return a newly reached stage once, only for bosses with client tip rows."""
    if _plan(mob.template, tw) is None:
        return None
    state = update_stage(mob, tw)
    if state.stage <= state.announced:
        return None
    state.announced = state.stage
    if mob.template in tw.rows['boss_stage_change_tips_info']:
        return state.stage


def choose_skill(tw, mob, now):
    """Queued transition, then a ready unlocked mechanic, then the basic attack."""
    plan, state = _plan(mob.template, tw), _state(mob.body)
    if state.queued:
        return state.queued.pop(0)
    pool = [no for group in plan['unlock'][:state.stage] for no in group
            if f'{no}_1' in tw.rows['skill']]
    # instance_guide[2126].all_boss_id -> instance_guide_gonglue[212605]:
    # three reveals end the hidden phase. Only its unanimated warnings
    # lack a normal cast clip. SERVER_DRAFT_POLICY: one sequence per
    # existing phase, pending the server FSM's actual regroup signal.
    # The entrance trap is not a combat trigger. Keep normal skill CDs,
    # field lifetime, number of victims and every delayed pulse intact.
    external = plan.get('phase_actions', ())
    for step in range(len(pool)):
        index = (state.rotation_idx + step) % len(pool)
        skill_id = pool[index]
        if skill_id in external and state.phase_casts.get(skill_id) == state.stage:
            continue
        if state.skill_cds.get(skill_id, 0) <= now:
            state.rotation_idx = index + 1
            if skill_id in external:
                state.phase_casts[skill_id] = state.stage
            state.skill_cds[skill_id] = now + boss_catalog(tw).cooldowns[skill_id]
            return skill_id
    skill_id = plan['basic'][state.basic_idx % len(plan['basic'])]
    state.basic_idx += 1
    return skill_id


def _offset_center(row, base, yaw):
    x, y, z = base
    right, up, forward = row.get('magic_offset') or (0.0, 0.0, 0.0)
    # MagicField:870–881,939–968. Ground anchors are projected on world
    # axes unless the caller explicitly requests a yaw-relative offset.
    if row.get('center') in (5, 6) and row.get('client_offset_yaw') != 1:
        yaw = 0.0
    c, s = math.cos(yaw), math.sin(yaw)
    return (x + right * c + forward * s, y + up, z + forward * c - right * s)


def _timers(row):
    """Pulse times as for player fields, shifted by delay_settlement."""
    cues = row.get('interval_list') or ()
    lifetime = row.get('lifetime') or max(cues, default=0)
    delay, kind = row.get('delay_settlement') or 0.0, row.get('js_type')
    if lifetime <= 0:
        return (), 0
    if kind == 1:
        step = row.get('interval') or lifetime
        times = tuple(delay + i * step for i in range(math.ceil((lifetime - delay) / step)))
    elif kind == 2:
        times = (delay + 0.2,)
    elif kind == 3:
        times = tuple(t for t in cues if t <= lifetime)
    else:
        times = ()
    return times, lifetime


def _area(row):
    height = row.get('height') or (10.0, -10.0)
    if row.get('width') and row.get('length'):
        return dict(area_type=3, width=row['width'], length=row['length'], height=height)
    if not row.get('radius'):
        return None
    if row.get('angle'):
        return dict(area_type=4, radius=row['radius'], angle=row['angle'], height=height)
    return dict(area_type=2, radius=row['radius'], height=height)


def _add_field(tw, state, skill_id, row, start, mob, target=b'', center=None):
    timers, lifetime = _timers(row)
    launcher = (row.get('magic_type') == 9 and row.get('movement') == 6
                and row.get('field_speed_param') and target)
    # An area-less row can only strike the target its creator attached it to.
    if not launcher and (not timers or (_area(row) is None and not target)):
        return
    body, follow = mob.body, ''
    if launcher:
        # This is a moving carrier. Its child and direct hit are forbidden
        # until arrival, even if a generic tick is listed at t=0.
        timers = ()
        lifetime = min(row['lifetime'], row.get('field_duration') or row['lifetime'])
        follow = 'launcher'
        center = _offset_center(row, body.position, body.yaw)
    elif target:
        if row.get('movement') in (2, 14):
            follow = 'target'
    else:
        center = center or _offset_center(row, body.position, body.yaw)
        if row.get('movement') in (3, 4):
            follow = 'caster'
    state.field_sequence += 1
    state.active_fields.append(BossField(
        skill_id, row, start, timers, lifetime, center, body.yaw, target, follow,
        seq_id=state.field_sequence))
    if row.get('cs_start_time') == -1.0:
        # Draft: the flight leaves its ground fire at the far end of its box.
        x, y, z = center
        end = (x + math.sin(body.yaw) * row['length'], y,
               z + math.cos(body.yaw) * row['length'])
        for number in row['cs_no']:
            _add_field(tw, state, skill_id, tw.get('magic_fields', f'{number}_1'),
                       start + lifetime, mob, center=end)


def _belongs(tw, skill_id, row):
    """Require a declared child of this spell, including non-damaging carriers."""
    if row.get('use_skill_num') == skill_id:
        return True
    child = row.get('field_magic')
    return (row.get('magic_type') == 9 and row.get('movement') == 6
            and not row.get('use_skill_num') and child
            and tw.rows['magic_fields'].get(f'{child}_1', {}).get('use_skill_num') == skill_id)


def _spawn_fields(tw, state, skill, mob, now, aggro, victims, *, trigger):
    skill_id, offset = skill['id'], 0.0
    body = mob.body
    pid = aggro.session.entity.wire_id
    numbers = boss_catalog(tw).fields.get(skill_id, ())
    entry = tw.rows['magic_fields'].get(f'{trigger}_1')
    if not entry:
        return
    if entry.get('cf_create_type') == 2:
        from . import dungeon_mechanics
        dungeon_mechanics.spawn(tw, state, skill, mob, now, aggro, victims, entry)
        return
    # A cue can be an actual field, a projectile or a parent creator.
    # Do not trigger every variant on each of several individual cues.
    if trigger in numbers or entry.get('use_skill_num') == skill_id:
        numbers = (trigger,)
    elif entry.get('cf_create_type') == 1:
        # The client has cs_type logic but no cf_create_pos_param resolver.
        # Server selection policy: distinct present targets, threat first,
        # up to the table limit. Preserve the ordered children and delays.
        children = entry.get('cf_create_no', ())
        chain = [tw.rows['magic_fields'].get(f'{n}_1', {}) for n in children]
        if chain and all(_belongs(tw, skill_id, row) for row in chain):
            nearby = sorted((p for p in victims if math.dist(body.position, p.actor.body.position)
                             <= entry['radius']), key=lambda p: p is not aggro)
            for row, delay, player in zip(chain, entry['cf_create_time'], nearby):
                _add_field(tw, state, skill_id, row, now + delay, mob, player.session.entity.wire_id)
            return
    for number in numbers:
        row = tw.get('magic_fields', f'{number}_1')
        if row.get('cs_no') and not row.get('use_skill_num'):
            # Draft: a creator gives each nearby member at most one copy.
            count = row.get('cs_num')
            if not positive(count):
                continue
            reach = row.get('radius')
            near = [p for p in sorted(victims, key=lambda p: p is not aggro)
                    if not reach or math.dist(p.actor.body.position, body.position) <= reach]
            for child, player in zip(row['cs_no'][:count], near):
                _add_field(tw, state, skill_id, tw.get('magic_fields', f'{child}_1'),
                           now, mob, player.session.entity.wire_id)
        elif row.get('movement') == 6 and row.get('magic_type') == 9:
            _add_field(tw, state, skill_id, row, now, mob, pid)
        elif row.get('movement') == 6:
            # Draft: flight is not simulated; the debuff lands on the aggro target.
            buff_rows = row.get('buffs') or ()
            cue = dict(skill_id=skill_id, field=row, sid=row['id'], damage_pct=0,
                       buffs=buff_rows)
            state.pending_hits.append(PendingBossHit(
                now, skill_id, cue, None, body.position, body.yaw, pid))
            for entry in buff_rows:
                buff = tw.get('buffs', f"{entry['no']}_{entry.get('level', 1)}")
                for child, at in buff.get('add_magic_ids') or ():
                    ground = tw.get('magic_fields', f'{child}_1')
                    if ground.get('use_skill_num') == skill_id:
                        _add_field(tw, state, skill_id, ground,
                                   now + (entry['duration'] if at < 0 else at), mob, pid)
        else:
            attached = pid if row.get('center') in (2, 5) else b''
            _add_field(tw, state, skill_id, row, now + offset, mob, attached)
        if skill_id in boss_catalog(tw).chained:
            offset += row.get('lifetime') or 0


def _watching(world, inst, mob, player):
    """A stale parent-scene subscription cannot follow a player into a room."""
    member = player.view.members.get(mob.guid)
    pid = player.session.entity.wire_id
    owners = inst.flow.room_owners if inst.flow is not None else {}
    return (member is not None and member.actor is mob and owners.get(mob.guid, pid) == pid
            and player.session.state == 'IN_GAME' and not player.pending
            and player.actor.body.spaceno == mob.body.point.scene
            and world.dungeons.instance_for_player(player) is inst)


def _members(world, inst, mob):
    result = []
    for pid in list(inst.members):
        if pid in inst.departed:
            continue
        player = world.dungeons._online_player(inst, pid)
        if player is not None and _watching(world, inst, mob, player):
            result.append(player)
    return result


def _victims(world, inst, mob, hit):
    alive = [p for p in _members(world, inst, mob) if not p.combat.dead]
    # target_checker:84–88. A locked retry stores the previously resolved
    # victim in hit.target, not the original anchor of the field.
    if not hit.locked_in and hit.point.get('field', {}).get('magic_target_ptdmg') == 1:
        alive = [p for p in alive if p.session.entity.wire_id != hit.target]
    if hit.locked_in or hit.area is None:
        return [p for p in alive if p.session.entity.wire_id == hit.target
                and (not hit.victim or hit.victim == (p.actor.guid, p.view.epoch))]
    # SkillHelper.do_hit:593–610 restricts a single-target cue to the
    # selected entity. It never spills over to another member in the fan.
    if hit.point.get('attack_range') == 1:
        alive = [p for p in alive if p.session.entity.wire_id == hit.target]
    return [p for p in alive if in_area(world.tw, hit.origin, hit.yaw, hit.area, p.actor)]


async def resolve(world, inst, mob, now, holder=None):
    """A locked strike queues its other victims for the unlocked dungeon tick."""
    from . import combat, dungeon_mechanics
    from .battle_hits import monster_hit
    body, state = mob.body, mob.body.boss_state
    due = sorted((h for h in state.pending_hits if h.due <= now), key=lambda h: h.due)
    if not due:
        return
    state.pending_hits = [h for h in state.pending_hits if h.due > now]
    epoch = state.epoch
    work = []
    for hit in due:
        for order, player in enumerate(_victims(world, inst, mob, hit)):
            event = replace(hit, target=player.session.entity.wire_id, locked_in=True,
                            victim=(player.actor.guid, player.view.epoch),
                            index=hit.index if hit.locked_in else order)
            if player is not holder and (holder is not None or player.lock.locked()):
                state.pending_hits.append(event)
            else:
                work.append((player, event))

    async def apply():
        for player, hit in work:
            if (body.boss_state is not state or state.epoch != epoch or body.died is not None
                    or body.retired or body.returning or getattr(inst, 'destroyed', False)):
                return
            if (world.players.get(player.actor.guid) is not player or player.combat.dead
                    or hit.victim != (player.actor.guid, player.view.epoch)
                    or not _watching(world, inst, mob, player)):
                continue
            skill = world.tw.get('skill', f'{hit.skill_id}_1')
            try:
                await monster_hit(world, player, mob, skill, hit.point, now, index=hit.index)
                dungeon_mechanics.linked_effect(state, mob, player, hit.point, now)
            except (ConnectionError, OSError, TimeoutError, MoveError, ValueError) as exc:
                if player is holder:
                    raise
                player.session.log('protocol', event='boss_hit_failed',
                                   skill=hit.skill_id, error=type(exc).__name__)

    if holder is not None:
        await apply()
    elif work:
        async with combat.participants(player for player, _ in work):
            await apply()


async def _notify(world, inst, mob, skill_id, holder):
    message = mob.entity.rpc('rpc_skill_notify', skill_id)

    async def send(player):
        if not _watching(world, inst, mob, player):
            return
        async with movement_delivery(player.session):
            await player.session.conn.send(*message)

    for player in _members(world, inst, mob):
        try:
            # No character mutation. Delivery serializes the socket itself.
            await send(player)
        except (ConnectionError, OSError, TimeoutError, MoveError):
            if player is holder:
                raise


def _field_only_cues(tw, number):
    """A field-only skill can author the entire warning in delay_settlement.

    190503 -> 10190.cf_create_no -> 10191 (3s, 6s, 9s), 190504 -> 10192
    (3s). No missing animation is interpreted as an immediate melee hit.
    """
    numbers = boss_catalog(tw).fields.get(number, ())
    if not numbers:
        return ()
    fields = [tw.get('magic_fields', f'{no}_1') for no in numbers]
    if any(f.get('use_skill_num') != number or not f.get('delay_settlement') for f in fields):
        return ()
    def creators_for_fields():
        return [r['no'] for r in tw.rows['magic_fields'].values()
                if r.get('level') == 1 and r.get('cf_create_type') == 1
                and r.get('cf_create_pos_mode') == 3
                and set(r.get('cf_create_no', ())) == set(numbers)]

    creators = generation_index(tw, 'boss_ai.creators', numbers, creators_for_fields)
    if len(creators) > 1:
        return ()
    return tuple((0., dungeon_cues.MAGIC, str(n)) for n in creators or numbers)


def _animation(tw, state, mob, skill, now, target):
    """Choose only one declared action variant. Keep the choice on the wire."""
    number = skill['id']
    count = skill.get('normal_attack_flag') or 1
    # The TW client reads the variant supplied by the server. The original
    # server's distribution is unknown. Cycle only through authored variants.
    variant = state.variants.get(number, 0)
    state.variants[number] = (variant + 1) % count
    row = dungeon_cues.monster_clip(tw, mob.template, number, stage=state.stage, variant=variant)
    events = row['events'] if row else _field_only_cues(tw, number)
    # Several creators are in skill rather than in the animation stream.
    # An explicit cue takes precedence so the same field is never cast twice.
    if skill.get('magic_start_times') and not any(e[1] == dungeon_cues.MAGIC for e in events):
        fields = [(at, dungeon_cues.MAGIC, str(n)) for at, n in
                  zip(skill['magic_start_times'], skill.get('magic_ids', ()))]
        events = tuple(sorted((*events, *fields), key=lambda event: event[0]))
    # end_by_ai marks server-interruptible looping clips. The following
    # rotation may replace one at common_cd instead of waiting 10,002 seconds.
    duration = row['duration'] if row and not skill.get('end_by_ai') else 0.
    gap = max(skill.get('common_cd') or 0, skill.get('cd') or 0,
              sum(skill.get('segment_times') or ()), duration,
              *(skill.get('magic_start_times') or ()))
    body = mob.body
    state.animation = BossAnimation(skill, now, now + duration, target,
                                    tuple(body.position), body.yaw, events)
    # Cold frost and warm sun both alias proto 22198. Their own skill_list
    # specifies distinct self-destruction actions. The 104 (1.180886 s)
    # precedes 105 (1.200902 s). Treat this as one cast per summoned actor,
    # never a fresh explosion each common_cd. Withdrawal is not a player kill.
    if (row and row.get('end') and skill.get('name', '').endswith('自爆')
            and number in body.point.template.get('skill_list', ())):
        state.retire_after = now + row['end']
    body.next_attack = now + gap
    return variant


def _advance_animation(world, inst, mob, now):
    """Evaluate authored cues at impact, without pre-queuing unbounded loops."""
    from .battle_hits import _apply
    from .dungeon import summon_boss_wave
    tw, body = world.tw, mob.body
    state = body.boss_state
    animation = state.animation
    if animation is None or body.died is not None or body.retired or body.returning:
        return
    skill = animation.skill
    number = skill['id']
    while animation.cursor < len(animation.events):
        ts, kind, data = animation.events[animation.cursor]
        due = animation.start + ts
        if due > now:
            break
        animation.cursor += 1
        members = [p for p in _members(world, inst, mob) if not p.combat.dead]
        aggro = next((p for p in members if p.session.entity.wire_id == animation.target), None)
        if kind == dungeon_cues.MAGIC:
            if aggro is not None and data.isdecimal():
                _spawn_fields(tw, state, skill, mob, due, aggro, members, trigger=int(data))
            continue
        # 30070301:skill_jump: retains the numeric hit key. An unbound cue
        # (including another skill's key) cannot authorize a guessed hit.
        key = data.partition(':')[0]
        point = tw.rows['hit_points'].get(f'{number}_1_{key}')
        if not point or point['skill_id'] != number or str(point['hit_point']) != key:
            continue
        if point.get('csw_no') and aggro is not None:
            summon_boss_wave(world, inst, mob, point, aggro)
        if point.get('buffs'):
            # An end_by_ai loop may grant a zero-duration encounter effect.
            # 10470903 -> 30442, instance_guide_gonglue[211104]: break
            # interrupts the loop. 10470501 summons 28072, but model 4082
            # has no skill_cues binding to 10411 -> 30424 (shield bonus).
            # rm_param=6000 is not an ordinary duration here.
            # Do not create a persistent shield with no supported end.
            own = point
            if skill.get('end_by_ai'):
                own = dict(point, buffs=tuple(b for b in point['buffs'] if b.get('duration')))
            if own['buffs']:
                _apply(tw, body.effects, own, 1, 0, due, body.point.scene, True, body.point.innate)
                body.publish(mob)
        if not (point.get('damage_pct') or any(b.get('target') == 2 for b in point.get('buffs') or ())):
            continue
        # Target._find_calc_center:780–804 uses the current target for
        # target-centred attacks and the caster's announced pose otherwise.
        origin = animation.origin
        if point.get('center_type') == 2:
            if aggro is None:
                continue
            origin = tuple(aggro.actor.body.position)
        area = point if point.get('area_type') in (2, 3, 4, 5) else None
        state.pending_hits.append(PendingBossHit(
            due, number, point, area, origin, animation.yaw, animation.target))
    if animation.cursor == len(animation.events) and now >= animation.until:
        state.animation = None


async def boss_strike(world, player, mob, now):
    """Announce a cast first. The caller holds the current target's lock."""
    inst = instance_of(world, player, mob)
    tw, body = world.tw, mob.body
    scripted = _plan(mob.template, tw) is not None
    state = update_stage(mob, tw) if scripted else _state(body)
    _advance_animation(world, inst, mob, now)
    skill = (tw.get('skill', f'{choose_skill(tw, mob, now)}_1') if scripted
             else body.point.attack[0])
    skill_id = skill['id']
    pid = player.session.entity.wire_id
    variant = _animation(tw, state, mob, skill, now, pid)
    body.sequence += 1
    if skill_id in tw.rows['boss_skill_tips_info']:
        await _notify(world, inst, mob, skill_id, player)
    mob.sync(sync_event('ServerSkill'), [body.sequence, skill_id, body.yaw,
                                         [pid], [], variant, list(body.position)])
    _advance_animation(world, inst, mob, now)
    await resolve(world, inst, mob, now, holder=player)
    await finish(world, player)


def _flight_distance(row, elapsed):
    # MagicFieldMovement:324–396 sets launch speed, cap and acceleration.
    start, limit, accel = row['field_speed_param']
    t = max(0., elapsed - row.get('field_delay', 0.))
    if accel <= 0 or limit <= start:
        return start * t
    ramp = min(t, (limit - start) / accel)
    return start * ramp + .5 * accel * ramp ** 2 + limit * (t - ramp)


def _advance_launcher(tw, state, mob, zone, target, now):
    """Track the same visible actor and resolve once at its actual position.

    movement:455–480 samples the target while the local animation plays.
    The server follows the latest valid pose along straight segments. Curved
    presentation, skeletal offsets and engine terrain queries stay client-side.
    """
    elapsed, row = now - zone.start, zone.row
    if target is None or target.combat.dead:
        state.active_fields.remove(zone)
        return
    destination = target.actor.body.position
    travelled = _flight_distance(row, min(elapsed, zone.lifetime))
    step = travelled - zone.distance
    remaining = math.dist(zone.center, destination)
    if step < remaining and math.dist(zone.center[::2], destination[::2]) > .001:
        if elapsed >= zone.lifetime:
            state.active_fields.remove(zone)
            return
        zone.center = tuple(a + (b - a) * step / remaining for a, b in zip(zone.center, destination))
        zone.distance = travelled
        return
    state.active_fields.remove(zone)
    # MFTriggerAnim:393–424 first deals to the tracked target. The ground
    # field and the buff's on-expiry child have independent creation clocks.
    if row.get('use_skill_num') == zone.skill_id:
        damage = row.get('use_skill_num_per') or 0.
        entries = row.get('buffs') or ()
        if damage or entries:
            cue = dict(skill_id=zone.skill_id, field=row, sid=row['id'],
                       damage_pct=damage, buffs=entries)
            state.pending_hits.append(PendingBossHit(
                now, zone.skill_id, cue, None, destination, zone.yaw, zone.target))
        for entry in entries:
            buff = tw.get('buffs', f"{entry['no']}_{entry.get('level', 1)}")
            for child, delay in buff.get('add_magic_ids') or ():
                ground = tw.get('magic_fields', f'{child}_1')
                if ground.get('use_skill_num') == zone.skill_id:
                    when = now + (entry['duration'] if delay < 0 else delay)
                    _add_field(tw, state, zone.skill_id, ground, when, mob, zone.target)
    if child := row.get('field_magic'):
        ground = tw.get('magic_fields', f'{child}_1')
        if ground.get('use_skill_num') == zone.skill_id:
            _add_field(tw, state, zone.skill_id, ground, now, mob, zone.target,
                       center=_offset_center(ground, destination, zone.yaw))


def _advance_fields(world, inst, mob, now):
    body, state = mob.body, mob.body.boss_state
    members = {p.session.entity.wire_id: p for p in _members(world, inst, mob)}
    for zone in list(state.active_fields):
        if now < zone.start:
            continue
        row, elapsed = zone.row, now - zone.start
        owner = members.get(zone.target)
        if zone.follow == 'launcher':
            _advance_launcher(world.tw, state, mob, zone, owner, now)
            continue
        if zone.follow == 'caster':
            zone.yaw = body.yaw
            zone.center = _offset_center(row, body.position, body.yaw)
        elif zone.target and (zone.center is None or zone.follow == 'target'):
            if owner is None:
                state.active_fields.remove(zone)
                continue
            zone.center = _offset_center(row, owner.actor.body.position, zone.yaw)
        damage = row.get('use_skill_num_per') or 0
        while zone.index < len(zone.timers) and elapsed + 1e-9 >= zone.timers[zone.index]:
            yaw = zone.yaw
            if row.get('saodong_speed'):
                # Draft sign convention: degrees added to the cast yaw.
                yaw += math.radians(row['face_direction']
                                    + row['saodong_speed'] * zone.timers[zone.index])
            zone.index += 1
            if damage or row.get('buffs'):
                cue = dict(skill_id=zone.skill_id, field=row, sid=row['id'],
                           damage_pct=damage, buffs=row.get('buffs') or ())
                state.pending_hits.append(PendingBossHit(
                    zone.start + zone.timers[zone.index - 1], zone.skill_id, cue,
                    _area(row), zone.center, yaw, zone.target))
        # The damage schedule can finish before the client effect. Keep
        # the original actor alive until the field's own expiry.
        if elapsed >= zone.lifetime:
            state.active_fields.remove(zone)


async def tick(world, inst, now):
    """Advance delayed cues and magic fields of every engaged boss."""
    from . import dungeon_mechanics
    from .b1_equip_combat import tick_bosses
    tick_bosses(world.tw, inst, now)
    for mob in list(inst.monsters.values()):
        body = mob.body
        if body.boss_state is None:
            continue
        if body.resolving:
            # Let an in-flight kill finish, or a cast finish announcing
            # its ServerSkill, before evaluating the next impact.
            continue
        if body.died is not None or body.retired or body.returning:
            await dungeon_mechanics.clear(world, inst, mob)
            body.boss_state.reset()
            continue
        _advance_animation(world, inst, mob, now)
        if body.boss_state.mechanics:
            await dungeon_mechanics.tick(world, inst, mob, now)
        if body.boss_state.active_fields:
            _advance_fields(world, inst, mob, now)
        await resolve(world, inst, mob, now)
        state = body.boss_state
        if state.retire_after is not None and now >= state.retire_after and not state.pending_hits:
            body.retired = True
            body.target = b''
            body.hate.clear()
            state.reset()


def instance_of(world, player, mob):
    """Private bosses and ordinary monsters with a matching timed hit."""
    dungeons = getattr(world, 'dungeons', None)
    if dungeons is None:
        return
    inst = dungeons.instance_for_player(player)
    if inst is None or inst.monsters.get(mob.guid) is not mob:
        return
    if _plan(mob.template, world.tw) is not None:
        return inst
    if inst.flow is None or not mob.body.point.attack:
        return
    skill = mob.body.point.attack[0]['id']
    clip = dungeon_cues.monster_clip(world.tw, mob.template, skill)
    if clip and any(kind == dungeon_cues.HIT and f'{skill}_1_{data}' in world.tw.rows['hit_points']
                    for _, kind, data in clip['events']):
        return inst
