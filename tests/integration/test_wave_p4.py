"""Cross-module checks against the merged TW catalog."""
from random import Random
import unittest

from hjyy.services import chapter, cycled_tasks, day_play
from hjyy.services.task_items import NormalItems, NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import daily, piaomiaolu
from hjyy.sync.live import CATALOG, P4_MODULES, P4_ROOTS, FieldError
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions


class WaveP4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_merged_permissions_and_unique_roots(self):
        verify_permissions(CATALOG)
        self.assertEqual(sum(len(module.ROOTS) for module in P4_MODULES), len(P4_ROOTS))
        state = dict(base=dict(school=1, level=64))
        for module in P4_MODULES:
            module.initialize(state, self.tw)
        for key in P4_ROOTS:
            rule = CATALOG.children[key]
            rule.validate(state[key])
            self.assertFalse(rule.project(state[key], View.OBSERVER), key)

    def test_normal_grants_do_not_convert_or_merge_bound_signin_stacks(self):
        state = {}
        items = NormalItems.load(self.tw)
        items.initialize(state)
        day_play.grant(state, self.tw, {10304001: 1}, bound=True)
        items.grant(state, 304001, 2)
        items.validate(state)
        stacks = [(row['No'], row.get('bind', 0), row['wrap_count'])
                  for _, row in item_entries(state[NORMAL_BAG])]
        self.assertEqual(sorted(stacks), [(304001, 0, 2), (304001, 1, 1)])

    def test_cycle_is_separate_from_story_and_must_match_its_pointer(self):
        now = 1800000000
        state = dict(base=dict(school=1, level=19), tasks_data={}, tasks_finish_map={})
        piaomiaolu.initialize(state, self.tw)
        daily.initialize(state, self.tw)
        entry = cycled_tasks.refresh_day(state, self.tw, now, Random(12))
        code, task = cycled_tasks.start(state, self.tw, 1, entry['random_list'][0], now, Random(3))
        self.assertEqual(code, cycled_tasks.OK)
        chapter.start_cycle(state, '1', task)
        chapter.validate_offer(state, self.tw)
        state['tasks_data']['1']['No'] = 9008
        with self.assertRaises(FieldError):
            chapter.validate_offer(state, self.tw)
