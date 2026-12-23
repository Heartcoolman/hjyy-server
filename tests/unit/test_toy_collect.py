"""TW toy collection schema, atomic service rules and red-dot clearing."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import toy_collect
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, LIVE
from hjyy.sync.schema import View
from hjyy.sync.snapshot import owner_fields
from hjyy.sync.tw_permissions import verify_permissions

TOY = 319510
LANTERN = 369001
NO_TOY_TYPE = 369035


class ToyCollect(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.ordinary = NormalItems.load(cls.tw)

    def setUp(self):
        self.state = {'base': {'gold': 0}}
        self.ordinary.initialize(self.state)

    def keys(self, number):
        return [(key, item) for key, item in item_entries(self.state[NORMAL_BAG])
                if item['No'] == number]

    def test_archive_schema_is_private_kept_and_projects_toy_fields(self):
        verify_permissions(LIVE)
        verify_permissions(CATALOG)
        for root in (toy_collect.TOYS, toy_collect.STORY):
            self.assertNotIn(root, LIVE.children)
            rule = CATALOG.children[root]
            self.assertEqual(int(rule.flags), 10)
            self.assertTrue(rule.allows(View.OWNER))
            self.assertTrue(rule.allows(View.STORE))
            self.assertFalse(rule.allows(View.OBSERVER))
        self.assertEqual(self.tw.get('stuff_config', 7)['initial_num'], 2000)
        key = '0123456789abcdef01234567'
        state = {
            toy_collect.TOYS: {
                'capacity': 2000,
                key: dict(No=TOY, index=1, wrap_count=1, stuff_add_ts=123),
            },
            toy_collect.STORY: {
                'toy_collected': {TOY: 1},
                'toy_collect_notify': {TOY: 1},
            },
        }
        CATALOG.validate(state)
        self.assertNotIn(toy_collect.TOYS, CATALOG.project(state, View.OBSERVER))
        self.assertNotIn(toy_collect.STORY, CATALOG.project(state, View.OBSERVER))
        wire = owner_fields(state)[toy_collect.TOYS]
        self.assertEqual(wire, {
            'capacity': 2000,
            'count': 1,
            key: dict(ID=key, No=TOY, index=0, wc=1, stuff_add_ts=123),
        })
        stored = state[toy_collect.TOYS][key]
        self.assertEqual((stored['index'], stored['wrap_count']), (1, 1))

    def test_collect_moves_lowest_slot_stack_and_preserves_metadata(self):
        self.ordinary.grant(self.state, TOY, 2)
        first, second = sorted(self.keys(TOY), key=lambda pair: pair[1]['index'])
        self.state[NORMAL_BAG][second[0]]['ts_got'] = 4321
        with patch('hjyy.services.toy_collect.time.time', return_value=1700000000):
            err = toy_collect.collect(self.state, self.tw, TOY)
        self.assertEqual(err, toy_collect.ERR_OK)
        remaining = self.keys(TOY)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0][0], second[0])
        self.assertEqual(remaining[0][1]['wrap_count'], 1)
        self.assertEqual(remaining[0][1]['ts_got'], 4321)
        self.assertNotIn(first[0], self.state[NORMAL_BAG])
        self.assertEqual(self.state[toy_collect.TOYS]['capacity'], 2000)
        toys = [(key, item) for key, item in item_entries(self.state[toy_collect.TOYS])]
        self.assertEqual(len(toys), 1)
        new_key, entry = toys[0]
        self.assertRegex(new_key, r'^[0-9a-f]{24}$')
        self.assertEqual(entry, dict(No=TOY, index=1, wrap_count=1, stuff_add_ts=1700000000))
        self.assertEqual(self.state[toy_collect.STORY], {
            'toy_collected': {TOY: 1},
            'toy_collect_notify': {TOY: 1},
        })

    def test_collect_decrements_partial_stack_and_uses_smallest_free_slot(self):
        self.ordinary.grant(self.state, LANTERN, 3)
        key, stack = self.keys(LANTERN)[0]
        stack['ts_got'] = 77
        stack['stuff_add_ts'] = 55
        with patch('hjyy.services.toy_collect.time.time', return_value=1700000001):
            self.assertEqual(toy_collect.collect(self.state, self.tw, LANTERN),
                             toy_collect.ERR_OK)
        self.assertEqual(self.state[NORMAL_BAG][key],
                         dict(No=LANTERN, wrap_count=2, index=1, ts_got=77, stuff_add_ts=55))
        self.ordinary.grant(self.state, TOY, 1)
        with patch('hjyy.services.toy_collect.time.time', return_value=1700000002):
            self.assertEqual(toy_collect.collect(self.state, self.tw, TOY),
                             toy_collect.ERR_OK)
        indexes = {item['No']: item['index']
                   for _, item in item_entries(self.state[toy_collect.TOYS])}
        self.assertEqual(indexes, {LANTERN: 1, TOY: 2})
        self.assertEqual(self.state[toy_collect.STORY]['toy_collected'], {LANTERN: 1, TOY: 1})

    def test_collect_rejects_invalid_duplicate_missing_and_full_without_mutation(self):
        self.ordinary.grant(self.state, TOY, 2)
        for number in (True, '319510', 319510.0, NO_TOY_TYPE, 999999):
            before = deepcopy(self.state)
            self.assertEqual(toy_collect.collect(self.state, self.tw, number),
                             toy_collect.ERR_TOY_SYSD_ERROR)
            self.assertEqual(self.state, before)
        before = deepcopy(self.state)
        self.assertEqual(toy_collect.collect(self.state, self.tw, LANTERN),
                         toy_collect.ERR_NOT_HAS_TOY_IN_BAG)
        self.assertEqual(self.state, before)

        self.assertEqual(toy_collect.collect(self.state, self.tw, TOY), toy_collect.ERR_OK)
        before = deepcopy(self.state)
        self.assertEqual(toy_collect.collect(self.state, self.tw, TOY),
                         toy_collect.ERR_HAS_TOY_IN_TIANJI)
        self.assertEqual(self.state, before)
        self.assertEqual(len(self.keys(TOY)), 1)

        collected_state = {'normal_stuffs_data': self.state[NORMAL_BAG].copy(),
                           'story_collect': {'toy_collected': {TOY: 1},
                                             'toy_collect_notify': {}}}
        collected_state['normal_stuffs_data'][next(k for k, _ in self.keys(TOY))] = \
            dict(No=TOY, wrap_count=1, index=3)
        before = deepcopy(collected_state)
        self.assertEqual(toy_collect.collect(collected_state, self.tw, TOY),
                         toy_collect.ERR_HAS_TOY_IN_TIANJI)
        self.assertEqual(collected_state, before)

        full = {'normal_stuffs_data': {
                    'capacity': 40, 'a' * 24: dict(No=TOY, wrap_count=1, index=1)},
                'toy_stuffs_data': {
                    'capacity': 1, 'b' * 24: dict(No=LANTERN, index=1, wrap_count=1,
                                                  stuff_add_ts=1)}}
        before = deepcopy(full)
        self.assertEqual(toy_collect.collect(full, self.tw, TOY),
                         toy_collect.ERR_TOY_SYSD_ERROR)
        self.assertEqual(full, before)
        no_bag = {}
        self.assertEqual(toy_collect.collect(no_bag, self.tw, TOY),
                         toy_collect.ERR_NOT_HAS_TOY_IN_BAG)
        self.assertEqual(no_bag, {})

    def test_collect_avoids_existing_instance_ids(self):
        self.ordinary.grant(self.state, TOY, 1)
        old_key, = self.state[NORMAL_BAG].keys() - {'capacity'}
        candidates = [SimpleNamespace(hex=old_key), SimpleNamespace(hex='a' * 32)]
        with patch('hjyy.services.toy_collect.uuid4', side_effect=candidates) as ctor, \
                patch('hjyy.services.toy_collect.time.time', return_value=1700000000):
            self.assertEqual(toy_collect.collect(self.state, self.tw, TOY),
                             toy_collect.ERR_OK)
        self.assertEqual(ctor.call_count, 2)
        new_key, = self.state[toy_collect.TOYS].keys() - {'capacity'}
        self.assertEqual(new_key, 'a' * 24)
        self.ordinary.grant(self.state, LANTERN, 1)
        with patch('hjyy.services.toy_collect.uuid4',
                   return_value=SimpleNamespace(hex=new_key)):
            before = deepcopy(self.state)
            self.assertEqual(toy_collect.collect(self.state, self.tw, LANTERN),
                             toy_collect.ERR_TOY_SYSD_ERROR)
            self.assertEqual(self.state, before)

    def test_clear_notify_validates_and_deletes_only_present_notifications(self):
        self.state[toy_collect.STORY] = {
            'toy_collected': {TOY: 1, LANTERN: 1},
            'toy_collect_notify': {TOY: 1, LANTERN: 1},
        }
        for bad in (None, [], (), 319510, [True], ['319510'], [319510.0], [1] * 201,
                    [TOY, True]):
            before = deepcopy(self.state)
            self.assertFalse(toy_collect.clear_notify(self.state, self.tw, bad))
            self.assertEqual(self.state, before)
        self.assertTrue(toy_collect.clear_notify(self.state, self.tw, [TOY]))
        self.assertEqual(self.state[toy_collect.STORY], {
            'toy_collected': {TOY: 1, LANTERN: 1},
            'toy_collect_notify': {LANTERN: 1},
        })
        before = deepcopy(self.state)
        self.assertFalse(toy_collect.clear_notify(self.state, self.tw, [TOY]))
        self.assertEqual(self.state, before)
        self.assertTrue(toy_collect.clear_notify(self.state, self.tw, [LANTERN, TOY]))
        self.assertEqual(self.state[toy_collect.STORY]['toy_collect_notify'], {})
        self.assertEqual(self.state[toy_collect.STORY]['toy_collected'], {TOY: 1, LANTERN: 1})
        self.assertFalse(toy_collect.clear_notify({}, self.tw, [TOY]))
        self.assertFalse(toy_collect.clear_notify(
            {toy_collect.STORY: {'toy_collected': {}}}, self.tw, [TOY]))
        self.assertFalse(toy_collect.clear_notify(
            {toy_collect.STORY: {'toy_collect_notify': []}}, self.tw, [TOY]))
