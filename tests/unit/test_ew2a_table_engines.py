"""TW 63.1.1.79 locked table and protocol boundaries. server-only draft."""
from collections import Counter
from copy import deepcopy
import unittest

from hjyy.services import beginner_treasury as book, chapter, entrance_npcs as residents
from hjyy.services import p11_team_dummy, visits
from hjyy.services.scene_catalog import NPC_TABLE, SceneCatalog
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError


class Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = tw = TwData.load()
        cls.scenes = SceneCatalog(tw)
        cls.public = visits.public_scenes(cls.scenes)
        cls.points = {(s, serial): npc['npc_id'] for s in cls.public
                      for serial, _, npc in residents.placements(cls.scenes, s)}

    def test_inventory_and_resident_boundaries(self):
        tables = [t for t in self.tw.rows if NPC_TABLE.fullmatch(t)]
        self.assertEqual(len(tables), 115)
        self.assertEqual(sum(v.get('is_loaded') == 1 for table in tables
                             for v in self.tw.rows[table].values()), 9767)
        self.assertEqual(len({s for s, _ in self.points}), 17)
        self.assertGreater(len(self.points), 4000)
        for (s, serial), number in self.points.items():
            row = self.tw.get(f'spaces.s{s}.npc', serial)
            self.assertEqual((row['is_loaded'], row.get('rebirth_type', 1)), (1, 1))
            self.assertFalse({'load_time', 'destroy_time', 'lifelong_time'} & row.keys())
            self.assertNotIn(number, self.tw.rows['local_npc_with_task'])
            model = self.tw.get('model', self.tw.get('npcs_show', number)['model_id'])
            self.assertTrue(model['skeleton'] and model['base_graph'])
        # Missing display model, discarded asset, lottery, personal bounty, escort vendor.
        for key in ((7, 453), (7, 300602), (7, 279), (5, 245), (5, 261)):
            self.assertNotIn(key, self.points)
        for scene in (74, 2104, 260007):
            self.assertEqual(list(residents.placements(self.scenes, scene)), [])

    def test_lesson_buttons_tellers_inn_and_dungeon_contacts(self):
        schools = Counter()
        for (scene, serial), number in self.points.items():
            template = self.tw.get('npcs', number)
            if template.get('button_1_function') == 300:
                school, = template['button_1_params']
                schools[school] += 1
                point, row = residents.verify(self.scenes, scene, serial, number, residents.LESSON, (school,))
                self.assertEqual((point['scene'], point['serial'], row['npc_id']), (scene, serial, number))
        self.assertEqual(schools, Counter(self.tw.rows['school_show'].keys()))
        with self.assertRaises(TableError):
            residents.verify(self.scenes, 8, 2, 2034, residents.LESSON, (9,))
        tellers = self.tw.get('fuyuan_draw_param', 1)
        pairs = {(s, n) for (s, _), n in self.points.items()}
        for key in zip(tellers['npc_scene'], tellers['npc_id'], strict=True):
            self.assertIn(key, pairs)
            self.assertEqual(self.tw.get('npcs', key[1])['button_1_function'], 51)
        for row in self.tw.rows['identity_new_choose'].values():
            self.assertIn((row['xhd_scene'], row['xhd_npc']), pairs)
            self.assertEqual(self.tw.get('npcs', row['xhd_npc'])['resident_icon_function'], 6)
        for key, npc, button in (((5, 24), 406006, 6), ((5, 25), 406007, 6),
                                 ((21, 646), 417001, 6), ((21, 904), 417003, 1121)):
            self.assertEqual(self.points[key], npc)
            self.assertEqual(self.tw.get('npcs', npc)['button_1_function'], button)

    def test_watchmen_expression_story_and_dummy_contacts(self):
        for scene, serial, number, *_ in p11_team_dummy.entrances(self.tw):
            self.assertEqual(self.points[scene, serial], number)
        for serial in (282, 283, 284, 285):
            self.assertEqual(self.tw.get('npcs', self.points[7, serial])['button_1_function'], 14)
        self.assertEqual(self.points[7, 300339], 102004)
        for no in (87423, 87427, 87009, 87013, 87017, 87021, 87025, 87029, 87033, 87037, 87041,
                   50400, 50405, 31456):
            task = self.tw.get('tasks', no)
            self.assertEqual(self.tw.get('finish_task_dialogs', no)['type'], 2)
            self.assertIn(task['finish_npc_no'], [n for (s, _), n in self.points.items()
                                                 if s == task['task_npc_world']])

    def test_public_map_index_excludes_private_copies_and_uses_real_entrances(self):
        self.assertEqual(len(self.public), 24)
        self.assertTrue({5, 7, 8, 21, 28, 39, 40, 41, 42, 46, 47, 230018} <= self.public)
        self.assertTrue(self.public.isdisjoint({13, 25, 74, 101, 1005, 1069, 2001, 2096, 2104,
                                               19286, 230019, 260007}))
        for scene in self.public:
            info = self.tw.get('scene_info', scene)
            self.assertEqual(info['space_type'], 0)
            self.assertFalse(info.get('is_dungeon') or info.get('is_persona'))
            self.assertEqual(self.tw.get('map_no_to_world_space', info['map_no'])['space_no'], scene)
            self.assertEqual(self.scenes.entrance(scene)['entrance'], info['entrance'])

    def test_all_handbook_rows_and_independent_ownership(self):
        entries = self.tw.rows['beginner_treasury_task']
        paths = book.chains(self.tw)
        self.assertEqual((len(entries), len(paths), len(book.guides(self.tw))), (47, 22, 61))
        for key, entry in entries.items():
            start = self.tw.get('tasks', entry['initiating_task'])
            state = dict(base=dict(level=160, school=start.get('school_no', (1,))[0]),
                         tasks_data={}, tasks_finish_map={})
            self.assertEqual(book.fetch_task(state, self.tw, key)[0], book.OK, key)
            active = list(chapter.instances(state[chapter.TASKS]))
            if key in paths:
                chain = paths[key]
                self.assertEqual((chain[0], chain[-1]), (entry['initiating_task'], entry['ending_task']))
                self.assertEqual([task['No'] for _, task in active], [chain[0]])
                for i, no in enumerate(chain):
                    row = self.tw.get('tasks', no)
                    self.assertEqual(row['task_type'], 2)
                    self.assertFalse(row.get('chapter_no'))
                    self.assertEqual(row.get('pre_task', ()), chain[max(0, i-1):i])
                    if i:
                        self.assertEqual(self.tw.get('tasks', chain[i-1])['post_task'], (no,))
                    self.assertEqual(chapter._story_group(self.tw, no), ('treasury', key))
                self.assertFalse(book.story_view(state, self.tw)[chapter.TASKS])
            else:
                self.assertFalse(active, key)
                self.assertTrue(entry.get('adventure_trigger') or start.get('pre_task')
                                or key in (10, 21, 45))
            before = deepcopy(state)
            self.assertEqual(book.fetch_task(state, self.tw, key)[0], book.ERR_TASK_HAS_BEEN_FETCH)
            self.assertEqual(book.get_reward(state, self.tw, key, bound=True)[0], book.ERR_NOT_FINISH_TASK)
            self.assertEqual(state, before)

    def test_noncontiguous_chain_stops_before_sequel_and_invalid_prefix_is_rejected(self):
        paths = book.chains(self.tw)
        self.assertEqual(paths[22], (31310, 31312))
        self.assertEqual(paths[29], (8118, 8120, 8121, 8119))
        self.assertNotIn(31311, book.guides(self.tw))
        self.assertIs(paths, book.chains(self.tw))
        state = dict(base=dict(level=45, school=1), tasks_data={}, tasks_finish_map={},
                     beginner_treasury={'tasks': {22: 1}})
        self.assertEqual(book.fetch_task(state, self.tw, 22)[0], book.OK)
        state[chapter.FINISHED][31312] = True
        with self.assertRaises(FieldError):
            book.story_view(state, self.tw)
        # A second generation containing only the existing branch cannot
        # inherit the first generation's owners or claim the missing end.
        small = TwData({'tasks': {31310: self.tw.get('tasks', 31310)},
                        'beginner_treasury_task': {22: self.tw.get('beginner_treasury_task', 22)}})
        self.assertFalse(book.chains(small))
        self.assertFalse(book.guides(small))
