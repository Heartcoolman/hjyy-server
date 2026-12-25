"""Level gifts, growth/login funds and base welfare rewards. server-only draft.

TW evidence:
- level_gift_conf (13 rows, key=id=lv 40..160, f_rwd_id -> rewards). Each
  rewards row rolls into bound items via day_play.roll/grant.
- fund[1] (money_1_direct=880, money_2_direct=880, end_time 2022) and
  fund_return (9 tiers 40..120: money_1_back, money_2_back_min).
- login_fund[1] (money_3_direct=880, money_3_time 2019) and login_fund_return
  (9 day tiers 1..21: money_3_back).
- welfare_gifts (4 display rows: name, intro_str, goto, pic, start_time).

SERVER_DRAFT_POLICY:
- The offline server has no payment channel. fund_unlock_fund unlocks/buys
  with the local yuanbao balance (free_diamond first, then diamond) at the
  table's direct price: fund.money_1_direct for level fund 1 and
  login_fund.money_3_direct for the login fund. Order: buy level fund 1 ->
  unlock reset_fund -> buy login fund.
- fund.end_time, login_fund.money_3_time and the fund_condition reputation /
  ban checks are not enforced: the archived windows ended in 2019/2022 and
  the server does not track reputation.
- Level fund 1 pays fund_return.money_1_back. Level fund 2 pays the archived
  minimum money_2_back_min; the extra rebate needs condition tracking.
- The login fund starts at login_fund_day=1 on purchase and advances by one
  game day at each Taipei 05:00 boundary (login_fund_day_time is the stamp).
- welfare_gifts has no reward column on the TW server; the client-only
  welfare_newperson_data_config table holds the stage rewards. The claim is
  recorded once and the handler reports a reviewed gap instead of inventing
  a reward.
"""
from hjyy.sync.live import FieldError
from hjyy.sync.welfare import BENEFIT, FUND, LEVEL_GIFT
from . import day_play
from .tables import TableError

OK, BAG_FULL, INVALID = day_play.OK, day_play.BAG_FULL, 3
ALREADY = 20302  # common/errcode.py
ERR_LACK_YUANBAO = 21
# common/errcode.py
ERROR_LEVEL_GIFT_LEVEL_NOT_ENOUGH = 106030
ERROR_LEVEL_GIFT_ALREADY_GET = 106031
ERROR_LEVEL_GIFT_NO_LEVEL_FREE_REWARD = 106032
ERR_FUND_NO_BUY = 108714
ERR_FUND_HAS_GET = 108715
ERR_FUND_LEVEL_LIMIT = 108716
ERR_FUND_LOGIN_BUY_LIMIT = 121570
ERR_FUND_LOGIN_REWARD_LIMIT = 121572
ERR_FUND_LOGIN_DAY_LIMIT = 121573
# fund_consts
EVENT_GET_LEVEL_REWARD, EVENT_FINISH_LEVEL_REWARD, EVENT_CHARGE_SUCC = 1, 2, 3
EVENT_UNLOCK_FUND, EVENT_LOGIN_DAY_ADD, EVENT_GET_LOGIN_REWARD = 4, 5, 6
FUND_1, FUND_2 = 1, 2

_FUND_EMPTY = dict(fund_type=0, funds={}, buy_time=0, finish_time={},
                   reset_fund=False, login_fund=False, login_fund_day=0,
                   login_fund_day_time=0, login_fund_reward={},
                   login_fund_money=0, level_rewards={}, login_rewards={})


def _base(data):
    return data.setdefault('base', {})


def _gift_state(data):
    gifts = data.setdefault(BENEFIT, {}).setdefault('level_gift_data', {})
    free = data.setdefault(LEVEL_GIFT, {}).setdefault('level_free_gifts', {})
    return gifts, free


def _gift_got(gifts, free, idx):
    entry = gifts.get(idx)
    if isinstance(entry, dict) and entry.get('got'):
        return True
    return bool(free.get(idx))


def level_gift_claim(data, tw, idx, *, bound, rng=day_play.RANDOM):
    """Claim one level_gift_conf row once; the bag must hold the whole reward."""
    row = tw.rows['level_gift_conf'].get(idx)
    if row is None:
        return ERROR_LEVEL_GIFT_NO_LEVEL_FREE_REWARD
    level = data.get('base', {}).get('level', 0)
    if level < row['lv']:
        return ERROR_LEVEL_GIFT_LEVEL_NOT_ENOUGH
    gifts, free = _gift_state(data)
    if _gift_got(gifts, free, idx):
        return ERROR_LEVEL_GIFT_ALREADY_GET
    items = day_play.roll(tw, row['f_rwd_id'], level, rng)
    if not items:
        raise TableError('level_gift_conf', idx, reason='missing_reward')
    try:
        day_play.grant(data, tw, items, bound=bound)
    except FieldError:
        return BAG_FULL
    gifts[idx] = {'idx': idx, 'got': 1}
    free[idx] = 1
    return OK


def _fund_state(data):
    fund = data.setdefault(FUND, {})
    for key, value in _FUND_EMPTY.items():
        if key not in fund:
            fund[key] = type(value)()
    return fund


def _deduct_yuanbao(base, amount):
    """Deduct free_diamond first, then diamond; no partial charge when short."""
    free, diamond = base.get('free_diamond', 0), base.get('diamond', 0)
    if free + diamond < amount:
        return False
    used = min(free, amount)
    base['free_diamond'] = free - used
    base['diamond'] = diamond - (amount - used)
    return True


def tick_login_fund(data, tw, now):
    """SERVER_DRAFT_POLICY: advance login_fund_day one game day per 05:00 boundary."""
    fund = data.get(FUND)
    if not fund or not fund.get('login_fund'):
        return False
    stamp = fund.get('login_fund_day_time', 0)
    if stamp == 0:
        fund['login_fund_day_time'] = int(now)
        return False
    today = day_play.game_day(tw, now)
    last = day_play.game_day(tw, stamp)
    if today <= last:
        return False
    fund['login_fund_day'] = fund.get('login_fund_day', 0) + (today - last).days
    fund['login_fund_day_time'] = int(now)
    return True


def fund_unlock(data, tw, now):
    """Unlock or buy funds with yuanbao. Returns (code, fund_consts event)."""
    now = int(now)
    base = _base(data)
    fund = _fund_state(data)
    if fund['fund_type'] == 0:
        cost = tw.get('fund', 1)['money_1_direct']
        if type(cost) is not int or cost <= 0:
            raise TableError('fund', 1, reason='invalid_price')
        if not _deduct_yuanbao(base, cost):
            return ERR_LACK_YUANBAO, EVENT_UNLOCK_FUND
        fund.update(fund_type=FUND_1, buy_time=now, funds={}, finish_time={},
                    level_rewards={}, reset_fund=False, login_fund=False)
        return OK, EVENT_CHARGE_SUCC
    if not fund['reset_fund']:
        fund['reset_fund'] = True
        return OK, EVENT_UNLOCK_FUND
    if not fund['login_fund']:
        cost = tw.get('login_fund', 1)['money_3_direct']
        if type(cost) is not int or cost <= 0:
            raise TableError('login_fund', 1, reason='invalid_price')
        if not _deduct_yuanbao(base, cost):
            return ERR_LACK_YUANBAO, EVENT_UNLOCK_FUND
        fund.update(login_fund=True, login_fund_day=1, login_fund_day_time=now,
                    login_fund_reward={}, login_rewards={})
        return OK, EVENT_CHARGE_SUCC
    return ERR_FUND_LOGIN_BUY_LIMIT, EVENT_UNLOCK_FUND


def _tier_money(row, fund_type):
    if fund_type == FUND_1:
        return row['money_1_back']
    return row['money_2_back_min']  # SERVER_DRAFT_POLICY: archived minimum


def fund_level_reward(data, tw, fund_type, level):
    if fund_type not in (FUND_1, FUND_2):
        return INVALID, 0
    row = tw.rows['fund_return'].get(level)
    if row is None:
        return INVALID, 0
    fund = _fund_state(data)
    if fund['fund_type'] != fund_type:
        return ERR_FUND_NO_BUY, 0
    base = _base(data)
    if base.get('level', 0) < level:
        return ERR_FUND_LEVEL_LIMIT, 0
    if fund['funds'].get(level):
        return ERR_FUND_HAS_GET, 0
    money = int(_tier_money(row, fund_type))
    base['diamond'] = base.get('diamond', 0) + money
    fund['funds'][level] = 1
    fund['level_rewards'][level] = 1
    return OK, money


def fund_level_reward_multi(data, tw, fund_type):
    if fund_type not in (FUND_1, FUND_2):
        return INVALID, 0
    fund = _fund_state(data)
    if fund['fund_type'] != fund_type:
        return ERR_FUND_NO_BUY, 0
    base = _base(data)
    level, total, claimed = base.get('level', 0), 0, []
    for tier in sorted(tw.rows['fund_return']):
        if tier > level or fund['funds'].get(tier):
            continue
        total += int(_tier_money(tw.rows['fund_return'][tier], fund_type))
        fund['funds'][tier] = 1
        fund['level_rewards'][tier] = 1
        claimed.append(tier)
    if not claimed:
        return ERR_FUND_HAS_GET, 0
    base['diamond'] = base.get('diamond', 0) + total
    return OK, total


def fund_login_reward(data, tw, login_day):
    row = tw.rows['login_fund_return'].get(login_day)
    if row is None:
        return INVALID, 0
    fund = _fund_state(data)
    if not fund['login_fund']:
        return ERR_FUND_NO_BUY, 0
    if fund['login_fund_day'] < login_day:
        return ERR_FUND_LOGIN_DAY_LIMIT, 0
    if fund['login_fund_reward'].get(login_day):
        return ERR_FUND_LOGIN_REWARD_LIMIT, 0
    money = int(row['money_3_back'])
    base = _base(data)
    base['diamond'] = base.get('diamond', 0) + money
    fund['login_fund_reward'][login_day] = 1
    fund['login_rewards'][login_day] = 1
    return OK, money


def welfare_reward(data, tw, idx):
    """Record a welfare_gifts claim once. Returns (code, gap reason or None).

    The TW server welfare_gifts table only has display columns, so a successful
    claim returns the reviewed gap `welfare_gifts_no_reward_column` for the
    handler to report; no items are invented.
    """
    table = tw.rows.get('welfare_gifts')
    if not table or idx not in table:
        return INVALID, None
    rewards = _base(data).setdefault('welfare_reward', {})
    if rewards.get(idx):
        return ALREADY, None
    rewards[idx] = 1
    return OK, 'welfare_gifts_no_reward_column'
