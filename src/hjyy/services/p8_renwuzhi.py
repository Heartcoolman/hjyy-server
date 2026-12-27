"""浮生星阵 (renwuzhi) draw / card / task / poker rules at TW 63.1.1.79.

server-only draft. Evidence comes from the archived TW client scripts and the
locked ``runtime/HJYY-Dev/tw-typed-p8-xingzhen/tables`` rows:

Draw (hexm/common/property_define/avatar/renwuzhi_draw_card.py,
renwuzhi_draw_card_utils.py, renwuzhi_consts.py; net callback
rpc_persona_drawcard_draw({'event','e_c','data'})):
- Events 1 buy, 2 once, 3 ten, 4 extra, 5 monthly, 6 hundred, 7 exchange,
  8 theme collection, 9 total times, 11 total times new, 12 fanli.
- Cost / window / daily limit / pending-extra checks follow CardPool.draw_once,
  draw_ten_times, draw_100_times; reject stone rows use reward_reject_1(_c)
  and reject_info[2] (once) / reject_info[3] (ten).
- Reward rows roll fixed_stuff, random_card, random_stuff_list and
  sub_reward_list. Auto-open boxes (shangcheng_box_auto_open == 1, subtype == 1,
  related_box_num) roll related_box_num by related_box_weight and their cards
  and stuffs join the reward; other stuffs go straight to the normal bag.
- _obtain_cards creates a 16-character base64 card id, namesake = count - 1,
  enhance/rank 0, or adds count to an existing card's namesake, and informs
  rpc_renwuzhi_card_obtain_inform(card_id, card_no, count, is_new).
- no_rarity_times mirrors _deal_no_rarity_times exactly (including its
  for/else edge); latest_trigger queues extra_reward(_c) and resets the count.
- Claim methods mirror BaodiReward / MonthlyRewards / CardPool.

Card (hexm/common/property_define/avatar/renwuzhi_card.py,
renwuzhi_card_manager.py, renwuzhi_card_consts.py):
- Enhance uses renwuzhi_card_enhance_exp levelling (get_enhance_level_and_power),
  rankup uses renwuzhi_card_rankup costs and namesake, resolve repeats
  dismantle_reward pieces, inherit transfers int(ratio * source.power), refine
  rolls renwuzhi_refine_attr_weight -> renwuzhi_refine_attr.valid_numeric and
  renwuzhi_refine_quality_weight -> quality_range via random.choice, then
  confirm copies candidate to committed. Plans save slots 1..5 in one of 3
  plans; switch enforces plan_switch_cd.
- gui/controller/card_peiyang/renwuzhi_card_peiyang_tab.py:367-395,500
  maps jinjie / qianghua / jicheng to gameplay_opening_rule 138/139/140.
  Lianxing uses 137 and opens at 140, outside the live ceiling. on_loaded
  reports 143094/143093 for jinjie/qianghua. SERVER_DRAFT_POLICY: the two
  tabs without an explicit error use ERR_LADDER_LEVEL_LIMIT from
  renwuzhi_card_consts.py:128 for the integer *_back result.

Task (renwuzhi_task_story, renwuzhi_task_story_node, client
renwuzhi_task_service.py): start/continue checkpoints and stage rewards.

Poker (renwuzhi_poker_param[1], renwuzhi_poker_prop): exchange_token buys the
next buy_chouma row with gold (base.gold), signature checks name_limit and
mirrors rpc_persona_poker_signature_back's event 5.

SERVER_DRAFT_POLICY (all offline choices, no client verification):
- renwuzhi_draw_card start_time/end_time/reward_change_time use Asia/Taipei.
- TW stuff_consts:839–840 routes 3154 to renwuzhi_stuffs_data. Some
  later tickets (e.g. 3169164) retain the ordinary stuff type 3.
- RewardPack fields extra_reward_list, gold, exp and gamescore are ignored
  (the reward-pack implementation is not in the archived client); stage
  rewards therefore grant fixed_stuff only. Daily/monthly base-card schedule
  tables (renwuzhi_base_card_refresh / _reward / _schedule / _details) are not
  in the locked table set: monthly_rewards.draw_times is incremented on type 1
  draws, monthly baodi claims report 143027 when an unreceived record exists;
  buy_stuff / exchange_stuff report ERR_UNKNOWN because shop/price tables are
  missing; type 5 pools skip the missing xy lottery tables.
- refresh_config[1].default_refresh_time defines the Taipei date stored in hidden
  draw_reset_day / purchase_reset_day / ziwei daily_reset_day.
- draw state writes are transactional: services run on a copy of the touched
  roots and commit only on a successful, applied operation.
- refine has no persisted cooldown field in RenWuZhiCardRefine, so 129332 is
  never emitted; type 2/3 exclude/include card lists are checked against the
  card number as 129334.
- resolve ignores random_card entries of dismantle rewards (all archived
  dismantle rewards are fixed stuff).
- task_stage_reward's no-arg S2C callback does not exist on the client; the
  handler commits and flushes without replying on success (errors also do not
  reply, matching the client which sends without waiting).
- poker exchange keeps the authoritative balance in hidden token_balance and
  adds festival_coins[1141] only when the merged base schema declares it
  (p8_xingzhen.BASE_FIELDS).
"""
import base64
import copy
import random
import time
from datetime import date, datetime, timedelta

from hjyy.services import day_play
from hjyy.services.item_routing import GRANT_BAGS
from hjyy.sync.p10_inventory import STAR_BAG
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.sync.p8_xingzhen import (
    CARDS_ROOT, DRAW_ROOT, POKER_ROOT, TASK_ROOT, fill_draw_pool,
)

DAY_RESET_HOURS = 5
POKER_CHIP_TYPE = 1141
EVENT_BUY_STUFF = 1
EVENT_DRAW_ONCE = 2
EVENT_DRAW_TEN = 3
EVENT_RECEIVE_EXTRA_REWARD = 4
EVENT_RECEIVE_MONTHLY_BAODI_REWARD = 5
EVENT_DRAW_100 = 6
EVENT_EXCHANGE_STUFF = 7
EVENT_RECEIVE_THEME_COLLECTION_REWARD = 8
EVENT_RECEIVE_TOTAL_TIMES_REWARD = 9
EVENT_RECEIVE_TOTAL_TIMES_REWARD_NEW = 11
EVENT_RECEIVE_FANLI_REWARD = 12
EVENT_POKER_UPDATE_SIGNATURE = 5

ERR_OK = 0
ERR_UNKNOWN = 1
ERR_INVALID_PARA = 3

# draw errors (hexm/common/errcode.py)
ERR_DRAW_NOT_OPEN = 129313
ERR_DRAW_MONEY_NOT_ENOUGH = 129287
ERR_DRAW_PAYMENT_NOT_ENOUGH = 129289
ERR_DRAW_REJECT_ONLY_IN_BASE = 129290
ERR_DRAW_NO_EXTRA_REWARD = 129291
ERR_DRAW_DRAW_TOO_MANY_TIMES = 102369
ERR_DRAW_MONTHLY_ONLY_BASE = 143026
ERR_DRAW_REWARD_ID_NOT_MET = 143027
ERR_DRAW_REWARD_GOTTEN = 143031
ERR_DRAW_NOT_MEET_REWARD = 143124
ERR_DRAW_PRE_REWARD = 143332

# card errors (RenWuZhiCardErrCode)
ERR_NO_CARD = 129266
ERR_CARD_LEVEL = {138: 143094, 139: 143093, 140: 112006, 137: 112006}
ERR_MATERIAL_INSUFFICIENT = 129267
ERR_ENHANCE_TO_LIMIT = 129268
ERR_ENHANCE_MATERIAL_ILLEGAL = 129269
ERR_RANKUP_TO_LIMIT = 129270
ERR_NAMESAKE_INSUFFICIENT = 129271
ERR_INHERIT_FROM_ZERO_POWER = 129272
ERR_INHERIT_TO_FULL_ENHANCE = 129273
ERR_INHERIT_FORBID_SELF = 129274
ERR_INHERIT_FROM_EQUIPED = 129275
ERR_RESOLVE_NOTHING = 129276
ERR_INVALID_SLOT = 129277
ERR_DUPLICATED_SLOT = 129278
ERR_INVALID_PLAN_INDEX = 129279
ERR_INVALID_MIAOWU_LINK = 129280
ERR_PLAN_INDEX_NOT_CHANGE = 129281
ERR_PLAN_WITHIN_SWITCH_CD = 129282
ERR_REFINE_WITHIN_CD = 129332
ERR_REFINE_INVALID_TYPE = 129333
ERR_REFINE_INVALID_RARITY = 129334
ERR_REFINE_INVALID_RANK = 129335
ERR_REFINE_INVALID_ENHANCE = 129336
ERR_REFINE_INVALID_STUFF = 129337
ERR_REFINE_MONEY_INSUFFICIENT = 129338
ERR_REFINE_NOTHING_TO_CONFIRM = 129339

# task errors
ERR_TASK_HAS_GET = 102332
ERR_TASK_HAS_NOT_OPEN = 102333
ERR_TASK_HAS_RELY_NOT_FINISH = 102334
ERR_TASK_START_NUM_NO_ENOUGH = 102335
ERR_TASK_ONLY_CONTINUE = 102336
ERR_TASK_NO_CONTINUE = 102337
ERR_TASK_NO_BACK = 102391
ERR_TASK_NO_BACK_NODE = 102392

# poker errors
ERR_POKER_EXCHANGE_DAY_TIMES_REACH_LIMIT = 129255
ERR_POKER_EXCHANGE_MONEY_NOT_ENOUGH = 129287

EQUIP_PLAN_INDEX_NUM = 3   # renwuzhi_card_consts.EQUIP_PLAN_INDEX_NUM
EQUIP_PLAN_SLOT_NUM = 5    # renwuzhi_card_consts.EQUIP_PLAN_SOLT_NUM

CARD_CONTAINER_KEYS = frozenset((
    'equip_plans', 'current_plan', 'current_buffs', 'current_passive_skills',
    'diy_is_saving', 'can_diy_card_nos',
))


# --------------------------------------------------------------------------
# Generic helpers

def day_index(now, tw=None):
    """Date ordinal, distinct from the legacy Unix day number in the same field."""
    if tw is not None:
        return day_play.game_day(tw, now).toordinal()
    # Table-free callers use TW 63.1.1.79 refresh_config[1] = (5, 0, 0).
    local = datetime.fromtimestamp(now, day_play.TZ)
    return (local - timedelta(hours=DAY_RESET_HOURS)).date().toordinal()


def advance_day(root, key, now, tw):
    """Migrate once, keeping counters if the old 13:00 day overlaps today."""
    day = day_index(now, tw)
    previous = root.get(key)
    root[key] = day
    # A 05:00–13:00 purchase was stamped yesterday in the old format.
    # Without a per-action timestamp it must survive even a post-13:00 login.
    unix_day = day - date(1970, 1, 1).toordinal()
    return previous not in (day, unix_day, unix_day - 1)


def _ts(tp):
    return int(datetime(*tp, tzinfo=day_play.TZ).timestamp())


def _in_window(row, now):
    start = row.get('start_time')
    if start and now < _ts(start):
        return False
    end = row.get('end_time')
    if end and now >= _ts(end):
        return False
    return True


def _work(state, roots):
    if NORMAL_BAG in roots:
        roots = set(roots).union(GRANT_BAGS)
    return {root: copy.deepcopy(state[root]) for root in roots if root in state}


def _commit(state, work):
    for root, value in work.items():
        state[root] = value


def _materials(state, number):
    for root in (STAR_BAG, NORMAL_BAG):
        bag = state.get(root, {})
        for key, item in item_entries(bag):
            if item.get('No') == number:
                yield bag, key, item


def _bag_count(state, number):
    return sum(item['wrap_count'] for _, _, item in _materials(state, number))


def _bag_take(state, number, amount):
    if amount <= 0:
        return True
    if _bag_count(state, number) < amount:
        return False
    stacks = sorted(_materials(state, number), key=lambda entry: entry[2]['index'])
    for bag, key, item in stacks:
        take = min(item['wrap_count'], amount)
        item['wrap_count'] -= take
        amount -= take
        if not item['wrap_count']:
            del bag[key]
        if not amount:
            return True
    return False


def _spend_gold(state, amount):
    base = state.get('base')
    if not isinstance(base, dict) or base.get('gold', 0) < amount:
        return False
    base['gold'] = base.get('gold', 0) - amount
    return True


def _weighted(rng, options, weight_index):
    options = tuple(options)
    if not options:
        return None
    total = 0
    for option in options:
        weight = int(option[weight_index])
        if weight > 0:
            total += weight
    if total <= 0:
        return None
    roll = rng.randrange(total)
    for option in options:
        weight = int(option[weight_index])
        if weight <= 0:
            continue
        if roll < weight:
            return option
        roll -= weight
    return None


def _weight_index(rng, weights, length):
    weights = tuple(weights)
    pairs = [(i, int(weights[i]) if i < len(weights) else 0) for i in range(length)]
    total = sum(weight for _, weight in pairs if weight > 0)
    if total <= 0:
        return 0
    roll = rng.randrange(total)
    for index, weight in pairs:
        if weight <= 0:
            continue
        if roll < weight:
            return index
        roll -= weight
    return 0


# --------------------------------------------------------------------------
# Rewards, bags, auto-open boxes and cards

def roll_reward(tw, reward_no, rng, depth=0):
    """Roll one TW rewards row -> (cards {card_no: count}, stuffs {no: count})."""
    cards, stuffs = {}, {}
    if depth > 8:
        return cards, stuffs
    row = tw.rows['rewards'].get(reward_no)
    if not row:
        return cards, stuffs
    for item in row.get('fixed_stuff') or ():
        number, low, high = item[0], item[1], item[2]
        count = low if low == high else rng.randint(low, high)
        if number and count > 0:
            stuffs[number] = stuffs.get(number, 0) + count
    picked = _weighted(rng, row.get('random_card') or (), 2)
    if picked and picked[0] and picked[1] > 0:
        cards[picked[0]] = cards.get(picked[0], 0) + picked[1]
    for group in row.get('random_stuff_list') or ():
        picked = _weighted(rng, group, 2)
        if picked and picked[0] and picked[1] > 0:
            stuffs[picked[0]] = stuffs.get(picked[0], 0) + picked[1]
    for group in row.get('sub_reward_list') or ():
        picked = _weighted(rng, group, 1)
        if picked:
            sub_cards, sub_stuffs = roll_reward(tw, picked[0], rng, depth + 1)
            for no, count in sub_cards.items():
                cards[no] = cards.get(no, 0) + count
            for no, count in sub_stuffs.items():
                stuffs[no] = stuffs.get(no, 0) + count
    return cards, stuffs


def is_auto_open_box(tw, stuff_no):
    row = tw.rows['stuff_items'].get(stuff_no) or {}
    return (row.get('shangcheng_box_auto_open') == 1
            and row.get('subtype') == 1
            and bool(row.get('related_box_num')))


def open_box(tw, stuff_no, count, rng):
    """Roll ``count`` auto-open boxes -> (cards, stuffs)."""
    row = tw.rows['stuff_items'].get(stuff_no) or {}
    numbers = row.get('related_box_num') or ()
    weights = row.get('related_box_weight') or ()
    cards, stuffs = {}, {}
    if not numbers or count <= 0:
        return cards, stuffs
    for _ in range(count):
        index = _weight_index(rng, weights, len(numbers))
        reward_no = numbers[index] if 0 <= index < len(numbers) else numbers[0]
        sub_cards, sub_stuffs = roll_reward(tw, reward_no, rng)
        for no, amount in sub_cards.items():
            cards[no] = cards.get(no, 0) + amount
        for no, amount in sub_stuffs.items():
            stuffs[no] = stuffs.get(no, 0) + amount
    return cards, stuffs


def _grant_rolled(state, tw, items, cards, stuffs, rng):
    """Grant rolled stuffs (recursively auto-opening flagged boxes) -> cards."""
    result = dict(cards)
    pending = dict(stuffs)
    guard = 0
    while pending and guard < 10000:
        guard += 1
        number, count = pending.popitem()
        if count <= 0:
            continue
        if is_auto_open_box(tw, number):
            box_cards, box_stuffs = open_box(tw, number, count, rng)
            for no, amount in box_cards.items():
                result[no] = result.get(no, 0) + amount
            for no, amount in box_stuffs.items():
                pending[no] = pending.get(no, 0) + amount
        else:
            items.grant(state, number, count)
    return result


def grant_reward(state, tw, items, reward_no, rng):
    """Roll and apply one reward row -> cards obtained (including box cards)."""
    cards, stuffs = roll_reward(tw, reward_no, rng)
    return _grant_rolled(state, tw, items, cards, stuffs, rng)


def _open_or_grant(state, tw, items, stuff_no, count, rng):
    """festival_consts.add_auto_open_box_reward -> (cards, has_reward)."""
    if is_auto_open_box(tw, stuff_no):
        box_cards, box_stuffs = open_box(tw, stuff_no, count, rng)
        cards = _grant_rolled(state, tw, items, box_cards, box_stuffs, rng)
        return cards, bool(cards or box_stuffs)
    if stuff_no in tw.rows['stuff_items'] and count > 0:
        items.grant(state, stuff_no, count)
        return {}, True
    return {}, False


def _new_card_id(root, rng):
    while True:
        value = rng.getrandbits(96)
        cid = base64.b64encode(value.to_bytes(12, 'big')).decode('ascii')
        if cid not in root:
            return cid


def _iter_cards(cards_root):
    if not isinstance(cards_root, dict):
        return
    for key, value in cards_root.items():
        if key in CARD_CONTAINER_KEYS:
            continue
        if isinstance(value, dict) and 'No' in value:
            yield key, value


def obtain_cards(work, tw, cards, rng, informs):
    """Apply random_card results to renwuzhi_cards and queue obtain informs."""
    if not cards:
        return
    root = work.get(CARDS_ROOT)
    if not isinstance(root, dict):
        root = {}
        work[CARDS_ROOT] = root
    for card_no, count in cards.items():
        if count <= 0 or card_no not in tw.rows['renwuzhi_card']:
            continue
        existing = None
        for cid, card in _iter_cards(root):
            if card.get('No') == card_no:
                existing = (cid, card)
                break
        if existing is not None:
            card = existing[1]
            card['namesake'] = card.get('namesake', 0) + count
            informs.append((existing[0], card_no, count, False))
        else:
            cid = _new_card_id(root, rng)
            root[cid] = {
                'ID': cid, 'No': card_no, 'namesake': count - 1, 'power': 0,
                'enhance_level': 0, 'rank': 0, 'custom_wuzhi': 0, 'refine_info': {},
            }
            informs.append((cid, card_no, count, True))


def _merge_cards(*dicts):
    result = {}
    for mapping in dicts:
        for no, count in mapping.items():
            result[no] = result.get(no, 0) + count
    return result


# --------------------------------------------------------------------------
# Draw pools

def normalize_pool(pool, pool_index, now, tw=None):
    work = copy.deepcopy(pool) if isinstance(pool, dict) else {}
    fill_draw_pool(work, pool_index)
    if advance_day(work, 'draw_reset_day', now, tw):
        work['draw_times_today'] = 0
    return work


def _pool_for(work, tw, pool_index, now):
    root = work.setdefault(DRAW_ROOT, {})
    pool = normalize_pool(root.get(pool_index), pool_index, now, tw)
    root[pool_index] = pool
    return pool


def _ok(event, data=None):
    return {'event': event, 'e_c': ERR_OK, 'data': data if data is not None else {}}


def _err(event, code):
    return {'event': event, 'e_c': code, 'data': {}}


def _base_reward_no(row, now):
    change = row.get('reward_change_time')
    if change and now >= _ts(change):
        return row.get('reward_base_c') or row.get('reward_base')
    return row.get('reward_base')


def _extra_reward_no(row, now):
    change = row.get('reward_change_time')
    if change and now >= _ts(change):
        return row.get('extra_reward_c') or row.get('extra_reward')
    return row.get('extra_reward')


def _reject_choice(state, tw, row, reject_stuff, now, ten):
    base = _base_reward_no(row, now)
    if not reject_stuff:
        return ERR_OK, (), base
    if row.get('type') != 1:
        return ERR_DRAW_REJECT_ONLY_IN_BASE, (), None
    found = None
    for tp in row.get('reject') or ():
        if tp[0] == reject_stuff:
            found = tp
            break
    if found is None:
        return ERR_INVALID_PARA, (), None
    need = found[3] if ten else found[2]
    if _bag_count(state, found[0]) < need:
        return ERR_DRAW_PAYMENT_NOT_ENOUGH, (), None
    rewards = row.get('reward_reject_1')
    change = row.get('reward_change_time')
    if change and now >= _ts(change):
        rewards = row.get('reward_reject_1_c') or rewards
    reward_no = 0
    for pair in rewards or ():
        if pair[1] == found[1]:
            reward_no = pair[0]
            break
    if not reward_no:
        return ERR_INVALID_PARA, (), None
    return ERR_OK, ((found[0], need),), reward_no


def _payment_plan(state, row, count):
    stuff_type = row.get('stuff_type')
    if stuff_type == 1:
        if count == 100:
            return ERR_UNKNOWN, None
        options = row.get('expend_10' if count >= 10 else 'expend_1') or ()
        for stuff_no, need in options:
            if _bag_count(state, stuff_no) >= need:
                return ERR_OK, [(stuff_no, need)]
        return ERR_DRAW_PAYMENT_NOT_ENOUGH, None
    if stuff_type == 2:
        if count == 100:
            hundred = row.get('hundred_lottery')
            if not hundred:
                return ERR_DRAW_PAYMENT_NOT_ENOUGH, None
            stuff_no, need = hundred[0], hundred[1]
            if _bag_count(state, stuff_no) < need:
                return ERR_DRAW_PAYMENT_NOT_ENOUGH, None
            return ERR_OK, [(stuff_no, need)]
        need = (row.get('consume') or (0, 0))[1 if count >= 10 else 0]
        plan = []
        for stuff_no in row.get('stuff') or ():
            if _bag_count(state, stuff_no) < need:
                return ERR_DRAW_PAYMENT_NOT_ENOUGH, None
            plan.append((stuff_no, need))
        return ERR_OK, plan
    return ERR_UNKNOWN, None


def _aggregate(payments):
    totals = {}
    for stuff_no, amount in payments:
        totals[stuff_no] = totals.get(stuff_no, 0) + amount
    return totals


def _pay(state, totals):
    for stuff_no, amount in totals.items():
        if not _bag_take(state, stuff_no, amount):
            return False
    return True


def _common_draw_error(row, pool, count, now):
    if not _in_window(row, now):
        return ERR_DRAW_NOT_OPEN
    if pool.get('rarity_extra_reward') or pool.get('rarity_extra_reward_ls'):
        return ERR_UNKNOWN
    if pool.get('draw_times_today', 0) + count > row.get('day_limit', 0):
        return ERR_DRAW_DRAW_TOO_MANY_TIMES
    return ERR_OK


def _deal_no_rarity_times(tw, pool, row, cards, reject_stuff=None):
    if reject_stuff:
        free = (tw.rows['renwuzhi_consts'].get(1) or {}).get('free_stuff') or ()
        if reject_stuff in free:
            return
    rarity_list = row.get('rarity_list') or ()
    for card_no in cards:
        card_row = tw.rows['renwuzhi_card'].get(card_no) or {}
        if card_row.get('rarity') in rarity_list:
            if pool.get('no_rarity_times'):
                pool['no_rarity_times'] = 0
                break
    else:
        pool['no_rarity_times'] = pool.get('no_rarity_times', 0) + 1


def _theme_card_collection(tw, pool, cards):
    effect = tw.rows['renwuzhi_collect_effect']
    theme = pool.setdefault('theme_collection', {})
    theme_cards = theme.setdefault('cards', {})
    for card_no, count in cards.items():
        if card_no in effect and count > 0:
            theme_cards[card_no] = theme_cards.get(card_no, 0) + count


def _incr_total(row, pool, now, delta):
    total = pool.setdefault('total_draw_times_reward', {})
    total['draw_times'] = total.get('draw_times', 0) + delta
    condition = row.get('condition_times')
    if (condition is None or total['draw_times'] >= condition) and not total.get('ts'):
        total['ts'] = int(now)


def _single_draw(work, tw, items, row, pool, now, rng, informs, reward_no,
                 reject_stuff, deal_no_rarity):
    if reward_no and reward_no in tw.rows['rewards']:
        cards = grant_reward(work, tw, items, reward_no, rng)
        obtain_cards(work, tw, cards, rng, informs)
    else:
        cards = {}
    if deal_no_rarity:
        _deal_no_rarity_times(tw, pool, row, cards, reject_stuff)
    trigger = row.get('latest_trigger')
    if trigger and pool.get('no_rarity_times', 0) >= trigger:
        pool.setdefault('rarity_extra_reward_ls', []).append(_extra_reward_no(row, now))
        pool['no_rarity_times'] = 0
    return cards


def _draw_common_setup(work, tw, pool_index, now):
    if type(pool_index) is not int:
        return ERR_INVALID_PARA, None, None
    row = tw.rows['renwuzhi_draw_card'].get(pool_index)
    if row is None:
        return ERR_DRAW_NOT_OPEN, None, None
    pool = _pool_for(work, tw, pool_index, now)
    return ERR_OK, row, pool


def _draw_once(work, tw, items, pool_index, extra_param, now, rng, informs):
    event = EVENT_DRAW_ONCE
    code, row, pool = _draw_common_setup(work, tw, pool_index, now)
    if code:
        return _err(event, code), informs, False
    code = _common_draw_error(row, pool, 1, now)
    if code:
        return _err(event, code), informs, False
    reject_stuff = None
    if isinstance(extra_param, dict):
        reject_stuff = extra_param.get('reject_stuff') or None
    elif type(extra_param) is int and extra_param:
        reject_stuff = extra_param
    code, plan = _payment_plan(work, row, 1)
    if code:
        return _err(event, code), informs, False
    code, reject_pay, reward_no = _reject_choice(
        work, tw, row, reject_stuff, now, ten=False)
    if code:
        return _err(event, code), informs, False
    totals = _aggregate(list(reject_pay) + list(plan))
    if not reward_no or reward_no not in tw.rows['rewards']:
        return _err(event, ERR_UNKNOWN), informs, False
    if not _pay(work, totals):
        return _err(event, ERR_DRAW_PAYMENT_NOT_ENOUGH), informs, False
    pool['draw_times_today'] = pool.get('draw_times_today', 0) + 1
    _after_draw_counters(tw, row, pool, now, 1)
    if row.get('type') == 2:
        reward_no = _replace_reward_no_by_up(row, reward_no, now)
    cards = _single_draw(work, tw, items, row, pool, now, rng, informs, reward_no,
                         reject_stuff if row.get('type') == 1 else None, True)
    if row.get('type') == 4 and cards:
        _theme_card_collection(tw, pool, cards)
    return _ok(event, {'reward_info': [cards]}), informs, True


def _after_draw_counters(tw, row, pool, now, delta):
    row_type = row.get('type')
    if row_type == 1:
        monthly = pool.setdefault('monthly_rewards', {})
        monthly['draw_times'] = monthly.get('draw_times', 0) + delta
    elif row_type == 2 and row.get('return_reward'):
        _incr_total(row, pool, now, delta)
    elif row_type == 4 and (row.get('condition_times') or row.get('condition_times_more')):
        _incr_total(row, pool, now, delta)
    # type 5 xy lottery tables are not in the locked set (server draft policy).


def _draw_multi(work, tw, items, pool_index, extra_param, now, rng, informs, count):
    event = EVENT_DRAW_TEN if count == 10 else EVENT_DRAW_100
    code, row, pool = _draw_common_setup(work, tw, pool_index, now)
    if code:
        return _err(event, code), informs, False
    if not _in_window(row, now):
        return _err(event, ERR_DRAW_NOT_OPEN), informs, False
    if pool.get('rarity_extra_reward') or pool.get('rarity_extra_reward_ls'):
        return _err(event, ERR_UNKNOWN), informs, False
    if pool.get('draw_times_today', 0) + count > row.get('day_limit', 0):
        return _err(event, ERR_DRAW_DRAW_TOO_MANY_TIMES), informs, False
    reject_stuff = None
    if count == 10 and isinstance(extra_param, dict):
        reject_stuff = extra_param.get('reject_stuff') or None
    code, plan = _payment_plan(work, row, count)
    if code:
        return _err(event, code), informs, False
    if count == 10:
        code, reject_pay, reward_no = _reject_choice(
            work, tw, row, reject_stuff, now, ten=True)
        if code:
            return _err(event, code), informs, False
    else:
        reject_pay = ()
        reward_no = _base_reward_no(row, now)
    totals = _aggregate(list(reject_pay) + list(plan))
    if not reward_no or reward_no not in tw.rows['rewards']:
        return _err(event, ERR_UNKNOWN), informs, False
    if not _pay(work, totals):
        return _err(event, ERR_DRAW_PAYMENT_NOT_ENOUGH), informs, False
    pool['draw_times_today'] = pool.get('draw_times_today', 0) + count
    _after_draw_counters(tw, row, pool, now, count)
    if row.get('type') == 2:
        reward_no = _replace_reward_no_by_up(row, reward_no, now)
    deal = row.get('type') == 1
    records = []
    for _ in range(count):
        cards = _single_draw(work, tw, items, row, pool, now, rng, informs, reward_no,
                             reject_stuff if deal else None, deal)
        records.append(cards)
    records.reverse()
    if row.get('type') == 4:
        for cards in records:
            _theme_card_collection(tw, pool, cards)
    return _ok(event, {'reward_info': records}), informs, True


def _replace_reward_no_by_up(row, reward_no, now):
    start_up = row.get('start_up') or ()
    end_up = row.get('end_up') or ()
    reward_up = row.get('reward_up') or ()
    if not start_up or not (len(start_up) == len(end_up) == len(reward_up)):
        return reward_no
    for index, start in enumerate(start_up):
        if _ts(start) <= now < _ts(end_up[index]):
            return reward_up[index]
    return reward_no


def draw_once(state, tw, items, pool_index, extra_param=None, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _draw_once(work, tw, items, pool_index, extra_param,
                                           now, rng, informs)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def draw_ten_times(state, tw, items, pool_index, extra_param=None, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _draw_multi(work, tw, items, pool_index, extra_param,
                                            now, rng, informs, 10)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def draw_100_times(state, tw, items, pool_index, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _draw_multi(work, tw, items, pool_index, None,
                                            now, rng, informs, 100)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def _receive_rarity_extra_reward(work, tw, items, pool_index, now, rng, informs):
    event = EVENT_RECEIVE_EXTRA_REWARD
    if type(pool_index) is not int:
        return _err(event, ERR_INVALID_PARA), informs, False
    if pool_index not in tw.rows['renwuzhi_draw_card']:
        return _err(event, ERR_DRAW_NOT_OPEN), informs, False
    pool = _pool_for(work, tw, pool_index, now)
    if pool.get('rarity_extra_reward'):
        reward_no = pool['rarity_extra_reward']
    elif pool.get('rarity_extra_reward_ls'):
        reward_no = pool['rarity_extra_reward_ls'][0]
    else:
        reward_no = 0
    if not reward_no or reward_no not in tw.rows['rewards']:
        return _err(event, ERR_DRAW_NO_EXTRA_REWARD), informs, False
    if pool.get('rarity_extra_reward'):
        pool['rarity_extra_reward'] = 0
    else:
        pool['rarity_extra_reward_ls'].pop(0)
    cards = grant_reward(work, tw, items, reward_no, rng)
    obtain_cards(work, tw, cards, rng, informs)
    return _ok(event, {'reward_info': [cards]}), informs, True


def receive_rarity_extra_reward(state, tw, items, pool_index, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _receive_rarity_extra_reward(
        work, tw, items, pool_index, now, rng, informs)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


# persona_base_card_float.py:327–338, persona_base_card_main.py:254 and
# persona_collect_reel.py:501,524 pass integer selection and reward keys.
# Check before any map lookup or storage in BaodiReward (notably fanli_reward).
def _receive_total_times_reward(work, tw, items, pool_index, selected_stuff_no,
                                now, rng, informs):
    event = EVENT_RECEIVE_TOTAL_TIMES_REWARD
    if type(pool_index) is not int or type(selected_stuff_no) is not int:
        return _err(event, ERR_INVALID_PARA), informs, False
    row = tw.rows['renwuzhi_draw_card'].get(pool_index)
    if row is None:
        return _err(event, ERR_DRAW_NOT_OPEN), informs, False
    pool = _pool_for(work, tw, pool_index, now)
    total = pool.setdefault('total_draw_times_reward', {})
    if total.get('draw_times', 0) < (row.get('condition_times') or 0):
        return _err(event, ERR_DRAW_NOT_MEET_REWARD), informs, False
    if total.get('received'):
        return _err(event, ERR_DRAW_REWARD_GOTTEN), informs, False
    options = row.get('condition_reward') or ()
    if not options:
        return _err(event, ERR_UNKNOWN), informs, False
    option = None
    for stuff_no, count in options:
        if stuff_no == selected_stuff_no:
            option = (stuff_no, count)
            break
    if option is None:
        return _ok(event, {}), informs, False
    stuff_no, count = option
    if not is_auto_open_box(tw, stuff_no):
        return _err(event, ERR_UNKNOWN), informs, False
    box_cards, box_stuffs = open_box(tw, stuff_no, count, rng)
    cards = _grant_rolled(work, tw, items, box_cards, box_stuffs, rng)
    if not cards and not box_stuffs:
        return _ok(event, {}), informs, False
    obtain_cards(work, tw, cards, rng, informs)
    _theme_card_collection(tw, pool, cards)
    total['received'] = int(now)
    total['selected_stuffs'] = dict(cards)
    return _ok(event, {'random_reward': cards}), informs, True


def receive_total_times_reward(state, tw, items, pool_index, selected_stuff_no,
                               now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _receive_total_times_reward(
        work, tw, items, pool_index, selected_stuff_no, now, rng, informs)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def _receive_total_times_reward_new(work, tw, items, pool_index, draw_count,
                                    selected_stuff_no, now, rng, informs):
    event = EVENT_RECEIVE_TOTAL_TIMES_REWARD_NEW
    if type(pool_index) is not int or type(selected_stuff_no) is not int:
        return _err(event, ERR_INVALID_PARA), informs, False
    row = tw.rows['renwuzhi_draw_card'].get(pool_index)
    if row is None:
        return _err(event, ERR_DRAW_NOT_OPEN), informs, False
    pool = _pool_for(work, tw, pool_index, now)
    total = pool.setdefault('total_draw_times_reward', {})
    condition_more = row.get('condition_times_more') or ()
    if (type(draw_count) is not int or draw_count > total.get('draw_times', 0)
            or draw_count not in condition_more):
        return _err(event, ERR_DRAW_NOT_MEET_REWARD), informs, False
    rewards_map = total.setdefault('rewards', {})
    for dc in condition_more:
        if dc < draw_count and dc not in rewards_map:
            return _err(event, ERR_DRAW_PRE_REWARD), informs, False
    if draw_count in rewards_map:
        return _err(event, ERR_DRAW_REWARD_GOTTEN), informs, False
    condition_ids = row.get('condition_id') or ()
    index = condition_more.index(draw_count)
    if index >= len(condition_ids):
        return _err(event, ERR_UNKNOWN), informs, False
    baodi = tw.rows['renwuzhi_multi_baodi'].get(condition_ids[index])
    if not baodi:
        return _err(event, ERR_UNKNOWN), informs, False
    selected = None
    for stuff_no, count in baodi.get('reward_stuff') or ():
        if stuff_no == selected_stuff_no:
            selected = (stuff_no, count)
            break
    if selected is not None and not is_auto_open_box(tw, selected[0]):
        return _err(event, ERR_UNKNOWN), informs, False
    normal = baodi.get('normal_reward_stuff')
    cards = {}
    granted_box = False
    if selected is not None:
        box_cards, box_stuffs = open_box(tw, selected[0], selected[1], rng)
        cards = _grant_rolled(work, tw, items, box_cards, box_stuffs, rng)
        granted_box = bool(cards or box_stuffs)
    normal_granted = False
    if normal:
        no, count = normal
        if no in tw.rows['stuff_items'] and count > 0:
            items.grant(work, no, count)
            normal_granted = True
    if not granted_box and not normal_granted:
        return _ok(event, {}), informs, False
    obtain_cards(work, tw, cards, rng, informs)
    if cards:
        _theme_card_collection(tw, pool, cards)
    rewards_map[draw_count] = int(now)
    total.setdefault('selects', {})[draw_count] = selected_stuff_no
    data = {'random_reward': cards} if cards else {}
    return _ok(event, data), informs, True


def receive_total_times_reward_new(state, tw, items, pool_index, draw_count,
                                   selected_stuff_no, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _receive_total_times_reward_new(
        work, tw, items, pool_index, draw_count, selected_stuff_no, now, rng, informs)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def _receive_fanli_reward(work, tw, items, pool_index, fanli_id, choose_index,
                          now, rng, informs):
    event = EVENT_RECEIVE_FANLI_REWARD
    if type(pool_index) is not int or type(fanli_id) is not int or type(choose_index) is not int:
        return _err(event, ERR_INVALID_PARA), informs, False
    row = tw.rows['renwuzhi_draw_card'].get(pool_index)
    if row is None:
        return _err(event, ERR_DRAW_NOT_OPEN), informs, False
    fanli = tw.rows['renwuzhi_multi_fanli'].get(fanli_id)
    if not fanli or fanli_id not in (row.get('return_reward') or ()):
        return _err(event, ERR_INVALID_PARA), informs, False
    options = fanli.get('reward_stuff') or ()
    if options:
        if not 0 <= choose_index < len(options):
            return _err(event, ERR_INVALID_PARA), informs, False
    pool = _pool_for(work, tw, pool_index, now)
    total = pool.setdefault('total_draw_times_reward', {})
    if (fanli.get('condition_times') or 0) > total.get('draw_times', 0):
        return _err(event, ERR_DRAW_NOT_MEET_REWARD), informs, False
    fanli_map = total.setdefault('fanli_reward', {})
    if fanli_id in fanli_map:
        return _err(event, ERR_DRAW_REWARD_GOTTEN), informs, False
    cards = {}
    has_reward = False
    normal = fanli.get('normal_reward_stuff')
    if normal:
        sub, granted = _open_or_grant(work, tw, items, normal[0], normal[1], rng)
        cards = _merge_cards(cards, sub)
        has_reward = has_reward or granted
    if options:
        no, count = options[choose_index]
        sub, granted = _open_or_grant(work, tw, items, no, count, rng)
        cards = _merge_cards(cards, sub)
        has_reward = has_reward or granted
    if not has_reward:
        return _ok(event, {}), informs, False
    obtain_cards(work, tw, cards, rng, informs)
    if cards:
        _theme_card_collection(tw, pool, cards)
    fanli_map[fanli_id] = choose_index
    data = {'random_reward': cards} if cards else {}
    return _ok(event, data), informs, True


def receive_fanli_reward(state, tw, items, pool_index, fanli_id, choose_index,
                         now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _receive_fanli_reward(
        work, tw, items, pool_index, fanli_id, choose_index, now, rng, informs)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def _receive_monthly_baodi_reward(work, tw, items, pool_index, reward_id,
                                  selected_stuff, now, rng, informs):
    event = EVENT_RECEIVE_MONTHLY_BAODI_REWARD
    if type(pool_index) is not int or type(reward_id) is not int:
        return _err(event, ERR_INVALID_PARA), informs, False
    row = tw.rows['renwuzhi_draw_card'].get(pool_index)
    if row is None:
        return _err(event, ERR_DRAW_NOT_OPEN), informs, False
    if row.get('type') != 1:
        return _err(event, ERR_DRAW_MONTHLY_ONLY_BASE), informs, False
    pool = _pool_for(work, tw, pool_index, now)
    monthly = pool.setdefault('monthly_rewards', {})
    entry = monthly.get(reward_id)
    if not isinstance(entry, dict):
        return _err(event, ERR_DRAW_REWARD_ID_NOT_MET), informs, False
    if entry.get('received') or entry.get('received_times', 0) >= 1:
        return _err(event, ERR_DRAW_REWARD_GOTTEN), informs, False
    # renwuzhi_base_card_reward / _show tables are not locked: an unreceived
    # record cannot be paid out in this draft (server draft policy).
    return _err(event, ERR_DRAW_REWARD_ID_NOT_MET), informs, False


def receive_monthly_baodi_reward(state, tw, items, pool_index, reward_id,
                                 selected_stuff=None, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _receive_monthly_baodi_reward(
        work, tw, items, pool_index, reward_id, selected_stuff, now, rng, informs)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def _receive_theme_collection_reward(work, tw, items, pool_index, reward_no,
                                     now, rng, informs):
    event = EVENT_RECEIVE_THEME_COLLECTION_REWARD
    if type(pool_index) is not int or type(reward_no) is not int:
        return _err(event, ERR_INVALID_PARA), informs, False
    row = tw.rows['renwuzhi_draw_card'].get(pool_index)
    if row is None or row.get('type') != 4:
        return _err(event, ERR_INVALID_PARA), informs, False
    reward_row = tw.rows['renwuzhi_draw_card_theme_colletion_reward'].get(reward_no)
    if reward_row is None:
        return _err(event, ERR_INVALID_PARA), informs, False
    pool = _pool_for(work, tw, pool_index, now)
    theme = pool.setdefault('theme_collection', {})
    cards_map = theme.setdefault('cards', {})
    rewards_map = theme.setdefault('rewards', {})
    if rewards_map.get(reward_no):
        return _err(event, ERR_DRAW_REWARD_GOTTEN), informs, False
    for card_no, count in reward_row.get('unlock_condition') or ():
        if cards_map.get(card_no, 0) < count:
            return _err(event, ERR_DRAW_NOT_MEET_REWARD), informs, False
    rewards_map[reward_no] = int(now)
    for stuff_no, count in reward_row.get('personal_reward') or ():
        if count > 0:
            items.grant(work, stuff_no, count)
    return _ok(event, {}), informs, True


def receive_theme_collection_reward(state, tw, items, pool_index, reward_no,
                                    now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG))
    informs = []
    payload, informs, applied = _receive_theme_collection_reward(
        work, tw, items, pool_index, reward_no, now, rng, informs)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def buy_stuff(state, tw, items, use_bound, stuff_dict, pool_index, now=0, rng=None):
    """rpc_renwuzhi_draw_buy_stuff: shop/price tables are not locked."""
    return _err(EVENT_BUY_STUFF, ERR_UNKNOWN), []


def exchange_stuff(state, tw, items, pool_index, stuff_dict, now=0, rng=None):
    """rpc_renwuzhi_draw_exchange_stuff: exchange tables are not locked."""
    return _err(EVENT_EXCHANGE_STUFF, ERR_UNKNOWN), []


# --------------------------------------------------------------------------
# Cards

def _cards_root(work):
    root = work.get(CARDS_ROOT)
    if not isinstance(root, dict):
        return None
    return root


def _find_card(cards_root, card_id):
    if not isinstance(cards_root, dict) or type(card_id) is not str:
        return None
    card = cards_root.get(card_id)
    if isinstance(card, dict) and 'No' in card:
        return card
    return None


def _card_gate(state, tw, card_id, rule):
    if _find_card(_cards_root(state), card_id) is None:
        return ERR_NO_CARD
    level = state.get('base', {}).get('level')
    minimum = tw.get('gameplay_opening_rule', rule)['level']
    if type(level) is not int or level < minimum:
        return ERR_CARD_LEVEL[rule]
    return ERR_OK


def _enhance_row(tw, card_row):
    mode = card_row.get('enhance_mode', 1)
    return tw.rows['renwuzhi_card_enhance'].get(mode) or {}


def _rankup_row(tw, card_row):
    mode = card_row.get('rankup_mode', 1)
    return tw.rows['renwuzhi_card_rankup'].get(mode) or {}


def enhance_level_and_power(tw, power, enhance_exp_no, max_level):
    """Mirror renwuzhi_card_manager.get_enhance_level_and_power."""
    exp_data = tw.rows['renwuzhi_card_enhance_exp'].get(enhance_exp_no) or {}
    level = 0
    total = 0
    for lv in range(1, max_level + 1):
        value = exp_data.get(f'exp_{lv}')
        if not value:
            break
        total += value
        if total > power:
            break
        level = lv
    return level, min(total, power)


def _card_enhance(work, tw, items, card_id, materials):
    root = _cards_root(work)
    card = _find_card(root, card_id)
    if card is None:
        return ERR_NO_CARD, False
    card_row = tw.rows['renwuzhi_card'].get(card.get('No'))
    if card_row is None:
        return ERR_NO_CARD, False
    enh = _enhance_row(tw, card_row)
    limit = enh.get('enhance_limit', 0)
    if card.get('enhance_level', 0) >= limit:
        return ERR_ENHANCE_TO_LIMIT, False
    allowed = (tw.rows['renwuzhi_card_misc'].get(1) or {}).get('enhance_stuff') or ()
    if not isinstance(materials, dict) or not materials:
        return ERR_ENHANCE_MATERIAL_ILLEGAL, False
    stuffs = tw.rows['stuff_items']
    totals = {}
    for stuff_no, count in materials.items():
        if (type(stuff_no) is not int or stuff_no not in allowed
                or stuff_no not in stuffs or type(count) is not int or count <= 0):
            return ERR_ENHANCE_MATERIAL_ILLEGAL, False
        totals[stuff_no] = totals.get(stuff_no, 0) + count
    for stuff_no, count in totals.items():
        if _bag_count(work, stuff_no) < count:
            return ERR_MATERIAL_INSUFFICIENT, False
    total_exp = sum(stuffs[no].get('enhance_card_exp', 0) * count
                    for no, count in totals.items())
    if not _pay(work, totals):
        return ERR_MATERIAL_INSUFFICIENT, False
    new_power = card.get('power', 0) + total_exp
    level, power = enhance_level_and_power(
        tw, new_power, enh.get('enhance_exp_mode', 1), limit)
    card['enhance_level'] = level
    card['power'] = power
    return ERR_OK, True


def card_enhance(state, tw, items, card_id, materials):
    if error := _card_gate(state, tw, card_id, 139):
        return error
    work = _work(state, (CARDS_ROOT, NORMAL_BAG))
    code, applied = _card_enhance(work, tw, items, card_id, materials)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


def _card_rankup(work, tw, items, card_id):
    root = _cards_root(work)
    card = _find_card(root, card_id)
    if card is None:
        return ERR_NO_CARD, False
    card_row = tw.rows['renwuzhi_card'].get(card.get('No'))
    if card_row is None:
        return ERR_NO_CARD, False
    rankup = _rankup_row(tw, card_row)
    limit = rankup.get('rankup_limit', 1)
    rank = card.get('rank', 0)
    if rank >= limit:
        return ERR_RANKUP_TO_LIMIT, False
    costs = rankup.get('rankup_cost') or ()
    namesakes = rankup.get('rankup_cost_sp') or ()
    if rank >= len(costs) or rank >= len(namesakes):
        return ERR_RANKUP_TO_LIMIT, False
    materials = {no: count for no, count in costs[rank] if count > 0}
    namesake_need = namesakes[rank]
    if card.get('namesake', 0) < namesake_need:
        return ERR_NAMESAKE_INSUFFICIENT, False
    for no, count in materials.items():
        if _bag_count(work, no) < count:
            return ERR_MATERIAL_INSUFFICIENT, False
    if not _pay(work, materials):
        return ERR_MATERIAL_INSUFFICIENT, False
    card['namesake'] = card.get('namesake', 0) - namesake_need
    card['rank'] = rank + 1
    return ERR_OK, True


def card_rankup(state, tw, items, card_id):
    if error := _card_gate(state, tw, card_id, 138):
        return error
    work = _work(state, (CARDS_ROOT, NORMAL_BAG))
    code, applied = _card_rankup(work, tw, items, card_id)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


def _card_resolve(work, tw, items, card_id_num, rng):
    if not isinstance(card_id_num, dict):
        return ERR_INVALID_PARA, False
    root = _cards_root(work)
    plans = []
    for card_id, piece in card_id_num.items():
        card = _find_card(root, card_id)
        if card is None:
            return ERR_NO_CARD, False
        if type(piece) is not int or piece <= 0:
            return ERR_INVALID_PARA, False
        namesake = card.get('namesake', 0)
        if namesake <= 0 or namesake < piece:
            return ERR_RESOLVE_NOTHING, False
        card_row = tw.rows['renwuzhi_card'].get(card.get('No'))
        if card_row is None:
            return ERR_NO_CARD, False
        rewards = list(card_row.get('dismantle_reward') or ()) * piece
        plans.append((card, piece, rewards))
    if not plans:
        return ERR_OK, False
    for card, piece, rewards in plans:
        for reward_no in rewards:
            _cards, stuffs = roll_reward(tw, reward_no, rng)
            for no, count in stuffs.items():
                items.grant(work, no, count)
        card['namesake'] = card.get('namesake', 0) - piece
    return ERR_OK, True


def card_resolve(state, tw, items, card_id_num, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (CARDS_ROOT, NORMAL_BAG))
    code, applied = _card_resolve(work, tw, items, card_id_num, rng)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


def _card_inherit(work, tw, card_id, from_card_id):
    root = _cards_root(work)
    target = _find_card(root, card_id)
    source = _find_card(root, from_card_id)
    if target is None or source is None:
        return ERR_NO_CARD, False
    target_row = tw.rows['renwuzhi_card'].get(target.get('No'))
    source_row = tw.rows['renwuzhi_card'].get(source.get('No'))
    if target_row is None or source_row is None:
        return ERR_NO_CARD, False
    if card_id == from_card_id:
        return ERR_INHERIT_FORBID_SELF, False
    if source.get('power', 0) <= 0:
        return ERR_INHERIT_FROM_ZERO_POWER, False
    enh = _enhance_row(tw, target_row)
    limit = enh.get('enhance_limit', 0)
    if target.get('enhance_level', 0) >= limit:
        return ERR_INHERIT_TO_FULL_ENHANCE, False
    plans = root.get('equip_plans') or {}
    for _, plan in plans.items():
        if isinstance(plan, dict) and from_card_id in plan:
            return ERR_INHERIT_FROM_EQUIPED, False
    ratio = (tw.rows['renwuzhi_card_misc'].get(1) or {}).get(
        'enhance_inherit_ratio', 0.8)
    new_power = target.get('power', 0) + int(ratio * source.get('power', 0))
    level, power = enhance_level_and_power(
        tw, new_power, enh.get('enhance_exp_mode', 1), limit)
    target['enhance_level'] = level
    target['power'] = power
    source['enhance_level'] = 0
    source['power'] = 0
    return ERR_OK, True


def card_inherit(state, tw, card_id, from_card_id):
    if error := _card_gate(state, tw, card_id, 140):
        return error
    work = _work(state, (CARDS_ROOT,))
    code, applied = _card_inherit(work, tw, card_id, from_card_id)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


def _refine_type(tw, refine_type):
    if type(refine_type) is int:
        refine_type = str(refine_type)
    if type(refine_type) is not str:
        return None
    if refine_type not in tw.rows['renwuzhi_refine']:
        return None
    return refine_type


def _card_refine(work, tw, items, card_id, refine_type, stuff_no, rng):
    refine_type = _refine_type(tw, refine_type)
    if refine_type is None:
        return ERR_REFINE_INVALID_TYPE, False
    root = _cards_root(work)
    card = _find_card(root, card_id)
    if card is None:
        return ERR_NO_CARD, False
    card_row = tw.rows['renwuzhi_card'].get(card.get('No'))
    if card_row is None:
        return ERR_NO_CARD, False
    sys_d = tw.rows['renwuzhi_refine'][refine_type]
    if card_row.get('rarity') not in (sys_d.get('condition_rarity') or ()):
        return ERR_REFINE_INVALID_RARITY, False
    if card.get('rank', 0) not in (sys_d.get('condition_rankup') or ()):
        return ERR_REFINE_INVALID_RANK, False
    if card.get('enhance_level', 0) not in (sys_d.get('condition_enhance') or ()):
        return ERR_REFINE_INVALID_ENHANCE, False
    exclude = sys_d.get('xl_exclude_nos')
    if exclude and card.get('No') in exclude:
        return ERR_REFINE_INVALID_RARITY, False
    include = sys_d.get('xl_include_nos')
    if include and card.get('No') not in include:
        return ERR_REFINE_INVALID_RARITY, False
    costs = dict(sys_d.get('xl_cost') or ())
    if type(stuff_no) is not int or stuff_no not in costs:
        return ERR_REFINE_INVALID_STUFF, False
    need = costs[stuff_no]
    if _bag_count(work, stuff_no) < need:
        return ERR_REFINE_INVALID_STUFF, False
    token = sys_d.get('xl_token_cost') or ()
    gold_need = token[1] if len(token) >= 2 else 0
    base = work.get('base')
    if not isinstance(base, dict) or base.get('gold', 0) < gold_need:
        return ERR_REFINE_MONEY_INSUFFICIENT, False
    attr_pairs = ((tw.rows['renwuzhi_refine_attr_weight'].get(refine_type) or {})
                  .get('weight_pairs') or ())
    quality_pairs = ((tw.rows['renwuzhi_refine_quality_weight'].get(refine_type) or {})
                     .get('weight_pairs') or ())
    attr_pick = _weighted(rng, attr_pairs, 1)
    quality_pick = _weighted(rng, quality_pairs, 1)
    if attr_pick is None or quality_pick is None:
        return ERR_REFINE_INVALID_TYPE, False
    attr_row = tw.rows['renwuzhi_refine_attr'].get(attr_pick[0])
    quality_row = tw.rows['renwuzhi_refine_quality'].get(quality_pick[0])
    if not attr_row or not quality_row:
        return ERR_REFINE_INVALID_TYPE, False
    attr_name, attr_max = attr_row['valid_numeric']
    low, high = quality_row['quality_range']
    percentage = rng.choice(range(low, high + 1))
    attr_value = int(attr_max * percentage / 100)
    if not _bag_take(work, stuff_no, need):
        return ERR_REFINE_INVALID_STUFF, False
    base['gold'] = base.get('gold', 0) - gold_need
    work['base'] = base
    refine_info = card.setdefault('refine_info', {})
    entry = refine_info.setdefault(refine_type, {})
    entry.setdefault('attr', {})
    entry.setdefault('No', '')
    entry['candidate_attr'] = {attr_name: attr_value}
    entry['candidate_No'] = quality_pick[0]
    return ERR_OK, True


def card_refine(state, tw, items, card_id, refine_type, stuff_no, rng=None):
    if error := _card_gate(state, tw, card_id, 137):
        return error
    rng = rng if rng is not None else random.Random()
    work = _work(state, (CARDS_ROOT, NORMAL_BAG, 'base'))
    code, applied = _card_refine(work, tw, items, card_id, refine_type, stuff_no, rng)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


def _card_refine_confirm(work, tw, card_id, refine_type):
    refine_type = _refine_type(tw, refine_type)
    if refine_type is None:
        return ERR_REFINE_INVALID_TYPE, False
    card = _find_card(_cards_root(work), card_id)
    if card is None:
        return ERR_NO_CARD, False
    entry = (card.get('refine_info') or {}).get(refine_type)
    if not isinstance(entry, dict) or not entry.get('candidate_No'):
        return ERR_REFINE_NOTHING_TO_CONFIRM, False
    entry['attr'] = dict(entry.get('candidate_attr') or {})
    entry['No'] = entry['candidate_No']
    entry['candidate_attr'] = {}
    entry['candidate_No'] = ''
    return ERR_OK, True


def card_refine_confirm(state, tw, card_id, refine_type):
    if error := _card_gate(state, tw, card_id, 137):
        return error
    work = _work(state, (CARDS_ROOT,))
    code, applied = _card_refine_confirm(work, tw, card_id, refine_type)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


def _card_plan_save(work, tw, plan_index, plan_dict, miaowu_link):
    if type(plan_index) is not int or not 1 <= plan_index <= EQUIP_PLAN_INDEX_NUM:
        return ERR_INVALID_PLAN_INDEX, False
    if not isinstance(plan_dict, dict):
        return ERR_INVALID_PARA, False
    root = work.get(CARDS_ROOT)
    if not isinstance(root, dict):
        root = {}
    slots = set()
    entries = []
    for card_id, slot in plan_dict.items():
        if _find_card(root, card_id) is None:
            return ERR_NO_CARD, False
        if type(slot) is not int or not 1 <= slot <= EQUIP_PLAN_SLOT_NUM:
            return ERR_INVALID_SLOT, False
        if slot in slots:
            return ERR_DUPLICATED_SLOT, False
        slots.add(slot)
        entries.append((card_id, slot))
    if type(miaowu_link) is not int or miaowu_link < 0:
        return ERR_INVALID_MIAOWU_LINK, False
    if not isinstance(work.get(CARDS_ROOT), dict):
        work[CARDS_ROOT] = root
    plans = root.setdefault('equip_plans', {})
    last_switch = plans.get('last_switch_ts')
    plan = {'miaowu': 0, 'miaowu_link': miaowu_link, 'link_category': 0}
    for card_id, slot in entries:
        plan[card_id] = slot
    plans[plan_index] = plan
    if last_switch is not None:
        plans['last_switch_ts'] = last_switch
    root['equip_plans'] = plans
    return ERR_OK, True


def card_plan_save(state, tw, plan_index, plan_dict, miaowu_link):
    work = _work(state, (CARDS_ROOT,))
    code, applied = _card_plan_save(work, tw, plan_index, plan_dict, miaowu_link)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


def _card_plan_switch(work, tw, plan_index, now):
    if type(plan_index) is not int or not 1 <= plan_index <= EQUIP_PLAN_INDEX_NUM:
        return ERR_INVALID_PLAN_INDEX, False
    root = _cards_root(work)
    if root is None:
        return ERR_INVALID_PLAN_INDEX, False
    plans = root.get('equip_plans') or {}
    if not isinstance(plans.get(plan_index), dict):
        return ERR_INVALID_PLAN_INDEX, False
    if root.get('current_plan', 0) == plan_index:
        return ERR_PLAN_INDEX_NOT_CHANGE, False
    cooldown = (tw.rows['renwuzhi_card_misc'].get(1) or {}).get('plan_switch_cd', 3)
    last = plans.get('last_switch_ts', 0)
    if int(now) - int(last) < cooldown:
        return ERR_PLAN_WITHIN_SWITCH_CD, False
    root['current_plan'] = plan_index
    plans['last_switch_ts'] = int(now)
    root['equip_plans'] = plans
    return ERR_OK, True


def card_plan_switch(state, tw, plan_index, now=0):
    work = _work(state, (CARDS_ROOT,))
    code, applied = _card_plan_switch(work, tw, plan_index, now)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


def renwuzhi_attr_bonus(state, tw):
    """Collect attributes contributed by every owned card (client collect_numeric).

    Mirrors RenWuZhiCard.get_numeric(is_collect=True) with the avatar level from
    state['base'].get('level', 160), clamped rank/enhance levels, enhancement
    ratio tuple part, plus every committed refine attr (candidate attrs are
    excluded). The extra refine_ji numeric table (renwuzhi_refine_ji_misc) is
    not in the locked archive and is not included (server draft policy).
    """
    cards_root = state.get(CARDS_ROOT) or {}
    avatar_level = (state.get('base') or {}).get('level') or 160
    factor_row = tw.rows['renwuzhi_card_numeric_factor'].get(avatar_level) or {}
    factor = factor_row.get('collect_factor', 1)
    bonus = {}
    for _, card in _iter_cards(cards_root):
        card_row = tw.rows['renwuzhi_card'].get(card.get('No'))
        if not card_row:
            continue
        rankup = _rankup_row(tw, card_row)
        rank_limit = rankup.get('rankup_limit', 1)
        enh = _enhance_row(tw, card_row)
        enhance_limit = enh.get('enhance_limit', 0)
        rank = min(card.get('rank', 0), rank_limit)
        enhance_level = min(card.get('enhance_level', 0), enhance_limit)
        key = f"{card_row.get('value_collect')}_{rank}"
        numeric = tw.rows['renwuzhi_card_numeric'].get(key) or {}
        enhance_values = enh.get('enhance_value') or ()
        for prop_name, base_value in numeric.get('valid_numeric_list') or ():
            scaled = base_value * factor
            first = max(int(scaled), 1)
            if 0 < enhance_level <= len(enhance_values):
                second = max(int(scaled * enhance_values[enhance_level - 1]), 1)
            else:
                second = 0
            bonus[prop_name] = bonus.get(prop_name, 0) + first + second
        refine_info = card.get('refine_info') or {}
        for entry in refine_info.values():
            if not isinstance(entry, dict):
                continue
            for prop_name, value in (entry.get('attr') or {}).items():
                if type(value) is int:
                    bonus[prop_name] = bonus.get(prop_name, 0) + value
    return {name: value for name, value in bonus.items() if value}


# --------------------------------------------------------------------------
# Task / 星旅

def _task_root(work):
    root = work.setdefault(TASK_ROOT, {})
    root.setdefault('stories', {})
    root.setdefault('back_node_ending_value', {})
    root.setdefault('back_node_task_var', {})
    root.setdefault('back_node_route', {})
    root.setdefault('cycle_start_num', 0)
    root.setdefault('cycle_start_num_refresh_ts', 0)
    return root


def _task_start(work, tw, story_no):
    if type(story_no) is not int or story_no not in tw.rows['renwuzhi_task_story']:
        return ERR_TASK_HAS_NOT_OPEN, {}, False
    root = work.get(TASK_ROOT)
    stories = root.get('stories') if isinstance(root, dict) else None
    if isinstance(stories, dict) and story_no in stories:
        return ERR_TASK_HAS_GET, {}, False
    root = _task_root(work)
    story_row = tw.rows['renwuzhi_task_story'][story_no]
    show = story_row.get('show_task') or ()
    root['stories'][story_no] = {
        'ID': story_no, 'finish_task': [], 'stage_reward': {},
        'continue_task_no': show[0] if show else 0, 'now_route': [],
    }
    return ERR_OK, {}, True


def task_start(state, tw, story_no):
    work = _work(state, (TASK_ROOT,))
    code, data, applied = _task_start(work, tw, story_no)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code, data


def _task_continue(work, tw, story_no, node_no):
    if type(story_no) is not int or story_no not in tw.rows['renwuzhi_task_story']:
        return ERR_TASK_HAS_NOT_OPEN, {}, False
    root = work.get(TASK_ROOT)
    story = (root.get('stories') or {}).get(story_no) if isinstance(root, dict) else None
    if not isinstance(story, dict):
        return ERR_TASK_HAS_NOT_OPEN, {}, False
    story_row = tw.rows['renwuzhi_task_story'][story_no]
    finish = story.get('finish_task') or []
    if type(node_no) is not int:
        return ERR_TASK_NO_BACK, {}, False
    if node_no == 0:
        node = 0
        for task_no in story_row.get('show_task') or ():
            if task_no not in finish:
                node = task_no
                break
        if not node:
            return ERR_TASK_NO_CONTINUE, {}, False
    else:
        if node_no not in finish:
            return ERR_TASK_NO_BACK, {}, False
        node_row = tw.rows['renwuzhi_task_story_node'].get(node_no) or {}
        save_point = node_row.get('save_point')
        if save_point is None or save_point not in (root.get('back_node_ending_value') or {}):
            return ERR_TASK_NO_BACK_NODE, {}, False
        node = node_no
    root = _task_root(work)
    story = root['stories'][story_no]
    applied = story.get('continue_task_no') != node
    story['continue_task_no'] = node
    return ERR_OK, {'fetch_task': node}, applied


def task_continue(state, tw, story_no, node_no=0):
    work = _work(state, (TASK_ROOT,))
    code, data, applied = _task_continue(work, tw, story_no, node_no)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code, data


def finish_node(state, tw, story_no, node_no, ending_value=0):
    """Mark one story node finished and record its save point ending value.

    Runtime/task hook helper (not an RPC): appends node_no to finish_task and
    now_route, and writes back_node_ending_value[save_point] when the node row
    declares one. Returns (ok, is_new).
    """
    root = state.get(TASK_ROOT)
    story = (root.get('stories') or {}).get(story_no) if isinstance(root, dict) else None
    if not isinstance(story, dict):
        return False, False
    node_row = tw.rows['renwuzhi_task_story_node'].get(node_no)
    if node_row is None:
        return False, False
    finish = story.setdefault('finish_task', [])
    is_new = node_no not in finish
    if is_new:
        finish.append(node_no)
        story.setdefault('now_route', []).append(node_no)
    save_point = node_row.get('save_point')
    if save_point is not None:
        root.setdefault('back_node_ending_value', {})[save_point] = int(ending_value)
    state[TASK_ROOT] = root
    return True, is_new


def _task_stage_reward(work, tw, items, story_no, stage, now, rng):
    if type(story_no) is not int or story_no not in tw.rows['renwuzhi_task_story']:
        return ERR_TASK_HAS_NOT_OPEN, False
    if type(stage) is not int or stage not in (1, 2, 3):
        return ERR_INVALID_PARA, False
    story_row = tw.rows['renwuzhi_task_story'][story_no]
    root = work.get(TASK_ROOT)
    story = (root.get('stories') or {}).get(story_no) if isinstance(root, dict) else None
    if not isinstance(story, dict):
        return ERR_TASK_HAS_NOT_OPEN, False
    rewards_map = story.setdefault('stage_reward', {})
    if stage in rewards_map:
        return ERR_TASK_HAS_GET, False
    need = story_row.get(f'stage_num_{stage}', 0)
    if len(story.get('finish_task') or []) < need:
        return ERR_TASK_START_NUM_NO_ENOUGH, False
    reward_no = story_row.get(f'stage_reward_{stage}')
    if not reward_no or reward_no not in tw.rows['rewards']:
        return ERR_INVALID_PARA, False
    _cards, stuffs = roll_reward(tw, reward_no, rng)
    for no, count in stuffs.items():
        items.grant(work, no, count)
    rewards_map[stage] = int(now)
    return ERR_OK, True


def task_stage_reward(state, tw, items, story_no, stage, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (TASK_ROOT, NORMAL_BAG))
    code, applied = _task_stage_reward(work, tw, items, story_no, stage, now, rng)
    if code == ERR_OK and applied:
        _commit(state, work)
    return code


# --------------------------------------------------------------------------
# Poker / 天机牌

def _poker_root(work):
    root = work.setdefault(POKER_ROOT, {})
    root.setdefault('signature', '')
    root.setdefault('token_purchase_day_times', 0)
    root.setdefault('token_game_delta', 0)
    root.setdefault('token_balance', 0)
    root.setdefault('purchase_reset_day', 0)
    root.setdefault('renwuzhi_couple', {})
    return root


def _poker_exchange_token(work, tw, now, festival_coins):
    row = tw.rows['renwuzhi_poker_param'].get(1) or {}
    buys = row.get('buy_chouma') or ()
    root = _poker_root(work)
    if advance_day(root, 'purchase_reset_day', now, tw):
        root['token_purchase_day_times'] = 0
    times = root['token_purchase_day_times']
    if times >= len(buys):
        return {'e_c': ERR_POKER_EXCHANGE_DAY_TIMES_REACH_LIMIT, 'token_num': 0}, False
    gold_cost = buys[times][1]
    gain = buys[times][2]
    base = work.get('base')
    if not isinstance(base, dict) or base.get('gold', 0) < gold_cost:
        return {'e_c': ERR_POKER_EXCHANGE_MONEY_NOT_ENOUGH, 'token_num': 0}, False
    base['gold'] = base.get('gold', 0) - gold_cost
    root['token_purchase_day_times'] = times + 1
    root['token_balance'] = root.get('token_balance', 0) + gain
    if festival_coins:
        coins = base.setdefault('festival_coins', {})
        coins[POKER_CHIP_TYPE] = coins.get(POKER_CHIP_TYPE, 0) + gain
    work['base'] = base
    work[POKER_ROOT] = root
    return {'e_c': ERR_OK, 'token_num': gain}, True


def poker_exchange_token(state, tw, now=0, festival_coins=False):
    work = _work(state, (POKER_ROOT, 'base'))
    payload, applied = _poker_exchange_token(work, tw, now, festival_coins)
    if payload['e_c'] == ERR_OK and applied:
        _commit(state, work)
    return payload


def _poker_update_signature(work, tw, text):
    if type(text) is not str:
        return {'event': EVENT_POKER_UPDATE_SIGNATURE, 'e_c': ERR_INVALID_PARA}, False
    row = tw.rows['renwuzhi_poker_param'].get(1) or {}
    limit = row.get('name_limit', 11)
    if len(text) > limit:
        return {'event': EVENT_POKER_UPDATE_SIGNATURE, 'e_c': ERR_INVALID_PARA}, False
    root = _poker_root(work)
    applied = root.get('signature') != text
    root['signature'] = text
    return {'event': EVENT_POKER_UPDATE_SIGNATURE, 'e_c': ERR_OK}, applied


def poker_update_signature(state, tw, text):
    work = _work(state, (POKER_ROOT,))
    payload, applied = _poker_update_signature(work, tw, text)
    if payload['e_c'] == ERR_OK and applied:
        _commit(state, work)
    return payload


__all__ = [
    'DAY_RESET_HOURS', 'POKER_CHIP_TYPE', 'EVENT_POKER_UPDATE_SIGNATURE',
    'EVENT_DRAW_ONCE', 'EVENT_DRAW_TEN', 'EVENT_DRAW_100',
    'EVENT_RECEIVE_EXTRA_REWARD', 'EVENT_RECEIVE_MONTHLY_BAODI_REWARD',
    'EVENT_RECEIVE_THEME_COLLECTION_REWARD', 'EVENT_RECEIVE_TOTAL_TIMES_REWARD',
    'EVENT_RECEIVE_TOTAL_TIMES_REWARD_NEW', 'EVENT_RECEIVE_FANLI_REWARD',
    'roll_reward', 'is_auto_open_box', 'open_box', 'grant_reward', 'obtain_cards',
    'normalize_pool', 'draw_once', 'draw_ten_times', 'draw_100_times',
    'receive_rarity_extra_reward', 'receive_total_times_reward',
    'receive_total_times_reward_new', 'receive_fanli_reward',
    'receive_monthly_baodi_reward', 'receive_theme_collection_reward',
    'buy_stuff', 'exchange_stuff', 'enhance_level_and_power', 'card_enhance',
    'card_rankup', 'card_resolve', 'card_inherit', 'card_refine',
    'card_refine_confirm', 'card_plan_save', 'card_plan_switch',
    'renwuzhi_attr_bonus', 'task_start', 'task_continue', 'finish_node',
    'task_stage_reward', 'poker_exchange_token', 'poker_update_signature',
    'NormalItems',
]
