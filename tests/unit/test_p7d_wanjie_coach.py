"""P7-D 万劫山庄 coach and same-map teleport on the real TW 63.1.1.79 tables."""
import asyncio
import math
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_fenxi
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import coach, dungeon
from hjyy.services.movement import MoveError
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync.avatar import KEEP, PRIVATE, PUBLIC
from hjyy.sync.engine import Properties
from hjyy.sync.schema import Rule

NAVIGATE = 'navigate_set_to_pos'
ENTRANCE = (821.118713379, -209.3935546875, 1237.80883789)
ENTRANCE_YAW = -2.2223000526428223
COACH7 = (1033.59, -169.5, 908.5554)
COACH7_YAW = 2.1768
NPC25 = (1042.1324, -169.5, 920.6876)
STAND = (1034.8228962482915, -169.5, 907.7010190305558)
STAND_YAW = -0.9647926535898051
JINLING_ENTRANCE = (-982.2210083007812, -3.6031999588012695, 360.4389)
YUNMENG_COACH = (287.1901, -115.23729705810547, 125.5141)
YUNMENG_YAW = 0.2327
SCHEMA = Rule(dict, PUBLIC | KEEP, children={
    'base': Rule(dict, PRIVATE | KEEP, children={'level': Rule(int, PRIVATE | KEEP)}),
})


class Tables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_policy_constants(self):
        self.assertEqual((coach.OPEN_WORLD, coach.RADIUS, coach.SLACK), (0, 1.5, 3.0))
        self.assertEqual((coach.NEAR_ENTRANCE_RADIUS, coach.MAX_DY), (25.0, 6.0))
        self.assertEqual((dungeon.ERR_ENTER_SPACE_OF_INVALID_SPACENO,
                          dungeon.ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT), (10400, 10405))

    def test_jiangnan_cliff_and_wankie_coach_coordinates(self):
        tw = self.tw
        scene = tw.rows['scene_info'][5]
        self.assertEqual((scene['name'], scene['space_type']), ('江南', 0))
        self.assertEqual(scene['entrance'], ENTRANCE)
        self.assertEqual(scene['orientation'], ENTRANCE_YAW)
        npc = tw.rows['spaces.s5.npc'][25]
        self.assertEqual((npc['npc_no'], npc['notes']), (406007, '万劫山庄入口'))
        self.assertEqual(npc['position'], NPC25)
        row = tw.rows['spaces.s5.transportation_npc'][7]
        self.assertEqual((row['position'], row['orientation'], row['radius']),
                         (COACH7, COACH7_YAW, 1.5))
        self.assertEqual((row['is_actived'], row['is_loaded']), (1, 1))
        self.assertEqual(row['notes'], '薛家庄')
        gap = math.hypot(NPC25[0] - COACH7[0], NPC25[2] - COACH7[2])
        self.assertAlmostEqual(gap, 14.8379, places=3)
        self.assertLess(gap, coach.NEAR_ENTRANCE_RADIUS)
        self.assertGreater(gap, coach.RADIUS + coach.SLACK)
        self.assertEqual(NPC25[1], COACH7[1])
        self.assertGreater(NPC25[1] - ENTRANCE[1], 39.0)
        self.assertGreater(COACH7[1] - ENTRANCE[1], 39.0)
        yunmeng = tw.rows['spaces.s8.transportation_npc'][4]
        self.assertEqual(yunmeng['position'], YUNMENG_COACH)
        self.assertEqual(yunmeng['orientation'], YUNMENG_YAW)
        self.assertEqual(tw.rows['scene_info'][7]['name'], '金陵')
        self.assertEqual(tw.rows['scene_info'][7]['entrance'], JINLING_ENTRANCE)
        self.assertEqual(tw.rows['scene_info'][12210]['level_min'], 60)

    def test_active_coach_filtering(self):
        tw = self.tw
        active = coach.coaches(tw, 5)
        self.assertEqual(len(active), 15)
        self.assertIn(tw.rows['spaces.s5.transportation_npc'][7], active)
        self.assertTrue(all(r['is_actived'] == 1 and r['is_loaded'] == 1 for r in active))
        self.assertTrue(coach.supported(tw, 5))
        self.assertTrue(coach.supported(tw, 7))
        self.assertEqual(len(coach.coaches(tw, 7)), 10)
        self.assertTrue(coach.supported(tw, 12210))
        self.assertFalse(coach.supported(tw, 2050))
        self.assertFalse(coach.supported(tw, 33))
        self.assertFalse(coach.supported(tw, 999999))
        self.assertFalse(coach.supported(tw, '5'))
        self.assertFalse(coach.supported(tw, True))
        self.assertFalse(coach.supported(tw, None))

    def test_coaches_requires_active_loaded_open_world_rows(self):
        fake = SimpleNamespace(rows={
            'scene_info': {5: {'space_type': 0}, 6: {'space_type': 1}, 7: {'space_type': 0}},
            'spaces.s5.transportation_npc': {
                1: {'is_actived': 1, 'is_loaded': 1, 'position': (1.0, 0.0, 0.0)},
                2: {'is_actived': 0, 'is_loaded': 1, 'position': (2.0, 0.0, 0.0)},
                3: {'is_actived': 1, 'is_loaded': 0, 'position': (3.0, 0.0, 0.0)},
            },
            'spaces.s6.transportation_npc': {
                1: {'is_actived': 1, 'is_loaded': 1, 'position': (0.0, 0.0, 0.0)},
            },
        })
        rows = coach.coaches(fake, 5)
        self.assertEqual([r['position'] for r in rows], [(1.0, 0.0, 0.0)])
        self.assertEqual(coach.coaches(fake, 6), ())
        self.assertEqual(coach.coaches(fake, 7), ())
        self.assertTrue(coach.supported(fake, 5))
        self.assertFalse(coach.supported(fake, 6))


class Helpers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.coach7 = cls.tw.rows['spaces.s5.transportation_npc'][7]

    def test_coach_stand_point_moves_radius_along_orientation(self):
        xyz, yaw = coach.coach_stand_point(self.coach7)
        want_x = COACH7[0] + math.sin(COACH7_YAW) * 1.5
        want_z = COACH7[2] + math.cos(COACH7_YAW) * 1.5
        self.assertEqual(xyz[1], COACH7[1])
        self.assertAlmostEqual(xyz[0], want_x, places=9)
        self.assertAlmostEqual(xyz[2], want_z, places=9)
        for got, want in zip(xyz, STAND):
            self.assertAlmostEqual(got, want, places=6)
        self.assertAlmostEqual(yaw, STAND_YAW, places=6)
        self.assertAlmostEqual(math.hypot(xyz[0] - COACH7[0], xyz[2] - COACH7[2]),
                               self.coach7['radius'])
        self.assertAlmostEqual(math.atan2(COACH7[0] - xyz[0], COACH7[2] - xyz[2]), yaw)
        fake = {'position': (10.0, 0.5, 0.0), 'orientation': 0.0, 'radius': 2.0}
        self.assertEqual(coach.coach_stand_point(fake), ((10.0, 0.5, 2.0), math.pi))
        self.assertEqual(coach.coach_stand_point({'position': (1, 2, 3)}),
                         ((1.0, 2.0, 4.5), math.pi))

    def test_nearest_coach_for_point_uses_radius_and_height_window(self):
        tw = self.tw
        self.assertIs(coach.nearest_coach_for_point(tw, 5, NPC25), self.coach7)
        self.assertIs(coach.nearest_coach_for_point(tw, 5, list(NPC25)), self.coach7)
        for dy in (-6.0, 6.0):
            shifted = (NPC25[0], NPC25[1] + dy, NPC25[2])
            self.assertIs(coach.nearest_coach_for_point(tw, 5, shifted), self.coach7)
        for dy in (-6.01, 6.01, 40.0):
            shifted = (NPC25[0], NPC25[1] + dy, NPC25[2])
            self.assertIsNone(coach.nearest_coach_for_point(tw, 5, shifted))
        edge = (COACH7[0], COACH7[1], COACH7[2] - 25.0)
        self.assertIs(coach.nearest_coach_for_point(tw, 5, edge), self.coach7)
        beyond = (COACH7[0], COACH7[1], COACH7[2] - 25.01)
        self.assertIsNone(coach.nearest_coach_for_point(tw, 5, beyond))
        self.assertIsNone(coach.nearest_coach_for_point(tw, 5, NPC25, max_radius=10.0))
        raised = (NPC25[0], NPC25[1] + 3.0, NPC25[2])
        self.assertIs(coach.nearest_coach_for_point(tw, 5, raised), self.coach7)
        self.assertIsNone(coach.nearest_coach_for_point(tw, 5, raised, max_dy=2.0))
        for bad in (None, 'x', [1, 2], [1, 2, '3'], [1, 2, float('nan')], [True, 0, 0],
                    (1, 2, 3, 4)):
            self.assertIsNone(coach.nearest_coach_for_point(tw, 5, bad))
        fake = SimpleNamespace(rows={
            'scene_info': {9: {'space_type': 0}},
            'spaces.s9.transportation_npc': {
                1: {'is_actived': 1, 'is_loaded': 1, 'position': (0.0, 0.0, 0.0),
                    'radius': 1.5, 'orientation': 0.0},
                2: {'is_actived': 1, 'is_loaded': 1, 'position': (10.0, 0.5, 0.0),
                    'radius': 1.5, 'orientation': 0.0},
                3: {'is_actived': 1, 'is_loaded': 1, 'position': (6.0, 7.0, 0.0),
                    'radius': 1.5, 'orientation': 0.0},
            },
        })
        self.assertEqual(coach.nearest_coach_for_point(fake, 9, (4.0, 0.2, 0.0))['position'],
                         (0.0, 0.0, 0.0))
        # Coach 3 is horizontally closest to (6, 0.2, 0) but 6.8 m up is outside MAX_DY.
        self.assertEqual(coach.nearest_coach_for_point(fake, 9, (6.0, 0.2, 0.0))['position'],
                         (10.0, 0.5, 0.0))

    def test_landing_keeps_exact_point_and_falls_back_to_entrance(self):
        tw = self.tw
        entrance = (ENTRANCE, ENTRANCE_YAW)
        self.assertEqual(coach.landing(tw, 5, None), entrance)
        self.assertEqual(coach.landing(tw, 7, None), (JINLING_ENTRANCE, 3.112))
        self.assertEqual(coach.landing(tw, 5, [1.0, 2.0, 3.0]),
                         coach.coach_stand_point(tw.get('spaces.s5.transportation_npc', 8)))
        for bad in ('x', [1, 2], [1, 2, '3'], [1, 2, float('inf')], [True, 0.0, 0.0], 5):
            self.assertIsNone(coach.landing(tw, 5, bad))
        # radius + SLACK (4.5 m) keeps the client point; 5 m snaps to the stand point.
        near = [COACH7[0] + 4.0, COACH7[1], COACH7[2]]
        self.assertEqual(coach.landing(tw, 5, near), (tuple(near), -math.pi / 2))
        self.assertEqual(coach.landing(tw, 5, [COACH7[0] + 5.0, COACH7[1], COACH7[2]]),
                         (STAND, STAND_YAW))
        self.assertEqual(coach.landing(tw, 5, list(COACH7)), (COACH7, 0.0))
        far = [COACH7[0], COACH7[1], COACH7[2] - 30.0]
        self.assertEqual(coach.landing(tw, 5, far), (STAND, STAND_YAW))

    def test_landing_snaps_clear_cliff_npc_to_coach_stand_point(self):
        tw = self.tw
        self.assertEqual(coach.landing(tw, 5, NPC25), (STAND, STAND_YAW))
        self.assertEqual(coach.landing(tw, 5, list(NPC25)), (STAND, STAND_YAW))
        xyz, yaw = coach.landing(tw, 5, NPC25)
        self.assertEqual(xyz[1], -169.5)
        self.assertGreater(xyz[1] - ENTRANCE[1], 39.0)
        self.assertAlmostEqual(yaw, STAND_YAW, places=9)
        for dy in (6.0, -6.0):
            shifted = (NPC25[0], NPC25[1] + dy, NPC25[2])
            self.assertEqual(coach.landing(tw, 5, shifted), (STAND, STAND_YAW))
        too_high = (NPC25[0], NPC25[1] + 6.5, NPC25[2])
        self.assertEqual(coach.landing(tw, 5, too_high), (STAND, STAND_YAW))
        far = [COACH7[0] + 60.0, COACH7[1], COACH7[2]]
        self.assertEqual(coach.landing(tw, 5, far), (STAND, STAND_YAW))

    def test_landing_keeps_the_yunmeng_coach_point_used_by_wave_p5(self):
        tw = self.tw
        point = (YUNMENG_COACH[0] + math.sin(YUNMENG_YAW) * 1.5, YUNMENG_COACH[1],
                 YUNMENG_COACH[2] + math.cos(YUNMENG_YAW) * 1.5)
        xyz, yaw = coach.landing(tw, 8, point)
        for got, want in zip(xyz, point):
            self.assertAlmostEqual(got, want, places=9)
        self.assertAlmostEqual(yaw, YUNMENG_YAW - math.pi, places=9)
        self.assertEqual(coach.landing(tw, 8, list(YUNMENG_COACH)), (YUNMENG_COACH, 0.0))
        far = [YUNMENG_COACH[0] + 60.0, YUNMENG_COACH[1], YUNMENG_COACH[2]]
        self.assertEqual(coach.landing(tw, 8, far),
                         coach.coach_stand_point(tw.get('spaces.s8.transportation_npc', 4)))

    def test_same_map_landing_only_for_a_different_active_coach(self):
        tw = self.tw
        self.assertIsNone(coach.same_map_landing(tw, 5, ENTRANCE, None))
        self.assertIsNone(coach.same_map_landing(tw, 5, ENTRANCE, [1.0, 2.0, 3.0]))
        self.assertIsNone(coach.same_map_landing(tw, 5, ENTRANCE, 'x'))
        self.assertIsNone(coach.same_map_landing(tw, 5, ENTRANCE, [1, 2]))
        self.assertIsNone(coach.same_map_landing(tw, 5, ENTRANCE, [True, 0, 0]))
        self.assertIsNone(coach.same_map_landing(tw, 5, 'x', NPC25))
        self.assertIsNone(coach.same_map_landing(tw, 5, ENTRANCE,
                                                 (NPC25[0], NPC25[1] - 40.0, NPC25[2])))
        self.assertIsNone(coach.same_map_landing(tw, 33, ENTRANCE, NPC25))
        self.assertEqual(coach.same_map_landing(tw, 5, ENTRANCE, list(NPC25)),
                         (STAND, STAND_YAW))
        self.assertEqual(coach.same_map_landing(tw, 5, ENTRANCE, list(COACH7)),
                         (COACH7, 0.0))
        # Standing at the named coach or on its point is not a trip.
        self.assertIsNone(coach.same_map_landing(tw, 5, STAND, list(COACH7)))
        self.assertIsNone(coach.same_map_landing(tw, 5, STAND, list(NPC25)))
        self.assertIsNone(coach.same_map_landing(tw, 5, COACH7, list(NPC25)))
        self.assertIsNone(coach.same_map_landing(tw, 5, (COACH7[0] + 4.0, COACH7[1],
                                                         COACH7[2]), list(NPC25)))
        near_far = (COACH7[0], COACH7[1], COACH7[2] - 25.01)
        self.assertIsNone(coach.same_map_landing(tw, 5, ENTRANCE, near_far))
        # Another coach on the same map is still reachable.
        coach1 = tw.rows['spaces.s5.transportation_npc'][1]
        self.assertEqual(coach.same_map_landing(tw, 5, COACH7, list(coach1['position'])),
                         (coach1['position'], 0.0))


class Position(unittest.TestCase):
    def test_parse_position_accepts_client_and_wider_shapes(self):
        point = [1.0, 2.0, 3.0]
        parse = imp_fenxi.parse_position
        want = (1.0, 2.0, 3.0)
        self.assertEqual(parse((point,)), (want, None))
        self.assertEqual(parse(((1, 2, 3),)), (want, None))
        self.assertEqual(parse((1, 2, 3)), (want, None))
        self.assertEqual(parse(({'pos': point},)), (want, None))
        self.assertEqual(parse(({'position': point, 'space_no': 7},)), (want, 7))
        self.assertEqual(parse(({'pos': point, 'spaceno': 5},)), (want, 5))
        self.assertEqual(parse(({'target': point},)), (want, None))
        self.assertEqual(parse((5, point)), (want, 5))
        self.assertEqual(parse((5, point, 0.5)), (want, 5))
        self.assertEqual(parse((point, 0.5)), (want, None))
        self.assertEqual(parse(({'pos': point, 'spaceno': '5'},)), (want, None))

    def test_parse_position_rejects_malformed_arguments(self):
        parse = imp_fenxi.parse_position
        for args in ((), ('x',), ([1, 2],), ([1, 'a', 3],), ([True, 0, 0],),
                     ([1, 2, float('inf')],), ({},), ({'other': 1},), (5, 'x'),
                     (True, [1, 2, 3]), ('x', [1, 2, 3]),
                     ([1, 2, 3], [4, 5, 6], [7, 8, 9]), ([1, 2, 3, 4],)):
            with self.subTest(args=args):
                self.assertEqual(parse(args), (None, None))


class Enter(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def make(self, origin=5, position=ENTRANCE, level=1):
        props = Properties(1, SCHEMA, 1, {'base': {'level': level}})
        world = SimpleNamespace(
            tw=self.tw, players={},
            visits=SimpleNamespace(story_transfer=AsyncMock(),
                                   is_dungeon=Mock(return_value=False)))
        session = SimpleNamespace(
            state='IN_GAME', entity=SimpleNamespace(guid=1), reply=AsyncMock(),
            conn=SimpleNamespace(abort=Mock()), log=Mock())
        player = SimpleNamespace(
            actor=SimpleNamespace(properties=props, body=SimpleNamespace(
                spaceno=origin, position=tuple(position))),
            session=session, lock=asyncio.Lock(), pending=False,
            combat=SimpleNamespace(dead=False), travel=True, story_movie=None)
        world.players[1] = player
        return world, session, player

    async def test_same_map_cliff_bottom_lands_at_wankie_coach_cliff_top(self):
        world, session, player = self.make(origin=5, position=ENTRANCE)
        await coach.enter(world, session, 5, b'', {'position': list(NPC25)})
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, STAND, STAND_YAW, 'coach')
        session.reply.assert_not_awaited()
        self.assertEqual(STAND[1], -169.5)
        self.assertGreater(STAND[1] - ENTRANCE[1], 39.0)
        world, session, player = self.make(origin=5, position=ENTRANCE)
        await coach.enter(world, session, 5, None, {b'position': list(COACH7)})
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, COACH7, 0.0, 'coach')
        session.reply.assert_not_awaited()

    async def test_same_map_refuses_missing_far_and_self_coach_points(self):
        controls = ({}, None, 'x', {'position': 'x'}, {'position': [1, 2]},
                    {'position': [True, 0.0, 0.0]}, {'position': [1.0, 2.0, 3.0]},
                    {'position': [COACH7[0] + 60.0, COACH7[1], COACH7[2]]},
                    {'position': (COACH7[0], COACH7[1], COACH7[2] - 30.0)})
        for cntl in controls:
            with self.subTest(cntl=cntl):
                world, session, player = self.make(origin=5, position=ENTRANCE)
                await coach.enter(world, session, 5, b'', cntl)
                session.reply.assert_awaited_once_with('rpc_enter_space_back', 5, 10400, {})
                world.visits.story_transfer.assert_not_awaited()
                session.conn.abort.assert_not_called()
        for position in (STAND, COACH7):
            with self.subTest(position=position):
                world, session, player = self.make(origin=5, position=position)
                await coach.enter(world, session, 5, b'', {'position': list(COACH7)})
                session.reply.assert_awaited_once_with('rpc_enter_space_back', 5, 10400, {})
                world.visits.story_transfer.assert_not_awaited()

    async def test_jinling_to_jiangnan_lands_on_wankie_coach_or_entrance(self):
        world, session, player = self.make(origin=7, position=JINLING_ENTRANCE)
        await coach.enter(world, session, 5, b'', {'position': list(NPC25)})
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, STAND, STAND_YAW, 'coach')
        session.reply.assert_not_awaited()
        world, session, player = self.make(origin=7, position=JINLING_ENTRANCE)
        await coach.enter(world, session, 5, '', {'position': list(COACH7)})
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, COACH7, 0.0, 'coach')
        west = coach.coach_stand_point(self.tw.get('spaces.s5.transportation_npc', 8))
        for cntl, landing in (({}, (ENTRANCE, ENTRANCE_YAW)),
                              ({'position': [1.0, 2.0, 3.0]}, west),
                              ({'position': [COACH7[0] + 60.0, COACH7[1], COACH7[2]]},
                               (STAND, STAND_YAW))):
            with self.subTest(cntl=cntl):
                world, session, player = self.make(origin=7, position=JINLING_ENTRANCE)
                await coach.enter(world, session, 5, b'', cntl)
                world.visits.story_transfer.assert_awaited_once_with(
                    player, 5, *landing, 'coach')
                session.reply.assert_not_awaited()

    async def test_jiangnan_to_yunmeng_keeps_the_client_coach_point(self):
        point = (YUNMENG_COACH[0] + math.sin(YUNMENG_YAW) * 1.5, YUNMENG_COACH[1],
                 YUNMENG_COACH[2] + math.cos(YUNMENG_YAW) * 1.5)
        world, session, player = self.make(origin=5, position=ENTRANCE)
        await coach.enter(world, session, 8, b'', {'position': list(point)})
        (got_player, dest, xyz, yaw, reason), _ = world.visits.story_transfer.await_args
        self.assertIs(got_player, player)
        self.assertEqual((dest, reason), (8, 'coach'))
        for got, want in zip(xyz, point):
            self.assertAlmostEqual(got, want, places=9)
        self.assertAlmostEqual(yaw, YUNMENG_YAW - math.pi, places=9)
        session.reply.assert_not_awaited()

    async def test_enter_refuses_unsafe_states_with_invalid_spaceno(self):
        def made(**flags):
            world, session, player = self.make(
                origin=flags.get('origin', 5), position=ENTRANCE,
                level=flags.get('level', 1))
            if flags.get('dead'):
                player.combat = SimpleNamespace(dead=True)
            if 'travel' in flags:
                player.travel = flags['travel']
            if 'story_movie' in flags:
                player.story_movie = flags['story_movie']
            return world, session, player

        checks = [
            (dict(dead=True), 5, b'', {'position': list(NPC25)}),
            (dict(travel=False), 5, b'', {'position': list(NPC25)}),
            (dict(story_movie=object()), 5, b'', {'position': list(NPC25)}),
            (dict(), 5, b'space-id', {'position': list(NPC25)}),
            (dict(), 5, 'space-id', {'position': list(NPC25)}),
            (dict(origin=74), 5, b'', {'position': list(NPC25)}),
            (dict(origin=2050), 5, b'', {'position': list(NPC25)}),
        ]
        world, session, player = made(origin=33)
        await coach.enter(world, session, 5, b'', {'position': list(NPC25)})
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, STAND, STAND_YAW, 'coach')
        for flags, dest, spaceid, cntl in checks:
            with self.subTest(flags=flags, dest=dest, spaceid=spaceid):
                world, session, player = made(**flags)
                await coach.enter(world, session, dest, spaceid, cntl)
                session.reply.assert_awaited_once_with(
                    'rpc_enter_space_back', dest,
                    dungeon.ERR_ENTER_SPACE_OF_INVALID_SPACENO, {})
                world.visits.story_transfer.assert_not_awaited()
                session.conn.abort.assert_not_called()
        world, session, player = made()
        world.visits.is_dungeon = Mock(return_value=True)
        await coach.enter(world, session, 5, b'', {'position': list(NPC25)})
        session.reply.assert_awaited_once_with('rpc_enter_space_back', 5, 10400, {})
        world.visits.story_transfer.assert_not_awaited()

    async def test_enter_checks_destination_level_limit(self):
        world, session, player = self.make(origin=5, position=ENTRANCE, level=1)
        await coach.enter(world, session, 12210, b'', {})
        session.reply.assert_awaited_once_with(
            'rpc_enter_space_back', 12210, dungeon.ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT, {})
        world.visits.story_transfer.assert_not_awaited()
        world, session, player = self.make(origin=5, position=ENTRANCE, level=60)
        await coach.enter(world, session, 12210, b'', {})
        world.visits.story_transfer.assert_awaited_once_with(
            player, 12210, (355.0, 5.7, 351.0), -1.6789000034332275, 'coach')
        session.reply.assert_not_awaited()

    async def test_enter_logs_a_refused_transfer_and_does_not_reply(self):
        world, session, player = self.make(origin=5, position=ENTRANCE)
        world.visits.story_transfer.side_effect = MoveError('too_fast')
        await coach.enter(world, session, 5, b'', {'position': list(NPC25)})
        session.log.assert_called_once_with('protocol', event='coach_transfer_failed', dest=5)
        session.reply.assert_not_awaited()
        session.conn.abort.assert_not_called()

    async def test_enter_ignores_missing_pending_or_mismatched_players(self):
        world, session, player = self.make()
        player.pending = True
        await coach.enter(world, session, 5, b'', {'position': list(NPC25)})
        session.reply.assert_not_awaited()
        world.visits.story_transfer.assert_not_awaited()
        player.pending = False
        other = SimpleNamespace(entity=SimpleNamespace(guid=1))
        await coach.enter(world, other, 5, b'', {'position': list(NPC25)})
        world.visits.story_transfer.assert_not_awaited()
        session.state = 'LOGIN'
        await coach.enter(world, session, 5, b'', {'position': list(NPC25)})
        session.reply.assert_not_awaited()
        session.state = 'IN_GAME'
        world.players.clear()
        await coach.enter(world, session, 5, b'', {'position': list(NPC25)})
        session.reply.assert_not_awaited()
        world.visits.story_transfer.assert_not_awaited()


class Navigate(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.registry = Registry(catalog=RpcCatalog.load(EXPORT)).current
        cls.route = cls.registry.by_name[NAVIGATE]

    def make(self, origin=5, position=ENTRANCE):
        world = SimpleNamespace(
            tw=self.tw, players={},
            visits=SimpleNamespace(story_transfer=AsyncMock(),
                                   is_dungeon=Mock(return_value=False)))
        world.app = SimpleNamespace(world=world)
        session = SimpleNamespace(
            state='IN_GAME', entity=SimpleNamespace(guid=1), reply=AsyncMock(),
            conn=SimpleNamespace(abort=Mock()), log=Mock(), app=world.app)
        player = SimpleNamespace(
            actor=SimpleNamespace(body=SimpleNamespace(spaceno=origin,
                                                       position=tuple(position))),
            session=session, lock=asyncio.Lock(), pending=False,
            combat=SimpleNamespace(dead=False), travel=True, story_movie=None)
        world.players[1] = player
        return world, session, player

    async def send(self, world, session, *args):
        await self.route.handler(session, NAVIGATE, args)

    def test_route_is_served_by_imp_fenxi_with_catalog_shapes(self):
        self.assertEqual(self.route.handler.__module__,
                         'hjyy.entities.avatar_members.imp_fenxi')
        self.assertEqual(self.route.handler.__name__, 'navigate')
        self.assertEqual(set(self.registry.modules['imp_fenxi']),
                         {NAVIGATE, 'rpc_fenxi_unlock_story_line',
                          'rpc_fenxi_change_story_line'})
        self.assertEqual((self.route.arity, self.route.requires), ((0, 1), 'catalog'))
        self.assertEqual(self.route.wire_signatures, ((0, ()), (1, ()), (0, ('pos',))))
        self.assertEqual(self.route.match_keywords(0, {'pos': [1, 2, 3]}), ('pos',))
        evidence = RpcCatalog.load(EXPORT).by_name[NAVIGATE]
        self.assertTrue(self.route.signatures.issubset(set(evidence.sampled_arities)))
        self.assertEqual(evidence.sampled_arities, ((0, 0), (0, 1), (1, 0)))

    async def test_valid_same_map_coach_points_teleport_without_reply(self):
        world, session, player = self.make()
        await self.send(world, session, list(NPC25))
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, STAND, STAND_YAW, 'navigate_coach')
        session.reply.assert_not_awaited()
        session.log.assert_not_called()
        world, session, player = self.make()
        await self.send(world, session, list(COACH7))
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, COACH7, 0.0, 'navigate_coach')
        session.reply.assert_not_awaited()
        # The keyword 'pos' shape flattens to one positional argument.
        world, session, player = self.make()
        await self.send(world, session, {'pos': list(NPC25)})
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, STAND, STAND_YAW, 'navigate_coach')
        world, session, player = self.make()
        await self.send(world, session, 5, list(NPC25), 1.0)
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, STAND, STAND_YAW, 'navigate_coach')
        world, session, player = self.make()
        await self.send(world, session, {'position': list(NPC25), 'spaceno': 5})
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, STAND, STAND_YAW, 'navigate_coach')
        # Starting at another coach is allowed.
        coach1 = self.tw.rows['spaces.s5.transportation_npc'][1]
        world, session, player = self.make(position=COACH7)
        await self.send(world, session, list(coach1['position']))
        world.visits.story_transfer.assert_awaited_once_with(
            player, 5, coach1['position'], 0.0, 'navigate_coach')

    async def test_arbitrary_points_wrong_maps_and_unsafe_states_are_ignored(self):
        for args in ((), ('x',), (7, list(NPC25)), ({'pos': list(NPC25), 'spaceno': 7},),
                     (5, 'x')):
            world, session, player = self.make()
            with self.subTest(args=args):
                await self.send(world, session, *args)
                session.log.assert_called_once_with(
                    'protocol', event='navigate_set_to_pos_refused', reason='position')
                world.visits.story_transfer.assert_not_awaited()
                session.reply.assert_not_awaited()
        cases = ((ENTRANCE, ([1.0, 2.0, 3.0],)),
                 (ENTRANCE, ([COACH7[0] + 60.0, COACH7[1], COACH7[2]],)),
                 (ENTRANCE, (NPC25[0], NPC25[1] - 40.0, NPC25[2])),
                 (STAND, (list(COACH7),)),
                 (STAND, (list(NPC25),)),
                 (COACH7, (list(NPC25),)))
        for position, args in cases:
            world, session, player = self.make(position=position)
            with self.subTest(position=position, args=args):
                await self.send(world, session, *args)
                session.log.assert_called_once_with(
                    'protocol', event='navigate_set_to_pos_refused', reason='not_coach')
                world.visits.story_transfer.assert_not_awaited()
                session.reply.assert_not_awaited()
        for change in ('dead', 'travel', 'story_movie'):
            world, session, player = self.make()
            if change == 'dead':
                player.combat = SimpleNamespace(dead=True)
            elif change == 'travel':
                player.travel = False
            else:
                player.story_movie = object()
            with self.subTest(change=change):
                await self.send(world, session, list(NPC25))
                session.log.assert_called_once_with(
                    'protocol', event='navigate_set_to_pos_refused', reason='state')
                world.visits.story_transfer.assert_not_awaited()
        for origin in (33, 2050):
            world, session, player = self.make(origin=origin)
            await self.send(world, session, list(NPC25))
            session.log.assert_called_once_with(
                'protocol', event='navigate_set_to_pos_refused', reason='state')
            world.visits.story_transfer.assert_not_awaited()
        world, session, player = self.make()
        world.visits.is_dungeon = Mock(return_value=True)
        await self.send(world, session, list(NPC25))
        session.log.assert_called_once_with(
            'protocol', event='navigate_set_to_pos_refused', reason='state')
        world.visits.story_transfer.assert_not_awaited()

    async def test_transfer_failure_is_logged_without_reply(self):
        world, session, player = self.make()
        world.visits.story_transfer.side_effect = MoveError('too_fast')
        await self.send(world, session, list(NPC25))
        session.log.assert_called_once_with('protocol', event='navigate_set_to_pos_failed',
                                            dest=5)
        session.reply.assert_not_awaited()

    async def test_navigate_ignores_missing_pending_or_out_of_game_players(self):
        world, session, player = self.make()
        player.pending = True
        await self.send(world, session, list(NPC25))
        session.log.assert_not_called()
        world.visits.story_transfer.assert_not_awaited()
        player.pending = False
        session.state = 'LOGIN'
        await self.send(world, session, list(NPC25))
        session.log.assert_not_called()
        session.state = 'IN_GAME'
        world.players.clear()
        await self.send(world, session, list(NPC25))
        session.log.assert_not_called()
        world.visits.story_transfer.assert_not_awaited()
