"""TW 63.1.1.79 school XP and the five Jinling target routes. server-only draft."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from hjyy.services import chapter, chapter_rules as rules, level_cap, p8_mingge as character
from hjyy.services import p9_jianghu_adventure as adventure, shop, story_engine as story
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError
from hjyy.sync.p8_mingge import defaults


class Bridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.rows = cls.tw.rows['tasks']
        cls.trap = cls.tw.get('spaces.s7.trap', 16)
        cls.point = cls.tw.get('spaces.s7.npc', 198)['position']
        cls.now = 1798171200

    def setUp(self):
        self.world = SimpleNamespace(tw=self.tw, app=SimpleNamespace(config=SimpleNamespace(level_cap=129)))

    def opening(self, school):
        route = list(rules.route(self.tw, school))
        while route[-1] != 6020:
            row = self.rows[route[-1]]
            branches = sorted(story.valid_debate_branches(self.tw, row.get('ques_argue_no')))
            chosen = next((branch for branch in branches if branch), None)
            candidates = story.next_candidates(self.tw, school, route, row, chosen, level=11)
            if not candidates:
                candidates = story.next_candidates(self.tw, school, route, level=11)
            self.assertTrue(candidates, (school, route[-1]))
            self.assertNotIn(candidates[0], route)
            route.append(candidates[0])
        return route

    def test_all_nine_school_endings_and_real_level_thresholds(self):
        endings = {n for n, row in self.rows.items() if row.get('bottom_exp')}
        self.assertEqual(endings, {2373, 2483, 4070, 14058, 14116, 15446, 19271, 42408, 80256})
        self.assertEqual(self.tw.get('task_bottom_exp', 1)['bottom_exp'], 3300)
        self.assertEqual([self.tw.level_start(n) for n in (9, 10, 11)], [3600, 4500, 5500])
        for school in self.tw.rows['xinshou_info']:
            with self.subTest(school=school):
                route = self.opening(school)
                endings.remove(route[-2])
                total = sum(self.rows[n].get('exp', 0) for n in route[:-2])
                base = dict(school=school, exp=total, level=self.tw.level_for_exp(total))
                state = dict(base=base)
                chapter.award_story(state, self.world, self.rows[route[-2]])
                self.assertEqual((base['level'], base['exp']), (8, 3300))
                chapter.award_story(state, self.world, self.rows[6020])
                self.assertEqual((base['level'], base['exp']), (9, 3600))
                self.assertTrue(story.justify_history(self.tw, school, route))
                for level, expected in ((9, [6002]), (10, [6002]), (11, [2730]), (129, [2730])):
                    for row in (self.rows[6020], None):
                        self.assertEqual(story.next_candidates(self.tw, school, route, row,
                                                               level=level), expected)
                self.assertEqual(story.next_candidates(self.tw, school, route + [6002], level=11), [2730])
        self.assertFalse(endings)

    def test_floor_after_regular_payout_never_downgrades_or_breaks_seal(self):
        row = self.rows[4070]
        for xp, cap, expected in ((0, 129, 3300), (3300, 129, 3300 + row['exp']),
                                  (0, 7, level_cap.exp_ceiling(self.tw, 7))):
            self.world.app.config.level_cap = cap
            base = dict(school=2, exp=xp, level=self.tw.level_for_exp(xp))
            chapter.award_story({'base': base}, self.world, row)
            self.assertEqual((base['exp'], base['level']), (expected, self.tw.level_for_exp(expected)))

    def guide(self):
        state = dict(base=dict(school=2, exp=3600, level=9, gold=0), tasks_data={}, character=defaults(),
                     tasks_finish_map=dict.fromkeys(self.opening(2), True))
        chapter._start(state[chapter.TASKS], 6002)
        NormalItems.load(self.tw).initialize(state)
        chapter.validate_offer(state, self.tw)
        return state

    def enter(self):
        state = self.guide()
        name, event = adventure.observe(state, self.tw, 7, self.point, self.now)
        self.assertEqual(name, 'adventure_do_event')
        self.assertEqual(event, dict(event=1, errcode=0, data=dict(idx=8, is_xingge_shuxing=True)))
        chapter.validate_offer(state, self.tw)
        return state

    def close(self, state):
        return adventure.close_selection(state, self.world, 7, self.point, self.now)

    def test_trap_requires_active_task_real_scene_height_radius_and_one_edge(self):
        self.assertEqual((self.trap['news_no'], self.trap['is_loaded']), (40001, 1))
        x, y, z = self.trap['position']
        for scene, point in ((10, self.point), (7, (x, y + self.trap['height'] + 1, z)),
                             (7, (x + self.trap['radius'] + 1, y, z))):
            self.assertIsNone(adventure.observe(self.guide(), self.tw, scene, point, self.now))
        for mutate in (lambda s: s[chapter.TASKS].clear(), lambda s: s['base'].update(level=8),
                       lambda s: s[chapter.FINISHED].pop(6020)):
            state = self.guide()
            mutate(state)
            self.assertIsNone(adventure.observe(state, self.tw, 7, self.point, self.now))
        state = self.enter()
        self.assertIsNone(adventure.observe(state, self.tw, 7, self.point, self.now + 1))
        self.assertIsNone(adventure.observe(state, self.tw, 7, self.rows[6020]['target_position'], self.now + 2))
        self.assertIsNone(adventure.observe(state, self.tw, 7, self.point, self.now + 3))
        self.assertIsNone(adventure.confirm(state, self.tw, 8, 1, self.now))

    def test_no_early_selection_or_finish_or_reroll_or_sealed_payout(self):
        state = self.guide()
        self.assertNotEqual(character.confirm_yushe(state, self.tw, 1)['error_code'], 0)
        self.assertNotEqual(character.finish_new_progress(state, self.tw)['error_code'], 0)
        state = self.enter()
        before = deepcopy(state)
        for idx in (True, 0, 6, 139):
            self.assertNotEqual(character.confirm_yushe(state, self.tw, idx)['error_code'], 0)
        self.assertIsNone(self.close(state))
        self.assertEqual(before, state)
        self.assertEqual(character.confirm_yushe(state, self.tw, 1)['error_code'], 0)
        before = deepcopy(state)
        self.assertNotEqual(character.confirm_zidingyi(state, self.tw, '', 2)['error_code'], 0)
        self.assertIsNone(adventure.close_selection(state, self.world, 10, self.point, self.now))
        self.world.app.config.level_cap = 9
        self.assertIsNone(self.close(state))
        self.assertEqual(before, state)

    def test_presets_custom_target_and_idempotent_completion(self):
        choices = {1: 178, 2: 179, 3: 181, 4: 182, 5: 180}
        self.assertEqual(adventure.presets(self.tw), choices)
        for tid, idx in choices.items():
            with self.subTest(tid=tid):
                state = self.enter()
                if tid == 5:
                    self.assertNotEqual(character.confirm_zidingyi(
                        state, self.tw, self.tw.get('character_yushe_data', 1)['name'], tid)['error_code'], 0)
                    response = character.confirm_zidingyi(state, self.tw, '遊歷江湖', tid)
                else:
                    response = character.confirm_yushe(state, self.tw, tid)
                self.assertEqual(response['error_code'], 0)
                _, actual, key = self.close(state)
                self.assertEqual(actual, idx)
                self.assertEqual(state[chapter.TASKS][key]['No'], self.tw.get('adventure', idx)['add_task_no'])
                self.assertEqual((state['base']['level'], state['base']['exp']), (10, 4500))
                self.assertEqual(state['base']['gold'], self.rows[6002]['gold'])
                character.finish_new_progress(state, self.tw)
                chapter.validate_offer(state, self.tw)
                before = deepcopy(state)
                self.assertIsNone(self.close(state))
                character.finish_new_progress(state, self.tw)
                self.assertNotEqual(character.confirm_zidingyi(state, self.tw, '', 2)['error_code'], 0)
                self.assertEqual(before, state)
                state['character']['targets'] = []
                with self.assertRaises(FieldError):
                    chapter.validate_offer(state, self.tw)

    def test_all_64_references_and_ten_paths_use_the_real_quest_graph(self):
        graphs, reverse = adventure._catalog(self.tw)
        total, unique = 0, set()
        for tid, idx in adventure.presets(self.tw).items():
            target = self.tw.get('character_yushe_data', tid)
            chain = self.tw.get('adventure_tasks', idx)['task_nos']
            total += len(chain)
            unique.update(chain)
            graph = graphs[idx]
            self.assertEqual(set(chain), graph.keys())
            self.assertEqual(set(chain), set(target['task_list']) & self.rows.keys())
            for no in chain:
                self.assertEqual(reverse[no], idx)
                row = self.rows[no]
                self.assertEqual((row['task_type'], row['open_level']), (5, 10))
                if row.get('kill_special_monsters_no'):
                    self.assertTrue(all(n in self.tw.rows['monsters'] for n in rules.quotas(row)))
                if row.get('task_play_finish'):
                    self.assertEqual(row['task_play_finish_param'], (target['face_character'],))
                if row.get('seller_stuff_no'):
                    good, = row['seller_stuff_no']
                    self.assertEqual(self.tw.get('stuff_items', good)['face_id'], target['face_character'])
            gains = []
            def follow(number, seen, xp):
                self.assertNotIn(number, seen)
                xp += self.rows[number].get('exp', 0)
                if not graph[number]:
                    self.assertEqual(self.tw.get('character_yushe_finish', number)['yushe_target'], (tid,))
                    gains.append(xp)
                for child in graph[number]:
                    follow(child, seen | {number}, xp)
            follow(target['task_list'][0], set(), 0)
            self.assertEqual(gains, [1000, 1000])
        self.assertEqual((total, len(unique)), (64, 57))

    def test_wrong_npc_mid_route_and_unearned_exchange_rejected(self):
        state = self.enter()
        character.confirm_yushe(state, self.tw, 1)
        _, _, key = self.close(state)
        before = deepcopy(state)
        self.assertIsNone(adventure.progress(state, self.tw, 7, self.point, 'finish_npc_dialog', key))
        body = SimpleNamespace(spaceno=7, position=self.tw.get('spaces.s7.npc', 394)['position'])
        self.assertEqual(shop.buy(state, NormalItems.load(self.tw), 347, 1, self.now, body=body), shop.FORBIDDEN)
        self.assertEqual(state, before)
        state[chapter.TASKS][key]['No'] = 14800
        with self.assertRaises(FieldError):
            chapter.validate_offer(state, self.tw)

    def advance_to(self, tid, stop):
        """Walk a real prefix up to the objective under test, taking the other fork."""
        state = self.enter()
        character.confirm_yushe(state, self.tw, tid)
        self.close(state)
        tasks = state[chapter.TASKS]
        while True:
            key = tasks[chapter.CURRENT]
            no = tasks[key]['No']
            if no == stop:
                return state, key
            row = self.rows[no]
            for goal in rules.requirements(self.tw, row):
                args = ()
                if goal == rules.DEBATE:
                    scene = row['ques_npc_spaceno']
                    pos, = story.npc_points(self.tw, scene, row['ques_npc_no'])
                    args = (list(max(story.valid_debate_branches(self.tw, row['ques_argue_no']))), {}, [])
                elif goal == rules.DIALOG:
                    scene = row['task_npc_world']
                    pos, = story.npc_points(self.tw, scene, row['finish_npc_no'])
                elif goal == rules.DESTINATION:
                    scene, pos = row['target_space'], row['target_position']
                else:
                    self.fail((no, goal))
                method = next(k for k, v in rules.REQUESTS.items() if v == goal)
                self.assertIsNotNone(adventure.progress(state, self.tw, scene, pos, method, key, *args))
            self.assertIsNotNone(adventure.progress(state, self.tw, scene, pos, 'finish_task', key))
            chapter.validate_offer(state, self.tw)

    def test_debate_cannot_select_another_route_or_replace_a_saved_choice(self):
        state, key = self.advance_to(1, 14797)
        pos, = story.npc_points(self.tw, 7, self.rows[14797]['ques_npc_no'])
        submit = lambda no: adventure.progress(state, self.tw, 7, pos, 'finish_task_debate', key, [no], {}, [])
        self.assertIsNone(submit(14808))
        self.assertIsNotNone(submit(14799))
        self.assertIsNone(submit(14798))
        chapter.validate_offer(state, self.tw)
        adventure.progress(state, self.tw, 7, pos, 'finish_task', key)
        self.assertEqual(state[chapter.TASKS][state[chapter.TASKS][chapter.CURRENT]]['No'], 14799)
        state['p9_jianghu_state']['choice'][14797] = 14798
        with self.assertRaises(FieldError):
            chapter.validate_offer(state, self.tw)

    def test_kill_quota_requires_all_three_private_monsters(self):
        state, key = self.advance_to(1, 14800)
        row = self.rows[14800]
        scene, pos = row['special_monsters_world'], row['special_monsters_pos'][0][0]
        monster, = row['kill_special_monsters_no']
        self.assertFalse(chapter.on_kill(state, self.tw, monster, task_id=None, scene=scene))
        self.assertFalse(chapter.on_kill(state, self.tw, monster, task_id=key, scene=10))
        for _ in range(3):
            self.assertIsNone(adventure.progress(state, self.tw, scene, pos, 'finish_task', key))
            self.assertTrue(chapter.on_kill(state, self.tw, monster, task_id=key, scene=scene))
        self.assertFalse(chapter.on_kill(state, self.tw, monster, task_id=key, scene=scene))
        self.assertIsNotNone(adventure.progress(state, self.tw, scene, pos, 'finish_task', key))
        self.assertIsNone(adventure.progress(state, self.tw, scene, pos, 'finish_task', key))
        chapter.validate_offer(state, self.tw)

    def test_quiz_uses_the_question_speaker_and_discrete_ratio(self):
        state, key = self.advance_to(5, 14821)
        row = self.rows[14821]
        speaker, = story.npc_points(self.tw, row['ques_npc_spaceno'], row['ques_npc_no'])
        for point, ratio in ((self.point, 1.0), (speaker, 0.55), (speaker, True), (speaker, float('nan'))):
            self.assertIsNone(adventure.progress(state, self.tw, 7, point, 'finish_task_normal_question',
                                                 key, ratio))
        self.assertIsNotNone(adventure.progress(state, self.tw, 7, speaker, 'finish_task_normal_question',
                                                key, 0.8))
        self.assertIsNotNone(adventure.progress(state, self.tw, 7, speaker, 'finish_task', key))
        chapter.validate_offer(state, self.tw)

    def test_face_exchange_requires_the_right_merchant_and_equipment_requires_ownership(self):
        state, key = self.advance_to(1, 14800)
        tasks = state[chapter.TASKS]
        row = self.rows[14800]
        for monster, quota in rules.quotas(row).items():
            for _ in range(quota):
                chapter.on_kill(state, self.tw, monster, task_id=key, scene=7)
        adventure.progress(state, self.tw, 7, row['special_monsters_pos'][0][0], 'finish_task', key)
        for number in (14801, 14802):
            key = tasks[chapter.CURRENT]
            pos, = story.npc_points(self.tw, 7, self.rows[number]['finish_npc_no'])
            adventure.progress(state, self.tw, 7, pos, 'finish_npc_dialog', key)
            adventure.progress(state, self.tw, 7, pos, 'finish_task', key)
        key = tasks[chapter.CURRENT]
        bag = NormalItems.load(self.tw)
        body = SimpleNamespace(spaceno=7, position=pos)
        before = deepcopy(state)
        self.assertIsNone(adventure.progress(state, self.tw, 7, pos, 'finish_task', key))
        self.assertEqual(shop.buy(state, bag, 347, 1, self.now, body=body), shop.FORBIDDEN)
        body.position = self.tw.get('spaces.s7.npc', 394)['position']
        self.assertEqual(shop.buy(state, bag, 348, 1, self.now, body=body), shop.FORBIDDEN)
        self.assertEqual(shop.buy(state, bag, 347, 2, self.now, body=body), shop.FORBIDDEN)
        self.assertEqual(before, state)
        self.assertEqual(shop.buy(state, bag, 347, 1, self.now, body=body), shop.OK)
        self.assertEqual(shop.buy(state, bag, 347, 1, self.now, body=body), shop.LIMIT)
        self.assertIsNotNone(adventure.progress(state, self.tw, 7, body.position, 'finish_task', key))
        key = tasks[chapter.CURRENT]
        self.assertEqual(tasks[key]['No'], 14804)
        self.assertNotEqual(character.equip_face(state, self.tw, 1, 1)['error_code'], 0)
        self.assertIsNone(adventure.progress(state, self.tw, 7, body.position, 'finish_task_gameplay', key, 20))
        self.assertIsNone(adventure.progress(state, self.tw, 7, body.position, 'finish_task', key))
        chapter.validate_offer(state, self.tw)
