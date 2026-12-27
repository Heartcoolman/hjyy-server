"""TW 63.1.1.79 free daily gift, aojian reward pick and forces panel queries.

server-only draft: not run in the real TW client yet.

Client contract (direct evidence):
- `rpc_small_gift_get_free_gift`: micro_giftbag_main._get_free_reward:209
  calls it with no args; imp_charge.small_gift_do_event -> charge_service
  on_small_gift_call_back:964 requires errcode 0 and event
  'small_gift_get_free_gift' (anything else dispatches E_MICRO_GIFTBAG_CALLBACK
  and refreshes the panel). Free reward pool 10086 is `small_gift_conf[1]`
  from client/data/small_gift_conf.py: free_reward 507093, open_level 40,
  time_limit ((2020,8,14,5,0,0),(2027,1,1,5,0,0)), click_times 60. Daily reset
  uses refresh_config[1].default_refresh_time (5,0,0 Asia/Taipei;
  charge_service.get_small_gift_buy_num:772 passes 18000 to is_same_day).
  errcode.py: ERR_SMALL_GIFT_TODAY_RECEIVED=106039, LEVEL_LIMIT=106049,
  SERVER_LEVEL_LIMIT=106041, NO_FREE_REWARD=800606, ERR_BAG_TOO_FULL=30.
- `aojian_select_reward`: aojian_service.aojian_chosen_reward:605 sorts and
  sends the list; pvp_level_const EVETT_AJ_SELECT_REWARD=15, ERR_OK=0,
  ERR_DATA=166078. imp_pvp_level.do_aojian_event(15, error, data) feeds
  aojian_service.aojian_reward_back:627 (error 0 shows tip 166081 and
  dispatches E_AOJIAN_CHOSEN_REWARD_BACK; listeners ignore data). Real
  aojian_main_config has zixuan_reward_num=3 and eight zixuan_reward_stuffs.
- Forces queries (`services/forces_panel.py`): imp_forces.py:18/28/67.

ChargeService.get_small_gift_buy_num reads activity_info.small_gift[10086]
['free_gift_ts']. AojianService reads pvp_level.battle_pass_zixuan_reward.
"""
from collections.abc import Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import time
from uuid import uuid4

from hjyy.services import day_play, forces_panel
from hjyy.services.movement import movement_delivery
from hjyy.services.tables import TableError
from hjyy.sync.daily import supports_bound_items
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from .registry import Method

# charge_activity_consts.SMALL_GIFT_GET_FREE_GIFT and SMALL_GIFTPOLL_INDEX_FIXED.
SMALL_GIFT_EVENT = 'small_gift_get_free_gift'
SMALL_GIFT_POOL_ID = 10086
# client/data/small_gift_conf.py row 1 (TW 63.1.1.79); TwData has no such table.
SMALL_GIFT_CONF = {
    'free_reward': 507093,
    'open_level': 40,
    'lv_server1': 160,
    'time_limit': ((2020, 8, 14, 5, 0, 0), (2027, 1, 1, 5, 0, 0)),
    'click_times': 60,
}
SMALL_GIFT_REFRESH_SECONDS = 18000  # charge_service.get_small_gift_buy_num:772
# common/errcode.py
ERR_SMALL_GIFT_TODAY_RECEIVED = 106039
ERR_SMALL_GIFT_SERVER_LEVEL_LIMIT = 106041
ERR_SMALL_GIFT_LEVEL_LIMIT = 106049
ERR_SMALL_GIFT_NO_FREE_REWARD = 800606

# common/consts/pvp_level_const.py
AOJIAN_EVENT_SELECT_REWARD = 15  # EVETT_AJ_SELECT_REWARD
AOJIAN_ERR_OK = 0
AOJIAN_ERR_DATA = 166078
# aojian_main_config: zixuan_reward_num 3, len(zixuan_reward_stuffs) 8.
AOJIAN_CHOSEN_COUNT = 3
AOJIAN_OPTION_COUNT = 8

def _gap(session, name, reason):
    app = getattr(session, 'app', None)
    gaps = getattr(app, 'gaps', None)
    if gaps is not None:
        gaps.record('playtest_r2c', name, reason, session=session)


@asynccontextmanager
async def _owned_player(session):
    """Yield the locked in-game player or None; unlike day_play.owner no root gate."""
    app = getattr(session, 'app', None)
    world = getattr(app, 'world', None)
    entity = getattr(session, 'entity', None)
    guid = getattr(entity, 'guid', None)
    players = getattr(world, 'players', None)
    player = players.get(guid) if isinstance(players, Mapping) else None
    if player is None or player.session is not session:
        yield None
        return
    async with player.lock:
        if (world.players.get(guid) is not player or player.session is not session
                or session.entity is not entity or player.actor.guid != guid
                or session.state != 'IN_GAME' or player.pending):
            yield None
        else:
            yield player


def _small_gift_conf(tw):
    rows = getattr(tw, 'rows', None)
    table = rows.get('small_gift_conf') if isinstance(rows, Mapping) else None
    row = table.get(1) if isinstance(table, Mapping) else None
    if not isinstance(row, Mapping):
        return dict(SMALL_GIFT_CONF)
    return {key: row.get(key, value) for key, value in SMALL_GIFT_CONF.items()}


def _parse_timestamp(parts):
    if (not isinstance(parts, (tuple, list)) or len(parts) != 6
            or any(type(part) is not int for part in parts)):
        return None
    try:
        return int(datetime(*parts, tzinfo=day_play.TZ).timestamp())
    except ValueError:
        return None


def _game_day(tw, now):
    try:
        return day_play.game_day(tw, now)
    except (TableError, KeyError, TypeError, ValueError):
        local = datetime.fromtimestamp(now, day_play.TZ)
        return (local - timedelta(seconds=SMALL_GIFT_REFRESH_SECONDS)).date()


def small_gift_status(tw, state, now, claimed_day=None):
    """Validate one free daily gift request; return the client errcode."""
    conf = _small_gift_conf(tw)
    reward = conf.get('free_reward')
    if type(reward) is not int or reward <= 0:
        return ERR_SMALL_GIFT_NO_FREE_REWARD
    limit = conf.get('time_limit')
    if not isinstance(limit, (tuple, list)) or len(limit) != 2:
        return ERR_SMALL_GIFT_NO_FREE_REWARD
    start, end = _parse_timestamp(limit[0]), _parse_timestamp(limit[1])
    if start is None or end is None or not start <= now < end:
        return ERR_SMALL_GIFT_NO_FREE_REWARD
    base = state.get('base') if isinstance(state, Mapping) else None
    level = base.get('level') if isinstance(base, Mapping) else None
    open_level = conf.get('open_level')
    if type(level) is not int or type(open_level) is not int or level < open_level:
        return ERR_SMALL_GIFT_LEVEL_LIMIT
    server_level = base.get('server_level') if isinstance(base, Mapping) else None
    server_required = conf.get('lv_server1')
    if (type(server_level) is int and type(server_required) is int
            and server_level < server_required):
        return ERR_SMALL_GIFT_SERVER_LEVEL_LIMIT
    if claimed_day is not None and claimed_day == _game_day(tw, now):
        return ERR_SMALL_GIFT_TODAY_RECEIVED
    return day_play.OK


def small_gift_reward(tw):
    reward = _small_gift_conf(tw).get('free_reward')
    return reward if type(reward) is int and reward > 0 else None


def _small_gift_payload(code, data=None):
    return {'errcode': code, 'event': SMALL_GIFT_EVENT,
            'data': {} if data is None else data}


async def _small_gift_reply(session, code, data=None):
    async with movement_delivery(session):
        await session.reply('small_gift_do_event', _small_gift_payload(code, data))


def _try_grant_small_gift(state, tw, reward, bound):
    """Apply the free reward to a detached state. Return (errcode, gap reason)."""
    try:
        day_play.grant(state, tw, {reward: 1}, bound=bound)
    except FieldError as exc:
        if exc.reason in ('bag_full', 'over_limit'):
            return day_play.BAG_FULL, None
        return ERR_SMALL_GIFT_NO_FREE_REWARD, f'small_gift_grant_{exc.reason}'
    except day_play.Unsupported as exc:
        return ERR_SMALL_GIFT_NO_FREE_REWARD, f'small_gift_unsupported_{exc}'
    except TableError:
        return ERR_SMALL_GIFT_NO_FREE_REWARD, 'small_gift_table_missing'
    return day_play.OK, None


async def rpc_small_gift_get_free_gift(session, name, args):
    """Claim the 507093 free daily gift once per game day after level 40."""
    if len(args) != 0:
        _gap(session, name, 'invalid_argument')
        await _small_gift_reply(session, ERR_SMALL_GIFT_NO_FREE_REWARD)
        return
    async with _owned_player(session) as player:
        if player is None:
            return
        world = session.app.world
        tw = world.tw
        props = player.actor.properties
        now = int(time.time())
        state = props.snapshot(View.STORE)
        pools = state.get('activity_info', {}).get('small_gift', {})
        last = pools.get(SMALL_GIFT_POOL_ID, {}).get('free_gift_ts')
        code = small_gift_status(tw, state, now, _game_day(tw, last) if last else None)
        reward = small_gift_reward(tw)
        if code == day_play.OK and reward is None:
            code = ERR_SMALL_GIFT_NO_FREE_REWARD
        schema = getattr(props, 'schema', None)
        bound = supports_bound_items(schema) if schema is not None else False
        if code == day_play.OK:
            code, reason = _try_grant_small_gift(state, tw, reward, bound)
            if reason:
                _gap(session, name, reason)
        if code != day_play.OK:
            await _small_gift_reply(session, code)
            return

        def apply(live):
            day_play.grant(live, tw, {reward: 1}, bound=bound)
            pools = live.setdefault('activity_info', {}).setdefault('small_gift', {})
            pools.setdefault(SMALL_GIFT_POOL_ID, {})['free_gift_ts'] = now
            return b'use_small_gift_free'

        try:
            receipt = await world.change_locked(player, uuid4().hex, apply)
        except FieldError as exc:
            code = (day_play.BAG_FULL if exc.reason in ('bag_full', 'over_limit')
                    else ERR_SMALL_GIFT_NO_FREE_REWARD)
            if code != day_play.BAG_FULL:
                _gap(session, name, f'small_gift_grant_{exc.reason}')
            await _small_gift_reply(session, code)
            return
        except day_play.Unsupported as exc:
            _gap(session, name, f'small_gift_unsupported_{exc}')
            await _small_gift_reply(session, ERR_SMALL_GIFT_NO_FREE_REWARD)
            return
        except TableError:
            _gap(session, name, 'small_gift_table_missing')
            await _small_gift_reply(session, ERR_SMALL_GIFT_NO_FREE_REWARD)
            return
        async with movement_delivery(session):
            await world.flush_owner(player)
            await session.reply('small_gift_do_event',
                                _small_gift_payload(day_play.OK, {'goods_id': 0}))
        await world.app.db.delivered(receipt)


def aojian_chosen(args):
    """Return sorted 0-based indexes for a valid request, else None."""
    if not isinstance(args, (tuple, list)) or len(args) != 1:
        return None
    chosen = args[0]
    if type(chosen) is not list or len(chosen) != AOJIAN_CHOSEN_COUNT:
        return None
    if any(type(index) is not int or not 0 <= index < AOJIAN_OPTION_COUNT
           for index in chosen):
        return None
    if len(set(chosen)) != AOJIAN_CHOSEN_COUNT:
        return None
    return sorted(chosen)


async def aojian_select_reward(session, name, args):
    """Validate the aojian chosen-reward pick and reply do_aojian_event(15,...)."""
    chosen = aojian_chosen(args)
    if chosen is None:
        _gap(session, name, 'invalid_argument')
        await session.reply('do_aojian_event', AOJIAN_EVENT_SELECT_REWARD,
                            AOJIAN_ERR_DATA, {})
        return
    async with _owned_player(session) as player:
        if player is None:
            return
        world = session.app.world

        def apply(live):
            live.setdefault('pvp_level', {})['battle_pass_zixuan_reward'] = chosen
            return b'aojian_select_reward'

        receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            await world.flush_owner(player)
            await session.reply('do_aojian_event', AOJIAN_EVENT_SELECT_REWARD, AOJIAN_ERR_OK,
                                {'chosen_list': chosen})
        await world.app.db.delivered(receipt)


def _session_tw(session):
    world = getattr(getattr(session, 'app', None), 'world', None)
    return getattr(world, 'tw', None)


async def get_all_force_region(session, name, args):
    if len(args) != 0:
        _gap(session, name, 'invalid_argument')
        await session.reply('get_all_force_region', {})
        return
    tw = _session_tw(session)
    reason = forces_panel.missing(tw)
    if reason:
        _gap(session, name, reason)
    await session.reply('get_all_force_region', forces_panel.all_force_region(tw))


async def get_force_data(session, name, args):
    if len(args) != 1:
        _gap(session, name, 'invalid_argument')
        await session.reply('get_force_data', {})
        return
    tw = _session_tw(session)
    reason = forces_panel.missing(tw)
    if reason:
        _gap(session, name, reason)
    force_id = args[0]
    if type(force_id) is not int or force_id <= 0:
        _gap(session, name, 'invalid_argument')
        await session.reply('get_force_data', {})
        return
    data = forces_panel.force_data(tw, force_id)
    if data and 'force_richang_task' in tw.rows and getattr(session, 'entity', None):
        from hjyy.services import b2_guild_force
        completed = {}
        async with _owned_player(session) as player:
            if player and player.actor.properties.has_root('cycled_tasks_data'):
                # forces_base:34,63,121 indexes by force_richang_task.id.
                # finish_cycle increments total_cnt only on successful turn-in.
                cycles = player.actor.properties.snapshot_root('cycled_tasks_data', View.STORE)
                today = day_play.game_day(tw, time.time()).toordinal()
                completed = {c['No']: c.get('total_cnt', 0) for c in cycles.values()
                             if c.get('game_day') == today and 'No' in c}
        data['force_task'] = b2_guild_force.force_tasks(tw, force_id, completed)
    if not data and reason is None:
        _gap(session, name, f'unknown_force_id {force_id}')
    await session.reply('get_force_data', data)


async def shilizhan_get_vote_data(session, name, args):
    if len(args) != 0:
        _gap(session, name, 'invalid_argument')
        await session.reply('shilizhan_rpc_event', 0, forces_panel.vote_reply(None))
        return
    tw = _session_tw(session)
    reason = forces_panel.missing(tw)
    if reason:
        _gap(session, name, reason)
    await session.reply('shilizhan_rpc_event', 0, forces_panel.vote_reply(tw))


ROUTES = {
    'rpc_small_gift_get_free_gift': Method(rpc_small_gift_get_free_gift, (0,), 'catalog'),
    'aojian_select_reward': Method(aojian_select_reward, (1,), 'catalog'),
    'get_all_force_region': Method(get_all_force_region, (0,), 'catalog'),
    'get_force_data': Method(get_force_data, (1,), 'catalog'),
    'shilizhan_get_vote_data': Method(shilizhan_get_vote_data, (0,), 'catalog'),
}
