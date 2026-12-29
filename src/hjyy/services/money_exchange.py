"""TW 63.1.1.79 currency exchange (MoneyExchangeService, money_exchange_rate). server-only draft.

Client contract:
- hexm/client/service/money/money_exchange_service.py:32 exchange(to_type, from_type, from_num)
  sends C2S rpc_money_exchange(to_type, from_type, from_num) (rpc_catalog index 636843728).
  Line 39 sends cash/bank priority to rpc_exchange_silver_to (p12_growth_trade_gaps.silver_to).
- hexm/client/net/entities/avatar_members/imp_money.py:28 receives
  rpc_money_exchange_back(err: Int, data: Dict) (index 1367267675).
- hexm/common/consts/money_consts.py: TYPE_DIAMOND=0, TYPE_SILVER=2, TYPE_GOLD=3,
  TYPE_BANK_SILVER=21, TYPE_TOKEN_COMMON=101, TYPE_BIND_DIMOND=2000.
  get_lack_err:170 maps 0->21, 1->24, 2->23, 3->22, 101/2000->112056.
- hexm/common/errcode.py: ERR_MONEY_EXCHANGE_CANNOT=32001, ERR_INVALID_PARA=3.
- HD/bin_table/index8#82 money_exchange_rate (key_type=int, key=to_type, 6 rows).
- money_consts.MONEY_NAME/MONEY2ATTR_NAME, imp_money.get_money_by_type:13,
  player_base.get_money_by_type:719 and util.get_money_by_type:269 agree:
  101 is 赤金, base.com_token (owner, default 0), never auto_diamond_to_com_token.
  money_exchange_rate[101] and [2000] both quote 1:1 from type 0.
- mall_page_new._show_coupon_cnt:1259 uses misc.get_money_by_type:332.
  money_consts.is_festival_coin:146 covers 2000, read from festival_coins[2000].
  PlayerBase.total_diamond:414 sums diamond and free_diamond for type 0.
- MoneyExchangeNum._set_auto_exchange:496 and ShopItemDetailNew:751 send a
  boolean preference. _auto_exchanged_token_ensure_buy:1061 requests exchange
  separately. A purchase cannot silently debit yuanbao for missing token 101.

SERVER_DRAFT_POLICY:
- Currency 0 spends free_diamond first. For conversion to 2000 only debit
  diamond, never an unmigrated checkpoint's ambiguous free_diamond balance.
- 1/2001 and bank withdrawals are outside the generic exchange route.
"""
from copy import deepcopy
from fractions import Fraction

from .economy_core import Debit, pay

OK, INVALID = 0, 3
ERR_MONEY_EXCHANGE_CANNOT = 32001
ERR_LACK_YUANBAO, ERR_LACK_GOLD, ERR_LACK_SILVER, ERR_LACK_MONEY = 21, 22, 23, 112056
TYPE_DIAMOND, TYPE_SILVER, TYPE_GOLD, TYPE_BIND_DIAMOND = 0, 2, 3, 2000
TYPE_TOKEN_COMMON = 101
WALLETS = {TYPE_DIAMOND: 'diamond', 1: 'black_coin', TYPE_SILVER: 'silver', TYPE_GOLD: 'gold',
           TYPE_TOKEN_COMMON: 'com_token', TYPE_BIND_DIAMOND: 'festival_coins'}
LACK = {TYPE_DIAMOND: ERR_LACK_YUANBAO, TYPE_SILVER: ERR_LACK_SILVER,
        TYPE_GOLD: ERR_LACK_GOLD, TYPE_TOKEN_COMMON: ERR_LACK_MONEY, TYPE_BIND_DIAMOND: ERR_LACK_MONEY}
DEST_WALLETS = frozenset(LACK)
MAX_BALANCE = 2**63 - 1


def balance(base, money_type):
    """Read one wallet without materializing it on a declined purchase."""
    if money_type == TYPE_BIND_DIAMOND:
        return base.get('festival_coins', {}).get(money_type, 0)
    return base.get(WALLETS[money_type], 0)


def set_balance(base, money_type, value):
    if money_type == TYPE_BIND_DIAMOND:
        base.setdefault('festival_coins', {})[money_type] = value
    else:
        base[WALLETS[money_type]] = value


def debit(base, money_type, amount, *, paid_only=False):
    """Resolve the exact source of a quote without creating missing wallets."""
    if money_type == TYPE_BIND_DIAMOND:
        return Debit(base.get('festival_coins', {}), money_type, amount)
    if money_type == TYPE_DIAMOND and not paid_only:
        return Debit(base, 'free_diamond', amount, fallback='diamond')
    return Debit(base, WALLETS[money_type], amount)


def _available(base, money_type):
    return debit(base, money_type, 0).available()


def _charge(base, money_type, amount):
    # Compatibility for callers that preflight before granting on their draft.
    if not pay(debit(base, money_type, amount)):
        raise ValueError('insufficient_currency')


def _rate(tw, to_type, from_type):
    table = getattr(tw, 'rows', {}).get('money_exchange_rate')
    if table is None:
        return None
    row = table.get(to_type)
    if not row or row.get('id') != to_type:
        return None
    sources = row.get('source_currency')
    ratios = row.get('exchange_ratio')
    if (type(sources) is not tuple or type(ratios) is not tuple
            or len(sources) != len(ratios)):
        return None
    for source, ratio in zip(sources, ratios):
        if source == from_type:
            if type(ratio) not in (int, float) or ratio <= 0:
                return None
            return Fraction(str(ratio))
    return None


def exchange(state, tw, to_type, from_type, from_num, *, gaps=None):
    """Apply rpc_money_exchange(to_type, from_type, from_num) atomically on state."""
    gaps = [] if gaps is None else gaps
    if (any(type(v) is not int for v in (to_type, from_type, from_num))
            or not 0 <= to_type < 2**31 or not 0 <= from_type < 2**31
            or not 0 < from_num < 2**31 or to_type == from_type):
        gaps.append('invalid_argument')
        return INVALID, {}
    if from_type not in LACK or to_type not in DEST_WALLETS:
        gaps.append(f'unsupported_pair_{from_type}_{to_type}')
        return ERR_MONEY_EXCHANGE_CANNOT, {}
    if 'money_exchange_rate' not in getattr(tw, 'rows', {}):
        gaps.append('missing_money_exchange_rate')
        return ERR_MONEY_EXCHANGE_CANNOT, {}
    ratio = _rate(tw, to_type, from_type)
    if ratio is None:
        gaps.append(f'missing_rate_{from_type}_{to_type}')
        return ERR_MONEY_EXCHANGE_CANNOT, {}
    product = from_num * ratio
    to_num = int(product)
    if to_num <= 0 or to_num > MAX_BALANCE:
        gaps.append('invalid_exchange_amount')
        return INVALID, {}
    base = state.get('base')
    if type(base) is not dict:
        gaps.append('missing_base')
        return ERR_MONEY_EXCHANGE_CANNOT, {}
    bind = (from_type, to_type) == (TYPE_DIAMOND, TYPE_BIND_DIAMOND)
    trial = deepcopy(base)
    if not pay(debit(trial, from_type, from_num, paid_only=bind)):
        return LACK[from_type], {}
    total = balance(base, to_type) + to_num
    if total > MAX_BALANCE:
        gaps.append('balance_overflow')
        return ERR_MONEY_EXCHANGE_CANNOT, {}
    set_balance(trial, to_type, total)
    base.clear()
    base.update(trial)
    return OK, {'to_type': to_type, 'from_type': from_type, 'from_num': from_num, 'to_num': to_num}
