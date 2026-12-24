"""Sect founding, renaming, callbacks and entry. server-only draft.

Tables: gameplay_opening_btn_rule['zongmen'] level 64 (same row as gameplay_opening_rule[146]);
zongmen_building_misc[1] create_resource=(114108,), free_change_times=1, change_name_fee=500,
change_name_fee_type=0, forbid_scene=(106,107); rewards[114108]; zongmen_scene_birth_conf rows use
space_no 90292, whose scene_info entrance is the arrival point.

Client evidence:
- imp_zongmen rpc_zongmen_create_zongmen_back / change_name_back (e_c, back_rpc, info) rebuild the
  object from info {'__cc_zid__', '__cc_zongmen__'}; back_rpc is unused.
- property_define/avatar/zongmen.py _make_new_zongmen_raw_data gives the raw shape. base.zid is the
  sect id and buildings 1 and 4 start at level 1.
- zongmen_name.py: 1..6 characters, each within U+4E00..U+9FA5; a paid rename needs
  free_modify_name_time >= free_change_times and costs diamonds. Its sensitive-word SDK check is
  client only and is not reproduced. Which errcode a non-Chinese name gets is an inference.

Unknown and left fixed: sect seq numbering (0) and birth slot allocation (lowest birth conf id).
"""
import time
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.sync.schema import View
from hjyy.sync.zongmen import OBJ, ROOT, building_levels, disciple_levels, initialize
from . import chapter, zongmen_buildings as buildings, zongmen_tasks as tasks
from .zongmen_buildings import Refused

UPGRADE_DONE = 'e_zongmen_build_upgrade_done'  # zongmen_building_consts
NAME_LIMIT = 6


def opening_level(tw):
    return tw.rows['gameplay_opening_btn_rule']['zongmen']['level']


def check_name(name):
    if type(name) is not str or not 1 <= len(name) <= NAME_LIMIT:
        raise Refused(buildings.ERR_NAME_LENGTH, 'name_length')
    if not all('\u4e00' <= char <= '\u9fa5' for char in name):
        raise Refused(buildings.ERR_ZONGMEN_NAME_SENSITIVE, 'name_characters')


def create(state, tw, name, *, hostnum, owner_name, now, zid, space_id, normal_items):
    """Found the sect, grant create_resource and offer the first phase, all on one document."""
    initialize(state, tw)
    if state['base']['level'] < opening_level(tw):
        raise Refused(buildings.ERR_LOW_LEVEL_CREATE_ZONGMEN, 'low_level')
    if state[ROOT]['has_zongmen'] or state[OBJ]:
        raise Refused(buildings.ERR_ZONGMEN_ALREADY_HAS_ZONGMEN, 'already_has')
    check_name(name)
    config = buildings.misc(tw)
    obj = state[OBJ] = dict(
        zid=zid, space_id=space_id, name=name, owner_name=owner_name, hostnum=hostnum, seq=0,
        ts=now, free_modify_name_time=0, space_idx=min(tw.rows['zongmen_scene_birth_conf']),
        buildings={1: {'level': 1}, 4: {'level': 1}},
        stock=dict.fromkeys(config['link_money_type'], 0), disciples={})
    state[ROOT].update(has_zongmen=1, zongmen_create_ts=now,
                       zongmen_building=building_levels(obj),
                       zongmen_disciple=disciple_levels(obj))
    for reward in config['create_resource']:
        tasks.grant(state, tw, reward, normal_items)
    offered = tasks.offer(state, tw)
    tasks.mark(state, tw)
    return {'offered': offered}


def _spend_diamonds(base, amount):
    # Same order as services/potential: bound diamonds (free_diamond) first.
    free, paid = base.get('free_diamond', 0), base.get('diamond', 0)
    if free + paid < amount:
        raise Refused(buildings.ERR_LACK_YUANBAO, 'lack_diamonds')
    used = min(free, amount)
    base['free_diamond'] = free - used
    base['diamond'] = paid - (amount - used)


def rename(state, tw, name, client_free):
    """The server decides whether this is free. A client that expects free is never charged."""
    obj = buildings.sect(state)
    check_name(name)
    if name == obj['name']:
        raise Refused(buildings.ERR_ZONGMEN_NAME_DUPLICATION, 'same_name')
    config = buildings.misc(tw)
    if obj['free_modify_name_time'] >= config['free_change_times']:
        if client_free:
            raise Refused(None, 'stale_free_flag')
        if config['change_name_fee_type'] != 0:
            raise Refused(None, 'unverified_fee_type')
        _spend_diamonds(state['base'], config['change_name_fee'])
    obj['name'] = name
    obj['free_modify_name_time'] += 1


def info(tw, obj, codec):
    """The callback dictionary. The full raw object is sent every time."""
    zid = codec.wire(bytes.fromhex(obj['zid']))
    raw = {
        'base': {key: obj[key] for key in
                 ('name', 'hostnum', 'seq', 'ts', 'owner_name', 'free_modify_name_time')},
        'zid': zid,
        'space': {'space_idx': obj['space_idx']},
        'season_info': {'end_season_ts': 0},
        'stub_data': {'last_online_ts': 0, 'resource_task': [], 'xunlong_resource_task': [],
                      'qiecuo_update_ts': 0, 'xingxia_update_ts': 0},
        'buildings_info': buildings.buildings_info(tw, obj),
    }
    if obj['disciples']:
        raw['disciples_info'] = {f'disciple_{no}': dict(value)
                                 for no, value in obj['disciples'].items()}
    return {'__cc_zid__': zid, '__cc_zongmen__': raw}


def player_info(world, player):
    """Callback dictionary for a founded sect, else None.

    Also the body the controller needs for rpc_zongmen_pull_stub_data_back after a relogin.
    """
    if not player.actor.properties.has_root(OBJ):
        return None
    obj = player.actor.properties.snapshot_root(OBJ, View.STORE)
    return info(world.tw, obj, world.app.codec) if obj else None


def new_ids():
    return new_id().hex(), new_id().hex()


async def commit(world, player, change, *, extra_commit=None):
    """Run `change(state)` under the held character lock.

    It is tried on a detached copy first, so an ordinary refusal never reaches the checkpoint.
    """
    change(player.actor.properties.snapshot(View.STORE))
    result = {}

    def apply(state):
        result.update(change(state) or {})
        return b'zongmen'

    receipt = await world.change_locked(player, uuid4().hex, apply, extra_commit=extra_commit)
    return receipt, result


async def publish(world, player, receipt, result, modified=()):
    """Send the owner projection, then announce new and newly completed task instances."""
    offered = result.get('offered', [])
    for tid, number in offered:
        await chapter.notify_locked(world, player, receipt, tid, number, chapter.INSERT)
    fresh = {tid for tid, _ in offered}
    for tid, number in modified:
        if tid not in fresh:
            await chapter.notify_locked(world, player, receipt, tid, number, chapter.MODIFY,
                                        keys=(tasks.TASK_FIELD,))
    await world.flush_owner(player)
    await world.app.db.delivered(receipt)


def building_reply(event, code, data=None, **paras):
    """back_zongmen_building(data). The client reads err_code, event, data and paras.paras."""
    return {'err_code': code, 'event': event, 'data': data,
            'paras': {'paras': paras.pop('params', {}), **paras}}


async def settle_locked(world, player, now=None):
    """Complete elapsed upgrades and push one upgrade_done callback per building."""
    if not player.actor.properties.has_root(OBJ):
        return []
    now = int(time.time()) if now is None else now
    obj = player.actor.properties.snapshot_root(OBJ, View.STORE)
    if not buildings.due(world.tw, obj, now):
        return []

    def change(state):
        finished = buildings.finalize(state, world.tw, now)
        return {'finished': finished, 'modified': tasks.mark(state, world.tw)}

    receipt, result = await commit(world, player, change)
    await publish(world, player, receipt, result, result['modified'])
    body = player_info(world, player)
    for number in result['finished']:
        await player.session.reply('back_zongmen_building', building_reply(
            UPGRADE_DONE, buildings.ERR_OK, {**body, 'building_no': number}, building_no=number))
    return result['finished']


async def tick_locked(world, player, now=None):
    """For the controller's world watch, called under player.lock. `now` is wall-clock seconds."""
    if not player.pending:
        await settle_locked(world, player, now)


async def enter_space(world, player):
    """Visit the sect map. The persistent character stays on its home map."""
    props = player.actor.properties
    obj = props.snapshot_root(OBJ, View.STORE) if props.has_root(OBJ) else {}
    if not obj:
        raise Refused(buildings.ERR_ZONGMEN_NO_ZONGMEN_DATA, 'no_zongmen')
    tw = world.tw
    space = tw.rows['zongmen_scene_birth_conf'][obj['space_idx']]['space_no']
    source = player.actor.body.spaceno
    if source == space:
        raise Refused(None, 'already_there')
    space_type = tw.rows['scene_info'].get(source, {}).get('space_type')
    if space_type in buildings.misc(tw)['forbid_scene'] or world.visits.is_dungeon(source):
        raise Refused(None, 'forbidden_scene')
    if not player.travel or space in player.session.missing_maps:
        raise Refused(None, 'travel_unavailable')
    if player.combat.dead or props.snapshot_root('attr', View.OWNER)['HP'] <= 0:
        raise Refused(None, 'dead')
    entry = world.scenes.entrance(space)
    await world.visits.story_transfer(
        player, space, entry['entrance'], float(entry['yaw'] or 0.0), 'zongmen',
        space_id=world.app.codec.wire(bytes.fromhex(obj['space_id'])))
