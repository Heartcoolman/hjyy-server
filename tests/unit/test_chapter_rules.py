"""Nine archived prologue branches. No client can set the count or payout."""
from types import SimpleNamespace
import unittest

from hjyy.services import chapter, chapter_rules as rules, equipment
from hjyy.services.tables import TableError
from hjyy.services.task_items import NormalItems, NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError


class ChapterRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.world = SimpleNamespace(tw=cls.tw, normal_items=NormalItems.load(cls.tw))

    def test_all_school_chains_verify_their_history_locations_and_fixed_payouts(self):
        self.assertEqual(len(self.tw.rows['xinshou_info']), 9)
        for school in self.tw.rows['xinshou_info']:
            with self.subTest(school=school):
                state = {'base': dict(school=school, level=1, exp=0),
                         chapter.TASKS: {}, chapter.FINISHED: {}}
                self.world.normal_items.initialize(state)
                equipment.initialize(state, self.tw)
                path = rules.route(self.tw, school)
                self.assertEqual((len(path), path[0], path[-1]), (26, 15229, 15250))
                for no in path:
                    tid = chapter._start(state[chapter.TASKS], no)
                    chapter.validate_offer(state, self.tw)
                    row = self.tw.get('tasks', no)
                    item = state[chapter.TASKS][tid]
                    for key in rules.requirements(self.tw, row):
                        if key in (rules.KILLS, rules.NORMAL):
                            for monster, count in rules.quotas(row, key).items():
                                for _ in range(count + 1):
                                    chapter.on_kill(state, self.tw, monster)
                            self.assertEqual(item[key], rules.quotas(row, key))
                        else:
                            if key != rules.CUTSCENE:
                                pos, scene = rules.destination(self.tw, row, key)
                                self.assertTrue(rules.in_range(self.tw, row, key, scene, pos))
                                self.assertFalse(rules.in_range(self.tw, row, key, 5, pos))
                            item[key] = 1 if key == rules.EVENT else True
                    self.assertFalse(tuple(rules.missing(self.tw, row, item)))
                    chapter.validate_offer(state, self.tw)
                    rules.award(state, self.world, row)
                    state[chapter.FINISHED][no] = True
                    state[chapter.TASKS].clear()
                chapter.validate_offer(state, self.tw)
                equipment.validate(state, self.tw)
                self.assertEqual(state['base']['gold'], 15000)
                self.assertEqual(len(list(item_entries(state[equipment.BAG]))), 3)
                self.assertEqual({e['No']: e['wrap_count'] for _, e in item_entries(state[NORMAL_BAG])},
                                 {315000: 30, 316001: 30, 3391049: 1})

    def test_rejects_forged_and_unrelated_kill_counts(self):
        row = self.tw.get('tasks', 15238)
        task = {'No': 15238, 'state': 3}
        state = {chapter.TASKS: {'x': task}}
        for no in (True, 0, -1, 81012, 81023):
            chapter.on_kill(state, self.tw, no)
        self.assertNotIn(rules.KILLS, task)
        for data in ({81013: 2}, {81014: 0}, {81012: 1}):
            with self.subTest(count=data), self.assertRaises(FieldError):
                rules.validate(self.tw, {**task, rules.KILLS: data}, row)

    def test_school_exits_use_the_next_fetch_point_not_its_objective_or_public_map(self):
        for school, (no, scene) in enumerate(((2430, 11), (4000, 10), (2320, 19286),
                                               (14071, 17), (14001, 12), (15400, 23),
                                               (19282, 30), (42353, 37), (80189, 43)), 1):
            with self.subTest(school=school):
                point = self.tw.get('tasks', no)['fetch_space_position']
                self.assertEqual(rules.school_landing(self.tw, school), (scene, point))
                self.assertFalse(self.tw.get('scene_info', scene).get('fb_click_profile'))
        with self.assertRaises(TableError):
            rules.school_landing(self.tw, 10)

    def test_branch_and_task_identity_must_match_history(self):
        chain = rules.route(self.tw, 1)
        state = {'base': dict(school=1, level=1),
                 chapter.FINISHED: dict.fromkeys(chain[:3], True), chapter.TASKS: {}}
        tid = chapter._start(state[chapter.TASKS], chain[3])
        chapter.validate_offer(state, self.tw)
        for patch in ({'ID': '0' * 24}, {'No': chain[-1]}, {'finish_animation': True}):
            bad = state[chapter.TASKS][tid] | patch
            with self.subTest(patch=patch), self.assertRaises(FieldError):
                chapter.validate_offer(state | {chapter.TASKS: {tid: bad}}, self.tw)
