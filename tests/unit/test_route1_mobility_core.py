"""TW 63.1.1.79 server-only draft. Motion tests use only reviewed projections."""
import math
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import actions, dungeon_cues, ground_motion, mounts, movement, qinggong
from hjyy.services.combat import Cast
from hjyy.services.tw_data import TwData
from tests.unit import test_jinling_air as jinling
from tests.unit.test_school_skills_p1a import _character


class MobilityCore(unittest.IsolatedAsyncioTestCase):
    jump = jinling.JinlingAir.jump

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        jinling.JinlingAir.setUp(self)
        self.t = self.p.travel
        self.p.space_id = new_id()
        self.p.session.app.codec = IdCodec('base64')
        self.home.yaw = 0.
        self.home.position = (0., 0., 0.)

    def move(self, now, z, *, x=0., y=0., yaw=0., speed=0., **kwargs):
        body = self.p.actor.body
        body.position = self.t.check(body.position, (x, y, z), yaw, speed, now, player=self.p, **kwargs)
        body.yaw = yaw

    def mount(self):
        self.home.spaceno = 5
        state = self.p.state
        state['mount'].update(is_riding=True, riding_mode=1, used_mount='87')
        state['mounts_data'].update(dress_mount=87, has_mounts={87: -1}, dress_mounts={1: 87})
        mounts.apply_speed(state, mounts.speed_patch(self.tw, state))
        self.t.mount_changed(self.p, True)
        return state['move_data']['speed']

    def cast(self, no, tid, when, *, target=None, yaw=0.):
        row = self.tw.get('skill', f'{no}_1')
        wire = target.entity.wire_id if target else b''
        cast = Cast(row, None, no, tid, self.p.view.epoch, wire, when + 5., yaw=yaw)
        self.p.combat.cast = cast
        self.t.begin_skill(self.tw, self.p, when, target=target)
        return cast

    def end(self, when):
        cast = self.p.combat.cast
        self.p.combat.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
        self.t.end_skill(cast, when)
        self.p.combat.cast = None

    async def pay(self, when):
        with patch.object(qinggong.time, 'time', return_value=when):
            await qinggong.handle_locked(self.world, self.p, actions.ROLL_COST, [], received_at=when)

    def test_no_static_geometry_and_no_vertical_staircase(self):
        with patch.object(ground_motion, 'GroundMotion', side_effect=AssertionError('static geometry')):
            rate = self.mount()
            self.move(1., rate * .5)
            self.assertAlmostEqual(self.t.remaining, 0.)
            for y in (.035, .12, .08, .35):
                self.move(1., rate * .5, y=y)
                self.assertEqual(self.t.remaining, 0.)
            for step in range(1, 20):
                y = self.home.position[1] + .05
                if y > movement.GROUND_CLEARANCE:
                    break
                self.move(1.+step*.1, rate*.5, y=y)
            before = self.home.position, self.t.updated, self.t.remaining
            for _ in range(5):
                self.t.mount_changed(self.p, True)
                with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                    self.move(3., rate*.5, y=y)
                self.assertEqual((self.home.position, self.t.updated, self.t.remaining), before)
            self.move(4., rate*.5 + 3., y=1.6)
            self.p.state['mount']['is_flying'] = True
            with self.assertRaisesRegex(movement.MoveError, 'flight_limit'):
                self.move(4.1, rate*.5 + 3., y=3.)

    def test_rate_history_sees_sustained_excess_and_never_uses_reported_speed(self):
        for mounted in (False, True):
            for factor in (1., 1.5, 2.):
                with self.subTest(mounted=mounted, factor=factor):
                    self.setUp()
                    rate = self.mount() if mounted else self.p.state['move_data']['speed']
                    for i in range(1, 36):
                        now = i / 10
                        before = self.t.updated, self.t.remaining, self.home.position
                        try:
                            self.move(now, now * rate * factor, speed=None if i % 2 else 0.)
                        except movement.MoveError as exc:
                            self.assertEqual(str(exc), 'distance_limit')
                            self.assertEqual((self.t.updated, self.t.remaining, self.home.position), before)
                            self.assertGreater(factor, 1.)
                            self.assertLessEqual(now, 1.)
                            break
                    else:
                        self.assertEqual(factor, 1.)

    def test_ground_rate_switch_and_gateway_clock_do_not_reprice_old_time(self):
        self.move(1., 4.)
        with self.assertRaisesRegex(movement.MoveError, 'speed_range'):
            self.move(1., 4., speed=self.t.limits.max_speed)
        for i in range(10):
            self.move(10., 4., received_at=1.-i*.01, speed=None)
        self.assertEqual((self.t.updated, self.t.remaining), (1., 0.))
        self.t.reconcile_rate(self.p, 1.2)
        self.assertAlmostEqual(self.t.remaining, 1.)
        mounts.apply_speed(self.p.state, mounts.live_speed(self.world, self.p, run_mode=1))
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            self.move(90., 6., received_at=1.3)
        self.move(90., 5.75, received_at=1.3)
        self.assertAlmostEqual(self.t.remaining, 0.)
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            self.move(1000., 105.75)
        self.assertAlmostEqual(self.t.remaining, 0.)

    def test_late_relocation_and_changing_stamps_cannot_fund_movement(self):
        old, new = (0., 0., 0.), (0., 0., 20.)
        self.home.position = new
        self.t.relocate(1., source=old, anchor=new)
        info = pb.PositionInfo(pos=pb.Position(x=0, y=0, z=0), stamp=100)
        before = self.t.updated, self.t.remaining
        for stamp in (100, 101, 1, 0):
            info.stamp = stamp
            self.assertEqual(self.t.discard_late_packet(self.p, info, old, 1.01), 'relocation')
            self.assertEqual(before, (self.t.updated, self.t.remaining))
        self.assertIsNone(self.t.discard_late_packet(self.p, info, new, 1.01))
        self.move(1.01, 20.)
        self.assertIsNone(self.t.relocation)
        self.assertIsNone(self.t.discard_late_packet(self.p, info, old, 1.02))

    def test_real_receipt_intervals_survive_lock_backlog(self):
        speed = self.mount()
        for i in range(1, 11):
            self.move(8., speed * i / 4, received_at=i/4)
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            self.move(8., speed * 4, received_at=2.51)

    def test_swim_and_water_sprint_follow_the_published_rate(self):
        state = self.p.state
        state['jump']['InDeepWater'] = 1
        for mode, key in ((0, 'swim'), (1, 'water_crash')):
            state['move_data']['run_mode'] = mode
            mounts.apply_speed(state, mounts.speed_patch(self.tw, state))
            self.assertEqual(mounts.motion_limit(self.p, 1., self.home.position),
                             self.tw.get('move_speed', 1)[key])
        state['jump']['JP'] = 0.
        self.assertEqual(mounts.speed_patch(self.tw, state)['move_data']['speed'],
                         self.tw.get('move_speed', 1)['swim'])

    async def test_all_models_can_report_the_whole_roll_on_a_slope_after_skill_end(self):
        models = set()
        for school in self.tw.rows['jump_resume']:
            show = self.tw.get('school_show', school)
            no = self.tw.get('jump_cost', f'{school}_roll_1')['id']
            for body, model in zip(show['bodytype'], show['model_id_2'], strict=True):
                with self.subTest(school=school, model=model):
                    self.setUp()
                    self.home.school, self.home.body_type = school, body
                    self.cast(no, 1, 1.)
                    clip = dungeon_cues.timeline(no, model, motion=True)
                    length = math.hypot(*clip['trans'][-1][2][::2])
                    self.assertEqual(self.t.roll.distance, length)
                    await self.pay(1.)
                    self.assertTrue(self.t.roll.paid)
                    self.assertIsNone(self.t.roll.heading)
                    with self.assertRaises(movement.MoveError):
                        self.move(1.01, length)
                    self.end(1.22)
                    self.move(1.233, length, y=1.25 if len(models) % 2 else -1.25)
                    self.assertIsNone(self.t.roll)
                    with self.assertRaises(movement.MoveError):
                        self.move(1.234, 0.)
                    models.add(model)
        self.assertEqual(len(models), 22)

    async def test_roll_debit_requires_the_original_unpaid_cast_and_never_refreshes(self):
        for case in ('absent', 'school', 'body', 'scene', 'epoch', 'instance', 'tid',
                     'expired', 'empty', 'dead', 'duplicate'):
            with self.subTest(case=case):
                self.setUp()
                cast = self.cast(400, 1, 1.)
                when = 1.01
                if case == 'absent':
                    self.p.combat.cast = None
                elif case == 'school':
                    self.home.school = 1
                elif case == 'body':
                    self.home.body_type = 3
                elif case == 'scene':
                    self.home.spaceno = 5
                elif case == 'epoch':
                    self.p.view.epoch += 1
                elif case == 'instance':
                    self.p.space_id = new_id()
                elif case == 'tid':
                    cast.tid += 1
                elif case == 'expired':
                    when = 2.
                elif case == 'empty':
                    self.p.state['jump'].update(JP=0., JP_resume_ts=when)
                elif case == 'dead':
                    self.p.combat.dead = True
                else:
                    await self.pay(when)
                    self.move(1.14, 5.)
                    self.assertEqual(self.t.roll.used, 5.)
                before = self.p.state['jump'].copy()
                await self.pay(when + .001)
                self.assertEqual(before, self.p.state['jump'])
                with self.assertRaises(movement.MoveError):
                    self.move(when + .23, 11. if case == 'duplicate' else 9.)

    async def test_roll_circle_and_early_end_cannot_spend_another_full_translation(self):
        self.cast(400, 1, 1.)
        await self.pay(1.)
        self.move(1.14, 5.)
        with self.assertRaises(movement.MoveError):
            self.move(1.2, 0., yaw=math.pi)
        self.move(1.233, 10.)
        self.assertAlmostEqual(self.t.roll.used, 10.)
        with self.assertRaises(movement.MoveError):
            self.move(1.234, 5.)
        self.cast(400, 2, 2.)
        await self.pay(2.)
        self.end(2.01)
        with self.assertRaises(movement.MoveError):
            self.move(2.23, 20.)

    async def test_one_packet_can_finish_backstep_and_roll_across_an_ordinary_attack(self):
        for case in ('valid', 'epoch', 'expired', 'target_lost'):
            with self.subTest(case=case):
                self.setUp()
                target = _character(self.tw, scene=7, guid=2, pos=(0., 0., 3.))
                self.world.add(target)
                self.cast(407, 1, 1., target=target.actor)
                back = self.t.skill.distance
                self.move(1.54, -1.9)
                self.end(1.56)
                self.cast(401, 2, 1.57)
                self.end(1.58)
                self.cast(400, 3, 1.59)
                await self.pay(1.6)
                end = -back - self.t.roll.distance
                if case == 'epoch':
                    self.p.view.epoch += 1
                elif case == 'target_lost':
                    self.p.view.members.pop(target.guid)
                if case != 'valid':
                    with self.assertRaises(movement.MoveError):
                        self.move(1.93 if case == 'expired' else 1.823, end, yaw=math.pi)
                    continue
                with self.assertRaises(movement.MoveError):
                    self.move(1.823, end - .5, yaw=math.pi)
                self.move(1.823, end, yaw=math.pi)
                self.assertAlmostEqual(self.t.roll.used, self.t.roll.distance)
                self.end(1.83)
                with self.assertRaises(movement.MoveError):
                    self.move(1.84, end - (back - 1.9), yaw=math.pi)
                target.actor.body.position = (0., 0., end + 9.)
                self.cast(420, 4, 1.85, target=target.actor)
                self.move(2.57, end + 9.)
                with self.assertRaises(movement.MoveError):
                    self.move(2.58, end)
                self.move(4.72, end)
                self.assertIsNone(self.t.skill)

    async def test_turning_after_backstep_checks_both_legs_before_debit(self):
        self.cast(407, 1, 1.)
        back = self.t.skill
        self.move(1.55, -1.9)
        self.end(1.56)
        self.cast(400, 2, 1.58)
        await self.pay(1.59)
        length = self.t.roll.distance
        with patch.object(movement, 'blocked_segment', side_effect=(False, True)) as wall:
            with self.assertRaisesRegex(movement.MoveError, 'active_airwall'):
                self.move(1.813, -back.distance, x=length, yaw=math.pi / 2)
            self.assertEqual(wall.call_count, 2)
            self.assertEqual((back.used, self.t.roll.used), (1.9, 0.))
        self.move(1.813, -back.distance, x=length, yaw=math.pi / 2)
        self.assertAlmostEqual(back.used, back.distance)
        self.assertAlmostEqual(self.t.roll.used, length)

    def test_local_move_defers_once_and_converges_on_stop_or_new_position(self):
        for case in ('stop', 'timeout', 'converged', 'new_pose', 'navigation'):
            with self.subTest(case=case):
                self.setUp()
                local = self.p.session.app.codec.wire(self.p.space_id)
                self.t.local_move(self.p, True, (local,), 1.)
                self.assertTrue(self.t.in_local_move(1.))
                if case == 'navigation':
                    self.t.interrupt('navigation')
                bad = (0., 0., 99.)
                self.assertEqual(self.t.record_rejection(self.p, 'distance_limit', bad, 1.2), 'defer')
                if case == 'navigation':
                    self.t.interrupt('navigation')
                self.assertIsNone(self.t.take_pending_correction(self.p, 1.3))
                self.t.local_move(self.p, True, (local,), 1.35)
                now = 1.4
                if case == 'new_pose':
                    self.move(1.3, 1.)
                if case != 'timeout':
                    stop = self.home.position if case == 'converged' else bad
                    self.t.local_move(self.p, False, (list(stop), 1), now)
                else:
                    now = 1. + movement.DELIVERY_TIMEOUT
                    self.assertFalse(self.t.in_local_move(now))
                reason = self.t.take_pending_correction(self.p, now)
                self.assertEqual(reason, None if case in ('converged', 'new_pose') else 'distance_limit')
                self.assertIsNone(self.t.take_pending_correction(self.p, now + 1.))
                if reason:
                    self.t.mark_correction_sent(now)
                    self.assertEqual(self.t.record_rejection(self.p, reason, bad, now+.1), 'suppress')
                self.move(now+.2, 1.)
                self.assertEqual(self.t.record_rejection(self.p, 'speed_range', bad, now+.5), 'correct')

    async def test_fast_fall_can_restart_only_before_expiry_and_with_stamina(self):
        for expired in (True, False):
            self.setUp()
            for i, code in enumerate((401, 402, 403, 1171)):
                await self.jump(1. + .2*i, code)
            air = self.p.air
            self.assertEqual(air.jump_state, 1171)
            before = self.p.state['jump'].copy()
            await self.jump(air.deadline if expired else 1.9, 401)
            if expired:
                self.assertEqual(air.jump_state, 1171)
                self.assertEqual(self.p.state['jump'], before)
            else:
                self.assertEqual(air.jump_state, 401)
                self.assertLess(self.p.state['jump']['JP'], before['JP'])
