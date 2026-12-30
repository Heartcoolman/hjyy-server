"""TW 63.1.1.79. Movement ownership and landing receipts, server-only draft."""
from dataclasses import replace
from itertools import permutations
import math
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.entities.avatar_members import imp_cutscene, imp_local_queries
from hjyy.protocol.entity_id import new_id
from hjyy.services import (chapter, cutscene_motion, ground_motion, monsters, movement,
                           navigation_data, p10_scene, p10_scene_fall as fall,
                           story_navigation as story, xianyu_roof as nav)
from hjyy.services.combat import Cast
from hjyy.services.dungeon_flow import DungeonFlow
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from tests.unit import test_autonav_qfly_engine as qfly, test_jinling_air as jinling
from tests.unit.test_ew8b_portal51_deck_nav48 import DECK


class RouteOne(unittest.IsolatedAsyncioTestCase):
    jump = jinling.JinlingAir.jump
    move = jinling.JinlingAir.move
    begin = qfly.PublicFlight.begin
    arm = qfly.PublicFlight.arm
    stop = qfly.PublicFlight.stop
    sample = qfly.PublicFlight.sample
    to_roof = qfly.PublicFlight.to_roof

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        qfly.PublicFlight.setUp(self)
        p = self.p
        p.roof = p.roof_retry = p.story_movie = None
        p.session.app.codec = self.world.app.codec
        self.world.app.config = SimpleNamespace(auto_chapter=False, catalog_items=False)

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
        for dy in (1.65, -4.878):  # Jinling platform and recorded downward return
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
                        self.assertIsNot(p.actor.body, self.home)
                        self.assertEqual(self.home.position, self.origin)
                        t = 2. + i * .1
                        if event == 'contact':
                            p.air.contact(p, True, t)
                        elif event == 'land':
                            await self.jump(t, 2113)
                        else:
                            self.move(t, target)
                            self.move(t+.04, target)
                    self.assertIs(p.actor.body, self.home)
                    self.assertEqual(self.home.position, target)

    async def test_no_payment_repeat_start_fake_land_and_timeout(self):
        p, air = self.p, self.p.air
        p.state['jump'].update(JP=0., JP_resume_ts=1.)
        await self.jump(1., 305)
        self.assertFalse(air.active)
        p.state['jump']['JP'] = p.state['attr']['QINGGONG_VALUE']
        await self.jump(1.1, 305)
        deadline, paid = air.deadline, p.state['jump']['JP']
        air.contact(p, False, 1.12)
        x, y, z = self.origin
        self.move(1.4, (x, y+2., z))
        await self.jump(1.5, 305)
        self.assertEqual((air.deadline, p.state['jump']['JP']), (deadline, paid))
        with self.assertRaises(movement.MoveError):
            self.move(1.6, (x, y+10., z))
        await self.jump(1.7, 2081)
        # A single paid restart is possible only inside one transport window.
        await self.jump(2.1, 305)
        self.assertEqual(air.jump_state, 0)
        self.assertFalse(air.contact(p, True, 2.2))
        self.assertFalse(self.move(2.3, (x, y+2., z)))
        self.assertIsNot(p.actor.body, self.home)
        self.assertTrue(await air.tick(p, deadline))
        self.assertIs(p.actor.body, self.home)
        self.assertEqual(self.home.position, self.origin)
        self.assertIsNone(p.travel.landing)

    async def test_bare_fall_notice_does_not_buy_rise(self):
        await self.jump(1., 1169)
        self.p.air.contact(self.p, False, 1.01)
        x, y, z = self.origin
        with self.assertRaises(movement.MoveError):
            self.move(1.3, (x, y+2., z))
        self.assertTrue(await self.p.air.tick(self.p, self.p.air.deadline))
        self.assertEqual(self.home.position, self.origin)

    async def test_fall_never_replenishes_horizontal_balance(self):
        p, (x, y, z) = self.p, self.origin
        await self.jump(1., 337)
        p.air.contact(p, False, 1.01)
        self.move(1.35, (x, y+2., z))
        await self.jump(1.4, 1105)
        limits = p.travel.limits
        def available():
            return p.air.axis_credit(p, 1.55, limits.max_speed, limits.burst)[0]
        credit = available()
        self.move(1.55, (x+.01, y-2., z))
        self.assertAlmostEqual(available(), credit-.01)
        with self.assertRaises(movement.MoveError):
            self.move(1.55, (x+credit+.01, y-2., z))

    async def test_real_roof_corridors_allow_buffered_progress_but_require_valid_stop(self):
        for serial, model in ((630, 1003), (847, 1002)):
            with self.subTest(serial=serial):
                self.setUp()
                model_row = navigation_data.load()['models'][str(model)]
                self.home.school, self.home.body_type = model_row['school'], model_row['body']
                row = self.tw.get('spaces.s7.navipoint', serial)
                self.home.position = row['position']
                self.end = row['qinggong_coordinate']
                self.data.update(graph=model_row['graph'].encode(), flag=row['qinggong_choice'],
                                 dest=list(self.end))
                flight = await self.arm()
                for t, xyz in flight.motion.keys:
                    if t > flight.motion.reach:
                        break
                    # Hold several updates and deliver them together. The
                    # 3-D path stays valid without a frame-perfect clock.
                    self.sample(flight, max(t, 2*nav.JITTER), xyz)
                self.assertTrue(flight.passed)
                finish = flight.started + flight.motion.end
                self.assertFalse(flight.can_stop(self.p, [list(self.origin), True], finish))
                self.assertFalse(flight.can_stop(self.p, [list(self.end), True],
                                                 flight.started + flight.motion.reach))
                await self.stop(finish)
                self.world.transform_locked.assert_awaited_once_with(
                    self.p, self.end, self.home.yaw, source='navigation_flight')

    async def test_no_flight_for_gap_start_only_or_missing_midpoint_and_live_wall(self):
        self.assertEqual(navigation_data.load()['counts']['gaps'], 558)
        # TW s15233.nav_data 105→104 lacks the independent No=2 witness.
        self.assertFalse(any(set(r['nodes']) == {104, 105}
                             for r in navigation_data.load()['edges']['15233']))
        await self.begin()
        await self.stop(1.2)
        flight = await self.arm()
        await self.stop(flight.started + flight.motion.end)
        flight = await self.arm()
        with self.assertRaises(movement.MoveError):
            self.sample(flight, .1, self.end)
        flight = await self.arm()
        self.to_roof(flight)
        with patch.object(nav, 'blocked_segment', return_value=True):
            await self.stop(flight.started + flight.motion.end)
        self.world.transform_locked.assert_not_awaited()

    async def test_mode_is_read_only_and_local_clock_and_stop_use_gateway_frame(self):
        p = self.p
        p.session.frame_received_at = 0.
        sid = self.world.app.codec.wire(p.space_id)
        await story.local_move(p.session, story.START, [sid])
        flight = nav.navigation(p)
        self.assertEqual(flight.started, 0.)
        self.assertIs(p.air.mode(p, .1), movement.Motion.GROUND)
        p.session.frame_received_at = .2
        await imp_local_queries._publish(p.session, sync_event('JumpDes'), self.data)
        self.assertEqual(flight.started, .2)
        sequence = p.travel.sequence
        self.assertIs(p.air.mode(p, .3), movement.Motion.NAVIGATION)
        self.assertIs(p.air.mode(p, 20.), movement.Motion.GROUND)
        self.assertIs(nav.navigation(p), flight)
        self.assertEqual(p.travel.sequence, sequence)
        p.session.frame_received_at = .4
        with patch.object(player_avatar, 'flush_pending_correction', new=AsyncMock(), create=True) as flush:
            await story.local_move(p.session, story.STOP, [list(self.end), True])
            flush.assert_awaited_once_with(p, .4)
        self.assertIsNone(nav.navigation(p))
        self.world.transform_locked.assert_not_awaited()

    def test_guide_landing_scoped_and_single_use_without_tile_queries(self):
        # EW7 deck. Server-accepted pre-skill pose and matching terminal combo STOP.
        p, body = self.p, self.home
        body.school, body.body_type, body.spaceno = 3, 0, 74
        body.position = DECK[6973][1]
        p.state[chapter.TASKS] = {chapter.CURRENT: b'q', b'q': dict(No=15248, state=chapter.DOING)}
        p.state['guides'] = {b'g': dict(No=91, is_finished=True)}
        jump = story._guide_jump(self.world, p, nav.scope(p), DECK[6994][0])
        payload = dict(graph=self.tw.get('model', 1002)['navigation_fly_graph'].encode(),
                       flag=0, anim_name=b'qfly', dest=list(jump.candidates[0].dest))
        self.assertIsNotNone(jump.arm(p, payload, now=DECK[6995][0]))
        t, body.position = DECK[7040]
        p.travel.check(body.position, body.position, body.yaw, 0., t, player=p)
        now, xyz = DECK[7123]
        row = self.tw.get('skill', '3203_1')
        cast = Cast(row, None, 3201, 3, p.view.epoch, b'', now)
        p.combat.last_ended = cast.epoch, cast.main, row['id'], cast.tid
        for disabled in ('0', '1'):
            with (patch.dict(os.environ, HJYY_TEST_NO_ARCHIVE=disabled),
                  patch.object(ground_motion.GroundMotion, 'query', side_effect=AssertionError)):
                landing = story.GuideLanding(jump, cast, DECK[7036][0])
                self.assertTrue(landing.stopped(p, [list(xyz), True], DECK[7122][0]))
                self.assertFalse(landing.covers(p, xyz, now, 4.))
                landing.contact = DECK[7118][0]
                with patch.object(p.view, 'epoch', p.view.epoch+1):
                    self.assertFalse(landing.covers(p, xyz, now, 4.))
                with patch.dict(p.state[chapter.TASKS], {chapter.CURRENT: None}):
                    self.assertFalse(landing.covers(p, xyz, now, 4.))
                with patch.dict(p.state[chapter.TASKS][b'q'], No=50606):
                    self.assertFalse(landing.covers(p, xyz, now, 4.))
                self.assertTrue(landing.covers(p, xyz, now, 4.))
                self.assertFalse(landing.covers(p, xyz, now, 4.))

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
        with patch.object(player_avatar, 'time', SimpleNamespace(monotonic=lambda: 2.)):
            await player_avatar.move(session, pb.ForwardPosInfo(entityid=pid, pos=info))
        self.assertEqual(self.home.position, origin)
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

    async def test_only_checked_landing_can_pay_one_fall_report(self):
        p = self.p
        x, y, z = self.origin
        await self.jump(1., 337)
        p.air.contact(p, False, 1.01)
        self.move(1.35, (x, y+2., z))
        await self.jump(1.5, 1105)
        self.move(2., (x, y-2., z))
        self.move(2.05, (x, y-2., z))
        await self.jump(2.1, 2113)
        self.assertIsNone(p.travel.landing)
        self.assertTrue(p.air.contact(p, True, 2.2))
        p.session.frame_received_at = 2.3
        data = p10_scene.local(self.world, p)
        args = [round(p.travel.landing.height), False]
        cfg = fall._config(self.world, p)
        with patch.object(fall, 'finish', AsyncMock()), patch.object(fall, 'deliver', AsyncMock()):
            await fall._report(self.world, p, data, dict(is_disabled=False), cfg, args)
            self.assertIsNone(p.travel.landing)
            with self.assertRaisesRegex(p10_scene.Refused, 'unobserved_fall'):
                await fall._report(self.world, p, data, dict(is_disabled=False), cfg, args)
