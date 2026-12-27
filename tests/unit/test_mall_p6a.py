"""P6-A 商城天机阁: real TW 63.1.1.79 tables, pure buy transform and RPC handlers.

server-only draft: no TW client run yet. Every row used here comes from the
locked TW export; no table values are fabricated.
"""
from collections import Counter
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import day_play, mall
from hjyy.services.task_items import NormalItems, item_entries
from hjyy.services.item_routing import destination
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import mall as mall_sync
from hjyy.sync.gifts import MALL, ROOTS as GIFT_ROOTS
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import Flag, View
from tests.unit.test_daily_p4b import Harness, TW, at, character, count, fill, stacks

TZ = ZoneInfo('Asia/Taipei')
RPCS = RpcCatalog.load(EXPORT)
MALL_SCHEMA = mall_sync.with_mall_fields(CATALOG)

# Wednesday 2026-12-23 12:00 Asia/Taipei. Game day 2026-12-23; week starts Monday.
NOW = int(at(2026, 12, 23, 12))
DAY_EDGE = int(datetime(2026, 12, 24, 5, 0, tzinfo=TZ).timestamp())
WEEK_EDGE = int(datetime(2026, 12, 28, 5, 0, tzinfo=TZ).timestamp())
MONTH_EDGE = int(datetime(2027, 1, 1, 5, 0, tzinfo=TZ).timestamp())

TABLES = {
    0: 'mall_items_normal',
    1: 'mall_items_material',
    2: 'mall_items_discount',
    3: 'mall_items_view',
    4: 'mall_items_horse',
    5: 'mall_items_gift',
    6: 'mall_items_makeup',
    13: 'mall_items_super_value',
}
ROW_COUNTS = {0: 154, 1: 33, 2: 35, 3: 90, 4: 17, 5: 6, 6: 227, 13: 21}
CURRENCY_COUNTS = {
    'mall_items_normal': {0: 107, 2: 46, 101: 1},
    'mall_items_material': {0: 26, 2: 5, 3: 2},
    'mall_items_discount': {0: 27, 2: 6, 1: 1, 101: 1},
    'mall_items_view': {0: 77, 2: 13},
    'mall_items_horse': {0: 15, 2: 2},
    'mall_items_gift': {0: 3, 101: 3},
    'mall_items_makeup': {0: 139, 2: 87, 3: 1},
    'mall_items_super_value': {0: 17, 2000: 4},
}
COUNTER_FIELDS = {
    0: 'buy_count_normal',
    1: 'buy_count_material',
    2: 'buy_count_discount',
    3: 'buy_count_view',
    4: 'buy_count_horse',
    5: 'buy_count_gift',
    6: 'buy_count_makeup',
    13: 'buy_count_super_value',
}


def fresh(level=19, **balances):
    state = character(level=level)
    state['base']['body_type'] = TW.get('school_show', state['base']['school'])['bodytype'][0]
    state['base'].update(balances)
    mall_sync.initialize(state, NOW, tw=TW)
    return state


def try_buy(state, tw, args, now=NOW, **kwargs):
    return mall.buy(state, tw, *args, now, **kwargs)


class Contract(unittest.TestCase):
    def test_routes_are_only_mall_buy_and_rpc_shop_buy(self):
        snapshot = Registry(catalog=RPCS).current
        self.assertEqual(set(snapshot.modules['imp_mall']), {'mall_buy', 'rpc_shop_buy'})
        for name in ('mall_fetch_gift', 'mall_try_refresh'):
            self.assertIn(name, snapshot.modules['imp_gifts'])
            self.assertNotIn(name, snapshot.modules['imp_mall'])
        for name in ('mall_buy', 'rpc_shop_buy'):
            method = snapshot.by_name[name]
            self.assertEqual((method.arity, method.requires), ((3,), 'catalog'))
            evidence = RPCS.get(calculate_rpc_index(name))
            self.assertIn('C2S', evidence.directions)
            self.assertTrue(method.signatures <= set(evidence.sampled_arities))
        rpc_mall = RPCS.get(calculate_rpc_index('rpc_mall'))
        self.assertEqual(rpc_mall.directions, ('S2C',))
        decl, = rpc_mall.s2c_decls
        self.assertEqual((decl.rpc_type, decl.arg_types, decl.arg_names),
                         ('CLIENT_STUB', ('Str', 'Int', 'Dict'), ('event', 'err', 'd')))
        shop_buy = RPCS.get(calculate_rpc_index('rpc_shop_buy'))
        self.assertEqual(shop_buy.directions, ('C2S', 'S2C'))
        decl, = shop_buy.s2c_decls
        self.assertEqual(decl.arg_types, ('Int', 'Int', 'List'))
        self.assertEqual(mall_sync.TYPE_TO_TABLE, TABLES)
        self.assertEqual(mall_sync.COUNTERS_BY_TYPE, COUNTER_FIELDS)

    def test_extra_fields_match_integrated_mall_property_flags(self):
        expected = {*COUNTER_FIELDS.values(), *mall_sync.STAMPS, 'buy_count_week', 'shop_data'}
        self.assertEqual(set(mall_sync.MALL_EXTRA_FIELDS), expected)
        self.assertEqual(set(mall_sync.STAMPS),
                         {'ts_day_refresh', 'ts_week_refresh', 'ts_month_refresh'})
        flags = Flag.OWN_CLIENT | Flag.PERSISTENT
        for name, rule in mall_sync.MALL_EXTRA_FIELDS.items():
            channel = mall_sync.HIDDEN if name in mall_sync.LOCAL_FIELDS else flags
            self.assertEqual(rule.flags, channel, name)
            if name == 'shop_data':
                self.assertEqual(rule.children.keys(), set(mall_sync.STAMPS))
                continue
            if name.startswith('buy_count_'):
                self.assertEqual((rule.kind, rule.keys), (dict, (int,)), name)
                self.assertEqual((rule.item.kind, rule.item.flags), (int, channel), name)
            else:
                self.assertEqual(rule.kind, int, name)
        module = property_schema()['modules']['hexm/common/property_define/avatar/mall.py']
        props = {prop['name']: prop for cls in module['classes'] for prop in cls['properties']}
        shared = ('buy_count_normal', 'buy_count_material', 'buy_count_view',
                  'buy_count_horse', 'buy_count_gift', 'buy_count_makeup',
                  'ts_day_refresh', 'ts_week_refresh', 'ts_month_refresh')
        for name in shared:
            self.assertEqual(props[name]['flag_mask'], 10, name)
            self.assertEqual(set(props[name]['flags']), {'OWN_CLIENT', 'PERSISTENT'}, name)
        # P6-A names eight counters after the table suffix; the client class
        # only carries seven maps plus shop_data (discount uses buy_count_week).
        for name in ('buy_count_discount', 'buy_count_super_value'):
            self.assertNotIn(name, props)

    def test_composing_mall_fields_keeps_catalog_and_projections(self):
        self.assertEqual(mall_sync.with_mall_fields(MALL_SCHEMA), MALL_SCHEMA)
        root = MALL_SCHEMA.children[MALL]
        self.assertEqual(set(root.children),
                         {'ts_gift_fetch'} | set(mall_sync.MALL_EXTRA_FIELDS))
        self.assertEqual(root.children['ts_gift_fetch'],
                         GIFT_ROOTS[MALL].children['ts_gift_fetch'])
        state = fresh()
        MALL_SCHEMA.validate(state)
        owner = MALL_SCHEMA.project(state, View.OWNER)['mall_data']
        self.assertEqual(owner['ts_day_refresh'], DAY_EDGE)
        self.assertEqual(owner['ts_week_refresh'], WEEK_EDGE)
        self.assertEqual(owner['shop_data']['ts_month_refresh'], MONTH_EDGE)
        self.assertTrue(mall_sync.LOCAL_FIELDS.isdisjoint(owner))
        self.assertEqual(owner['buy_count_normal'], {})
        self.assertEqual(MALL_SCHEMA.project(state, View.STORE)['mall_data'], state[MALL])
        self.assertNotIn(MALL, MALL_SCHEMA.project(state, View.OBSERVER))

    def test_locked_tables_are_the_real_tw_63_1_1_79_export(self):
        self.assertEqual(TW.get('refresh_config', 1)['default_refresh_time'], (5, 0, 0))
        self.assertEqual(len(TW.rows['mall_stuff_types']), 23)
        self.assertEqual(len(TW.rows['mall_tab_show_table']), 4)
        self.assertNotIn('bind_diamond_item', TW.rows)
        catalog = NormalItems.load(TW)
        for type_no, table in TABLES.items():
            rows = TW.rows[table]
            self.assertEqual(len(rows), ROW_COUNTS[type_no], table)
            self.assertEqual(dict(Counter(row['currency_no'] for row in rows.values())),
                             CURRENCY_COUNTS[table], table)
            for key, row in rows.items():
                self.assertEqual(row['id'], key, table)
                self.assertEqual(mall.lookup(TW, type_no, key), row)
                if row.get('rate_price') is not None:
                    self.assertEqual(table, 'mall_items_discount')
                    self.assertLess(row['rate_price'], row['price'])
                if row.get('limit') is not None:
                    self.assertIn('limit_plus', row)
                if 'limit_period' in row:
                    self.assertIn(row['limit_period'], (0, 1, 2, 10))
                real, _ = day_play.split_bound(row['stuff_no'], TW)
                stuff = TW.get('stuff_items', real)
                # Some horse/collectible rows omit wraplimit (unlimited stack).
                if 'wraplimit' in stuff:
                    self.assertGreater(stuff['wraplimit'], 0)
                self.assertNotIn('cycle_max_num', stuff)
                size, _ = catalog.limits(real)
                self.assertGreater(size, 0)
        self.assertEqual({row.get('limit_period') for row in TW.rows['mall_items_discount'].values()},
                         {1})
        for table in ('mall_items_view', 'mall_items_horse', 'mall_items_gift'):
            self.assertEqual({row.get('limit_period', 0) for row in TW.rows[table].values()}, {0})
        self.assertEqual(len([row for row in TW.rows['mall_items_super_value'].values()
                              if row.get('limit_period') == 10]), 9)
        free = sorted(key for key, row in TW.rows['mall_items_gift'].items()
                      if row.get('can_be_free'))
        self.assertEqual(free, [1, 2, 3])
        for key in free:
            row = TW.rows['mall_items_gift'][key]
            self.assertEqual((row['price'], row['limit'], row['limit_plus']), (0, 0, 0))
            self.assertEqual(mall.limit_of(row), (None, None))
        self.assertEqual(mall.limit_of(TW.get('mall_items_normal', 241)), (10, 0))
        self.assertEqual(mall.unit_price(TW.get('mall_items_discount', 1)), 60)
        self.assertEqual(mall.unit_price(TW.get('mall_items_normal', 3)), 100)


class Store(unittest.TestCase):
    def test_all_eight_tables_lookup_and_purchase(self):
        state = fresh(level=40, diamond=2000000, silver=1000000, gold=500000)
        for type_no, item_no, cost, stuff, counter_name in (
                (0, 3, 100, 501001, 'buy_count_normal'),
                (1, 1, 100, 311001, 'buy_count_material'),
                (2, 1, 60, 501003, 'buy_count_discount'),
                (3, 104, 1314, 205240, 'buy_count_view'),
                (4, 1, 1540, 206008, 'buy_count_horse'),
                (6, 1, 480, 399106, 'buy_count_makeup')):
            row = TW.get(TABLES[type_no], item_no)
            self.assertEqual(mall.unit_price(row), cost)
            self.assertEqual(mall.lookup(TW, type_no, item_no), row)
            before_diamond = state['base']['diamond']
            root = destination(TW, stuff)
            before_stuff = sum(v['wrap_count'] for _, v in item_entries(state.get(root, {}))
                               if v['No'] == stuff)
            code, payload = try_buy(state, TW, (type_no, item_no, 1))
            self.assertEqual((code, payload),
                             (0, {'type_no': type_no, 'No': item_no, 'count': 1}))
            self.assertEqual(state['base']['diamond'], before_diamond - cost)
            self.assertEqual(sum(v['wrap_count'] for _, v in item_entries(state[root])
                                 if v['No'] == stuff), before_stuff + 1)
            self.assertEqual(state[MALL][counter_name][item_no], 1)
        # View row 104 is a bound copy through the 10_000_000 offset encoding.
        state = fresh(level=40, diamond=1314)
        self.assertEqual(try_buy(state, TW, (3, 104, 1))[0], 0)
        self.assertEqual(stacks(state, 205240), [(1, 1)])
        # Gift table: row 4 is paid but uses token 101; row 1 is a free gift.
        self.assertEqual(mall.lookup(TW, 5, 4)['id'], 4)
        self.assertEqual(try_buy(state, TW, (5, 4, 1))[0], mall.FORBIDDEN)
        state = fresh(level=40, free_diamond=100)
        self.assertEqual(try_buy(state, TW, (13, 7, 1)),
                         (0, {'type_no': 13, 'No': 7, 'count': 1}))
        self.assertEqual(state['base']['free_diamond'], 75)
        self.assertEqual(count(state, 3118022), 1)
        self.assertEqual(state[MALL]['buy_count_super_value'][7], 1)

    def test_black_coin_and_other_wallets_only_charge_the_mapped_field(self):
        for kind, no, field, lack in ((2, 44, 'black_coin', 24), (0, 2, 'silver', 23),
                                       (1, 18, 'gold', 22), (13, 7, 'free_diamond', 112056)):
            state = fresh(level=40, diamond=100000)
            row = TW.get(TABLES[kind], no)
            cost = mall.unit_price(row)
            state['base'][field] = cost - 1
            before = deepcopy(state)
            self.assertEqual(try_buy(state, TW, (kind, no, 1)), (lack, {}))
            self.assertEqual(state, before)
            state['base'][field] = cost
            self.assertEqual(try_buy(state, TW, (kind, no, 1))[0], 0)
            self.assertEqual(state['base'][field], 0)
            self.assertEqual(state['base']['diamond'], 100000)

    def test_two_generations_of_limits_are_counted_once(self):
        state = fresh(level=40, black_coin=900, free_diamond=100)
        data = state[MALL]
        del data['buy_count_discount'], data['buy_count_super_value']
        data['buy_count_week'] = {1: 1}
        data['shop_data'].update({2: {1: {'count': 2}}, 13: {7: {'count': 1}}})
        for _ in range(2):
            mall_sync.initialize(state, NOW, TW)
        self.assertEqual(try_buy(state, TW, (2, 1, 1)), (mall.BUY_LIMIT, {}))
        self.assertEqual(try_buy(state, TW, (2, 44, 1))[0], 0)
        self.assertEqual(try_buy(state, TW, (13, 7, 1))[0], 0)
        owner = MALL_SCHEMA.project(state, View.OWNER)[MALL]
        self.assertEqual(owner['buy_count_week'], {1: 3, 44: 1})
        self.assertNotIn(2, owner['shop_data'])
        self.assertEqual(owner['shop_data'][13][7]['count'], 2)
        mall_sync.initialize(state, WEEK_EDGE, TW)
        self.assertEqual(state[MALL]['buy_count_week'], {})
        # Row 7 has no limit_period, so its daily count expires before Monday.
        self.assertNotIn(13, state[MALL]['shop_data'])

    def test_rate_price_wins_over_price(self):
        state = fresh(diamond=60)
        code, payload = try_buy(state, TW, (2, 1, 1))
        self.assertEqual((code, payload), (0, {'type_no': 2, 'No': 1, 'count': 1}))
        self.assertEqual(state['base']['diamond'], 0)
        self.assertEqual(count(state, 501003), 1)
        state = fresh(diamond=59)
        before = deepcopy(state)
        gaps = []
        code, payload = try_buy(state, TW, (2, 1, 1), gaps=gaps)
        self.assertEqual((code, payload), (mall.LACK[0], {}))
        self.assertEqual(gaps, [])
        self.assertEqual(state, before)

    def test_currency_zero_spends_bound_diamonds_first(self):
        state = fresh(free_diamond=60, diamond=50)
        self.assertEqual(try_buy(state, TW, (0, 3, 1))[0], 0)
        self.assertEqual((state['base']['free_diamond'], state['base']['diamond']), (0, 10))
        state = fresh(free_diamond=60, diamond=39)
        before = deepcopy(state)
        code, payload = try_buy(state, TW, (0, 3, 1))
        self.assertEqual((code, payload), (mall.LACK[0], {}))
        self.assertEqual(state, before)

    def test_insufficient_balance_codes(self):
        cases = (
            (fresh(silver=999), (0, 2, 1), 23),
            (fresh(gold=199999), (1, 18, 1), 22),
            (fresh(diamond=0, free_diamond=99), (0, 3, 1), 21),
            (fresh(level=40, free_diamond=24, diamond=100000), (13, 7, 1), 112056),
        )
        for state, args, expected in cases:
            before = deepcopy(state)
            gaps = []
            code, payload = try_buy(state, TW, args, gaps=gaps)
            self.assertEqual((code, payload), (expected, {}), args)
            self.assertEqual(gaps, [])
            self.assertEqual(state, before, args)

    def test_daily_limit_uses_limit_plus_and_clears_at_taipei_5am(self):
        state = fresh(silver=60000)
        row = TW.get('mall_items_normal', 241)
        self.assertEqual((row['limit'], row['limit_plus'], row.get('limit_period')), (99999, 10, None))
        self.assertEqual(mall.limit_of(row), (10, 0))
        self.assertEqual(try_buy(state, TW, (0, 241, 10))[0], 0)
        self.assertEqual(state['base']['silver'], 10000)
        self.assertEqual(state[MALL]['buy_count_normal'][241], 10)
        before = deepcopy(state)
        code, payload = try_buy(state, TW, (0, 241, 1))
        self.assertEqual((code, payload), (mall.BUY_LIMIT, {}))
        self.assertEqual(state, before)
        self.assertEqual(try_buy(state, TW, (0, 241, 1), at(2026, 12, 24, 4, 59))[0],
                         mall.BUY_LIMIT)
        self.assertEqual(try_buy(state, TW, (0, 241, 1), at(2026, 12, 24, 5, 1))[0], 0)
        self.assertEqual(state[MALL]['buy_count_normal'][241], 1)
        self.assertEqual(state['base']['silver'], 5000)
        self.assertEqual(state[MALL]['ts_day_refresh'], int(at(2026, 12, 25, 5)))

    def test_weekly_limit_clears_on_monday_5am(self):
        state = fresh(diamond=1000)
        row = TW.get('mall_items_discount', 1)
        self.assertEqual((row['rate_price'], row['limit_plus'], row['limit_period']), (60, 3, 1))
        self.assertEqual(mall.limit_of(row), (3, 1))
        self.assertEqual(try_buy(state, TW, (2, 1, 3))[0], 0)
        self.assertEqual(state[MALL]['buy_count_discount'], {1: 3})
        self.assertEqual(state['base']['diamond'], 820)
        self.assertEqual(count(state, 501003), 3)
        self.assertEqual(try_buy(state, TW, (2, 1, 1), at(2026, 12, 24, 5, 1))[0],
                         mall.BUY_LIMIT)
        self.assertEqual(try_buy(state, TW, (2, 1, 1), at(2026, 12, 28, 4, 59))[0],
                         mall.BUY_LIMIT)
        self.assertEqual(state[MALL]['buy_count_discount'], {1: 3})
        self.assertEqual(try_buy(state, TW, (2, 1, 1), at(2026, 12, 28, 5, 1))[0], 0)
        self.assertEqual(state[MALL]['buy_count_discount'], {1: 1})
        self.assertEqual(count(state, 501003), 4)
        self.assertEqual(state['base']['diamond'], 760)
        self.assertEqual(state[MALL]['ts_week_refresh'], int(at(2027, 1, 4, 5)))

    def test_monthly_and_permanent_limits_share_one_table_counter(self):
        state = fresh(level=40, diamond=100000)
        self.assertEqual(mall.limit_of(TW.get('mall_items_normal', 217)), (1, 10))
        self.assertEqual(mall.limit_of(TW.get('mall_items_normal', 245)), (1, 2))
        self.assertEqual(mall.limit_of(TW.get('mall_items_normal', 235)), (1, 0))
        for item_no in (217, 245, 235):
            self.assertEqual(try_buy(state, TW, (0, item_no, 1))[0], 0)
        self.assertEqual(state[MALL]['buy_count_normal'], {217: 1, 245: 1, 235: 1})
        self.assertEqual(try_buy(state, TW, (0, 235, 1), at(2026, 12, 24, 5, 1))[0], 0)
        self.assertEqual(state[MALL]['buy_count_normal'], {217: 1, 245: 1, 235: 1})
        self.assertEqual(try_buy(state, TW, (0, 245, 1), at(2026, 12, 28, 5, 1))[0],
                         mall.BUY_LIMIT)
        self.assertEqual(try_buy(state, TW, (0, 245, 1), at(2027, 1, 1, 5, 1))[0], 0)
        self.assertEqual(state[MALL]['buy_count_normal'], {217: 1, 245: 1})
        for when in (at(2026, 12, 24, 5, 1), at(2027, 1, 1, 5, 1), at(2027, 6, 1, 12)):
            before = deepcopy(state)
            code, payload = try_buy(state, TW, (0, 217, 1), when)
            self.assertEqual((code, payload), (mall.BUY_LIMIT, {}))
            self.assertEqual(state, before)
        self.assertEqual(count(state, 506668), 1)
        self.assertEqual(count(state, 509188), 2)

    def test_initialize_refreshes_each_period_and_never_all_time(self):
        state = fresh(level=40)
        data = state[MALL]
        self.assertEqual((data['ts_day_refresh'], data['ts_week_refresh'],
                          data['ts_month_refresh']), (DAY_EDGE, WEEK_EDGE, MONTH_EDGE))
        data['buy_count_normal'] = {235: 1, 254: 1, 245: 1, 217: 1}
        mall_sync.initialize(state, int(at(2026, 12, 24, 5, 1)), tw=TW)
        self.assertEqual(data['buy_count_normal'], {254: 1, 245: 1, 217: 1})
        self.assertEqual(data['ts_day_refresh'], int(at(2026, 12, 25, 5)))
        self.assertEqual(data['ts_week_refresh'], WEEK_EDGE)
        self.assertEqual(data['ts_month_refresh'], MONTH_EDGE)
        # Two-argument form (no tw) consults the locked TW export rows.
        mall_sync.initialize(state, int(at(2026, 12, 28, 5, 1)))
        self.assertEqual(data['buy_count_normal'], {245: 1, 217: 1})
        self.assertEqual(data['ts_week_refresh'], int(at(2027, 1, 4, 5)))
        mall_sync.initialize(state, int(at(2027, 1, 1, 5, 1)), tw=TW)
        self.assertEqual(data['buy_count_normal'], {217: 1})
        mall_sync.initialize(state, int(at(2027, 6, 1, 12)), tw=TW)
        self.assertEqual(data['buy_count_normal'], {217: 1})
        snapshot = deepcopy(data)
        mall_sync.initialize(state, int(at(2027, 6, 1, 12)), tw=TW)
        self.assertEqual(data, snapshot)

    def test_missing_tables_do_not_partially_reset_or_reopen_limits(self):
        state = fresh(level=40, diamond=1000)
        state[MALL]['buy_count_normal'] = {235: 1, 217: 1}
        state[MALL]['buy_count_discount'] = {1: 3}
        mall_sync.update_owner_fields(state[MALL])
        incomplete = TwData(rows={key: rows for key, rows in TW.rows.items()
                                  if key != 'mall_items_discount'})
        mall_sync.initialize(state, WEEK_EDGE, incomplete)
        self.assertEqual(state[MALL]['buy_count_normal'], {235: 1, 217: 1})
        self.assertEqual(state[MALL]['ts_day_refresh'], DAY_EDGE)
        before = deepcopy(state)
        gaps = []
        self.assertEqual(try_buy(state, incomplete, (0, 235, 1), WEEK_EDGE,
                                 gaps=gaps), (mall.FORBIDDEN, {}))
        self.assertEqual(gaps, ['incomplete_limit_tables'])
        self.assertEqual(state, before)
        mall_sync.initialize(state, WEEK_EDGE, TW)
        self.assertEqual(state[MALL]['buy_count_normal'], {217: 1})
        self.assertEqual(state[MALL]['buy_count_week'], {})
        # Removing a row from an otherwise available table is not proof that
        # its stored purchase was daily. Keep the actual permanent count.
        state[MALL]['ts_day_refresh'] = 0
        delisted = TwData(rows={**TW.rows, 'mall_items_normal': {
            key: row for key, row in TW.rows['mall_items_normal'].items() if key != 217}})
        mall_sync.initialize(state, WEEK_EDGE, delisted)
        self.assertEqual(state[MALL]['buy_count_normal'], {217: 1})

    def test_initialize_defaults_idempotent_and_preserves_existing(self):
        state = character(level=19)
        mall_sync.initialize(state, int(at(2026, 12, 24, 4, 59)), tw=TW)
        expected = {name: {} for name in COUNTER_FIELDS.values()}
        expected.update(ts_day_refresh=DAY_EDGE, ts_week_refresh=WEEK_EDGE,
                        ts_month_refresh=MONTH_EDGE)
        expected['shop_data'] = {key: expected[key] for key in mall_sync.STAMPS}
        expected['buy_count_week'] = {}
        self.assertEqual(state[MALL], expected)
        state = character(level=19)
        state[MALL] = {'ts_gift_fetch': {1: 123}}
        mall_sync.initialize(state, NOW)
        self.assertEqual(state[MALL]['ts_gift_fetch'], {1: 123})
        self.assertEqual(set(state[MALL]), {'ts_gift_fetch', *mall_sync.MALL_EXTRA_FIELDS})
        self.assertEqual(state[MALL]['ts_day_refresh'], DAY_EDGE)
        state[MALL]['buy_count_normal'] = {3: 2}
        snapshot = deepcopy(state[MALL])
        mall_sync.initialize(state, NOW)
        self.assertEqual(state[MALL], snapshot)

    def test_level_gate(self):
        state = fresh(level=39, free_diamond=100, diamond=1000)
        before = deepcopy(state)
        code, payload = try_buy(state, TW, (13, 7, 1))
        self.assertEqual((code, payload), (mall.LACK_LEVEL, {}))
        self.assertEqual(state, before)
        state = fresh(level=40, free_diamond=100)
        self.assertEqual(try_buy(state, TW, (13, 7, 1))[0], 0)
        self.assertEqual(state['base']['free_diamond'], 75)
        self.assertEqual(count(state, 3118022), 1)
        state = fresh(level=39, diamond=1000)
        self.assertEqual(try_buy(state, TW, (0, 235, 1))[0], mall.LACK_LEVEL)
        self.assertEqual(state['base']['diamond'], 1000)
        state['base']['level'] = 40
        self.assertEqual(try_buy(state, TW, (0, 235, 1))[0], 0)
        self.assertEqual(state['base']['diamond'], 800)
        self.assertEqual(count(state, 357038), 1)

    def test_bag_full_rolls_back_atomically(self):
        state = fresh(level=40, diamond=10000, silver=10000, free_diamond=1000)
        fill(state)
        for args in ((0, 3, 1), (2, 1, 1), (0, 46, 1), (0, 235, 1)):
            before = deepcopy(state)
            gaps = []
            code, payload = try_buy(state, TW, args, gaps=gaps)
            self.assertEqual((code, payload), (mall.BAG_FULL, {}), args)
            self.assertEqual(gaps, [])
            self.assertEqual(state, before, args)
        self.assertEqual(state[MALL]['buy_count_normal'], {})
        self.assertEqual(state[MALL]['buy_count_discount'], {})

    def test_unsupported_currencies_and_free_gifts_never_grant(self):
        state = fresh(level=40, diamond=100000, silver=1000000, gold=500000, free_diamond=1000)
        before = deepcopy(state)
        for type_no, item_no, reason in (
                (2, 2, 'unsupported_currency_101'),
                (5, 4, 'unsupported_currency_101'),
                (0, 1, 'unsupported_currency_101')):
            gaps = []
            code, payload = try_buy(state, TW, (type_no, item_no, 1), gaps=gaps)
            self.assertEqual((code, payload), (mall.FORBIDDEN, {}))
            self.assertEqual(gaps, [reason])
            self.assertEqual(state, before)
        for key in (1, 2, 3):
            gaps = []
            code, payload = try_buy(state, TW, (5, key, 1), gaps=gaps)
            self.assertEqual((code, payload), (mall.FORBIDDEN, {}))
            self.assertEqual(gaps, ['free_gift_not_buyable'])
            self.assertEqual(state, before)
        for stuff in (503034, 508414, 500048, 301002, 500044, 500045, 500046):
            self.assertEqual(count(state, stuff), 0)

    def test_invalid_arguments_unknown_table_and_missing_data(self):
        state = fresh(level=40, diamond=1000)
        before = deepcopy(state)
        for args in (('0', 3, 1), (0.0, 3, 1), (True, 3, 1), (-1, 3, 1), (2**31, 3, 1),
                     (0, '3', 1), (0, 0, 1), (0, -1, 1), (0, True, 1), (0, 2**31, 1),
                     (0, 3, 0), (0, 3, -1), (0, 3, 1000), (0, 3, True), (0, 3, 1.0),
                     (0, 3, '1'), (0, 3, 10**18)):
            gaps = []
            code, payload = try_buy(state, TW, args, gaps=gaps)
            self.assertEqual((code, payload), (mall.INVALID, {}), args)
            self.assertEqual(gaps, ['invalid_argument'], args)
            self.assertEqual(state, before, args)
        for type_no in (7, 10, 11, 12, 14, 99):
            gaps = []
            code, payload = try_buy(state, TW, (type_no, 1, 1), gaps=gaps)
            self.assertEqual((code, payload), (mall.FORBIDDEN, {}))
            self.assertEqual(gaps, [f'unsupported_mall_type_{type_no}'])
            self.assertEqual(state, before)
        gaps = []
        code, payload = try_buy(state, TW, (0, 999999, 1), gaps=gaps)
        self.assertEqual((code, payload), (mall.MALL_NO, {}))
        self.assertEqual(gaps, [])
        self.assertEqual(state, before)
        gaps = []
        code, payload = try_buy(state, TwData(rows={}), (0, 3, 1), gaps=gaps)
        self.assertEqual((code, payload), (mall.FORBIDDEN, {}))
        self.assertEqual(gaps, ['missing_mall_items_normal'])
        self.assertEqual(state, before)

    def test_bound_item_needs_bound_schema_and_grants_bound_copy(self):
        state = fresh(diamond=1000)
        self.assertEqual(try_buy(state, TW, (0, 46, 1))[0], 0)
        self.assertEqual(stacks(state, 360005), [(1, 1)])
        self.assertEqual(state['base']['diamond'], 940)
        self.assertEqual(state[MALL]['buy_count_normal'][46], 1)
        state = fresh(diamond=1000)
        before = deepcopy(state)
        gaps = []
        code, payload = try_buy(state, TW, (0, 46, 1), bound=False, gaps=gaps)
        self.assertEqual((code, payload), (mall.FORBIDDEN, {}))
        self.assertEqual(gaps, ['bound_item_without_bind_field'])
        self.assertEqual(state, before)


class Handlers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'mall.db'

    def start(self, level=19, full=False, **balances):
        state = character(level=level)
        state['base'].update(balances)
        mall_sync.initialize(state, NOW, tw=TW)
        if full:
            fill(state)
        game = Harness(self.path, schema=MALL_SCHEMA, state=state)
        self.addCleanup(lambda: game.db.__exit__())
        return game

    async def call(self, game, name, *args, elapsed=0):
        with patch('time.time', return_value=NOW + elapsed):
            return await game.call(name, *args)

    async def test_buy_reply_dict_persists_and_survives_relog(self):
        game = self.start(diamond=1000)
        result = await self.call(game, 'mall_buy', 0, 3, 1)
        self.assertEqual(result,
                         [('rpc_mall', [b'buy', 0, {'type_no': 0, 'No': 3, 'count': 1}])])
        self.assertIsInstance(result[0][1][2], dict)
        state = game.state()
        self.assertEqual(state['base']['diamond'], 900)
        self.assertEqual(count(state, 501001), 1)
        self.assertEqual(state['mall_data']['buy_count_normal'], {3: 1})
        self.assertEqual(state['mall_data']['ts_day_refresh'], DAY_EDGE)
        self.assertEqual(state['mall_data']['ts_week_refresh'], WEEK_EDGE)
        self.assertEqual(state['mall_data']['ts_month_refresh'], MONTH_EDGE)
        props = game.player.actor.properties
        self.assertNotIn(MALL, props.snapshot(View.OBSERVER))
        self.assertIn('buy_count_normal', props.snapshot(View.OWNER)['mall_data'])
        persisted = deepcopy(state)
        game.relog()
        after = game.state()
        for root in ('base', 'normal_stuffs_data', 'mall_data'):
            self.assertEqual(after[root], persisted[root])
        self.assertEqual(game.gaps, [])
        result = await self.call(game, 'mall_buy', 0, 3, 2)
        self.assertEqual(result,
                         [('rpc_mall', [b'buy', 0, {'type_no': 0, 'No': 3, 'count': 2}])])
        state = game.state()
        self.assertEqual(state['base']['diamond'], 700)
        self.assertEqual(count(state, 501001), 3)
        self.assertEqual(state['mall_data']['buy_count_normal'], {3: 3})

    async def test_rate_price_and_weekly_limit_through_handler(self):
        game = self.start(diamond=60)
        result = await self.call(game, 'mall_buy', 2, 1, 1)
        self.assertEqual(result,
                         [('rpc_mall', [b'buy', 0, {'type_no': 2, 'No': 1, 'count': 1}])])
        state = game.state()
        self.assertEqual(state['base']['diamond'], 0)
        self.assertEqual(count(state, 501003), 1)
        self.assertEqual(state['mall_data']['buy_count_discount'], {1: 1})
        await game.server_event('topup', lambda s: s['base'].update(diamond=1000))
        result = await self.call(game, 'mall_buy', 2, 1, 2)
        self.assertEqual(result,
                         [('rpc_mall', [b'buy', 0, {'type_no': 2, 'No': 1, 'count': 2}])])
        state = game.state()
        self.assertEqual(state['mall_data']['buy_count_discount'], {1: 3})
        self.assertEqual(state['base']['diamond'], 880)
        before = deepcopy(state)
        result = await self.call(game, 'mall_buy', 2, 1, 1)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.BUY_LIMIT, {}])])
        self.assertEqual(game.state(), before)
        self.assertEqual(game.gaps, [])
        result = await self.call(game, 'mall_buy', 2, 1, 1,
                                 elapsed=int(at(2026, 12, 24, 5, 1)) - NOW)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.BUY_LIMIT, {}])])
        result = await self.call(game, 'mall_buy', 2, 1, 1,
                                 elapsed=int(at(2026, 12, 28, 5, 1)) - NOW)
        self.assertEqual(result,
                         [('rpc_mall', [b'buy', 0, {'type_no': 2, 'No': 1, 'count': 1}])])
        state = game.state()
        self.assertEqual(state['mall_data']['buy_count_discount'], {1: 1})
        self.assertEqual(state['mall_data']['ts_week_refresh'], int(at(2027, 1, 4, 5)))
        self.assertEqual(state['mall_data']['ts_day_refresh'], int(at(2026, 12, 29, 5)))
        self.assertEqual(state['base']['diamond'], 820)
        self.assertEqual(count(state, 501003), 4)

    async def test_permanent_limit_stays_while_monthly_row_resets(self):
        game = self.start(level=40, diamond=100000)
        self.assertEqual((await self.call(game, 'mall_buy', 0, 217, 1))[0][1][:2], [b'buy', 0])
        self.assertEqual((await self.call(game, 'mall_buy', 0, 245, 1))[0][1][:2], [b'buy', 0])
        state = game.state()
        self.assertEqual(state['mall_data']['buy_count_normal'], {217: 1, 245: 1})
        self.assertEqual(state['base']['diamond'], 88920)
        game.relog()
        self.assertEqual(game.state()['mall_data']['buy_count_normal'], {217: 1, 245: 1})
        elapsed = int(at(2027, 1, 1, 5, 1)) - NOW
        result = await self.call(game, 'mall_buy', 0, 245, 1, elapsed=elapsed)
        self.assertEqual(result,
                         [('rpc_mall', [b'buy', 0, {'type_no': 0, 'No': 245, 'count': 1}])])
        result = await self.call(game, 'mall_buy', 0, 217, 1, elapsed=elapsed)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.BUY_LIMIT, {}])])
        state = game.state()
        self.assertEqual(state['mall_data']['buy_count_normal'], {217: 1, 245: 1})
        self.assertEqual(state['base']['diamond'], 83040)
        self.assertEqual(count(state, 506668), 1)
        self.assertEqual(count(state, 509188), 2)

    async def test_full_bag_handler_rolls_back_and_retries_after_clear(self):
        game = self.start(level=40, full=True, diamond=10000, silver=10000)
        before = deepcopy(game.state())
        for args in ((0, 3, 1), (0, 46, 1)):
            result = await self.call(game, 'mall_buy', *args)
            self.assertEqual(result, [('rpc_mall', [b'buy', mall.BAG_FULL, {}])])
            self.assertEqual(game.state(), before)
            self.assertEqual(game.gaps, [])

        result = await self.call(game, 'mall_buy', 2, 1, 1, elapsed=WEEK_EDGE - NOW)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.BAG_FULL, {}])])
        self.assertEqual(game.state(), before)

        def empty(state):
            state['normal_stuffs_data'] = {'capacity': 40}

        await game.server_event('empty', empty)
        game.relog()
        result = await self.call(game, 'mall_buy', 0, 3, 1)
        self.assertEqual(result,
                         [('rpc_mall', [b'buy', 0, {'type_no': 0, 'No': 3, 'count': 1}])])
        state = game.state()
        self.assertEqual(count(state, 501001), 1)
        self.assertEqual(state['base']['diamond'], 9900)
        self.assertEqual(state['mall_data']['buy_count_normal'], {3: 1})

    async def test_errors_and_gaps_keep_reply_dict_and_state(self):
        game = self.start(level=40, diamond=1000)
        before = deepcopy(game.state())
        result = await self.call(game, 'mall_buy', 0, 999999, 1)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.MALL_NO, {}])])
        self.assertEqual(game.gaps, [])
        result = await self.call(game, 'mall_buy', 0, 3, -1)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.INVALID, {}])])
        self.assertEqual(game.gaps[-1], ('mall_buy', 'invalid_argument'))
        result = await self.call(game, 'mall_buy', 0, 1, 1)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.FORBIDDEN, {}])])
        self.assertEqual(game.gaps[-1], ('mall_buy', 'unsupported_currency_101'))
        result = await self.call(game, 'mall_buy', 0, 3)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.INVALID, {}])])
        self.assertEqual(game.gaps[-1], ('mall_buy', 'invalid_argument'))
        result = await self.call(game, 'mall_buy', 5, 1, 1)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.FORBIDDEN, {}])])
        self.assertEqual(game.gaps[-1], ('mall_buy', 'free_gift_not_buyable'))
        self.assertEqual(game.state(), before)
        game.tw = TwData(rows={})
        result = await self.call(game, 'mall_buy', 0, 3, 1)
        self.assertEqual(result, [('rpc_mall', [b'buy', mall.FORBIDDEN, {}])])
        self.assertEqual(game.gaps[-1], ('mall_buy', 'missing_mall_items_normal'))
        self.assertEqual(game.state(), before)

    async def test_shop_buy_refuses_without_grant_and_validates_args(self):
        game = self.start(diamond=1000)
        before = deepcopy(game.state())
        result = await game.call('rpc_shop_buy', 15, 1, 1)
        self.assertEqual(result, [('rpc_shop_buy', [mall.FORBIDDEN, 15, []])])
        self.assertEqual(game.gaps[-1], ('rpc_shop_buy', 'bind_diamond_item_not_locked'))
        result = await game.call('rpc_shop_buy', 10, 7, 1)
        self.assertEqual(result, [('rpc_shop_buy', [mall.FORBIDDEN, 10, []])])
        self.assertEqual(game.gaps[-1], ('rpc_shop_buy', 'bind_diamond_item_not_locked'))
        # This wire codec serializes bool as Int(1); direct buy type checks
        # are covered separately, while these values survive the round trip.
        for bad in (0, -1, 1000):
            self.assertEqual(await game.call('rpc_shop_buy', 15, 1, bad),
                             [('rpc_shop_buy', [mall.INVALID, 15, []])])
        result = await game.call('rpc_shop_buy', '15', 1, 1)
        self.assertEqual(result, [('rpc_shop_buy', [mall.INVALID, 0, []])])
        self.assertEqual(game.gaps[-1], ('rpc_shop_buy', 'invalid_argument'))
        result = await game.call('rpc_shop_buy', 15, 1)
        self.assertEqual(result, [('rpc_shop_buy', [mall.INVALID, 15, []])])
        self.assertEqual(game.gaps[-1], ('rpc_shop_buy', 'invalid_argument'))
        self.assertEqual(game.state(), before)

    async def test_pending_player_is_gated_without_reply(self):
        game = self.start(diamond=1000)
        before = deepcopy(game.state())
        game.player.pending = True
        self.assertEqual(await self.call(game, 'mall_buy', 0, 3, 1), [])
        self.assertEqual(await game.call('rpc_shop_buy', 15, 1, 1), [])
        self.assertEqual(game.state(), before)
        self.assertEqual(game.gaps, [])
        game.player.pending = False
        result = await self.call(game, 'mall_buy', 0, 3, 1)
        self.assertEqual(result[0][1][:2], [b'buy', 0])


if __name__ == '__main__':
    unittest.main()
