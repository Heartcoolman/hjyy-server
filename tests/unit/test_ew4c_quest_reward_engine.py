"""TW 63.1.1.79, server-only draft. Cross-check complete catalogs and failed edits."""
from collections import ChainMap, Counter
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import chapter, chapter_rules as rules, cycled_tasks as cycles, equipment
from hjyy.services import item_routing, jinling_trial
from hjyy.services import island_story as island, p9_jianghu_guide as guide, story_engine, task_receiver, tasks
from hjyy.services.day_play import Unsupported
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError


class QuestContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.rows = cls.tw.rows['tasks']
        cls.world = SimpleNamespace(tw=cls.tw)

    def changed(self, table, no, **patches):
        row = dict(self.tw.get(table, no), **patches)
        return TwData(ChainMap({table: ChainMap({no: row}, self.tw.rows[table])}, self.tw.rows))

    def test_all_school_sequences_match_the_reviewed_index_ranges_and_rewards(self):
        # Review snapshot, independent of iteration order and the runtime index.
        bounds = ((1, 121, 138), (7, 103, 120), (9, 139, 156), (33, 67, 84), (34, 85, 102),
                  (111, 252, 269), (179, 357, 374), (217, 412, 429), (251, 466, 483), (293, 525, 542))
        loops = cycles.school_loops(self.tw)
        self.assertEqual(set(loops), set(range(1, 11)))
        all_sequences, terminals = set(), set()
        for school, (loop, first, last) in enumerate(bounds, 1):
            with self.subTest(school=school):
                self.assertEqual(loops[school], loop)
                numbers = cycles._sequences(self.tw, loop)
                self.assertEqual(numbers, list(range(first, last + 1)))
                self.assertEqual(len(numbers), 18)
                all_sequences.update(numbers)
                payouts = set()
                for key in numbers:
                    seq = self.tw.get('loop_task_sequence', key)
                    task, = seq['random_task_base2']
                    row = self.rows[task]
                    self.assertEqual(row['school_no'], (school,))
                    self.assertTrue(cycles.is_school_supply(self.tw, row))
                    self.assertTrue(self.tw.get('rewards', row['reward_table_no'])['fixed_stuff'])
                    terminals.add(task)
                    payouts.add(seq['additional_reward_no'])
                    reward = self.tw.get('rewards', seq['additional_reward_no'])
                    self.assertEqual(reward['gongxun_type'], seq['schooltasktype'])
                self.assertEqual(payouts, set(range(16001, 16019)))
        self.assertEqual((len(all_sequences), len(terminals)), (180, 30))
        self.assertEqual(cycles.SCHOOL_IDS, frozenset(map(str, loops.values())))

    def test_conflicting_school_owner_is_rejected_per_catalog_generation(self):
        first, other = (self.tw.get('loop_task_sequence', n) for n in (121, 103))
        changed = self.changed('loop_task_sequence', first['no'], random_task_base2=other['random_task_base2'])
        with self.assertRaises(Unsupported):
            cycles.school_loops(changed)
        self.assertEqual(cycles.school_loops(self.tw)[1], 1)

    def test_atomic_multi_gear_reward_rejects_invalid_second_slot_and_malformed_counts(self):
        row = self.rows[15240]
        _, second = row['reward_stuff_by_school_no'][0]
        bad = self.changed('equips', second, subtype=None)
        state = dict(base=dict(school=1, level=1, exp=0))
        equipment.initialize(state, self.tw)
        before = deepcopy(state)
        with self.assertRaisesRegex(rules.RewardError, 'unsupported_equipment'):
            tasks.award(state, SimpleNamespace(tw=bad), row)
        self.assertEqual(state, before)
        with self.assertRaisesRegex(rules.RewardError, 'invalid_school_groups'):
            tasks.award(state, self.world, dict(row, reward_stuff_by_school_num=()))
        self.assertEqual(state, before)
        with patch.object(equipment, 'grant', side_effect=TableError('equips', second)):
            with self.assertRaises(rules.RewardError):
                tasks.award(state, self.world, row)
        with patch.object(equipment, 'grant', return_value=None):
            with self.assertRaisesRegex(rules.RewardError, 'missing_equipment_grant'):
                tasks.award(state, self.world, row)
        self.assertEqual(state, before)

    def test_school_boxes_have_nine_recipients_and_no_fallback(self):
        row = self.rows[50403]
        self.assertEqual(len(row['reward_stuff_by_school_no']), 9)
        for school in range(1, 11):
            state = dict(base=dict(school=school, level=40, exp=self.tw.level_start(40)))
            tasks.award(state, self.world, row)
            items = [(v['No'], v['wrap_count']) for bag in item_routing.GRANT_BAGS
                     for _, v in item_entries(state.get(bag, {}))]
            expected = [(row['reward_stuff_by_school_no'][school - 1][0], 1)] if school <= 9 else []
            self.assertEqual(items, expected)
            self.assertEqual(state['base']['gold'], row['gold'])

    def test_missing_archive_is_distinct_from_broken_loaded_catalog(self):
        missing = [r for r in self.rows.values() if r.get('reward_table_no') == 350112]
        self.assertEqual(len(missing), 47)
        for row in missing:
            self.assertEqual(tasks.missing_reward(self.tw, row), row['reward_table_no'])
            self.assertNotIn('reward_table_no', tasks.reward_row(self.tw, row))
        other = next(r for r in self.rows.values() if r.get('reward_table_no') == 59698)
        self.assertEqual(tasks.missing_reward(self.tw, other), 59698)
        row = self.rows[15250]
        broken = TwData(ChainMap({'rewards': {}}, self.tw.rows))
        self.assertIsNone(tasks.missing_reward(broken, row))
        with self.assertRaises(rules.RewardError):
            tasks.award({'base': dict(school=1, level=1, exp=0)}, SimpleNamespace(tw=broken), row)

    def test_fixed_bound_and_unbound_grants_share_one_resolver(self):
        state = dict(base=dict(school=1, level=89, exp=self.tw.level_start(89)))
        for no in (15250, 90122):
            tasks.award(state, self.world, self.rows[no])
        self.assertCountEqual([(v['No'], v.get('bind', 0)) for _, v in item_entries(state[NORMAL_BAG])],
                              [(3391049, 0), (3391221, 0), (371116, 1)])

    def test_score_and_character_rewards_use_owner_fields_after_initialization(self):
        state = dict(base=dict(school=1, exp=self.tw.level_start(40), level=40),
                     character=dict(new_progress_state=1, character_values={}))
        row = self.rows[87422]
        tasks.award(state, self.world, row)
        score, = self.tw.get('rewards', row['reward_table_no'])['gamescore']
        self.assertEqual(state['base']['festival_coins'], {score[0]: score[1]})
        row = self.rows[4070]
        tasks.award(state, self.world, row)
        awarded = self.tw.get('rewards', row['reward_table_no'])['zhijie_zengjia_guding_xingge']
        self.assertEqual(state['character']['character_values'], dict(awarded))

    def test_incomplete_table_reward_cannot_commit_direct_gold_or_equipment(self):
        row = self.rows[4070]
        tw = self.changed('rewards', row['reward_table_no'], fixed_stuff=((row['reward_stuffs_no'][0],),))
        state = dict(base=dict(school=2, exp=self.tw.level_start(8), level=8))
        before = deepcopy(state)
        with self.assertRaises(rules.RewardError):
            tasks.award(state, SimpleNamespace(tw=tw), row)
        self.assertEqual(state, before)

    def test_guide_leaf_and_relogin_respect_the_same_level_and_seal(self):
        parent = self.rows[6020]
        leaf, successor = parent['post_task']
        done = jinling_trial.history(self.tw, 10) | {parent['no']}
        self.assertIs(story_engine.guide_parent(self.tw, self.rows[leaf]), parent)
        level = self.rows[successor]['open_level']
        for cap, expected in ((level - 1, [leaf]), (level, [successor])):
            for row in (None, parent):
                self.assertEqual(story_engine.next_candidates(self.tw, 10, done, row, level=level,
                                                              level_cap=cap), expected)
        self.assertEqual(story_engine.next_candidates(self.tw, 10, done | {leaf}, self.rows[leaf],
                                                      level=level), [successor])
        self.assertFalse(story_engine.next_candidates(self.tw, 10, done, self.rows[leaf], level=level))
        changed = self.changed('tasks', successor, open_level=parent['task_level'])
        self.assertEqual(story_engine.next_candidates(changed, 10, done, parent,
                                                      level=parent['task_level']), [successor])

    def test_linear_segments_and_receiver_placements_are_table_bound(self):
        opening = island.route(self.tw, island.SCHOOL)
        self.assertEqual(opening, tuple(range(15400, 15411)))
        for n in opening:
            self.assertIs(island.stage(self.tw, n), self.rows[n])
        steps = guide.chain(self.tw)
        self.assertEqual(steps, (87523, 87524, 87531, 87525, 87526, 87527, 87528, 87529, 87530))
        goals = Counter(guide._definition(self.tw, n)[1] for n in steps)
        self.assertEqual(goals, {rules.DIALOG: 8, rules.DESTINATION: 1})
        self.assertEqual(self.rows[steps[-1]]['reward_table_no'], 211045)
        self.assertEqual(chapter._main_done(self.tw, {*steps, *opening}), set(opening))
        with self.assertRaises(TableError):
            guide.chain(self.changed('tasks', steps[2], post_task=(steps[0],)))
        self.assertEqual(len(task_receiver.numbers(self.tw)), 4)
        for no in task_receiver.numbers(self.tw):
            row = task_receiver.stage(self.tw, no)
            point = task_receiver.placement(self.tw, row)
            self.assertEqual((point['npc_no'], point['serial_id']), (row['receiver_id'], 643))

    def test_family_registry_preserves_order_and_rejects_foreign_tracking(self):
        names = [f.__module__.split('.')[-1] if f.__name__ == 'story_view' else f.__name__
                 for f in chapter._story_families()]
        self.assertEqual(names, ['b2_xingdang_jail', 'p8_renwuzhi', 'beginner_treasury', 'b3_jianghu_story',
                                '_piaomiaolu_view', 'p11_guild_bandit_pve', 'p9_jianghu_adventure',
                                'p9_guanshan', 'p9_zongpai', 'tasks'])
        data = dict(base=dict(school=1, level=40), tasks_finish_map={}, tasks_data={})
        chapter._start(data[chapter.TASKS], guide.chain(self.tw)[0])
        before = deepcopy(data)
        with self.assertRaisesRegex(FieldError, 'invalid_world_guide_history'):
            chapter.validate_offer(data, self.tw)
        self.assertEqual(data, before)
