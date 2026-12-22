"""TW Yunmeng skill areas. See docs/tw_magic_fields.md."""
from dataclasses import dataclass
import math

from . import battle_effects
from .battle_math import within
from .battle_range import collision_radius
from .combat import Cast, _visible_target, finish, visible
from .tables import positive


# zongpai_skills_dec[324201,323201,323101].mf_replace. An ordinary cast
# gets only the placeholder. The client cannot choose a specialization.
_PLACEHOLDERS = {324001: 324, 323004: 323}
_REPLACEMENTS = {324002, 323005, 323006}
_OWNER_AREAS = {323003: 3046, 323007: 540231}


@dataclass(slots=True)
class Field:
    cast: Cast
    row: object
    center: tuple
    start: float
    timers: tuple
    index: int = 0
    reduced: bool = False


def create(world, player, data, now):
    if type(data) is not list or len(data) != 15 or type(data[8]) is not bytes:
        return 'invalid_magic_field'
    number = data[1]
    if type(number) is bytes and number.endswith(b'_1') and len(number) <= 12 and number[:-2].isdigit():
        number = int(number[:-2])
    if not positive(number):
        return 'invalid_magic_number'
    row = world.tw.rows['magic_fields'].get(f'{number}_1')
    if not row or row.get('no') != number:
        return 'unknown_magic_field'
    error = _register(world, player, row, data, now)
    if error:
        # Log catalog numbers only. Never record arbitrary IDs, coordinates or raw requests.
        player.session.log('protocol', event='magic_field_rejected', field_no=row['no'], reason=error)
    return error


def _register(world, player, row, data, now):
    combat = player.combat
    cast = combat.cast
    if not cast or combat.dead or cast.epoch != player.view.epoch or now >= cast.expiry:
        return 'inactive_magic_cast'
    if type(data[2]) is not int or data[2] != 1 or row.get('level') != 1:
        return 'invalid_magic_level'
    if not positive(data[13]) or data[13] != cast.row['id']:
        return 'invalid_magic_combo'
    number = row['no']
    if number in _REPLACEMENTS:
        return 'unavailable_magic_replacement'
    if row['id'] in cast.points:
        return 'duplicate_magic_field'
    if data[8] and cast.target and cast.target != data[8]:
        return 'invalid_magic_target'
    if number in _PLACEHOLDERS:
        if (cast.row['id'] != _PLACEHOLDERS[number] or row.get('use_skill_num')
                or row.get('buffs') or row.get('damage_calc_type')):
            return 'unmatched_magic_field'
        # E.g. 324 heals only at hit point 32401. Never schedule a second heal.
        cast.points.add(row['id'])
        return
    if number not in (320001, 323001) and number not in _OWNER_AREAS:
        return 'unsupported_magic_field'
    if row['movement'] != 1 or row['type'] != 2:
        return 'unmatched_magic_field'
    if number in _OWNER_AREAS:
        # BUFF_TARGET_ATTACKER_HITTER: only the caster inside the area.
        buffs = row.get('buffs', ())
        if (cast.row['id'] != 323 or row.get('damage_calc_type') != 4 or len(buffs) != 1
                or buffs[0]['no'] != _OWNER_AREAS[number] or buffs[0]['target'] != 12
                or buffs[0]['percent'] != 10000 or not row.get('is_ignore_include_self')):
            return 'unmatched_magic_field'
    elif (row['use_skill_num'] != cast.row['id'] or row['target_party'] != (0,)
          or row['damage_calc_type'] != 2):
        return 'unmatched_magic_field'
    if number == 320001:
        if row['center'] != 2 or row['js_type'] != 3:
            return 'unmatched_magic_field'
        target = data[8] or cast.target
        if not target or not _visible_target(world, player, target, cast.row):
            return 'invalid_magic_target'
        center = visible(world, player, target).body.position
        timers = row['interval_list']
    else:
        if row['center'] != 1 or row['js_type'] != 1 or row['interval'] <= 0:
            return 'unmatched_magic_field'
        # MagicField._cal_position:939 rotates the offset around its owner.
        x, y, z = player.actor.body.position
        right, up, forward = row['magic_offset']
        yaw = player.actor.body.yaw
        c, s = math.cos(yaw), math.sin(yaw)
        center = x + right * c + forward * s, y + up, z + forward * c - right * s
        # MFTriggerTick.enter_world:59 fires immediately. The lifetime timer
        # is registered first, so the expiry boundary is excluded.
        interval = row['interval']
        timers = tuple(i * interval for i in range(math.ceil(row['lifetime'] / interval)))
    cast.points.add(row['id'])
    combat.fields.append(Field(cast, row, center, now, timers))


def _inside(world, field, actor):
    row = field.row
    return within(field.center, actor.body.position,
                  row['radius'] + collision_radius(world.tw, actor), row['height'])


async def _owner_tick(world, player, field, now):
    if not _inside(world, field, player.actor):
        return
    combat = player.combat
    effect, = field.row['buffs']
    updated = combat.effects.copy()
    battle_effects.apply(updated, world.tw, effect['no'], now, player.actor.body.spaceno,
                         level=effect['level'], duration=effect['duration'], battle=combat.in_battle)
    receipt = await combat.commit(world, player, effects=updated)
    if receipt:
        await finish(world, player, receipt)


async def tick(world, player, now):
    from .battle_hits import strike
    combat = player.combat
    for field in list(combat.fields):
        row, cast = field.row, field.cast
        elapsed = now - field.start
        if combat.dead or cast.epoch != player.view.epoch or elapsed >= row['lifetime']:
            combat.fields.remove(field)
            continue
        timers = field.timers
        while field.index < len(timers) and elapsed >= timers[field.index]:
            # magic_field/component/trigger.py:457 schedules the difference
            # between consecutive entries, not the sum of the delays.
            field.index += 1
            if row['no'] in _OWNER_AREAS:
                await _owner_tick(world, player, field, now)
                continue
            targets = []
            for member in player.view.members.values():
                mob = member.actor
                if (mob.entity.kind == 'Monster' and not mob.body.resolving
                        and visible(world, player, mob.entity.wire_id) is mob
                        and _inside(world, field, mob)):
                    targets.append(mob)
            if not targets:
                continue
            # target_checker.sort_targets:16 puts the locked target first.
            targets.sort(key=lambda mob: mob.entity.wire_id != cast.target)
            point = dict(skill_id=cast.row['id'], field=row, sid=row['id'],
                         damage_pct=row['use_skill_num_per'], buffs=row.get('buffs', ()))
            if await strike(world, player, targets, cast, point, now):
                continue
            # skill[320_1].des_show and magic_fields.reduce_cd_*: first boss hit.
            if (not field.reduced and row.get('reduce_cd_skill') == (cast.main,)
                    and any(m.body.point.template['base_type'] == 'BOSS' for m in targets)):
                field.reduced = True
                reduction = row['reduce_cd_time'][0]
                if combat.pending_cd == cast.main:
                    combat.duration = max(0, combat.duration - reduction)
                elif cast.main in combat.deadlines:
                    combat.deadlines[cast.main] -= reduction
        if field.index == len(timers):
            combat.fields.remove(field)
