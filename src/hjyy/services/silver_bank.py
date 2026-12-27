"""Silver bank and jieyuan fund accounts. server-only draft.

TW evidence: silver_bank_setting[1] (APR=3.0, day_limit=100000000) and
jieyuan_fund[1] (APR=3.0, day_limit=100000000). Field names match
sync/gifts.py silver_bank_data (principal/interest/principal_jy/interest_jy/
open_jieyuan_fund) plus sync/welfare.py BANK_EXTRA_FIELDS (day_exchanged,
ts_day_refresh, drawwith_lock). SilverBankProp's separate day_exchanged_jy /
ts_day_refresh_jy pair keeps the two accounts independent.

SERVER_DRAFT_POLICY:
- Interest is simple daily interest int(principal * APR / 100 / 365) per
  elapsed Taipei 05:00 game day (refresh_config default_refresh_time). The
  first stamp only anchors the clock; no offline history is invented.
- Deposits and withdrawals share each account's own daily cap.
- The offline server has no jieyuan couple/approval flow. jieyuan_deposit is
  the mirrored deposit helper; jieyuan_fund_try_withdraw executes directly
  when the fund is open and drawwith_lock is 0.
"""
from hjyy.sync.welfare import BANK
from . import day_play
from .money_exchange import MAX_BALANCE
from .tables import TableError

OK, BAG_FULL, INVALID = day_play.OK, day_play.BAG_FULL, 3
# common/errcode.py
ERR_SILVER_BANK_LACK = 20201
ERR_SILVER_BANK_WITHDRAW_LIMIT = 20202
ERR_SILVER_BANK_INTEREST_ZERO = 20203
ERR_JIEYUAN_FUND_MONEY_ERR = 129171
ERR_JIEYUAN_FUND_NOT_OPENED = 129173
ERR_JIEYUAN_FUND_FUND_NOT_ENOUGH = 129175
ERR_JIEYUAN_FUND_WITHDRAW_LIMIT = 129176
ERR_JIEYUAN_FUND_NO_INTEREST_TO_FETCH = 129201


def _base(data):
    return data.setdefault('base', {})


def _credit_cash(data, amount):
    """Check the sync.schema.check_scalar int64 boundary before releasing escrow."""
    base = _base(data)
    total = base.get('silver', 0) + amount
    if not 0 <= total <= MAX_BALANCE:
        return False
    base['silver'] = total
    return True


def _ensure(data):
    bank = data.setdefault(BANK, {})
    for key, value in (('principal', 0), ('interest', 0), ('principal_jy', 0),
                       ('interest_jy', 0), ('open_jieyuan_fund', False),
                       ('day_exchanged', 0), ('ts_day_refresh', 0), ('drawwith_lock', 0)):
        bank.setdefault(key, type(value)())
    bank.setdefault('day_exchanged_jy', 0)
    bank.setdefault('ts_day_refresh_jy', bank['ts_day_refresh'])
    return bank


def _limit(tw, table):
    row = tw.get(table, 1)
    limit = row.get('day_limit')
    if type(limit) is not int or limit <= 0:
        raise TableError(table, 1, reason='invalid_day_limit')
    return limit


def _apr(tw, table):
    row = tw.get(table, 1)
    apr = row.get('APR')
    if type(apr) not in (int, float) or apr < 0:
        raise TableError(table, 1, reason='invalid_apr')
    return apr


def daily_interest(principal, apr):
    """SERVER_DRAFT_POLICY: one game day of simple interest at the table APR."""
    numerator, denominator = apr.as_integer_ratio()
    return principal * numerator // (denominator * 100 * 365)


def begin(data, tw, now):
    """Add the bank fields and roll the account to the current game day."""
    bank = _ensure(data)
    refresh_day(tw, bank, now)
    return bank


def refresh_day(tw, bank, now):
    """Clear day_exchanged and credit one day's interest per elapsed game day."""
    now = int(now)
    today = day_play.game_day(tw, now)
    changed = False
    bank.setdefault('ts_day_refresh_jy', bank.get('ts_day_refresh', 0))
    for suffix, table in (('', 'silver_bank_setting'), ('_jy', 'jieyuan_fund')):
        key = 'ts_day_refresh' + suffix
        stamp = bank.get(key, 0)
        if not stamp:
            bank[key] = now
            continue
        days = (today - day_play.game_day(tw, stamp)).days
        if days <= 0:
            continue
        principal = bank.get('principal' + suffix, 0)
        if principal > 0:
            interest = 'interest' + suffix
            bank[interest] = bank.get(interest, 0) + days * daily_interest(principal, _apr(tw, table))
        bank['day_exchanged' + suffix] = 0
        bank[key] = now
        changed = True
    return changed


def deposit(data, tw, money, now):
    if type(money) is not int or money <= 0:
        return INVALID
    bank = _ensure(data)
    refresh_day(tw, bank, now)
    base = _base(data)
    if base.get('silver', 0) < money:
        return ERR_SILVER_BANK_LACK
    if bank['day_exchanged'] + money > _limit(tw, 'silver_bank_setting'):
        return ERR_SILVER_BANK_WITHDRAW_LIMIT
    if bank['principal'] + money > MAX_BALANCE:
        return INVALID
    base['silver'] = base.get('silver', 0) - money
    bank['principal'] += money
    bank['day_exchanged'] += money
    return OK


def withdraw(data, tw, money, now):
    if type(money) is not int or money <= 0:
        return INVALID
    bank = _ensure(data)
    refresh_day(tw, bank, now)
    if bank['principal'] < money:
        return ERR_SILVER_BANK_LACK
    if bank['day_exchanged'] + money > _limit(tw, 'silver_bank_setting'):
        return ERR_SILVER_BANK_WITHDRAW_LIMIT
    if not _credit_cash(data, money):
        return INVALID
    bank['principal'] -= money
    bank['day_exchanged'] += money
    return OK


def fetch_interest(data, tw, now):
    bank = _ensure(data)
    refresh_day(tw, bank, now)
    if bank['interest'] <= 0:
        return ERR_SILVER_BANK_INTEREST_ZERO
    if not _credit_cash(data, bank['interest']):
        return INVALID
    bank['interest'] = 0
    return OK


def jieyuan_deposit(data, tw, money, now):
    """Mirror of deposit for principal_jy. No reviewed C2S route calls it."""
    if type(money) is not int or money <= 0:
        return INVALID
    bank = _ensure(data)
    refresh_day(tw, bank, now)
    base = _base(data)
    if base.get('silver', 0) < money:
        return ERR_SILVER_BANK_LACK
    if bank['day_exchanged_jy'] + money > _limit(tw, 'jieyuan_fund'):
        return ERR_JIEYUAN_FUND_WITHDRAW_LIMIT
    if bank['principal_jy'] + money > MAX_BALANCE:
        return ERR_JIEYUAN_FUND_MONEY_ERR
    base['silver'] = base.get('silver', 0) - money
    bank['principal_jy'] += money
    bank['day_exchanged_jy'] += money
    return OK


def jieyuan_set_open(data, tw, flag):
    if type(flag) is not int or flag not in (0, 1):
        return INVALID
    bank = _ensure(data)
    bank['open_jieyuan_fund'] = bool(flag)
    return OK


def jieyuan_set_drawwith_lock(data, tw, flag):
    if type(flag) is not int or flag not in (0, 1):
        return INVALID
    bank = _ensure(data)
    bank['drawwith_lock'] = int(flag)
    return OK


def jieyuan_fetch_interest(data, tw, now):
    bank = _ensure(data)
    refresh_day(tw, bank, now)
    if not bank['open_jieyuan_fund']:
        return ERR_JIEYUAN_FUND_NOT_OPENED
    if bank['interest_jy'] <= 0:
        return ERR_JIEYUAN_FUND_NO_INTEREST_TO_FETCH
    if not _credit_cash(data, bank['interest_jy']):
        return ERR_JIEYUAN_FUND_MONEY_ERR
    bank['interest_jy'] = 0
    return OK


def jieyuan_try_withdraw(data, tw, money, now):
    if type(money) is not int or money <= 0:
        return ERR_JIEYUAN_FUND_MONEY_ERR
    bank = _ensure(data)
    refresh_day(tw, bank, now)
    if not bank['open_jieyuan_fund']:
        return ERR_JIEYUAN_FUND_NOT_OPENED
    if bank.get('drawwith_lock'):
        return ERR_JIEYUAN_FUND_WITHDRAW_LIMIT
    if bank['principal_jy'] < money:
        return ERR_JIEYUAN_FUND_FUND_NOT_ENOUGH
    if bank['day_exchanged_jy'] + money > _limit(tw, 'jieyuan_fund'):
        return ERR_JIEYUAN_FUND_WITHDRAW_LIMIT
    if not _credit_cash(data, money):
        return ERR_JIEYUAN_FUND_MONEY_ERR
    bank['principal_jy'] -= money
    bank['day_exchanged_jy'] += money
    return OK
