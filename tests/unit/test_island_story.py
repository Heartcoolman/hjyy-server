"""TW 63.1.1.79 沧海 route, archived grants and rejection of changed contracts."""
from collections import ChainMap
from types import SimpleNamespace
import unittest

from hjyy.entities.avatar_members import imp_npc_dialog
from hjyy.services import chapter, chapter_rules, equipment, island_story as island
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData


class _Props:
    def __init__(self, tasks, done):
        self.data = {chapter.TASKS: tasks, chapter.FINISHED: done}

    def snapshot_root(self, root, view):
        return self.data.get(root, {})


class IslandStory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def changed(self, table, key, **patch):
        # Overlay a single row. Never copy or mutate the complete catalog.
        row = dict(self.tw.get(table, key), **patch)
        data = ChainMap({key: row}, self.tw.rows[table])
        return TwData(ChainMap({table: data}, self.tw.rows))

    def notice(self, npc_no, serial, *, tasks=None, done=None, name='chat_with_npc_begin',
               scene=23, school=6, offset=0.0, auto=True, active=False, dead=False):
        point = self.tw.get('spaces.s23.npc', serial)['position']
        body = SimpleNamespace(spaceno=scene, school=school,
                               position=(point[0] + offset, point[1], point[2]))
        player = SimpleNamespace(
            actor=SimpleNamespace(body=body, properties=_Props(tasks or {}, done or {})),
            air=SimpleNamespace(active=active), combat=SimpleNamespace(dead=dead))
        world = SimpleNamespace(app=SimpleNamespace(config=SimpleNamespace(auto_chapter=auto)), tw=self.tw)
        return imp_npc_dialog._local_notice(world, player, npc_no, name)

    def test_island_route_and_rewards_cover_the_full_canghai_chain(self):
        for other in (1, 3, 9, 10, True, 6.0, '6'):
            self.assertEqual(island.route(None, other), ())
        prologue = chapter_rules.route(self.tw, 6)
        self.assertEqual((len(prologue), prologue[-1]), (26, 15250))
        steps = island.route(self.tw, 6)
        self.assertEqual(steps, tuple(range(15400, 15411)))
        world = SimpleNamespace(tw=self.tw, normal_items=NormalItems.load(self.tw))
        state = {'base': dict(school=6, level=1, exp=0)}
        world.normal_items.initialize(state)
        equipment.initialize(state, self.tw)
        for number in steps:
            row = island.stage(self.tw, number)
            self.assertIs(row, self.tw.get('tasks', number))
            chapter_rules.award(state, world, row)
        self.assertEqual(state['base'], dict(school=6, level=4, exp=770, gold=18700))
        equipment.validate(state, self.tw)
        items = [v['No'] for k, v in state[equipment.BAG].items() if k != 'capacity']
        self.assertEqual(items, [101601, 105601, 104601])
        self.assertEqual({v['No']: v['wrap_count'] for _, v in item_entries(state[NORMAL_BAG])},
                         {830600: 1})

    def test_ambiguous_branch_broken_links_and_foreign_rows_are_rejected(self):
        for number in (15250, 15411, 15400., True, '15401'):
            with self.subTest(number=number), self.assertRaises(TableError):
                island.stage(self.tw, number)
        for number, patch in ((15250, dict(post_task=(15400, 15400))),
                              (2430, dict(school_no=(6,))), (15400, dict(pre_task=(15401,))),
                              (15400, dict(school_no=6)),
                              (15401, dict(post_task=(15403,))), (15403, dict(school_no=(1,))),
                              (15404, dict(parallel_universes=74)), (15405, dict(post_task=())),
                              (15406, dict(pre_task=(15404,))),
                              (15410, dict(post_task=()))):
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
                (15405, dict(reward_stuffs_no=(315000,), reward_stuffs_num=(30,))),
                (15406, dict(finish_npc_no=15229)), (15406, dict(gold=1701)),
                (15407, dict(finish_npc_no=15227)),
                (15407, dict(reward_stuffs_no=(830600,), reward_stuffs_num=(1,))),
                (15408, dict(trap_state=1)), (15408, dict(trap_type=2)),
                (15408, dict(auto_go=0)), (15408, dict(finish_npc_no=15228)),
                (15409, dict(event_npc_time=299.0)), (15409, dict(event_npc_type=2)),
                (15409, dict(event_npc_yaw=0.0)), (15409, dict(reward_table_no=112094)),
                (15410, dict(animation_type=(2,))), (15410, dict(animation_no=(15408, 15408))),
                (15410, dict(reward_stuffs_no=(830601,), reward_stuffs_num=(1,))),
                (15410, dict(reward_stuffs_no=(830600,), reward_stuffs_num=(2,))),
                (15410, dict(reward_stuffs_no=(830600,), reward_stuffs_num=(True,)))):
            with self.subTest(number=number, fields=tuple(patch)), self.assertRaises(TableError):
                island.stage(self.changed('tasks', number, **patch), number)

    def test_school_index_quantity_and_referenced_template_must_agree(self):
        for number in (15405, 15409):
            row = self.tw.get('tasks', number)
            items, counts = row['reward_stuff_by_school_no'], row['reward_stuff_by_school_num']
            for patch in (dict(reward_stuff_by_school_no=items[:-1]),
                          dict(reward_stuff_by_school_no=items[:-1] + items[:1]),
                          dict(reward_stuff_by_school_no=items[:-1] + ((101601,),)),
                          dict(reward_stuff_by_school_num=counts[:-1] + ((True,),)),
                          dict(reward_stuff_by_school_num=counts[:-1] + ((2,),))):
                with self.subTest(number=number, patch=patch), self.assertRaises(TableError):
                    island.stage(self.changed('tasks', number, **patch), number)
        for number, table, key, patch in (
                (15401, 'equips', 101601, dict(school_require=1)),
                (15402, 'task_letters', 259, dict(type=1)),
                (15403, 'spaces.s23.trap', 1, dict(position=())),
                (15405, 'equips', 105601, dict(subtype=1)),
                (15405, 'spaces.s23.npc', 116, dict(npc_no=15228)),
                (15409, 'equips', 104601, dict(subtype=1)),
                (15409, 'equips', 104601, dict(wraplimit=2)),
                (15409, 'equips', 104601, dict(bind_type=1)),
                (15406, 'npcs', 15228, dict(npc_show=1)),
                (15406, 'npcs', 15228, dict(chang_task_1=(15407,))),
                (15406, 'spaces.s23.npc', 117, dict(npc_no=15229)),
                (15406, 'task_hide_npcs', 15406, dict(npc_list=())),
                (15407, 'task_hide_npcs', 15407, dict(npc_list=())),
                (15407, 'task_show_npcs', 15407, dict(npc_list=())),
                (15408, 'spaces.s23.trap', 4, dict(radius=4.0)),
                (15408, 'spaces.s23.trap', 4, dict(height=0.5)),
                (15408, 'spaces.s23.trap', 4, dict(serial_id=5)),
                (15408, 'spaces.s23.npc', 118, dict(is_loaded=0)),
                (15408, 'npcs', 15229, dict(chang_task_2=(15410,))),
                (15409, 'npcs', 515105, dict(npc_id=515104)),
                (15410, 'stuff_items', 830600, dict(type=9)),
                (15410, 'stuff_items', 830600, dict(subtype=1)),
                (15410, 'stuff_items', 830600, dict(wraplimit=1)),
                (15410, 'spaces.s23.npc', 118, dict(position=()))):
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
        six = self.tw.get('finish_task_dialogs', 15406)['talk_content']
        seven = self.tw.get('finish_task_dialogs', 15407)['talk_content']
        for table, number, patch in (
                ('pre_task_dialogs', 15401, dict(task_no=15402)),
                ('finish_task_dialogs', 15402, dict(talk_content=conversation)),
                ('slide_task_dialogs', 15403, dict(slide=0)),
                ('finish_task_dialogs', 15404, dict(talk_content=solo)),
                ('finish_task_dialogs', 15406, dict(talk_content=seven)),
                ('finish_task_dialogs', 15406, dict(
                    talk_content=tuple(p for p in six if p['npc_no'] == 15228))),
                ('finish_task_dialogs', 15407, dict(talk_content=six)),
                ('finish_task_dialogs', 15408, dict(talk_content=seven)),
                ('finish_task_dialogs', 15410, dict(talk_content=seven)),
                ('finish_task_dialogs', 15410, dict(type=1))):
            with self.subTest(number=number, patch=patch), self.assertRaises(TableError):
                island.stage(self.changed(table, number, **patch), number)

    def test_local_npc_dialog_notices_follow_the_reviewed_stage_transitions(self):
        self.assertEqual(island.LOCAL_DIALOGS, {15227: (15404,), 15228: (15406, 15407),
                                                15229: (15408, 15410)})
        for serial, npc_no, active_task in ((116, 15227, 15404), (117, 15228, 15406),
                                            (117, 15228, 15407), (118, 15229, 15408),
                                            (118, 15229, 15410)):
            tasks = {'t': {'No': active_task, 'state': chapter.DOING}}
            for name in ('chat_with_npc_begin', 'chat_with_npc_end'):
                with self.subTest(npc=npc_no, task=active_task, name=name):
                    self.assertTrue(self.notice(npc_no, serial, tasks=tasks, name=name))
        closing = ((15227, 116, {15404: True}, True),
                   (15227, 116, {15404: True, 15405: True}, False),
                   (15228, 117, {15406: True}, True),
                   (15228, 117, {15406: True, 15407: True}, True),
                   (15228, 117, {15406: True, 15407: True, 15408: True}, False),
                   (15229, 118, {15408: True}, True),
                   (15229, 118, {15408: True, 15409: True}, False),
                   (15229, 118, {15408: True, 15409: True, 15410: True}, True))
        for npc_no, serial, done, expected in closing:
            with self.subTest(npc=npc_no, done=done):
                self.assertIs(self.notice(npc_no, serial, done=done, name='chat_with_npc_end'),
                              expected)
                self.assertFalse(self.notice(npc_no, serial, done=done, name='chat_with_npc_begin'))
        for npc_no, serial in ((15228, 117), (15229, 118)):
            self.assertFalse(self.notice(npc_no, serial, done={15404: True},
                                         name='chat_with_npc_end'))
        self.assertFalse(self.notice(15227, 116, done={15410: True}, name='chat_with_npc_end'))
        active = {'t': {'No': 15404, 'state': chapter.DOING}}
        self.assertFalse(self.notice(15227, 116, tasks=active, offset=6.0))
        self.assertFalse(self.notice(15227, 116, tasks=active, scene=74))
        self.assertFalse(self.notice(15227, 116, tasks=active, school=1))
        self.assertFalse(self.notice(15227, 116, tasks=active, auto=False))
        self.assertFalse(self.notice(15227, 116, tasks=active, active=True))
        self.assertFalse(self.notice(15227, 116, tasks=active, dead=True))
