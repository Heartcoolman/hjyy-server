"""TW 63.1.1.79, route1-2-android-20261231, server-only draft.

Protocol row numbers refer to main except the deck and map (pure).
Times are server seconds with a common offset removed per run. Use the
last checked yaw for rejected packets and TW placements for missing locks.
"""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.entities import player_avatar
from hjyy.protocol.entity_id import new_id
from hjyy.services import airwalls, movement, p10_scene_rides, p12_pvp_guild_gaps as rooms
from hjyy.services import qinggong, revive, xianyu_roof as nav
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from tests.unit import test_route1_2_android_tails as replay

# P10401, P10427–39. No old server corrections are used as input.
DUMMY = (
    (646.730414, (133.9053497314453, 33.931087493896484, 60.28927230834961)),
    (647.625152, (134.5826416015625, 34.18914031982422, 58.669368743896484)),
    (647.659600, (134.11550903320312, 34.172752380371094, 59.32941818237305)),
    (647.698400, (133.25656127929688, 34.14016342163086, 60.54310989379883)),
    (647.739400, (132.0894775390625, 34.08998489379883, 62.192176818847656)),
    (647.818900, (130.809814453125, 33.946311950683594, 64.00032043457031)),
    (647.859300, (130.809814453125, 33.93117141723633, 64.00032043457031)),
)
DUMMY_YAW = -.615889847278595
HARBOR = (155.96041870117188, -220.2645263671875, 403.2734680175781)
TURN = (155.959228515625, -220.2645263671875, 403.31427001953125)
END = (155.1691131591797, -220.2645263671875, 411.0037841796875)
HIGH = (122.65567016601562, 39.00171661376953, 105.52757263183594)
STAND = (
    (487.784814, (122.65277862548828, 39.00171661376953, 105.51632690429688)),
    (487.865123, (122.64085388183594, 39.00171661376953, 105.46996307373047)),
    (487.904894, (122.64281463623047, 39.00171661376953, 105.47759246826172)),
    (487.944894, (122.64749908447266, 39.00171661376953, 105.49578857421875)),
    (488.064641, (122.65230560302734, 39.00313949584961, 105.53116607666016)),
    (488.104137, (122.65229034423828, 39.003150939941406, 105.53121185302734)),
)
DECK = (-45.355594635009766, 1.940429449081421, 48.601497650146484)
TAIL = (-44.50813293457031, 12.042743682861328, 48.85930252075195)


def crossing(wall):
    x, y, z = wall['barrier_position']
    yaw = wall.get('orientation', 0.)
    span = (wall.get('thickness') or .02)/2 + .1
    return tuple((x+i*math.sin(yaw), y+wall['height']/2, z+i*math.cos(yaw))
                 for i in (-span, span))


class Mobility(unittest.IsolatedAsyncioTestCase):
    setUp = replay.Replay.setUp
    cast = replay.Replay.cast
    pay = replay.Replay.pay
    end = replay.Replay.end
    jump = replay.Replay.jump
    move = replay.Replay.move
    lock = replay.Replay.lock

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def anchor(self, scene, when, point, yaw):
        self.home.spaceno, self.home.position, self.home.yaw = scene, point, yaw
        self.move(when, point)

    def pose(self, when, point, yaw):
        body = self.p.actor.body
        body.position = self.t.check(body.position, point, yaw, 0., when, player=self.p)
        body.yaw = yaw

    def test_harbor_p14447_p14461_separate_old_step_from_signed_translation(self):
        self.anchor(2040, 305.887195, HARBOR, 3.1122443675994873)
        yaw = 3.0392003059387207
        self.cast(407, 1, 306.007941, target=self.lock(70), yaw=self.home.yaw)
        motion = self.t.skill
        self.pose(306.014162, TURN, yaw)
        self.assertEqual((motion.origin, motion.used), (TURN, 0.))
        residual = math.dist(HARBOR, TURN)
        self.assertAlmostEqual(residual, .0408, places=4)
        self.assertAlmostEqual(self.t.remaining, self.t.limits.burst - residual)
        self.pose(306.050474, TURN, yaw)
        self.pose(306.608421, (155.65863037109375, -220.2645263671875, 406.2397766113281), yaw)
        self.pose(306.686877, END, yaw)
        self.pose(306.726274, END, yaw)
        self.assertAlmostEqual(motion.used, motion.distance, places=4)
        self.assertAlmostEqual(self.t.horizontal_used, motion.distance, places=4)
        self.assertAlmostEqual(motion.distance, 7.73, places=4)
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            self.pose(306.726274, TURN, yaw)

    async def test_reverse_ground_steps_do_not_aim_or_pay_for_roll(self):
        # P10793–10830, P11038–11083. All three first steps precede contact loss.
        runs = (
            (DUMMY, 647.6205, DUMMY_YAW, -.7253084182739258),
            (((702.247702, (134.58287048339844, 34.18950271606445, 61.21385955810547)),
              (703.4588, (134.57740783691406, 34.2004280090332, 58.89662170410156)),
              (703.5262, (133.23876953125, 34.120243072509766, 60.70674133300781)),
              (703.6063, (131.0100860595703, 33.976444244384766, 63.72037887573242)),
              (703.6480, (130.6890106201172, 33.931175231933594, 64.15455627441406))),
             703.4504, -.636765718460083, -.9530211687088013),
            (((727.693664, (133.66514587402344, 33.93101119995117, 59.95953369140625)),
              (728.4715, (134.58236694335938, 34.192901611328125, 58.68702697753906)),
              (728.5396, (133.27874755859375, 34.11274337768555, 60.51911544799805)),
              (728.6192, (131.1314697265625, 33.970272064208984, 63.53685760498047)),
              (728.6591, (130.79383850097656, 33.931175231933594, 64.0113525390625))),
             728.4634, -.6184361577033997, -.6285159587860107),
        )
        for frames, start, yaw, facing in runs:
            with self.subTest(start=start):
                self.setUp()
                self.anchor(811, *frames[0], facing)
                self.cast(400, 1, start)
                await self.pay(start)
                roll = self.t.roll
                self.pose(*frames[1], yaw)
                self.assertEqual((roll.origin, roll.used, roll.heading), (frames[1][1], 0., None))
                self.assertAlmostEqual(self.t.remaining, self.t.limits.burst -
                                       math.dist(frames[0][1][::2], frames[1][1][::2]))
                self.p.air.contact(self.p, False, start+.04)
                for frame in frames[2:]:
                    self.pose(*frame, yaw)
                self.p.air.contact(self.p, True, frames[-1][0])
                self.assertAlmostEqual(roll.heading, yaw, places=4)
                self.assertAlmostEqual(roll.used, math.dist(roll.origin[::2], frames[-1][1][::2]), places=4)
                self.end(start+1.34)
                self.cast(420, 2, start+1.35, target=self.lock(1))
                self.pose(start+1.36, frames[-1][1], yaw)
                self.assertEqual(self.t.skill.used, 0.)
                self.assertEqual(self.t.skill.origin, frames[-1][1])

    async def test_rejected_setup_never_reanchors_or_spends_the_animation(self):
        self.anchor(811, *DUMMY[0], -.7253084182739258)
        self.cast(400, 1, 647.6205)
        await self.pay(647.6206)
        motion = self.t.roll
        self.t.updated, self.t.remaining = motion.start, 0.
        # The reversed step has no ordinary credit, so it cannot reset the origin.
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            self.pose(*DUMMY[1], DUMMY_YAW)
        self.assertEqual(motion.origin, DUMMY[0][1])
        self.assertEqual((motion.used, motion.heading, self.t.remaining), (0., None, 0.))

    def test_all_eight_gates_are_scoped_by_world_scene_and_raw_instance(self):
        book = airwalls.ledger(self.world)
        other = airwalls.ledger(SimpleNamespace())
        a, b = self.p.space_id, new_id()
        for scene, gates in ((1005, (5, 6, 7, 8)), (4007, (1, 5)), (4001, (1, 5))):
            self.home.spaceno = scene
            key = scene, a
            self.assertTrue(book.is_default(scene, key))
            defaults = airwalls.initial(scene)
            for n in gates:
                wall = airwalls.scene(scene)[n]
                self.assertTrue(movement.blocked_segment(self.p, *crossing(wall)))
                book.remove(key, [n])
                self.assertFalse(movement.blocked_segment(self.p, *crossing(wall)))
            self.assertEqual(movement._active_walls(self.p),
                             tuple(w for w in defaults if w['serial_id'] not in gates))
            self.assertEqual(other.resolve(scene, key), defaults)
            self.assertEqual(book.resolve(scene, (scene, b)), defaults)
            book.set_active(key, ())
            self.assertEqual(movement._active_walls(self.p), ())
            book.set_active(key, defaults)
            self.assertFalse(book.is_default(scene, key))
            book.remove(key, gates)
            book.clear(key)
            self.assertTrue(book.is_default(scene, key))
            self.assertEqual(movement._active_walls(self.p), defaults)

    async def test_p9294_p9334_stable_contact_and_paid_relaunch(self):
        self.anchor(17, 487.6664, HIGH, .2517632842063904)
        p = self.p
        await self.jump(487.74957, 305)
        for frame in STAND:
            self.move(*frame)
        before = self.t.remaining
        await self.jump(488.188344, 2081)
        self.assertFalse(p.air.active)
        self.assertEqual((p.actor.body.position, self.t.remaining), (HIGH, before))
        self.assertEqual(self.t._last_pose, HIGH)
        jp = p.state['jump']['JP']
        await self.jump(488.2682, 305)
        self.assertLess(p.state['jump']['JP'], jp)
        self.move(488.270556, (122.63551330566406, 38.98394775390625, 105.47599792480469))
        p.air.contact(p, False, 488.3069)
        self.move(488.389015, (122.61235046386719, 39.01052474975586, 105.38594055175781))
        p.air.contact(p, True, 488.5481)
        self.move(488.587968, (122.64168548583984, 39.00848388671875, 105.5032958984375))
        await self.jump(488.6688, 2081)
        self.assertTrue(p.air.active)
        self.assertTrue(self.move(488.706638, (122.64584350585938, 39.00688552856445,
                                              105.5260009765625)))
        await self.jump(488.7483, 305)
        self.assertTrue(p.air.active)
        self.assertEqual(p.air.ground_pose(p).position, HIGH)
        self.assertTrue(await p.air.tick(p, p.air.deadline))
        self.assertEqual(p.actor.body.position, HIGH)

    async def test_no_free_stage_expired_land_or_unpaid_rise(self):
        for fault in ('empty', 'free', 'expiry', 'unsupported', 'fall'):
            with self.subTest(fault=fault):
                self.setUp()
                self.anchor(17, 487.6664, HIGH, .2517632842063904)
                p = self.p
                if fault == 'empty':
                    p.state['jump'].update(JP=0., JP_resume_ts=487.74957)
                if fault == 'free':
                    p.state['attr']['F_NAILI'] = 1.
                await self.jump(487.74957, qinggong.FALLING if fault == 'fall' else 305)
                if fault in ('empty', 'free'):
                    self.assertFalse(p.air.active)
                    continue
                if fault == 'fall':
                    with self.assertRaises(movement.MoveError):
                        self.move(487.9, (HIGH[0], HIGH[1]+1., HIGH[2]))
                    continue
                if fault == 'unsupported':
                    p.air.contact(p, False, 487.75)
                for frame in STAND:
                    self.move(*frame)
                deadline = p.air.deadline
                await self.jump(deadline if fault == 'expiry' else 488.188344, 2081)
                self.assertTrue(p.air.active)
                self.assertEqual(p.air.deadline, deadline)
                self.assertEqual(self.home.position, HIGH)

    def test_regular_deck_echo_needs_scoped_fast_sample_and_exact_stop(self):
        for fault in ('none', 'late', 'instance', 'height', 'end', 'no_fast'):
            with self.subTest(fault=fault):
                self.setUp()
                self.home.school, self.home.body_type = 6, 2
                self.anchor(74, 507.785727, DECK, 1.5566941499710083)
                p, t = self.p, self.t
                p.air.on_land = False
                dest = self.tw.get('guider_task', 200)['special_list'][:3]
                path = nav.Route(nav.scope(p), DECK, nav.Edge(200, DECK, dest, 0))
                guide = nav.ScriptedJump((path,), 509.068914, path=path, last=DECK, closed=True)
                t.guide_stop = guide, 509.068914
                t.local_move(p, True, [p.session.app.codec.wire(p.space_id)], 509.069105)
                self.cast(6201, 1, 509.069265)
                # STOP and fast XYZ are absent. Reconstruct them from pure P2782.
                t.local_move(p, False, [list(TAIL), 1], 509.926046)
                before = t.updated, t.remaining, self.home.position
                if fault != 'no_fast':
                    self.assertTrue(t.discard_air_skill_tail(p, TAIL, 509.961808))
                if fault == 'instance':
                    p.space_id = new_id()
                if fault == 'end':
                    self.end(509.97)
                point = (TAIL[0], TAIL[1]+.1, TAIL[2]) if fault == 'height' else TAIL
                now = 510.122 if fault == 'late' else 510.120346
                self.assertEqual(t.discard_air_skill_tail(p, point, now), fault == 'none')
                self.assertFalse(t.discard_air_skill_tail(p, TAIL, now+.001))
                self.assertEqual(before, (t.updated, t.remaining, self.home.position))

    async def test_shared_pose_cancels_flight_refreshes_view_and_preserves_revive_protocol(self):
        self.anchor(17, 487.6664, HIGH, .2517632842063904)
        await self.jump(487.74957, 305)
        self.move(*STAND[0])
        p, world = self.p, self.world
        p.view.collection = Mock()
        p.actor.stop_run = Mock()
        p.actor.activity.finish = Mock()
        async with p.lock:
            await player_avatar.apply_local_pose_locked(world, p, HIGH, self.home.yaw, 488.,
                                                        source='landing', notify_self=True)
            self.assertFalse(p.air.active or p.air.jump_state)
            self.assertIs(p.actor.body, self.home)
            p.session.reply.assert_any_await('on_transform_updated', list(HIGH), self.home.yaw)
            p.actor.activity.finish.assert_called_with(cancelled=True)
            for source, (_, point) in zip(('couple_ride', 'ferry'), STAND):
                driver = SimpleNamespace(position=point, yaw=self.home.yaw)
                await p10_scene_rides.follow(world, p, driver, source=source)
                self.assertEqual(p.actor.body.position, point)
                self.assertEqual(self.t.remaining, movement.ARRIVAL_RADIUS)
                self.assertEqual(self.t._last_pose, point)
            p.session.reply.reset_mock()
            with patch.object(type(p.combat), 'commit', new=AsyncMock()), patch.object(revive, 'finish'):
                await revive._restore(world, p, 489., 'revive_nearest_place', HIGH,
                                      .2517632842063904, 3., 100, 100)
            self.assertEqual(p.synced[-1], (sync_event('Revive'), dict(pos=list(HIGH), yaw=self.home.yaw)))
            p.session.reply.assert_not_awaited()
            self.assertEqual(p.view.collection.observe.call_count, 4)
            self.assertEqual(p.actor.stop_run.call_count, 4)

    async def test_spectator_tracks_teammate_yaw_even_on_stationary_turn(self):
        self.anchor(811, *DUMMY[0], -.7253084182739258)
        p = self.p
        mate = SimpleNamespace(position=DUMMY[1][1], yaw=DUMMY_YAW)
        other = SimpleNamespace(hp=1, camp=1, player=SimpleNamespace(actor=SimpleNamespace(body=mate)))
        member = SimpleNamespace(hp=0, died=True, camp=1, player=p)
        raw = new_id()
        room = SimpleNamespace(members={raw: other})
        with patch.object(rooms.pvp, '_present', return_value=True):
            async with p.lock:
                reply = await rooms._watch(self.world, room, member, raw, False)
                self.assertEqual(reply, ('on_transform_updated', list(mate.position), mate.yaw))
                self.assertEqual((self.home.position, self.home.yaw), (mate.position, mate.yaw))
                mate.yaw = -.7253084182739258
                await rooms._watch_pose(self.world, member, other)
                self.assertEqual(self.home.yaw, mate.yaw)
                self.assertEqual(self.t._last_pose, member.last_position)
