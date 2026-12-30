"""Jinling phone replay: approved samples, and distances for missing rejected frames."""
from types import SimpleNamespace
import math
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.services import actions, mounts, qinggong
from hjyy.services.airborne import Airborne
from hjyy.services.movement import Limits, MoveError, Travel
from hjyy.services.tw_data import TwData
from hjyy.storage.models import Character
from tests.unit.test_school_skills_p1a import _World, _character, _cast_args


class JinlingAir(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)
        p = self.p = _character(self.tw, school=4, scene=7, level=11)
        self.world.add(p)
        self.home = p.actor.body = Character(b'1' * 12, '轻功', 11, 4, 1, {}, 7,
                                               (-981.02, -3.697, 329.41), 3.14, 1)
        p.session.reply = AsyncMock()
        p.session.app.gaps = Mock()
        p.air = Airborne()
        p.travel = Travel.start(Limits((-2000,) * 3, (2000,) * 3, 14, 4), 0.)
        qinggong.initialize(p.state, self.tw, 0.)
        mounts.initialize(p.state, self.tw, 7, 0.)

    async def jump(self, when, code):
        with patch.object(qinggong, 'time', SimpleNamespace(time=lambda: when, monotonic=lambda: when)):
            await qinggong.handle_locked(self.world, self.p, actions.JUMP, [code, [], 0.])

    async def ground(self, flag):
        await qinggong.handle_locked(self.world, self.p, actions.GROUND, [flag])

    def move(self, when, pos):
        p, body = self.p, self.p.actor.body
        extra = p.air.check(p, pos, when)
        p.travel.check(body.position, pos, body.yaw, 0., when, speed_limit=p.air.speed_limit,
                       vertical_return=extra, player=p)
        body.position = pos
        return p.air.observe(p, when)

    async def fast(self):
        await self.jump(51.559, 401)
        await self.ground(0)
        self.move(51.645, (-981.0002, -2.9113, 327.7317))
        self.move(51.76, (-980.9973, -0.2988, 326.2299))
        self.move(51.887, (-981.0756, 1.5018, 324.8872))
        self.move(51.99, (-981.1151, 2.727, 323.829))
        self.move(52.134, (-981.1456, 3.2855, 322.5706))
        await self.jump(52.277, 402)
        self.move(52.308, (-981.1682, 2.4226, 321.8263))
        self.move(52.386, (-981.3129, 1.5128, 321.5462))
        self.move(52.506, (-981.4818, 0.4904, 320.9221))
        self.move(52.628, (-981.3436, 4.8201, 319.4899))
        self.move(52.746, (-981.0439, 9.1684, 317.6638))
        self.move(52.855, (-981.202, 11.2542, 315.3458))
        self.move(52.983, (-981.2003, 11.3951, 314.2785))
        self.move(53.106, (-981.1827, 11.4195, 313.2713))
        self.move(53.22, (-981.2167, 11.0684, 312.1985))
        await self.jump(53.26, 1170)
        await self.jump(53.345, 403)
        self.move(53.368, (-981.2141, 10.9037, 311.5458))
        self.move(53.451, (-981.1699, 11.6846, 311.4358))
        self.move(53.575, (-981.1428, 12.4616, 310.5469))
        self.move(53.695, (-981.1122, 13.2408, 309.027))
        self.move(53.890, (-981.0739, 14.5076, 305.4857))
        self.move(54.013, (-981.0526, 15.2982, 302.8937))
        self.move(54.141, (-981.0346, 16.0618, 300.2031))
        self.move(54.247, (-981.0247, 16.8518, 297.4342))
        self.move(54.368, (-981.008, 17.68366, 293.01312))

    async def test_third_fast_jump_replays_first_refusal_without_free_teleport(self):
        await self.fast()
        p = self.p
        # Only XZ spends the paid balance. Use the recorded last two poses.
        rate, limits = p.air.speed_limit, p.travel.limits
        burst = limits.burst * rate / limits.max_speed
        horizontal, _ = p.air.axis_credit(p, 54.368, rate, burst)
        stride = math.dist((-981.0247, 297.4342), (-981.008, 293.01312))
        self.assertAlmostEqual(horizontal, burst - stride, delta=.03)
        for pos in ((-981., 18.48, 270.), (-975., 18.48, 293.), (-981., 55., 289.)):
            with self.assertRaises(MoveError):
                self.move(54.469, pos)
        self.move(54.469, (-981.008, 18.4819, 293.01312 - 5.748724))
        self.move(54.598, (-981.008, 19.2929, 293.01312 - 11.951343))
        self.assertEqual(p.travel.remaining, 0)
        self.assertIsNot(p.actor.body, self.home)
        with self.assertRaises(MoveError):
            self.move(54.598, (-981.008, 19.2929, 280.))
        await self.jump(54.6, 404)
        self.assertEqual(p.air.jump_state, 404)
        with self.assertRaises(MoveError):
            self.move(54.71, (-981.008, 19.2929, 275.9))

    async def test_merged_forward_packet_and_one_final_sample_after_drop_start(self):
        await self.fast()
        p = self.p
        with self.assertRaises(MoveError):
            self.move(54.804, (-981., 19.4, 270.))
        self.move(54.804, (-981., 19.4, 293.01312 - 8.207013))
        await self.jump(55.02, 0)
        late = (-981., 20., 278.6)
        with self.assertRaises(MoveError):
            self.move(55.06, late)
        self.assertIsNone(await p.combat.begin(self.world, p, _cast_args(4101), 55.06))
        self.move(55.07, late)
        with self.assertRaises(MoveError):
            self.move(55.29, (-981., 20.2, 272.4))
        self.move(55.29, (-981., 8., 278.6))

    async def test_second_jump_vertical_peak_and_queued_final_poses(self):
        await self.jump(1., 401)
        await self.ground(0)
        self.move(1.2, (-981., 1.216, 327.))
        await self.jump(1.4, 402)
        self.move(1.794, (-981., 7.754, 325.1))
        with self.assertRaises(MoveError):
            self.move(1.913, (-981., 10.578, 317.))
        self.move(1.913, (-981., 10.578, 323.09))

    async def test_delayed_last_samples_share_one_precast_distance(self):
        await self.fast()
        p = self.p
        self.move(54.469, (-981.008, 18.4819, 293.01312 - 5.748724))
        await self.jump(54.608, 0)
        await p.combat.begin(self.world, p, _cast_args(4101), 54.86)
        self.move(54.863, (-981., 19.05, 282.94))
        self.move(54.8631, (-981., 19.13, 282.32))
        with self.assertRaises(MoveError):
            self.move(54.8632, (-981., 19.4, 278.))
        self.move(54.99, (-981., 9., 282.32))

    async def test_fast_forward_after_android_render_pause(self):
        await self.fast()
        # Android sent 19.388m after 617ms instead of five separate updates.
        with self.assertRaises(MoveError):
            self.move(54.985, (-981., 19.81, 258.))
        self.move(54.985, (-981., 19.81, 293.01312 - 19.387864))
        with self.assertRaises(MoveError):
            self.move(54.985, (-981., 19.81, 267.))

    async def test_drop_requires_live_skill_and_only_spends_confirmed_height(self):
        await self.fast()
        p = self.p
        self.move(54.469, (-981.008, 18.4819, 293.01312 - 5.748724))
        self.move(54.598, (-981., 19.2929, 281.06))
        await self.jump(54.675, 0)
        with self.assertRaises(MoveError):
            self.move(55.03, (-981., 10., 281.06))
        self.assertIsNone(await p.combat.begin(self.world, p, _cast_args(4101), 55.03))
        for pos in ((-975., 10., 281.), (-981., -10., 281.), (-981., 32., 281.)):
            with self.assertRaises(MoveError):
                self.move(55.03, pos)
        self.move(55.03, (-981., 10., 281.06))
        self.assertIsNone(await p.combat.begin(self.world, p, _cast_args(4102, 2), 55.318))
        p.air.confirm_drop()
        await self.ground(1)
        self.assertFalse(self.move(56.262, (-981., -3.6032, 281.018)))
        self.assertTrue(self.move(56.292, (-981., -3.6032, 281.018)))
        self.assertIs(p.actor.body, self.home)

    async def test_next_jump_before_second_height_remains_paid_and_transient(self):
        self.home.position = (-980.236, -3.603, 315.746)
        await self.jump(61.304, 337)
        await self.ground(0)
        self.move(61.544, (-980.046, -1.079, 314.184))
        self.move(62.004, (-979.696, -3.513, 311.317))
        await self.ground(1)
        await self.jump(62.052, 1105)
        await self.jump(62.081, 2113)
        self.move(62.129, (-979.667, -3.726, 311.077))
        await self.jump(62.165, 337)
        self.assertFalse(self.move(62.175, (-979.667, -3.726, 311.077)))
        self.assertEqual(self.p.air.jump_state, 337)
        self.assertEqual(self.home.position, (-980.236, -3.603, 315.746))
        await self.ground(0)
        self.move(62.333, (-979.52, -2.24, 310.36))
        await self.jump(62.764, 338)
        await self.jump(63.445, 339)
        self.assertEqual(self.p.air.jump_state, 339)
        self.p.session.app.gaps.record.assert_not_called()

    async def test_raised_landing_needs_descent_contact_and_two_accepted_heights(self):
        self.home.position = (-981.452, -3.697, 242.268)
        await self.jump(208.261, 337)
        await self.ground(0)
        self.move(208.622, (-981.391, -1.391, 239.013))
        await self.jump(208.728, 338)
        self.move(208.979, (-981.33, .829, 236.055))
        self.move(209.327, (-981.268, 2.445, 233.03))
        self.move(209.556, (-981.224, .855, 230.939))
        self.move(209.686, (-981.203, -1.44, 229.903))
        await self.ground(1)
        await self.jump(209.804, 2114)
        floor = (-981.191, -2.043, 229.315)
        self.assertFalse(self.move(209.831, floor))
        self.assertTrue(self.move(209.841, floor))
        self.assertEqual(self.home.position, floor)
        self.assertFalse(await self.p.air.tick(self.p, 212.742))

    async def test_land_message_at_apex_does_not_move_saved_ground(self):
        await self.jump(1, 337)
        await self.ground(0)
        self.move(1.3, (-981., -2., 326.))
        self.move(1.6, (-981., -2., 323.))
        await self.ground(1)
        await self.jump(1.7, 2113)
        self.assertFalse(self.move(1.8, (-981., -2., 323.)))
        self.assertFalse(self.move(1.9, (-981., -2., 323.)))
        await self.jump(2, 337)
        self.assertEqual(self.p.air.jump_state, 0)
        self.assertEqual(self.home.position, (-981.02, -3.697, 329.41))

    async def test_android_standing_drop_one_delayed_ground_frame(self):
        # landing-before.jsonl: 10.079 m between the last sample and return.
        self.home.position = (-970.347, -3.6836, 271.492)
        await self.jump(41.184, 305)
        await self.ground(0)
        self.move(41.47, (-970.347, -1.198, 271.492))
        await self.jump(41.681, 306)
        self.move(42.197, (-970.347, 2.314, 271.492))
        await self.jump(42.316, 307)
        self.move(42.434, (-970.422, 3.992, 271.594))
        self.move(42.553, (-970.429, 6.253, 271.659))
        self.move(42.67, (-970.47, 7.615, 271.659))
        self.move(42.794, (-970.464, 8.258, 271.607))
        await self.jump(42.855, 0)
        self.move(43.428, (-970.442, 6.39525, 271.617))
        await self.ground(1)
        floor = (-970.442, -3.6836, 271.617)
        with self.assertRaises(MoveError):
            self.move(44.396, floor)
        self.p.air.confirm_drop()
        with self.assertRaises(MoveError):
            self.move(44.396, (-970.442, -5.2, 271.617))
        self.assertFalse(self.move(44.396, floor))
        self.assertTrue(self.move(44.428, floor))

    async def test_jinling_stair_after_confirmed_drop_requires_stable_ground(self):
        self.home.position = (-988.004, -2.733, 375.831)
        await self.jump(11.1, 305)
        await self.ground(0)
        self.move(11.4, (-988.004, -1., 375.831))
        await self.jump(11.7, 306)
        self.move(12.2, (-988.004, 2.85, 375.831))
        await self.jump(12.3, 307)
        self.move(12.6, (-987.96, 6.3, 375.68))
        self.move(12.8, (-987.96, 9., 375.68))
        await self.jump(12.9, 0)
        self.move(13.4, (-987.96, 7.4, 375.68))
        await self.ground(1)
        floor = (-987.96, -3.032, 375.926)
        with self.assertRaises(MoveError):
            self.move(14.405, floor)
        self.p.air.confirm_drop()
        for y in (-2.4, -3.29):
            with self.assertRaises(MoveError):
                self.move(14.405, (-987.96, y, 375.926))
        self.assertFalse(self.move(14.405, floor))
        self.assertTrue(self.move(14.445, floor))
        self.assertEqual(self.home.position, floor)
