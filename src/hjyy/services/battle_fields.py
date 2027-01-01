"""TW magic fields (法阵). See docs/tw_magic_fields.md."""
from dataclasses import dataclass, field, replace
import math
import random
import time

from hjyy.sync.schema import View
from . import battle_effects, combat as combat_service, lunjian_battle, p11_spar
from .battle_math import within
from .battle_range import collision_radius, in_area
from .combat import Cast, _matches_living_target, _visible_target, finish, visible, visible_dead_ally
from .tables import positive


_FOLLOW_OWNER = (3, 4)
_FOLLOW_TARGET = (2, 6, 14, 16)
_BUFF_TARGETS = (1, 2, 3, 8, 9, 12, 13)


@dataclass(slots=True, eq=False)
class PendingAlly:
    ally: object
    epoch: int
    pulse: int
    heal: tuple | None = None
    buff: object = None
    index: int = 0
    duel_hit: tuple | None = None
    row: object = None


@dataclass(slots=True)
class Field:
    cast: Cast
    row: object
    center: tuple
    start: float
    timers: tuple
    index: int = 0
    reduced: bool = False
    target_id: bytes = b''
    yaw: float = 0.0
    creator_id: bytes = b''
    circle_ids: tuple = ()
    # One receipt per fired timer, retired on acknowledgement or field expiry.
    # Several consecutive timers can elapse between two client reports.
    last_targets: frozenset | None = None
    receipts: dict[int, tuple[int, frozenset]] = field(default_factory=dict)
    changed_row: object = None
    pending: list[PendingAlly] = field(default_factory=list)
    miss_candidates: dict[int, frozenset] = field(default_factory=dict)
    duel: object = field(default=None, repr=False, compare=False)

    def pulse_row(self):
        if self.changed_row and self.timers[self.index] >= self.row['self_change_no'][0]:
            return self.changed_row
        return self.row


def _number(value):
    return type(value) in (int, float) and not isinstance(value, bool)


def _positive_number(value):
    return _number(value) and 0 < value < math.inf


def _specializations(tw):
    """common/combat/skill_misc.dm_load_magic_field_sys_d:60 uses (cue, branch).

    An empty base field still belongs to the skill named by its alternatives.
    Only a reported base cue may resolve to an alternative.
    """
    from .tw_data import generation_index

    def build():
        owners, variants = {}, set()
        for (number, _), link in tw.rows.get('zongpai_replace_mf', {}).items():
            replacement = link['replace']
            variants.add(replacement)
            alt = tw.rows['magic_fields'].get(f'{replacement}_1', {})
            owners.setdefault(number, set()).add(alt.get('use_skill_num'))
        return owners, variants

    return generation_index(tw, 'battle.field_specializations', None, build)


def create(world, player, data, now):
    if type(data) is not list or len(data) != 15 or type(data[8]) is not bytes:
        return 'invalid_magic_field'
    number = data[1]
    if type(number) is bytes and number.endswith(b'_1') and len(number) <= 12 and number[:-2].isdigit():
        number = int(number[:-2])
    if not positive(number):
        return 'invalid_magic_number'
    owners, variants = _specializations(world.tw)
    cast = player.combat.cast
    if number in variants:
        return 'unavailable_magic_replacement'
    if cast and number in owners and cast.row['id'] not in owners[number]:
        return 'unmatched_magic_field'
    branch = getattr(cast, 'zongpai_no', -1)
    if branch > 0:
        from .p9_zongpai import effect_row
        row = effect_row(world.tw, 'magic_fields', number, branch)
        if row and row['no'] != number:
            link = world.tw.rows['zongpai_replace_mf'].get((number, branch))
            if not link or link['replace'] != row['no'] or row.get('use_skill_num') != cast.row['id']:
                return 'unavailable_magic_replacement'
            number = row['no']
    else:
        row = world.tw.rows['magic_fields'].get(f'{number}_1')
    if not row or row.get('no') != number:
        return 'unknown_magic_field'
    error = _register(world, player, row, data, now)
    if error:
        # Log catalog numbers only. Never record arbitrary IDs, coordinates or raw requests.
        player.session.log('protocol', event='magic_field_rejected', field_no=row['no'], reason=error)
    return error


def _has_buffs(row):
    for buff in row.get('buffs') or ():
        if hasattr(buff, 'get') and buff.get('no') not in (None, 0):
            return True
    return False


def _is_active(row):
    if row.get('damage_calc_type') not in (1, 2, 3, 6):
        return False
    usn = row.get('use_skill_num')
    per = row.get('use_skill_num_per')
    power = row.get('SKILL_POWER')
    return (positive(usn) and _positive_number(per)) or _positive_number(power)


def prepare(tw):
    """Prebuild all three catalog-generation indices, including pure buff cues."""
    _specializations(tw)
    _transitions(tw)
    _cue_owners(tw)


def _cue_owners(tw):
    from . import dungeon_cues
    from .tw_data import generation_index

    def owners():
        index = {}
        for key, clip in dungeon_cues.records().items():
            skill = int(key.partition('_')[0])
            for _, kind, cue in clip['events']:
                if kind == dungeon_cues.MAGIC and cue.isdecimal():
                    index.setdefault(int(cue), set()).add(skill)
        return index

    return generation_index(tw, 'battle.field_owners', None, owners)


def _attributed(tw, row, cast, actor=None):
    """Reject a field that belongs to an unrelated skill on the same school."""
    # A pure status field has no use_skill_num. If a damage row is
    # available it must belong to the corresponding ultimate. Without
    # growth, field_host_hit cannot resolve a damaging hit.
    if row['no'] in (217001, 314002) and cast.growth is not None:
        return row['no'] // 1000 == cast.row.get('id') == cast.growth.get('id')
    usn = row.get('use_skill_num')
    if not positive(usn):
        if cast.growth is not None and row.get('damage_calc_type') == 4:
            # No use_skill_num on purely defensive siblings. A matching
            # school alone cannot authorize another skill's animation cue.
            source = _cue_owners(tw).get(row['no'])
            if source:
                return cast.row.get('id') in source or cast.row.get('skill_id') in source
        return True
    rows = tw.rows.get('skill', {})
    cast_ids = set()
    for value in (cast.row.get('id'), cast.main):
        if positive(value):
            cast_ids.add(value)
    if usn in cast_ids:
        return True
    # SyncServerSkill.do_skill:195–206. use_skill_num selects the damage
    # formula, not necessarily the emitting animation. Require an actual
    # MAGIC cue on this cast's model, never another model or combo branch.
    if actor is not None and cast.row.get('school') == actor.body.school == row.get('school'):
        from . import dungeon_cues
        from .movement import _model
        model = _model(tw, actor.body)
        skill = cast.row.get('skill_id') or cast.row['id']
        clip = model and dungeon_cues.timeline(skill, model)
        if clip and any(kind == dungeon_cues.MAGIC and key == str(row['no'])
                        for _, kind, key in clip['events']):
            return True
        # A known producer takes precedence over name/number similarities
        # to the damage source (including its ordinary attack combo).
        if _cue_owners(tw).get(row['no']):
            return False
    # Cross-ID references such as 325001 -> 307 and 327001 -> 313 keep the
    # shared skill line name. Fields numbered from their skill (605001 -> 605)
    # also match their leading identifier.
    number = row.get('no')
    if type(number) is int and any(str(number).startswith(str(value)) for value in cast_ids):
        return True
    main_row = rows.get(f'{cast.main}_1') if positive(cast.main) else None
    names = {value for value in (cast.row.get('name'),
                                 main_row.get('name') if main_row else None) if value}
    skill_row = rows.get(f'{usn}_1')
    if skill_row is not None:
        if skill_row.get('name') and skill_row.get('name') in names:
            return True
        if skill_row.get('main_skill') in cast_ids or skill_row.get('combo') in cast_ids:
            return True
    if positive(cast.row.get('combo')) and cast.row.get('combo') == usn:
        return True
    if main_row and positive(main_row.get('combo')) and main_row.get('combo') == usn:
        return True
    return False


def _offset_center(row, base, yaw):
    x, y, z = base
    offset = row.get('magic_offset')
    if (type(offset) in (tuple, list) and len(offset) == 3
            and all(_number(value) for value in offset)):
        right, up, forward = offset
        c, s = math.cos(yaw), math.sin(yaw)
        return (x + right * c + forward * s, y + up, z + forward * c - right * s)
    return (x, y, z)


def _initial_center(world, player, row, cast, data):
    """Resolve the area origin from the server-side caster and target only."""
    anchor = player.actor.body.position
    yaw = player.actor.body.yaw
    if row.get('center') == 2 or row.get('center') == 5 and (data[8] or cast.target):
        target_id = data[8] or cast.target
        if not target_id:
            return 'invalid_magic_target'
        if not _visible_target(world, player, target_id, cast.row):
            return 'invalid_magic_target'
        if cast.row.get('target_type') == 3:
            actor = visible_dead_ally(world, player, target_id)
        else:
            actor = visible(world, player, target_id)
        if actor is None:
            return 'invalid_magic_target'
        anchor = actor.body.position
        yaw = player.actor.body.yaw
    return _offset_center(row, anchor, yaw)


def _build_timers(row):
    lifetime = float(row.get('lifetime') or 0)
    if lifetime <= 0:
        return ()
    js_type = row.get('js_type')
    if js_type == 0:
        return (0.0,)
    if js_type == 1:
        interval = row.get('interval')
        if _positive_number(interval):
            return tuple(i * interval for i in range(math.ceil(lifetime / interval)))
        return (0.0,)
    if js_type == 2:
        return (0.2,) if 0.2 < lifetime else (0.0,)
    if js_type == 3:
        intervals = row.get('interval_list') or ()
        if type(intervals) not in (tuple, list):
            return ()
        return tuple(float(value) for value in intervals
                     if _number(value) and 0 <= value < lifetime)
    return ()


def channel_cues(tw, actor, skill, now):
    """Ordered creation windows for client/consts/skill_modules:32,52 COMBO_TICK."""
    from . import dungeon_cues
    # ComboTick:21–32,91–104, ComboBase:46–50,64–67,110–129. Clearing
    # the cast cancels its timers. A client report never schedules future hits.
    times = skill.get('magic_start_times')
    duration = skill.get('skill_time')
    if (not times or len(times) != len(skill['magic_ids']) or not _positive_number(duration)
            or any(skill.get('magic_id_condition') or ())):
        return ()
    events = list(zip(times, skill['magic_ids']))
    # SkillStatePre:190–193 / SkillStateCast:127–130 use the same sequence
    # for animation cues (e.g. 913001 between the first two timed shots).
    school = tw.get('school_show', actor.body.school)
    model = school['model_id_2'][school['bodytype'].index(actor.body.body_type)]
    clip = dungeon_cues.timeline(skill['id'], model)
    if clip:
        events.extend((at, int(key)) for at, kind, key in clip['events']
                      if kind == dungeon_cues.MAGIC and key.isdecimal())
    events.sort(key=lambda entry: entry[0])
    if any(not 0 <= at < duration for at, _ in events):
        return ()
    ends = [at for at, _ in events[1:]] + [duration]
    return tuple((now + at, now + end, number) for (at, number), end in zip(events, ends))


def _check_channel(world, player, cast, row, data, now):
    from . import p11_battlefield
    context = p11_battlefield.cast_context(world, player, now)
    effects = context.effects if context else player.combat.effects
    if (player.combat.pending_cd != cast.main or context and not context.enabled
            or battle_effects.has(effects, 'fb_skill')
            or battle_effects.has(effects, 'control') or player.pending):
        return 'inactive_magic_cast'
    # SkillHelper:135,831–841 resets then increments _mf_seq per animation.
    # MFCreateNetInfo:135–153 places create_N at [10] and the combo at [13].
    index = cast.next_field
    if index >= len(cast.field_cues) or data[10] != b'create_%d' % (index + 1):
        return 'duplicate_magic_field'
    start, end, expected = cast.field_cues[index]
    if row['no'] != expected or row.get('school') != player.actor.body.school:
        return 'unmatched_magic_field'
    if not start <= now < end:
        return 'mistimed_magic_field'
    # ComboTick:81–89 checks the original target, never a replacement from
    # an individual field report. visible also enforces the private copy.
    if (not cast.target or data[8] != cast.target
            or not _matches_living_target(player, visible(world, player, cast.target), cast.row)):
        return 'invalid_magic_target'


def _consume(cast, row):
    cast.points.add(row['id'])
    if cast.field_cues:
        cast.next_field += 1


def _circle_pair(tw, row):
    # TYPE_MOTOR -> TYPE_CIRCLE, with reciprocal cs_no. Other projectiles
    # (including directly animated explosion fields) have different rules.
    if row.get('magic_type') not in (3, 5) or row.get('cs_num') != 1:
        return False
    children = row.get('cs_no') or ()
    if len(children) != 1:
        return False
    other = tw.rows['magic_fields'].get(f'{children[0]}_1')
    return bool(other and {row['magic_type'], other.get('magic_type')} == {3, 5}
                and other.get('cs_no') == (row['no'],) and other.get('school') == row.get('school'))


def _transitions(tw):
    from .tw_data import generation_index
    return generation_index(tw, 'battle.field_changes', None, lambda: {
        change[1]: row['no'] for row in tw.rows['magic_fields'].values()
        if (change := row.get('self_change_no')) and len(change) == 2})


def _register(world, player, row, data, now):
    combat = player.combat
    cast = combat.cast
    if type(data[2]) is not int or data[2] != 1 or row.get('level') != 1:
        return 'invalid_magic_level'
    manager = getattr(world, 'p11_team', None)
    registry = getattr(manager, 'fields', None)
    chain = _circle_pair(world.tw, row)
    if chain and data[13] == b'' and registry:
        return registry.child(player, row, data, now)
    if not cast or combat.dead or cast.epoch != player.view.epoch or now >= cast.expiry:
        return 'inactive_magic_cast'
    if not positive(data[13]) or data[13] != cast.row['id']:
        return 'invalid_magic_combo'
    if cast.field_cues:
        if reason := _check_channel(world, player, cast, row, data, now):
            return reason
    number = row['no']
    if ((row.get('fromer_skill_trigger') or row.get('trigger_mf_id'))
            and hasattr(manager, 'register_manual_field')):
        return manager.register_manual_field(player, row, data, now)
    if row['id'] in cast.points and not cast.field_cues:
        return 'duplicate_magic_field'
    if data[8] and cast.target and cast.target != data[8]:
        return 'invalid_magic_target'
    if chain or number in _transitions(world.tw):
        if not registry:
            # No server entity owner: a visual marker cannot schedule damage.
            _consume(cast, row)
            return
        if not chain or row['magic_type'] != 3:
            return 'missing_magic_parent'
        return registry.launch(player, row, data, now)
    school = row.get('school')
    professional = type(school) is int and 1 <= school <= 10
    if professional and school != player.actor.body.school:
        return 'unmatched_magic_field'
    if professional and not _attributed(world.tw, row, cast, player.actor):
        return 'unmatched_magic_field'
    if not _is_active(row) and not _has_buffs(row):
        # Visual or empty-trigger fields are legal dedup markers only.
        _consume(cast, row)
        return
    timers = _build_timers(row)
    changed = None
    if change := row.get('self_change_no'):
        # MFNoChanger:19–32 -> MagicField.change_no:991 replaces the core
        # and restarts its timers on the same entity, without another cast.
        delay, child = change
        changed = world.tw.rows['magic_fields'].get(f'{child}_1')
        if (not changed or changed.get('school') != school or not _attributed(world.tw, changed, cast)
                or _transitions(world.tw).get(child) != number):
            return 'unmatched_magic_field'
        timers = (tuple(t for t in timers if t < delay)
                  + tuple(delay + t for t in _build_timers(changed) if delay + t < row['lifetime']))
    if not timers:
        _consume(cast, row)
        return
    center = _initial_center(world, player, row, cast, data)
    if isinstance(center, str):
        return center
    target_id = b''
    if row.get('center') in (2, 5) or row.get('movement') in _FOLLOW_TARGET:
        target_id = data[8] or cast.target or b''
    _consume(cast, row)
    combat.fields.append(Field(cast, row, center, now, timers, duel=lunjian_battle.duel_for(world, player),
                               target_id=target_id, yaw=player.actor.body.yaw, changed_row=changed))
    if hasattr(manager, 'remember_field'):
        manager.remember_field(player, combat.fields[-1], data)


def _inside(world, field, actor):
    row = field.row
    # A single-target channel must not hit or heal nearby bystanders.
    if (field.cast and (field.cast.field_cues or row.get('magic_type') == 5)
            and row.get('attack_range') == 1
            and actor.entity.wire_id != field.target_id):
        return False
    width, length = row.get('width'), row.get('length')
    if _positive_number(width) and _positive_number(length):
        point = dict(area_type=3, width=width, length=length,
                     height=row.get('height') or (10.0, -10.0))
        return in_area(world.tw, field.center, field.yaw, point, actor)
    radius = row.get('radius') or 0
    if not _positive_number(radius):
        return False
    if row.get('type') in (4, 5):
        # MFCore.get_affected_targets:35 uses the same fan/sphere as hit cues.
        return in_area(world.tw, field.center, field.yaw, row, actor)
    if row.get('type') == 7 and (inner := row.get('inner_radius')):
        # Target.find_hit_entities: annulus rejects the inner boundary
        # by the entity's centre, before applying the outer capsule test.
        if math.dist(field.center[::2], actor.body.position[::2]) <= inner:
            return False
    height = row.get('height') or (10.0, -10.0)
    return within(field.center, actor.body.position,
                  radius + collision_radius(world.tw, actor), height)


def _skill_level(player, usn, main):
    try:
        skills = player.actor.properties.snapshot_root('skills', View.OWNER)
    except Exception:
        skills = {}
    if isinstance(skills, dict):
        for key in (usn, main):
            item = skills.get(key)
            if isinstance(item, dict) and positive(item.get('_level')):
                return item['_level']
    return 1


def _resolve_cast(tw, player, cast, row, field=None):
    """Build the damage/heal context for this field pulse, or None."""
    dct = row.get('damage_calc_type')
    if dct not in (1, 2, 3, 6):
        return None
    usn = row.get('use_skill_num')
    per = row.get('use_skill_num_per')
    power = row.get('SKILL_POWER')
    yaw = field.yaw if field is not None else cast.yaw
    point_buffs = row.get('buffs') or ()
    if positive(usn) and _positive_number(per):
        point = dict(skill_id=usn, field=row, sid=row['id'],
                     damage_pct=float(per), buffs=point_buffs)
        if usn == cast.row.get('id') and cast.growth is not None:
            # 314001 heals, 325002 damages. The borrowed skill can have
            # the opposite polarity. type on a field is its shape.
            if (dct == 6) != (cast.row.get('type') == 6):
                return replace(cast, row=dict(cast.row, type=dct)), point
            return cast, point
        level = _skill_level(player, usn, cast.main)
        skill_rows = tw.rows.get('skill', {})
        growth_rows = tw.rows.get('skill_dmg', {})
        skill = skill_rows.get(f'{usn}_1')
        growth = growth_rows.get(f'{usn}_{level}') or growth_rows.get(f'{usn}_1')
        if skill is None or growth is None:
            return None
        # 327001 borrows the type-7 skill 313 for scaling, but is a heal.
        if (dct == 6) != (skill.get('type') == 6):
            skill = dict(skill, type=dct)
        sub_cast = Cast(skill, growth, usn, cast.tid, cast.epoch, cast.target,
                        cast.expiry, yaw=yaw)
        return sub_cast, point
    if _positive_number(power):
        sub_row = dict(row)
        sub_row['id'] = row['no']
        sub_row['atk_type'] = row.get('atk_type') or 1
        sub_row['type'] = dct
        sub_row.pop('main_skill', None)
        sub_cast = Cast(sub_row, sub_row, row['no'], cast.tid, cast.epoch,
                        cast.target, cast.expiry, yaw=yaw)
        point = dict(skill_id=row['no'], field=row, sid=row['id'],
                     damage_pct=1.0, buffs=point_buffs)
        return sub_cast, point
    return None


def raw_candidates(world, player, field):
    """MFCoreDamage:228-242 sends find_hit_entities *before* filtering.

    Corpses and non-selectable battle units in this subscription can be
    diagnostic candidates. Never use them to authorize a hit or a buff.
    """
    ids = set()
    if _inside(world, field, player.actor):
        ids.add(player.actor.entity.wire_id)
    for member in player.view.members.values():
        actor = getattr(member, 'actor', member)
        if actor.entity.kind not in ('Avatar', 'Monster', 'BattleNpc'):
            continue
        if actor.entity.kind == 'Avatar' and actor.body.spaceno != player.actor.body.spaceno:
            continue
        if actor.entity.kind == 'Monster' and (actor.body.retired
                                               or actor.body.point.scene != player.actor.body.spaceno):
            continue
        if _inside(world, field, actor):
            ids.add(actor.entity.wire_id)
    return frozenset(ids)


def target_limit(tw, row, *, pvp):
    # common/combat/target_checker.filter_targets:27, filter_range_limit:404.
    # attack_range is a count, distinct from the geometric radius.
    params = tw.rows.get('hit_params', {}).get(1, {})
    count = params.get('pvp_hit_num' if pvp else 'pve_hit_num', 50)
    limit = row.get('attack_range')
    maximum = row.get('max_num')
    return min(count, limit if positive(limit) else 50, maximum if positive(maximum) else 50)


def duel_target(world, player, field):
    if field.duel is None or 0 not in field.row.get('target_party', ()):
        return
    if lunjian_battle.duel_for(world, player) is not field.duel:
        return
    mode = lunjian_battle if lunjian_battle.battle_for(world, player) else p11_spar
    for member in player.view.members.values():
        actor = getattr(member, 'actor', member)
        if actor.entity.kind == 'Avatar' and actor is not player.actor:
            other = world.players.get(actor.guid)
            if (other and other.actor is actor and mode.can_damage(world, player, other)
                    and visible(world, player, actor.entity.wire_id) is actor
                    and _inside(world, field, actor)):
                return other


def _field_mobs(world, player, field):
    targets = []
    for member in player.view.members.values():
        mob = getattr(member, 'actor', member)
        if (mob.entity.kind == 'Monster' and not mob.body.resolving
                and visible(world, player, mob.entity.wire_id) is mob
                and _inside(world, field, mob)):
            targets.append(mob)
    # target_checker.sort_targets:16 puts the locked target first.
    targets.sort(key=lambda mob: mob.entity.wire_id != field.cast.target)
    return targets[:target_limit(world.tw, field.row, pvp=False)]


def _friendly_targets(world, player, field, *, include_self, include_others):
    result = []
    if include_self and not player.combat.dead and _inside(world, field, player.actor):
        result.append(player)
    if include_others and field.duel is None:
        players = getattr(world, 'players', {})
        seen = set()
        others = []
        for member in player.view.members.values():
            actor = getattr(member, 'actor', member)
            if actor is player.actor or actor.entity.kind != 'Avatar':
                continue
            if visible(world, player, actor.entity.wire_id) is not actor:
                continue
            if (not _inside(world, field, actor)
                    or not combat_service.friendly_party(world, player, actor, field.row)):
                continue
            ally = players.get(actor.guid) if hasattr(players, 'get') else None
            if ally is None or ally is player or actor.guid in seen:
                continue
            seen.add(actor.guid)
            others.append(ally)
        result.extend(others)
    result.sort(key=lambda ally: ally.actor.entity.wire_id != field.cast.target)
    return result[:target_limit(world.tw, field.row, pvp=True)]


def _buff_targets(world, player, field, code, party):
    if code == 1:
        return [('ally', player)]
    if code == 12:
        return [('ally', player)] if _inside(world, field, player.actor) else []
    if code == 8:
        return [('mob', mob) for mob in _field_mobs(world, player, field)]
    if code in (3, 13):
        allies = _friendly_targets(
            world, player, field, include_self=True,
            include_others=(1 in party or 3 in party))
        return [('ally', ally) for ally in allies]
    if code == 9:
        allies = _friendly_targets(
            world, player, field, include_self=False,
            include_others=(1 in party or 3 in party))
        return [('ally', ally) for ally in allies]
    if code == 2:
        targets = []
        if 0 in party:
            targets.extend(('mob', mob) for mob in _field_mobs(world, player, field))
        if any(value in party for value in (1, 3, 4)):
            allies = _friendly_targets(
                world, player, field,
                include_self=any(value in party for value in (1, 3, 4)),
                include_others=(1 in party or 3 in party))
            targets.extend(('ally', ally) for ally in allies)
        return targets
    return []


def _apply_one_buff(tw, effects, buff, index, now, scene, battle, innate=(), *, source_guid=None):
    no = buff.get('no')
    if no is None or no == 0:
        return
    if buff.get('req') or buff.get('req_list'):
        return
    target_num = buff.get('target_num')
    if target_num is not None and index >= target_num:
        return
    percent = buff.get('percent')
    if percent is None:
        percent = 10000
    if random.randrange(10000) >= percent:
        return
    level = buff.get('level')
    if type(level) is not int or level <= 0:
        level = 1
    numbers = no if type(no) in (tuple, list) else (no,)
    durations = buff.get('duration')
    for slot, number in enumerate(numbers):
        if not positive(number):
            continue
        if type(durations) in (tuple, list):
            duration = durations[slot] if slot < len(durations) else None
        else:
            duration = durations
        battle_effects.apply(effects, tw, number, now, scene, level=level,
                             duration=duration, battle=battle, innate=innate, source_guid=source_guid)


async def _ally_pulse(world, player, field, task, now):
    """Defer only the target outside our lock set, never repeat the area."""
    from .battle_hits import _heal_many, duel_hit
    ally = task.ally

    async def apply():
        actor = ally.actor
        if (ally.combat.dead or actor.body.spaceno != player.actor.body.spaceno
                or world.players.get(actor.guid) is not ally or ally.view.epoch != task.epoch
                or ally.pending or ally.session.state != 'IN_GAME'
                or ally is not player and visible(world, player, actor.entity.wire_id) is not actor):
            return False
        if task.duel_hit:
            if duel_target(world, player, field) is not ally:
                return False
            return not await duel_hit(world, player, [actor], *task.duel_hit, now)
        if (ally is not player and field is not None
                and not combat_service.friendly_party(world, player, actor, field.row)):
            return False
        if task.heal:
            result = await _heal_many(world, player, [ally], *task.heal, now, hate_skill=field.cast.row)
            return not result
        effects = ally.combat.effects.copy()
        _apply_one_buff(world.tw, effects, task.buff, task.index, now,
                        actor.body.spaceno, ally.combat.in_battle)
        if effects != ally.combat.effects:
            receipt = await ally.combat.commit(world, ally, effects=effects, realtime=True, now=now)
            await finish(world, ally, receipt)
        return True

    if ally is player or combat_service.owns(ally) and combat_service.owns(player):
        return await apply()
    if not player.lock.locked() and (field is None or not field.timers):
        # Standalone effect dispatch has no timer owner to collect pending pulses.
        async with combat_service.participants((player, ally)):
            return await apply()
    if field is not None:
        task.row = field.row
        field.pending.append(task)
    return False


async def _apply_ally_buff(world, player, ally, buff, index, now, field=None):
    task = PendingAlly(ally, ally.view.epoch, field.index if field else 0, buff=buff, index=index)
    return await _ally_pulse(world, player, field, task, now)


async def _apply_mob_buff(world, player, field, mob, buff, index, now):
    from .battle_hits import field_host_hit
    body = mob.body
    previous = body.effects
    applied = body.effects.copy()
    _apply_one_buff(world.tw, applied, buff, index, now,
                    body.point.scene, True, body.point.innate, source_guid=player.actor.guid)
    added = [fx for no, fx in applied.items() if previous.get(no) is not fx]
    if added:
        body.effects = applied
        body.publish(mob)
        # Each application owns its zero-offset cue, even when more than one
        # 0.7 s field pulse falls due during the same server tick.
        for effect in added:
            if effect.row.get('add_hit_ids'):
                await field_host_hit(world, player, field.cast, mob, effect, now)


async def _dispatch_buffs(world, player, field, now, codes=None, *, after_strike=False):
    row = field.row
    buffs = row.get('buffs') or ()
    if not buffs:
        return
    party = tuple(row.get('target_party') or ())
    for buff in buffs:
        if not hasattr(buff, 'get'):
            continue
        code = buff.get('target')
        if code not in _BUFF_TARGETS:
            continue
        if codes is not None and code not in codes:
            continue
        no = buff.get('no')
        if no is None or no == 0 or buff.get('req') or buff.get('req_list'):
            continue
        # strike already applied target 2 to mobs. Target 8 still needs mobs.
        parties = party
        if after_strike and code == 2:
            parties = tuple(value for value in party if value in (1, 3, 4))
        for index, (kind, target) in enumerate(_buff_targets(world, player, field, code, parties)):
            if kind == 'mob':
                await _apply_mob_buff(world, player, field, target, buff, index, now)
            else:
                await _apply_ally_buff(world, player, target, buff, index, now, field)


async def _heal_field(world, player, field, sub_cast, point, row, now):
    party = tuple(row.get('target_party') or ())
    friends = _friendly_targets(world, player, field,
                                include_self=any(code in party for code in (1, 3, 4)),
                                include_others=1 in party or 3 in party)
    healed = set()
    for ally in friends:
        task = PendingAlly(ally, ally.view.epoch, field.index, heal=(sub_cast, point))
        if await _ally_pulse(world, player, field, task, now):
            healed.add(ally.actor.entity.wire_id)
    field.last_targets = frozenset(healed)


def _reduce_cooldown(player, field, targets):
    combat = player.combat
    row = field.row
    main = field.cast.main
    if field.reduced:
        return
    skills = row.get('reduce_cd_skill') or ()
    times = row.get('reduce_cd_time') or ()
    if type(skills) not in (tuple, list) or main not in skills:
        return
    index = skills.index(main)
    if type(times) not in (tuple, list) or index >= len(times):
        return
    reduction = times[index]
    if not _positive_number(reduction) or not any(
            battle_effects.is_boss(m.body.point.template) for m in targets):
        return
    field.reduced = True
    reduction = float(reduction)
    if combat.pending_cd == main:
        combat.duration = max(0, combat.duration - reduction)
    elif main in combat.deadlines:
        combat.deadlines[main] -= reduction


async def _fire(world, player, field, now):
    from . import p11_battlefield
    if p11_battlefield.resolve_field(world, player, field, now):
        return
    from .battle_hits import strike
    row = field.row
    resolved = _resolve_cast(world.tw, player, field.cast, row, field)
    if resolved is None:
        if row.get('damage_calc_type') == 4:
            # Target.get_hit_target runs before MFCoreDamage.on_hit.
            # A target-12 buff applies only to the caster, even if the
            # client reports multiple eligible friends in target_party.
            found = _buff_targets(world, player, field, 2, row.get('target_party') or ())
            field.last_targets = frozenset(
                (target.actor if kind == 'ally' else target).entity.wire_id
                for kind, target in found)
        await _dispatch_buffs(world, player, field, now)
        return
    sub_cast, point = resolved
    dct = row.get('damage_calc_type')
    party = tuple(row.get('target_party') or ())
    if dct in (1, 2, 3):
        if field.duel is not None:
            foe = duel_target(world, player, field)
            field.last_targets = frozenset()
            if foe:
                task = PendingAlly(foe, foe.view.epoch, field.index, duel_hit=resolved)
                if await _ally_pulse(world, player, field, task, now):
                    field.last_targets = frozenset((foe.actor.entity.wire_id,))
            return
        targets = _field_mobs(world, player, field) if 0 in party else []
        if not targets:
            field.last_targets = frozenset()
            await _dispatch_buffs(world, player, field, now, codes=_BUFF_TARGETS)
            return
        result = await strike(world, player, targets, sub_cast, point, now)
        if not result:
            field.last_targets = frozenset(actor.entity.wire_id for actor in targets)
            # MFCoreDamage.deal_targets:228–242 can observe the corpses
            # after the server's Die push. Preserve evidence only for a
            # complete kill by this strike, never a death on a later tick.
            if all(actor.body.died == now and not actor.body.attrs['HP'] for actor in targets):
                field.miss_candidates[field.index] = (field.last_targets
                                                       | raw_candidates(world, player, field))
            _reduce_cooldown(player, field, targets)
        await _dispatch_buffs(world, player, field, now, codes=(2, 3, 8, 9, 12, 13),
                              after_strike=True)
    elif dct == 6:
        await _heal_field(world, player, field, sub_cast, point, row, now)
        await _dispatch_buffs(world, player, field, now, codes=(3, 8, 9, 12, 13))


def _update_movement(world, player, field):
    row = field.row
    movement = row.get('movement')
    if movement in _FOLLOW_OWNER:
        body = player.actor.body
        field.yaw = body.yaw
        field.center = _offset_center(row, body.position, body.yaw)
    elif movement in _FOLLOW_TARGET and field.target_id:
        actor = visible(world, player, field.target_id)
        if actor is not None:
            # Movement.get_attach_entity:179-205. MOVE_TARGET rotates
            # with its host. MOVE_TARGET_NO_ROTATE keeps its initial yaw.
            if movement == 2:
                field.yaw = actor.body.yaw
            field.center = (_offset_center(row, actor.body.position, field.yaw)
                            if movement in (2, 14) else tuple(actor.body.position))


def pulse_participants(world, player, field):
    """Select from the server field and current view, never a reported hit list."""
    row = field.pulse_row()
    phase = field if row is field.row else replace(field, row=row)
    if field.duel is not None:
        foe = duel_target(world, player, phase)
        return (foe,) if foe else ()
    party = row.get('target_party') or ()
    if 1 not in party and 3 not in party:
        return ()
    return _friendly_targets(world, player, phase, include_self=False, include_others=True)


async def fire_due(world, player, field, now):
    """Consume one due timer only. Never use a report's target list as input."""
    row = field.pulse_row()
    field.index += 1
    field.last_targets = None
    pulse = field if row is field.row else replace(field, row=row)
    await _fire(world, player, pulse, now)
    field.last_targets = pulse.last_targets
    if field.last_targets is not None:
        field.receipts[field.index] = row['no'], field.last_targets
        if (not field.last_targets
                and not any(task.pulse == field.index and (task.heal or task.duel_hit)
                            for task in field.pending)):
            field.miss_candidates[field.index] = raw_candidates(world, player, pulse)
    if field.index == len(field.timers) and not field.pending:
        player.combat.fields.remove(field)


async def dispatch_pending(world, player, now, *, skip_busy=False):
    """Run from outside the owner lock. Every event belongs to a specific pulse."""
    work = [(f, task) for f in player.combat.fields for task in f.pending
            if not skip_busy or not task.ally.lock.locked()]
    started = time.monotonic()
    if not work:
        return
    async with combat_service.participants([player, *(task.ally for _, task in work)]):
        now += time.monotonic() - started
        if (world.players.get(player.actor.guid) is not player or player.pending
                or player.session.state != 'IN_GAME' or player.combat.dead):
            return
        for field, task in work:
            if (not any(zone is field for zone in player.combat.fields)
                    or task not in field.pending):
                continue
            field.pending.remove(task)
            if (field.cast.epoch == player.view.epoch
                    and now < field.start + float(field.row.get('lifetime') or 0)):
                row = task.row or field.row
                phase = field if row is field.row else replace(field, row=row)
                if (_inside(world, phase, task.ally.actor)
                        and await _ally_pulse(world, player, phase, task, now)
                        and (task.heal or task.duel_hit) and task.pulse in field.receipts):
                    field.miss_candidates.pop(task.pulse, None)
                    number, targets = field.receipts[task.pulse]
                    targets = targets | {task.ally.actor.entity.wire_id}
                    field.receipts[task.pulse] = number, targets
                    if task.pulse == field.index:
                        field.last_targets = targets
            if field.index == len(field.timers) and not field.pending:
                player.combat.fields.remove(field)


async def tick(world, player, now, *, cross_player=True):
    combat = player.combat
    for field in list(combat.fields):
        row, cast = field.row, field.cast
        elapsed = now - field.start
        lifetime = float(row.get('lifetime') or 0)
        if combat.dead or cast.epoch != player.view.epoch or elapsed >= lifetime:
            field.pending.clear()
            combat.fields.remove(field)
            continue
        _update_movement(world, player, field)
        if field.index >= len(field.timers):
            if not field.pending:
                combat.fields.remove(field)
            continue
        timers = field.timers
        while (field.index < len(timers)
               and elapsed + 1e-9 >= timers[field.index]):
            # magic_field/component/trigger.py:457 schedules the difference
            # between consecutive entries, not the sum of the delays.
            await fire_due(world, player, field, now)

    if cross_player and any(zone.pending for zone in combat.fields):
        # Compatibility for callers driving a complete tick themselves.
        # Never acquire a second lock under an existing character lock.
        held = player.lock.locked()
        if held:
            player.lock.release()
        try:
            await dispatch_pending(world, player, now, skip_busy=True)
        finally:
            if held:
                await player.lock.acquire()
