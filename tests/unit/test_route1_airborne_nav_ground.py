"""TW 63.1.1.79. Movement ownership, finite poses and landing receipts, server-only draft."""
from collections import defaultdict
from dataclasses import replace
from itertools import permutations
import math
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.entities.avatar_members import imp_cutscene
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import (chapter, cutscene_motion, ground_motion, monsters, movement,
                           p10_scene, p10_scene_fall as fall)
from hjyy.services.dungeon_flow import DungeonFlow
from hjyy.services.tw_data import TwData
from tests.unit import test_jinling_air as jinling


class RouteOne(unittest.IsolatedAsyncioTestCase):
    jump = jinling.JinlingAir.jump
    move = jinling.JinlingAir.move

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        jinling.JinlingAir.setUp(self)
        p = self.p
        self.origin = self.home.position
        p.space_id = new_id()
        app = p.session.app
        app.world = self.world
        app.codec = IdCodec('base64')
        app.counters = defaultdict(int)
        app.config = SimpleNamespace(auto_chapter=False, catalog_items=False)
        app.space = SimpleNamespace(occupants={self.home.id: self.home})
        self.world.app.codec = app.codec
        self.world.app.counters = app.counters
        self.world.app.config = app.config
        self.world.transform_locked = AsyncMock()
        p.session.char = self.home
        p.session.entity = p.actor.entity
        self.world.players[p.guid] = p

    def test_ground_pursuit_uses_own_support_or_waits(self):
        p = self.p
        point = monsters.MonsterPoint.load(self.tw, 2040, 31)
        origin = point.location.position
        self.home.spaceno = point.scene
        self.home.position = self.tw.get('spaces.s2040.navipoint', 50)['qinggong_coordinate']
        p.air.on_land = False
        self.assertIs(ground_motion.shared(), ground_motion.shared())
        for task in (None, new_id()):
            mob = monsters.Monster(replace(point, task_id=task), origin, point.location.yaw,
                                   point.attrs, target=p.actor.entity.wire_id)
            floor = ground_motion.Support('supported', origin[1], (point.location,))
            with (patch.object(movement, '_resources', create=True, side_effect=AssertionError),
                  patch.object(monsters.Monster, 'select_target', return_value=p),
                  patch.object(ground_motion, 'shared') as shared):
                query = shared.return_value.query
                query.side_effect = [ground_motion.UNAVAILABLE, floor]
                mob.advance(self.world, p, None, .1)
                self.assertEqual(mob.position, origin)
                mob.advance(self.world, p, None, .2)
                self.assertEqual(query.call_count, 2)
                self.assertEqual(query.call_args.args[2][1], origin[1])
                self.assertEqual(mob.position[1], origin[1])
                self.assertLess(math.dist(mob.position, self.home.position),
                                math.dist(origin, self.home.position))

    async def test_paid_platforms_accept_all_orders_of_land_contact_and_final_poses(self):
        for dy in (1.65, -4.878):
            for order in permutations(('land', 'contact', 'position')):
                with self.subTest(height=dy, order=order):
                    self.setUp()
                    p = self.p
                    x, y, z = self.origin
                    await self.jump(1., 337)
                    p.air.contact(p, False, 1.01)
                    self.move(1.35, (x, y+2.524, z))
                    target = x+.01, y+dy, z
                    for i, event in enumerate(order):
                        t = 2. + i * .1
                        if event == 'contact':
                            p.air.contact(p, True, t)
                        elif event == 'land':
                            await self.jump(t, 2113)
                        else:
                            self.move(t, target)
                            self.move(t+.04, target)
                    self.assertEqual(self.home.position, target)
                    self.assertFalse(p.air.active)
                    self.assertTrue(p.air.on_land)
                    # Every ordering settles exactly one explicit-height fall receipt.
                    self.assertIsNotNone(p.travel.landing)
                    self.assertAlmostEqual(p.travel.landing.height, 2.524 - dy, places=4)
                    self.assertEqual(p.travel.landing.epoch, p.view.epoch)

    async def test_repeat_start_does_not_double_charge_and_land_ends_flight(self):
        p, air = self.p, self.p.air
        p.state['jump'].update(JP=0., JP_resume_ts=1.)
        await self.jump(1., 305)
        self.assertFalse(air.active)
        p.state['jump']['JP'] = p.state['attr']['QINGGONG_VALUE']
        await self.jump(1.1, 305)
        self.assertTrue(air.active)
        deadline, paid = air.deadline, p.state['jump']['JP']
        air.contact(p, False, 1.12)
        x, y, z = self.origin
        self.move(1.4, (x, y+2., z))
        self.assertEqual(self.home.position, (x, y+2., z))
        await self.jump(1.5, 305)
        self.assertEqual((air.deadline, p.state['jump']['JP']), (deadline, paid))
        await self.jump(1.7, 2081)
        self.assertFalse(air.active)
        self.assertEqual(air.jump_state, 0)
        self.assertTrue(air.on_land)
        self.assertEqual(self.home.position, (x, y+2., z))
        self.assertFalse(air.contact(p, True, 2.2))

    async def test_contact_before_final_height_still_records_fall_receipt(self):
        p, x, y, z = self.p, *self.origin
        await self.jump(10., 337)
        # Client contact/land RPC arrives before the final high-to-ground Y frame.
        self.assertTrue(p.air.contact(p, True, 10.25))
        self.assertIsNone(p.travel.landing)
        self.move(10.3, (x, y - 6., z))  # explicit Y frame arrives out of order
        self.assertIsNotNone(p.travel.landing)
        self.assertAlmostEqual(p.travel.landing.height, 6., places=4)
        # A new jump clears the stale receipt immediately.
        await self.jump(11., 337)
        self.assertIsNone(p.travel.landing)
        self.assertEqual(self.world.app.counters.get('rejected_moves', 0), 0)

    async def test_movie_owns_no_pose_and_only_matching_callback_can_stop_once(self):
        p, session = self.p, self.p.session
        self.home.spaceno = 2040
        self.home.position = origin = self.tw.get('spaces.s2040.navipoint', 50)['position']
        session.app.space = SimpleNamespace(occupants={self.home.id: self.home})
        session.char = self.home
        pid, callback, number = session.entity.wire_id, new_id(), 204005
        flow = SimpleNamespace(playing={}, issued_movies={(pid, callback)}, movies={callback: number})
        flow.movie_notice = DungeonFlow.movie_notice.__get__(flow)
        inst = SimpleNamespace(flow=flow, members_in_space={pid})
        self.world.dungeons = SimpleNamespace(instance_for_player=lambda _: inst)
        session.frame_received_at = 1.
        await imp_cutscene.prologue(session, imp_cutscene.START, [number, callback, 0])
        movie = p.air.playback
        self.assertEqual(movie.deadline, 1. + movement.MOVIE_TIMEOUT)
        session.frame_received_at = 2.
        await imp_cutscene.prologue(session, imp_cutscene.START, [number, callback, 0])
        await imp_cutscene.prologue(session, imp_cutscene.STOP, [number, new_id(), 0, 1])
        self.assertIs(p.air.playback, movie)
        pose = cutscene_motion.branches(number, self.home.body_type)[0][1]['position']
        info = pb.PositionInfo(pos=pb.Position(x=pose[0], y=pose[1], z=pose[2]))
        moves = session.app.counters['moves']
        with patch.object(player_avatar, 'time', SimpleNamespace(monotonic=lambda: 2.)):
            await player_avatar.move(session, pb.ForwardPosInfo(entityid=pid, pos=info))
        self.assertEqual(self.home.position, origin)
        self.assertEqual(session.app.counters['moves'], moves)
        self.assertEqual(session.app.counters['rejected_moves'], 0)
        self.assertIs(p.air.mode(p, movie.deadline), movement.Motion.GROUND)
        self.assertIs(p.air.playback, movie)
        await imp_cutscene.prologue(session, imp_cutscene.STOP, [number, callback, 0, 1])
        await imp_cutscene.prologue(session, imp_cutscene.START, [number, callback, 0])
        self.assertIsNone(p.air.playback)
        self.assertNotIn((pid, callback), flow.issued_movies)

    async def test_expired_task_movie_releases_movement_without_teleport(self):
        p = self.p
        movie = SimpleNamespace(number=chapter.GLIDER_SCENE, client_id=new_id(), epoch=p.view.epoch)
        p.story_movie = movie
        p.air.play(p, movie.number, movie.client_id, 1.)
        deadline = p.air.playback.deadline
        self.assertFalse(p.air.stop_playback(p, movie.number, movie.client_id, deadline))
        self.assertIsNone(p.story_movie)
        self.assertIsNone(p.air.playback)
        self.assertEqual(self.home.position, self.origin)
        self.world.transform_locked.assert_not_awaited()

    async def test_landing_contact_records_one_fall_receipt_consumed_once(self):
        p = self.p
        x, y, z = self.origin
        await self.jump(1., 337)
        p.air.contact(p, False, 1.01)
        self.move(1.35, (x, y+5., z))
        self.move(1.5, (x, y-2., z))
        self.assertTrue(p.air.contact(p, True, 1.6))
        self.assertFalse(p.air.active)
        self.assertIsNotNone(p.travel.landing)
        self.assertAlmostEqual(p.travel.landing.height, 7., places=4)
        p.session.frame_received_at = 1.7
        data = p10_scene.local(self.world, p)
        args = [round(p.travel.landing.height), False]
        cfg = fall._config(self.world, p)
        with patch.object(fall, 'finish', AsyncMock()), patch.object(fall, 'deliver', AsyncMock()), \
                patch.object(fall, 'commit', AsyncMock(return_value=())) as commit:
            await fall._report(self.world, p, data, dict(is_disabled=False), cfg, args)
            self.assertIsNone(p.travel.landing)
            with self.assertRaisesRegex(p10_scene.Refused, 'unobserved_fall'):
                await fall._report(self.world, p, data, dict(is_disabled=False), cfg, args)
