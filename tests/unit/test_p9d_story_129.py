"""Real TW late chapter graph, role interlocks, and owner settlement boundaries."""
from collections import deque
from copy import deepcopy
from types import SimpleNamespace
import unittest

from hjyy.services import fenxi, p9_branch_quest as yiwen
from hjyy.services import story_engine, tasks
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import P9_STORY_129, supplement_lock
from hjyy.sync.live import FieldError


class LateStory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.rows = cls.tw.rows['tasks']

    def state(self, level=129):
        return {'base': {'level': level, 'school': 1}, tasks.DONE: {}, tasks.TASKS: {}}

    def retire(self, state, number, choice=()):
        bag = state[tasks.TASKS]
        tid = tasks._active(bag)[number]
        self.assertEqual(bag.pop(tid)['No'], number)
        if bag.get(tasks.CURRENT) == tid:
            bag.pop(tasks.CURRENT)
        state[tasks.DONE][number] = True
        return tasks.after_finish(state, self.tw, number, choice)

    def test_nine_chapter_bounds_and_scene_sources(self):
        self.assertEqual(len(tasks.index(self.tw)[0]), 1136)
        locked = supplement_lock()[P9_STORY_129.name]
        scenes = {k for k in locked if k.startswith('spaces.')}
        self.assertEqual(len(scenes), 109)
        self.assertEqual(len({k.split('.')[1] for k in scenes}), 28)
        for name in scenes:
            self.assertIn(int(name.split('.')[1][1:]), self.tw.rows['scene_info'])
            self.assertTrue(self.tw.rows[name])
        bounds = self.tw.rows['chapter_task_end_no']
        for end, level in ((25271, 71), (25270, 75), (23199, 82), (23243, 92), (23336, 105),
                           (23420, 129), (90122, 89), (88460, 89), (95287, 89)):
            row = self.rows[bounds[end]['task_start']]
            self.assertEqual((row['chapter_no'], row['open_level']), (bounds[end]['id'] - 1, level))
            self.assertFalse(tasks._open(row, set(row.get('pre_task', ())), 1, level - 1))

    def test_main_path_all_schools_and_no_chapter_14(self):
        # Use the actual reachable early chapter prefix. Some schools have
        # multiple paths, so picking the lowest numbered parent is not valid.
        children = story_engine._main_graph(self.tw)['children']
        for school in range(1, 11):
            queue, seen = deque([(15250,)]), set()
            while queue:
                path = queue.popleft()
                here = path[-1]
                if here == 23055:
                    break
                if here in seen:
                    continue
                seen.add(here)
                for n in sorted(children.get(here, self.rows[here].get('post_task', ()))):
                    if school in self.rows[n].get('school_no', (school,)):
                        queue.append((*path, n))
            self.assertEqual(path[-1], 23055)
            done = set(path)
            n = 23056
            while n:
                self.assertNotIn(n, done)
                done.add(n)
                row = self.rows[n]
                choice = sorted(tasks._choices(self.tw, row))[:1]
                steps = tasks.successors(self.tw, row, done, school, 129, choice)
                if n in (25271, 25270, 23199, 23243, 23336, 23420):
                    self.assertEqual(list(steps), tasks.main_frontier(self.tw, done, school, 129))
                    self.assertTrue(story_engine.justify_history(self.tw, school, done))
                n = next(iter(steps), None)
            self.assertTrue({25271, 25270, 23199, 23243, 23336, 23420} <= done,
                            (school, row['no']))
            self.assertNotIn(34001, done)

    def test_debate_must_match_current_question_and_exact_predecessor(self):
        row = self.rows[92123]
        self.assertEqual(tasks.index(self.tw)[1][92123], (92124, 92125))
        for n in (92124, 92125):
            args = self.tw, row, {92123}, 1, 89
            self.assertEqual(tasks.successors(*args, [n]), (n,))
            self.assertEqual(tasks.successors(self.tw, self.rows[n], {92123, n}, 1, 89), (92126,))
        for invalid in ([], [92126], [92124, 92125], [True], [90122]):
            self.assertFalse(tasks.successors(*args, invalid))
        self.assertFalse(tasks.successors(self.tw, row, set(), 1, 89, [92124]))

    def run_fenxi(self, pick):
        state, tw = self.state(89), self.tw
        root = fenxi.ensure(state, tw)
        events = []
        while True:
            for npc, line in root['story_bag'].items():
                if line['state'] == fenxi.STATE_CAN_UNLOCK:
                    self.assertEqual(fenxi.unlock_story_line(state, tw, npc)['errcode'], 0)
            tasks.refresh_roles(state, tw)
            available = [k for k, line in root['story_bag'].items() if line['cur_task']]
            if not available:
                break
            npc = available[0]
            if root['selected_npc'] != npc:
                self.assertEqual(fenxi.change_story_line(state, tw, npc)['errcode'], 0)
            tid = tasks.resume_role(state, tw)
            self.assertIsNotNone(tid)
            number = state[tasks.TASKS][tid]['No']
            self.assertNotIn(number, state[tasks.DONE])
            options = sorted(tasks._choices(tw, self.rows[number]))
            chosen = [options[pick]] if options else []
            events.extend(tasks_event['event'] for tasks_event in self.retire(state, number, chosen))
            if number in (92123, 92124, 92125, 92168, 90054, 90122):
                self.assertFalse(tasks.story_view(deepcopy(state), tw)[tasks.DONE])
        self.assertEqual(events.count(fenxi.FENXI_FINISH), 1)
        self.assertEqual(events.count(fenxi.FENXI_FINISH_CHAPTER), 44)
        self.assertEqual(events.count(fenxi.FENXI_FINISH_LINE), 6)
        return state

    def test_fenxi_both_routes_all_six_roles_no_false_completions(self):
        for pick in (0, -1):
            state = self.run_fenxi(pick)
            done = state[tasks.DONE]
            self.assertTrue({92158, 92123, 92126, 90054, 90122, 88022, 88023, 92168} <= done.keys())
            self.assertIn((92124, 92125)[pick], done)
            self.assertNotIn((92125, 92124)[pick], done)
            done[(92125, 92124)[pick]] = True
            with self.assertRaises(FieldError):
                tasks.story_view(state, self.tw)

    def test_taiping_all_six_prerequisites_and_wuqi(self):
        state = self.state(88)
        self.assertFalse(tasks.entries(state, self.tw))
        state['base']['level'] = 89
        self.assertEqual(tasks.entries(state, self.tw), {57: 92158, 58: 88372, 59: 95222})
        self.assertEqual(len(tasks.start_available(state, self.tw)), 2)
        self.assertFalse(tasks.start_available(state, self.tw))
        for _ in range(300):
            active = tasks._active(state[tasks.TASKS])
            if not active:
                break
            n = next(iter(active))
            if n == 88460:
                self.assertEqual(len(set(self.rows[n]['pre_task']) & state[tasks.DONE].keys()), 6)
            self.retire(state, n, sorted(tasks._choices(self.tw, self.rows[n]))[:1])
        self.assertTrue({88460, 95287, 95295} <= state[tasks.DONE].keys())
        self.assertFalse(tasks.story_view(state, self.tw)[tasks.DONE])

    def test_no_duplicate_yiwen_reward_at_finish_and_panel(self):
        world = SimpleNamespace(tw=self.tw)
        state = self.state(128)
        NormalItems.load(self.tw).initialize(state)
        self.assertEqual(yiwen.fetch(state, self.tw, 1), yiwen.FETCH_FAILED)
        state['base']['level'] = 129
        self.assertEqual(yiwen.fetch(state, self.tw, 1), yiwen.FETCH_FAILED)
        state[tasks.DONE][23420] = True
        for n in (True, 2, 3, 4, 106):
            self.assertEqual(yiwen.fetch(state, self.tw, n), yiwen.FETCH_FAILED)
        self.assertEqual(yiwen.fetch(state, self.tw, 1, 14459), yiwen.FETCH_FAILED)
        self.assertEqual(yiwen.fetch(state, self.tw, 1), 0)
        self.assertEqual(yiwen.fetch(state, self.tw, 1), yiwen.FETCH_FAILED)
        self.assertEqual(yiwen.claim(state, world, 1), yiwen.REWARD_FAILED)
        while active := tasks._active(state[tasks.TASKS]):
            n, = active
            if n == 14459:
                self.assertNotIn('reward_table_no', tasks.reward_row(self.tw, self.rows[n]))
            self.retire(state, n)
        self.assertEqual(len(state[tasks.DONE]), 52)
        self.assertEqual(yiwen.claim(state, world, 1), 0)
        self.assertEqual(state['base']['gold'], 50000)
        self.assertEqual([v['No'] for v in state['normal_stuffs_data'].values()
                          if isinstance(v, dict)], [339843])
        restored = deepcopy(state)
        self.assertEqual(yiwen.claim(restored, world, 1), yiwen.ALREADY_PAID)
        self.assertEqual(restored, state)
        self.assertEqual(tasks.story_view(state, self.tw)[tasks.DONE], {23420: True})

    def test_role_cursor_and_yiwen_resume_do_not_accept_skipped_tasks(self):
        state = self.state(89)
        fenxi.unlock_story_line(state, self.tw, 1)
        fenxi.change_story_line(state, self.tw, 1)
        tasks.resume_role(state, self.tw)
        tasks.story_view(state, self.tw)
        key = state[tasks.TASKS][tasks.CURRENT]
        state[tasks.TASKS][key]['No'] = 92123
        with self.assertRaises(FieldError):
            tasks.story_view(state, self.tw)
        state = self.state()
        state[tasks.DONE].update({23420: True, 14281: True})
        self.assertEqual(yiwen.fetch(state, self.tw, 1, 14283), yiwen.FETCH_FAILED)
        self.assertEqual(yiwen.fetch(state, self.tw, 1, 14282), 0)
        self.assertEqual(tasks.story_view(state, self.tw)[tasks.DONE], {23420: True})
        state[tasks.TASKS][yiwen.REWARDS] = {1: True}
        with self.assertRaises(FieldError):
            tasks.story_view(state, self.tw)

    def test_instance_leaves_are_distinct_from_main_and_unknown_reward_is_not_fabricated(self):
        for parent, leaf, scene in ((25270, 25272, 2090), (23412, 23413, 2085)):
            self.assertEqual(tasks.instance_objectives(self.tw, parent, {parent}), (leaf,))
            self.assertEqual(self.rows[leaf]['instance_id'], scene)
            self.assertFalse(tasks.instance_objectives(self.tw, parent, {parent, leaf}))
        row = self.rows[92123]
        self.assertNotIn(row['reward_table_no'], self.tw.rows['rewards'])
        actual = tasks.reward_row(self.tw, row)
        self.assertEqual(actual['gold'], row['gold'])
        self.assertNotIn('reward_table_no', actual)
        self.assertEqual(row['reward_table_no'], 350112)
