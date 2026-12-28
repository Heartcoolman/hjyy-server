"""TW 63.1.1.79 dungeon shop transactions. server-only draft.

Evidence in hexm/client/gui/controller/shop/fuben_shop/fuben_shop_manager.py:
75/123 inventory, (on, off] sale window and base.fuben_market; 162-179 watch
list; 209-351 level_refresh_*, limit_unlock_* vs unlock_*, completion timestamp
+ time_i days, case_i = extra quota (not a prerequisite), and weekly solo
trial. 352-381 reads trial.trial_max_level_data[0] for the other active rows.
fuben_shop.py:377,443,574 indexes by product ID and adds the unlocked amount
to limit. common/consts/{basic_shop_consts,money_consts,refresh_consts}.py
define shop 16, wallets 55/56/57, week 1, month 2 and black market 99.
instance_guide_main.py:66-115 checks the high-token earnings counter and
base.fuben_token_rewards against fuben_shops_common[1].dule_box.
common/consts/instance_reward_consts.py:51,80 and fuben_reward_mode[1]:
ordinary self-reliant play uses fuben_rewards.ziqiang_reward -> rewards.gamescore.

SERVER_DRAFT_POLICY: no ladder override or invented trial progress. The shop
takes the character level at each period boundary and repairs legacy zeroes. Refresh the black
market by weighted draws without replacement, resetting only period 99.
High-token accrual and milestones reset with shop week; no guessed token cap,
newbie/mentor bonus, auction rate or premium roll. Currency is never inferred
from a display-only item, token_id or a client-supplied amount.
"""
from datetime import datetime
from random import SystemRandom

from hjyy.sync.live import FieldError
from hjyy.sync.p10_fuben_shop import ROOT, WALLETS
from . import day_play, mall
from .tables import TableError

# hexm/common/errcode.py and hexm/common/consts/fuben_shop_consts.py
OK, INVALID, BAG_FULL, SYS_D, LACK_MONEY, LACK_LEVEL = 0, 3, 30, 800004, 112056, 112006
ALREADY_GET, NEED_TOKEN, REFRESH_LACK, LOCKED, LIMIT = 148124, 260232, 260233, 260234, 260235
CANNOT_FOCUS, FOCUS_LIMIT = 260519, 150670
SHOP = 16
BLACK_MARKET = 3
MARKET_PERIOD = 99
HIGH_TOKEN = 56
_PERIODS = {0: 'day', 1: 'week', 2: 'month'}
_RNG = SystemRandom()


def _stamp(parts):
    return datetime(*parts, tzinfo=day_play.TZ).timestamp()


def _on_sale(row, now):
    return ((not row.get('onsell_time') or _stamp(row['onsell_time']) < now)
            and (not row.get('offsell_time') or now <= _stamp(row['offsell_time'])))


def refresh(data, tw, now):
    """Only reset counters belonging to periods which actually changed."""
    bag = data[ROOT]
    today = day_play.game_day(tw, now)
    rows = tw.rows['fuben_shops_items']
    for period, unit in _PERIODS.items():
        key = 'ts_refresh_' + unit
        level_key = 'level_refresh_' + unit
        if not bag.get(level_key):
            bag[level_key] = data['base']['level']
        prior = bag[key]
        if prior:
            old = day_play.game_day(tw, prior)
            if (today <= old or unit == 'week' and day_play.week_of(old) == day_play.week_of(today)
                    or unit == 'month' and (old.year, old.month) == (today.year, today.month)):
                continue
            for item_id in list(bag):
                if type(item_id) is int and rows.get(item_id, {}).get('limit_period') == period:
                    del bag[item_id]
            if unit == 'week':
                data['base']['fuben_token_rewards'].clear()
                data['money_limit_data']['bag'].pop(HIGH_TOKEN, None)
            if unit in ('day', 'week'):
                # avatar/instance.py:44-58 refreshes the corresponding dungeon saves.
                saves = data.get('instance_data', {}).get('save_points', {})
                key_type = 'daily_times' if unit == 'day' else 'weekly_times'
                for scene in list(saves):
                    if tw.rows['scene_info'].get(scene, {}).get(key_type):
                        del saves[scene]
        bag[key] = int(now)
        bag[level_key] = data['base']['level']


def _condition(data, tw, row, condition, prefix, i, now):
    action = condition['action_part']
    if action == 1:
        stamp = data['instance_data']['finished_inst_no'].get(condition['fuben'], 0)
        days = row.get(f'{prefix}time_{i}')
        # Pre-P10 characters used 1 as a lifetime flag, not a finish time.
        return 1 < stamp <= now and (not days or now < stamp + days * 86400)
    if action == 2:
        levels = data.get('trial', {}).get('trial_max_level_data')
        if isinstance(levels, dict):
            return levels.get(0, 0) >= condition['rumeng_max']
        return bool(levels and levels[0] >= condition['rumeng_max'])
    if action == 7:
        day = day_play.game_day(tw, now)

        def this_week(ts):
            return 0 < ts <= now and day_play.week_of(day_play.game_day(tw, ts)) == day_play.week_of(day)

        trial = data.get('trial_single')
        if not trial or not this_week(data[ROOT]['jf_level_up_time']):
            return False
        rank = trial.get('duanwei', 0)
        if this_week(trial.get('duanwei_down_ts', 0)):
            levels = trial.get('trial_max_level_data', {}).get(rank + 1, {})
            highest = rank * 100 + max(levels, default=0)
        else:
            highest = (rank - 1) * 100 + trial.get('trial_week_max_level', 0)
        return highest >= condition['jf_week']
    # No other actions are referenced by the 204 standard-server products.
    return False


def quota(data, tw, row, now):
    """Return the total permitted count, or zero for a locked offer."""
    unit = _PERIODS.get(row['limit_period'])
    level = (data[ROOT].get('level_refresh_' + unit) or data['base']['level']) if unit else 0
    prefix = 'limit_' if 0 < level < 160 else ''
    total = row['limit']
    for i in range(1, 7):
        number = row.get(f'{prefix}unlock_{i}')
        if not number:
            break
        condition = tw.rows['fuben_shops_condition'].get(number)
        if not condition:
            return 0
        case = row.get(f'{prefix}case_{i}')
        if _condition(data, tw, row, condition, prefix, i, now):
            if case:
                total += tw.get('fuben_shops_unlock_bonus', case)['add']
        elif not case:
            return 0
    return total


def _grant(data, tw, items, bound):
    try:
        day_play.grant(data, tw, items, bound=bound)
    except FieldError:
        return BAG_FULL
    except (day_play.Unsupported, TableError):
        return SYS_D
    return OK


def buy(data, tw, item_id, count, now, *, bound=True):
    """On the transaction draft, after refresh(). No charge on any refusal."""
    if type(item_id) is not int or type(count) is not int or count < 1:
        return INVALID
    row = tw.rows['fuben_shops_items'].get(item_id)
    if not row or row['id'] != item_id:
        return SYS_D
    minimum = row.get('level_limit', 0)
    if minimum > 129 or data['base']['level'] < minimum:
        return LACK_LEVEL
    if not _on_sale(row, now):
        return LOCKED
    if row['shop'] == BLACK_MARKET and item_id not in data['base']['fuben_market']:
        return LOCKED
    if item_id not in tw.get('fuben_shops_items_by_type', row['shop'])['items_no']:
        return SYS_D
    allowed = quota(data, tw, row, now)
    if not allowed:
        return LOCKED
    bag = data[ROOT]
    total = bag.get(item_id, {}).get('count', 0) + count
    if total > allowed:
        return LIMIT
    wallet = WALLETS.get(row['currency_no'])
    if not wallet or row['price'] <= 0:
        return SYS_D
    real, _ = day_play.split_bound(row['stuff_no'], tw)
    if mall.check_purchase(data, tw, real, count, now):
        return LOCKED
    cost = row['price'] * count
    if data['base'][wallet] < cost:
        return LACK_MONEY
    err = _grant(data, tw, {row['stuff_no']: count}, bound)
    if err:
        return err
    data['base'][wallet] -= cost
    bag[item_id] = {'ID': item_id, 'count': total}
    return OK


def attention(data, tw, ids, add):
    if (type(ids) is not list or not ids or type(add) is not int or add not in (0, 1)
            or any(type(i) is not int for i in ids)):
        return INVALID
    rows = tw.rows['fuben_shops_items']
    if any(i not in rows or rows[i]['shop'] == BLACK_MARKET for i in ids):
        return CANNOT_FOCUS
    focus = data[ROOT]['focus_items']
    if add:
        if len(set(focus).union(ids)) > tw.get('fuben_shops_common', 1)['focus_max']:
            return FOCUS_LIMIT
        focus.update(dict.fromkeys(ids, 1))
    else:
        for item_id in ids:
            focus.pop(item_id, None)
    return OK


def refresh_market(data, tw, now, rng=_RNG):
    common = tw.get('fuben_shops_common', 1)
    field = WALLETS[common['bm_coin']]
    if data['base'][field] < common['bm_cost']:
        return REFRESH_LACK
    rows = tw.rows['fuben_shops_items']
    candidates = [i for i in tw.get('fuben_shops_items_by_type', BLACK_MARKET)['items_no']
                  if _on_sale(rows[i], now) and rows[i]['weight'] > 0
                  and rows[i].get('level_limit', 0) <= min(data['base']['level'], 129)]
    if len(candidates) < common['bm_stuff_num']:
        return SYS_D
    offers = []
    for _ in range(common['bm_stuff_num']):
        item = rng.choices(candidates, weights=[rows[i]['weight'] for i in candidates])[0]
        offers.append(item)
        candidates.remove(item)
    for i in list(data[ROOT]):
        if type(i) is int and rows.get(i, {}).get('limit_period') == MARKET_PERIOD:
            del data[ROOT][i]
    data['base']['fuben_market'] = offers
    data['base'][field] -= common['bm_cost']
    return OK


def claim(data, tw, threshold, *, bound=True):
    if type(threshold) is not int:
        return INVALID
    reward_id = dict(tw.get('fuben_shops_common', 1)['dule_box']).get(threshold)
    if not reward_id:
        return INVALID
    taken = data['base']['fuben_token_rewards']
    if threshold in taken:
        return ALREADY_GET
    if data['money_limit_data']['bag'].get(HIGH_TOKEN, 0) < threshold:
        return NEED_TOKEN
    items = day_play.roll(tw, reward_id, data['base']['level'])
    err = _grant(data, tw, items, bound)
    if not err:
        taken.append(threshold)
    return err


def credit_boss(data, tw, scene, boss_index, now):
    """Credit the exact self-reliant scores inside the personal drop commit."""
    if ROOT not in data:
        return
    rewards = tw.get('fuben_rewards', scene)
    start = rewards.get('new_reward_time')
    if not rewards.get('new_reward_mode') or start and now <= _stamp(start):
        return
    refresh(data, tw, now)
    reward = tw.get('rewards', rewards['ziqiang_reward'][boss_index])
    for token, low, high in reward['gamescore']:
        if token not in WALLETS or low != high:
            raise TableError('rewards', reward['id'], reason='unsupported_reward')
        data['base'][WALLETS[token]] += low
        if token == HIGH_TOKEN:
            earned = data['money_limit_data']['bag']
            earned[token] = earned.get(token, 0) + low
