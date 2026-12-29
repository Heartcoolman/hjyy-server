"""TW 63.1.1.79. Exercise the full archived routes without client or save access."""
from collections import defaultdict
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch

from hjyy.services import (b1_bag_daily as bag, chapter_rules as rules, day_play, level_cap,
                           mall, miwen, piaomiaolu as pm, shop, signin, story_engine as story)
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync import daily, piaomiaolu
from hjyy.sync.live import FieldError
from tests.unit.test_generic_main_story import ancestor_done, position_for_objective


def timestamp(month, day, hour=5):
    return int(datetime(2026, month, day, hour, tzinfo=day_play.TZ).timestamp())


class Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def route(self, first, end):
        # Walk post_task and debate_idx terminals independently of the
        # server's inverse pre_task index. Every node must reach the join.
        pending, seen = [first], set()
        incoming = defaultdict(set)
        while pending:
            number = pending.pop()
            if number in seen or number == end:
                continue
            seen.add(number)
            row = self.tw.get('tasks', number)
            self.assertEqual((row['no'], row['task_type']), (number, 1))
            edges = set(row.get('post_task', ()))
            if question := row.get('ques_argue_no'):
                choices = story.valid_debate_branches(self.tw, question)
                self.assertTrue(choices, number)
                for branch in choices:
                    edges.update(branch)
            for target in edges:
                incoming[target].add(number)
            pending.extend(edges)
        pending, reached = [end], {end}
        while pending:
            parents = incoming[pending.pop()] - reached
            pending.extend(parents)
            reached.update(parents)
        self.assertFalse(seen - reached)
        return seen

    def test_all_opening_and_chapter_two_edges_goals_and_destinations(self):
        tw = self.tw
        starts = tw.get('tasks', rules.END)['post_task']
        seen = set()
        for school in tw.rows['school_show']:
            first, = [n for n in starts if school in tw.get('tasks', n)['school_no']]
            path = self.route(first, 6020)
            self.assertTrue(all(school in tw.get('tasks', n).get('school_no', (school,))
                                for n in path))
            seen.update(path)
        self.assertEqual(len(seen), 577)
        second = self.route(2730, 2643)
        self.assertEqual(second, {n for n, row in tw.rows['tasks'].items()
                                  if row.get('task_type') == 1 and row.get('chapter_no') == 2})
        for number in sorted(seen | second | {6020}):
            row = tw.get('tasks', number)
            if scene := row.get('parallel_universes') or row.get('fetch_space_no'):
                self.assertEqual(story.transfer_target(tw, row)[0], scene)
            if scene := row.get('finish_space_no'):
                self.assertEqual(story.finish_transfer_target(tw, row)[0], scene)
            for key in rules.requirements(tw, row):
                if key == rules.KILLS:
                    self.assertIn(row['special_monsters_world'], tw.rows['scene_info'])
                    self.assertLessEqual(rules.quotas(row).keys(), tw.rows['monsters'].keys())
                if key not in (rules.DIALOG, rules.EVENT, rules.ENTERED, rules.DESTINATION,
                               rules.FOLLOW, rules.DEBATE):
                    continue
                scene, point = position_for_objective(tw, row, key)
                if not scene and key == rules.DIALOG:
                    point, scene = rules.destination(tw, row, key)
                if not scene and key == rules.DEBATE:
                    self.assertNotIn('ques_npc_no', row)  # A UI choice with no NPC target.
                    continue
                self.assertIn(scene, tw.rows['scene_info'], number)
                self.assertTrue(rules.in_range(tw, row, key, scene, point), (number, key))

    def test_inserted_step_does_not_get_skipped_or_replayed_on_recovery(self):
        done = ancestor_done(self.tw, 8, 42377)

        def resume(history):
            return story.next_candidates(self.tw, 8, history, level=30)

        self.assertEqual(resume(done), [42466])
        self.assertEqual(resume(done | {42466}), [42378])
        old = done | {42378}
        self.assertTrue(story.justify_history(self.tw, 8, old))
        self.assertEqual(resume(old), [42379])

    def test_implicit_dialog_inherits_the_speaker_not_an_unrelated_map(self):
        for number, scene in ((14113, 17), (14052, 12)):
            row = self.tw.get('tasks', number)
            point, inferred = rules.destination(self.tw, row, rules.DIALOG)
            self.assertEqual(inferred, scene)
            self.assertFalse(rules.in_range(self.tw, row, rules.DIALOG, 7, point))
        # The fetch position in a different world cannot replace the chosen entrance.
        row = self.tw.get('tasks', 2430)
        target = self.tw.get('tasks', 6020)['target_space']
        self.assertEqual(story.transfer_target(self.tw, row, target)[1],
                         self.tw.get('scene_info', target)['entrance'])

    def test_persisted_debate_is_tied_to_the_question(self):
        row = self.tw.get('tasks', 2733)
        item = dict(No=row['no'], state=3, finish_debate=True, after_task_nos=[2734])
        rules.validate(self.tw, item, row)
        for branch in ([], [2736], [2734, 2735]):
            with self.assertRaises(FieldError):
                rules.validate(self.tw, dict(item, after_task_nos=branch), row)
        del item[rules.DEBATE]
        with self.assertRaises(FieldError):
            rules.validate(self.tw, item, row)

    def test_all_piaomiaolu_chapters_and_weekly_rollback(self):
        tw = self.tw
        ruleset = pm.load_rules(tw)
        stages, scenes = set(), set()
        for chapter, row in tw.rows['piaomiaolu_boss'].items():
            self.assertEqual(len(row['stage_list']), len(row['first_award']))
            self.assertEqual(len(row['stage_list']), len(row['daily_award']))
            for reward in (*row['first_award'], *row['daily_award']):
                self.assertIn(reward, tw.rows['rewards'])
            for number in (*row['stage_list'], row['boss_instance_no']):
                task = tw.get('tasks', number)
                scene = tw.get('npcs', task['task_entrance_npc_no'])['instance_id']
                self.assertEqual(tw.get('scene_info', scene)['space_type'], 20)
                self.assertNotIn(scene, scenes)
                scenes.add(scene)
                if row['boss_level'] <= level_cap.HARD_CAP:
                    self.assertTrue(pm.scene_ready(tw, scene))
                    self.assertEqual(ruleset.routes.scenes[scene], number)
                else:
                    self.assertNotIn(scene, ruleset.routes.scenes)
            stages.update(row['stage_list'])
        self.assertEqual((len(scenes), len(stages), len(ruleset.routes.stages)), (36, 31, 21))
        root = piaomiaolu.defaults()
        monday = timestamp(3, 2)
        root['ins_finish_today'][100] = monday - 1
        state = {pm.ROOT: root, 'base': {'level': ruleset.open_level}}
        number = ruleset.routes.stages[100]
        self.assertEqual(pm.owed(ruleset, state, number, 100, monday - 1), (None, 0))
        root['ins_finish_before'][100] = monday - 1
        pm.prune(root, monday)
        self.assertFalse(root['ins_finish_today'])
        self.assertEqual(pm.accept_error(ruleset, root, 61, 100, monday - 1), pm.ERR_NUM_LIMIT)
        self.assertEqual(pm.accept_error(ruleset, root, 61, 100, monday), pm.ERR_OK)
        self.assertEqual(pm.owed(ruleset, state, number, 100, monday),
                         (ruleset.chapters[1].repeat_rewards[0], 0))

    def test_limited_login_deadline_cooldown_and_daily_rebate(self):
        tw = self.tw
        cfg = tw.get('tlshop_settings', 1)
        now = timestamp(3, 2)
        state = dict(base=dict(level=cfg['unlock_level'] - 1, body_type=0, school=3,
                               diamond=10000, free_diamond=0, festival_coins={}),
                     normal_stuffs_data={}, equip_views={})
        bag.refresh(state, tw, now, login=True)
        self.assertFalse(state[bag.fields.LIMITED]['item_sort_list'])
        state['base']['level'] += 1
        bag.refresh(state, tw, now, login=True)
        window = state[bag.fields.LIMITED]
        key = window['item_sort_list'][0]
        for sid in window['item_sort_list']:
            real, _ = day_play.split_bound(window[sid]['No'], tw)
            self.assertEqual(mall.check_purchase(state, tw, real, 1, now), mall.OK)
        bag.buy_limited(state, tw, key, 1, now)
        bag.refresh(state, tw, window['ts_end'] - 1, login=True)
        self.assertEqual(window[key]['count'], 1)
        bag.refresh(state, tw, window['ts_end'], login=True)
        self.assertNotIn(key, state[bag.fields.LIMITED])
        self.assertEqual(state[bag.LOCAL]['shop_last'][int(key)], now)
        bag.refresh(state, tw, timestamp(3, 3), login=True)
        self.assertNotIn(cfg['huachuan_fanli_currency_id'], state['base']['festival_coins'])
        self.assertIn(key, state[bag.fields.LIMITED])

    def test_empty_shop_waits_for_retry_and_missing_slot_cannot_reset_a_sale(self):
        tw = self.tw
        cfg = tw.get('tlshop_settings', 1)
        now = timestamp(3, 2)
        state = dict(base=dict(level=cfg['unlock_level'], body_type=0, school=3,
                               diamond=10000, free_diamond=0, festival_coins={}),
                     normal_stuffs_data={}, equip_views={})
        with patch.object(mall, 'check_purchase', return_value=mall.FORBIDDEN):
            bag.refresh(state, tw, now, login=True)
        retry = now + cfg['recommend_frequency']
        bag.refresh(state, tw, retry - 1, login=True)
        self.assertEqual(state[bag.fields.LIMITED]['ts_end'], -1)
        bag.refresh(state, tw, retry, login=True)
        window = state[bag.fields.LIMITED]
        key = window['item_sort_list'][0]
        bag.buy_limited(state, tw, key, 1, retry)
        del window[key]
        bag.refresh(state, tw, retry + 1, login=True)
        self.assertNotIn(key, window)
        self.assertEqual(len(window['item_sort_list']), cfg['recommend_sum'])
        self.assertEqual(window['ts_end'], retry + cfg['last_time'])

    def test_signing_after_monthly_reset_never_reopens_yesterday(self):
        state = dict(base=dict(level=61, school=3))
        daily.initialize(state, self.tw)
        yesterday, today = timestamp(4, 1, 4), timestamp(4, 1)
        for now in (yesterday, today):
            signin.refresh(state, self.tw, now)
            self.assertEqual(signin.signin(state, self.tw, now, bound=True), signin.OK)
        held = deepcopy(state)
        self.assertFalse(signin.refresh(state, self.tw, yesterday))
        self.assertEqual(signin.signin(state, self.tw, yesterday, bound=True), signin.HAS_SIGNIN)
        self.assertEqual(signin.retroactive(state, self.tw, yesterday, bound=True),
                         signin.ERTROACTIVE_LIMIT)
        self.assertEqual(state, held)

    def test_ambiguous_bag_and_broken_secret_index_leave_items_untouched(self):
        state = dict(base=dict(gold=0))
        items = NormalItems.load(self.tw)
        items.grant(state, 39563, 1)
        key, = state[NORMAL_BAG]
        state[BAG] = {key: state[NORMAL_BAG][key].copy()}
        held = deepcopy(state)
        self.assertEqual(shop.sell(state, items, key.encode(), 1), shop.BAD_ID)
        self.assertEqual(held, state)
        items.grant(state, 3166001, 1)
        secret = next(k for k, v in state[NORMAL_BAG].items() if v['No'] == 3166001)
        state[miwen.ROOT] = {miwen.UNLOCKED: []}
        held = deepcopy(state)
        self.assertEqual(miwen.unlock_item(state, self.tw, secret, timestamp(3, 2))[0], miwen.BAD_ITEM)
        self.assertEqual(held, state)
