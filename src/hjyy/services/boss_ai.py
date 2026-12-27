"""Server-only draft FSMs for the formal TW dungeon bosses.

Client evidence: Monster.rpc_skill_notify(skill_id) reads boss_skill_tips_info and
Avatar.rpc_boss_stage_changed(boss_no, is_pre, stage_no) reads
boss_stage_change_tips_info. Skills, hit geometry, multipliers, buffs and magic
fields come from the TW 63.1.1.79 tables. Animation offsets come from
the matching skill_cues row. The archive ships no server FSM script, so
rotation and target choice remain a server draft.
"""
from dataclasses import dataclass, field, replace
import math

from . import dungeon_cues
from .battle_range import in_area
from .combat import finish
from .movement import MoveError, movement_delivery
from .tables import positive
from .tw_contracts import sync_event


# Not client data and never written to the main tables.
_JINDAOCHA = dict(
    thresholds=(0.70, 0.35), basic=(300401,),
    unlock=((300402, 300409), (300403, 300407, 300408), (300404,)))
_NVZI = dict(
    thresholds=(0.50,), basic=(300701,),
    unlock=((300703, 300704), (300702, 300710, 300705, 300706)))
SERVER_DRAFT_FSM_SCHEDULE = dict(
    mechanic_cooldown=12.0,
    cooldowns={300612: 30.0, 300614: 30.0, 300617: 30.0, 307110: 45.0, 307203: 30.0},
    bosses={
        18017: _JINDAOCHA, 18200: _JINDAOCHA,
        22007: _NVZI, 18201: _NVZI,
        18027: dict(thresholds=(0.50,), basic=(307101,),
                    unlock=((307102, 307107), (307109, 307112, 307111, 307110))),
        18016: dict(thresholds=(0.70, 0.35), basic=(300603, 300608),
                    transition={2: 300601, 3: 300607},
                    unlock=((300605, 300606, 300611, 300613),
                            (300604, 300610, 300612, 300615),
                            (300609, 300614, 300616, 300617))),
        18028: dict(thresholds=(0.50,), basic=(307201, 307206),
                    unlock=((307204, 307205, 307209), (307203, 307210))),
    },
)

# Every number below is a magic_fields row tied to the skill by use_skill_num
# (creators through their cs_no children). Rows without an area, lifetime or
# flight model stay unscheduled instead of receiving invented values.
SKILL_MAGIC_FIELDS = {
    300403: (10003, 10004, 10005, 10006),
    300404: (10007,),
    300407: (10083, 10084, 10085),
    300408: (10088, 10089, 10090),
    300604: (10014,),
    300609: (10017,),
    300610: (10052, 10055),
    300612: (10098,),
    300614: (10099,),
    300616: (10121,),
    300617: (10119,),
    300703: (10019,),
    300705: (10020, 10026),
    307111: (10462,),
    307203: (10465,),
}
# Draft: numbered segments (and DOT then burst) run one after another, each
# starting when the previous row's table lifetime ends.
_CHAINED = frozenset((300403, 300407, 300408, 300705))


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
        self.queued.clear()
        self.active_fields.clear()
        self.mechanics.clear()
        self.pending_hits.clear()
        self.animation = None
        self.variants.clear()
        self.retire_after = None
        self.epoch += 1


def _plan(boss_no):
    from .dungeon import boss_plan
    return SERVER_DRAFT_FSM_SCHEDULE['bosses'].get(boss_no) or boss_plan(boss_no)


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
    prefix = f'{skill_id}_1_'
    return sorted((row for key, row in tw.rows['hit_points'].items()
                   if str(key).startswith(prefix) and row.get('skill_id') == skill_id),
                  key=lambda row: row['hit_point'])


def engage_attack(tw, boss_no):
    """Approach to basic-attack reach, not to the first (possibly 40 m) skill."""
    plan = _plan(boss_no)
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


def update_stage(mob):
    body, plan = mob.body, _plan(mob.template)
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
    if _plan(mob.template) is None:
        return None
    state = update_stage(mob)
    if state.stage <= state.announced:
        return None
    state.announced = state.stage
    if mob.template in tw.rows['boss_stage_change_tips_info']:
        return state.stage


def choose_skill(tw, mob, now):
    """Queued transition, then a ready unlocked mechanic, then the basic attack."""
    plan, state = _plan(mob.template), _state(mob.body)
    if state.queued:
        return state.queued.pop(0)
    pool = [no for group in plan['unlock'][:state.stage] for no in group
            if f'{no}_1' in tw.rows['skill']]
    for step in range(len(pool)):
        index = (state.rotation_idx + step) % len(pool)
        skill_id = pool[index]
        if state.skill_cds.get(skill_id, 0) <= now:
            state.rotation_idx = index + 1
            state.skill_cds[skill_id] = now + SERVER_DRAFT_FSM_SCHEDULE['cooldowns'].get(
                skill_id, SERVER_DRAFT_FSM_SCHEDULE['mechanic_cooldown'])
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
    from .dungeon import boss_fields
    skill_id, offset = skill['id'], 0.0
    body = mob.body
    pid = aggro.session.entity.wire_id
    numbers = SKILL_MAGIC_FIELDS.get(skill_id, ()) or boss_fields(skill_id)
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
        if skill_id in _CHAINED:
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
        return [p for p in alive if p.session.entity.wire_id == hit.target]
    # SkillHelper.do_hit:593–610 restricts a single-target cue to the
    # selected entity. It never spills over to another member in the fan.
    if hit.point.get('attack_range') == 1:
        alive = [p for p in alive if p.session.entity.wire_id == hit.target]
    return [p for p in alive if in_area(world.tw, hit.origin, hit.yaw, hit.area, p.actor)]


async def resolve(world, inst, mob, now, holder=None):
    """Land due hits. `holder` is locked by the caller; busy allies wait a tick."""
    from . import dungeon_mechanics
    from .battle_hits import monster_hit
    body, state = mob.body, mob.body.boss_state
    due = sorted((h for h in state.pending_hits if h.due <= now), key=lambda h: h.due)
    state.pending_hits = [h for h in state.pending_hits if h.due > now]
    epoch = state.epoch
    for hit in due:
        skill = world.tw.get('skill', f'{hit.skill_id}_1')
        for order, player in enumerate(_victims(world, inst, mob, hit)):
            index = hit.index if hit.locked_in else order
            if state.epoch != epoch or body.died is not None or body.retired or body.returning:
                return
            if player is holder:
                await monster_hit(world, player, mob, skill, hit.point, now, index=index)
                dungeon_mechanics.linked_effect(state, mob, player, hit.point, now)
            elif player.lock.locked():
                state.pending_hits.append(replace(
                    hit, target=player.session.entity.wire_id, locked_in=True,
                    index=index))
            else:
                try:
                    async with player.lock:
                        if (state.epoch == epoch and body.died is None and not body.retired
                                and not body.returning and _watching(world, inst, mob, player)
                                and world.players.get(player.actor.guid) is player
                                and not player.combat.dead):
                            await monster_hit(world, player, mob, skill, hit.point, now,
                                              index=index)
                            dungeon_mechanics.linked_effect(state, mob, player, hit.point, now)
                except (ConnectionError, OSError, TimeoutError, MoveError, ValueError) as exc:
                    player.session.log('protocol', event='boss_hit_failed',
                                       skill=hit.skill_id, error=type(exc).__name__)


async def _notify(world, inst, mob, skill_id, holder):
    message = mob.entity.rpc('rpc_skill_notify', skill_id)

    async def send(player):
        if not _watching(world, inst, mob, player):
            return
        async with movement_delivery(player.session):
            await player.session.conn.send(*message)

    for player in _members(world, inst, mob):
        try:
            if player is holder or player.lock.locked():
                await send(player)
            else:
                async with player.lock:
                    await send(player)
        except (ConnectionError, OSError, TimeoutError, MoveError):
            if player is holder:
                raise


def _field_only_cues(tw, number):
    """A field-only skill can author the entire warning in delay_settlement.

    190503 -> 10190.cf_create_no -> 10191 (3s, 6s, 9s), 190504 -> 10192
    (3s). No missing animation is interpreted as an immediate melee hit.
    """
    from .dungeon import boss_fields
    numbers = boss_fields(number)
    if not numbers:
        return ()
    fields = [tw.get('magic_fields', f'{no}_1') for no in numbers]
    if any(f.get('use_skill_num') != number or not f.get('delay_settlement') for f in fields):
        return ()
    creators = [r['no'] for r in tw.rows['magic_fields'].values()
                if r.get('level') == 1 and r.get('cf_create_type') == 1
                and r.get('cf_create_pos_mode') == 3
                and set(r.get('cf_create_no', ())) == set(numbers)]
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
            _apply(tw, body.effects, point, 1, 0, due, body.point.scene, True, body.point.innate)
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
    scripted = _plan(mob.template) is not None
    state = update_stage(mob) if scripted else _state(body)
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
    if _plan(mob.template) is not None:
        return inst
    if inst.flow is None or not mob.body.point.attack:
        return
    skill = mob.body.point.attack[0]['id']
    clip = dungeon_cues.monster_clip(world.tw, mob.template, skill)
    if clip and any(kind == dungeon_cues.HIT and f'{skill}_1_{data}' in world.tw.rows['hit_points']
                    for _, kind, data in clip['events']):
        return inst
