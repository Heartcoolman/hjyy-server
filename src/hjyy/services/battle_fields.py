"""TW Yunmeng 320 target-anchored field. Only server timers can land its pulses."""
from dataclasses import dataclass

from .battle_math import within
from .combat import Cast, _visible_target, visible


@dataclass(slots=True)
class Field:
    cast: Cast
    row: object
    center: tuple
    start: float
    index: int = 0
    reduced: bool = False


def create(world, player, data, now):
    # MFCreateNetInfo._attrs_: use only No, level, target and the actual combo.
    # The owner, creator, centre, pulse times and outcomes all come from the server.
    combat = player.combat
    cast = combat.cast
    if (not cast or combat.dead or cast.epoch != player.view.epoch or now >= cast.expiry
            or type(data) is not list or len(data) != 15 or data[1] not in (320001, b'320001_1')
            or type(data[2]) is not int or data[2] != 1 or type(data[13]) is not int
            or data[13] != cast.row['id'] or type(data[8]) is not bytes):
        return 'invalid_magic_field'
    row = world.tw.get('magic_fields', '320001_1')
    # common/consts/magic_field: ANCHOR_TARGET=2, MOVE_STATIC=1.
    if (row['no'] != 320001 or row['use_skill_num'] != cast.row['id']
            or row['center'] != 2 or row['movement'] != 1 or row['id'] in cast.points):
        return 'unmatched_magic_field'
    target = data[8] or cast.target
    if (not target or cast.target and cast.target != target
            or not _visible_target(world, player, target, cast.row)):
        return 'invalid_magic_target'
    actor = visible(world, player, target)
    cast.points.add(row['id'])
    combat.fields.append(Field(cast, row, actor.body.position, now))


async def tick(world, player, now):
    from .battle_hits import strike
    combat = player.combat
    for field in list(combat.fields):
        row, cast = field.row, field.cast
        elapsed = now - field.start
        if combat.dead or cast.epoch != player.view.epoch or elapsed >= row['lifetime']:
            combat.fields.remove(field)
            continue
        timers = row['interval_list']
        while field.index < len(timers) and elapsed >= timers[field.index]:
            # magic_field/component/trigger.py:457 schedules the difference
            # between consecutive entries, not the sum of the delays.
            field.index += 1
            targets = []
            for member in player.view.members.values():
                mob = member.actor
                if (mob.entity.kind == 'Monster' and not mob.body.resolving
                        and visible(world, player, mob.entity.wire_id) is mob
                        and within(field.center, mob.body.position, row['radius'], row['height'])):
                    targets.append(mob)
            if not targets:
                continue
            point = dict(skill_id=cast.row['id'], field=row, sid=row['id'],
                         damage_pct=row['use_skill_num_per'])
            await strike(world, player, targets, cast, point, now)
            # skill[320_1].des_show and magic_fields.reduce_cd_*: first boss hit.
            if not field.reduced and any(m.body.point.template['base_type'] == 'BOSS' for m in targets):
                field.reduced = True
                reduction = row['reduce_cd_time'][0]
                if combat.pending_cd == cast.main:
                    combat.duration = max(0, combat.duration - reduction)
                elif cast.main in combat.deadlines:
                    combat.deadlines[cast.main] -= reduction
        if field.index == len(timers):
            combat.fields.remove(field)
