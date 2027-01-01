"""63.1.1.79 EW9 Android captures and negative controls. Server-only draft."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.entities.avatar_members import imp_cutscene
from hjyy.protocol.entity_id import new_id
from hjyy.services import (airborne, airwalls, chapter, monsters, movement, p10_scene_rides,
                           p10_scene_seats, qinggong, xianyu_roof as nav)
from hjyy.services.combat import Cast
from hjyy.services.tw_data import TwData
from tests.unit import test_ew9a_mobility_walls as prev
from tests.unit.test_ew10a_frames import MAIN, PURE


def pose(point, yaw):
    # The shape, unlike the rejected yaw and stamp value, is in exceptions.jsonl.
    return pb.PositionInfo(pos=pb.Position(x=point[0], y=point[1], z=point[2]),
                           dir=pb.Direction(yaw=yaw), stamp=1, sextra=b'')


HARBOR = ((13186, 13203, 13211, 13221, 13223), (13460, 13506, 13514, 13524, 13526),
          (13643, 13652, 13664, 13680, 13683), (13682, 13793, 13801, 13812, 13814),
          (13870, 13914, 13923, None, 13951))


class Replay(unittest.IsolatedAsyncioTestCase):
    cast = prev.Mobility.cast
    end = prev.Mobility.end
    pay = prev.Mobility.pay
    lock = prev.Mobility.lock
    move = prev.Mobility.move
    anchor = prev.Mobility.anchor
    step = prev.Mobility.pose

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        prev.Mobility.setUp(self)
        self.world.app.codec = self.p.session.app.codec
        self.p.roof = self.p.roof_retry = None

    def local(self, at, point=None):
        args = [self.world.app.codec.wire(self.p.space_id)] if point is None else [list(point), 1]
        self.t.local_move(self.p, point is None, args, at)

    def position(self, frame):
        when, point, *yaw = frame
        self.step(when, point, yaw[0] if yaw else self.home.yaw)

    def reject(self, when, point, yaw=None):
        old = self.home.position, self.t.remaining, self.t.updated, self.t._descent
        with self.assertRaises(movement.MoveError):
            self.step(when, point, self.home.yaw if yaw is None else yaw)
        self.assertEqual(old, (self.home.position, self.t.remaining, self.t.updated, self.t._descent))

    async def test_old_backstep_does_not_aim_next_roll_on_either_side_of_expiry(self):
        # Route 1.2 P10388–10402 + P10427–39. Omit intervening attacks,
        # varying only the delay from END to roll as in the re-audit.
        for gap in (.28, .29):
            self.setUp()
            yaw = -.7253084182739258
            self.anchor(811, 646.127926, (134.12002563476562, 33.931175231933594, 60.047119140625), yaw)
            self.cast(407, 1, 646.136155, target=self.lock(1), yaw=yaw)
            for sample in ((646.207903, (133.9376220703125, 33.931175231933594, 60.25286865234375)),
                           (646.287319, (133.859375, 33.931175231933594, 60.34114074707031)),
                           (646.327977, (133.85931396484375, 33.931175231933594, 60.34120178222656)),
                           prev.DUMMY[0]):
                self.step(*sample, yaw)
            self.end(646.809688)
            start = 646.809688 + gap
            self.cast(400, 2, start)
            await self.pay(start)
            self.assertEqual(bool(self.t._previous), gap == .28)
            roll = self.t.roll
            for n, (when, point) in enumerate(prev.DUMMY[1:]):
                self.step(start + when - 647.6205, point, prev.DUMMY_YAW)
                if n == 0:
                    self.assertEqual((roll.used, roll.heading, roll.origin), (0., None, point))
            self.assertAlmostEqual(roll.heading, prev.DUMMY_YAW, places=4)
            self.assertLessEqual(roll.used, roll.distance)

    async def test_p9076_paid_coalesced_roll_keeps_axis_and_length(self):
        for paid in (False, True):
            self.setUp()
            # P9012 was on the preceding map. P9087.action_start confirms
            # the exact same origin after entering 811, without a fresh pose.
            self.home.spaceno = 811
            _, self.home.position, self.home.yaw = MAIN[9012]
            self.local(MAIN[9074][0])
            self.cast(400, 1, MAIN[9076][0])
            if paid:
                await self.pay(MAIN[9079][0])
            roll = self.t.roll
            self.position(MAIN[9084])
            self.position(MAIN[9085])
            self.position(MAIN[9086])
            if not paid:
                self.reject(*MAIN[9087][:2])
                self.assertEqual(roll.used, 0.)
                continue
            heading = roll.heading
            when, point = MAIN[9087]
            self.reject(when, point, heading + math.pi)
            self.reject(MAIN[9086][0] + .01, point)
            self.reject(when, (point[0], point[1], point[2] - roll.distance))
            self.position(MAIN[9087])
            self.position(MAIN[9088])
            self.assertEqual(roll.heading, heading)
            self.assertAlmostEqual(roll.used, 5.785812, places=5)
            self.assertEqual(roll.distance, 10.)
            self.end(MAIN[9089][0])

    def harbor(self, origin, cast):
        self.anchor(2040, *MAIN[origin])
        self.local(MAIN[cast-2][0])
        # W5775: selection inferred from placement 80 and the logged cap.
        mob = self.lock(80)
        self.cast(420, cast, MAIN[cast][0], target=mob)
        return self.t.skill

    def test_five_local_round_trips_follow_precast_facing_and_cannot_bank_a_dash(self):
        for origin, cast, forward, back, end in HARBOR:
            with self.subTest(cast=cast):
                self.setUp()
                motion = self.harbor(origin, cast)
                before = self.home.position, self.t.updated, self.t.remaining
                for line in (forward, forward+1):
                    when, point = MAIN[line]
                    info = pose(point, self.home.yaw)
                    self.assertEqual(self.t.discard_late_packet(self.p, info, point, when), 'local_skill_pose')
                    self.assertEqual(before, (self.home.position, self.t.updated, self.t.remaining))
                self.assertAlmostEqual(motion.deviation(point), .759783, places=5)
                self.assertIsNone(motion.outbound)
                self.assertEqual(motion.used, motion.distance)
                self.reject(when, motion.target_position)
                if back:
                    for n, frame in MAIN.items():
                        if back <= n < end:
                            self.position(frame)
                self.end(MAIN[end][0])
                if not back:  # P13925 kill interrupts the return stroke.
                    self.local(MAIN[13956][0], self.home.position)
                    self.p.air.play(self.p, 204005, new_id(), MAIN[13967][0])
                    self.p.air.playback.close(self.p, stopped=MAIN[14038][0])
                    for n in (14040, 14041):
                        self.position(MAIN[n])
                self.assertIsNone(self.t.take_pending_correction(self.p, MAIN[end][0]+5))

    def test_private_target_offset_requires_locked_ray_and_local_pair(self):
        for fault in ('wrong_axis', 'other_target', 'height', 'distance', 'stop', 'early', 'epoch'):
            self.setUp()
            motion = self.harbor(13460, 13506)
            when, (x, y, z) = MAIN[13514]
            if fault == 'wrong_axis':
                x += .05
            elif fault == 'other_target':
                self.p.combat.target = self.p.actor.entity.wire_id
            elif fault == 'height':
                y += 2.
            elif fault == 'distance':
                z -= motion.radius
            elif fault == 'stop':
                self.local(when, self.home.position)
            elif fault == 'early':
                when = motion.start
            else:
                self.p.view.epoch += 1
            point = (x, y, z)
            self.assertIsNone(self.t.discard_late_packet(self.p, pose(point, self.home.yaw), point, when))
            self.reject(when, point)
            self.assertEqual((motion.offset, motion.used), (0., 0.))

    def test_p13128_only_first_same_floor_failed_flush(self):
        origin = (155.9575958251953, -220.2645263671875, 409.7746887207031)
        self.anchor(2040, MAIN[12880][0], origin, 3.1374)
        player, travel = self.p, self.t
        # Number and callback aren't logged. Use the matching TW boss
        # scene; P13128 itself matches no archived actor key.
        for fault in ('none', 'late', 'far', 'height', 'speed', 'epoch'):
            player.air.play(player, 204007, new_id(), MAIN[12880][0])
            player.air.playback.close(player, stopped=MAIN[13124][0])
            when, point = MAIN[13128]
            info = pose(point, self.home.yaw)
            if fault == 'late':
                when += movement.POSE_INTERVAL
            elif fault == 'far':
                info.pos.z += 300.
            elif fault == 'height':
                info.pos.y += .5
            elif fault == 'speed':
                info.speed = 0.
            elif fault == 'epoch':
                player.view.epoch += 1
            self.assertIsNone(travel.discard_late_packet(player, info, point, when))
            self.reject(when, point)
            self.assertEqual(travel.discard_movie_tail(player, info, when), fault == 'none')
            self.assertFalse(travel.discard_movie_tail(player, info, when))
            self.assertEqual(self.home.position, origin)

    def test_p8727_only_final_downward_settling_never_moves_the_player(self):
        for fault in ('none', 'larger', 'up', 'xz', 'late', 'other_room', 'distant'):
            self.setUp()
            p, t = self.p, self.t
            self.home.school, self.home.body_type = 6, 2
            self.anchor(74, *PURE[8688])
            p.air.on_land = False
            origin = self.home.position
            dest = self.tw.get('guider_task', 200)['special_list'][:3]
            path = nav.Route(nav.scope(p), origin, nav.Edge(200, origin, dest, 0))
            guide = nav.ScriptedJump((path,), PURE[8679][0], path=path, last=origin, closed=True)
            t.guide_stop = guide, PURE[8700][0]
            self.local(PURE[8701][0])
            self.cast(6201, 1, PURE[8702][0])
            self.local(PURE[8724][0], PURE[8725][1])
            before = t.remaining, t.updated, self.home.position
            for n in (8725, 8726):
                self.assertTrue(t.discard_air_skill_tail(p, PURE[n][1], PURE[n][0]))
            when, (x, y, z) = PURE[8727]
            if fault == 'larger':
                y -= .1
            elif fault == 'up':
                y += .03
            elif fault == 'xz':
                z += .01
            elif fault == 'late':
                when += .01
            elif fault == 'other_room':
                p.space_id = new_id()
            elif fault == 'distant':
                z += 303.
            self.assertEqual(t.discard_air_skill_tail(p, (x, y, z), when), fault == 'none')
            self.assertFalse(t.discard_air_skill_tail(p, PURE[8725][1], when))
            self.assertEqual(before, (t.remaining, t.updated, self.home.position))

    def test_p2206_last_pre_cooldown_combo_requires_exact_local_pair(self):
        for fault in ('none', 'no_stop', 'wrong_stop', 'late', 'new_chain', 'direction'):
            self.setUp()
            self.home.school, self.home.body_type = 6, 2
            self.p.state['move_data']['speed'] = self.tw.get('move_speed', 1)['crash']
            self.anchor(74, *PURE[1594])
            for n, (when, value, *_) in PURE.items():
                if not 1594 < n <= 2230:
                    continue
                if value == 'start_local_move':
                    self.local(when)
                elif value == 'rpc_combat_skill_end':
                    if fault == 'new_chain' and n == 2202:
                        self.cast(603, n, when, yaw=self.home.yaw)
                    self.end(when)
                elif value == 'stop_local_move':
                    if fault != 'no_stop':
                        # STOP itself is absent. Reconstruct from the two identical echoes.
                        self.local(when, PURE[2209 if fault != 'wrong_stop' else 2216][1])
                elif type(value) is int:
                    if self.p.combat.cast:
                        self.end(when)
                    # SkillBase.init_skill keeps the attack slot across the chain.
                    main = value if value == 607 else 601
                    row = self.tw.get('skill', f'{value}_1')
                    self.p.combat.cast = cast = Cast(row, None, main, n, self.p.view.epoch, b'',
                                                     when + 5., yaw=self.home.yaw)
                    self.t.begin_skill(self.tw, self.p, when)
                    if n == 1709 and fault == 'direction':
                        cast.yaw += math.pi
                elif n == 2206 and fault != 'none':
                    self.reject(when + (1. if fault == 'late' else 0.), value)
                    break
                else:
                    self.position(PURE[n])
            else:
                self.assertEqual(self.home.position, PURE[2230][1])
                self.assertIsNone(self.t.queued)

    def test_p10729_atomic_receipt_batches_and_sustained_speed(self):
        self.home.school, self.home.body_type = 6, 2
        self.p.state['move_data']['speed'] = self.tw.get('move_speed', 1)['run']
        self.anchor(23, *PURE[10686])
        for n, frame in PURE.items():
            if 10686 < n <= 10823:
                if frame[1] == 'stop_local_move':
                    self.local(frame[0], PURE[10823][1])
                else:
                    self.position(frame)
        self.assertEqual(self.home.position, PURE[10823][1])
        self.reject(PURE[10823][0], PURE[10728][1])
        # Compress the same path into repeated batches. Arrival groups
        # must not hide sustained acceleration or refill the XZ bucket.
        self.setUp()
        self.anchor(23, *PURE[10686])
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            for i, n in enumerate(range(10687, 10706)):
                self.step(PURE[10686][0]+(i//3+1)*.2, PURE[n][1], self.home.yaw)

    async def test_p18645_shallow_water_restores_only_the_previous_walk_plane(self):
        for fault in ('none', 'no_enter', 'no_exit', 'late', 'height', 'room'):
            self.setUp()
            self.home.school, self.home.body_type = 3, 0
            self.anchor(19286, *PURE[18617])
            for n, (when, value, *_) in PURE.items():
                if not 18617 < n <= 18650:
                    continue
                if n in (18630, 18644):
                    if (n, fault) not in ((18630, 'no_enter'), (18644, 'no_exit')):
                        await qinggong.handle_locked(self.world, self.p, value[0],
                                                    [value[1], self.home.spaceno], received_at=when)
                elif n == 18645 and fault != 'none':
                    x, y, z = value
                    if fault == 'room':
                        self.p.space_id = new_id()
                    altered = x, y+(.01 if fault == 'height' else 0.), z
                    self.reject(when + (.2 if fault == 'late' else 0.), altered)
                    break
                else:
                    self.position(PURE[n])
            if fault == 'none':
                self.assertIsNone(self.t._water)

    async def test_p6400_deep_water_timeout_replays_only_mixed_rollback_echo(self):
        self.home.school, self.home.body_type = 3, 0
        self.anchor(5, *MAIN[6298])
        self.p.state['move_data']['speed'] = self.tw.get('move_speed', 1)['crash']
        for n, (when, value, *_) in MAIN.items():
            if not 6298 < n <= 6407:
                continue
            if value == 'jump_timeout':
                self.assertTrue(await self.p.air.tick(self.p, when))
                self.assertIs(self.p.actor.body, self.home)
                before = self.home.position, self.t.remaining, self.t.updated
            elif n > 6400:
                info = pose(value, self.home.yaw)
                self.assertEqual(self.t.discard_late_packet(self.p, info, value, when), 'jump_timeout_tail')
                self.assertEqual(before, (self.home.position, self.t.remaining, self.t.updated))
            elif type(value) is str:
                self.local(when, self.p.actor.body.position if value == 'stop_local_move' else None)
            elif isinstance(value[0], str):
                name, code = value
                args = [code, 5] if name == qinggong.WATER else [code]
                clock = SimpleNamespace(monotonic=lambda: when, time=lambda: when)
                with patch.object(qinggong, 'time', clock):
                    await qinggong.handle_locked(self.world, self.p, name, args, received_at=when)
            else:
                self.move(when, value)
                self.p.actor.body.yaw = MAIN[n][2]
        self.assertEqual(self.home.position, MAIN[6298][1])
        when, (x, y, z) = MAIN[6407]
        for point in ((x, y+.15, z), (x+300, y, z)):
            self.assertIsNone(self.t.discard_late_packet(self.p, pose(point, 0.), point, when))
            with self.assertRaises(movement.MoveError):
                self.p.air.check(self.p, point, when)
                self.step(when, point, self.home.yaw)

    def test_ground_descent_uses_one_vertical_balance_across_contact_and_cast(self):
        self.anchor(23, *PURE[10686])
        x, y, z = self.home.position
        when = self.t.updated
        self.step(when+.01, (x, y-3., z), self.home.yaw)
        before = self.t.remaining
        for tick in range(1, 6):
            now = when + .01 + tick*.01
            self.p.air.contact(self.p, tick % 2 == 0, now)
            self.t.mount_changed(self.p, False)
            self.step(now, self.home.position, self.home.yaw)
            self.cast(401, tick, now)
            self.reject(now, (x, y-6., z))
        self.assertEqual(self.t.remaining, before)
        self.reject(now, (x, y-3.-movement.MAX_GROUND_DROP-.01, z))
        # A sustained physical fall can descend farther than a single
        # burst, without earning any extra horizontal motion.
        for i in range(1, 30):
            age = i*.1
            self.step(now+age, (x, y-3.-nav.GRAVITY*age**2/2, z), self.home.yaw)
        self.assertLess(self.home.position[1], y-3*self.t.limits.burst)
        self.reject(now+age, (x+2*self.t.limits.burst, self.home.position[1], z))

    def test_monster_chase_and_return_respect_own_private_gates(self):
        point = monsters.MonsterPoint.load(self.tw, 2085, 50)
        gates = tuple(w for w in airwalls.scene(point.scene).values()
                      if point.number in w.get('related_boss_no', ()))
        self.assertEqual([w['serial_id'] for w in gates], [1, 2, 3, 4])
        dest = self.tw.get('spaces.s2085.navipoint', 1)['position']
        self.anchor(point.scene, 1., dest, 0.)
        p = self.p
        key = point.scene, p.space_id
        ledger = airwalls.ledger(self.world)
        ledger.set_active(key, gates)
        ledger.set_active((point.scene, new_id()), ())
        mob = monsters.Monster(point, point.location.position, point.location.yaw, point.attrs.copy(),
                               private_space=self.world.app.codec.wire(p.space_id))
        actor = SimpleNamespace(guid=new_id(), sync=Mock())
        mob.hate[p.guid] = 1
        with patch.object(monsters.Monster, 'publish'):
            for i in range(1, 51):
                old = mob.position
                mob.advance(self.world, p, actor, i/10)
                self.assertFalse(airwalls.blocked_segment(self.world, *key, old, mob.position))
            self.assertNotEqual(mob.position, point.location.position)
            self.assertTrue(airwalls.blocked_segment(self.world, *key, mob.position, dest))
            ledger.set_active(key, ())
            for i in range(51, 135):
                mob.advance(self.world, p, actor, i/10)
            ledger.set_active(key, gates)
            self.assertTrue(airwalls.blocked_segment(self.world, *key, mob.position, point.location.position))
            p.space_id = new_id()  # Lost aggro and a different viewer cannot open the old room.
            mob.attrs['HP'] -= 1
            for i in range(135, 231):
                old = mob.position
                mob.advance(self.world, None, actor, i/10)
                self.assertFalse(airwalls.blocked_segment(self.world, *key, old, mob.position))
            self.assertTrue(mob.returning)
            self.assertNotEqual(mob.attrs['HP'], mob.attrs['HP_MAX'])
            ledger.remove(key, [w['serial_id'] for w in gates])
            mob.advance(self.world, None, actor, 35.)
            self.assertFalse(mob.returning)
            self.assertEqual(mob.position, point.location.position)
            self.assertEqual(mob.attrs['HP'], mob.attrs['HP_MAX'])
        # Airwall.__init__:46–50. Do not turn skill-only collision masks
        # into a physical gate for ground monsters.
        special = airwalls.scene(7)[1]
        ledger.set_active((7, p.space_id), (special,))
        self.assertFalse(airwalls.blocked_segment(self.world, 7, p.space_id, *prev.crossing(special)))

    async def test_controlled_ferry_refresh_and_explicit_transform_have_distinct_delivery(self):
        boat = self.tw.get('public_boat_data', 1)
        self.assertEqual(boat['stop_time'], 30)
        duration = math.ceil(math.dist(boat['point6'], boat['point1'])
                             / self.tw.get('move_speed', 1)['boat_speed_normal'])
        with patch.object(p10_scene_seats, 'realm', return_value=SimpleNamespace(opened=0.)):
            end = boat['stop_time'] + boat['pay_time'] + duration
            old, target = (p10_scene_seats._journey(self.world, boat, t)[2] for t in (end-1, end))
        self.assertGreater(math.dist(old, target), self.t.limits.burst)
        self.anchor(34, end-1, old, 0.)
        p = self.p
        p.session.app.counters = {'position_corrections': 0}
        async with p.lock:
            driver = SimpleNamespace(position=target, yaw=self.home.yaw)
            await p10_scene_rides.follow(self.world, p, driver, source='ferry')
            self.assertEqual((self.home.position, self.t._last_pose), (target, target))
            self.assertIsNone(self.t.relocation)
            await self.t.remind_relocation(p, self.t.updated+movement.DELIVERY_TIMEOUT)
            p.session.reply.assert_not_awaited()
            self.reject(self.t.updated, old)
            await player_avatar.apply_local_pose_locked(self.world, p, old, self.home.yaw,
                                                        self.t.updated, source='landing', notify_self=True)
            deadline = self.t.relocation.deadline
            await self.t.remind_relocation(p, deadline)
            await self.t.remind_relocation(p, deadline+1)
            self.assertEqual(p.session.app.counters['position_corrections'], 1)
            self.assertEqual(p.session.reply.await_count, 2)

    async def test_story_start_and_playback_timeouts_never_forge_a_watch(self):
        p, air = self.p, self.p.air
        p.watched_movies = set()
        p.session.entity = p.actor.entity
        number, = self.tw.get('tasks', 15250)['animation_no']
        movie = chapter.StoryMovie(number, new_id().hex(), p.view.epoch)
        callback = new_id()
        self.home.spaceno = chapter.rules.SHIP
        self.world.app.config = SimpleNamespace(auto_chapter=True)
        p.state[chapter.TASKS] = {}
        p.state[chapter.FINISHED] = {number: True}
        done = p.state[chapter.FINISHED].copy()
        args = [number, callback, 0]
        start = 1.
        deadline = start + airborne.MOVIE_START_TIMEOUT
        air.arm_pending_movie(p, movie, start)
        self.assertIsNone(air.expire_pending_movie(p, deadline-.001))
        air.arm_pending_movie(p, movie, deadline-.001)
        p.session.frame_received_at = deadline
        await imp_cutscene.prologue(p.session, imp_cutscene.START, args)
        self.assertIsNone(air.playback)
        self.assertIs(air.expire_pending_movie(p, deadline), movie)
        self.assertIsNone(air.expire_pending_movie(p, deadline))
        self.assertIsNone(p.story_movie)
        air.arm_pending_movie(p, movie, deadline)
        other = chapter.StoryMovie(number, new_id().hex(), p.view.epoch)
        p.story_movie = other
        self.assertIsNone(air.expire_pending_movie(p, deadline+airborne.MOVIE_START_TIMEOUT))
        self.assertIs(p.story_movie, other)
        air.arm_pending_movie(p, other, deadline)
        p.session.frame_received_at = deadline+.1
        await imp_cutscene.prologue(p.session, imp_cutscene.START, args)
        self.assertEqual(other.client_id, callback)
        end = air.playback.deadline
        self.assertIsNone(air.expire_pending_movie(p, end))
        self.assertIsNone(air.expire_playback(p, end-.001))
        p.session.frame_received_at = end
        await imp_cutscene.prologue(p.session, imp_cutscene.STOP, [number, callback, 0, 1])
        self.assertIs(air.expire_playback(p, end), other)
        self.assertIsNone(air.expire_playback(p, end))
        self.assertIsNone(p.story_movie)
        self.assertFalse(p.watched_movies)
        self.assertEqual(p.state[chapter.FINISHED], done)
