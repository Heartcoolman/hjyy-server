"""Conservation, slot checks and identity of ordinary bag instances."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from hjyy.services import stacks
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError


class Stacks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = NormalItems.load(TwData.load())

    def setUp(self):
        self.state = {}
        self.items.initialize(self.state)
        self.items.grant(self.state, 313001, 9)
        self.items.grant(self.state, 314001, 4)
        self.bag = self.state[NORMAL_BAG]
        self.keys = [key for key, _ in item_entries(self.bag)]

    def move(self, *args, **kwargs):
        stacks.relocate(self.state, self.items, *args, **kwargs)
        self.items.validate(self.state)

    def test_split_swap_and_merge_with_explicit_target(self):
        original, other = self.keys
        self.move(1, 9, split=5)
        new, = self.bag.keys() - {'capacity', *self.keys}
        self.assertEqual(self.bag[new], dict(No=313001, index=9, wrap_count=5))
        self.assertEqual(self.bag[original]['wrap_count'], 4)
        self.move(2, 9)
        self.assertEqual((self.bag[other]['index'], self.bag[new]['index']), (9, 2))
        self.move(1, 2, merge=True)
        self.assertNotIn(original, self.bag)
        self.assertEqual(self.bag[new], dict(No=313001, index=2, wrap_count=9))

    def test_bad_slots_quantities_and_metadata_do_not_modify_state(self):
        before = deepcopy(self.state)
        for a, b, kwargs in ((1, 1, {}), (0, 3, {}), (1, 2, {'merge': True}), (1, 3, {'merge': True}),
                             (1, self.items.slots + 1, {}), (3, 2, {}), (False, 3, {}),
                             (1, 2, {'split': 1}), (1, 3, {'split': 9}), (1, 3, {'split': -1})):
            with self.assertRaises(FieldError):
                self.move(a, b, **kwargs)
            self.assertEqual(self.state, before)
        with patch('hjyy.services.stacks.uuid4') as fake:
            fake.return_value.hex = self.keys[0]
            with self.assertRaises(FieldError):
                self.move(1, 3, split=3)
        self.assertEqual(self.state, before)
        self.move(1, 3, split=3)
        self.bag[self.keys[0]]['stuff_add_ts'] = 1
        with self.assertRaises(FieldError):
            self.move(1, 3, merge=True)

    def test_stale_foreign_and_duplicate_ids_cannot_consolidate_other_stacks(self):
        self.move(1, 3, split=2)
        new, = self.bag.keys() - {'capacity', *self.keys}
        first, other = (k.encode() for k in self.keys)
        before = deepcopy(self.state)
        for ids, code in (([first, first], stacks.BAD_INPUT), ([first, other], stacks.BAD_ITEM),
                          ([first, b'0' * 24], stacks.BAD_ID), ([{}], stacks.BAD_COUNT),
                          ([first, {}], stacks.BAD_ID), ([first], stacks.BAD_COUNT)):
            self.assertEqual(stacks.organize(self.state, self.items, ids), code)
            self.assertEqual(self.state, before)
        self.assertEqual(stacks.organize(self.state, self.items, [new.encode(), first]), 0)
        self.assertNotIn(new, self.bag)
        self.assertEqual(self.bag[first.decode()]['wrap_count'], 9)

    def test_cleanup_does_not_exceed_limits_or_double_count(self):
        self.move(1, 8, split=5)
        self.move(2, 4)
        self.bag[self.keys[0]]['wrap_count'] = self.items.limits(313001)[0] - 1
        self.assertEqual(stacks.compact(self.state, self.items, 3), 0)
        self.items.validate(self.state)
        rows = sorted((s['index'], s['No'], s['wrap_count']) for _, s in item_entries(self.bag))
        self.assertEqual(rows, [(1, 313001, 9999), (2, 314001, 4), (3, 313001, 4)])
        before = deepcopy(self.state)
        self.assertEqual(stacks.compact(self.state, self.items, 3), 0)
        self.assertEqual(stacks.compact(self.state, self.items, True), stacks.BAD_TYPE)
        self.assertEqual(self.state, before)

    def test_empty_tabs_are_noops_and_populated_unsupported_bags_are_rejected(self):
        self.move(1, 8)
        before = deepcopy(self.state)
        for kind in (3167, 3168, 303, 3190, 3192, 341, -1, 3102, 384, 3130, 375, 3118,
                     32, 3158, 3129, 3140, 3171, 3191, 3147, 392, 389, 394, 301616,
                     390, 3112, 3113, 3154, 3103):
            self.assertEqual(stacks.compact(self.state, self.items, kind), stacks.OK)
        self.assertEqual(self.state, before)
        self.state['diamond_stuffs_data'] = dict(capacity=self.items.slots)
        self.assertEqual(stacks.compact(self.state, self.items, 303), stacks.OK)
        self.state['diamond_stuffs_data']['entry'] = {}
        self.state['skills'] = dict(self_created_skills={'entry': {}})
        before = deepcopy(self.state)
        for kind in (303, 394, 0, False, -2):
            self.assertEqual(stacks.compact(self.state, self.items, kind), stacks.BAD_TYPE)
        self.assertEqual(self.state, before)

    def test_p8_metadata_only_tabs_are_empty_without_ignoring_items_or_bad_fields(self):
        from hjyy.sync.live import restore_p8
        restore_p8(self.state)
        for kind, root in ((375, 'mentor_stuffs_data'), (3168, 'dragon_diamond_stuffs_data')):
            with self.subTest(kind=kind):
                before = deepcopy(self.state)
                self.assertEqual(stacks.compact(self.state, self.items, kind), stacks.OK)
                self.assertEqual(self.state, before)
                bag = self.state[root]
                key = self.keys[0]
                bag[key] = deepcopy(self.bag[key])
                populated = deepcopy(self.state)
                self.assertEqual(stacks.compact(self.state, self.items, kind), stacks.BAD_TYPE)
                self.assertEqual(self.state, populated)
                del bag[key]
                bag['capacity'] = 'invalid'
                malformed = deepcopy(self.state)
                self.assertEqual(stacks.compact(self.state, self.items, kind), stacks.BAD_TYPE)
                self.assertEqual(self.state, malformed)
                bag['capacity'] = before[root]['capacity']
                bag['unexpected'] = 0
                self.assertEqual(stacks.compact(self.state, self.items, kind), stacks.BAD_TYPE)
                del bag['unexpected']
