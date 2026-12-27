"""Server-only draft FSM for the five TW dungeon bosses (P3-A).

Client evidence: Monster.rpc_skill_notify(skill_id) reads boss_skill_tips_info and
Avatar.rpc_boss_stage_changed(boss_no, is_pre, stage_no) reads
boss_stage_change_tips_info. Skills, hit geometry, multipliers, buffs and magic
fields come from the TW 63.1.1.79 tables. The client archive ships no server FSM
script, so when and at whom a boss casts is a server draft.
"""
from dataclasses import dataclass, field, replace
import math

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
    # hit_points carry no timing, so later cues of one skill follow at this step.
    hit_spacing=0.3,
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
    follow: str = ''         # '', 'caster' or 'target'
    index: int = 0


@dataclass(slots=True)
class BossState:
    stage: int = 1
    announced: int = 1
    skill_cds: dict = field(default_factory=dict)
    rotation_idx: int = 0
    basic_idx: int = 0
    queued: list = field(default_factory=list)
    active_fields: list = field(default_factory=list)
    pending_hits: list = field(default_factory=list)
    epoch: int = 0

    def reset(self):
        self.stage = self.announced = 1
        self.rotation_idx = self.basic_idx = 0
        self.skill_cds.clear()
        self.queued.clear()
        self.active_fields.clear()
        self.pending_hits.clear()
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
    # An area-less row can only strike the target its creator attached it to.
    if not timers or (_area(row) is None and not target):
        return
    body, follow = mob.body, ''
    if target:
        if row.get('movement') == 2:
            follow = 'target'
    else:
        center = center or _offset_center(row, body.position, body.yaw)
        if row.get('movement') == 4:
            follow = 'caster'
    state.active_fields.append(BossField(
        skill_id, row, start, timers, lifetime, center, body.yaw, target, follow))
    if row.get('cs_start_time') == -1.0:
        # Draft: the flight leaves its ground fire at the far end of its box.
        x, y, z = center
        end = (x + math.sin(body.yaw) * row['length'], y,
               z + math.cos(body.yaw) * row['length'])
        for number in row['cs_no']:
            _add_field(tw, state, skill_id, tw.get('magic_fields', f'{number}_1'),
                       start + lifetime, mob, center=end)


def _spawn_fields(tw, state, skill, mob, now, aggro, victims):
    from .dungeon import boss_fields
    skill_id, offset = skill['id'], 0.0
    body = mob.body
    pid = aggro.session.entity.wire_id
    for number in SKILL_MAGIC_FIELDS.get(skill_id, ()) or boss_fields(skill_id):
        row = tw.get('magic_fields', f'{number}_1')
        if row.get('cs_no') and not row.get('use_skill_num'):
            # Draft: a creator gives each nearby member at most one copy.
            count = row.get('cs_num')
            if not positive(count):
                continue
            reach = row.get('radius')
            near = [p for p in sorted(victims, key=lambda p: p is not aggro)
                    if not reach or math.dist(p.actor.body.position, body.position) <= reach]
            for wave in skill.get('magic_start_times') or (0.0,):
                for child, player in zip(row['cs_no'][:count], near):
                    _add_field(tw, state, skill_id, tw.get('magic_fields', f'{child}_1'),
                               now + wave, mob, player.session.entity.wire_id)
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
            attached = pid if row.get('center') in (2, 5, 6) else b''
            _add_field(tw, state, skill_id, row, now + offset, mob, attached)
        if skill_id in _CHAINED:
            offset += row.get('lifetime') or 0


def _members(world, inst):
    result = []
    for pid in list(inst.members):
        if pid in inst.departed:
            continue
        player = world.dungeons._online_player(inst, pid)
        if (player is not None and player.session.state == 'IN_GAME' and not player.pending
                and player.actor.body.spaceno == inst.spaceno
                and world.dungeons.instance_for_player(player) is inst):
            result.append(player)
    return result


def _victims(world, inst, hit):
    alive = [p for p in _members(world, inst) if not p.combat.dead]
    if hit.locked_in or hit.area is None:
        return [p for p in alive if p.session.entity.wire_id == hit.target]
    return [p for p in alive if in_area(world.tw, hit.origin, hit.yaw, hit.area, p.actor)]


async def resolve(world, inst, mob, now, holder=None):
    """Land due hits. `holder` is locked by the caller; busy allies wait a tick."""
    from .battle_hits import monster_hit
    body, state = mob.body, mob.body.boss_state
    due = sorted((h for h in state.pending_hits if h.due <= now), key=lambda h: h.due)
    state.pending_hits = [h for h in state.pending_hits if h.due > now]
    epoch = state.epoch
    for hit in due:
        skill = world.tw.get('skill', f'{hit.skill_id}_1')
        for order, player in enumerate(_victims(world, inst, hit)):
            index = hit.index if hit.locked_in else order
            if state.epoch != epoch or body.died is not None:
                return
            if player is holder:
                await monster_hit(world, player, mob, skill, hit.point, now, index=index)
            elif player.lock.locked():
                state.pending_hits.append(replace(
                    hit, target=player.session.entity.wire_id, locked_in=True,
                    index=index))
            else:
                try:
                    async with player.lock:
                        if (state.epoch == epoch and body.died is None
                                and player.actor.body.spaceno == inst.spaceno
                                and world.players.get(player.actor.guid) is player
                                and not player.combat.dead):
                            await monster_hit(world, player, mob, skill, hit.point, now,
                                              index=index)
                except (ConnectionError, OSError, TimeoutError, MoveError, ValueError) as exc:
                    player.session.log('protocol', event='boss_hit_failed',
                                       skill=hit.skill_id, error=type(exc).__name__)


async def _notify(world, inst, mob, skill_id, holder):
    message = mob.entity.rpc('rpc_skill_notify', skill_id)

    async def send(player):
        async with movement_delivery(player.session):
            await player.session.conn.send(*message)

    for player in _members(world, inst):
        if mob.guid not in player.view.members:
            continue
        try:
            if player is holder or player.lock.locked():
                await send(player)
            else:
                async with player.lock:
                    await send(player)
        except (ConnectionError, OSError, TimeoutError, MoveError):
            if player is holder:
                raise


async def boss_strike(world, player, mob, now):
    """Cast one scheduled skill. The caller holds `player.lock`."""
    from .battle_hits import _apply
    inst = instance_of(world, player, mob)
    tw, body = world.tw, mob.body
    update_stage(mob)
    state = body.boss_state
    skill = tw.get('skill', f'{choose_skill(tw, mob, now)}_1')
    skill_id = skill['id']
    victims = [p for p in _members(world, inst) if not p.combat.dead]
    aggro = next((p for p in victims if p.actor.entity.wire_id == body.target), player)
    pid = aggro.session.entity.wire_id

    points = skill_points(tw, skill_id)
    spacing = SERVER_DRAFT_FSM_SCHEDULE['hit_spacing']
    busy = max(skill.get('common_cd') or 0, skill.get('cd') or 0,
               sum(skill.get('segment_times') or ()), spacing * len(points),
               *(skill.get('magic_start_times') or ()))
    body.next_attack, body.sequence = now + busy, body.sequence + 1
    if skill_id in tw.rows['boss_skill_tips_info']:
        await _notify(world, inst, mob, skill_id, player)
    mob.sync(sync_event('ServerSkill'), [body.sequence, skill_id, body.yaw,
                                         [aggro.actor.entity.wire_id], [], 0,
                                         list(body.position)])

    for number, point in enumerate(points):
        if point.get('csw_no'):
            from .dungeon import summon_boss_wave
            summon_boss_wave(world, inst, mob, point, aggro)
        _apply(tw, body.effects, point, 1, 0, now, body.point.scene, True, body.point.innate)
        if not (point.get('damage_pct')
                or any(b.get('target') == 2 for b in point.get('buffs') or ())):
            continue
        # center_type 2 is centred on the target's position at cast time.
        origin = aggro.actor.body.position if point.get('center_type') == 2 else body.position
        area = point if point.get('area_type') in (2, 3, 4, 5) else None
        state.pending_hits.append(PendingBossHit(
            now + number * spacing, skill_id, point, area, tuple(origin), body.yaw, pid))
    body.publish(mob)
    _spawn_fields(tw, state, skill, mob, now, aggro, victims)
    await resolve(world, inst, mob, now, holder=player)
    await finish(world, player)


def _advance_fields(world, inst, mob, now):
    body, state = mob.body, mob.body.boss_state
    members = {p.session.entity.wire_id: p for p in _members(world, inst)}
    for zone in list(state.active_fields):
        if now < zone.start:
            continue
        row, elapsed = zone.row, now - zone.start
        owner = members.get(zone.target)
        if zone.follow == 'caster':
            zone.yaw = body.yaw
            zone.center = _offset_center(row, body.position, body.yaw)
        elif zone.target and (zone.center is None or zone.follow == 'target'):
            if owner is None:
                state.active_fields.remove(zone)
                continue
            zone.center = _offset_center(row, owner.actor.body.position, zone.yaw)
        damage = min(1.0, row.get('use_skill_num_per') or 0)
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
                    now, zone.skill_id, cue, _area(row), zone.center, yaw, zone.target))
        if elapsed >= zone.lifetime or zone.index == len(zone.timers):
            state.active_fields.remove(zone)


async def tick(world, inst, now):
    """Advance delayed cues and magic fields of every engaged boss."""
    from .b1_equip_combat import tick_bosses
    tick_bosses(world.tw, inst, now)
    for mob in list(inst.boss_actors.values()):
        body = mob.body
        if body.boss_state is None:
            continue
        if body.died is not None or body.retired or body.returning:
            body.boss_state.reset()
            continue
        _advance_fields(world, inst, mob, now)
        await resolve(world, inst, mob, now)


def instance_of(world, player, mob):
    """The dungeon instance whose private boss this is, else None."""
    dungeons = getattr(world, 'dungeons', None)
    if dungeons is None or _plan(mob.template) is None:
        return None
    inst = dungeons.instance_for_player(player)
    if inst is not None and inst.monsters.get(mob.guid) is mob:
        return inst
