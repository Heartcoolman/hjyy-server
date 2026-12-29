"""TW 63.1.1.79 server-only draft. Verify the contracts without running client code."""
from copy import deepcopy
import unittest

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_lunjian
from hjyy.services import beginner_treasury as treasury, chapter, chapter_rules as rules
from hjyy.services import entrance_npcs, lunjian_battle as duel, p8_mentor as mentor
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync.live import FieldError
from tests.unit import requires_archive


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_arena_directions_arity_and_inner_barriers(self):
        catalog = RpcCatalog.load(EXPORT)
        for name, count in (('arena_prepare', 0), ('arena_get_prepare', 0),
                            ('arena_get_battle_prepare_state', 0), ('after_loading_completed_for_test', 1)):
            self.assertEqual(catalog.get(name).directions, ('C2S',))
            self.assertEqual(catalog.get(name).sampled_arities, ((count, 0),))
            self.assertEqual(imp_lunjian.ROUTES[name].arity, (count,))
        self.assertNotIn('arena_do_event', imp_lunjian.ROUTES)
        self.assertEqual(catalog.get('arena_do_event').s2c_decls[0].arg_types, ('Dict',))
        for scene, ids in ((1005, range(5, 9)), (1066, range(9, 17))):
            self.assertEqual(duel._barriers(self.tw, scene), list(ids))
            self.assertTrue(set(ids).isdisjoint(self.tw.get('lunjian', scene)['airwall_id']))
            for serial in ids:
                self.assertEqual(self.tw.get(f'spaces.s{scene}.dynamic_airwall', serial)['is_loaded'], 1)

    def test_guardians_match_each_school_branch_and_exclude_local_actors(self):
        scenes = SceneCatalog(self.tw)
        from hjyy.services.visits import public_scenes
        by_template = {}
        for scene in public_scenes(scenes):
            for serial, row, npc in entrance_npcs.placements(scenes, scene):
                self.assertEqual(row['is_loaded'], 1)
                by_template[npc['npc_id']] = dict(serial=serial, scene=scene)
        self.assertEqual(by_template[452001]['serial'], 32)
        self.assertEqual(by_template[452038]['serial'], 73)
        self.assertTrue({102034, 528971, 528972}.isdisjoint(by_template))
        cfg = self.tw.get('second_school_base_config', 10)
        for number in (*self.tw.get('tasks', cfg['long_get_task'])['post_task'], 87008, 87045):
            row = self.tw.get('tasks', number)
            self.assertEqual(by_template[row['finish_npc_no']]['scene'], row['task_npc_world'])

    def test_zhongyuan_menu_points_and_level_gates(self):
        for serial, npc in ((646, 417001), (904, 417003)):
            point = self.tw.get('spaces.s21.npc', serial)
            self.assertEqual(point['npc_no'], npc)
            self.assertIn((serial, npc), [(k, n['npc_id']) for k, _, n in
                                         entrance_npcs.placements(SceneCatalog(self.tw), 21)])
        self.assertEqual(self.tw.get('npcs', 417003)['button_1_function'], 1121)
        row = self.tw.get('npcs', 417001)
        for button, level in enumerate((129, 132, 148), 1):
            self.assertEqual(row[f'button_{button}_function'], 6)
            scene, = row[f'button_{button}_params']
            self.assertEqual(self.tw.get('scene_info', scene)['level_min'], level)

    def test_guide_prefixes_independent_and_idempotent(self):
        state = dict(base=dict(school=1, level=40), tasks_finish_map={}, tasks_data={},
                     beginner_treasury={'tasks': {18: 1, 19: 1}})
        for idx in (18, 19):
            for no in treasury.chains(self.tw)[idx]:
                row = treasury._guide_row(self.tw, no)
                self.assertEqual(row['open_level'], 40)
                self.assertEqual(row.get('auto_fetch_task'), 1)
            self.assertEqual(treasury.fetch_task(state, self.tw, idx)[0], 0)
            before = deepcopy(state)
            self.assertEqual(treasury.fetch_task(state, self.tw, idx)[0], treasury.ERR_TASK_HAS_BEEN_FETCH)
            self.assertEqual(state, before)
        self.assertFalse(treasury.story_view(state, self.tw)[chapter.TASKS])
        self.assertEqual(len(list(chapter.instances(state[chapter.TASKS]))), 2)
        state[chapter.FINISHED][31459] = True
        with self.assertRaises(FieldError):
            treasury.story_view(state, self.tw)

    def test_mowen_only_any_actual_ending(self):
        story = self.tw.get('renwuzhi_task_story', 1)
        self.assertEqual(story['npc_name'], '莫问')
        for node in story['show_task']:
            root = {'stories': {1: {'finish_task': [node]}}}
            self.assertEqual(treasury.mowen_complete(self.tw, root), node in story['unlock_task'])
        row = self.tw.get('tasks', 31457)
        self.assertEqual(tuple(rules.requirements(self.tw, row)), (rules.DESTINATION, rules.CUTSCENE))
        self.assertEqual(self.tw.get('tasks', 31460)['access_interface_needed'], 'ZWDS_MAIN')

    def test_poster_dictionary_utf8_shield_and_intercept(self):
        for msg in (b'Welcome', 'Welcome', '徒' * 20):
            self.assertEqual(mentor._poster_text(self.tw, {'msg': msg}),
                             msg.decode() if isinstance(msg, bytes) else msg)
        for msg in (b'\xff', ' ', '長' * 21, [], None, 'a\x00b', {'msg': 'Welcome'},
                    self.tw.get('sensitive_shield', 1)['word'], '5173'):
            self.assertFalse(mentor._poster_text(self.tw, {'msg': msg}))
        self.assertFalse(mentor._poster_text(self.tw, dict(msg='Welcome', ts=0)))

    def test_mail_friend_favor_threshold(self):
        # email_send.py:623 opens the default list, not show_only_friend.
        # friend_list_float.py:319 → friend_service.py:1444 reads favors[pid].
        self.assertEqual(self.tw.get('player_favor', 2)['range'][0], 660)

    @requires_archive
    def test_native_team_and_mail_paths(self):
        from scripts import inspect_tw_archive as archive

        def function(module, name):
            code = reader.load_module_code('hexm/client/gui/controller/' + module + '.py')
            return next(fn for cls in code.consts if isinstance(cls, archive.pyc_tool.Py2Code)
                        for fn in cls.consts if isinstance(fn, archive.pyc_tool.Py2Code)
                        and fn.name.decode() == name)

        with archive.reader() as reader:
            click = function('team/float_menu', 'on_click_by_index')
            self.assertIn(b'query_player_info', [n.data for n in click.names])
            event = function('team/float_menu', 'do_event')
            self.assertNotIn(b'close', [n.data for n in event.names])
            friends = function('email/friend_list_float', '_fetch_player_friend_data')
            names = {n.data for n in friends.names}
            self.assertTrue({b'friends', b'player_favor', b'get_favor_num', b'_show_only_friend'} <= names)
