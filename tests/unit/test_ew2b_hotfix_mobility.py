"""TW 63.1.1.79 server-only draft. Execute our patch against stand-ins only."""
from dataclasses import replace
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from generated import common_pb2 as pb
from hjyy.entities.avatar_members import imp_actions, imp_chat
from hjyy.services import chapter, chapter_rules, client_hotfix, dungeon, dungeon_flow, movement
from hjyy.services.tw_data import TwData
from tests.unit import requires_archive, test_jinling_air as jinling, test_wave1e_offline as offline


class Profiles(unittest.TestCase):
    def setUp(self):
        self.h = offline.LoginV3()
        self.h.setUp()
        self.service = self.h.service
        self.cls = type(self.service)
        self.cls.query_players_fields_info = self.fields = Mock()
        self.cls.query_players_info = self.batch = Mock()
        self.cls.http_query_players_info = self.direct = Mock()
        self.cls.query_players_info_hostnum_pid = self.group = Mock()
        self.cls.query_rank_list = self.rank = Mock()
        self.cls.get_players_info_by_pids = self.envelope = Mock()
        self.callback = Mock()

    def test_query_contracts_retain_the_original_callback_and_merged_host(self):
        self.h.apply_patch()
        host = self.h.merged.hefu_dest.return_value
        pids, fields = [b'valid'], ['base']
        self.service.query_players_fields_info(pids, fields, self.callback, None, 'chat')
        self.h.merged.hefu_dest.assert_called_once_with(0)
        self.service.query_players_info_hostnum_pid({12: pids}, fields, self.callback)
        self.service.http_query_players_info(pids, self.callback, fields, 12)
        self.callback.assert_not_called()
        for call in self.h.net.call_server.call_args_list:
            self.assertEqual(call.args, ('query_players_fields_info',))
            self.assertEqual(call.kwargs, dict(hostnum=host, pids=pids, fields=fields,
                                              callback=self.h.checked_callback(self.callback, call)))
        self.assertEqual(self.h.net.call_server.call_count, 3)
        self.h.merged.hefu_dest.assert_called_with(12)
        self.assertEqual(self.callback.call_count, 3)
        self.fields.assert_not_called()
        self.group.assert_not_called()
        self.direct.assert_not_called()

    def test_incompatible_requests_do_not_enter_the_local_helper(self):
        self.h.apply_patch()
        pids = [b'valid']
        self.service.query_players_info([b'valid', b'invalid'], self.callback)
        self.service.query_players_info([], self.callback)
        self.service.query_players_info(pids, None)
        self.service.query_players_info(pids, self.callback, hostnum=[])
        self.batch.assert_not_called()
        self.service.query_players_fields_info(None, ['base'], self.callback)
        self.fields.assert_not_called()
        for hosts, td in (({1: pids, 2: pids}, False), ({1: pids}, True), ({}, False)):
            self.service.query_players_info_hostnum_pid(hosts, None, self.callback, td)
            self.group.assert_not_called()
        self.service.http_query_players_info(pids, self.callback, use_td=True)
        self.direct.assert_not_called()
        self.assertEqual(self.callback.call_count, 8)
        self.callback.assert_called_with({})
        self.service.query_rank_list(callback=self.callback)
        self.rank.assert_called_once_with(callback=self.callback)
        self.service.get_players_info_by_pids({1: pids}, [], self.callback)
        self.envelope.assert_not_called()
        self.assertEqual(self.callback.call_count, 8)
        self.h.net.call_server.assert_not_called()

    def test_old_adapters_cannot_resurrect_a_missing_or_incompatible_route(self):
        def prior(original):
            def query_player_info(self, pid, callback, hostnum=0, system='', fields=None):
                if system == 'float_menu':
                    raise AssertionError('v3/v4 hook still active')
                return original(self, pid, callback, hostnum, system, fields)
            return query_player_info

        self.cls._hjyy_team_lookup_v3 = self.cls._hjyy_player_lookup_v4 = True
        self.cls.query_player_info = prior(prior(self.h.original))
        routes = dict(imp_chat.ROUTES)
        del routes['query_player_info']
        routes['query_players_fields_info'] = replace(routes['query_players_fields_info'], keywords=())
        self.h.content = client_hotfix.entries(SimpleNamespace(catalog_items=True), routes)[0]['content']
        self.h.apply_patch()
        self.h.apply_patch()
        self.service.query_player_info(b'valid', self.callback, system='float_menu')
        self.h.original.assert_not_called()
        self.callback.assert_called_once_with({})
        self.service.query_players_fields_info([b'valid'], ['base'], self.callback)
        self.fields.assert_not_called()
        self.service.query_players_info((b'valid',), self.callback)
        self.h.net.call_server.assert_called_once_with(
            'query_players_info', callback=self.h.checked_callback(self.callback), pids=[b'valid'],
            hostnum=self.h.merged.hefu_dest.return_value)


class Archive(unittest.TestCase):
    @requires_archive
    def test_all_issued_movies_fit_the_pinned_end_bound(self):
        from scripts.inspect_tw_archive import eval_pyc_table_module, reader
        tw = TwData.load()
        movies = {chapter.GLIDER_SCENE, chapter_rules.END}
        for scene in dungeon.SUPPORTED_SPACENOS:
            movies.update(row['anim_id'] for row in tw.rows.get(f'spaces.s{scene}.event', {}).values()
                          if row.get('No') == dungeon_flow.CUTSCENE and 'anim_id' in row)
        ends = []
        with reader() as archive:
            for number in movies:
                path = f'hexm/client/data/cutscene/scene{number}.py'
                rows = eval_pyc_table_module(archive.load_module_code(path), path, path)['rows']
                ends.append(max(ev[0] for ev in dict(rows)['events'] if ev[1] == 'End'))
        self.assertEqual(max(ends), movement.MAX_MOVIE_END)
        self.assertGreater(movement.MOVIE_TIMEOUT, max(ends))
        self.assertTrue(math.isfinite(movement.MOVIE_TIMEOUT))

    @requires_archive
    def test_drop_notification_has_no_arguments_or_reply(self):
        from scripts.inspect_tw_archive import reader, pyc_tool, standard
        path = 'hexm/client/entity_new/component/state/state_xinshou_drop_die.py'
        with reader() as archive:
            code = pyc_tool.convert_code_to_std27(archive.load_module_code(path))
        cls, = (c for c in code.consts if getattr(c, 'name', None) == b'StateXinshouDropDie')
        fn, = (c for c in cls.consts if getattr(c, 'name', None) == b'_report_to_server')
        ops = list(standard._instructions(fn))
        name = 'rpc_xinshou_drop_die'
        i, = (i for i, op in enumerate(ops) if op.arg == name)
        self.assertEqual(ops[i-1].arg, 'call_server')
        self.assertEqual((ops[i+1].op, ops[i+1].arg, ops[i+2].op), (131, 1, 1))
        self.assertEqual(imp_actions.ROUTES[name].wire_signatures, ((0, ()),))


class Safety(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    setUp = jinling.JinlingAir.setUp
    move = jinling.JinlingAir.move
    jump = jinling.JinlingAir.jump

    async def test_steered_descent_only_spends_observed_height(self):
        # P1690–1706's arc relative to the third takeoff. No LAND or
        # contact, so even accepted heights must roll back on timeout.
        p = self.p
        origin = self.home.position = (-970.341309, -3.683622, 271.48233)
        await self.jump(1., 305)
        p.air.contact(p, False, 1.04)
        self.move(1.26, (-970.341309, -1.478244, 271.48233))
        await self.jump(1.588, 306)
        self.move(1.869, (-970.341309, 1.06609, 271.48233))
        self.move(2.111, (-970.341309, 1.72912, 271.48233))
        await self.jump(2.233, 307)
        self.move(2.352, (-970.412964, 3.441658, 271.582))
        self.move(2.594, (-970.464417, 7.057476, 271.645569))
        self.move(2.717, (-970.455261, 7.676229, 271.5961))
        self.move(3.314, (-970.424072, 5.235779, 271.579742))
        await self.jump(3.355, 1075)
        self.move(3.433, (-970.400513, 1.718578, 271.548157))
        budget = p.travel.updated, p.travel.remaining
        for pos in ((-970.377614, 5.235779, 271.517457),
                    (-970.377614, origin[1] - p.travel.limits.max_speed, 271.517457),
                    (-970.377614 + p.travel.limits.burst, -1.2624, 271.517457)):
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(3.553, pos)
            self.assertEqual(budget, (p.travel.updated, p.travel.remaining))
        self.move(3.553, (-970.377614, -1.2624, 271.517457))
        horizontal = math.hypot(-970.377614 + 970.400513, 271.517457 - 271.548157)
        self.assertAlmostEqual(p.travel.remaining, p.travel.limits.burst - horizontal)
        self.assertTrue(await p.air.tick(p, p.air.deadline))
        self.assertEqual(self.home.position, origin)

    def test_movie_tail_never_survives_normal_motion_or_map_change(self):
        p = self.p
        x, y, z = self.home.position
        info = pb.PositionInfo(pos=pb.Position(x=x, y=y, z=z), dir=pb.Direction(yaw=self.home.yaw),
                               stamp=1, sextra=b'')
        travel = p.travel
        travel.movie_stop = p.view.epoch, 1.
        self.assertTrue(travel.discard_movie_tail(p, info, 1.032))
        self.assertFalse(travel.discard_movie_tail(p, info, 1.033))
        travel.movie_stop = p.view.epoch, 1.
        info.speed = 0.
        self.assertFalse(travel.discard_movie_tail(p, info, 1.032))
        info.ClearField('speed')
        for epoch, age in ((p.view.epoch + 1, .032), (p.view.epoch, .23)):
            travel.movie_stop = epoch, 1.
            self.assertFalse(travel.discard_movie_tail(p, info, 1. + age))
        travel.movie_stop = p.view.epoch, 1.
        self.move(1.01, self.home.position)
        self.assertFalse(travel.discard_movie_tail(p, info, 1.032))
        travel.movie_stop = p.view.epoch, 1.
        travel.relocate(1.01)
        self.assertFalse(travel.discard_movie_tail(p, info, 1.032))
