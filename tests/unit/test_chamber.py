from copy import deepcopy
from datetime import datetime
import unittest

from hjyy.services import chamber, shop, stacks
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View


class Chamber(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.bag = NormalItems.load(cls.tw)
        refresh = cls.tw.get('refresh_config', 1)['default_refresh_time']
        cls.boundary = int(datetime(2026, 12, 22, *refresh, tzinfo=shop.TW).timestamp())

    def setUp(self):
        self.now = self.boundary - 1
        self.state = dict(base=dict(gold=10**8))
        self.bag.initialize(self.state)
        chamber.refresh_chamber(self.state, self.tw, self.now)

    def run_event(self, event, *args):
        return chamber.handle(self.state, self.bag, event, args, self.now)

    def reject(self, code, event, *args):
        before = deepcopy(self.state)
        self.assertEqual(self.run_event(event, *args)[0], code)
        self.assertEqual(self.state, before)

    def test_quotes_and_container_gate(self):
        before = deepcopy(self.state)
        err, group = self.run_event('find_by_type', 10100)
        self.assertEqual((err, len(group['items'])), (0, 81))
        self.assertEqual(group['items'][303001], dict(price=60000, price_list=[60000], rate=0))
        quoted = {}
        for group_no, row in self.tw.rows['chamber_type_items'].items():
            err, group = self.run_event('find_by_type', group_no)
            self.assertEqual(err, 0)
            self.assertEqual(set(group['items']), set(row['items_no']))
            quoted.update(group['items'])
        self.assertEqual(quoted.keys(), self.tw.rows['chamber_items'].keys())
        for no, quote in quoted.items():
            row = self.tw.get('chamber_items', no)
            self.assertEqual(quote['price'], row['price'])
            self.assertEqual(self.run_event('find_by_no', no), (0, dict(No=no, server_level=1, **quote)))
            route = self.tw.get('stuff_item_no_to_type', no)['stuff_type']
            if route != stacks.ORDINARY or row['type_id'] == 10700:
                self.reject(chamber.MISSING, 'buy', no, 1, row['price'])
                self.reject(chamber.MISSING, 'sell', no, 1, row['price'])
        self.reject(chamber.MISSING, 'find_by_no', 1)
        self.reject(chamber.MISSING, 'find_by_type', 1)
        self.assertEqual(self.state, before)

    def test_visible_ordinary_goods_round_trip(self):
        rate = self.tw.get('chamber_setting', 1)['sale_rate']
        traded = 0
        for no, row in self.tw.rows['chamber_items'].items():
            if (row['type_id'] not in self.tw.rows['chamber_types_name']
                    or self.tw.get('stuff_item_no_to_type', no)['stuff_type'] != stacks.ORDINARY):
                continue
            price = row['price']
            balance = self.state['base']['gold']
            self.assertEqual(self.run_event('buy', no, 1, price)[0], 0)
            self.assertEqual(self.state['base']['gold'], balance - price)
            self.assertEqual(self.run_event('sell', no, 1, price)[0], 0)
            self.assertEqual(self.state['base']['gold'], balance - price + int(price * rate))
            self.assertFalse(dict(item_entries(self.state[NORMAL_BAG])))
            traded += 1
        self.assertEqual(traded, 44)

    def test_counts_survive_sales_then_reset_at_refresh(self):
        self.assertEqual(self.run_event('buy', 315000, 999, 800),
                         (0, dict(No=315000, count=999, already_buy=999)))
        self.assertEqual(self.run_event('sell', 315000, 1, 800), (0, dict(No=315000, gold=640)))
        self.reject(chamber.LIMIT, 'buy', 315000, 1, 800)
        self.reject(chamber.LIMIT, 'buy', 301003, 121, 1000)  # Mode 1 overrides item limit 999.
        self.reject(chamber.LIMIT, 'buy', 362004, 4, 50000)  # No mode. Item limit is 3.
        self.now = self.boundary
        self.reject(chamber.PRICE, 'buy', 315000, 1, 1)
        self.assertEqual(self.run_event('find_by_no', 315000)[0], 0)
        self.assertEqual(self.state[chamber.BOOK], {'ts_refresh': self.now,
                                                    '315000': dict(No=315000, buy_count_day=0)})
        self.assertEqual(self.run_event('buy', 315000, 1, 800)[1]['already_buy'], 1)
        chamber.refresh_chamber(self.state, self.tw, self.now + 86400)
        self.assertEqual(self.state[chamber.BOOK]['315000']['buy_count_day'], 0)

    def test_batch_and_invalid_arguments_never_debit_partial_orders(self):
        line = dict(No=315000, count=1, price=800)
        other = dict(No=316001, count=1, price=440)
        for bad in (None, [], [1], [line, line], [line, {}], [line, dict(other, extra=1)]):
            self.reject(chamber.INVALID, 'batch_buy', bad)
        for bad in (0, -1, True, {}, 1.0, 2**31, b'1'):
            self.reject(chamber.INVALID, 'buy', bad, 1, 800)
            self.reject(chamber.INVALID, 'sell', 315000, bad, 800)
            self.reject(chamber.INVALID, 'batch_buy', [line, dict(other, price=bad)])
        self.reject(chamber.PRICE, 'batch_buy', [line, dict(other, price=352)])
        self.reject(chamber.MISSING, 'batch_buy', [line, dict(No=303001, count=1, price=60000)])
        self.state['base']['gold'] = 1239
        self.reject(chamber.LACK, 'batch_buy', [line, other])
        self.state['base']['gold'] += 1
        # One free slot allows the first line only.
        self.bag.grant(self.state, 301401, (self.bag.slots - 1) * self.bag.limits(301401)[0])
        self.reject(chamber.ADD_FAILED, 'batch_buy', [line, other])
        self.assertEqual(self.run_event('buy', 315000, 1, 800)[0], 0)
        self.reject(chamber.ADD_FAILED, 'buy', 316001, 1, 440)

    def test_sell_checks_aggregate_and_debits_existing_stacks(self):
        self.bag.grant(self.state, 315000, 7)
        stacks.relocate(self.state, self.bag, 1, 2, split=3)
        self.reject(chamber.TOO_FEW, 'sell', 315000, 8, 800)
        self.state['base']['gold'] = 2**63 - 1
        self.reject(chamber.INVALID, 'sell', 315000, 1, 800)
        self.state['base'].clear()
        self.assertEqual(self.run_event('sell', 315000, 6, 800), (0, dict(No=315000, gold=3840)))
        self.assertEqual(self.state['base'], dict(gold=3840))
        (_, remaining), = item_entries(self.state[NORMAL_BAG])
        self.assertEqual((remaining['index'], remaining['wrap_count']), (2, 1))
        self.assertEqual(self.state[chamber.BOOK], {})

    def test_private_persistent_counter_and_mismatched_save(self):
        schema = CATALOG.children[chamber.BOOK]
        classes = property_schema()['modules']['hexm/common/property_define/avatar/chamber.py']['classes']
        by_name = {p['name']: p['flag_mask'] for c in classes for p in c['properties']}
        for field, rule in [('ts_refresh', schema.child('ts_refresh')),
                            ('buy_count_day', schema.item.child('buy_count_day'))]:
            self.assertEqual(int(rule.flags), by_name[field])
        self.assertFalse(schema.allows(View.OBSERVER))
        self.state[chamber.BOOK] = {'ts_refresh': self.now, '315000': dict(No=316001, buy_count_day=1)}
        with self.assertRaises(FieldError):
            chamber.refresh_chamber(self.state, self.tw, self.boundary)
