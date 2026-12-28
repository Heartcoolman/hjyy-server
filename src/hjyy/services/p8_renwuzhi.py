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
TaskService._finish_cut_scene_cb:1327 sends the objective before E_CUTSCENE_END.
CutsceneManager.clean_up:619–635 drains the callback before CUTSCENE_EXIT
and sa_logger_cg_action. TaskManager:335–350,384–396,977–993 handles screen
effects on task changes. ClientEntity:240–250 destroys the old space on OUT.

Poker (renwuzhi_poker_param[1], renwuzhi_poker_prop): exchange_token buys the
next buy_chouma row with gold (base.gold), signature checks name_limit and
mirrors rpc_persona_poker_signature_back's event 5.

SERVER_DRAFT_POLICY (all offline choices, no client verification):
- renwuzhi_draw_card start_time/end_time/reward_change_time use Asia/Taipei.
- TW stuff_consts:839–840 routes 3154 to renwuzhi_stuffs_data. Some
  later tickets (e.g. 3169164) retain the ordinary stuff type 3.
- MonthlyRewards.check_and_update/incr_draw_times/receive_reward:47–212,
  renwuzhi_task_service.get_cur_base_card_reward_list:435: join refresh.reward_id
  to reward.class_mainid, then reward_condition. No successor to refresh[64].
  An off-calendar counter remains diagnostic only, with no claimable group.
- persona_drawcard_buy:122,306, persona_drawcard_main:2887, and
  persona_drawcard_exchange_new:61,197 use goods_price.num, base_list,
  item_limit and exchanged_stuffs. No conversion of a closed event token.
- story_flow_main:493,549,687 uses the current instance, and sums rarity for
  unlocked show_task keys. renwuzhi_task_service:134,180–227 checks save_point
  and uses fetch_task, finish_task and is_new. tasks.persona_id, post_task,
  debate.award_* and rewards.ending_value determine actual route progression.
- Type 5 pools skip the missing XY lottery tables.
- refresh_config[1].default_refresh_time defines the Taipei date stored in hidden
  draw_reset_day / purchase_reset_day / ziwei daily_reset_day.
- draw state writes are transactional: services run on a copy of the touched
  roots and commit only on a successful, applied operation.
- refine has no persisted cooldown field in RenWuZhiCardRefine, so 129332 is
  never emitted; type 2/3 exclude/include card lists are checked against the
  card number as 129334.
- All 456 dismantle rewards point to fixed_stuff rows 83202–83205.
  Refuse empty or unsupported returns before removing namesakes.
- task_stage_reward's no-arg S2C callback does not exist on the client; the
  handler commits and flushes without replying on success (errors also do not
  reply, matching the client which sends without waiting).
- poker exchange keeps the authoritative balance in hidden token_balance and
  adds festival_coins[1141] only when the merged base schema declares it
  (p8_xingzhen.BASE_FIELDS).
"""
import asyncio
import base64
import copy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import math
import random
import time

from hjyy.protocol.entity_id import new_id
from hjyy.services import day_play, money_exchange
from hjyy.services.item_routing import GRANT_BAGS
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import generation_index
from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.schema import View
from hjyy.sync.p10_inventory import STAR_BAG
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
ERR_DRAW_LEVEL = 129288
ERR_DRAW_PAYMENT_NOT_ENOUGH = 129289
ERR_DRAW_REJECT_ONLY_IN_BASE = 129290
ERR_DRAW_NO_EXTRA_REWARD = 129291
ERR_DRAW_DRAW_TOO_MANY_TIMES = 102369
ERR_DRAW_MONTHLY_ONLY_BASE = 143026
ERR_DRAW_REWARD_ID_NOT_MET = 143027
ERR_DRAW_SELECT_REQUIRED = 143028
ERR_DRAW_INVALID_OPTION = 143029
ERR_DRAW_REWARD_GOTTEN = 143031
ERR_DRAW_EXCHANGE_LIMIT = 143122
ERR_DRAW_EXCHANGE_MATERIAL = 143123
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
            if not box_cards and not box_stuffs:
                raise ValueError('empty auto-open reward')
            for no, amount in box_cards.items():
                result[no] = result.get(no, 0) + amount
            for no, amount in box_stuffs.items():
                pending[no] = pending.get(no, 0) + amount
        else:
            items.grant(state, number, count)
    if pending:
        raise ValueError('recursive auto-open reward')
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
    cards, stuffs = roll_reward(tw, reward_no, rng)
    if not cards and not stuffs:
        raise ValueError('empty draw reward')
    cards = _grant_rolled(work, tw, items, cards, stuffs, rng)
    if any(no not in tw.rows['renwuzhi_card'] for no in cards):
        raise ValueError('invalid draw card')
    obtain_cards(work, tw, cards, rng, informs)
    if deal_no_rarity:
        _deal_no_rarity_times(tw, pool, row, cards, reject_stuff)
    trigger = row.get('latest_trigger')
    if trigger and pool.get('no_rarity_times', 0) >= trigger:
        pool.setdefault('rarity_extra_reward_ls', []).append(_extra_reward_no(row, now))
        pool['no_rarity_times'] = 0
    return cards


def _draw_common_setup(work, tw, pool_index, now):
    # gameplay_opening_rule[125].button_id=fushengxingzhen, errcode 129288.
    if work.get('base', {}).get('level', 0) < tw.get('gameplay_opening_rule', 125)['level']:
        return ERR_DRAW_LEVEL, None, None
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


def _monthly_period(tw, now):
    return next((r for r in tw.rows['renwuzhi_base_card_refresh'].values()
                 if _ts(r['begin_time']) <= now <= _ts(r['end_time'])), None)


def _unclaimed_month(tw, monthly, period):
    """MonthlyRewards._send_reward_mail:93–126 defaults to option_reward[0]."""
    attachments = {}
    for key, entry in monthly.items():
        if type(key) is not int or entry.get('received'):
            continue
        row = tw.rows['renwuzhi_base_card_reward'].get(key)
        if (not row or row['class_mainid'] != period['reward_id']
                or monthly['group_id'] != period['reward_id']
                or monthly['draw_times'] < row['reward_condition']
                or not _ts(period['begin_time']) <= entry.get('ts', 0) <= _ts(period['end_time'])):
            continue
        claimed = entry.get('received_times', 0)
        limit = row.get('option_reward_number') or 1
        if not 0 <= claimed < limit:
            continue
        if not claimed:
            for field in ('reward_fixed', 'reward_random'):
                if field in row:
                    no, count = row[field]
                    attachments[no] = attachments.get(no, 0) + count
        if row.get('option_reward'):
            no, count = row['option_reward'][0]
            attachments[no] = attachments.get(no, 0) + count * (limit - claimed)
    return attachments


async def expire_month_locked(world, player, now):
    """Settle on the next draw-panel RPC. Month reset and mail share one commit."""
    from . import mail
    props = player.actor.properties
    if not props.has_root(DRAW_ROOT):
        return
    tw = world.tw
    monthly = props.snapshot_root(DRAW_ROOT, View.STORE).get(1, {}).get('monthly_rewards', {})
    period = tw.rows['renwuzhi_base_card_refresh'].get(monthly.get('refresh_id'))
    if not period or now <= _ts(period['end_time']):
        return
    due = _unclaimed_month(tw, monthly, period)
    pid = player.session.char.id
    key = f"p8b:monthly:{pid.hex()}:{period['id']}"
    record = None
    if due:
        cfg = tw.get('renwuzhi_base_card_show', 1)
        template = tw.get('npc_emails', cfg['reward_id'])
        record = mail.prepare_record(
            tw, pid, template_no=template['id'], sender_npc=template['sender_npc'],
            title=template['title'], content=template['content'], expire_days=template['remind_day'],
            reward={'stuffs': list(due.items())}, now=now, source='renwuzhi_month', idempotency_key=key)

    def reset(state):
        _advance_monthly(tw, state[DRAW_ROOT][1]['monthly_rewards'], now, 0)
        return b'monthly'

    def post(db, entity, projection):
        mail.insert_prepared_in_transaction(db, record)

    receipt = await world.change_locked(player, key, reset, extra_commit=post if record else None)
    await world.app.db.delivered(receipt)
    await world.flush_owner(player)


def _advance_monthly(tw, monthly, now, delta):
    period = _monthly_period(tw, now)
    refresh, group = (period['id'], period['reward_id']) if period else (0, 0)
    if (monthly.get('refresh_id'), monthly.get('group_id')) != (refresh, group):
        # Never let old/undated counts purchase an entitlement in a new month.
        for key in list(monthly):
            if type(key) is int:
                del monthly[key]
        monthly.update(refresh_id=refresh, group_id=group, draw_times=0)
    before = monthly['draw_times']
    monthly['draw_times'] += delta
    if period:
        for key, cfg in tw.rows['renwuzhi_base_card_reward'].items():
            if (cfg['class_mainid'] == group
                    and before < cfg['reward_condition'] <= monthly['draw_times']):
                monthly.setdefault(key, dict(ts=now, received=0, received_times=0,
                                             selected_stuffs={}, random_reward={}))


def _after_draw_counters(tw, row, pool, now, delta):
    row_type = row.get('type')
    if row_type == 1:
        _advance_monthly(tw, pool['monthly_rewards'], now, delta)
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
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG, 'base'))
    informs = []
    payload, informs, applied = _draw_once(work, tw, items, pool_index, extra_param,
                                           now, rng, informs)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def draw_ten_times(state, tw, items, pool_index, extra_param=None, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG, 'base'))
    informs = []
    payload, informs, applied = _draw_multi(work, tw, items, pool_index, extra_param,
                                            now, rng, informs, 10)
    if applied and payload['e_c'] == ERR_OK:
        _commit(state, work)
    return payload, informs


def draw_100_times(state, tw, items, pool_index, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (DRAW_ROOT, CARDS_ROOT, NORMAL_BAG, 'base'))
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
    row = tw.rows['renwuzhi_draw_card'].get(pool_index)
    if row is None or not _in_window(row, now):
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
    # A receipt is still authoritative after the event closes (R6 relog).
    if total.get('received'):
        return _err(event, ERR_DRAW_REWARD_GOTTEN), informs, False
    if not _in_window(row, now):
        return _err(event, ERR_DRAW_NOT_OPEN), informs, False
    if total.get('draw_times', 0) < (row.get('condition_times') or 0):
        return _err(event, ERR_DRAW_NOT_MEET_REWARD), informs, False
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
    if row is None or not _in_window(row, now):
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
    if row is None or not _in_window(row, now):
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
    cfg = tw.rows['renwuzhi_base_card_reward'].get(reward_id)
    limit = (cfg or {}).get('option_reward_number') or 1
    claimed = entry.get('received_times', 0)
    if entry.get('received') or claimed >= limit:
        return _err(event, ERR_DRAW_REWARD_GOTTEN), informs, False
    period = _monthly_period(tw, now)
    if (not cfg or not period or monthly['refresh_id'] != period['id']
            or monthly['group_id'] != period['reward_id'] or cfg['class_mainid'] != period['reward_id']
            or monthly['draw_times'] < cfg['reward_condition']
            or not _ts(period['begin_time']) <= entry.get('ts', 0) <= now):
        return _err(event, ERR_DRAW_REWARD_ID_NOT_MET), informs, False
    options = dict(cfg.get('option_reward', ()))
    if options:
        if not selected_stuff:
            return _err(event, ERR_DRAW_SELECT_REQUIRED), informs, False
        if type(selected_stuff) is not int or selected_stuff not in options:
            return _err(event, ERR_DRAW_INVALID_OPTION), informs, False
    data, cards = {}, {}
    if not claimed:
        if fixed := cfg.get('reward_fixed'):
            items.grant(work, *fixed)
        if box := cfg.get('reward_random'):
            cards, granted = _open_or_grant(work, tw, items, *box, rng)
            if not granted:
                return _err(event, ERR_DRAW_REWARD_ID_NOT_MET), informs, False
            entry['random_reward'] = data['random_reward'] = cards
    if options:
        count = options[selected_stuff]
        chosen, granted = _open_or_grant(work, tw, items, selected_stuff, count, rng)
        if not granted:
            return _err(event, ERR_DRAW_REWARD_ID_NOT_MET), informs, False
        selected = entry.setdefault('selected_stuffs', {})
        selected[selected_stuff] = selected.get(selected_stuff, 0) + count
        data['selected_stuff'] = {'random_card': chosen} if chosen else {selected_stuff: count}
        cards = _merge_cards(cards, chosen)
    obtain_cards(work, tw, cards, rng, informs)
    entry['received_times'] = claimed + 1
    return _ok(event, data), informs, True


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
    if not _in_window(row, now):
        return _err(event, ERR_DRAW_NOT_OPEN), informs, False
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


def _shop(state, tw, index, requested, now):
    if state.get('base', {}).get('level', 0) < tw.get('gameplay_opening_rule', 125)['level']:
        return ERR_DRAW_LEVEL, None
    row = tw.rows['renwuzhi_draw_card'].get(index) if type(index) is int else None
    if not row or not _in_window(row, now):
        return ERR_DRAW_NOT_OPEN, None
    prices = tw.rows['renwuzhi_goods_price']
    allowed = set(row['stuff']) | {r[0] for r in row.get('reject', ())}
    if (type(requested) is not dict or not requested
            or any(type(k) is not int or k not in allowed or k not in prices
                   or type(q) is not int or q <= 0 for k, q in requested.items())):
        return ERR_INVALID_PARA, None
    return ERR_OK, prices


def buy_stuff(state, tw, items, use_bound, stuff_dict, pool_index, now=0, rng=None):
    event = EVENT_BUY_STUFF
    code, prices = _shop(state, tw, pool_index, stuff_dict, now)
    if code or type(use_bound) not in (bool, int) or use_bound not in (0, 1):
        return _err(event, code or ERR_INVALID_PARA), []
    cost = 0
    for no, qty in stuff_dict.items():
        price = prices[no]
        if price.get('type') != 0 or not price.get('num') or (
                use_bound and 2000 not in price.get('type_list', ())):
            return _err(event, ERR_INVALID_PARA), []
        cost += price['num'] * qty
    work = _work(state, ('base', NORMAL_BAG))
    base = work['base']
    # renwuzhi_goods_price.type_list=(2000, 0). Opt in to spending token
    # 2000 first, without adding it to the ordinary type-0 wallet.
    bound = min(cost, money_exchange.balance(base, 2000)) if use_bound else 0
    if cost - bound > money_exchange._available(base, 0):
        return _err(event, ERR_DRAW_MONEY_NOT_ENOUGH), []
    if bound:
        money_exchange._charge(base, 2000, bound)
    if cost > bound:
        money_exchange._charge(base, 0, cost - bound)
    for no, qty in stuff_dict.items():
        items.grant(work, no, qty)
    _commit(state, work)
    return _ok(event), []


def exchange_stuff(state, tw, items, pool_index, stuff_dict, now=0, rng=None):
    event = EVENT_EXCHANGE_STUFF
    code, prices = _shop(state, tw, pool_index, stuff_dict, now)
    if code:
        return _err(event, code), []
    work = _work(state, (DRAW_ROOT, NORMAL_BAG))
    exchanged = _pool_for(work, tw, pool_index, now)['exchanged_stuffs']
    for no, qty in stuff_dict.items():
        price = prices[no]
        limit = dict(price.get('item_limit', ())).get(pool_index)
        if not limit or not price.get('base_list'):
            return _err(event, ERR_INVALID_PARA), []
        total = exchanged.get(no, 0) + qty
        if total > limit:
            return _err(event, ERR_DRAW_EXCHANGE_LIMIT), []
        for component, count in price['base_list']:
            if not _bag_take(work, component, count * qty):
                return _err(event, ERR_DRAW_EXCHANGE_MATERIAL), []
        items.grant(work, no, qty)
        exchanged[no] = total
    _commit(state, work)
    return _ok(event), []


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
    # renwuzhi_card_qianghua:404–433,455–461,732–754. The UI
    # rounds up the final material (text_msg[102373]) and stops there.
    mode = enh.get('enhance_exp_mode', 1)
    curve = tw.rows['renwuzhi_card_enhance_exp'].get(mode, {})
    steps = [curve.get(f'exp_{i}') for i in range(1, limit + 1)]
    if not all(type(n) is int and n > 0 for n in steps):
        return ERR_ENHANCE_MATERIAL_ILLEGAL, False
    remaining = sum(steps) - card.get('power', 0)
    if remaining <= 0:
        return ERR_ENHANCE_TO_LIMIT, False
    stuffs = tw.rows['stuff_items']
    totals = {}
    for stuff_no, count in materials.items():
        if (type(stuff_no) is not int or stuff_no not in allowed
                or stuff_no not in stuffs or type(count) is not int or count <= 0):
            return ERR_ENHANCE_MATERIAL_ILLEGAL, False
        unit = stuffs[stuff_no].get('enhance_card_exp')
        if type(unit) is not int or unit <= 0 or (count - 1) * unit >= remaining:
            return ERR_ENHANCE_MATERIAL_ILLEGAL, False
        remaining -= unit * count
        totals[stuff_no] = count
    for stuff_no, count in totals.items():
        if _bag_count(work, stuff_no) < count:
            return ERR_MATERIAL_INSUFFICIENT, False
    if not _pay(work, totals):
        return ERR_MATERIAL_INSUFFICIENT, False
    level, power = enhance_level_and_power(tw, sum(steps) - remaining, mode, limit)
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
        rewards = card_row.get('dismantle_reward')
        if not rewards:
            return ERR_RESOLVE_NOTHING, False
        plans.append((card, piece, rewards))
    if not plans:
        return ERR_OK, False
    totals = {}
    for _, piece, rewards in plans:
        for reward_no in rewards:
            row = tw.rows['rewards'].get(reward_no, {})
            if (row.get('id') != reward_no or not row.get('fixed_stuff')
                    or row.get('is_random') or row.get('extra_reward_list')
                    or set(row) - {'id', 'source_no', 'skip', 'is_random', 'extra_reward_list',
                                   'reward_level_limit', 'fixed_stuff'}):
                return ERR_RESOLVE_NOTHING, False
            for no, low, high in row['fixed_stuff']:
                if low != high or low <= 0 or no not in tw.rows['stuff_items']:
                    return ERR_RESOLVE_NOTHING, False
                totals[no] = totals.get(no, 0) + low * piece
    for no, count in totals.items():
        items.grant(work, no, count)
    for card, piece, _ in plans:
        card['namesake'] -= piece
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
    ratio = tw.get('renwuzhi_card_misc', 1)['enhance_inherit_ratio']
    gain = int(ratio * source['power'])
    new_power = target.get('power', 0) + gain
    level, power = enhance_level_and_power(
        tw, new_power, enh.get('enhance_exp_mode', 1), limit)
    # renwuzhi_card_jicheng:355–372 prompts with text_msg[102374] for
    # general loss. Only the help text [102364] mentions overflow. The
    # two-ID RPC has no confirmation for discarding excess experience.
    if not gain:
        return ERR_INHERIT_FROM_ZERO_POWER, False
    if power != new_power:
        return ERR_INHERIT_TO_FULL_ENHANCE, False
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


def active_plan(root, tw):
    """RenWuZhiCards:505–506,587–591. Zero is the unset default, not a slot.

    server-only draft: recover the first populated, valid plan in UI order
    for old saves. Respect an explicitly selected empty plan (take off all).
    """
    current = root.get('current_plan', 0)
    if current != 0:
        return current
    plans = root.get('equip_plans', {})
    for index in range(1, EQUIP_PLAN_INDEX_NUM + 1):
        slots = set()
        for cid, slot in plans.get(index, {}).items():
            if cid in ('miaowu', 'miaowu_link', 'link_category'):
                continue
            card = _find_card(root, cid)
            if (not card or card.get('ID') != cid or card['No'] not in tw.rows['renwuzhi_card']
                    or type(slot) is not int or not 1 <= slot <= EQUIP_PLAN_SLOT_NUM or slot in slots):
                break
            slots.add(slot)
        else:
            if slots:
                return index
    return 0


def repair_current_plan(state, tw):
    root = _cards_root(state)
    if root and not root.get('current_plan') and (index := active_plan(root, tw)):
        root['current_plan'] = index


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
    repair_current_plan(work, tw)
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
    # PersonaChuzhan.save_plan/switch_to_plan:373,378 and _handle_switch_plan:446.
    # First explicit confirmation after auto-selection starts the normal cooldown.
    if root.get('current_plan', 0) == plan_index and plans.get('last_switch_ts'):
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


def _story_id(tw, number):
    row = tw.rows.get('tasks', {}).get(number, {})
    if row.get('task_type') != 5:
        return None
    # 34257 is the first node of story 6 and has no persona_id.
    if row.get('persona_id'):
        return row['persona_id']
    nodes = generation_index(tw, 'persona', 'owners', lambda: {
        n: key for key, story in tw.rows.get('renwuzhi_task_story', {}).items()
        for n in story['show_task']})
    return nodes.get(number)


def owns(tw, number):
    return _story_id(tw, number) in tw.rows.get('renwuzhi_task_story', {})


def _instances(tw, tasks):
    from . import chapter
    return [(key, item) for key, item in chapter.instances(tasks) if owns(tw, item['No'])]


def active_task(tw, actor, number):
    if not owns(tw, number) or not actor.properties.has_root(TASK_ROOT):
        return False
    root = actor.properties.snapshot_root(TASK_ROOT, View.OWNER)
    return root['stories'].get(_story_id(tw, number), {}).get('continue_task_no') == number


def story_view(data, tw):
    """Validate this family in isolation before the ordinary main-story validator."""
    from . import chapter, chapter_rules as rules
    stories = data.get(TASK_ROOT, {}).get('stories', {})
    done = data[chapter.FINISHED]
    if stories:
        completed = {n for k, story in stories.items() for n in story.get('completed', ())
                     if _story_id(tw, n) == k and done.get(n) is True}
        if completed:
            data = {**data, chapter.FINISHED: {n: v for n, v in done.items() if n not in completed}}
    active = _instances(tw, data[chapter.TASKS])
    if not active:
        return data
    key, item = active[0]
    number = item['No']
    sid = _story_id(tw, number)
    story = data.get(TASK_ROOT, {}).get('stories', {}).get(sid, {})
    row = tw.get('tasks', number)
    if (len(active) != 1 or not INSTANCE_ID.fullmatch(key) or item.get('ID') != key
            or item.get('state') != chapter.DOING or story.get('ID') != sid
            or story.get('continue_task_no') != number
            or data.get('base', {}).get('level', 0) < row['open_level']):
        raise FieldError((chapter.TASKS,), 'invalid_persona_task')
    checked = item
    if item.get(rules.DIALOG) is True and _monologue(tw, row):
        checked = {k: v for k, v in item.items() if k != rules.DIALOG}
    rules.validate(tw, checked, row)
    if rules.DEBATE in item or rules.AFTER_TASKS in item:
        from . import tasks
        if (not item.get(rules.DEBATE) or tasks._outcome(tw, number, story.get('answers'))
                != tuple(item.get(rules.AFTER_TASKS, ()))):
            raise FieldError((chapter.TASKS,), 'debate_branch')
    return {**data, chapter.TASKS: {k: v for k, v in data[chapter.TASKS].items()
                                   if k != key and not (k == chapter.CURRENT and v == key)}}


def _period_start(tw, now, weekdays):
    day = day_play.game_day(tw, now)
    return day - timedelta(days=min((day.isoweekday() - d) % 7 for d in weekdays))


def task_start(state, tw, story_no, now=None):
    if type(story_no) is not int or story_no not in tw.rows['renwuzhi_task_story']:
        return ERR_TASK_HAS_NOT_OPEN, {}
    row = tw.get('renwuzhi_task_story', story_no)
    first = row['show_task'][0]
    if state.get('base', {}).get('level', 0) < tw.get('tasks', first)['open_level']:
        return ERR_TASK_HAS_NOT_OPEN, {}
    root = state.get(TASK_ROOT, {})
    if story_no in root.get('stories', {}):
        return ERR_TASK_HAS_GET, {}
    now = int(time.time()) if now is None else now
    cfg = tw.get('renwuzhi_consts', 1)
    previous = root.get('cycle_start_num_refresh_ts', 0)
    count = root.get('cycle_start_num', 0)
    if _period_start(tw, now, cfg['refresh_time']) > _period_start(tw, previous, cfg['refresh_time']):
        count = 0
    if count >= cfg['refresh_num']:
        return ERR_TASK_START_NUM_NO_ENOUGH, {}
    root = _task_root(state)
    root.update(cycle_start_num=count + 1, cycle_start_num_refresh_ts=max(previous, now))
    root['stories'][story_no] = dict(ID=story_no, finish_task=[], stage_reward={},
                                    continue_task_no=first, now_route=[])
    return ERR_OK, {}


def _accept(state, tw, story, number):
    from . import chapter
    points = generation_index(tw, 'persona', 'saves', lambda: {
        r['save_point'] for r in tw.rows['renwuzhi_task_story_node'].values() if r.get('save_point')})
    if number in points:
        story.setdefault('checkpoints', {})[number] = dict(
            route=list(story['now_route']), ending=dict(story.get('ending', {})),
            variables=dict(story.get('variables', {})))
    key = chapter._offer(state.setdefault(chapter.TASKS, {}), number)
    state[chapter.TASKS][key]['state'] = chapter.DOING
    story['continue_task_no'] = number
    return key


def task_continue(state, tw, story_no, node_no=0):
    from . import chapter
    cfg = tw.rows['renwuzhi_task_story'].get(story_no) if type(story_no) is int else None
    root = state.get(TASK_ROOT, {})
    story = root.get('stories', {}).get(story_no) if cfg else None
    if not story:
        return ERR_TASK_HAS_NOT_OPEN, {}
    if type(node_no) is not int:
        return ERR_TASK_NO_BACK, {}
    tasks = state.get(chapter.TASKS, {})
    active = _instances(tw, tasks)
    if active and _story_id(tw, active[0][1]['No']) != story_no:
        return ERR_TASK_ONLY_CONTINUE, {}
    number = story.get('continue_task_no')
    saved = None
    if node_no and not (node_no == number == cfg['show_task'][0] and not story['finish_task']):
        if node_no not in cfg['show_task'] or node_no not in story['finish_task']:
            return ERR_TASK_NO_BACK, {}
        number = tw.get('renwuzhi_task_story_node', node_no).get('save_point')
        saved = story.get('checkpoints', {}).get(number)
        if number not in root.get('back_node_ending_value', {}) or not saved:
            return ERR_TASK_NO_BACK_NODE, {}
    if not number or _story_id(tw, number) != story_no:
        return ERR_TASK_NO_CONTINUE, {}
    if state['base']['level'] < tw.get('tasks', number)['open_level']:
        return ERR_TASK_HAS_NOT_OPEN, {}
    if saved:
        story.update(now_route=list(saved['route']), ending=dict(saved['ending']),
                     variables=dict(saved['variables']))
        story.pop('answers', None)
        if active:
            old = active[0][0]
            del tasks[old]
            if tasks.get(chapter.CURRENT) == old:
                tasks.pop(chapter.CURRENT)
    if saved or not active:
        _accept(state, tw, story, number)
    return ERR_OK, {'fetch_task': number}


def finish_node(state, tw, story_no, node_no):
    root = state[TASK_ROOT]
    story = root['stories'][story_no]
    if node_no not in tw.get('renwuzhi_task_story', story_no)['show_task']:
        return False, False
    node = tw.get('renwuzhi_task_story_node', node_no)
    fresh = node_no not in story['finish_task']
    if fresh:
        story['finish_task'].append(node_no)
    if node_no not in story['now_route']:
        story['now_route'].append(node_no)
    point = node.get('save_point')
    saved = story.get('checkpoints', {}).get(point)
    if saved:
        # check_save_point reads membership. The complete maps are private.
        root['back_node_ending_value'][point] = next(iter(saved['ending'].values()), 0)
        root['back_node_route'][point] = len(saved['route'])
    return True, fresh


def grant_persona_reward(state, tw, items, number, rng, informs):
    """rewards[83208..83262]: matching level band has one roll per listed entry."""
    row = tw.get('rewards', number)
    cards = grant_reward(state, tw, items, number, rng)
    for token, low, high in row.get('gamescore', ()):
        tw.get('wealth_token_definition', token)
        wallet = state['base'].setdefault('festival_coins', {})
        wallet[token] = wallet.get(token, 0) + rng.randint(low, high)
    for (lo, hi), extra in zip(row.get('reward_level_limit', ()), row.get('extra_reward_list', ()),
                               strict=True):
        if lo <= state['base']['level'] <= hi:
            for child in extra:
                cards = _merge_cards(cards, grant_reward(state, tw, items, child, rng))
    obtain_cards(state, tw, cards, rng, informs)


def _monologue(tw, row):
    from . import chapter_rules as rules
    return (tw.rows.get('finish_task_dialogs', {}).get(row['no'], {}).get('type') == 2
            and not any(rules.requirements(tw, row)))


def _in_range(value, low, high):
    return (low == 'M' or value >= int(low)) and (high == 'M' or value <= int(high))


def _eligible(story, row):
    # Same interval notation as tasks._ending. Each outer group is an
    # alternative (e.g. meter 62 <= -5 or >= 5), inner tests must all pass.
    ranges = row.get('ending_value')
    if ranges and not any(all(_in_range(story.get('ending', {}).get(int(m), 0), lo, hi)
                              for m, lo, hi in group) for group in ranges):
        return False
    return all(_in_range(story.get('variables', {}).get(k, 0), lo, hi)
               for k, lo, hi in row.get('variable_get_need', ()))


def _advance_route(story, tw, row, item):
    from . import chapter_rules as rules
    changes = []
    if row.get('reward_table_no'):
        changes.append(row['reward_table_no'])
    for key, slot in story.pop('answers', {}).items():
        changes.extend(tw.get('debate', key).get(f'award_{slot}', ()))
    for number in changes:
        reward = tw.get('rewards', number)
        for field, source in (('ending', 'ending_value'), ('variables', 'task_variable_change')):
            for key, amount in reward.get(source, ()):
                values = story.setdefault(field, {})
                values[key] = values.get(key, 0) + amount
        for key, value in reward.get('ending_value_set', ()):
            story.setdefault('ending', {})[key] = value
    if row['no'] in tw.get('renwuzhi_task_story', story['ID'])['unlock_task']:
        return 0
    options = item.get(rules.AFTER_TASKS) or row.get('post_task', ())
    eligible = [n for n in options if _story_id(tw, n) == story['ID']
                and _eligible(story, tw.get('tasks', n))]
    if len(eligible) != 1:
        raise FieldError((TASK_ROOT,), 'persona_branch')
    return eligible[0]


def _settle(state, tw, items, tid, informs):
    from . import chapter, task_materials
    tasks = state[chapter.TASKS]
    item = tasks[tid]
    number = item['No']
    row = tw.get('tasks', number)
    sid = _story_id(tw, number)
    story = state[TASK_ROOT]['stories'][sid]
    if story['continue_task_no'] != number:
        raise FieldError((TASK_ROOT,), 'persona_owner')
    if chapter._material_targets(tw, row, state['base']['level']) and task_materials.settle(state, tw, tid):
        raise FieldError((TASK_ROOT,), 'persona_material')
    following = _advance_route(story, tw, row, item)
    done = story.setdefault('completed', [])
    if number not in done:
        if row.get('reward_table_no'):
            grant_reward(state, tw, items, row['reward_table_no'], random.SystemRandom())
        done.append(number)
    state[chapter.FINISHED][number] = True
    _, fresh = finish_node(state, tw, sid, number)
    if fresh:
        for reward in tw.get('renwuzhi_task_story_node', number).get('first_reward', ()):
            grant_persona_reward(state, tw, items, reward, random.SystemRandom(), informs)
    del tasks[tid]
    tracked = tasks.get(chapter.CURRENT) == tid
    if tracked:
        del tasks[chapter.CURRENT]
    story['continue_task_no'] = 0
    if following:
        key = _accept(state, tw, story, following)
        if tracked:
            tasks[chapter.CURRENT] = key
    return following, fresh


async def _enter(world, player, target):
    if not target or target[0] in player.session.missing_maps:
        return
    scene, xyz, yaw = target
    if scene == player.actor.body.spaceno:
        await world.transform_locked(player, xyz, yaw, source='chapter')
        return
    private = world.tw.get('scene_info', scene).get('is_persona')
    await world.visits.story_transfer(player, scene, xyz, yaw, 'persona',
                                      space_id=world.app.codec.wire(new_id()) if private else None)


def _entry_target(tw, row):
    from . import chapter_rules, story_engine
    from .tables import position
    target = story_engine.transfer_target(tw, row)
    objective = row.get('target_position')
    if (not target or not position(objective) or target[0] != row.get('target_space')
            or target[1] != row.get('fetch_space_position') or not row.get('persona_id')
            or math.dist(target[1], objective) <= chapter_rules.NPC_RADIUS):
        return target
    # Wave 9 P13577: a copied fetch point can belong to a different map.
    # Require evidence for BOTH origins, not a distance-only teleport rule.
    def origins():
        result = {}
        for other in tw.rows['tasks'].values():
            point = other.get('fetch_space_position')
            scene = other.get('fetch_space_no')
            if (other.get('persona_id') and position(point) and position(other.get('target_position'))
                    and scene == other.get('target_space') and scene in tw.rows['scene_info']
                    and math.dist(point, other['target_position']) <= chapter_rules.NPC_RADIUS):
                maps = result.setdefault((other['persona_id'], point), set())
                maps.add(tw.get('scene_info', scene)['map_no'])
        return result

    info = tw.get('scene_info', target[0])
    known = generation_index(tw, 'persona', 'fetch_origins', origins)
    if (position(info.get('entrance')) and math.dist(info['entrance'], objective) <= chapter_rules.NPC_RADIUS
            and known.get((row['persona_id'], target[1]), set()) - {info['map_no']}):
        return story_engine.transfer_target(tw, {}, target[0])
    return target


# data/cutscene/scene42184 and scene42198 both contain BText followed
# by End. BText.istart:22–33 uses .5 for out_time. ScreenEffectManager:
# 149–167 resets motion blur with (0, 0, .5, .5) and filters over .1s.
# SERVER_DRAFT_POLICY: allow a blend interval for rendering after exit, and
# bound the wait for an optional exit notice to one such interval as well.
_BLEND_SECONDS = .5


@dataclass
class _SceneChange:
    epoch: int
    movies: tuple
    exited: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


def movie_exit(session, data):
    """A post-CUTSCENE_EXIT hint only. It can never create a trip or grant a task."""
    player = getattr(session.app.world, 'players', {}).get(session.entity.guid)
    if not player or player.session is not session or type(data) is not dict:
        return
    change = getattr(player.view, 'persona_change', None)
    if (change and change.epoch == player.view.epoch and type(data.get('cg_id')) is int
            and data['cg_id'] in change.movies):
        change.exited.set()


async def _after_movie(world, player, change, tid, number, dest):
    from . import chapter, visits
    view, session = player.view, player.session
    try:
        try:
            async with asyncio.timeout(_BLEND_SECONDS):
                await change.exited.wait()
        except TimeoutError:
            pass
        await asyncio.sleep(_BLEND_SECONDS)
        async with player.lock:
            if (session.state != 'IN_GAME' or world.players.get(player.actor.guid) is not player
                    or player.session is not session or player.view is not view or change.epoch != view.epoch
                    or view.persona_change is not change or player.pending or player.combat.dead
                    or player.air.active or visits.occupied(world, player)
                    or not active_task(world.tw, player.actor, number)):
                return
            tasks = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
            if tasks.get(tid, {}).get('No') != number or tasks[tid].get('state') != chapter.DOING:
                return
            session.log('protocol', event='persona_movie_transfer', dest=dest[0],
                        epoch=view.epoch, exit_seen=change.exited.is_set())
            await _enter(world, player, dest)
    except (ConnectionError, TimeoutError):
        await session.conn.close()
    except Exception as exc:
        world.app.gaps.error(exc, session)
        await session.conn.close()
    finally:
        if view.persona_change is change:
            view.persona_change = None


async def enter_story(world, player, number):
    waiting = getattr(player.view, 'persona_change', None)
    if waiting and waiting.epoch == player.view.epoch:
        return
    row = world.tw.get('tasks', number)
    current = player.actor.body.spaceno
    if current in world.tw.get('renwuzhi_consts', 1)['space_list']:
        return
    if row.get('parallel_universes') != current:
        await _enter(world, player, _entry_target(world.tw, row))


async def request_locked(world, player, name, tid, item, stuffs=None, *extra):
    """C2S requests can only mark a real, owned and still pending objective."""
    from . import chapter, chapter_rules as rules, story_engine, story_monsters, tasks, task_receiver
    from .movement import movement_delivery
    tw, body, session = world.tw, player.actor.body, player.session
    number = item['No']
    row = tw.get('tasks', number)
    if (player.combat.dead or item['state'] != chapter.DOING or player.air.active
            or not active_task(tw, player.actor, number)):
        return await chapter._failure(session, name, tid, number, chapter.STATE_ERROR)
    if name == 'try_transfer_to_task_inst':
        if not world.visits.is_dungeon(body.spaceno):
            await enter_story(world, player, number)
        return
    scene = row.get('parallel_universes') or row.get('target_space')
    if scene and scene != body.spaceno:
        return 'wrong_scene'
    missing = list(rules.missing(tw, row, item))
    if _monologue(tw, row) and not item.get(rules.DIALOG):
        missing.append(rules.DIALOG)
    if name in rules.REQUESTS:
        key = rules.REQUESTS[name]
        if key not in missing or not story_engine.in_range_generic(tw, row, key, body.spaceno, body.position):
            return await chapter._failure(session, name, tid, number, rules.REQUIRED[key])
        if key == rules.DEBATE:
            if (len(extra) != 2 or type(stuffs) is not list or extra[1] != []
                    or not all(type(n) is int for n in stuffs)):
                return 'debate_branch'
            clicks = extra[0]
            ok, branch = story_engine.debate_choice(tw, row['ques_argue_no'], stuffs, extra[1])
            if not ok or tasks._outcome(tw, number, clicks) != tuple(branch):
                return 'debate_branch'

            def answer(state):
                state[TASK_ROOT]['stories'][_story_id(tw, number)]['answers'] = clicks
                state[chapter.TASKS][tid].update({key: True, rules.AFTER_TASKS: branch})
                return b'debate'

            receipt = await world.change_locked(player, 'persona.debate.' + tid, answer)
            await chapter.notify_locked(world, player, receipt, tid, number, chapter.MODIFY, keys=(key,))
            return
        if key == rules.NORMAL_Q and not chapter.valid_answer_percent(stuffs):
            return 'invalid_answer'
        if key == rules.CUTSCENE and len(missing) != 1:
            return 'premature_animation'
        return await chapter._mark(world, player, tid, number, key)
    if name == task_receiver.HAND_IN and rules.HAND_IN in missing and chapter._near_receiver(tw, row, body):
        return await chapter._generic_hand_in_locked(world, player, name, tid, number, row, item, stuffs)
    if name != 'finish_task' or missing:
        if name == 'finish_task' and missing == [rules.CUTSCENE]:
            return await chapter.play_finish_animation(player, tid, row)
        return await chapter._failure(session, name, tid, number,
                                      rules.REQUIRED[missing[0]] if missing else chapter.STATE_ERROR)
    outcome, informs = [], []

    def settle(state):
        outcome.extend(_settle(state, tw, world.normal_items, tid, informs))
        return b'finished'

    try:
        receipt = await world.change_locked(player, 'chapter.finish_task.' + tid, settle)
    except FieldError as exc:
        code = 119 if exc.reason in ('bag_full', 'over_limit') else chapter.STATE_ERROR
        return await chapter._failure(session, name, tid, number, code)
    following, fresh = outcome
    # The generic chapter notifier groups unknown families with main quests.
    # Announce this successor alone, leaving the player's main tracker intact.
    story_monsters.reconcile(world, player)
    async with movement_delivery(session):
        await world.flush_owner(player)
        await chapter._announce(player, tw, tid, number, chapter.DELETE, client=True)
        for inform in informs:
            await session.reply('rpc_renwuzhi_card_obtain_inform', *inform)
        if following:
            active = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
            (next_id, _), = _instances(tw, active)
            await chapter._announce(player, tw, next_id, following, chapter.INSERT)
        else:
            await session.reply('renwuzhi_task_finish', ERR_OK, dict(finish_task=number, is_new=fresh))
    await world.app.db.delivered(receipt)
    if not following:
        return
    next_row = tw.get('tasks', following)
    dest = story_engine.finish_transfer_target(tw, row)
    if not dest and (next_row.get('fetch_space_no') or
                     next_row.get('parallel_universes', body.spaceno) != body.spaceno):
        dest = _entry_target(tw, next_row)
    if dest:
        movies = tuple(no for no, kind in zip(row.get('animation_no', ()), row.get('animation_type', ()))
                       if kind == 1)
        if movies and dest[0] != body.spaceno and item.get(rules.CUTSCENE):
            # Run outside the player lock so the same TCP stream can deliver
            # the end-of-movie marker. Always use the shared visit/AOI path.
            change = player.view.persona_change = _SceneChange(player.view.epoch, movies)
            change.task = asyncio.create_task(_after_movie(world, player, change, next_id, following, dest))
        else:
            await _enter(world, player, dest)


async def travel(session, name, args):
    """Intercept only the active story's map or its TW exit, or an owned training exit."""
    if name not in ('apply_enter_space', 'apply_exit_space', 'apply_quit_space'):
        return False
    from . import b3_collect_look, chapter, story_engine, visits
    world = session.app.world
    player = getattr(world, 'players', {}).get(session.entity.guid)
    if not player or player.session is not session:
        return False
    tw = world.tw
    scene = player.actor.body.spaceno
    if not tw.rows.get('renwuzhi_consts'):
        return False
    if name != 'apply_enter_space':
        if scene not in tw.get('renwuzhi_consts', 1)['space_list']:
            return False
    elif (len(args) != 3 or type(args[0]) is not int
          or not (tw.rows['scene_info'].get(scene, {}).get('is_persona')
                  or tw.rows['scene_info'].get(args[0], {}).get('is_persona'))):
        return False
    async with player.lock:
        if (player.pending or world.players.get(session.entity.guid) is not player
                or session.state != 'IN_GAME'):
            return False
        scene = player.actor.body.spaceno
        if name != 'apply_enter_space':
            if scene in tw.get('renwuzhi_consts', 1)['space_list']:
                return await b3_collect_look.exit_training(world, player)
            return False
        dest, instance, control = args
        # renwuzhi_task_service:180,203 sends (space, ''). imp_space:321–332
        # appends exactly these two true flags (wire ivalue). No client pose
        # or private instance id is accepted for persona travel.
        if instance not in ('', b'') or type(control) is not dict:
            return False
        if control and (control.keys() != {'call_from_client', 'not_has_map_change'}
                        or any(type(v) not in (int, bool) or v != 1 for v in control.values())):
            return False
        info = tw.rows['scene_info'].get(scene, {})
        if info.get('is_persona') and dest == info.get('out_space_no_online', 5):
            target = story_engine.transfer_target(tw, {}, dest)
            if target:
                if info.get('out_point'):
                    target = dest, info['out_point'], target[2]
                await _enter(world, player, target)
            return True
        active = _instances(tw, player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER))
        if not active:
            return False
        number = active[0][1]['No']
        if tw.get('tasks', number).get('parallel_universes') != dest:
            return False
        if not (player.combat.dead or world.visits.is_dungeon(scene) or visits.occupied(world, player)):
            await enter_story(world, player, number)
        return True


def training_kill(state, tw, number, task_id, scene):
    from . import b3_collect_look
    return b3_collect_look.training_kill(state, tw, number, task_id, scene)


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
    progress = sum(tw.get('renwuzhi_task_story_node', n)['rarity']
                   for n in story_row['show_task'] if n in story['finish_task'])
    if progress < need:
        return ERR_TASK_START_NUM_NO_ENOUGH, False
    reward_no = story_row.get(f'stage_reward_{stage}')
    if not reward_no or reward_no not in tw.rows['rewards']:
        return ERR_INVALID_PARA, False
    grant_persona_reward(work, tw, items, reward_no, rng, [])
    rewards_map[stage] = int(now)
    return ERR_OK, True


def task_stage_reward(state, tw, items, story_no, stage, now=0, rng=None):
    rng = rng if rng is not None else random.Random()
    work = _work(state, (TASK_ROOT, NORMAL_BAG, 'base', CARDS_ROOT))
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
