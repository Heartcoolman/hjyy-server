"""Jinling phone replay: fast-jump phases are accepted without distance gates or pullbacks."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.services import actions, mounts, qinggong
from hjyy.services.airborne import Airborne
from hjyy.services.movement import Limits, Travel
from hjyy.services.tw_data import TwData
from hjyy.storage.models import Character
from tests.unit.test_school_skills_p1a import _World, _character


class JinlingAir(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)
        self.world.app.gaps = Mock()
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
        xyz = p.travel.check(body.position, pos, body.yaw, 0., when, player=p)
        body.position = xyz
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

    async def test_full_fast_jump_replay_updates_pose_with_zero_rejection_and_zero_pullback(self):
        await self.fast()
        self.assertEqual(self.p.actor.body.position, (-981.008, 17.68366, 293.01312))
        self.assertEqual(self.p.air.jump_state, 403)
        self.assertTrue(self.p.air.active)
        self.assertEqual(self.p.session.app.counters.get('position_corrections', 0) if hasattr(
            self.p.session.app, 'counters') else 0, 0)
        for call in self.p.session.app.gaps.record.call_args_list:
            self.assertNotIn(call.args[2], ('distance_limit', 'invalid_navigation_route',
                                            'combat_control', 'height_limit'))
        for call in self.p.session.reply.await_args_list:
            self.assertNotEqual(call.args[0], 'on_transform_updated')

    async def test_client_reposition_and_off_parabola_height_are_accepted(self):
        await self.jump(10.0, 401)
        targets = [(-970.0, 40.0, 300.0), (-700.0, 120.0, 100.0), (-981.02, -3.697, 329.41)]
        for when, pos in zip((10.01, 10.02, 10.03), targets):
            self.move(when, pos)
            self.assertEqual(self.p.actor.body.position, pos)
            self.assertTrue(self.p.air.active)
        await self.jump(10.04, 0)
        self.assertFalse(self.p.air.active)
        self.assertEqual(self.p.actor.body.position, targets[-1])

    async def test_late_arriving_stage_frame_is_not_rejected(self):
        await self.jump(20.0, 401)
        await self.jump(20.3, 403)
        self.move(20.31, (-980.0, 5.0, 320.0))
        self.assertEqual(self.p.air.jump_state, 403)
        self.assertEqual(self.p.actor.body.position, (-980.0, 5.0, 320.0))
        await self.jump(20.4, 401)
        self.assertEqual(self.p.air.jump_state, 401)


if __name__ == '__main__':
    unittest.main()
