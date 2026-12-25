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
- initialize(data, now, tw=None) is idempotent. Without tw the exported TW
  tables are consulted once (cached) when a row-level period decision is
  needed; if the export is unavailable the stale stamp is kept so a later
  tw-aware call still clears the expired entries.
"""
from dataclasses import replace
from datetime import datetime, timedelta
from functools import cache
from zoneinfo import ZoneInfo

from hjyy.sync.gifts import MALL
from hjyy.sync.schema import Flag, Rule

TZ = ZoneInfo('Asia/Taipei')
REFRESH_DEFAULT = (5, 0, 0)

SYNC = Flag.OWN_CLIENT | Flag.PERSISTENT  # flag_mask 10
NUMBER = Rule(int, SYNC)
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
PERIODS = (
    (0, 'day', 'ts_day_refresh'),
    (1, 'week', 'ts_week_refresh'),
    (2, 'month', 'ts_month_refresh'),
)
ALL_TIME = 10

MALL_EXTRA_FIELDS = {
    **{name: COUNTS for name in COUNTERS_BY_TYPE.values()},
    **{name: NUMBER for name in STAMPS},
}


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
    for name in COUNTERS_BY_TYPE.values():
        state.setdefault(name, {})
    for name in STAMPS:
        state.setdefault(name, 0)
    return state


@cache
def _default_rows():
    try:
        from hjyy.services.tw_data import TwData
        rows = TwData.load().rows
    except (ImportError, OSError, ValueError):
        return None
    return {table: rows.get(table) for table in set(TYPE_TO_TABLE.values())}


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


def _clock(tw):
    if tw is not None:
        rows = getattr(tw, 'rows', None)
        cfg = rows.get('refresh_config') if rows is not None else None
        row = cfg.get(1) if cfg is not None else None
        value = row.get('default_refresh_time') if row is not None else None
        if (type(value) is tuple and len(value) == 3
                and all(type(part) is int for part in value)):
            return value
    return REFRESH_DEFAULT


def _boundaries(tw, now):
    hours, minutes, seconds = _clock(tw)
    offset = timedelta(hours=hours, minutes=minutes, seconds=seconds)
    day = (datetime.fromtimestamp(now, TZ) - offset).date()

    def stamp(day_value):
        midnight = datetime(day_value.year, day_value.month, day_value.day, tzinfo=TZ)
        return int((midnight + offset).timestamp())

    next_month = (day.replace(day=1) + timedelta(days=32)).replace(day=1)
    return {
        'ts_day_refresh': stamp(day + timedelta(days=1)),
        'ts_week_refresh': stamp(day + timedelta(days=8 - day.isoweekday())),
        'ts_month_refresh': stamp(next_month),
    }


def refresh(data, tw, now):
    """Clear only rows whose limit_period matches the expired boundary."""
    now = int(now)
    state = _defaults(data)
    bounds = _boundaries(tw, now)
    for period, name, key in PERIODS:
        if state[key] > now:
            continue
        deferred = False
        for type_no, counter_name in COUNTERS_BY_TYPE.items():
            counters = state[counter_name]
            if not counters:
                continue
            rows = _rows_for(tw, type_no)
            if rows is None:
                deferred = True
                continue
            for item_no in list(counters):
                row = rows.get(item_no)
                row_period = row.get('limit_period', 0) if row is not None else 0
                if row_period == period:
                    del counters[item_no]
        if not deferred:
            state[key] = bounds[key]
    return state


def initialize(data, now, tw=None):
    """Idempotently add the mall counter fields and refresh expired periods."""
    return refresh(data, tw, int(now))
