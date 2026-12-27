"""TW 63.1.1.79 boss magic fields, visual subscriptions only. server-only draft.

net/entities/magic_field:27–48 resolves No + level and removes the local
model on AOI exit. common/property_define/magic_field/__init__:34–55 and
common_prop/owner_info:19–20,49–52 define the public field and owner keys.
These never enter the avatar's field registry or accept client hit reports.
"""
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.p12_combat_dungeon import MAGIC
from .visibility import Actor, Stationary


def _pose(zone):
    # MagicField:151–156,184–186,317,870–881,939–968. Only ground anchors
    # add magic_offset again, without yaw, before the client ground query.
    row, pos = zone.row, zone.center
    offset = row.get('magic_offset')
    if offset and row.get('center') in (5, 6) and row.get('client_offset_yaw') != 1:
        pos = tuple(value - delta for value, delta in zip(pos, offset, strict=True))
    return Stationary(pos, zone.yaw)


def _projection(mob, zone, now):
    # tag_consts:20 TAG_MONSTER. Movement:72–94 attaches to target / creator
    # and :455–480 uses target_id and seq_id for the homing animation.
    # MagicField:775–810 starts a fresh local lifetime on each AOI creation.
    # check_arbiter:783 tests membership, so no player can arbitrate a boss.
    owner = mob.entity.wire_id
    return dict(No=zone.row['no'], level=zone.row['level'], skill_id=zone.skill_id,
                seq_id=zone.seq_id, owner_id=owner, creator_id=owner, target_id=zone.target,
                owner_tag=4, owner_data={'id': owner, 'tag_value': 4},
                create_time=float(zone.start), lifetime=float(zone.start + zone.lifetime - now),
                arbiter={'arbiters': [], 'curr_id_manager': {}})


def candidates(world, inst, player):
    """One identity per cast across the copy, one remaining lifetime per join."""
    cache = inst.objects.fields
    if inst.destroyed or not inst.flow or inst.flow.ended:
        cache.clear()
        return
    now = getattr(world.dungeons, 'clock', time.time)()
    active = {}
    for mob in inst.monsters.values():
        body = mob.body
        state = body.boss_state
        if not state or body.died is not None or body.retired or body.returning:
            continue
        for zone in state.active_fields:
            if zone.center is not None and zone.start <= now < zone.start + zone.lifetime:
                active[mob.guid, state.epoch, zone.seq_id] = mob, zone
    # Prune across all rooms. A parent's tick must not retire a child's ID.
    for key in cache.keys() - active.keys():
        del cache[key]
    pid = player.session.entity.wire_id
    if (not active or player.pending or player.session.state != 'IN_GAME'
            or pid not in inst.members_in_space
            or world.dungeons.instance_for_player(player) is not inst):
        return
    scene = player.actor.body.spaceno
    for key, (mob, zone) in active.items():
        if mob.body.point.scene != scene or inst.flow.room_owners.get(mob.guid, pid) != pid:
            continue
        if key not in cache:
            cache[key] = world.app.entity('MagicFieldEntity', new_id())
        entity = cache[key]
        member = player.view.members.get(entity.guid)
        if member is None:
            props = Properties(entity.guid, MAGIC, 1, _projection(mob, zone, now))
            yield Actor(entity, props, _pose(zone), template=zone.row['no'], instance_wide=True)
        else:
            # Visibility compares actor identity and emits position-only updates.
            member.actor.body = _pose(zone)
            yield member.actor
