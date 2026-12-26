"""TW capacity expansion costs, validation and relaxed bag storage limits."""
from copy import deepcopy
import unittest

from hjyy.services import bag_expand, equipment
from hjyy.services.diamonds import BAG as DIAMOND_BAG, DiamondItems
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems, TaskItems, item_entries
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError


class BagExpandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.normal = NormalItems.load(cls.tw)
        cls.tasks = TaskItems.load(cls.tw)
        cls.diamonds = DiamondItems.load(cls.tw)

    def state(self, gold=0):
        state = {'base': {'gold': gold}}
        self.normal.initialize(state)
        self.tasks.initialize(state)
        self.diamonds.initialize(state)
        equipment.initialize(state, self.tw)
        return state

    def test_real_stuff_config_and_supported_targets(self):
        self.assertEqual(self.tw.get('stuff_config', 1)['initial_num'], 30)
        self.assertEqual(self.tw.get('stuff_config', 1)['num_cap'], 2000)
        self.assertEqual(self.tw.get('stuff_config', 2)['initial_num'], 40)
        self.assertEqual(self.tw.get('stuff_config', 2)['num_cap'], 2000)
        self.assertEqual(self.tw.get('stuff_config', 6)['initial_num'], 200)
        self.assertEqual(self.tw.get('stuff_config', 6)['num_cap'], 2000)
        self.assertEqual(self.tw.get('stuff_config', 3)['initial_num'], 25)
        self.assertNotIn('num_cap', self.tw.get('stuff_config', 3))
        self.assertEqual((self.normal.slots, self.normal.max_slots), (40, 2000))
        self.assertEqual((self.tasks.slots, self.tasks.max_slots), (25, 25))
        self.assertEqual((self.diamonds.slots, self.diamonds.max_slots), (200, 2000))
        state = self.state()
        self.assertEqual(state['equip_stuffs_data'], {'capacity': 30})
        self.assertEqual(state[NORMAL_BAG], {'capacity': 40})
        self.assertEqual(state[BAG], {'capacity': 25})
        self.assertEqual(state[DIAMOND_BAG], {'capacity': 200})
        for kind in (4, 2, 6, 7, 0, -1, True, False, 3.0, '3', None, [3]):
            before = deepcopy(state)
            self.assertEqual(bag_expand.expand(state, self.tw, kind, 5), bag_expand.INVALID_PARA)
            self.assertEqual(state, before)
        for cap in (0, -5, 3, 7, False, True, 5.0, '5', None):
            before = deepcopy(state)
            self.assertEqual(bag_expand.expand(state, self.tw, 3, cap), bag_expand.INVALID_PARA)
            self.assertEqual(state, before)

    def test_progressive_cost_follows_real_rows_and_caps_at_max_key(self):
        rows = self.tw.rows['stuff_conf_expand']
        self.assertEqual((rows[1]['equip_each_coin'], rows[1]['item_each_coin']), (6000, 6000))
        self.assertEqual((rows[2]['equip_each_coin'], rows[2]['item_each_coin']), (10000, 10000))
        self.assertEqual((rows[3]['equip_each_coin'], rows[3]['item_each_coin']), (16000, 16000))
        self.assertEqual(len(rows), 100)

        # Equipment: 30->35 costs row 1 * 5.
        state = self.state(29999)
        before = deepcopy(state)
        self.assertEqual(bag_expand.expand(state, self.tw, 1, 5), bag_expand.LACK_GOLD)
        self.assertEqual(state, before)
        state['base']['gold'] = 30000
        self.assertEqual(bag_expand.expand(state, self.tw, 1, 5), bag_expand.OK)
        self.assertEqual((state['equip_stuffs_data']['capacity'], state['base']['gold']), (35, 0))
        # Second purchase reads row 2; two steps at once reads rows 3 and 4.
        state['base']['gold'] = 50000
        self.assertEqual(bag_expand.expand(state, self.tw, 1, 5), bag_expand.OK)
        self.assertEqual((state['equip_stuffs_data']['capacity'], state['base']['gold']), (40, 0))
        state['base']['gold'] = 80000 + 100000
        self.assertEqual(bag_expand.expand(state, self.tw, 1, 10), bag_expand.OK)
        self.assertEqual((state['equip_stuffs_data']['capacity'], state['base']['gold']), (50, 0))

        # Normal bag 40 -> 45 uses item row 1.
        state = self.state(30000)
        self.assertEqual(bag_expand.expand(state, self.tw, 3, 5), bag_expand.OK)
        self.assertEqual((state[NORMAL_BAG]['capacity'], state['base']['gold']), (45, 0))
        state['base']['gold'] = 50000
        self.assertEqual(bag_expand.expand(state, self.tw, 3, 5), bag_expand.OK)
        self.assertEqual((state[NORMAL_BAG]['capacity'], state['base']['gold']), (50, 0))
        # DiamondStuffs inherits the same pricing base: (200 - 40) / 5 + 1.
        self.assertEqual(rows[33]['item_each_coin'], 200000)
        state = self.state(999999)
        before = deepcopy(state)
        self.assertEqual(bag_expand.expand(state, self.tw, 303, 5), bag_expand.LACK_GOLD)
        self.assertEqual(state, before)
        state['base']['gold'] = 1000000
        self.assertEqual(bag_expand.expand(state, self.tw, 303, 5), bag_expand.OK)
        self.assertEqual((state[DIAMOND_BAG]['capacity'], state['base']['gold']), (205, 0))

        # Beyond key 100 both prefixes reuse row 100's unit price.
        max_key = max(rows)
        self.assertEqual(rows[max_key]['equip_each_coin'], 200000)
        self.assertEqual(rows[max_key]['item_each_coin'], 200000)
        state = self.state(10**12)
        state['equip_stuffs_data']['capacity'] = 530
        self.assertEqual(bag_expand.expand(state, self.tw, 1, 10), bag_expand.OK)
        self.assertEqual(state['equip_stuffs_data']['capacity'], 540)
        self.assertEqual(state['base']['gold'], 10**12 - 2 * 200000 * 5)
        state = self.state(10**12)
        state[NORMAL_BAG]['capacity'] = 540
        self.assertEqual(bag_expand.expand(state, self.tw, 3, 5), bag_expand.OK)
        self.assertEqual(state[NORMAL_BAG]['capacity'], 545)
        self.assertEqual(state['base']['gold'], 10**12 - 200000 * 5)

    def test_limits_unaligned_capacities_and_single_bag_updates(self):
        state = self.state(10**12)
        state[NORMAL_BAG]['capacity'] = 1995
        other = {k: deepcopy(v) for k, v in state.items() if k not in ('base', NORMAL_BAG)}
        self.assertEqual(bag_expand.expand(state, self.tw, 3, 5), bag_expand.OK)
        self.assertEqual((state[NORMAL_BAG]['capacity'], state['base']['gold']),
                         (2000, 10**12 - 200000 * 5))
        self.assertEqual({k: v for k, v in state.items() if k not in ('base', NORMAL_BAG)}, other)
        before = deepcopy(state)
        self.assertEqual(bag_expand.expand(state, self.tw, 3, 5), bag_expand.SPACE_LIMIT)
        self.assertEqual(state, before)

        for kind, root in ((1, 'equip_stuffs_data'), (3, NORMAL_BAG), (303, DIAMOND_BAG)):
            bad = self.state(10**12)
            bad[root]['capacity'] = 10**6
            before = deepcopy(bad)
            self.assertEqual(bag_expand.expand(bad, self.tw, kind, 5), bag_expand.SPACE_LIMIT)
            self.assertEqual(bad, before)
        for root, init, bad_values in (
                ('equip_stuffs_data', 30, (25, 29, 31, 33, True, '30', 30.0)),
                (NORMAL_BAG, 40, (35, 39, 41, 43, True, '40', 40.0)),
                (DIAMOND_BAG, 200, (195, 199, 201, 203, True, '200', 200.0))):
            for value in bad_values:
                bad = self.state(10**12)
                if value is None:
                    del bad[root]['capacity']
                else:
                    bad[root]['capacity'] = value
                before = deepcopy(bad)
                kind = {'equip_stuffs_data': 1, NORMAL_BAG: 3, DIAMOND_BAG: 303}[root]
                self.assertEqual(bag_expand.expand(bad, self.tw, kind, 5),
                                 bag_expand.INVALID_PARA, (root, value))
                self.assertEqual(bad, before)
        missing = self.state(10**12)
        del missing[DIAMOND_BAG]
        self.assertEqual(bag_expand.expand(missing, self.tw, 303, 5), bag_expand.INVALID_PARA)

    def test_validators_accept_expanded_capacities_and_grants_use_them(self):
        for catalog, accepted, rejected in (
                (self.normal, (40, 45, 2000), (35, 41, 2005, True, 40.0, '45')),
                (self.tasks, (25,), (30, 20, True)),
                (self.diamonds, (200, 205, 2000), (201, 195, 2005, True))):
            for cap in accepted:
                state = {catalog.bag: {'capacity': cap}}
                catalog.validate(state)
            for cap in rejected:
                state = {catalog.bag: {'capacity': cap}}
                with self.assertRaises(FieldError):
                    catalog.validate(state)
        for cap in (30, 35, 2000):
            state = dict(base=dict(school=1, level=1),
                         **{'equip_stuffs_data': {'capacity': cap}, 'equips_data': {}})
            equipment.validate(state, self.tw)
        for cap in (25, 31, 2005, True, 30.0):
            state = dict(base=dict(school=1, level=1),
                         **{'equip_stuffs_data': {'capacity': cap}, 'equips_data': {}})
            with self.assertRaises(FieldError):
                equipment.validate(state, self.tw)

        # Normal bag: fourty wraplimit-1 items fill the initial slots exactly.
        state = self.state(30000)
        self.normal.grant(state, 201003, 40)
        self.assertEqual(len(list(item_entries(state[NORMAL_BAG]))), 40)
        with self.assertRaises(FieldError):
            self.normal.grant(state, 201003, 1)
        self.assertEqual(bag_expand.expand(state, self.tw, 3, 5), bag_expand.OK)
        self.normal.grant(state, 201003, 1)
        self.assertEqual(sorted(v['index'] for _, v in item_entries(state[NORMAL_BAG])),
                         list(range(1, 42)))
        self.normal.validate(state)

        # Equipment bag uses zero-based slots and the same capacity check.
        state = self.state(30000)
        for _ in range(30):
            equipment.grant(state, self.tw, 101001)
        with self.assertRaises(FieldError):
            equipment.grant(state, self.tw, 101001)
        self.assertEqual(bag_expand.expand(state, self.tw, 1, 5), bag_expand.OK)
        key = equipment.grant(state, self.tw, 101001)
        self.assertEqual(state['equip_stuffs_data'][key]['index'], 30)
        equipment.validate(state, self.tw)

        # Diamonds fill their own 200-slot bag through the shared bag class.
        state = self.state(1000000)
        self.diamonds.grant(state, 303001, self.diamonds.limits(303001)[0] * 200)
        with self.assertRaises(FieldError):
            self.diamonds.grant(state, 303001, 1)
        self.assertEqual(bag_expand.expand(state, self.tw, 303, 5), bag_expand.OK)
        self.diamonds.grant(state, 303001, 1)
        self.assertEqual(len(list(item_entries(state[DIAMOND_BAG]))), 201)
        self.assertEqual(max(v['index'] for _, v in item_entries(state[DIAMOND_BAG])), 201)
        self.diamonds.validate(state)

        # Task bag has no num_cap in TW data and cannot be expanded.
        state = self.state(10**12)
        with self.assertRaises(FieldError):
            self.tasks.validate({'task_stuffs_data': {'capacity': 30}})
        self.assertEqual(bag_expand.expand(state, self.tw, 4, 5), bag_expand.INVALID_PARA)

    def test_malformed_expand_table_is_reported(self):
        state = self.state(10**12)
        empty = TwData({'stuff_config': self.tw.rows['stuff_config'], 'stuff_conf_expand': {}})
        with self.assertRaises(TableError):
            bag_expand.expand(state, empty, 3, 5)
        bad_rows = {1: {'equip_each_coin': None, 'item_each_coin': None}}
        broken = TwData({'stuff_config': self.tw.rows['stuff_config'],
                         'stuff_conf_expand': bad_rows})
        with self.assertRaises(TableError):
            bag_expand.expand(state, broken, 3, 5)


if __name__ == '__main__':
    unittest.main()
