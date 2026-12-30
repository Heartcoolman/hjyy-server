"""TW qfly edge coverage, paid landing and R5 regression with missing frames rebuilt."""
from bisect import bisect_right
import math
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import actions, mounts, navigation_data, qinggong, world_traps, xianyu_roof
from hjyy.services.airborne import Airborne
from hjyy.services.catalog_world import catalog_world
from hjyy.services.movement import Limits, MoveError, Travel
from hjyy.services.scene_catalog import SceneCatalog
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
        self.assertTrue(world_traps.inside(self.flow.traps[20], self.home.position))
        self.assertFalse(await p.air.tick(p, 17))
        p.session.app.gaps.record.assert_not_called()

    async def test_wrong_copy_wrong_scene_and_unconfirmed_contact_cannot_relaunch(self):
        await self.first()
        p = self.p
        self.assertTrue(p.air.can_relaunch(p, 11.357))
        for obj, key, value in ((p.view, 'epoch', p.view.epoch + 1), (p, 'space_id', new_id()),
                                (p.air, 'on_land', False), (p.actor.body, 'spaceno', 2041),
                                (p.air, '_crossed', None), (self.inst, 'members_in_space', set())):
            with self.subTest(key=key), patch.object(obj, key, value):
                self.assertFalse(p.air.can_relaunch(p, 11.357))
        await self.jump(11.357, 401)
        self.assertTrue(await p.air.tick(p, p.air.deadline))
        self.assertEqual(self.home.position, self.origin)

    def test_scripted_routes_are_independent_of_quest_and_trap_state(self):
        for scene in (2050, 2060, 2070):
            with self.subTest(scene=scene):
                self.home.spaceno = scene
                point = self.tw.get(f'spaces.s{scene}.navipoint', 223)
                self.home.position = point['position']
                path, = xianyu_roof.routes(self.p, scripted=True)
                self.assertEqual(path.dest, self.tw.get(f'spaces.s{scene}.trap', 1)['position'])
                self.assertTrue(path.valid(self.p))
                for obj, key, value in ((self.flow, 'ended', True),
                                        (self.inst, 'members_in_space', set()),
                                        (self.p, 'pending', True),
                                        (self.p, 'space_id', None)):
                    with patch.object(obj, key, value):
                        self.assertFalse(xianyu_roof.routes(self.p, scripted=True))
                        self.assertFalse(path.valid(self.p))

    def test_all_official_flight_edges_are_bidirectional_with_a_verified_choice(self):
        from hjyy.services.dungeon import SUPPORTED_SPACENOS
        directions = 0
        graph = self.tw.get('model', 1003)['navigation_fly_graph'].encode()
        for scene in sorted(SUPPORTED_SPACENOS):
            self.home.spaceno = scene
            for serial, row in self.tw.rows[f'spaces.s{scene}.navipoint'].items():
                if row.get('No') != 2:
                    continue
                src, dst = row['position'], row['qinggong_coordinate']
                for a, b in ((src, dst), (dst, src)):
                    with self.subTest(scene=scene, serial=serial, destination=b):
                        directions += 1
                        self.home.position = a
                        paths = xianyu_roof.routes(self.p, scripted=True)
                        jump = xianyu_roof.ScriptedJump(paths, xianyu_roof.time.monotonic())
                        data = dict(graph=graph, flag=row['qinggong_choice'],
                                    anim_name=b'qfly', dest=list(b))
                        self.assertIsNone(jump.arm(self.p, data | {'flag': -1}))
                        self.assertIsNotNone(jump.arm(self.p, data))
                        self.assertEqual(jump.path.edge.nav, serial)
                        self.assertEqual(jump.path.dest, b)
                        self.p.air.on_land = False
                        mid = tuple((x + y) / 2 for x, y in zip(a, b))
                        elapsed = math.dist(a, b) / self.p.travel.limits.max_speed + .1
                        self.assertTrue(jump.sample(self.p, mid, 0, 0, jump.start + elapsed/2))
                        self.assertTrue(jump.sample(self.p, b, 0, 0, jump.start + elapsed))
                        self.assertTrue(jump.arrived(self.p, [list(b), 1], jump.start + elapsed))
        self.assertEqual(directions, 36)

    def test_every_exported_marker_requires_a_directed_graph_witness(self):
        graph = self.tw.get('model', 1003)['navigation_fly_graph'].encode()
        # Some open-world endpoints are outside the small unit arena. Use
        # the catalog transport limits, including its actual maximum speed.
        tables = catalog_world(SceneCatalog(self.tw), 74, auto_chapter=True)
        limits = Limits.from_row(tables.get('movement', 74))
        self.p.travel = Travel.start(limits, 0.)
        self.world.dungeons = None
        self.p.air.on_land = False

        def pose(xyz):
            return struct.unpack('3f', struct.pack('3f', *xyz))

        scenes = moving = stationary = authorized = 0
        for name in self.tw.rows:
            if not name.startswith('spaces.s') or not name.endswith('.navipoint'):
                continue
            rows = self.tw.rows[name]
            placements = {i: r for i, r in rows.items() if r.get('No') == 2}
            if not placements:
                continue
            scenes += 1
            scene = int(name.split('.')[1][1:])
            self.home.spaceno = scene
            edges = xianyu_roof.edges(self.tw, scene)
            # No=2 alone is insufficient. Preserve both graph node IDs:
            # coincident nodes can have different outgoing directions.
            raw = navigation_data.load()['edges'].get(str(scene), ())
            arcs = {(r['nodes'], r['choice']) for r in raw}
            forbidden = {(pose(r['dest']), pose(r['start']), r['choice']) for r in raw
                         if (r['nodes'][::-1], r['choice']) not in arcs}
            verified = {(serial, pose(r['start']), pose(r['dest']), r['choice'])
                        for r in raw for serial in r['nav']}
            expected = set()
            for i, row in placements.items():
                a, b = row['position'], row['qinggong_coordinate']
                if a == b:
                    # Example: the "普通路点" marker in Jinling. There is
                    # no displacement to grant, including on a reverse edge.
                    stationary += 1
                    continue
                moving += 1
                for start, end in ((a, b), (b, a)):
                    choice = row.get('qinggong_choice')
                    edge = xianyu_roof.Edge(i, start, end, choice)
                    wire = pose(start), pose(end), choice or 0
                    if (i, *wire) not in verified or wire in forbidden:
                        self.assertNotIn(edge, edges)
                        continue
                    expected.add(edge)
                    authorized += 1
                    self.home.position = pose(start)
                    paths = xianyu_roof.routes(self.p, scripted=True)
                    data = dict(graph=graph, anim_name=b'qfly', dest=list(pose(end)), flag=choice or 0)
                    flight = xianyu_roof.ScriptedJump(paths, xianyu_roof.time.monotonic())
                    payload = flight.arm(self.p, data)
                    self.assertIsNotNone(payload, (scene, i, start))
                    self.assertEqual(payload['dest'], list(end))
                    self.assertEqual(flight.motion.keys[0][1], pose(start))
                    self.assertLess(math.dist(flight.motion.keys[-1][1], end), .001)
                    self.assertFalse(flight.arrived(self.p, [list(pose(end)), True],
                                                    flight.start + flight.motion.end))
                    # Exercise every remaining direction through STOP. Sample
                    # the graph in server time instead of riding-speed chords.
                    motion = flight.motion
                    steps = max(3, math.ceil(motion.reach / .55))
                    for step in range(1, steps+1):
                        dt = motion.reach * step / steps
                        j = bisect_right(motion.keys, (dt, (math.inf,)))
                        t, x = motion.keys[j-1]
                        u, y = motion.keys[j]
                        xyz = pose(tuple(a + (b-a)*(dt-t)/(u-t) for a, b in zip(x, y)))
                        self.assertTrue(flight.sample(self.p, xyz, 0., 0., flight.start + dt))
                    landed = flight.start + motion.end + .01
                    self.assertTrue(flight.arrived(self.p, [list(pose(end)), True], landed),
                                    (scene, i, start))
            self.assertSetEqual(set(edges), expected, name)
        self.assertEqual((scenes, moving, stationary), (357, 4310, 16))
        self.assertEqual(authorized, 7979)

    def test_world_without_quest_and_without_choice_resolves_missing_flag(self):
        # s101.nav_data maps the missing choice of point 1280 to 0 in both directions.
        self.home.spaceno = 101
        nav = self.tw.get('spaces.s101.navipoint', 1280)
        self.assertNotIn('qinggong_choice', nav)
        self.home.position = nav['position']
        self.world.dungeons = None
        self.p.space_id = None
        self.world.visits = SimpleNamespace(instances={101: new_id()})
        graph = self.tw.get('model', 1003)['navigation_fly_graph'].encode()
        paths = xianyu_roof.routes(self.p, scripted=True)
        jump = xianyu_roof.ScriptedJump(paths, xianyu_roof.time.monotonic())
        data = dict(graph=graph, flag=0, anim_name=b'qfly', dest=list(nav['qinggong_coordinate']))
        self.assertIsNotNone(jump.arm(self.p, data))
        self.assertEqual(jump.path.edge.nav, 1280)
        self.assertTrue(jump.path.valid(self.p))
        self.world.visits.instances[101] = new_id()
        self.assertFalse(jump.path.valid(self.p))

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

    def test_manor_descent_cannot_grant_a_jump_or_a_free_move(self):
        p = self.p
        self.home.spaceno = 2050
        self.home.position = self.tw.get('spaces.s2050.navipoint', 223)['position']
        path, = xianyu_roof.routes(p, scripted=True)
        start = self.home.position = path.dest
        floor = self.tw.get('spaces.s2050.navipoint', 205)['position']
        run = self.tw.get('move_speed', 1)['run']
        forward = tuple((b - a) / math.dist(start[::2], floor[::2])
                        for a, b in zip(start[::2], floor[::2]))

        def sample(dt):
            return (start[0] + forward[0] * run * dt,
                    max(floor[1], start[1] - .5 * 10 * dt**2),
                    start[2] + forward[1] * run * dt)

        before = p.travel.updated, p.travel.remaining
        t = 44.339  # 00:53 R6, synthetic gravity trace at the original cadence.
        p.air.contact(p, False, t)
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            self.move(t + 1.244, sample(1.244))  # No authorized flight.
        p.air.descent = xianyu_roof.LandingDescent.at_landing(p, path, t - .043)
        self.assertEqual(p.air.descent.floor, floor)
        p.air.contact(p, False, t)
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            self.move(t + 1.244, sample(1.244))  # No previous descending sample.
        self.assertEqual((p.travel.updated, p.travel.remaining), before)
        self.move(t + .2, sample(.2))
        self.move(t + .227, sample(.227))
        x, y, z = sample(1.244)
        old = self.home.position
        before = p.travel.updated, p.travel.remaining
        for dt, pos in ((1.244, (x, start[1], z)),  # horizontal
                        (1.244, (x, start[1] + (start[1] - y), z)),  # upward
                        (.6, (x, y, z)),  # premature
                        (1.244, floor),  # past the horizontal budget
                        (1.244, (old[0], y, old[2] - run)),  # off the route
                        (2.3, (floor[0], floor[1] - run, floor[2])),  # below the floor
                        (5., (x, y, z))):  # expired
            with self.subTest(dt=dt, pos=pos), self.assertRaisesRegex(MoveError, 'distance_limit'):
                self.move(t + dt, pos)
            self.assertEqual((p.travel.updated, p.travel.remaining), before)
        for obj, key, value in ((p, 'pending', True), (p, 'space_id', new_id()),
                                (p.view, 'epoch', p.view.epoch + 1)):
            with patch.object(obj, key, value), self.assertRaisesRegex(MoveError, 'distance_limit'):
                self.move(t + 1.244, sample(1.244))
        self.move(t + 1.244, sample(1.244))
        self.assertEqual(p.travel.remaining, 0)
        p.air.contact(p, True, t + 1.245)
        self.assertIsNone(p.air.descent)
        p.air.contact(p, False, t + 1.246)
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            self.move(t + 2.3, floor)

    async def test_last_contact_can_confirm_a_stable_landing_but_not_the_apex(self):
        p = self.p
        dest = self.flow.navipoints[50]['qinggong_coordinate']
        # A nearby higher table point supplies altitude for an aerial sample.
        height = self.flow.navipoints[51]['qinggong_coordinate'][1]
        apex = (dest[0], height, dest[2])
        await self.jump(1., 401)
        p.air.contact(p, False, 1.01)
        # This height exceeds the first clip's rise. Pay for the second
        # stage before continuing towards the higher authored waypoint.
        for i in range(1, 7):
            if i == 3:
                await self.jump(1.51, 402)
            self.move(1. + i * .25, tuple(a + i * (b - a) / 6
                                          for a, b in zip(self.origin, apex)))
        self.move(2.6, apex)
        await self.jump(2.7, 2178)
        self.assertFalse(p.air.contact(p, True, 2.75))
        self.assertIsNot(p.actor.body, self.home)
        p.air.contact(p, False, 2.76)
        self.move(3., (dest[0], (height + dest[1]) / 2, dest[2]))
        self.move(3.3, dest)
        self.move(3.4, dest)
        self.assertIsNot(p.actor.body, self.home)
        self.assertTrue(p.air.contact(p, True, 3.5))
        self.assertIs(p.actor.body, self.home)
        self.assertEqual(self.home.position, dest)
