"""Real TW late chapter graph, role interlocks, and owner settlement boundaries."""
import asyncio
from collections import deque
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import chapter, chapter_rules as rules, fenxi, p9_branch_quest as yiwen
from hjyy.services import story_engine, tasks
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT, P9_STORY_129, supplement_lock
from hjyy.sync import p9_guanshan
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION, FieldError
from hjyy.sync.schema import View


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

    def test_transfer_rewinds_unfinished_school_path_without_paying_an_anchor_twice(self):
        world = SimpleNamespace(tw=self.tw)
        for old, new, root, taken, current, next_no in (
                (1, 3, 23262, (23263,), 23264, 23265),
                (3, 5, 23310, (23325, 23326), 23327, 23311),
                (4, 10, 23310, (23316,), 23317, 14069),
                (10, 1, 23310, (), 14069, 23321)):
            with self.subTest(old=old, new=new):
                state = self.state()
                state['base'].update(school=new, gold=0)
                prior, = self.rows[root]['pre_task']
                state[tasks.DONE] = {no: True for no in (prior, root, *taken)}
                old_id = chapter._start(state[tasks.TASKS], current)
                tasks.change_school(state, self.tw, old, 0)
                self.assertNotIn(old_id, state[tasks.TASKS])
                self.assertEqual(state[tasks.DONE], {prior: True})
                self.assertEqual(set(tasks._active(state[tasks.TASKS])), {root})
                tasks.award(state, world, self.rows[root])
                self.assertEqual(state['base']['gold'], 0)
                self.retire(state, root)
                self.assertEqual(set(tasks._active(state[tasks.TASKS])), {next_no})
                self.assertEqual(set(state['base'][tasks.PAID_TASKS]), {root, *taken})

    def test_transfer_retains_completed_path_and_only_abandons_school_ring(self):
        from hjyy.services import cycled_tasks as rings
        now = 1767254400
        state = self.state()
        state[rings.CYCLED] = {}
        ring = rings.refresh_day(state, self.tw, now)
        code, n = rings.start(state, self.tw, 1, ring['random_list'][0], now)
        self.assertEqual(code, rings.OK)
        chapter.start_cycle(state, '1', n)
        neutral = chapter._start(state[tasks.TASKS], 23267)
        state[tasks.DONE] = dict.fromkeys((23262, 23263, 23264), True)
        state['base']['school'] = 3
        tasks.change_school(state, self.tw, 1, now)
        self.assertEqual(state['base'][tasks.HISTORY_SCHOOLS], {23263: 1, 23264: 1})
        self.assertEqual(state[tasks.TASKS][tasks.CURRENT], neutral)
        self.assertNotIn('1', state[tasks.TASKS])
        self.assertEqual(state[rings.CYCLED]['1']['ring_task_no'], 0)
        self.assertIn('9', state[rings.CYCLED])
        tasks._validate_main(state, self.tw, set(state[tasks.DONE]), {23267: {}})
        state['base'][tasks.HISTORY_SCHOOLS][23263] = 3
        with self.assertRaises(FieldError):
            tasks._validate_main(state, self.tw, set(state[tasks.DONE]), {23267: {}})

    def test_debate_direct_and_detour_can_only_rejoin_after_finishing_the_chosen_step(self):
        def verify(click, completed, active):
            state = self.state()
            target = {1: 23107, 2: 23106}[click]
            trail = {3099: click}
            self.assertTrue(tasks.valid_debate(self.tw, 23105, [target], trail, []))
            tasks.record_debate(state, self.tw, 23105, trail)
            tasks._validate_choices(self.tw, state[tasks.TASKS], completed, active)

        verify(1, {23105}, {23107: {}})
        verify(2, {23105}, {23106: {}})
        verify(2, {23105, 23106}, {23107: {}})
        verify(2, {23105, 23106, 23107}, {})
        for click, done, pending in (
                (1, {23105, 23106}, {23107: {}}),
                (2, {23105}, {23107: {}}),
                (2, {23105}, {23106: {}, 23107: {}}),
                (2, set(), {23105: {rules.DEBATE: True, rules.AFTER_TASKS: [23106]}, 23106: {}})):
            with self.subTest(click=click, done=done, pending=pending), self.assertRaises(FieldError):
                verify(click, done, pending)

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
        for click, after in ((1, 92124), (2, 92125)):
            self.assertTrue(tasks.valid_debate(self.tw, 92123, [after], {30001: click}, []))
        for target, clicks, after in (([92124], {}, []), ([92124], {30001: 2}, []),
                                      ([92124], {30001: True}, []),
                                      ([92124], {30001: 1, 3078: 1}, []),
                                      ([92125], {30001: 2}, [92124]), ([92125], [], []),
                                      ([92125], {30001: 3}, []), ([92125], {3076: 2}, [])):
            self.assertFalse(tasks.valid_debate(self.tw, 92123, target, clicks, after))
        self.assertTrue(tasks.valid_debate(self.tw, 23061, [-1], {3076: 1, 3077: 2, 3078: 1}, []))
        for trail in ({}, {3076: 1}, {3078: 1}, {3076: 1, 3078: 1}):
            self.assertFalse(tasks.valid_debate(self.tw, 23061, [], trail, []))
        loop = {3156: 2, 3157: 1, 3158: 1, 3159: 1, 3160: 1, 3161: 1, 3162: 1, 3163: 2, 3164: 1}
        self.assertTrue(tasks.valid_debate(self.tw, 23307, [], loop, []))
        loop[3163] = 1
        self.assertFalse(tasks.valid_debate(self.tw, 23307, [], loop, []))
        self.assertTrue(tasks.valid_debate(self.tw, 23195, [], {18000: 1, 18001: 1}, []))
        self.assertFalse(tasks.valid_debate(self.tw, 23195, [], {18000: 2}, []))

    def test_ending_thresholds_and_stored_choices(self):
        # 51003 contributes +1, 51004 -1, and 51005 zero on meter 8.
        for answer, expected in ((1, 23116), (2, 23117), (3, 23115)):
            state = self.state(71)
            for n, clicks in ((23061, {3076: 1, 3077: 1, 3078: min(answer, 2)}),
                              (23069, {3102: min(answer, 2)}), (23114, {3101: answer})):
                tasks.record_debate(state, self.tw, n, clicks)
                state[tasks.DONE][n] = True
            state[tasks.DONE][23071 if answer == 1 else 23070] = True
            tasks.after_finish(state, self.tw, 23114, ())
            self.assertEqual(set(tasks._active(state[tasks.TASKS])), {expected})
            restored = deepcopy(state)
            self.assertNotIn(tasks.CHOICES, tasks.story_view(restored, self.tw)[tasks.TASKS])
            restored[tasks.TASKS][tasks.CHOICES][3102] = 1 if answer != 1 else 2
            with self.assertRaises(FieldError):
                tasks.story_view(restored, self.tw)
            tasks.clear_debate(state, self.tw, 23061)
            self.assertEqual(set(state[tasks.TASKS][tasks.CHOICES]), {3101, 3102})

    def test_actual_school_forks_history_and_level_boundaries(self):
        for school, next_no in enumerate((23321, 23328, 23325, 23316, 23311, *([14069] * 5)), 1):
            candidates = tasks.successors(self.tw, self.rows[23310], {23310}, school, 105)
            self.assertEqual(candidates, (next_no,))
        state = self.state(105)
        state[tasks.DONE][23310] = True
        tasks.after_finish(state, self.tw, 23310, ())
        self.assertEqual(tasks.request_error(state, self.tw, 23321), 0)
        state['base']['school'] = 4
        self.assertEqual(tasks.request_error(state, self.tw, 23321), 4)
        with self.assertRaises(FieldError):
            tasks.story_view(state, self.tw)
        self.assertFalse(tasks.main_frontier(self.tw, {23055: False}, 1, 71))
        self.assertEqual(tasks.main_frontier(self.tw, {23055: True}, 1, 71), [23056])
        self.assertEqual(tasks.main_frontier(self.tw, {23055: True}, 1, 70), [])
        for done, expected in (({23401, 23347}, (23402,)), ({23401, 23349}, (23403,)),
                               ({23401}, ())):
            self.assertEqual(tasks.successors(self.tw, self.rows[23401], done, 1, 129), expected)
        state = self.state(74)
        state[tasks.DONE][25250] = True
        chapter._start(state[tasks.TASKS], 25251)
        self.assertEqual(tasks.request_error(state, self.tw, 25251), 2)

    def test_instances_start_alongside_main_and_must_be_completed(self):
        for parent, leaf, main in ((25270, 25272, 23141), (23412, 23413, 23414)):
            state = self.state()
            state[tasks.DONE][parent] = True
            tasks.after_finish(state, self.tw, parent, ())
            bag = state[tasks.TASKS]
            self.assertEqual(bag[bag[tasks.CURRENT]]['No'], main)
            self.assertEqual(set(tasks._active(bag)), {leaf, main})
            for invalid in (0, False, True, -1):
                state['instance_data'] = {'finished_inst_no': {self.rows[leaf]['instance_id']: invalid}}
                self.assertEqual(tasks.request_error(state, self.tw, leaf, finish=True), 12)
            state['instance_data']['finished_inst_no'][self.rows[leaf]['instance_id']] = 1
            self.assertEqual(tasks.request_error(state, self.tw, leaf, finish=True), 0)
            self.retire(state, leaf)
            self.assertEqual(set(tasks._active(bag)), {main})
            self.assertEqual(bag[bag[tasks.CURRENT]]['No'], main)

    def run_fenxi(self, pick):
        state, tw = self.state(89), self.tw
        root = fenxi.ensure(state, tw)
        events = []
        while True:
            for npc, line in root['story_bag'].items():
                if line['state'] == fenxi.STATE_CAN_UNLOCK:
                    self.assertEqual(tasks.role_request(state, tw, npc, unlock=True)['errcode'], 0)
            tasks.refresh_roles(state, tw)
            available = [k for k, line in root['story_bag'].items() if line['cur_task']]
            if not available:
                break
            npc = available[0]
            if root['selected_npc'] != npc:
                self.assertEqual(tasks.role_request(state, tw, npc)['errcode'], 0)
            tid = tasks.resume_role(state, tw)
            self.assertIsNotNone(tid)
            number = state[tasks.TASKS][tid]['No']
            self.assertNotIn(number, state[tasks.DONE])
            self.assertEqual(tasks.request_error(state, tw, number), 0, number)
            options = sorted(tasks._choices(tw, self.rows[number]))
            chosen = [options[pick]] if options else []
            if number == 92123:
                item = state[tasks.TASKS][tid]
                self.assertEqual(tasks.request_error(state, tw, number, finish=True), 31)
                item[rules.DEBATE], item[rules.AFTER_TASKS] = True, chosen
                tasks.record_debate(state, tw, number, {30001: 1 if pick == 0 else 2})
                self.assertEqual(tasks.request_error(state, tw, number, finish=True), 0)
                tasks.story_view(deepcopy(state), tw)
                forged = deepcopy(state)
                del forged[tasks.TASKS][tasks.CHOICES]
                self.assertEqual(tasks.request_error(forged, tw, number, finish=True), 31)
                with self.assertRaises(FieldError):
                    tasks.story_view(forged, tw)
                forged = deepcopy(state)
                forged[tasks.TASKS][tid][rules.AFTER_TASKS] = [options[-1 if pick == 0 else 0]]
                with self.assertRaises(FieldError):
                    tasks.story_view(forged, tw)
            if number == 90054:
                self.assertIn(90074, state[tasks.DONE])
                self.assertEqual(root['selected_npc'], 6)
                self.assertFalse(self.rows[90054].get('pre_task'))
            events.extend(tasks_event['event'] for tasks_event in self.retire(state, number, chosen))
            if number in (92123, 92124, 92125, 92168, 90054, 90122):
                self.assertFalse(tasks.story_view(deepcopy(state), tw)[tasks.DONE])
        self.assertEqual(events.count(fenxi.FENXI_FINISH), 1)
        self.assertEqual(events.count(fenxi.FENXI_FINISH_CHAPTER), 44)
        self.assertEqual(events.count(fenxi.FENXI_FINISH_LINE), 6)
        return state

    def test_role_panel_may_preselect_but_unselected_actors_cannot_progress(self):
        state = self.state(88)
        self.assertEqual(tasks.role_request(state, self.tw, 6, unlock=True)['errcode'],
                         fenxi.ERR_FENXI_NPC_LOCKED)
        self.assertEqual(tasks.role_request(state, self.tw, 1, unlock=True)['errcode'], 0)
        self.assertEqual(tasks.role_request(state, self.tw, 1)['errcode'], 0)
        self.assertFalse(tasks._active(state[tasks.TASKS]))
        forged = deepcopy(state)
        forged[fenxi.ROOT]['selected_npc'] = 6
        with self.assertRaises(FieldError):
            tasks.story_view(forged, self.tw)
        state['base']['level'] = 89
        tasks.start_available(state, self.tw)
        while 92161 not in state[tasks.DONE]:
            number = state[fenxi.ROOT]['story_bag'][1]['cur_task']
            self.retire(state, number)
        self.assertEqual(tasks.role_request(state, self.tw, 2, unlock=True)['errcode'], 0)
        self.assertEqual(tasks.role_request(state, self.tw, 3, unlock=True)['errcode'], 0)
        result = tasks.role_request(state, self.tw, 2)
        previous = result['cur_task']
        old_id = tasks._active(state[tasks.TASKS])[previous]
        current = tasks.role_request(state, self.tw, 3)['cur_task']
        self.assertEqual(tasks.request_error(state, self.tw, previous), 36)
        self.assertEqual(tasks.request_error(state, self.tw, current), 0)
        tasks.story_view(state, self.tw)
        forged = deepcopy(state)
        forged[tasks.TASKS][tasks.CURRENT] = old_id
        with self.assertRaises(FieldError):
            tasks.story_view(forged, self.tw)
        state = deepcopy(state)
        self.assertEqual(tasks.role_request(state, self.tw, 2)['cur_task'], previous)
        self.assertEqual(state[tasks.TASKS][tasks.CURRENT], old_id)
        self.assertEqual(tasks.request_error(state, self.tw, previous), 0)

    def test_wrong_tea_answer_retries_without_stale_choices_or_rewards(self):
        for answer, branch in (({1093: 2}, 95290), ({1093: 1, 1096: 2}, 95233)):
            state = self.state(89)
            tasks.start_available(state, self.tw)
            while 95231 not in tasks._active(state[tasks.TASKS]):
                n, = (n for n in tasks._active(state[tasks.TASKS]) if self.rows[n]['chapter_no'] == 59)
                self.retire(state, n)
            tasks.record_debate(state, self.tw, 95231, answer)
            self.retire(state, 95231, [branch])
            tasks.story_view(state, self.tw)
            self.retire(state, branch)
            self.assertNotIn(tasks.CHOICES, state[tasks.TASKS])
            self.assertFalse({95231, 95288, branch} & state[tasks.DONE].keys())
            self.assertIn(95288, tasks._active(state[tasks.TASKS]))
            tasks.story_view(state, self.tw)
            self.retire(state, 95288)
            tasks.record_debate(state, self.tw, 95231, {1093: 1, 1096: 1})
            self.retire(state, 95231, [95232])
            self.assertIn(95232, tasks._active(state[tasks.TASKS]))
            tasks.story_view(state, self.tw)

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

    def test_fenxi_final_item_and_bound_reward_are_distinct(self):
        state = self.state(89)
        before = state['base']['exp'] = self.tw.level_start(89)
        normal = NormalItems.load(self.tw)
        normal.initialize(state)
        tasks.award(state, SimpleNamespace(tw=self.tw), self.rows[90122])
        normal.validate(state)
        self.assertEqual(state['base']['gold'], 7000)
        self.assertEqual(state['base']['exp'], before + 2000)
        items = [v for v in state['normal_stuffs_data'].values() if isinstance(v, dict)]
        self.assertEqual({(x['No'], x['wrap_count'], x.get('bind')) for x in items},
                         {(371116, 1, 1), (3391221, 1, None)})

    def test_yiwen_blocks_orphans_gaps_paid_and_wrong_active_rows(self):
        self.assertEqual(len(yiwen.chapters(self.tw)), 51)
        world = SimpleNamespace(tw=self.tw)
        for history in ({23420: False}, {23420: True, 14459: True},
                        {23420: True, 14281: False}, {23420: True, 14281: True, 14283: True}):
            state = self.state()
            state[tasks.DONE] = history
            before = deepcopy(state)
            self.assertEqual(yiwen.fetch(state, self.tw, 1), yiwen.FETCH_FAILED)
            self.assertEqual(yiwen.claim(state, world, 1), yiwen.REWARD_FAILED)
            self.assertEqual(state, before)
            if len(history) > 1:
                with self.assertRaises(FieldError):
                    tasks.story_view(state, self.tw)
        state = self.state()
        state[tasks.DONE][23420] = True
        self.assertEqual(yiwen.fetch(state, self.tw, 1, 14281), yiwen.FETCH_FAILED)
        self.assertEqual(yiwen.fetch(state, self.tw, 1), 0)
        state[tasks.DONE].update(dict.fromkeys(yiwen.chapters(self.tw), True))
        self.assertEqual(yiwen.claim(state, world, 1), yiwen.REWARD_FAILED)
        with self.assertRaises(FieldError):
            tasks.story_view(state, self.tw)


class TaskRoutes(unittest.IsolatedAsyncioTestCase):
    """Run the catalog handlers against owner projections and detached writes."""

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.routes = Registry(catalog=cls.catalog).current.by_name
        cls.schema = CATALOG

    def setup_player(self, number=None, *, level=129, gold=0, school=1):
        state = {'base': dict(level=level, exp=self.tw.level_start(level), school=school, gold=gold),
                 'attr': {'HP': 100}, tasks.TASKS: {}, tasks.DONE: {}}
        NormalItems.load(self.tw).initialize(state)
        p9_guanshan.restore(state)
        scene, pos = 5, (0.0, 0.0, 0.0)
        if number:
            row = self.tw.get('tasks', number)
            state[tasks.DONE].update(dict.fromkeys(row.get('pre_task', ()), True))
            self.tid = chapter._start(state[tasks.TASKS], number)
            scene = (row.get('parallel_universes') or row.get('photo_nav_space')
                     or row.get('task_npc_world') or row.get('target_space') or scene)
            points = story_engine.npc_points(self.tw, scene, row.get('finish_npc_no'))
            pos = (row.get('photo_nav_position') or row.get('target_position')
                   or (points[0] if points else pos))
        props = Properties(1, self.schema, LIVE_VERSION, state)

        async def change_locked(player, op, mutate, *, extra_commit=None):
            # This in-memory fixture covers only tasks without a mail transaction.
            self.assertIsNone(extra_commit)
            with player.actor.properties.edit() as draft:
                result = mutate(draft)
            return SimpleNamespace(revision=player.actor.properties.revision, result=result)

        config = SimpleNamespace(auto_chapter=True, level_cap=129)
        app = SimpleNamespace(db=SimpleNamespace(delivered=AsyncMock()), config=config,
                              gaps=SimpleNamespace(record=Mock()))
        world = self.world = app.world = SimpleNamespace(
            tw=self.tw, app=app, players={}, change_locked=change_locked, flush_owner=AsyncMock())
        session = self.session = SimpleNamespace(
            entity=SimpleNamespace(guid=1, wire_id=b'owner'), state='IN_GAME', app=app,
            reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()), log=Mock(), chapter_interrupt=None)
        body = self.body = SimpleNamespace(spaceno=scene, position=pos, level=level, school=school)
        self.player = world.players[1] = SimpleNamespace(
            actor=SimpleNamespace(properties=props, body=body, guid=1), session=session,
            pending=False, lock=asyncio.Lock(), air=SimpleNamespace(active=False), travel=None,
            view=SimpleNamespace(expired_monsters=set(), private_monsters={}, epoch=1))

    @property
    def props(self):
        return self.player.actor.properties

    def restore(self):
        stored = self.props.snapshot(View.STORE)
        self.assertEqual(stored['base']['school'], self.body.school)
        self.player.actor.properties = Properties(1, self.schema, LIVE_VERSION, stored,
                                                  revision=self.props.revision)

    async def call(self, name, *args):
        self.session.reply.reset_mock()
        self.session.app.gaps.record.reset_mock()
        await self.routes[name].handler(self.session, name, args or (self.tid.encode(),))

    def item(self):
        return self.props.snapshot_root(tasks.TASKS, View.OWNER)[self.tid]

    def test_catalog_signatures_and_client_condition_rows(self):
        for name in (*tasks.EXTRA_REQUESTS, 'rpc_task_activity_do_motion'):
            self.assertEqual(self.routes[name].wire_signatures, ((1, ()),))
            self.assertEqual(self.catalog.by_name[name].sampled_arities, ((1, 0),))
        rows = self.tw.rows['tasks'].values()
        self.assertEqual(sum(tasks.PHOTO in tasks.extra_requirements(r) for r in rows), 30)
        self.assertEqual(sum(tasks.PARTNER in tasks.extra_requirements(r) for r in rows), 9)
        self.assertFalse(any(r.get(k) for r in rows for k in ('task_fashion', 'player_type',
                                                               'interact_npc_no')))
        for n in (88376, 88377, 88378, 88379, 88380):
            self.assertIn(tasks.ACCESS, tasks.extra_requirements(self.tw.get('tasks', n)))

    async def test_six_ui_tasks_cannot_skip_misreport_or_repeat(self):
        for number in (15798, 15843, 15844, 15858, 15898, 87425):
            with self.subTest(number=number):
                self.setup_player(number)
                self.assertEqual(self.props.snapshot_root('base', View.STORE)['school'], 1)
                await self.call('finish_task')
                self.session.reply.assert_awaited_once_with(
                    'finish_task_back', False, 35, {'task_no': number}, self.tid)
                await self.call(tasks.ACCESS, b'f' * 24)
                await self.call('finish_task_task_photo')
                await self.call('task_try_finish_task_fashion')
                await self.call('task_try_finish_player_type')
                await self.call('rpc_task_finish_interact_npc')
                if number != 87425:
                    scene, self.body.spaceno = self.body.spaceno, 74
                    await self.call(tasks.ACCESS)
                    self.body.spaceno = scene
                self.assertEqual(self.props.revision, 0)
                await self.call(tasks.ACCESS)
                self.assertIs(self.item()[tasks.ACCESS], True)
                self.session.reply.assert_awaited_once_with(
                    'task_event_from_server', self.tid, {'task_no': number}, chapter.MODIFY, [tasks.ACCESS])
                self.restore()
                await self.call(tasks.ACCESS)
                self.assertEqual(self.props.revision, 1)
                await self.call('finish_task')
                self.assertIs(self.props.snapshot_root(tasks.DONE, View.OWNER)[number], True)
                self.assertIn(self.tw.get('tasks', number)['post_task'][0],
                              tasks._active(self.props.snapshot_root(tasks.TASKS, View.OWNER)))
                await self.call('finish_task')
                self.assertEqual(self.props.revision, 2)

    async def test_token_payment_survives_lost_reply_cancel_and_repeat(self):
        for number, cost, level in ((2760, 300, 20), (23305, 10000, 105)):
            with self.subTest(number=number):
                self.setup_player(number, gold=cost - 1, level=level)
                await self.call('finish_task')
                self.session.reply.assert_awaited_once_with(
                    'finish_task_back', False, 65, {'task_no': number}, self.tid)
                await self.call(tasks.TOKEN)
                self.assertEqual(self.props.revision, 0)
                self.setup_player(number, gold=2 * cost, level=level)
                self.player.pending = True
                await self.call(tasks.TOKEN)
                self.player.pending = False
                location, self.body.position = self.body.position, (0.0, 0.0, 0.0)
                await self.call(tasks.TOKEN)
                self.body.position = location
                self.assertEqual(self.props.revision, 0)
                self.world.flush_owner.side_effect = OSError('lost ack')
                with self.assertRaises(OSError):
                    await self.call(tasks.TOKEN)
                self.world.flush_owner.side_effect = None
                self.restore()
                self.assertIs(self.item()[tasks.TOKEN], True)
                self.assertEqual(self.props.snapshot_root('base', View.STORE)['gold'], cost)
                await self.call('abandon_task')
                self.session.reply.assert_awaited_once_with(
                    'abandon_task_back', False, chapter.CANNOT_ABANDON, {'task_no': number}, False)
                await self.call(tasks.TOKEN)
                self.assertEqual(self.props.revision, 1)
                await self.call('try_finish_task_event' if number == 2760 else 'finish_npc_dialog')
                await self.call('finish_task')
                self.assertTrue(self.props.snapshot_root(tasks.DONE, View.OWNER)[number])
                self.assertEqual(self.props.snapshot_root('base', View.OWNER)['gold'],
                                 cost + self.tw.get('tasks', number)['gold'])
                await self.call(tasks.TOKEN)
                self.assertEqual(self.props.revision, 3)

    async def test_main_position_animation_and_poetry_advance_from_real_points(self):
        self.setup_player(23056, level=71)
        self.body.spaceno = 21
        await self.call('finish_task_position')
        self.assertEqual(self.props.revision, 0)
        self.body.spaceno = 5
        await self.call('finish_task_position')
        self.restore()
        await self.call('finish_task')
        self.session.reply.assert_awaited_once_with('task_play_finish_animation', {'task_no': 23056})
        await self.call('finish_task_animation')
        await self.call('finish_task')
        self.assertIn(25150, tasks._active(self.props.snapshot_root(tasks.TASKS, View.OWNER)))
        self.setup_player(14089, school=1)
        await self.call('finish_task_poetry')
        self.assertEqual(self.props.revision, 0)
        await self.call('finish_task')
        self.session.reply.assert_awaited_once_with(
            'finish_task_back', False, 4, {'task_no': 14089}, self.tid)
        for number in (14089, 50288, 23100, 25251):
            self.setup_player(number, school=4)
            await self.call('finish_task')
            self.session.reply.assert_awaited_once_with(
                'finish_task_back', False, 30, {'task_no': number}, self.tid)
            self.player.air.active = True
            await self.call('finish_task_poetry')
            self.player.air.active = False
            scene, self.body.spaceno = self.body.spaceno, 74
            await self.call('finish_task_poetry')
            self.assertEqual(self.props.revision, 0)
            self.body.spaceno = scene
            await self.call('finish_task_poetry')
            self.restore()
            self.assertIs(self.item()[tasks.POETRY], True)
            await self.call('finish_task_poetry')
            self.assertEqual(self.props.revision, 1)
            if number == 14089:
                await self.call('finish_npc_dialog')
            await self.call('finish_task')
            self.assertTrue(self.props.snapshot_root(tasks.DONE, View.OWNER)[number])

    async def test_photo_is_a_count_and_activity_motion_cannot_mark_it(self):
        self.setup_player(35083, level=19)
        motion = 'rpc_task_activity_do_motion'
        for payload in ({b'motion_id': 40, b'if_couple': 1}, {'motion_id': 8, 'if_couple': False}):
            await self.call(motion, payload)
            self.session.reply.assert_not_awaited()
            self.session.app.gaps.record.assert_not_called()
        for payload in ({b'motion_id': True, b'if_couple': 0},
                        {'motion_id': 8, 'if_couple': 2}, {'motion_id': 8}, [8, False]):
            await self.call(motion, payload)
            self.session.app.gaps.record.assert_called_once()
        point = self.body.position
        self.body.position = (point[0], point[1] + 86, point[2])
        await self.call('finish_task_task_photo')
        self.body.position = point
        self.body.spaceno = 5
        await self.call('finish_task_task_photo')
        self.assertEqual(self.props.revision, 0)
        self.body.spaceno = 17
        await self.call('finish_task_task_photo')
        self.restore()
        self.assertIs(type(self.item()[tasks.PHOTO]), int)
        self.assertEqual(self.item()[tasks.PHOTO], 1)
        await self.call('finish_task_task_photo')
        self.assertEqual(self.props.revision, 1)

    async def test_player_interaction_requires_real_mentor_team_scene_and_range(self):
        self.setup_player(21106)
        interaction = 'task_finish_avatar_interactive'
        await self.call(interaction)
        self.assertEqual(self.props.revision, 0)
        with self.props.edit() as draft:
            draft['mentor'] = {'my_master': b'master'}
        master = Properties(2, self.schema, LIVE_VERSION, {
            'mentor': {'my_students': {b'owner': 0}}, 'attr': {'HP': 100}})
        body = SimpleNamespace(spaceno=self.body.spaceno, position=(9.0, 0.0, 0.0))
        other = SimpleNamespace(actor=SimpleNamespace(properties=master, body=body), pending=False)
        party = object()
        self.world.teams = SimpleNamespace(active=lambda pid: other if pid == b'master' else None,
                                           by_member={b'owner': party})
        await self.call(interaction)
        self.world.teams.by_member[b'master'] = party
        await self.call(interaction)
        body.spaceno = 74
        body.position = self.body.position
        await self.call(interaction)
        self.assertEqual(self.props.revision, 1)
        body.spaceno = self.body.spaceno
        await self.call(interaction)
        self.assertIs(self.item()[tasks.PARTNER], True)
        self.restore()
        await self.call(interaction)
        self.assertEqual(self.props.revision, 2)

    async def test_yiwen_routes_entry_resume_full_bag_and_receipt_loss(self):
        self.setup_player()
        fetch, claim = 'task_fetch_yiwen', 'task_get_yiwen_finish_reward'
        await self.call(fetch, 1)
        self.session.reply.assert_awaited_once_with(fetch + '_back', yiwen.FETCH_FAILED)
        with self.props.edit() as draft:
            draft[tasks.DONE][23420] = True
        self.world.app.config.level_cap = 128
        await self.call(fetch, 1)
        self.session.reply.assert_awaited_once_with(fetch + '_back', yiwen.FETCH_FAILED)
        self.world.app.config.level_cap = 129
        await self.call(fetch, 1)
        self.session.reply.assert_any_await(fetch + '_back', 0)
        self.restore()
        await self.call(fetch, 1)
        self.session.reply.assert_awaited_once_with(fetch + '_back', yiwen.FETCH_FAILED)
        with self.props.edit() as draft:
            draft[tasks.DONE][14281] = True
            draft[tasks.TASKS].clear()
        await self.call(fetch, 1, 14459)
        self.session.reply.assert_awaited_once_with(fetch + '_back', yiwen.FETCH_FAILED)
        await self.call(fetch, 1, 14282)
        self.session.reply.assert_any_await(fetch + '_back', 0)
        await self.call(claim, 1)
        self.session.reply.assert_awaited_once_with(claim + '_back', yiwen.REWARD_FAILED)
        normal = NormalItems.load(self.tw)
        with self.props.edit() as draft:
            draft[tasks.DONE].update(dict.fromkeys(yiwen.chapters(self.tw), True))
            draft[tasks.TASKS].clear()
            normal.grant(draft, 371116, normal.slots)
        before = self.props.snapshot(View.STORE)
        await self.call(claim, 1)
        self.session.reply.assert_awaited_once_with(claim + '_back', yiwen.REWARD_FAILED)
        self.assertEqual(self.props.snapshot(View.STORE), before)
        with self.props.edit() as draft:
            bag = draft['normal_stuffs_data']
            del bag[next(key for key in bag if key != 'capacity')]
        self.session.reply.side_effect = OSError('lost ack')
        with self.assertRaises(OSError):
            await self.call(claim, 1)
        self.session.reply.side_effect = None
        self.restore()
        after = self.props.snapshot(View.STORE)
        self.assertEqual(after[tasks.TASKS][yiwen.REWARDS], {1: True})
        self.assertEqual(after['base']['gold'], 50000)
        self.assertEqual(sum(item['No'] == 339843 for item in after['normal_stuffs_data'].values()
                             if isinstance(item, dict)), 1)
        await self.call(claim, 1)
        self.session.reply.assert_awaited_once_with(claim + '_back', yiwen.ALREADY_PAID)
        self.assertEqual(self.props.snapshot(View.STORE), after)
