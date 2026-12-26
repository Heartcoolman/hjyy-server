"""TW 63.1.1.79 江湖行商与押镖 (play_index 33). server-only draft.

Client evidence
- common/consts/xingshang_consts.py: ERR_* (ERR_OK=1), E_* events,
  SPECIAL_TOKEN_TYPE=12 (base.yinbing), NORMAL_TOKEN_TYPE=13 (base.baochao).
- xingshang_service: call arities; get_money(is_special) picks the token;
  xingshang_do_event reads d['event'/'errcode'/'data'].
- gui business_buy: inventory data is goods_count, buy_price, sell_price keyed
  by goods number. The special (行商) panel prices from xingshang_price_base
  ('{npc_id}_{goods}': buy_exp / sale_exp), the normal (跑商) one from
  paoshang_price_base. The buy reply reads goods_id, remain_count, get_count.
  The price sent is the one before 威逼.
- xingshang_service.get_bag_info: one slot holds task_stuffs[goods].wraplimit;
  slots are xingshang_advance_config.package_amount plus
  identity_craft_skill_data SKILL_DABAOFU(304).add_bag_max.
- yabiao_consts: ERR_* (ERR_OK=1), E_JIEBIAO=1 answers the escort request,
  E_ARRIVE_MILESTONE=2, E_XINGSHANG_FINISH=12, E_CHANGE_DEST=13.
- gui business_join_special: the panel shows guild_money_exchange_quota as the
  capital, asks for yabiao_mache_normal.need_goods, refuses a second escort.
- yabiao_service.get_next_xingshang_candidates: destinations are
  xingshang_npc_space keys, linked by reach_man_id; npc_id uses the same keys.
- play_index[33].open_level; xingshang_config.daily_max, money_most,
  special_paoshang_reward (all five tiers name the same row).

Inference
- The capital is paid in yinbing when the escort starts, and all yinbing is
  handed back when it finishes.

SERVER_DRAFT_POLICY
- One player may run the escort; team and leader requirements are not enforced.
- Prices are exactly buy_exp / sale_exp. An NPC sells the goods that have a
  buy_exp, one wraplimit of each per game day.
- The route starts at npc_space 0. Goods are traded only at the current stop.
- The delivery reward needs one reached stop and at least the capital. Finishing
  without them still ends the escort.

Gaps
- paoshang_price_base is not loaded: 跑商 (is_high_level false) is refused.
- SERVER_DRAFT_POLICY: preserve each owner's goods and latest paid price
  through a restart. The transient team view follows the player's inventory.
- 威逼, 货单, guild money, the acceleration vote, activity points and cart
  movement or interception are unknown.
"""
from datetime import datetime, time, timedelta

from hjyy.protocol.prop_codec import decimal_int
from hjyy.services import day_play, xingdang_growth as growth
from hjyy.services.cycled_tasks import _consume

ROOT = 'xingshang'
YABIAO = 'yabiao'

# xingshang_consts
OK = 1
ERR_NOT_ENOUGH_MONEY = 2
ERR_NOT_ENOUGH_BAG = 3
ERR_NOT_ENOUGH_COUNT = 4
ERR_PRICE_CHANGED = 5
ERR_INVALID_NPC = 8
ERR_INVALID_ARGS = 10
ERR_NOT_ENOUGH_COUNT_IN_BAG = 11
ERR_NOT_IN_YABIAO = 30
ERR_YINBING_MAXINUM = 31
E_NPC_INVENTORY, E_BUY_GOODS, E_SELL_GOODS = 1, 2, 3

# yabiao_consts
YABIAO_OK = 1
ERR_LEVEL_LOW = 6
ERR_CONSUME_FAIL = 9
ERR_QUOTA_EXCEED = 10
ERR_IS_DURING = 11
ERR_INVENTORY_NOT_EMPTY = 13
ERR_NOT_DURING = 14
E_TASK, E_ARRIVE_MILESTONE, E_XINGSHANG_FINISH, E_CHANGE_DEST = 1, 2, 12, 13

PLAY_INDEX = 33
DABAOFU = 304
RUNNING = 1
START_STOP = 0


def _next_boundary(tw, day):
    hours, minutes, seconds = tw.get('refresh_config', 1)['default_refresh_time']
    start = datetime.combine(day + timedelta(days=1), time(hours, minutes, seconds), day_play.TZ)
    return int(start.timestamp())


def project_goods(data):
    """xingshang_service:170,180. Team broadcasts cannot transfer goods."""
    if 'team' not in data:
        return
    state = data.get(ROOT, {})
    fields = data['team'].setdefault('task_data', {})
    for source, key in (('goods', 'xingshang_count_data'), ('last_price', 'xingshang_price_data')):
        if state.get(source):
            fields[key] = dict(state[source])
        else:
            fields.pop(key, None)


def state_of(data, tw, now):
    state = data.setdefault(ROOT, {})
    state.setdefault('bought', {})
    state.setdefault('goods', {})
    day = day_play.game_day(tw, now)
    if state.get('period') != day.toordinal():
        state['period'] = day.toordinal()
        state['bought'] = {}
    state['next_price_refresh_time'] = _next_boundary(tw, day)
    return state


def escort_of(data, tw, now):
    state = data.setdefault(YABIAO, {})
    for name, value in (('task_count', 0), ('reward_count', 0), ('run', {})):
        state.setdefault(name, value)
    # A partial local escort receipt is not evidence of arrival or a
    # completed milestone. Do not overwrite it with an unearned new trip.
    if running(data) and not {'dest', 'arrived', 'milestone'} <= state['run'].keys():
        raise day_play.Unsupported('incomplete_escort_receipt')
    today = day_play.game_day(tw, now).toordinal()
    if state.get('day') != today:
        state['day'] = today
        state['task_count'] = 0
        state['reward_count'] = 0
    return state


def running(data):
    return data.get(YABIAO, {}).get('run', {}).get('state') == RUNNING


def price_rows(tw, npc_id):
    prefix = f'{npc_id}_'
    return {int(key[len(prefix):]): row for key, row in tw.rows['xingshang_price_base'].items()
            if key.startswith(prefix)}


def stack_limit(tw, goods_id):
    return tw.get('task_stuffs', goods_id).get('wraplimit', 999)


def slot_count(data, tw):
    level = data.get('identity', {}).get('craft_skill_level', {}).get(DABAOFU, 0)
    bonus = tw.get('identity_craft_skill_data', DABAOFU * 100 + level).get('add_bag_max', 0) if level else 0
    return tw.rows['xingshang_advance_config'][1]['package_amount'] + bonus


def used_slots(tw, goods):
    return sum(-(-count // stack_limit(tw, number)) for number, count in goods.items())


def _at_stop(data, npc_id):
    run = data.get(YABIAO, {}).get('run', {})
    return run.get('dest') == npc_id and run.get('arrived')


def inventory(data, tw, now, npc_id):
    rows = price_rows(tw, npc_id)
    if not rows:
        return ERR_INVALID_NPC, {}
    state = state_of(data, tw, now)
    buy = {number: row['buy_exp'] for number, row in sorted(rows.items()) if 'buy_exp' in row}
    count = {number: max(0, stack_limit(tw, number) - state['bought'].get(f'{npc_id}_{number}', 0))
             for number in buy}
    sell = {number: row['sale_exp'] for number, row in sorted(rows.items())}
    return OK, {'goods_count': count, 'buy_price': buy, 'sell_price': sell}


def buy(data, tw, now, npc_id, goods_id, count, price, weibi):
    if weibi:
        raise day_play.Unsupported('weibi_rules_unknown')
    state = state_of(data, tw, now)
    if not running(data):
        return ERR_NOT_IN_YABIAO, {}
    if not _at_stop(data, npc_id):
        return ERR_INVALID_NPC, {}
    row = price_rows(tw, npc_id).get(goods_id)
    if row is None or 'buy_exp' not in row or count < 1:
        return ERR_INVALID_ARGS, {}
    if price != row['buy_exp']:
        return ERR_PRICE_CHANGED, {}
    key = f'{npc_id}_{goods_id}'
    left = stack_limit(tw, goods_id) - state['bought'].get(key, 0)
    if count > left:
        return ERR_NOT_ENOUGH_COUNT, {}
    goods = {**state['goods'], goods_id: state['goods'].get(goods_id, 0) + count}
    if used_slots(tw, goods) > slot_count(data, tw):
        return ERR_NOT_ENOUGH_BAG, {}
    cost = price * count
    if data['base'].get('yinbing', 0) < cost:
        return ERR_NOT_ENOUGH_MONEY, {}
    data['base']['yinbing'] -= cost
    state['goods'] = goods
    state.setdefault('last_price', {})[goods_id] = price
    state['bought'] = {**state['bought'], key: state['bought'].get(key, 0) + count}
    return OK, {'goods_id': goods_id, 'remain_count': left - count, 'get_count': count}


def sell(data, tw, now, npc_id, sale, price, weibi):
    """`sale` is the client's {goods number: count}; it sends one at a time."""
    if weibi:
        raise day_play.Unsupported('weibi_rules_unknown')
    if len(sale) != 1:
        return ERR_INVALID_ARGS, {}
    goods_id, count = next(iter(sale.items()))
    # xingshang_service.py:403 sends goods_dict on both market paths.
    if type(goods_id) is str:
        goods_id = decimal_int(goods_id)
    if type(goods_id) is not int or type(count) is not int or count < 1:
        return ERR_INVALID_ARGS, {}
    state = state_of(data, tw, now)
    if not running(data):
        return ERR_NOT_IN_YABIAO, {}
    if not _at_stop(data, npc_id):
        return ERR_INVALID_NPC, {}
    row = price_rows(tw, npc_id).get(goods_id)
    if row is None:
        return ERR_INVALID_ARGS, {}
    if price != row['sale_exp']:
        return ERR_PRICE_CHANGED, {}
    held = state['goods'].get(goods_id, 0)
    if held < count:
        return ERR_NOT_ENOUGH_COUNT_IN_BAG, {}
    money = data['base'].get('yinbing', 0)
    cap = tw.rows['xingshang_advance_config'][1]['money_most']
    if money >= cap:
        return ERR_YINBING_MAXINUM, {}
    data['base']['yinbing'] = min(cap, money + price * count)
    goods = {**state['goods'], goods_id: held - count}
    if not goods[goods_id]:
        del goods[goods_id]
        state.get('last_price', {}).pop(goods_id, None)
    state['goods'] = goods
    return OK, {'goods_id': goods_id, 'get_count': count}


def request(data, tw, now, is_new):
    state = escort_of(data, tw, now)
    if data['base']['level'] < tw.get('play_index', PLAY_INDEX)['open_level']:
        return ERR_LEVEL_LOW, {}
    if running(data):
        return ERR_IS_DURING, {}
    if state['task_count'] >= tw.rows['xingshang_config'][1]['daily_max']:
        return ERR_QUOTA_EXCEED, {}
    trade = state_of(data, tw, now)
    if trade['goods']:
        return ERR_INVENTORY_NOT_EMPTY, {}
    if not _consume(data, tw.rows['yabiao_mache_normal'][1]['need_goods'], 1):
        return ERR_CONSUME_FAIL, {}
    data['base']['yinbing'] = tw.rows['xingshang_advance_config'][1]['guild_money_exchange_quota']
    state['task_count'] += 1
    state['run'] = {'state': RUNNING, 'dest': START_STOP, 'arrived': True, 'milestone': 0,
                    'buying': False, 'start_ts': int(now), 'is_new': bool(is_new)}
    return YABIAO_OK, {}


def change_dest(data, tw, now, man_id):
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    run = state['run']
    reach = tw.rows['xingshang_npc_space'].get(run['dest'], {}).get('reach_man_id', ())
    if not run['arrived'] or man_id not in reach:
        raise day_play.Unsupported('destination_not_reachable')
    state['run'] = {**run, 'dest': man_id, 'arrived': False}
    return YABIAO_OK, {'man_id': man_id}


def arrive(data, tw, now):
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    run = state['run']
    if run['arrived']:
        raise day_play.Unsupported('escort_has_no_next_stop')
    state['run'] = {**run, 'arrived': True, 'milestone': run['milestone'] + 1}
    return YABIAO_OK, {'man_id': run['dest']}


def buying_state(data, tw, now, is_buying):
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    state['run'] = {**state['run'], 'buying': bool(is_buying)}
    return YABIAO_OK, {}


def finish(data, tw, now, *, bound):
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    trade = state_of(data, tw, now)
    if trade['goods']:
        return ERR_INVENTORY_NOT_EMPTY, {}
    money = data['base'].get('yinbing', 0)
    capital = tw.rows['xingshang_advance_config'][1]['guild_money_exchange_quota']
    stuffs, unpaid = {}, []
    if state['run']['milestone'] and money >= capital:
        stuffs, unpaid = growth.reward(
            data, tw, tw.rows['xingshang_config'][1]['special_paoshang_reward'][0], bound=bound)
        state['reward_count'] += 1
        if day_play.DAY_PLAY in data:
            day_play.credit(data, tw, PLAY_INDEX, now)
    data['base']['yinbing'] = 0
    state['run'] = {}
    return YABIAO_OK, {'yinbing': money, 'stuffs': stuffs, 'unpaid': unpaid}
