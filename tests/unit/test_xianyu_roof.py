"""TW 2040/2041. Real R5 accepted frames, reconstructed rejected frames only."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import actions, mounts, qinggong, xianyu_roof
from hjyy.services.airborne import Airborne
from hjyy.services.movement import Limits, MoveError, Travel
from hjyy.services.tw_data import TwData
from hjyy.storage.models import Character
from tests.unit.test_school_skills_p1a import _World, _character


class XianyuRoof(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)
        p = self.p = _character(self.tw, school=4, scene=2040, level=50)
        self.world.add(p)
        p.air = Airborne()
        p.travel = Travel.start(Limits((-2000,) * 3, (2000,) * 3, 14, 4), 0.)
        p.session.entity = p.actor.entity
        p.session.reply, p.session.app.gaps = AsyncMock(), Mock()
        p.space_id = new_id()
        self.world.app.codec = IdCodec('base64')
        self.flow = SimpleNamespace(quest=32, ended=False, **{
            attr: self.tw.rows[f'spaces.s2040.{name}'] for attr, name in
            (('navipoints', 'navipoint'), ('traps', 'trap'), ('quests', 'quest'))})
        self.inst = SimpleNamespace(flow=self.flow, members_in_space={p.session.entity.wire_id})
        self.world.dungeons = SimpleNamespace(instance_for_player=lambda _: self.inst)
        self.world.transform_locked = AsyncMock()
        self.origin = (320.40189, -217.75668, 592.41333)  # R5 protocol:13108
        self.home = p.actor.body = Character(new_id(), '轻功', 50, 4, 1, {}, 2040, self.origin, 0., 1)
        qinggong.initialize(p.state, self.tw, 0.)
        mounts.initialize(p.state, self.tw, 2040, 0.)

    async def jump(self, when, code):
        clock = SimpleNamespace(time=lambda: when, monotonic=lambda: when)
        with patch.object(qinggong, 'time', clock):
            await qinggong.handle_locked(self.world, self.p, actions.JUMP, [code, [], 0.])

    def move(self, when, pos):
        p, body = self.p, self.p.actor.body
        extra = p.air.check(p, pos, when)
        p.travel.check(body.position, pos, body.yaw, 0., when, speed_limit=p.air.speed_limit,
                       vertical_return=extra, player=p)
        body.position = pos
        return p.air.observe(p, when)

    async def first(self):
        # R5 protocol:13118–13175, including airborne pass through trap 1.
        await self.jump(7.442, 401)
        self.move(7.488, (320.31131, -217.75668, 591.70496))
        self.p.air.on_land = False
        for frame in ((7.515, 320.27759, -216.93889, 590.90845),
                      (7.639, 320.14096, -214.32669, 589.41376),
                      (7.762, 319.97357, -212.54469, 588.09119),
                      (7.877, 319.90683, -211.31946, 587.03442),
                      (7.996, 319.89340, -210.73164, 586.53107)):
            self.move(frame[0], frame[1:])
        await self.jump(8.027, 402)
        for frame in ((8.107, 319.88434, -211.41350, 586.54865),
                      (8.234, 319.66943, -211.98068, 586.45386),
                      (8.349, 319.55072, -212.17326, 585.79413),
                      (8.473, 319.44485, -205.65872, 583.91064),
                      (8.587, 319.46573, -202.82448, 581.91235),
                      (8.706, 318.97351, -201.71094, 580.09546)):
            self.move(frame[0], frame[1:])
        self.flow.quest = 34
        self.move(8.820, (318.85831, -201.37564, 579.09399))
        self.move(8.930, (318.65796, -201.47026, 578.10266))
        await self.jump(9.065, 1170)
        for frame in ((9.124, 318.33368, -201.91890, 577.17322),
                      (9.164, 317.34659, -202.73494, 575.82501),
                      (9.297, 316.09323, -203.69034, 575.04242),
                      (9.410, 315.06836, -204.77858, 574.70294),
                      (9.519, 314.01550, -206.00394, 574.46643),
                      (9.648, 312.95157, -207.36984, 574.27588),
                      (9.765, 311.88492, -208.87325, 574.10608)):
            self.move(frame[0], frame[1:])
        self.p.air.on_land = True
        await self.jump(9.844, 2178)
        self.move(9.894, (310.82352, -209.91196, 574.09467))
        self.move(10.011, (310.53018, -210.12318, 574.30688))
        await self.jump(10.032, 0)
        for frame in ((10.241, 310.74127, -210.00038, 574.84906),
                      (10.483, 311.81223, -209.37737, 575.27710),
                      (10.721, 312.95593, -208.70937, 575.00775),
                      (10.945, 313.93872, -207.94740, 574.37872)):
            self.move(frame[0], frame[1:])

    async def test_r5_paid_relaunch_then_confirmed_second_roof(self):
        await self.first()
        p = self.p
        attrs = p.state['attr']
        original_jp = qinggong.current_jp(p.state['jump'], attrs['QINGGONG_VALUE'], 11.357)
        await self.jump(11.357, 401)
        self.assertEqual(p.air.jump_state, 401)
        self.assertEqual(p.state['jump']['JP'], original_jp - qinggong.cost(self.tw, 4, attrs, 401))
        self.assertEqual(self.home.position, self.origin)
        self.move(11.357, (314.80466, -206.87181, 573.93597))
        p.air.on_land = False
        start = (315.58304, -205.93599, 573.71509)
        self.move(11.358, start)
        # Rejected R5 packets retain only altitude and horizontal distances.
        # Project those along the direction to the actual interactive trap.
        target = self.flow.traps[20]['position']
        unit = [(b - a) / math.dist(start[::2], target[::2])
                for a, b in zip(start[::2], target[::2])]

        def rebuilt(distance, height):
            return (start[0] + unit[0] * distance, height, start[2] + unit[1] * distance)
        self.move(11.392, rebuilt(1.499192, -203.323))
        self.move(11.742, rebuilt(4.751122, -199.7463))
        await self.jump(11.945, 1169)
        p.air.on_land = True
        self.move(12.098, rebuilt(6.720171, -203.4947))
        await self.jump(12.131, 2177)
        self.assertFalse(self.move(12.450, rebuilt(7.237956, -202.3542)))
        self.assertFalse(self.move(12.919, rebuilt(7.128627, -202.023)))
        # One further same-height sample is needed; no exact R5 final pose exists.
        self.assertTrue(self.move(13.044, rebuilt(7.128627, -202.023)))
        self.assertIs(p.actor.body, self.home)
        self.assertTrue(xianyu_roof.inside(self.flow.traps[20], self.home.position))
        self.assertFalse(await p.air.tick(p, 17))
        p.session.app.gaps.record.assert_not_called()

    async def test_wrong_copy_wrong_stage_and_unconfirmed_contact_cannot_relaunch(self):
        await self.first()
        p = self.p
        self.assertTrue(p.air.can_relaunch(p, 11.357))
        for obj, key, value in ((p.view, 'epoch', p.view.epoch + 1), (p, 'space_id', new_id()),
                                (p.air, 'on_land', False), (self.flow, 'quest', 32),
                                (p.air, '_crossed_first', False), (self.inst, 'members_in_space', set())):
            with self.subTest(key=key), patch.object(obj, key, value):
                self.assertFalse(p.air.can_relaunch(p, 11.357))
        await self.jump(11.357, 401)
        self.assertTrue(await p.air.tick(p, p.air.deadline))
        self.assertEqual(self.home.position, self.origin)

    def test_wanjie_routes_require_the_live_matching_first_trap(self):
        for scene in (2050, 2060, 2070):
            with self.subTest(scene=scene):
                flow = self.inst.flow = SimpleNamespace(
                    quest=1, ended=False, created_traps={1}, triggered_traps=set(), deleted_traps=set(),
                    navipoints=self.tw.rows[f'spaces.s{scene}.navipoint'],
                    quests=self.tw.rows[f'spaces.s{scene}.quest'],
                    traps=self.tw.rows[f'spaces.s{scene}.trap'])
                self.home.spaceno = scene
                self.home.position = flow.navipoints[223]['position']
                path = xianyu_roof.route(self.p, scripted=True)
                self.assertEqual(path.dest, flow.traps[1]['position'])
                self.assertIsNone(xianyu_roof.route(self.p))
                for key, value in (('quest', 2), ('created_traps', set()),
                                   ('triggered_traps', {1}), ('deleted_traps', {1})):
                    with patch.object(flow, key, value):
                        self.assertIsNone(xianyu_roof.route(self.p, scripted=True))
                        self.assertFalse(path.valid(self.p))

    async def test_script_needs_current_copy_authorized_graph_and_real_motion(self):
        p, world = self.p, self.world
        end = self.flow.navipoints[50]['qinggong_coordinate']
        data = dict(dest=list(end), flag=2, anim_name=b'qfly',
                    graph=self.tw.get('model', 1003)['navigation_fly_graph'].encode())
        for wrong in (world.app.codec.wire(new_id()), b'0'):
            await xianyu_roof.local_locked(world, p, True, [wrong], 1.)
            self.assertIsNone(p.air.scripted)
        await xianyu_roof.local_locked(world, p, False, [list(end), True], 2.5)
        await xianyu_roof.local_locked(world, p, True, [world.app.codec.wire(p.space_id)], 1.)
        await xianyu_roof.local_locked(world, p, False, [list(end), True], 2.5)
        world.transform_locked.assert_not_called()
        await xianyu_roof.local_locked(world, p, True, [world.app.codec.wire(p.space_id)], 1.)
        jump = p.air.scripted
        with patch.object(xianyu_roof, 'time', SimpleNamespace(monotonic=lambda: 1.01)):
            for override in ({'anim_name': b''}, {'graph': b''}, {'flag': True},
                             {'dest': list(self.origin)}, {'dest': [math.nan] * 3}, {'key': 3}):
                self.assertIsNone(jump.arm(p, data | override))
            self.assertIsNotNone(jump.arm(p, data))
            self.assertIsNone(jump.arm(p, data))
        self.assertFalse(jump.sample(p, end, 0., 0., 2.5))  # Ground never left.
        self.assertFalse(jump.arrived(p, [list(end), True], 2.5))
        p.air.on_land = False
        with self.assertRaises(MoveError):
            jump.sample(p, end, 0., 0., 1.01)
        with self.assertRaises(MoveError):
            jump.sample(p, self.flow.navipoints[32]['position'], 0., 0., 3.)
        self.assertFalse(jump.arrived(p, [list(end), True], 3.))
        mid = tuple((a + b) / 2 for a, b in zip(self.origin, end))
        self.assertTrue(jump.sample(p, mid, 0., 0., 1.8))
        self.assertFalse(jump.arrived(p, [list(end), True], 2.5))
        self.assertTrue(jump.sample(p, (end[0], self.origin[1], end[2]), 0., 0., 2.4))
        self.assertFalse(jump.arrived(p, [list(end), True], 2.5))
        self.assertTrue(jump.sample(p, end, 0., 0., 2.5))
        self.assertFalse(jump.arrived(p, [list(end), False], 2.5))
        self.assertFalse(jump.arrived(p, [list(self.origin), True], 2.5))
        self.assertFalse(jump.arrived(p, [list(end), True], 5.))
        p.view.epoch += 1
        await xianyu_roof.local_locked(world, p, False, [list(end), True], 2.5)
        world.transform_locked.assert_not_called()
