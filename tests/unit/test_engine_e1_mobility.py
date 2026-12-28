"""TW 63.1.1.79 server-only draft. Archive-driven motion and rejection boundaries."""
from copy import deepcopy
import math
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import mounts, story_navigation, xianyu_roof
from hjyy.services.airborne import FLIGHT_TIMEOUT
from hjyy.services.movement import Motion, MoveError, crosses_wall
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from tests.unit import test_jinling_air as jinling


class Mobility(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    setUp = jinling.JinlingAir.setUp
    jump = jinling.JinlingAir.jump
    move = jinling.JinlingAir.move

    def ride(self):
        mount, data = self.p.state['mount'], self.p.state['mounts_data']
        no = self.tw.get('stuff_items', 206043)['horse_change']
        data.update(dress_mount=no, dress_mounts={1: no}, has_mounts={no: -1})
        mount.update(used_mount=str(no), is_riding=True, riding_mode=mounts.DEFAULT_MODE)
        self.p.state['attr'].update(mounts._speeds(self.tw, mount, data))
        mounts.validate(self.p.state, self.tw)

    async def test_takeoff_commit_is_atomic_and_late_down_is_idempotent(self):
        self.ride()
        p = self.p
        before = deepcopy(p.state)
        with patch.object(self.world, 'change_locked', side_effect=OSError):
            with self.assertRaises(OSError):
                await self.jump(1., 401)
        self.assertEqual(p.state, before)
        self.assertFalse(p.synced)
        self.assertIs(p.actor.body, self.home)
        await self.jump(1., 401)
        self.assertEqual(p.revision, 1)
        self.assertEqual(p.air.mode(p, 1.), Motion.FREE_JUMP)
        self.assertFalse(p.state['mount']['is_riding'])
        self.assertLess(p.state['jump']['JP'], before['jump']['JP'])
        self.assertEqual(p.state['mounts_data']['dress_mounts'], before['mounts_data']['dress_mounts'])
        self.assertEqual(p.synced, [(sync_event('RideDown'), {}), (sync_event('Jump'), {'jump_state': 401})])
        self.assertFalse(await mounts.dismount_locked(self.world, p))
        self.assertEqual(p.revision, 1)
        for stage, code in enumerate((402, 403, 1171), 2):
            await self.jump(float(stage), code)
            self.assertEqual(p.air.jump_state, code)
            self.assertEqual(p.revision, stage)

    async def test_unpaid_or_skipped_start_never_dismounts(self):
        self.ride()
        self.p.state['jump'].update(JP=0., JP_resume_ts=1.)
        for code in (402, 1169, 401):
            await self.jump(1., code)
            self.assertFalse(self.p.air.active)
            self.assertTrue(self.p.state['mount']['is_riding'])
            self.assertEqual(self.p.revision, 0)

    def test_stale_ground_flag_needs_checked_level_motion(self):
        # P20650–20682. Neither elapsed time nor a repeated idle frame is a ride permit.
        air, p = self.p.air, self.p
        self.home.position = (-1182.449707, -3.815335, -63.795593)
        air.contact(p, False, 1.)
        self.move(1., self.home.position)
        self.move(2.1, self.home.position)
        self.assertFalse(air.on_land)
        self.move(2.4, (-1182.789795, -3.815335, -67.379608))
        self.assertTrue(air.on_land)

    async def test_downhill_without_contact_still_times_out_and_cannot_bank_speed(self):
        air, p = self.p.air, self.p
        # Wudang Q360–407: the lower plateau requires a real contact.
        self.home.spaceno = 17
        start = self.home.position = (129.36644, 40.123657, 101.323235)
        await self.jump(1., 401)
        air.contact(p, False, 1.01)
        await self.jump(1.1, 1169)
        floor = (129.043106, 33.930832, 85.363365)
        for i in range(1, 6):
            self.move(1.1 + i * .2, tuple(a + (b - a) * i / 5 for a, b in zip(start, floor)))
        self.move(2.2, floor)
        await self.jump(2.3, 2177)
        self.assertTrue(air.active)
        budget = p.travel.updated, p.travel.remaining
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            self.move(2.2, self.tw.get('spaces.s17.npc', 128)['position'])
        self.assertEqual((p.travel.updated, p.travel.remaining), budget)
        self.assertTrue(await air.tick(p, 1.1 + FLIGHT_TIMEOUT))
        self.assertEqual(self.home.position, start)

    async def test_wudang_late_contact_after_two_heights(self):
        # Q360–388. Delay the contact to exercise the other callback order.
        self.home.spaceno = 17
        start = self.home.position = (129.36644, 40.123657, 101.323235)
        await self.jump(1., 401)
        self.p.air.contact(self.p, False, 1.01)
        peak = (129.192047, 47.153713, 95.686142)
        self.move(1.24, tuple((a + b) / 2 for a, b in zip(start, peak)))
        self.move(1.48, peak)
        await self.jump(1.54, 1169)
        floor = (129.043106, 33.930832, 85.363365)
        for i in range(1, 5):
            self.move(1.54 + .24 * i, tuple(a + (b - a) * i / 4 for a, b in zip(peak, floor)))
        await self.jump(2.51, 2177)
        last = (129.0383, 33.931171, 85.004715)
        self.assertFalse(self.move(2.55, last))
        self.assertEqual(self.home.position, start)
        self.assertTrue(self.p.air.contact(self.p, True, 2.56))
        self.assertEqual(self.home.position, last)

    async def test_jinling_paid_relaunch_before_level_ground_preserves_rollback(self):
        # Interpolate to P21451. P21470–21484 re-establishes contact while
        # moving up a slope. The level samples from P21299 never occur here.
        air, p = self.p.air, self.p
        start = self.home.position = (-1210.437622, -5.77527, -35.425625)
        peak = (-1234.882812, 17.355001, -6.540145)
        await self.jump(1., 401)
        air.contact(p, False, 1.01)
        for i in range(1, 11):
            if i in (4, 7):
                await self.jump(1. + i * .23, 402 if i == 4 else 403)
            self.move(1. + i * .23, tuple(a + (b - a) * i / 10 for a, b in zip(start, peak)))
        air.contact(p, True, 3.42)
        await self.jump(3.46, 2179)
        air.contact(p, False, 3.81)
        self.move(4.03, (-1234.672974, 17.027212, -5.45141))
        air.contact(p, True, 4.08)
        self.move(4.24, (-1234.028442, 16.920687, -4.476845))
        self.move(4.49, (-1233.32312, 17.377039, -3.499476))
        previous = air.deadline
        await self.jump(4.6, 401)
        self.assertEqual(air.jump_state, 401)
        self.assertGreater(air.deadline, previous)
        self.assertFalse(await air.tick(p, previous))
        self.assertEqual(self.home.position, start)

    def test_ordinary_walls_are_finite_rotated_and_active_in_both_directions(self):
        for serial in (1, 2, 60):
            wall = self.tw.get('spaces.s2042.dynamic_airwall', serial)
            x, y, z = wall['barrier_position']
            dx, dz = math.sin(wall['orientation']), math.cos(wall['orientation'])
            def point(side, across=0., height=0.):
                return x + dx * side + dz * across, y + height, z + dz * side - dx * across
            for side in (-1, 1):
                self.assertTrue(crosses_wall(wall, point(side), point(-side)))
                self.assertFalse(crosses_wall(wall, point(side), point(side, 1)))
                self.assertFalse(crosses_wall(wall, point(side, wall['width']), point(-side, wall['width'])))
                above = wall['height'] + 1
                self.assertFalse(crosses_wall(wall, point(side, height=above), point(-side, height=above)))

    def test_scene_edges_link_to_predecessor_and_allow_endpoint_jitter(self):
        for task, serial in ((50605, 22), (50606, 48), (50608, 31)):
            choices, _ = story_navigation.task_edges(self.tw, task)
            self.assertIn(serial, {e.nav for e in choices})
            self.assertTrue(all(e.dest[::2] == self.tw.get('tasks', task)['target_position'][::2]
                                for e in choices))
        choices, previous = story_navigation.task_edges(self.tw, 50606)
        self.assertEqual([e.nav for e in choices], [48])
        self.assertIn(choices[0].start, previous)
        edge = next(e for e in xianyu_roof.edges(self.tw, 2042) if e.nav == 75 and e.start[1] > e.dest[1])
        path = xianyu_roof.Route((), edge.start, edge)
        self.assertTrue(path.near((297.047028, -216.011734, 570.616028)))  # Q2843, 3.558m
        self.assertFalse(path.near(edge.start))

    def test_float32_interaction_on_wall_cannot_bridge_the_closed_gate(self):
        scene = self.home.spaceno = 2085
        wall_rows = self.tw.rows['spaces.s2085.dynamic_airwall']
        trap = self.tw.get('spaces.s2085.trap', 10)
        event = self.tw.get('spaces.s2085.event', trap['trigger_event'])
        gate, = event['model_removed']
        self.assertEqual(trap['position'], wall_rows[gate]['barrier_position'])
        flow = SimpleNamespace(scene=scene, active_walls={gate}, boss_walls=set(),
                               dynamic_airwalls=wall_rows)
        self.p.space_id = self.p.actor.entity.wire_id
        self.world.dungeons = SimpleNamespace(instance_for_player=lambda _: SimpleNamespace(flow=flow))
        wire = struct.unpack('3f', struct.pack('3f', *trap['position']))
        old = (871.79, -166.26, 747.71)  # 2085 loopback approach from the left gate
        beyond = tuple(2 * b - a for a, b in zip(old, trap['position']))
        travel = self.p.travel
        at = travel.check(old, wire, 0., 0., 1., player=self.p)
        self.assertLess(math.dist(at, wire), .001)
        self.assertFalse(crosses_wall(wall_rows[gate], old, at))
        with self.assertRaisesRegex(MoveError, 'active_airwall'):
            travel.check(at, beyond, 0., 0., 2., player=self.p)
        flow.active_walls.clear()
        self.assertEqual(travel.check(at, beyond, 0., 0., 2., player=self.p), beyond)
