"""TW 63.1.1.79 沧海 route, archived grants and rejection of changed contracts."""
from collections import ChainMap
from types import SimpleNamespace
import unittest

from hjyy.services import chapter_rules, equipment, island_story as island
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData


class IslandStory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def changed(self, table, key, **patch):
        # Overlay a single row. Never copy or mutate the complete catalog.
        row = dict(self.tw.get(table, key), **patch)
        data = ChainMap({key: row}, self.tw.rows[table])
        return TwData(ChainMap({table: data}, self.tw.rows))

    def test_six_real_steps_leave_prologue_and_award_only_the_two_school_items(self):
        for other in (1, 3, 9, 10, True, 6.0, '6'):
            self.assertEqual(island.route(None, other), ())
        prologue = chapter_rules.route(self.tw, 6)
        self.assertEqual((len(prologue), prologue[-1]), (26, 15250))
        steps = island.route(self.tw, 6)
        self.assertEqual(steps, tuple(range(15400, 15406)))
        world = SimpleNamespace(tw=self.tw)
        state = {'base': dict(school=6, level=1, exp=0)}
        equipment.initialize(state, self.tw)
        for number in steps:
            row = island.stage(self.tw, number)
            self.assertIs(row, self.tw.get('tasks', number))
            chapter_rules.award(state, world, row)
        self.assertEqual(state['base'], dict(school=6, level=3, exp=420, gold=10200))
        equipment.validate(state, self.tw)
        items = [v['No'] for k, v in state[equipment.BAG].items() if k != 'capacity']
        self.assertEqual(items, [101601, 105601])

    def test_ambiguous_branch_broken_links_and_foreign_rows_are_rejected(self):
        for number in (15250, 15406, 15400., True, '15401'):
            with self.subTest(number=number), self.assertRaises(TableError):
                island.stage(self.tw, number)
        for number, patch in ((15250, dict(post_task=(15400, 15400))),
                              (2430, dict(school_no=(6,))), (15400, dict(pre_task=(15401,))),
                              (15400, dict(school_no=6)),
                              (15401, dict(post_task=(15403,))), (15403, dict(school_no=(1,))),
                              (15404, dict(parallel_universes=74)), (15405, dict(post_task=()))):
            with self.subTest(number=number), self.assertRaises(TableError):
                island.route(self.changed('tasks', number, **patch), 6)

    def test_no_unreviewed_costs_payouts_or_new_objectives(self):
        for number, patch in (
                (15400, dict(gold=1000)), (15400, dict(exp=70.0)), (15400, dict(open_level=True)),
                (15400, dict(animation_type=(2,))), (15401, dict(need_event_no=15227)),
                (15401, dict(reward_table_no=112094)), (15402, dict(target_trap=1)),
                (15402, dict(normal_stuffs_no=self.tw.get('tasks', 19080)['normal_stuffs_no'])),
                (15403, dict(trap_state=1)),
                (15403, dict(target_position=self.tw.get('spaces.s23.trap', 1)['position'])),
                (15403, dict(target_space=74)), (15404, dict(finish_npc_no=15228)),
                (15405, dict(kill_special_monsters_num=(True,))),
                (15405, dict(special_monsters_no=((81023,),))),
                (15405, dict(reward_stuffs_no=(315000,), reward_stuffs_num=(30,)))):
            with self.subTest(number=number, fields=tuple(patch)), self.assertRaises(TableError):
                island.stage(self.changed('tasks', number, **patch), number)

    def test_school_index_quantity_and_referenced_template_must_agree(self):
        row = self.tw.get('tasks', 15405)
        items, counts = row['reward_stuff_by_school_no'], row['reward_stuff_by_school_num']
        for patch in (dict(reward_stuff_by_school_no=items[:-1]),
                      dict(reward_stuff_by_school_no=items[:-1] + items[:1]),
                      dict(reward_stuff_by_school_no=items[:-1] + ((101601,),)),
                      dict(reward_stuff_by_school_num=counts[:-1] + ((True,),)),
                      dict(reward_stuff_by_school_num=counts[:-1] + ((2,),))):
            with self.subTest(patch=patch), self.assertRaises(TableError):
                island.stage(self.changed('tasks', 15405, **patch), 15405)
        for number, table, key, patch in (
                (15401, 'equips', 101601, dict(school_require=1)),
                (15402, 'task_letters', 259, dict(type=1)),
                (15403, 'spaces.s23.trap', 1, dict(position=())),
                (15405, 'equips', 105601, dict(subtype=1)),
                (15405, 'spaces.s23.npc', 116, dict(npc_no=15228))):
            with self.subTest(table=table, key=key), self.assertRaises(TableError):
                island.stage(self.changed(table, key, **patch), number)

    def test_local_guard_visibility_tracks_the_duel_on_both_sides(self):
        for table, no, change in (
                ('npcs', 15227, dict(chang_task_1=(15405,))),
                ('spaces.s23.npc', 116, dict(is_loaded=0)),
                ('task_hide_npcs', 15404, dict(npc_list=())),
                ('task_show_npcs', 15405, dict(npc_list=(15228,)))):
            with self.subTest(table=table), self.assertRaises(TableError):
                island.stage(self.changed(table, no, **change), 15404)

    def test_dialog_speakers_and_trigger_type_are_bound_to_each_step(self):
        solo = self.tw.get('finish_task_dialogs', 15402)['talk_content']
        conversation = self.tw.get('finish_task_dialogs', 15404)['talk_content']
        for table, number, patch in (
                ('pre_task_dialogs', 15401, dict(task_no=15402)),
                ('finish_task_dialogs', 15402, dict(talk_content=conversation)),
                ('slide_task_dialogs', 15403, dict(slide=0)),
                ('finish_task_dialogs', 15404, dict(talk_content=solo))):
            with self.subTest(number=number), self.assertRaises(TableError):
                island.stage(self.changed(table, number, **patch), number)
