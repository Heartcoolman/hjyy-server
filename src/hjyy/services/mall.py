"""TW 63.1.1.79 mall (天机阁) purchase transform. server-only draft.

Client contract (TW archive 63.1.1.79)
- hexm/common/consts/mall_consts.py get_item_sys_d maps MALL_TYPE_NORMAL=0,
  MATERIAL=1, DISCOUNT=2, VIEW=3, HORSE=4, GIFT=5, MAKEUP=6 and
  SUPER_VALUE=13 to the eight mall_items_* tables; COUPON_LIMIT_PERIOD_MAP is
  {'day': 0, 'week': 1, 'month': 2, 'all_time': 10}.
- hexm/client/service/mall/mall_service.py:99 MallService.buy: type 10 is
  routed to coupon_buy -> rpc_shop_buy(SHOP_TYPE_BIND_DIAMOND, item_id, count);
  every other type uses unit = sys_d['rate_price'] when rate_price is not None
  else sys_d['price'] and sends mall_buy(type_no, No, count).
- mall_service.py:1270 buy_count_limit: limit_plus decides the cap when the
  column is present (<= 0 means unlimited); otherwise limit; the period is
  sys_d.get('limit_period', 0). :1235 get_next_refresh_time reads the
  ts_day_refresh / ts_week_refresh / ts_month_refresh stamps.
- mall_service.py:355 rpc_buy assigns data['errcode'] = err, so
  rpc_mall('buy', err, data) always carries a dict.
- common/errcode.py: ERR_INVALID_PARA=3, ERR_FORBIDDEN=6, ERR_SYS_D=800004,
  ERR_MALL_NO=13001, ERR_LACK_YUANBAO=21, ERR_LACK_GOLD=22,
  ERR_LACK_SILVER=23, ERR_LACK_BLACK_COIN=24, ERR_LACK_LEVEL=112006, ERR_LACK_MONEY=112056,
  ERR_BAG_TOO_FULL=30, ERR_MALL_BUY_LIMIT=112065.
- common/consts/money_consts.py: TYPE_DIAMOND=0 (client total_diamond =
  diamond + free_diamond), TYPE_SILVER=2, TYPE_GOLD=3, TYPE_BIND_DIMOND=2000.
  services/potential.py:113 and services/zongmen.py:68 spend free_diamond
  before diamond for 元宝.

SERVER_DRAFT_POLICY and gaps
- Currency 0 charges free_diamond then diamond so the client's total_diamond
  check agrees; currency 2000 charges free_diamond only. money_consts.MONEY2ATTR_NAME
  maps 1 to base.black_coin (guild.BASE_FIELDS). 101 (TYPE_TOKEN_COMMON)
  has no wallet in the offline schema and is refused with a recorded gap.
- Free gifts (mall_items_gift rows 1-3, can_be_free=1 and price=0) belong to
  mall_fetch_gift (imp_gifts); mall_buy refuses them so the cooldown cannot be
  bypassed.
- bind_diamond_item (type 10) is not in the TW export; rpc_shop_buy refuses
  without granting.
- Item numbers resolve through day_play.split_bound (bind_items and the
  10_000_000 offset) and day_play.grant into the template’s bag. Equipment
  templates would use equipment.grant; no current mall row resolves to equips.
- onsell_time / offsell_time / is_auto_sell / ladder_purchase_server_level are
  client list filters. For appearance sales we also enforce both timestamps.
"""
from copy import deepcopy
from datetime import datetime

from hjyy.sync import mall as mall_sync
from hjyy.sync.gifts import MALL
from hjyy.sync.live import FieldError
from . import day_play, equipment
from .outfits import ITEM_SUBTYPES, OutfitError, Outfits
from .tables import TableError, positive

# common/errcode.py
OK, INVALID, FORBIDDEN, BAG_FULL = 0, 3, 6, 30
SYS_D, MALL_NO = 800004, 13001
LACK_LEVEL, LACK_MONEY, BUY_LIMIT = 112006, 112056, 112065
WALLETS = {1: 'black_coin', 2: 'silver', 3: 'gold', 2000: 'free_diamond'}
LACK = {0: 21, 1: 24, 2: 23, 3: 22, 2000: 112056}
CURRENCIES = frozenset(LACK)
# basic_shop_consts.py SHOP_TYPE_BIND_DIAMOND; coupon_buy sends this as arg 0.
SHOP_TYPE_BIND_DIAMOND = 15
PERIOD_VALUES = (0, 1, 2, mall_sync.ALL_TIME)


def lookup(tw, type_no, item_no):
    """Mall row for (type_no, item_no), mirroring mall_consts.get_item_sys_d."""
    if type(type_no) is not int or type(item_no) is not int:
        return None
    table = mall_sync.TYPE_TO_TABLE.get(type_no)
    rows = getattr(tw, 'rows', None)
    if table is None or rows is None:
        return None
    table_rows = rows.get(table)
    row = table_rows.get(item_no) if table_rows is not None else None
    return row if row is not None and row.get('id') == item_no else None


def unit_price(row):
    """MallService.buy:103-139 prefers rate_price whenever the column exists."""
    return row['rate_price'] if row.get('rate_price') is not None else row['price']


def limit_of(row):
    """(cap, period) as MallService.buy_count_limit:1270 reads the row.

    A None cap is unlimited (limit_plus <= 0 or neither limit column).
    """
    limit_plus = row.get('limit_plus')
    cap = limit_plus if limit_plus is not None else row.get('limit')
    if cap is None or (type(cap) is int and cap <= 0):
        return None, None
    if type(cap) is not int:
        return cap, None
    return cap, row.get('limit_period', 0)


def _available(base, currency_no):
    if currency_no == 0:
        return base.get('diamond', 0) + base.get('free_diamond', 0)
    return base.get(WALLETS[currency_no], 0)


def _charge(base, currency_no, total):
    if currency_no == 0:
        free = base.get('free_diamond', 0)
        used = min(free, total)
        base['free_diamond'] = free - used
        base['diamond'] = base.get('diamond', 0) - (total - used)
    else:
        key = WALLETS[currency_no]
        base[key] = base.get(key, 0) - total


def buy(state, tw, type_no, item_no, count, now, *, bound=True, gaps=None):
    """Buy one mall row on a detached copy. `state` is untouched unless OK.

    Returns (errcode, dict); the dict is empty on every failure. `gaps`
    collects reviewed refusal reasons for the caller to record.
    """
    gaps = [] if gaps is None else gaps
    if (type(type_no) is not int or not 0 <= type_no < 2**31
            or type(item_no) is not int or not 0 < item_no < 2**31
            or type(count) is not int or not 1 <= count <= 999):
        gaps.append('invalid_argument')
        return INVALID, {}
    trial = deepcopy(state)
    code, payload = _buy(trial, tw, type_no, item_no, count, int(now), bound, gaps)
    if code == OK:
        state.clear()
        state.update(trial)
    return code, payload


def _buy(state, tw, type_no, item_no, count, now, bound, gaps):
    table = mall_sync.TYPE_TO_TABLE.get(type_no)
    if table is None:
        gaps.append(f'unsupported_mall_type_{type_no}')
        return FORBIDDEN, {}
    rows = getattr(tw, 'rows', None)
    table_rows = rows.get(table) if rows is not None else None
    if table_rows is None:
        gaps.append('missing_' + table)
        return FORBIDDEN, {}
    row = table_rows.get(item_no)
    if row is None or row.get('id') != item_no:
        return MALL_NO, {}
    mall_sync.initialize(state, now, tw=tw)

    base = state.get('base')
    if type(base) is not dict:
        gaps.append('missing_base')
        return FORBIDDEN, {}
    need = row.get('level_limit')
    if need is not None:
        if type(need) is not int or need < 0:
            gaps.append('invalid_level_limit')
            return FORBIDDEN, {}
        if base.get('level', 1) < need:
            return LACK_LEVEL, {}

    price = unit_price(row)
    if row.get('can_be_free'):
        gaps.append('free_gift_not_buyable')
        return FORBIDDEN, {}
    if not positive(price):
        gaps.append('invalid_price')
        return FORBIDDEN, {}

    counts = state[MALL][mall_sync.COUNTERS_BY_TYPE[type_no]]
    bought = counts.get(item_no, 0)
    if type(bought) is not int or bought < 0:
        gaps.append('invalid_buy_count')
        return FORBIDDEN, {}
    cap, period = limit_of(row)
    if cap is not None:
        if not positive(cap):
            gaps.append('invalid_limit')
            return FORBIDDEN, {}
        if period not in PERIOD_VALUES:
            gaps.append(f'unsupported_limit_period_{period}')
            return FORBIDDEN, {}
        if period != mall_sync.ALL_TIME and state[MALL][mall_sync.STAMPS[period]] <= now:
            gaps.append('incomplete_limit_tables')
            return FORBIDDEN, {}
        if bought + count > cap:
            return BUY_LIMIT, {}

    currency_no = row.get('currency_no')
    if type(currency_no) is not int or currency_no not in CURRENCIES:
        gaps.append(f'unsupported_currency_{currency_no}')
        return FORBIDDEN, {}
    total = price * count
    if total >= 2**63:
        gaps.append('invalid_price')
        return FORBIDDEN, {}
    if _available(base, currency_no) < total:
        return LACK[currency_no], {}

    stuff_no = row.get('stuff_no')
    if type(stuff_no) is not int or stuff_no <= 0:
        gaps.append('invalid_stuff_no')
        return FORBIDDEN, {}
    if 'bind_items' not in rows:
        gaps.append('missing_bind_items')
        return FORBIDDEN, {}
    try:
        real, bind = day_play.split_bound(stuff_no, tw)
    except (day_play.Unsupported, TableError) as exc:
        gaps.append(str(exc))
        return FORBIDDEN, {}
    item = rows.get('stuff_items', {}).get(real, {})
    if item.get('saddle'):
        from .mounts import saddle_deadline
        no = item['saddle']
        owned = state.get('mounts_data', {}).get('has_saddles', {}).get(no, 0)
        if (saddle_deadline(tw, item, now) is None or count != 1 or owned == -1 or owned > now):
            gaps.append('invalid_or_owned_saddle')
            return FORBIDDEN, {}
    if table == 'mall_items_view' or (item.get('type') == 2 and item.get('subtype') in ITEM_SUBTYPES):
        # TW mall_items_view.stuff_no can be bound. The calendar and entitlement
        # use one Taipei timestamp. Never charge on a failed wardrobe preview.
        for key, opening in (('onsell_time', True), ('offsell_time', False)):
            if key in row and (now >= datetime(*row[key], tzinfo=mall_sync.TZ).timestamp()) != opening:
                gaps.append('appearance_off_sale')
                return FORBIDDEN, {}
        try:
            Outfits(tw).check_purchase(state, real, count, now)
        except OutfitError as exc:
            gaps.append('appearance_' + exc.reason)
            # stuff_consts.E_ERROR_FASHION_HAS_UNLOCK / E_ERROR_SCHOOL_LIMIT.
            return {'already_unlocked': 112077, 'ineligible': 105079,
                    'invalid_level': LACK_LEVEL}.get(exc.reason, FORBIDDEN), {}
    try:
        if real in rows.get('equips', {}):
            equipment.initialize(state, tw)
            for _ in range(count):
                key = equipment.grant(state, tw, real)
                if bind:
                    state[equipment.BAG][key]['bind'] = 1
        else:
            day_play.grant(state, tw, {stuff_no: count}, bound=bound)
    except FieldError as exc:
        if exc.reason in ('bag_full', 'over_limit'):
            return BAG_FULL, {}
        gaps.append(str(exc))
        return FORBIDDEN, {}
    except (day_play.Unsupported, TableError) as exc:
        gaps.append(str(exc))
        return FORBIDDEN, {}

    _charge(base, currency_no, total)
    counts[item_no] = bought + count
    mall_sync.update_owner_fields(state[MALL])
    return OK, {'type_no': type_no, 'No': item_no, 'count': count}
