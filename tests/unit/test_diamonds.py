"""TW diamond routing, migration, instance operations and chamber settlement."""
from copy import deepcopy
import unittest

from hjyy.services import chamber, stacks
from hjyy.services.diamonds import BAG, KIND, DiamondItems, is_diamond
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from hjyy.sync.snapshot import owner_fields


class Diamonds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.gems = DiamondItems.load(cls.tw)
        cls.ordinary = NormalItems.load(cls.tw)

    def setUp(self):
        self.state = dict(base=dict(gold=10**12))
        self.ordinary.initialize(self.state)
        self.gems.initialize(self.state)

    def test_archive_routes_and_private_capacity(self):
        self.assertEqual(self.state[BAG], dict(capacity=200))
        self.assertEqual(int(CATALOG.children[BAG].flags), 10)
        self.assertFalse(CATALOG.children[BAG].allows(View.OBSERVER))
        routes = [n for n in self.tw.rows['stuff_items'] if is_diamond(self.tw, n)]
        self.assertEqual(len(routes), 298)
        for n in routes:
            self.assertEqual(self.gems.limits(n)[0], 9999)
        self.assertFalse(is_diamond(self.tw, 501025))
        with self.assertRaises(TableError):
            self.gems.grant(self.state, 501025, 1)

    def test_restore_preserves_owner_instance_quantity_and_timestamp(self):
        del self.state[BAG]
        self.ordinary.grant(self.state, 315000, 6)
        # Reproduce a checkpoint from before catalog routing.
        self.state[NORMAL_BAG]['a' * 24] = dict(No=303002, wrap_count=4, index=2)
        key, = [k for k, v in item_entries(self.state[NORMAL_BAG]) if v['No'] == 303002]
        self.state[NORMAL_BAG][key]['stuff_add_ts'] = 1
        self.gems.initialize(self.state)
        self.assertNotIn(key, self.state[NORMAL_BAG])
        self.assertEqual(self.state[BAG][key], dict(No=303002, wrap_count=4, index=1, stuff_add_ts=1))
        before = deepcopy(self.state)
        wire = owner_fields(self.state)[BAG]
        self.assertEqual(wire['count'], 1)
        self.assertEqual(wire[key], dict(ID=key, No=303002, wc=4, index=0, stuff_add_ts=1))
        self.gems.initialize(self.state)
        self.assertEqual(self.state, before)
        self.state[NORMAL_BAG][key] = dict(No=315000, index=2, wrap_count=1)
        with self.assertRaises(FieldError):
            self.gems.validate_inventory(self.state)
        del self.state[NORMAL_BAG][key]
        self.state[NORMAL_BAG]['b' * 24] = dict(No=303001, wrap_count=3, index=2)
        with self.assertRaises(FieldError):
            self.gems.validate_inventory(self.state)

    def test_selected_debit_and_same_bag_cleanup(self):
        self.gems.grant(self.state, 303002, 10002)
        self.ordinary.grant(self.state, 315000, 2)
        first, second = [k for k, _ in item_entries(self.state[BAG])]
        other, = [k for k, _ in item_entries(self.state[NORMAL_BAG])]
        before = deepcopy(self.state)
        for key, count in ((first, True), (first, -1), (second, 4), (other, 1), ([], 1)):
            with self.assertRaises(FieldError):
                self.gems.consume(self.state, key, count)
        self.assertEqual(stacks.organize(self.state, self.ordinary, [first.encode(), other.encode()]),
                         stacks.BAD_ID)
        self.assertEqual(self.state, before)
        self.gems.consume(self.state, first, 2)
        self.assertEqual(stacks.organize(self.state, self.ordinary, [second.encode(), first.encode()]), 0)
        self.assertEqual(self.state[BAG][first]['wrap_count'], 9999)
        self.assertEqual(self.state[BAG][second]['wrap_count'], 1)
        self.gems.consume(self.state, first, 9999)
        self.assertEqual(stacks.compact(self.state, self.ordinary, KIND), 0)
        self.assertEqual(self.state[BAG][second]['index'], 1)
        self.assertEqual(self.state[NORMAL_BAG], before[NORMAL_BAG])

    def trade(self, event, *args):
        return chamber.handle(self.state, self.ordinary, event, args, 1800000000)

    def test_round_trip_every_visible_gem(self):
        purchases = 0
        rate = self.tw.get('chamber_setting', 1)['sale_rate']
        for no, row in self.tw.rows['chamber_items'].items():
            if not is_diamond(self.tw, no):
                continue
            price, gold = row['price'], self.state['base']['gold']
            self.assertEqual(self.trade('buy', no, 1, price)[0], 0)
            self.assertEqual(self.state['base']['gold'], gold - price)
            self.assertEqual([v['No'] for _, v in item_entries(self.state[BAG])], [no])
            self.assertEqual(self.trade('sell', no, 1, -1), (0, dict(No=no, gold=int(price * rate))))
            self.assertEqual(self.state['base']['gold'], gold - price + int(price * rate))
            self.assertEqual(self.state[BAG], dict(capacity=self.gems.slots))
            self.assertEqual(self.state[NORMAL_BAG], dict(capacity=self.ordinary.slots))
            purchases += 1
        self.assertEqual(purchases, 81)

    def test_price_sentinel_and_atomic_batch_across_two_bags(self):
        order = [dict(No=315000, count=1, price=800), dict(No=303002, count=1, price=60000)]
        before = deepcopy(self.state)
        for event, no, price in (('sell', 315000, -1), ('buy', 303002, -1), ('sell', 303002, -1.0),
                                 ('sell', 303002, 12), ('buy', 303002, 1)):
            self.assertNotEqual(self.trade(event, no, 1, price)[0], 0)
        self.assertEqual(self.state, before)
        self.assertEqual(self.trade('batch_buy', order), (0, {}))
        self.assertEqual(self.state['base']['gold'], before['base']['gold'] - 60800)
        self.assertEqual(self.trade('sell', 303002, 1, 60000), (0, dict(No=303002, gold=48000)))
        self.gems.grant(self.state, 303001, 9999 * self.gems.slots)
        before = deepcopy(self.state)
        self.assertEqual(self.trade('batch_buy', order)[0], chamber.ADD_FAILED)
        self.assertEqual(self.state, before)
