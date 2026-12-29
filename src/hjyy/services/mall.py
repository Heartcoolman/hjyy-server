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

- money_consts.MONEY2ATTR_NAME and client/util/util.py:269 read 101 from
  base.com_token. mall_page_new.py:1259 and misc.py:332 read 2000 from
  base.festival_coins[2000]. Neither contributes to total_diamond.

SERVER_DRAFT_POLICY and gaps
- Free gifts (mall_items_gift rows 1-3, can_be_free=1 and price=0) belong to
  mall_fetch_gift (imp_gifts); mall_buy refuses them so the cooldown cannot be
  bypassed.
- Only rpc_shop_buy(15, id, count) reaches bind_diamond_item. ShopItem:37–58
  reads limit, price, currency_no and limit_period. Row 1 costs currency 0,
  the other 149 rows cost 2000. MallService._check_auto_sell:183 gates 150.
  errcode.ERR_BIND_DIAMOND_SHOP_LIMIT=709111.
- Item numbers resolve through day_play.split_bound (bind_items and the
  10_000_000 offset) and day_play.grant into the template’s bag. Equipment
  templates would use equipment.grant; no current mall row resolves to equips.
- MallService._check_auto_sell:183 and _check_lv_limit:202. Enforce both
  timestamps across tabs, plus stuff_items.level_require and the realm cap.
  Furniture (3/903), realpet cubs (3/131, pet_function_type=9) and time extensions
  (unlock_mode=3 shared duration) have no usable local redemption path.
- basic_shop_consts: shop 12 belongs to yayun_service:268. Shop 222 needs
  a partner approval and is closed before any debit.
"""
from copy import deepcopy
from datetime import datetime

from hjyy.sync import mall as mall_sync
from hjyy.sync.gifts import MALL
from hjyy.sync.live import FieldError
from . import day_play, equipment, level_cap, replace_effects
from .money_exchange import LACK as EXCHANGE_LACK, _available, _charge
from .outfits import OutfitError, Outfits, is_outfit_item
from .tables import TableError, positive
from .tw_data import generation_index

# common/errcode.py
OK, INVALID, FORBIDDEN, BAG_FULL = 0, 3, 6, 30
SYS_D, MALL_NO = 800004, 13001
LACK_LEVEL, LACK_MONEY, BUY_LIMIT = 112006, 112056, 112065
LACK = {**EXCHANGE_LACK, 1: 24}
CURRENCIES = frozenset(LACK)
# basic_shop_consts.py SHOP_TYPE_BIND_DIAMOND; coupon_buy sends this as arg 0.
SHOP_TYPE_YAYUN, SHOP_TYPE_BIND_DIAMOND, SHOP_TYPE_JIEYUAN = 12, 15, 222
BIND_LIMIT = 709111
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


def _unusable(tw, item):
    # 63.1.1.79 stuff_items and stuff_button_config: refuse previews that
    # need handlers/generation unavailable locally, including exhibition
    # action 241 with parameter 1 (the other action variant has parameter 2).
    kind = item.get('type'), item.get('subtype')
    if kind == (3, 903):
        return 'unsupported_furniture'
    if kind == (3, 131) and item.get('pet_function_type') == 9:
        return 'unsupported_realpet'
    if kind == (3, 192):
        return 'unsupported_shuojin'
    button = tw.rows['stuff_button_config'].get(item.get('click_button_config'), {})
    if button.get('button1_function') == 241 and button.get('button1_param') == (1,):
        return 'unsupported_exhibition_room'
    if item.get('flying_horse') or kind == (2, 19):
        return 'unsupported_mount_or_pendant'
    if item.get('unlock_mode') == 3 and item.get('add_time_num'):
        return 'unsupported_shared_duration'
    if saddle := item.get('saddle'):
        # SERVER_DRAFT_POLICY: no verified redemption for Yayun saddles.
        # This source veto is independent of mounts.saddle_available's asset
        # audit. Check all source variants, including offset-bound products.
        if not tw.rows.get('yayun_shop_item') or not tw.rows.get('saddle_stuffs'):
            return 'unsupported_saddle'
        offers = generation_index(tw, 'mall.yayun', None, lambda: frozenset(
            day_play.split_bound(row['stuff_no'], tw)[0]
            for row in tw.rows['yayun_shop_item'].values()))
        if not offers.isdisjoint(tw.rows['saddle_stuffs'].get(saddle, {}).get('stuff_nos', ())):
            return 'unsupported_saddle'


def _box_gap(state, tw, item, count, now, seen):
    """Inspect possible payouts without opening the box or drawing a random result."""
    # Non-box items (e.g. treasure map 301002) also use item_box for
    # activity rewards. They are not opened through the type-5 box handler.
    if item.get('type') != 5:
        return
    level = min(state['base'].get('level', 1), level_cap.HARD_CAP)
    if item.get('school_box_id'):
        school = state['base'].get('school')
        groups = item['school_box_id']
        if not positive(school) or school > len(groups):
            return 'invalid_school_box'
        rewards = list(groups[school - 1])
    elif item.get('item_box'):
        rewards = [item['item_box']]
    else:
        rewards = list(item.get('related_box_num', ()))
    while rewards:
        number = rewards.pop()
        if number in seen:
            continue
        seen.add(number)
        row = tw.rows['rewards'].get(number)
        if not row:
            return 'missing_box_reward'
        # 46015/46016 have token_type + token_id, no verified money curve.
        if row.get('token_id'):
            return 'missing_token_curve'
        for (low, high), group in zip(row.get('reward_level_limit', ()), row.get('extra_reward_list', ())):
            if low <= level <= high:
                rewards.extend(group)
        for pool in row.get('sub_reward_list', ()):
            rewards.extend(n for n, weight in pool if n and weight)
        contents = [(n, high) for n, _, high in row.get('fixed_stuff', ()) if n and high]
        for pool in row.get('random_stuff_list', ()):
            contents.extend((n, amount) for n, amount, weight in pool if n and amount and weight)
        for raw, amount in contents:
            real, _ = day_play.split_bound(raw, tw)
            child = tw.rows['stuff_items'].get(real)
            if not child:
                if real in tw.rows['equips']:
                    continue
                return 'missing_box_template'
            # E.g. mall_items_normal[218]. Both pieces must be redeemable
            # by this character. A sealed box cannot bypass duplicate rights.
            if child.get('type') == 2 and check_purchase(state, tw, real, count * amount, now):
                return 'unusable_box_appearance'
            gap = _unusable(tw, child) or _box_gap(state, tw, child, count * amount, now, seen)
            if gap:
                return gap


def check_purchase(state, tw, real, count, now, *, gaps=None, view=False):
    """Shared, read-only check after split_bound. Never consume a purchase slot here."""
    gaps = [] if gaps is None else gaps
    base = state['base']
    item = tw.rows.get('stuff_items', {}).get(real)
    if not item:
        if real in tw.rows.get('equips', {}):
            return OK
        gaps.append('missing_template')
        return FORBIDDEN
    level = min(base.get('level', 1), level_cap.HARD_CAP)
    gap = _unusable(tw, item) or _box_gap(state, tw, item, count, now, set())
    if gap:
        gaps.append(gap)
        return FORBIDDEN
    if item.get('level_require', 1) > level:
        return LACK_LEVEL
    if item.get('effect_change'):
        return replace_effects.check_item(state, tw, item, buying=True, count=count)[0]
    if item.get('saddle'):
        from .mounts import saddle_available, saddle_deadline
        no = item['saddle']
        owned = state.get('mounts_data', {}).get('has_saddles', {}).get(no, 0)
        if (not saddle_available(tw, no) or saddle_deadline(tw, item, now) is None
                or count != 1 or owned == -1 or owned > now):
            gaps.append('invalid_or_owned_saddle')
            return FORBIDDEN
    if view or is_outfit_item(item):
        try:
            Outfits(tw).check_purchase(state, real, count, now)
        except OutfitError as exc:
            gaps.append('appearance_' + exc.reason)
            # stuff_consts.E_ERROR_FASHION_HAS_UNLOCK / E_ERROR_SCHOOL_LIMIT.
            return {'already_unlocked': 112077, 'ineligible': 105079,
                    'invalid_level': LACK_LEVEL}.get(exc.reason, FORBIDDEN)
    return OK


def buy(state, tw, type_no, item_no, count, now, *, bound=True, gaps=None, shop=False):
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
    if shop and type_no == SHOP_TYPE_YAYUN:
        from . import p8_achieve_book
        return p8_achieve_book.buy_yayun(state, tw, item_no, count, int(now), bound=bound)
    if shop and type_no == SHOP_TYPE_JIEYUAN:
        gaps.append('jieyuan_requires_partner')
        return FORBIDDEN, {}
    if shop and type_no != SHOP_TYPE_BIND_DIAMOND:
        gaps.append('unsupported_shop')
        return FORBIDDEN, {}
    table = mall_sync.BIND_TABLE if shop else mall_sync.TYPE_TO_TABLE.get(type_no)
    trial = deepcopy(state)
    code, payload = _buy(trial, tw, table, type_no, item_no, count, int(now), bound, gaps)
    if code == OK:
        state.clear()
        state.update(trial)
    return code, payload


def _buy(state, tw, table, type_no, item_no, count, now, bound, gaps):
    coupon = table == mall_sync.BIND_TABLE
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
    if coupon and row.get('tab_id') not in rows['bind_diamond_page']:
        return FORBIDDEN, {}
    start, end = row.get('onsell_time'), row.get('offsell_time')
    if ((start and now < datetime(*start, tzinfo=mall_sync.TZ).timestamp())
            or (end and now > datetime(*end, tzinfo=mall_sync.TZ).timestamp())):
        gaps.append('appearance_off_sale' if table == 'mall_items_view' else 'off_sale')
        return FORBIDDEN, {}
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
        if min(base.get('level', 1), level_cap.HARD_CAP) < need:
            return LACK_LEVEL, {}

    price = unit_price(row)
    if row.get('can_be_free'):
        gaps.append('free_gift_not_buyable')
        return FORBIDDEN, {}
    if not positive(price):
        gaps.append('invalid_price')
        return FORBIDDEN, {}

    if coupon:
        counts = state[mall_sync.BIND]
        entry = counts.get(item_no, {'ID': item_no, 'count': 0})
        if type(entry) is not dict or entry.get('ID') != item_no:
            return FORBIDDEN, {}
        bought = entry.get('count')
    else:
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
        stamps, bag = (mall_sync.BIND_STAMPS, counts) if coupon else (mall_sync.STAMPS, state[MALL])
        if period != mall_sync.ALL_TIME and bag.get(stamps[period], 0) <= now:
            gaps.append('incomplete_limit_tables')
            return FORBIDDEN, {}
        if bought + count > cap:
            return (BIND_LIMIT if coupon else BUY_LIMIT), {}

    currency_no = row.get('currency_no')
    if type(currency_no) is not int or currency_no not in CURRENCIES:
        gaps.append(f'unsupported_currency_{currency_no}')
        return FORBIDDEN, {}
    total = price * count
    if total >= 2**63:
        gaps.append('invalid_price')
        return FORBIDDEN, {}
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
    code = check_purchase(state, tw, real, count, now, gaps=gaps, view=table == 'mall_items_view')
    if code:
        return code, {}
    if _available(base, currency_no) < total:
        return LACK[currency_no], {}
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
    if coupon:
        counts[item_no] = {'ID': item_no, 'count': bought + count}
    else:
        counts[item_no] = bought + count
        mall_sync.update_owner_fields(state[MALL])
    return OK, {'type_no': type_no, 'No': item_no, 'count': count}
