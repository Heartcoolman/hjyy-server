"""TW 63.1.1.79 行当专属玩法 and 聚义平冤.

server-only draft: not run in the real TW client.

Every function changes a detached copy of the character and returns
(client code, payload); the caller commits it only when the code is OK. A case
with no client reply raises day_play.Unsupported, which records a gap.

Client evidence
- common/consts antique_consts, grave_robber_consts, elite_chef_consts,
  trader_consts, haoxia_consts and xuanshang_consts: the codes and E_* events.
- mojin_antique_main: the next appraisal costs cost{step+1}, else cost_final,
  in money_identify; the products allowed are s2p[No].products_no whose
  requirement{k} does not exceed score[k]; the reply carries res_id.
- property_define/avatar/identity.py: invest_fund, freeze_fund, invest_order,
  order_records, stock_info and stock_has_inited are OWN_CLIENT only.
- trader turtle: decorate panel passes trader_turtle_mesh row keys; unlock_mesh
  values are expiry times (0 = permanent); cost_unlock/cost_feed are counts of
  trader_stock_config.gg_food.
- business_util: usable cash = invest_fund - freeze_fund; a buy order is an
  amount of money, a sell order a number of shares; the market opens between
  time_open and time_close; the cancel panel says an order settles in about 20s.
- haoxia_draw_handler and haoxia_battle: the reply keys; util.get_money_by_type
  maps the 侠义 wallet to chivalrous.xiayi.
- reward_post: a bounty costs count x cost_count 悬赏令, the low one first and
  the high one for the shortfall; poster_reward_cost_token_least is the floor;
  the screen's deadline is the next daily refresh.
- common/errcode.py names the ERR_XUANSHANG_* refusals.

Inference
- max_bury_count limits burials per day; an appraisal product marked
  collection=1 enters grave_antique_collection; money_start opens a stock
  account; tax_deal is charged on sales; grow_full is the growth of one feed;
  the talisman costs haoxia_huafu.cost 侠义.
- Which ERR_XUANSHANG_* code answers which refusal follows the code's name.
- A drinking round is one hand, the other hand, then which of the two to keep;
  drink_max is the player's capacity and drink_capacity the NPC's; a lost cup
  costs drink_base x difficulty_drink_factor[difficulty - 1].
- haoxia_cultivate.unlock_difficulty gates the difficulty the level screen asks for.
- Reply payload keys the client readers above do not name.

SERVER_DRAFT_POLICY
- Taking back a buried antique returns exactly what was buried.
- Stock prices stay at trader_stock_info.price_initial.
- A lost drinking game raises drunk_level by one.
- No new bounty escrow until a shared claim/settlement service exists.
- chef_cook_process:37,167 and chef_cook_service:113,298 use a process
  graph (op, add_stuff, undertake), charging the maximum step energy.
  Match only complete elite_chef_flow_path rows with unlocked operations
  and unambiguous menu rewards. state_chef_cook:52 reads the five reply keys.
- delivery_shop_sell_detail:136 multiplies on_sale_fee by price, capped,
  paid in TYPE_GOLD. elite_chef_shop_service:119 sends pid/sid/price/stuff_no.
  delivery_shop_page:902 removes sid after purchase. SERVER_DRAFT_POLICY:
  settle in currency_no with fee rounded up, immediate credit to an online
  seller, no mail, comments, cooked quality, double dishes or offline sales.

Gaps
- Digging others' antiques; noncanonical cooking graphs; other players'
  turtles; 太歲 talismans; bounty acceptance, completion and expiry;
  unmapped reward scores and drinking difficulties 4 and 5
  (difficulty_drink_factor has three entries).
"""
import asyncio
from collections import Counter
from contextlib import AsyncExitStack
from copy import deepcopy
from datetime import datetime, timedelta
from math import ceil
from uuid import uuid4

from hjyy.services import day_play, economy_core, item_routing, xingdang_growth as growth
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from hjyy.services.cycled_tasks import _consume
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.p7_xingdang import show_stock_account

OK = 0
Unsupported = day_play.Unsupported

# new identities
ELITE_CHEF, GRAVE_ROBBER, TRADER, GALLANT = 1, 2, 3, 4

# antique_consts
ERR_ANTIQUE_BURY_LIMIT = 800442
ERR_ANTIQUE_HAVE_GET_DAILY_MATERIAL = 122434
E_BURY, E_GET_BACK, E_TRY_TO_GET_BACK, E_GET_REWARD = 1, 2, 4, 6

# grave_robber_consts
ERR_NO_ANTIQUE_STUFF = 152159
ERR_ANTIQUE_TYPE = 152160
ERR_NOT_EVAL_MONEY = 152203
ERR_COL_RWD_NOT_MATCH = 152240
ERR_COL_RWD_ALREADY_OBTAIN = 152241
E_EVAL_ROB_ANTIQUE, E_OBTAIN_COLLECTION_REWARD = 11, 13
GRAVE_ROBBER_ANTIQUE_TYPE = (1, 2, 3, 4)

# elite chef
ERR_NOT_ELITE_CHEF = 209752
ERR_MAX_NO = 136188
ERR_MAX_COUNT = 136189
ERR_NOT_ENOUGH_MONEY = 136190
ERR_NOT_ITEM = 136191
ERR_NOT_ITEM_WHEN_UNSELL = 136192
ERR_SERVER_BUSY = 136195
ERR_NOT_BUY_SELF = 136196
ERR_STUFF_FULL = 136210
ERR_NOT_PARAM = 209780
E_SHOP_SELL, E_SHOP_UNSELL, E_SHOP_BUY, E_SHOP_RECOMMEND = 1, 2, 3, 6
# common/consts/elite_chef_shop_consts.py: E_GET_BY_NO, MAX_RECOMMEND, MAX_NO_COUNT
E_SHOP_BY_NO, MAX_RECOMMEND, MAX_NO_COUNT = 9, 40, 15
DISHES = 'elite_chef_stuffs_data'
SHOP = 'elite_chef_shop'

# trader_consts
ERR_INVALID_PARA = 152519
ERR_NOT_TRADER = 152520
ERR_INVEST_FUND_NOT_ENOUGH = 152521
ERR_INVALID_SC_ID = 152522
ERR_ORDER_NOT_EXIST = 152523
ERR_STOCK_UNKNOWN = 152524  # trader_consts.ERR_UNKONWN; imp_daheng_business.py:12
ERR_NOT_ENOUGH_STOCK = 152525
ERR_LACK_GG_FOOD = 152526
ERR_NOT_TURTLE = 152527
ERR_TURTLE_LEVEL_NOT_ENOUGH = 152528
ERR_MESH_CAN_NOT_UNLOCK = 152529
ERR_TURTLE_NOT_EXIST = 152531
ERR_TURTLE_MESH_NO_UNLOCK = 152532
ERR_MESH_PART_WRONG = 152533
ERR_PEND_ORDER_LIMIT = 152535
E_PULL_INFO, E_PEND_ORDER, E_DISCARD_ORDER, E_SELL_STOCK = 2, 3, 4, 5
E_GAIN_TURTLE, E_UNLOCK_MESH, E_TOUCH_TURTLE, E_SELECT_MESH = 7, 8, 9, 10
E_FEED_TURTLE, E_CHANGE_NAME, E_CHANGE_VISIBLE, E_ORDER_SETTLE = 12, 13, 14, 14
SETTLE_SECONDS = 20

# haoxia_consts
START_DRINK, PHASE_START, PHASE_RESULT, GAME_RESULT, SYNC_DRINK_INFO = 1, 2, 3, 4, 5
REQUEST_TASK, QUIT_GAME, SWITCH_PVP_PUNISH = 10, 13, 15
SYNC_QUESTION, START_DRAW, SUBMIT_DRAW, BREAK_DRAW, HUAFU_CONFIRM = 1, 2, 3, 5, 6
ERR_CHALLENGE_LIMIT = 152410
ERR_HUAFU_HARD_LEVEL = 152429
ERR_HUAFU_HARD_DRAWING = 152431
ERR_HUAFU_HARD_NO_CONFIG = 152432
ERR_HUAFU_NOT_ENOUGH_XIAYI = 152433
ERR_HUAFU_DRAW_STATE_END = 152435
ERR_DRINK_FULL_JIULIANG = 152580
ERR_NOT_HAOXIA = 152423
ERR_DRINK_DIFFICULY_LOCK = 152426
NPC_KEY = 'npc'
DRAWING, SUBMITTED = 1, 2

# xuanshang tokens and common/errcode.py ERR_XUANSHANG_*
TOKEN_HIGH, TOKEN_LOW = 301015, 301016
ERR_XUANSHANG_CANNOT_XUANSHANG = 112208
ERR_XUANSHANG_STUFF_COST_NUM = 112209
ERR_XUANSHANG_STUFF_COUNT = 112210
ERR_XUANSHANG_HAS_FETCH = 112212
ERR_XUANSHANG_STUFF_FULL = 112213
ERR_XUANSHANG_DAY_PLAY_NUM = 112214
ERR_XUANSHANG_FETCH_CANNOT_FIND_IN_STUB = 112217
ERR_XUANSHANG_CANNOT_FETCH_SELF = 112218


def _new_id():
    return uuid4().hex[:24]


def _day(tw, now):
    return day_play.game_day(tw, now).toordinal()


def _weighted(rng, pairs):
    point = rng.randrange(sum(weight for _, weight in pairs))
    for value, weight in pairs:
        point -= weight
        if point < 0:
            return value
    raise Unsupported('invalid_weights')


def _stacks(data, number):
    return [item for _, item in item_entries(data.get(NORMAL_BAG, {})) if item['No'] == number]


def held(data, number):
    return sum(item['wrap_count'] for item in _stacks(data, number))


def take(data, number, amount):
    """Remove items; how many of them were bound, or None when there are too few."""
    bound = sum(item['wrap_count'] for item in _stacks(data, number) if item.get('bind'))
    if not _consume(data, number, amount):
        return None
    return min(bound, amount)


def give(data, tw, number, count, bound_count, bound):
    items = {}
    if bound_count:
        items[number + day_play.BIND_OFFSET] = bound_count
    if count - bound_count:
        items[number] = count - bound_count
    day_play.grant(data, tw, items, bound=bound)


# 摸金: burying antiques

def antique_of(data, tw, now):
    state = data.setdefault('antique', {})
    if economy_core.advance_period(state, 'day', _day(tw, now)):
        state.update(today_total_bury_num=0, today_total_dig_num=0)
    return state


def bury(data, tw, now, number, count, msg, insured):
    row = tw.rows['antique_data'].get(number)
    if row is None:
        raise Unsupported('not_a_buriable_antique')
    state = antique_of(data, tw, now)
    if state['today_total_bury_num'] >= tw.rows['antique_play_config'][1]['max_bury_count']:
        return ERR_ANTIQUE_BURY_LIMIT, {}
    if insured and not growth.pay(data, row['insurance_currency'], row['insurance_count'] * count):
        raise Unsupported('antique_insurance_unpayable')
    bound_count = take(data, number, count)
    if bound_count is None:
        raise Unsupported('antique_not_in_bag')
    bury_id = _new_id()
    state['buried'] = {**state.get('buried', {}), bury_id: {
        'No': number, 'count': count, 'num': bound_count, 'msg': msg, 'ts': now,
        'secure': bool(insured)}}
    state['today_total_bury_num'] += 1
    return OK, {'bury_id': bury_id, 'stuff_no': number, 'count': count}


def _buried(state, bury_id):
    entry = state.get('buried', {}).get(bury_id)
    if entry is None:
        raise Unsupported('buried_antique_unknown')
    return entry


def get_back(data, tw, now, bury_id, *, bound):
    state = antique_of(data, tw, now)
    entry = _buried(state, bury_id)
    give(data, tw, entry['No'], entry['count'], entry.get('num', 0), bound)
    state['buried'] = {key: value for key, value in state['buried'].items() if key != bury_id}
    if state.get('target_antique') == bury_id:
        state['target_antique'] = ''
    return OK, {'stuff_no': entry['No'], 'count': entry['count']}


def try_to_get_back(data, tw, now, bury_id):
    state = antique_of(data, tw, now)
    _buried(state, bury_id)
    state['target_antique'] = bury_id
    return OK, {}


def hand_antiques(data, tw, handed, *, bound):
    rows = tw.rows['antique_rewards']
    limit = tw.rows['antique_play_config'][1]['max_bury_count']
    if (not handed or any(type(number) is not int or number not in rows or type(count) is not int
                          or count <= 0 for number, count in handed.items())
            or sum(handed.values()) > limit):
        raise Unsupported('not_a_handable_antique')
    stuffs, unpaid = {}, set()
    for number, count in sorted(handed.items()):
        if take(data, number, count) is None:
            raise Unsupported('antique_not_in_bag')
        for _ in range(count):
            items, missing = growth.reward(data, tw, rows[number]['commit_reward'], bound=bound)
            unpaid.update(missing)
            for item, amount in items.items():
                stuffs[item] = stuffs.get(item, 0) + amount
    return OK, {'stuffs': stuffs, 'unpaid': sorted(unpaid)}


def daily_material(data, tw, now, *, bound):
    state = antique_of(data, tw, now)
    today = _day(tw, now)
    if state.get('dunhuang_day', 0) >= today or state['day'] > today:
        return ERR_ANTIQUE_HAVE_GET_DAILY_MATERIAL, {}
    reward_id = tw.rows['antique_dunhuang_config'][1]['gudong_cailiao_reward']
    stuffs, unpaid = growth.reward(data, tw, reward_id, bound=bound, now=now)
    state['dunhuang_day'] = state['day']
    return OK, {'stuffs': stuffs, 'unpaid': unpaid}


# 摸金: appraisal

def appraise(data, tw, item_id, rng=growth.RANDOM):
    item = None if item_id == 'capacity' else data.get(NORMAL_BAG, {}).get(item_id)
    stuff = tw.rows['mojin_antique_stuff'].get(item['No']) if item else None
    if stuff is None:
        return ERR_NO_ANTIQUE_STUFF, {}
    if stuff['type'] in GRAVE_ROBBER_ANTIQUE_TYPE and growth.current(data) != GRAVE_ROBBER:
        return ERR_ANTIQUE_TYPE, {}
    if item.get('wrap_count') != 1:
        raise Unsupported('stacked_antique_appraisal')
    old = item.get('antique_appraisal', {})
    step = old.get('step', 0) + 1
    row = tw.rows['mojin_antique_apreciate'].get(stuff['type'] * 10 + step)
    if row is None:
        raise Unsupported('appraisal_step_missing')
    cost = stuff.get(f'cost{step}', stuff['cost_final'])
    if not growth.pay(data, tw.rows['mojin_antique_config'][1]['money_identify'], cost):
        return ERR_NOT_EVAL_MONEY, {}
    score = {**old.get('score', {}), step: _weighted(rng, row['result_weight'])}
    item['antique_appraisal'] = {'step': step, 'score': score, 'cost': old.get('cost', 0) + cost,
                                 'value': old.get('value', 0),
                                 'excellent': old.get('excellent', 0)}
    payload = {'ID': item_id, 'step': step, 'score': score}
    if f'cost{step}' not in stuff:
        products = tw.rows['mojin_antique_product']
        allowed = [(number, products[number]['weight'])
                   for number in tw.rows['mojin_antique_s2p'][item['No']]['products_no']
                   if all(level >= products[number].get(f'requirement{key}', 0)
                          for key, level in score.items())]
        if not allowed:
            raise Unsupported('appraisal_without_product')
        product = _weighted(rng, allowed)
        item['No'] = payload['res_id'] = product
        if products[product].get('collection'):
            state = data.setdefault('identity', {})
            found = state.get('grave_antique_collection', {})
            state['grave_antique_collection'] = {**found, product: found.get(product, 0) + 1}
    return OK, payload


def collection_reward(data, tw, *, bound):
    state = data.setdefault('identity', {})
    if state.get('grave_antique_col_reward'):
        return ERR_COL_RWD_ALREADY_OBTAIN, {}
    wanted = [number for number, row in tw.rows['mojin_antique_product'].items()
              if row.get('collection')]
    found = state.get('grave_antique_collection', {})
    if not wanted or not all(found.get(number) for number in wanted):
        return ERR_COL_RWD_NOT_MATCH, {}
    reward_id = tw.rows['mojin_antique_config'][1]['reward_collection']
    stuffs, unpaid = growth.reward(data, tw, reward_id, bound=bound)
    state['grave_antique_col_reward'] = 1
    return OK, {'stuffs': stuffs, 'unpaid': unpaid}


# 神厨

def _graph(rows):
    if type(rows) not in (tuple, list) or any(type(r) not in (tuple, list)
                                             or any(type(n) is not int for n in r) for r in rows):
        return None
    return tuple(tuple(r) for r in rows)


def cook(data, tw=None, process=None, *, now=None, rng=growth.RANDOM):
    if growth.current(data) != ELITE_CHEF:
        return ERR_NOT_ELITE_CHEF, {}
    if tw is None or not tw.rows.get('elite_chef_flow_path'):
        raise Unsupported('dish_recipe_resolution_unknown')
    if type(process) is not dict or process.get('shenxiangu', 0) != 0:
        return ERR_NOT_PARAM, {}
    ops = process.get('op')
    if not ops or type(ops) not in (tuple, list) or any(type(n) is not int for n in ops):
        return ERR_NOT_PARAM, {}
    ingredients, parents = _graph(process.get('add_stuff')), _graph(process.get('undertake'))
    level = growth.level_of(data)
    rank = tw.get('new_identity_attr', f'1_{level}')
    if (not ingredients or not parents or len(ops) > rank['cook_step_num']
            or not len(ops) == len(ingredients) == len(parents)):
        return ERR_NOT_PARAM, {}
    flows = [row for row in tw.rows['elite_chef_flow_path'].values()
             if tuple(ops) == row['op_id'] and ingredients == row['ingredients_id']
             and parents == row['pre_id']]
    if len(flows) != 1:
        return ERR_NOT_PARAM, {}
    flow, = flows
    no = flow['food_id']
    menu = tw.get('elite_chef_menu_normal', flow['recipe_id'])
    unlock = tw.rows.get('elite_chef_reborn_menu_unlock_rule', {}).get(no)
    if (not unlock or level < unlock['unlock_level'] or menu['item_id'] != no
            or len(menu.get('reward_id', ())) != 1 or menu.get('grade_threshold') != (0,)
            or any(growth.skill_rank(data, tw, 1, op) < need for op, need in
                   zip(unlock['op_ids'], unlock['op_levels'], strict=True))):
        return ERR_NOT_PARAM, {}
    activity, sizes = 0, []
    for i, op in enumerate(ops):
        step = tw.get('new_identity_skill', f'1_{op}_{growth.skill_rank(data, tw, 1, op)}')
        inputs = {k: v for j in parents[i] for k, v in sizes[j].items()}
        inputs.update({n: tw.get('stuff_items', n)['initial_size'] for n in ingredients[i]})
        if not inputs:
            return ERR_NOT_PARAM, {}
        if 'size_condition' in step:
            low, high = step['size_condition']
            if any(not low <= size < high for size in inputs.values()):
                return ERR_NOT_PARAM, {}
        sizes.append({n: step.get('size_absolute', size * step.get('size_relative', 1))
                      for n, size in inputs.items()})
        energy = max(tw.get('stuff_items', n)['energy_consumed'] for n in inputs)
        activity = max(activity, ceil(energy * step.get('energy_consumed_times', 1)))
    if data['identity'].get('new_identity_jingli', 0) < activity:
        return ERR_NOT_PARAM, {}
    trial = deepcopy(data)
    for item, qty in Counter(n for group in ingredients for n in group).items():
        if not item_routing.consume_material(trial, tw, item, qty):
            return ERR_NOT_ITEM, {}
    trial['identity']['new_identity_jingli'] -= activity
    # A cooked dish must have its own instance ID for state_chef_cook:52.
    if tw.get('stuff_items', no).get('wraplimit', 1) != 1:
        return ERR_NOT_PARAM, {}
    before = set(trial.get(DISHES, {}))
    try:
        item_routing.grant_stacks(trial, tw, [(no, 1)], bind=0)
        new, = (key for key, obj in item_entries(trial[DISHES])
                if key not in before and obj['No'] == no)
        _, unpaid = growth.reward(trial, tw, menu['reward_id'][0], bound=True, rng=rng, now=now)
    except FieldError:
        return ERR_STUFF_FULL, {}
    data.update(trial)
    return OK, dict(op=list(ops), op_whether_success=[True] * len(ops), stuff_no=no,
                    stuff_id=new, is_double=False, unpaid=unpaid)


def shop_sell(data, tw, now, stuff_id, price, hide_tags, *, market=False):
    dishes = data.get(DISHES, {})
    item = dishes.get(stuff_id)
    if type(item) is not dict:
        return ERR_NOT_ITEM, {}
    goods = tw.rows['chef_commerce_shop_goods'].get(item.get('No'))
    if goods is None:
        return ERR_NOT_ITEM, {}
    if (type(price) is not int or not goods['price_lower_limit'] <= price <= goods['price_upper_limit']
            or item.get('bind') or not item.get('wrap_count') or hide_tags):
        return ERR_NOT_PARAM, {}
    if not market:
        return ERR_SERVER_BUSY, {}  # The legacy adapter cannot transfer the dish.
    if growth.current(data) != ELITE_CHEF:
        return ERR_NOT_PARAM, {}
    setting = tw.rows['chef_commerce_shop_setting'][1]
    shop = data.setdefault(SHOP, {})
    if len(shop) >= setting['count_max']:
        return ERR_MAX_COUNT, {}
    numbers = {listing['No'] for listing in shop.values()}
    if item['No'] not in numbers and len(numbers) >= setting['type_max']:
        return ERR_MAX_NO, {}
    fee = min(round(price * setting['on_sale_fee']), setting['on_sale_fee_max'])
    if not growth.pay(data, 3, fee):
        return ERR_NOT_ENOUGH_MONEY, {}
    sid = _new_id()
    listing = {key: value for key, value in item.items() if key in ('No', 'bind', 'stuff_add_ts')}
    shop[sid] = {**listing, 'wrap_count': 1, 'price': price, 'ts': now, 'sid': sid}
    if item.get('wrap_count', 1) > 1:
        item['wrap_count'] -= 1
    else:
        del dishes[stuff_id]
    return OK, {'sid': sid, 'stuff_no': item['No'], 'price': price}


def shop_unsell(data, tw, sid):
    shop = data.get(SHOP, {})
    listing = shop.get(sid)
    if listing is None:
        return ERR_NOT_ITEM_WHEN_UNSELL, {}
    dishes = data.setdefault(DISHES, {})
    capacity = dishes.setdefault('capacity', tw.rows['stuff_config'][28]['initial_num'])
    used = {item['index'] for _, item in item_entries(dishes)}
    index = next((i for i in range(1, capacity + 1) if i not in used), None)
    if index is None:
        return ERR_STUFF_FULL, {}
    item = {key: value for key, value in listing.items() if key not in ('price', 'ts', 'sid')}
    dishes[_new_id()] = {**item, 'index': index}
    del shop[sid]
    return OK, {'sid': sid}


def shop_buy(data, sid):
    """Legacy adapter lacks the seller and quote. Never debit it."""
    return (ERR_NOT_BUY_SELF if sid in data.get(SHOP, {}) else ERR_NOT_ITEM), {}


def shop_sales(tw, listings):
    """delivery_shop_page:262,974 reads only these public fields per sid."""
    sales = {}
    for sid, item in listings.items():
        no, price = item.get('No'), item.get('price')
        goods = tw.rows['chef_commerce_shop_goods'].get(no)
        if (goods and item.get('sid') == sid and item.get('wrap_count') == 1
                and not item.get('bind') and type(price) is int
                and goods['price_lower_limit'] <= price <= goods['price_upper_limit']):
            sales[sid] = dict(sid=sid, No=no, price=price)
    return sales


def browse_shops(world, buyer, stuff_no=None):
    """Read published snapshots without yielding. Purchase rechecks under both locks.

    delivery_shop_main:331,341,424 takes pid -> stall. delivery_shop_list:80,188
    uses no_to_price[No] = [min, max] and player_info.base. CompareList in
    delivery_shop_sell_detail:36,81 sorts data.items by price. Only live local
    sellers can settle. No account, private bag or rating leaves the server.
    """
    from hjyy.services import p10_scene

    tw = world.tw
    if stuff_no is not None:
        goods = tw.rows['chef_commerce_shop_goods'].get(stuff_no)
        if not goods:
            return ERR_NOT_PARAM, {}
    stalls, quotes = {}, {}
    for seller in world.players.values():
        if seller is buyer or not p10_scene.active(world, seller):
            continue
        sales = shop_sales(tw, p10_scene.root(seller, SHOP))
        if not sales:
            continue
        prices = {}
        for sid, sale in sales.items():
            no, price = sale['No'], sale['price']
            if stuff_no is not None:
                if no == stuff_no:
                    quotes[sid] = dict(No=no, price=price, price_type=goods['currency_no'])
                continue
            bounds = prices.setdefault(no, [price, price])
            bounds[0], bounds[1] = min(price, bounds[0]), max(price, bounds[1])
        if prices:
            base = p10_scene.root(seller, 'base')
            public = {k: base[k] for k in ('nickname', 'school', 'body_type') if k in base}
            stalls[p10_scene.eid(seller)] = dict(hostnum=world.app.config.server_id,
                                                player_info=dict(base=public), no_to_price=prices)
            if len(stalls) >= MAX_RECOMMEND:
                break
    if stuff_no is not None:
        cheapest = sorted(quotes, key=lambda sid: (quotes[sid]['price'], sid))[:MAX_NO_COUNT]
        return OK, dict(items={sid: quotes[sid] for sid in cheapest})
    return OK, stalls


def purchase(buyer, seller, tw, sid, price, stuff_no):
    """Two detached, independently authenticated character states."""
    if buyer is seller:
        return ERR_NOT_BUY_SELF, {}
    listing = seller.get(SHOP, {}).get(sid)
    if not listing or listing.get('sid') != sid or listing.get('wrap_count') != 1:
        return ERR_NOT_ITEM, {}
    goods = tw.rows['chef_commerce_shop_goods'].get(listing.get('No'))
    if (not goods or type(price) is not int or type(stuff_no) is not int
            or listing.get('bind') or stuff_no != listing['No'] or price != listing.get('price')
            or not goods['price_lower_limit'] <= price <= goods['price_upper_limit']):
        return ERR_NOT_PARAM, {}
    trial = deepcopy(buyer)
    if not growth.pay(trial, goods['currency_no'], price):
        return ERR_NOT_ENOUGH_MONEY, {}
    try:
        item_routing.grant_stacks(trial, tw, [(stuff_no, 1)], bind=1)
    except FieldError:
        return ERR_STUFF_FULL, {}
    growth.earn(seller, goods['currency_no'], price - ceil(price * goods['fee']))
    del seller[SHOP][sid]
    buyer.update(trial)
    return OK, {'sid': sid}


async def shop_purchase(session, pid, sid, price, stuff_no):
    """Locked pair + one SQLite transaction. No remote stall lookup."""
    from hjyy.services import p10_scene
    from hjyy.storage.lunjian import save_opponent

    world = session.app.world
    wire = pid.encode() if isinstance(pid, str) else pid
    buyer = world.players.get(session.entity.guid)
    seller = p10_scene.by_id(world, wire)
    if not buyer or not seller or buyer.session is not session:
        return ERR_NOT_ITEM, {}
    if buyer is seller:
        return ERR_NOT_BUY_SELF, {}
    async with AsyncExitStack() as stack:
        for peer in sorted((buyer, seller), key=lambda p: p.actor.guid):
            await stack.enter_async_context(peer.lock)
        if (not p10_scene.active(world, buyer) or buyer.session is not session
                or p10_scene.by_id(world, wire) is not seller):
            return ERR_NOT_ITEM, {}
        mirror = seller.actor.properties.fork()
        sale = mirror.snapshot(View.STORE)
        trial = buyer.actor.properties.snapshot(View.STORE)
        code, payload = purchase(trial, sale, world.tw, sid, price, stuff_no)
        if code != OK:
            return code, payload
        operation = 'chef.' + uuid4().hex
        receipts = []

        def paid(state):
            state['base']['silver'] = trial['base']['silver']
            state[DISHES] = trial[DISHES]
            return b'purchase'

        def sold(state):
            state['base']['silver'] = sale['base']['silver']
            state[SHOP] = sale[SHOP]
            return b'sold'

        def persist(db, entity, saved):
            receipts.append(save_opponent(db, mirror, operation, sold))

        # Like lunjian_battle.settle, keep both locks until BOTH in-memory
        # revisions have caught up with the joint SQLite commit.
        pending = asyncio.create_task(world.change_locked(buyer, operation, paid, extra_commit=persist))
        cancelled = False
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                cancelled = True
        receipts.append(pending.result())
        seller.actor.properties.publish(mirror)
        if cancelled:
            raise asyncio.CancelledError
        await p10_scene.finish(world, receipts, buyer, seller)
        return code, payload


# 大亨: stocks

def market_open(tw, now):
    config = tw.rows['trader_stock_config'][1]
    local = datetime.fromtimestamp(now, day_play.TZ)
    point = (local.hour, local.minute, local.second)
    return tuple(config['time_open']) <= point <= tuple(config['time_close'])


def _account(identity, tw):
    """The stored account (identity.stock_account), opened on first use."""
    account = identity.setdefault('stock_account', {})
    # IdentityProp.decode_to_trade_info:505 defaults absent amounts to
    # zero and containers to empty. Only a new account receives money_start.
    if not account or account == {'stock_has_inited': 0}:
        account['invest_fund'] = tw.rows['trader_stock_config'][1]['money_start']
    if not _orders_backed(account, tw):
        return None
    account['stock_has_inited'] = 1
    account.setdefault('invest_fund', 0)
    account.setdefault('freeze_fund', 0)
    account.setdefault('invest_order', {})
    account.setdefault('order_records', [])
    account.setdefault('stock_info', {})
    return account


def _price(tw, stock_id):
    return int(tw.rows['trader_stock_info'][stock_id]['price_initial'])


def _shares(state, stock_id):
    return state.get('stock_info', {}).get(stock_id, {}).get('num', 0)


def _orders_backed(account, tw):
    # Check the same reservations as pend_buy/pend_sell before settling any
    # order. Never reconstruct a balance or holdings from a partial receipt.
    orders = account.get('invest_order', {})
    if orders and not {'invest_fund', 'freeze_fund'} <= account.keys():
        return False
    reserved, sales = 0, {}
    for key, order in orders.items():
        stock_id = order.get('stock_id')
        if (order.get('order_id') != key or stock_id not in tw.rows['trader_stock_info']
                or order.get('type') not in ('buy', 'sell')
                or not {'pend_ts', 'stock_value', 'sell_num'} <= order.keys()):
            return False
        amount, count = order['stock_value'], order['sell_num']
        if order['type'] == 'buy':
            if amount < _price(tw, stock_id) or count != 0:
                return False
            reserved += amount
        else:
            sales[stock_id] = sales.get(stock_id, 0) + count
            if count < 1 or amount != 0 or sales[stock_id] > _shares(account, stock_id):
                return False
    return reserved == account.get('freeze_fund', 0) and reserved <= account.get('invest_fund', 0)


def settle(state, tw, now, level):
    """Fill the orders that are due; the payloads of the settled ones."""
    orders = dict(state.get('invest_order', {}))
    tax_rate = tw.rows['trader_upgrade'][level]['tax_deal']
    records, events = list(state.get('order_records', [])), []
    for order_id, order in sorted(orders.items(), key=lambda pair: (pair[1]['pend_ts'], pair[0])):
        if now < order['pend_ts'] + SETTLE_SECONDS:
            continue
        stock_id, price = order['stock_id'], _price(tw, order['stock_id'])
        record = {**order, 'trader_ts': now, 'trader_tax': 0}
        if order['type'] == 'buy':
            count = order['stock_value'] // price
            state['freeze_fund'] -= order['stock_value']
            state['invest_fund'] -= count * price
            record['sell_num'] = count
            owned = _shares(state, stock_id) + count
        else:
            gross = order['sell_num'] * price
            record.update(stock_value=gross, trader_tax=int(gross * tax_rate))
            state['invest_fund'] += gross - record['trader_tax']
            owned = _shares(state, stock_id) - order['sell_num']
        state['stock_info'] = {**state.get('stock_info', {}), stock_id: {'num': owned}}
        del orders[order_id]
        records.append(record)
        events.append({'order_id': order_id, 'stock_id': stock_id, 'type': order['type']})
    if events:
        keep = tw.rows['trader_stock_config'][1]['order_storage']
        state['invest_order'], state['order_records'] = orders, records[-keep:]
    return events


def _trading(data, tw, now):
    """(account, settled payloads). The caller shows the account again after edits."""
    identity = data.setdefault('identity', {})
    account = _account(identity, tw)
    if account is None:
        return None, []
    events = settle(account, tw, now, max(1, identity.get('trader_level', 1)))
    show_stock_account(identity)
    return account, events


def _pend(data, tw, now, stock_id, order):
    state, events = _trading(data, tw, now)
    if state is None:
        return ERR_STOCK_UNKNOWN, {}
    if stock_id not in tw.rows['trader_stock_info']:
        return ERR_INVALID_SC_ID, {}
    if not market_open(tw, now):
        raise Unsupported('stock_market_closed')
    orders = state.get('invest_order', {})
    error = order(state, orders)
    if isinstance(error, int):
        return error, {}
    limit = tw.rows['trader_stock_config'][1]['max_orders_each']
    if sum(value['stock_id'] == stock_id for value in orders.values()) >= limit:
        return ERR_PEND_ORDER_LIMIT, {}
    order_id = _new_id()
    state['invest_order'] = {**orders, order_id: {
        'order_id': order_id, 'stock_id': stock_id, 'pend_ts': now, **error}}
    if error['type'] == 'buy':
        state['freeze_fund'] += error['stock_value']
    show_stock_account(data['identity'])
    return OK, {'order_id': order_id, 'stock_id': stock_id, 'events': events}


def pend_buy(data, tw, now, stock_id, amount):
    if growth.current(data) != TRADER:
        return ERR_NOT_TRADER, {}

    def order(state, orders):
        if amount < _price(tw, stock_id):
            return ERR_INVALID_PARA
        if amount > state['invest_fund'] - state['freeze_fund']:
            return ERR_INVEST_FUND_NOT_ENOUGH
        return {'type': 'buy', 'stock_value': amount, 'sell_num': 0}

    return _pend(data, tw, now, stock_id, order)


def pend_sell(data, tw, now, stock_id, count):
    if growth.current(data) != TRADER:
        return ERR_NOT_TRADER, {}

    def order(state, orders):
        if count < 1:
            return ERR_INVALID_PARA
        pending = sum(value['sell_num'] for value in orders.values()
                      if value['type'] == 'sell' and value['stock_id'] == stock_id)
        if count > _shares(state, stock_id) - pending:
            return ERR_NOT_ENOUGH_STOCK
        return {'type': 'sell', 'stock_value': 0, 'sell_num': count}

    return _pend(data, tw, now, stock_id, order)


def discard_order(data, tw, now, order_id):
    if growth.current(data) != TRADER:
        return ERR_NOT_TRADER, {}
    state, events = _trading(data, tw, now)
    if state is None:
        return ERR_STOCK_UNKNOWN, {}
    orders = dict(state.get('invest_order', {}))
    order = orders.pop(order_id, None)
    if order is None:
        # Keep a settlement that just happened while still reporting the error.
        return OK, {'error': ERR_ORDER_NOT_EXIST, 'events': events}
    if order['type'] == 'buy':
        state['freeze_fund'] -= order['stock_value']
    state['invest_order'] = orders
    show_stock_account(data['identity'])
    return OK, {'order_id': order_id, 'events': events}


def notify_tip(data, now):
    if growth.current(data) != TRADER:
        raise Unsupported('not_a_trader')
    data.setdefault('identity', {})['last_stock_tip_ts'] = now
    return OK, {}


def build_stock_pull_info(state, tw, now):
    """Pure replacement body for rpc_trader_stock_pull_info (kept in imp_gifts).

    `state` is the character document and is not changed. Returns
    (identity fields to store, reply tuples). A character who is not a trader
    gets the plain answer and no account.
    """
    replies = [('stock_trade_do_event', E_PULL_INFO, OK, {})]
    identity = state.get('identity', {})
    if identity.get('new_identity') != TRADER:
        return {}, replies
    trial = {'identity': deepcopy(dict(identity))}
    account, events = _trading(trial, tw, now)
    if account is None:
        return {}, [('stock_trade_do_event', E_PULL_INFO, ERR_STOCK_UNKNOWN, {})]
    trial = trial['identity']
    updates = {key: value for key, value in trial.items()
               if key not in identity or identity[key] != value}
    return updates, replies + [('stock_trade_do_event', E_ORDER_SETTLE, OK, e) for e in events]


# 大亨: 歸歸

def _turtle(data):
    turtle = data.get('identity', {}).get('trader_turtle', {})
    return dict(turtle) if turtle.get('level') else None


def _food(data, tw, counts):
    """Consume counts[i] of gg_food[i], all or nothing."""
    foods = tw.rows['trader_stock_config'][1]['gg_food']
    wanted = [(number, count) for number, count in zip(foods, counts) if count]
    if any(held(data, number) < count for number, count in wanted):
        return False
    for number, count in wanted:
        _consume(data, number, count)
    return True


def turtle_gain(data, tw, now, name):
    if growth.current(data) != TRADER:
        return ERR_NOT_TRADER, {}
    if _turtle(data):
        raise Unsupported('turtle_already_gained')
    defaults = {key: row for key, row in tw.rows['trader_turtle_mesh'].items() if row.get('default')}
    state = data.setdefault('identity', {})
    state['trader_turtle'] = {
        'level': 1, 'progress': 0, 'name': name, 'consume_gg_food': 0, 'today_feed': 0,
        'last_check_progress_ts': now, 'unlock_mesh': {key: 0 for key in defaults},
        'select_mesh': {row['part']: key for key, row in defaults.items()}}
    state['turtle_visible'] = 1
    return OK, {}


def turtle_feed(data, tw, now):
    turtle = _turtle(data)
    if turtle is None:
        return ERR_NOT_TURTLE, {}
    fed_today = _day(tw, turtle.get('last_check_progress_ts', 0)) >= _day(tw, now)
    if fed_today and turtle.get('today_feed'):
        raise Unsupported('turtle_already_fed_today')
    levels = tw.rows['trader_turtle_level']
    row = levels[turtle['level']]
    if not _food(data, tw, row['cost_feed']):
        return ERR_LACK_GG_FOOD, {}
    turtle['consume_gg_food'] = turtle.get('consume_gg_food', 0) + sum(row['cost_feed'])
    turtle['progress'] = turtle.get('progress', 0) + row['grow_full']
    while turtle['level'] + 1 in levels and turtle['progress'] >= levels[turtle['level'] + 1][
            'grow_level_up']:
        turtle['level'] += 1
    turtle.update(today_feed=1, last_check_progress_ts=now)
    data['identity']['trader_turtle'] = turtle
    return OK, {'progress': turtle['progress'], 'level': turtle['level']}


def turtle_touch(data, turtle_id):
    return ERR_TURTLE_NOT_EXIST, {'turtle_id': turtle_id}


def turtle_change_name(data, now, name):
    turtle = _turtle(data)
    if turtle is None:
        return ERR_NOT_TURTLE, {}
    turtle['name'] = name
    data['identity'].update(trader_turtle=turtle, turtle_change_name_ts=now)
    return OK, {'name': name}


def turtle_change_visible(data):
    if _turtle(data) is None:
        return ERR_NOT_TURTLE, {}
    state = data['identity']
    state['turtle_visible'] = 0 if state.get('turtle_visible', 1) else 1
    return OK, {'turtle_visible': state['turtle_visible']}


def turtle_unlock_mesh(data, tw, mesh_id):
    turtle = _turtle(data)
    if turtle is None:
        return ERR_NOT_TURTLE, {}
    row = tw.rows['trader_turtle_mesh'].get(mesh_id)
    if row is None:
        return ERR_INVALID_PARA, {}
    if row['part'] > tw.rows['trader_turtle_level'][turtle['level']]['unlock_part']:
        return ERR_TURTLE_LEVEL_NOT_ENOUGH, {}
    unlocked = turtle.get('unlock_mesh', {})
    if mesh_id in unlocked or not row.get('cost_unlock'):
        return ERR_MESH_CAN_NOT_UNLOCK, {}
    if not _food(data, tw, row['cost_unlock']):
        return ERR_LACK_GG_FOOD, {}
    turtle['unlock_mesh'] = {**unlocked, mesh_id: 0}
    data['identity']['trader_turtle'] = turtle
    return OK, {'meshid': mesh_id}


def turtle_select_mesh(data, tw, choice):
    turtle = _turtle(data)
    if turtle is None:
        return ERR_NOT_TURTLE, {}
    meshes = tw.rows['trader_turtle_mesh']
    if not choice:
        return ERR_INVALID_PARA, {}
    for part, mesh_id in choice.items():
        row = meshes.get(mesh_id) if type(mesh_id) is int else None
        if row is None or row['part'] != part:
            return ERR_MESH_PART_WRONG, {}
        if mesh_id not in turtle.get('unlock_mesh', {}):
            return ERR_TURTLE_MESH_NO_UNLOCK, {}
    turtle['select_mesh'] = {**turtle.get('select_mesh', {}), **choice}
    data['identity']['trader_turtle'] = turtle
    return OK, {'select_mesh': turtle['select_mesh']}


# 豪侠: drinking

def haoxia_of(data, tw, now):
    state = data.setdefault('haoxia', {})
    today = _day(tw, now)
    if 'week' not in state:
        # EW9 stored only a day. Adopt that week without erasing a prior score.
        economy_core.advance_period(state, 'week', state.get('day', today), period=economy_core.WEEK)
    if economy_core.advance_period(state, 'day', today):
        state.update(task_num_today=0, pvp_cnt_today=0)
    if economy_core.advance_period(state, 'week', today, period=economy_core.WEEK):
        state['haoxia_value_week'] = 0
    return state


def _need_gallant(data):
    if growth.current(data) != GALLANT:
        raise Unsupported('not_a_haoxia')


def _hp(drink, pid):
    return {pid: {'jiuliang': drink['my_hp'], 'emotion': 0},
            NPC_KEY: {'jiuliang': drink['npc_hp'], 'emotion': 0}}


def request_drink(data, tw, now, difficulty, pid, rng=growth.RANDOM):
    if growth.current(data) != GALLANT:
        return ERR_NOT_HAOXIA, {}
    config = tw.rows['haoxia_config'][1]
    level = max(1, data.get('identity', {}).get('haoxia_level', 1))
    if difficulty > tw.rows['haoxia_cultivate'][level]['unlock_difficulty']:
        return ERR_DRINK_DIFFICULY_LOCK, {}
    state = haoxia_of(data, tw, now)
    if state.get('drunk_level', 0) >= config['drunk_max']:
        return ERR_DRINK_FULL_JIULIANG, {}
    if state['task_num_today'] >= config['max_drink']:
        return ERR_CHALLENGE_LIMIT, {}
    npcs = tw.rows['haoxia_npc_config']
    # One row has dialogue only and takes no part.
    pool = [(key, row['weight']) for key, row in npcs.items()
            if row.get('difficulty') == difficulty]
    if not pool:
        raise Unsupported('drink_difficulty_unknown')
    if difficulty > len(config['difficulty_drink_factor']):
        raise Unsupported('drink_factor_missing_for_difficulty')
    npc = _weighted(rng, pool)
    state['drink'] = drink = {'npc': npc, 'difficulty': difficulty, 'phase': 0,
                              'my_hp': config['drink_max'], 'npc_hp': npcs[npc]['drink_capacity'],
                              'ts': now}
    state['npc_hard_id'] = npc
    return OK, {'events': [
        (REQUEST_TASK, {'err': OK, 'npc_id': npc}),
        (START_DRINK, {'err': OK, 'is_npc': True, 'npc_no': npcs[npc]['no_npc'],
                       'drink_info': _hp(drink, pid)}),
        (PHASE_START, {'err': OK, 'phase_idx': 0})]}


def drink_phase(data, tw, now, phase_idx, choice, pid, *, bound, rng=growth.RANDOM):
    _need_gallant(data)
    state = haoxia_of(data, tw, now)
    drink = dict(state.get('drink', {}))
    if not drink or drink.get('phase') != phase_idx:
        raise Unsupported('no_drinking_round_at_this_phase')
    valid = (0, 1, 2) if phase_idx < 2 else (0, 1)
    if choice not in valid:
        raise Unsupported('invalid_drink_choice')
    other = rng.choice(valid)
    result = {'err': OK, 'phase_idx': phase_idx, 'phase_choice': {pid: choice, NPC_KEY: other},
              'win_pid': None, 'timeout': False}
    events, stuffs, unpaid = [(PHASE_RESULT, result)], {}, []
    if phase_idx < 2:
        mine, theirs = ('left', 'npc_left') if phase_idx == 0 else ('right', 'npc_right')
        drink.update({mine: choice, theirs: other, 'phase': phase_idx + 1})
        events.append((PHASE_START, {'err': OK, 'phase_idx': phase_idx + 1}))
        state['drink'] = drink
        return OK, {'events': events}
    config = tw.rows['haoxia_config'][1]
    npc = tw.rows['haoxia_npc_config'][drink['npc']]
    mine = (drink['left'], drink['right'])[choice]
    theirs = (drink['npc_left'], drink['npc_right'])[other]
    # SCISSOR 0, ROCK 1, PAPER 2: one step above the other hand wins.
    outcome = (mine - theirs) % 3
    if outcome:
        winner, loser = (pid, 'npc_hp') if outcome == 1 else (NPC_KEY, 'my_hp')
        result['win_pid'] = winner
        damage = config['drink_base'] * config['difficulty_drink_factor'][drink['difficulty'] - 1]
        if rng.random() < npc['chrik_chance']:
            damage *= config['critical_damage']
        drink[loser] = max(0, drink[loser] - int(damage))
    events.append((SYNC_DRINK_INFO, {'err': OK, 'drink_info': _hp(drink, pid)}))
    if drink['my_hp'] and drink['npc_hp']:
        drink['phase'] = 0
        state['drink'] = drink
        events.append((PHASE_START, {'err': OK, 'phase_idx': 0}))
    else:
        won = not drink['npc_hp']
        stuffs, unpaid = growth.reward(data, tw, npc['hero_success' if won else 'hero_fail'],
                                       bound=bound, rng=rng, now=now)
        state['drink'] = {}
        state['task_num_today'] += 1
        # play_index[544].gameplay_info: daily first participation in
        # 狂饮豪拳. SERVER_DRAFT_POLICY: count a concluded round (win or
        # loss) so opening the UI, quitting or replaying a phase never pays.
        if day_play.DAY_PLAY in data:
            day_play.credit(data, tw, 544, now)
        if won:
            state['last_win_ts'] = now
        else:
            state['drunk_level'] = state.get('drunk_level', 0) + 1
        events.append((GAME_RESULT, {'err': OK, 'win_pid': pid if won else NPC_KEY,
                                     'npc_no': npc['no_npc']}))
    return OK, {'events': events, 'stuffs': stuffs, 'unpaid': unpaid}


def quit_drink(data, tw, now):
    _need_gallant(data)
    haoxia_of(data, tw, now)['drink'] = {}
    return OK, {'events': [(QUIT_GAME, {'err': OK})]}


def turn_punish(data, flag):
    _need_gallant(data)
    data.setdefault('haoxia', {})['punish_switch'] = bool(flag)
    return OK, {'events': [(SWITCH_PVP_PUNISH, {'err': OK, 'punish_switch': bool(flag)})]}


# 豪侠: talismans. Payloads are (event, data) like the drinking ones.

def _symbol(data):
    _need_gallant(data)
    return dict(data.get('haoxia', {}).get('symbol', {}))


def _store_symbol(data, symbol):
    data.setdefault('haoxia', {})['symbol'] = symbol


def _event(event, **fields):
    return OK, {'events': [(event, {'err': OK, **fields})]}


def start_draw(data):
    symbol = _symbol(data)
    return _event(SYNC_QUESTION, question_id=symbol.get('quest') or None)


def choose_hard(data, tw, now, hard, rng=growth.RANDOM):
    symbol = _symbol(data)
    row = tw.rows['haoxia_huafu'].get(hard)
    if row is None:
        return ERR_HUAFU_HARD_NO_CONFIG, {}
    level = max(1, data.get('identity', {}).get('haoxia_level', 1))
    if hard > tw.rows['haoxia_cultivate'][level]['max_level_draw']:
        return ERR_HUAFU_HARD_LEVEL, {}
    if symbol.get('state'):
        return ERR_HUAFU_HARD_DRAWING, {}
    wallet = data.setdefault('chivalrous', {})
    if wallet.get('xiayi', 0) < row['cost']:
        return ERR_HUAFU_NOT_ENOUGH_XIAYI, {}
    wallet['xiayi'] = wallet.get('xiayi', 0) - row['cost']
    quest = rng.choice(row['id_question'])
    _store_symbol(data, {'hard': hard, 'quest': quest, 'state': DRAWING, 'ts': now})
    return _event(START_DRAW, quest_id=quest)


def finish_draw(data, url, use_taisui):
    symbol = _symbol(data)
    if symbol.get('state') != DRAWING:
        return ERR_HUAFU_DRAW_STATE_END, {}
    if use_taisui:
        raise Unsupported('taisui_talisman_effect_unknown')
    _store_symbol(data, {**symbol, 'url': url, 'state': SUBMITTED})
    return _event(SUBMIT_DRAW, url=url, use_taisui=False, quest_id=symbol['quest'])


def confirm_symbol(data, tw, is_ok, *, bound):
    symbol = _symbol(data)
    if symbol.get('state') != SUBMITTED:
        return ERR_HUAFU_DRAW_STATE_END, {}
    if is_ok:
        number = tw.rows['haoxia_huafu'][symbol['hard']]['stuffid']
        day_play.grant(data, tw, {number: 1}, bound=bound)
        _store_symbol(data, {})
    else:
        _store_symbol(data, {**symbol, 'url': '', 'state': DRAWING})
    return _event(HUAFU_CONFIRM, critical=False, is_ok=bool(is_ok))


def break_draw(data):
    _symbol(data)
    _store_symbol(data, {})
    return _event(BREAK_DRAW)


# 聚义平冤

def next_refresh(tw, now):
    hours, minutes, seconds = tw.get('refresh_config', 1)['default_refresh_time']
    day = day_play.game_day(tw, now) + timedelta(days=1)
    return int(datetime(day.year, day.month, day.day, hours, minutes, seconds,
                        tzinfo=day_play.TZ).timestamp())


def _add(mapping, key, amount):
    result = dict(mapping)
    result[key] = result.get(key, 0) + amount
    if result[key] <= 0:
        del result[key]
    return result


def bounty_page(rpc_data, *, boards=(), viewer=None, now=0):
    """Only persisted, unclaimed listings from other owners may be shown."""
    page, play = rpc_data.get('page_index', 0), rpc_data.get('play_index', 0)
    if type(page) is not int or type(play) is not int:
        raise Unsupported('invalid_bounty_page')
    # reward_service.rpc_reward_fetch_data_back:287 reads play_inx per row.
    rows = []
    for pid, public in boards:
        if pid == viewer:
            continue
        for sid, item in public.items():
            if (type(item) is dict and item.get('ID') == sid and not item.get('fetch')
                    and item['start_ts'] <= now < item['end_ts'] and (not play or play == item['No'])):
                rows.append(dict(ID=sid, pid=pid, play_inx=item['No'], inst_no=item['inst_no'],
                                 start_ts=item['start_ts'], cost=item['cost'], num=item['num']))
    return OK, dict(total_task_num=len(rows), page_inx=page, play_inx=play, data=rows,
                    page_count=int(bool(rows)))


def publish_bounty(data, tw, now, play_id, count, cost_count, inst_no):
    row = tw.rows['play_index'].get(play_id)
    if not row or not row.get('can_post_reward') or not row.get('poster_reward_cost_token_least'):
        return ERR_XUANSHANG_CANNOT_XUANSHANG, {}
    token, least = row['poster_reward_cost_token_least']
    if count < 1 or cost_count < least:
        return ERR_XUANSHANG_STUFF_COST_NUM, {}
    board = data.get('xuanshang', {})
    if board.get('num_map', {}).get(play_id, 0) + count > row.get('daily_max', 0):
        return ERR_XUANSHANG_DAY_PLAY_NUM, {}
    total = count * cost_count
    low = min(total, held(data, TOKEN_LOW)) if token == TOKEN_LOW else 0
    high = total - low
    if held(data, TOKEN_HIGH) < high:
        return ERR_XUANSHANG_STUFF_COUNT, {}
    # A personal receipt cannot establish a shared claim or settle an
    # activity completed by a second player. Old escrow remains refundable.
    return ERR_XUANSHANG_CANNOT_XUANSHANG, {}


def _bounty(data, item_id):
    item = data.get('xuanshang', {}).get(item_id)
    return item if type(item) is dict and item.get('ID') == item_id else None


def cancel_bounty(data, tw, item_id, *, bound):
    item = _bounty(data, item_id)
    if item is None:
        raise Unsupported('bounty_unknown')
    if item.get('fetch'):
        return ERR_XUANSHANG_HAS_FETCH, {}
    refund = {number: amount for number, amount in (
        (TOKEN_LOW, item.get('paid_low', 0)), (TOKEN_HIGH, item.get('paid_high', 0))) if amount}
    day_play.grant(data, tw, refund, bound=bound)
    board = data['xuanshang']
    del board[item_id]
    board['num_map'] = _add(board.get('num_map', {}), item['No'], -item['num'])
    board['instance_num_map'] = _add(board.get('instance_num_map', {}), item['inst_no'],
                                     -item['num'])
    return OK, {}


def fetch_bounty(data, item_id):
    """No other character posts, so only the refusals are reachable."""
    own = _bounty(data, item_id)
    return (ERR_XUANSHANG_CANNOT_FETCH_SELF if own else ERR_XUANSHANG_FETCH_CANNOT_FIND_IN_STUB), {}
