"""TW 63.1.1.79 mall limit counters (server-only draft).

Client contract (TW archive 63.1.1.79)
- hexm/common/property_define/avatar/mall.py: MallProp declares
  buy_count_normal, buy_count_material, buy_count_week, ts_day_refresh,
  ts_week_refresh, buy_count_view, buy_count_horse, buy_count_gift,
  buy_count_makeup, ts_gift_fetch and shop_data (MallPropNew with
  ts_day_refresh, ts_week_refresh, ts_month_refresh). Every field is
  OWN_CLIENT | PERSISTENT (flag_mask 10).
- hexm/common/consts/mall_consts.py: MALL_TYPE_NORMAL=0, MATERIAL=1,
  DISCOUNT=2, VIEW=3, HORSE=4, GIFT=5, MAKEUP=6, SUPER_VALUE=13 and
  COUPON_LIMIT_PERIOD_MAP {'day': 0, 'week': 1, 'month': 2, 'all_time': 10}.
- hexm/client/service/mall/mall_service.py:1235 get_next_refresh_time reads
  ts_day_refresh / ts_week_refresh / ts_month_refresh, so each stamp stores the
  next 05:00 Asia/Taipei boundary (refresh_config[1].default_refresh_time,
  matching shop._day and day_play.game_day).

Design (P6-A A2.1)
- One int map per mall table keeps bought counts so each row's limit_period
  can be cleared alone at its boundary; all_time (10) entries are never
  removed. The client property class ships seven maps plus shop_data, so
  buy_count_discount and buy_count_super_value are server-declared storage for
  the eight tables read by mall_consts.get_item_sys_d.
- MallProp.get_buy_count:112 sums the legacy counter with shop_data's count.
  _get_counts_by_type:121 reads buy_count_week for discounts and has no
  legacy counter for super value. MallPropNew.get_buy_count:81 reads
  shop_data[type_no][item_no].count. Send each count once. MallShopProp:48
  supplies type_no/No/ID. MallService.get_next_refresh_time:1235 looks up
  day at the root but week and month under shop_data.
- MallService.get_buy_count:1223 reads coupon counts from bind_diamond[id].
  avatar/bind_diamond_shop.ShopBag:59 inherits CommonShop:86,108 (owner
  stamps and ID -> ShopItem). get_refresh_type:53 defaults to day.
- initialize(data, now, tw=None) is idempotent. Without tw the exported TW
  tables are consulted once (cached) when a row-level period decision is
  needed; if the export is unavailable the stale stamp is kept so a later
  tw-aware call still clears the expired entries.
"""
from dataclasses import replace
from functools import cache

from hjyy.services import economy_core as economy
from hjyy.sync.schema import Flag, Rule

MALL = 'mall_data'
BIND = 'bind_diamond'
BIND_TABLE = 'bind_diamond_item'
TZ = economy.TZ

SYNC = Flag.OWN_CLIENT | Flag.PERSISTENT  # flag_mask 10
NUMBER = Rule(int, SYNC)
BIND_STAMPS = ('ts_refresh_day', 'ts_refresh_week', 'ts_refresh_month')
BIND_BAG = Rule(dict, SYNC, keys=(int,), children={key: NUMBER for key in BIND_STAMPS},
                item=Rule(dict, SYNC, children={'ID': NUMBER, 'count': NUMBER}))
COUNTS = Rule(dict, SYNC, keys=(int,), item=NUMBER)

TYPE_TO_TABLE = {
    0: 'mall_items_normal',
    1: 'mall_items_material',
    2: 'mall_items_discount',
    3: 'mall_items_view',
    4: 'mall_items_horse',
    5: 'mall_items_gift',
    6: 'mall_items_makeup',
    13: 'mall_items_super_value',
}
COUNTERS_BY_TYPE = {
    0: 'buy_count_normal',
    1: 'buy_count_material',
    2: 'buy_count_discount',
    3: 'buy_count_view',
    4: 'buy_count_horse',
    5: 'buy_count_gift',
    6: 'buy_count_makeup',
    13: 'buy_count_super_value',
}
STAMPS = ('ts_day_refresh', 'ts_week_refresh', 'ts_month_refresh')
_MALL_KEYS = dict(enumerate(STAMPS))
_BIND_KEYS = dict(enumerate(BIND_STAMPS))
ALL_TIME = economy.PERMANENT

HIDDEN = Flag.SERVER_ONLY | Flag.PERSISTENT
LOCAL_COUNTERS = Rule(dict, HIDDEN, keys=(int,), item=Rule(int, HIDDEN))
LOCAL_FIELDS = {'buy_count_discount', 'buy_count_super_value', 'ts_month_refresh'}
SHOP_ITEM = Rule(dict, SYNC, children={
    key: NUMBER for key in ('type_no', 'No', 'ID', 'count')})
SHOP = Rule(dict, SYNC, keys=(int,), item=SHOP_ITEM, children={'type_no': NUMBER})
MALL_EXTRA_FIELDS = {
    **{name: LOCAL_COUNTERS if name in LOCAL_FIELDS else COUNTS
       for name in COUNTERS_BY_TYPE.values()},
    'buy_count_week': COUNTS,
    'ts_day_refresh': NUMBER, 'ts_week_refresh': NUMBER,
    'ts_month_refresh': Rule(int, HIDDEN),
    'shop_data': Rule(dict, SYNC, keys=(int,), item=SHOP,
                      children={name: NUMBER for name in STAMPS}),
}


def update_owner_fields(state):
    """Project the two local counter names onto their distinct TW channels."""
    state['buy_count_week'] = dict(state['buy_count_discount'])
    shops = state.setdefault('shop_data', {})
    shops.update({name: state[name] for name in STAMPS})
    special = state['buy_count_super_value']
    if special:
        shop = {'type_no': 13}
        for no, count in special.items():
            shop[no] = dict(type_no=13, No=no, ID=no, count=count)
        shops[13] = shop
    else:
        shops.pop(13, None)


def with_mall_fields(catalog):
    """Compose MALL_EXTRA_FIELDS onto a catalog rule. Does not mutate it."""
    root = catalog.children.get(MALL)
    if root is None:
        return replace(catalog, children={
            **catalog.children, MALL: Rule(dict, SYNC, children=dict(MALL_EXTRA_FIELDS))})
    children = dict(root.children)
    for name, rule in MALL_EXTRA_FIELDS.items():
        if name in children and children[name] != rule:
            raise ValueError(f'Conflicting mall_data field: {name}')
        children[name] = rule
    return replace(catalog, children={
        **catalog.children, MALL: replace(root, children=children)})


def _defaults(data):
    state = data.setdefault(MALL, {})
    shops = state.get('shop_data', {})
    if 'buy_count_discount' not in state:
        state['buy_count_discount'] = dict(state.get('buy_count_week', {}))
    if 'buy_count_super_value' not in state:
        state['buy_count_super_value'] = {
            no: item['count'] for no, item in shops.get(13, {}).items() if type(no) is int}
    for name in COUNTERS_BY_TYPE.values():
        state.setdefault(name, {})
    # The TW getter adds both generations. Fold old shop entries into the
    # corresponding legacy counter once, then publish only that channel.
    for type_no, counter in COUNTERS_BY_TYPE.items():
        if type_no == 13 or type_no not in shops:
            continue
        for no, item in shops.pop(type_no).items():
            if type(no) is int:
                counts = state[counter]
                counts[no] = counts.get(no, 0) + item['count']
    for name in STAMPS:
        # A partially mirrored legacy save may have only one up-to-date stamp.
        state[name] = max(state.get(name, 0), shops.get(name, 0))
    return state


@cache
def _default_rows():
    try:
        from hjyy.services.tw_data import TwData
        rows = TwData.load().rows
    except (ImportError, OSError, ValueError):
        return None
    return {table: rows.get(table) for table in (*TYPE_TO_TABLE.values(), BIND_TABLE)}


def _rows_for(tw, type_no):
    table = TYPE_TO_TABLE[type_no]
    if tw is None:
        tables = _default_rows()
        return tables.get(table) if tables is not None else None
    rows = getattr(tw, 'rows', None)
    if rows is None:
        return None
    try:
        return rows.get(table)
    except AttributeError:
        return None


def refresh(data, tw, now):
    """Independent deadlines for the coupon bag and the legacy mall maps."""
    now = int(now)
    state = _defaults(data)
    bag = data.setdefault(BIND, {})
    if any(bag.get(key, 0) <= now for key in BIND_STAMPS):
        tables = _default_rows() if tw is None else getattr(tw, 'rows', None)
        rows = tables.get(BIND_TABLE) if tables is not None else None
        economy.refresh_limits(tw, now, bag, _BIND_KEYS, [(bag, rows)], default=economy.DAY)
    if any(state[key] <= now for key in STAMPS):
        groups = [(state[counter], _rows_for(tw, type_no))
                  for type_no, counter in COUNTERS_BY_TYPE.items() if state[counter]]
        economy.refresh_limits(tw, now, state, _MALL_KEYS, groups, default=economy.DAY)
    update_owner_fields(state)
    return state


def initialize(data, now, tw=None):
    """Idempotently add the mall counter fields and refresh expired periods."""
    return refresh(data, tw, int(now))
