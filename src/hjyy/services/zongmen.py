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

Season (zongmen_draw_card_consts get_season_data / get_season_id): the season group comes from
host_to_zongmeng_season_data_id[hostnum].id_list, saiji is zong_men_season_data[group].phase_num
and open_time counts refresh days from start_time, plus one. Local host 1001 is not in that table
(the client then uses saiji 1, open_time 1) and the 2024 window up to clear_time has passed, so both
cases take SERVER_DRAFT_POLICY. Locked rows are never changed. The extra season_info keys sent by
pull_stub_data are a server draft: the client reads only end_season_ts.

disciples_info follows imp_zongmen_disciple set_disciple_info. Slot entries are
[zongmen_skill id, level] (SkillPanel.update looks the id up in zongmen_skill) and the extra
'skill_info' key is {zongmen_skill id: sect level}. disciple_attrs and disciple_prop_misc come
from the same TW archive.

Unknown and left fixed: sect seq numbering (0) and birth slot allocation (lowest birth conf id).
"""
from datetime import datetime, timedelta
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

from hjyy.protocol.entity_id import new_id
from hjyy.sync.schema import View
from hjyy.sync.zongmen import OBJ, ROOT, building_levels, disciple_levels, initialize
from hjyy.sync.zongmen_draw import BAG, SKILLS
from hjyy.sync import b2_zongmen as sect_fields
from . import chapter, zongmen_buildings as buildings, zongmen_tasks as tasks
from .zongmen_buildings import Refused

UPGRADE_DONE = 'e_zongmen_build_upgrade_done'  # zongmen_building_consts
NAME_LIMIT = 6
TW_ZONE = ZoneInfo('Asia/Taipei')
SERVER_DRAFT_POLICY = {'season_group': 10, 'saiji': 1, 'open_time': 1}
STATE_IDLE, STATE_IN_WORK = 0, 2  # zongmen disciple states


def clock():
    """One wall clock for work, recruitment, building and disciple commands."""
    return int(time.time())


def _season_day(tw, stamp):
    hour, minute, second = tw.rows['refresh_config'][1]['default_refresh_time']
    return (datetime.fromtimestamp(stamp, TW_ZONE)
            - timedelta(hours=hour, minutes=minute, seconds=second)).date()


def active_season(tw, hostnum, now):
    """{'season_group', 'saiji', 'open_time', 'source'} for this server at `now`."""
    row = tw.rows['host_to_zongmeng_season_data_id'].get(hostnum)
    for group in row['id_list'] if row else ():
        data = tw.rows['zong_men_season_data'][group]
        start, end = (int(datetime(*data[key], tzinfo=TW_ZONE).timestamp())
                      for key in ('start_time', 'clear_time'))
        if start <= now < end:
            # The client adds 100 seconds to a full start_time before counting days.
            days = (_season_day(tw, now) - _season_day(tw, start + 100)).days
            return {'season_group': group, 'saiji': data.get('phase_num', 1),
                    'open_time': max(days, 0) + 1, 'source': 'table'}
    return {**SERVER_DRAFT_POLICY, 'source': 'server_draft'}


def attr_point(misc, level):
    """get_disciple_attr_point: the points of the highest reached ATTR_POINT threshold."""
    return next((point for threshold, point in reversed(misc['ATTR_POINT'])
                 if level >= threshold), 0)


def disciple_info(tw, no, record, *, state=STATE_IDLE, now=0):
    """One disciples_info['disciple_<no>'] entry."""
    level = record['level']
    row = tw.rows.get('disciple_attrs', {}).get(no)
    misc = tw.rows.get('disciple_prop_misc', {}).get(1)
    potential = dict(record.get('potential', {}))
    skills = {slot: [entry['skill_id'], entry['level']]
              for slot, entry in record.get('skills', {}).items()}
    stars = {0: record['star']} if record.get('star') else {}
    if record.get('passive_id'):
        stars['passive_id'] = record['passive_id']
    out = {'level': level, 'exp': record.get('exp', 0), 'potential_plan': potential,
           'skills': skills, 'stars_info': stars, 'state': state, 'attrs': {},
           'last_update_ts': now, 'book_data': {'use_book': {}, 'book_exp_data': {}}}
    if misc:
        out['total_potential_point'] = attr_point(misc, level) - sum(potential.values())
        out['mood'] = misc.get('base_motion', 100)
    if row:
        for slot, column in enumerate(('skill', 'skill_1')):
            skills.setdefault(slot, [row.get(column, 0), 1])
        out['attrs'] = {'POWER': row['POWER'], 'MORALE': row['MORALE'], 'HP': row['HP_MAX'],
                        'SS': 0}
    return out


def disciples_info(tw, obj, skills=None, now=0):
    working = {no for building in obj.get('buildings', {}).values()
               for no in building.get('worker', {})}
    out = {f'disciple_{no}': disciple_info(tw, no, record, now=now,
                                           state=STATE_IN_WORK if no in working else STATE_IDLE)
           for no, record in obj.get('disciples', {}).items()}
    if skills:
        out['skill_info'] = {no: entry['level'] for no, entry in skills.items()}
    return out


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
        stock=dict.fromkeys(config['link_money_type'], 0), disciples={}, recruit_count=0)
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


def info(tw, obj, codec, *, skills=None, now=None, bag=None):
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
    now = clock() if now is None else now
    if obj['disciples']:
        raw['disciples_info'] = disciples_info(tw, obj, skills, now)
    sect_fields.project(raw, tw, obj, now, bag)
    return {'__cc_zid__': zid, '__cc_zongmen__': raw}


def pull_stub_data(tw, obj, codec, reason, *, skills=None, now=None, bag=None):
    """rpc_zongmen_pull_stub_data_back info. zongmen_pull_data_with_reason reads __para__.reason."""
    now = clock() if now is None else now
    body = info(tw, obj, codec, skills=skills, now=now, bag=bag)
    season = active_season(tw, obj['hostnum'], now)
    body['__cc_zongmen__']['season_info'].update(
        {key: season[key] for key in ('season_group', 'saiji', 'open_time')})
    body['__para__'] = {'reason': reason}
    return body


def player_info(world, player):
    """Callback dictionary for a founded sect, else None.

    Also the body the controller needs for rpc_zongmen_pull_stub_data_back after a relogin.
    """
    props = player.actor.properties
    if not props.has_root(OBJ):
        return None
    obj = props.snapshot_root(OBJ, View.STORE)
    skills = (props.snapshot_root(SKILLS, View.STORE) if props.has_root(SKILLS) else None)
    bag = props.snapshot_root(BAG, View.STORE) if props.has_root(BAG) else None
    return info(world.tw, obj, world.app.codec, skills=skills, bag=bag) if obj else None


def new_ids():
    return new_id().hex(), new_id().hex()


async def commit(world, player, change, *, extra_commit=None):
    """Run once inside the checkpoint's detached edit, including transient properties.

    A refusal rolls the edit back. Replaying a preflight here would draw a second
    random result, and a STORE snapshot alone omits the live building and disciple maps.
    """
    result = {}

    def apply(state):
        result.update(change(state) or {})
        # Building costs, rewards, orders and shop purchases can stop or unblock a worker.
        buildings.refresh_work(world.tw, state.get(OBJ, {}))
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


def settle(state, tw, now):
    """Split offline production at every change to a rate, capacity or resource balance."""
    from . import b2_zongmen
    obj = state[OBJ]
    cutoffs = {now} if b2_zongmen.due(obj, now) else set()
    for no in buildings.due(tw, obj, now):
        building = obj['buildings'][no]
        row = buildings.config(tw, no, building['level'] + 1)
        cutoffs.add(building['start_up_time'] + row.get('pro_time', 0))
    for event in obj.get('events', {}).values():
        if event['state'] == 5:
            arrival = event['ts'] + event['march_time']
            if arrival <= min(event['expire'], now):
                cutoffs.add(arrival)
    finished, done, produced = [], [], False
    for stamp in sorted(cutoffs):
        # Equal deadlines use the upgraded building and newly arrived resources.
        produced |= buildings.produce(tw, obj, stamp - 1)
        finished.extend(buildings.finalize(state, tw, stamp))
        if b2_zongmen.due(obj, stamp):
            done.extend(b2_zongmen.Sect(state, tw, stamp).settle()['done'])
    produced |= buildings.produce(tw, obj, now)
    return dict(finished=finished, done=done, produced=produced, modified=tasks.mark(state, tw))


async def settle_locked(world, player, now=None, *, pulling=False):
    """A single saved checkpoint for all deadlines including the worker cursors."""
    if not player.actor.properties.has_root(OBJ):
        return []
    now = clock() if now is None else now
    obj = player.actor.properties.snapshot_root(OBJ, View.STORE)
    from . import b2_zongmen
    if not (buildings.due(world.tw, obj, now) or b2_zongmen.due(obj, now)
            or buildings.work_due(world.tw, obj, now)):
        return []

    receipt, result = await commit(world, player, lambda state: settle(state, world.tw, now))
    await publish(world, player, receipt, result, result['modified'])
    body = player_info(world, player)
    await b2_zongmen.notify_finished(player, result['done'], body)
    for number in result['finished']:
        await player.session.reply('back_zongmen_building', building_reply(
            UPGRADE_DONE, buildings.ERR_OK, {**body, 'building_no': number}, building_no=number))
    if result['produced'] and not pulling and not result['finished']:
        # imp_zongmen:38 replaces the full object. The worker-change callback at :351
        # only updates mood (zongmen_disciple_handler:87), not stock or unwork.
        await player.session.reply('rpc_zongmen_pull_stub_data_back', 0, '', body)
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
