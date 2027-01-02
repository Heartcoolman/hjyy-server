"""TW 63.1.1.79 server-only draft. Archive-driven motion and rejection boundaries."""
from copy import deepcopy
import math
import struct
import unittest
from unittest.mock import patch

from hjyy.services import airwalls, mounts
from hjyy.services.airwalls import crosses_wall
from hjyy.services.movement import Motion, MoveError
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

    def test_ground_contact_flag_tracks_landing_and_airborne(self):
        air, p = self.p.air, self.p
        self.assertTrue(air.on_land)
        air.contact(p, False, 1.)
        self.assertFalse(air.on_land)
        self.move(1.1, self.home.position)
        self.assertFalse(air.on_land)
        air.begin(p, 2.)
        self.assertTrue(air.active)
        self.assertFalse(air.on_land)
        self.assertTrue(air.contact(p, True, 2.1))
        self.assertTrue(air.on_land)
        self.assertFalse(air.active)

    async def test_airborne_poses_apply_and_recover_clears_without_pullback(self):
        air, p = self.p.air, self.p
        self.home.spaceno = 17
        start = self.home.position = (129.36644, 40.123657, 101.323235)
        await self.jump(1., 401)
        self.assertTrue(air.active)
        air.contact(p, False, 1.01)
        await self.jump(1.1, 1169)
        floor = (129.043106, 33.930832, 85.363365)
        self.move(2.2, floor)
        self.assertEqual(self.home.position, floor)
        self.assertTrue(air.active)
        self.assertTrue(await air.recover(p, 3., 'test'))
        self.assertFalse(air.active)
        self.assertEqual(self.home.position, floor)
        self.assertFalse(await air.tick(p, 10.))
        self.assertEqual(self.home.position, floor)

    async def test_wudang_late_contact_and_poses_update_directly(self):
        air, p = self.p.air, self.p
        self.home.spaceno = 17
        start = self.home.position = (129.36644, 40.123657, 101.323235)
        await self.jump(1., 401)
        air.contact(p, False, 1.01)
        peak = (129.192047, 47.153713, 95.686142)
        self.move(1.24, tuple((a + b) / 2 for a, b in zip(start, peak)))
        self.move(1.48, peak)
        await self.jump(1.54, 1169)
        floor = (129.043106, 33.930832, 85.363365)
        for i in range(1, 5):
            self.move(1.54 + .24 * i, tuple(a + (b - a) * i / 4 for a, b in zip(peak, floor)))
        await self.jump(2.51, 2177)
        last = (129.0383, 33.931171, 85.004715)
        self.move(2.55, last)
        self.assertEqual(self.home.position, last)
        self.assertFalse(air.active)
        self.assertTrue(air.on_land)
        self.assertFalse(air.contact(p, True, 2.56))
        self.assertEqual(self.home.position, last)

    async def test_jinling_paid_relaunch_updates_jump_state_without_rollback(self):
        air, p = self.p.air, self.p
        start = self.home.position = (-1210.437622, -5.77527, -35.425625)
        peak = (-1234.882812, 17.355001, -6.540145)
        await self.jump(1., 401)
        air.contact(p, False, 1.01)
        last = start
        for i in range(1, 11):
            if i in (4, 7):
                await self.jump(1. + i * .23, 402 if i == 4 else 403)
            last = tuple(a + (b - a) * i / 10 for a, b in zip(start, peak))
            self.move(1. + i * .23, last)
        air.contact(p, True, 3.42)
        await self.jump(3.46, 2179)
        air.contact(p, False, 3.81)
        last = (-1234.672974, 17.027212, -5.45141)
        self.move(4.03, last)
        air.contact(p, True, 4.08)
        for q in ((-1234.028442, 16.920687, -4.476845), (-1233.32312, 17.377039, -3.499476)):
            last = q
            self.move(4.24, q)
        previous = air.deadline
        await self.jump(4.6, 401)
        self.assertEqual(air.jump_state, 401)
        self.assertGreater(air.deadline, previous)
        self.assertFalse(await air.tick(p, previous))
        self.assertEqual(self.home.position, last)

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

    def test_float32_wall_geometry_still_crosses_while_player_poses_pass(self):
        scene = self.home.spaceno = 2085
        wall_rows = self.tw.rows['spaces.s2085.dynamic_airwall']
        trap = self.tw.get('spaces.s2085.trap', 10)
        event = self.tw.get('spaces.s2085.event', trap['trigger_event'])
        gate, = event['model_removed']
        self.assertEqual(trap['position'], wall_rows[gate]['barrier_position'])
        self.p.space_id = self.p.actor.entity.wire_id
        scope = scene, self.p.space_id
        airwalls.ledger(self.world).set_active(scope, (wall_rows[gate],))
        wire = struct.unpack('3f', struct.pack('3f', *trap['position']))
        old = (871.79, -166.26, 747.71)
        beyond = tuple(2 * b - a for a, b in zip(old, trap['position']))
        travel = self.p.travel
        at = travel.check(old, wire, 0., 0., 1., player=self.p)
        self.assertLess(math.dist(at, wire), .001)
        self.assertTrue(crosses_wall(wall_rows[gate], old, at))
        self.assertFalse(crosses_wall(wall_rows[gate], old, old))
        self.assertEqual(travel.check(at, beyond, 0., 0., 2., player=self.p), beyond)
        airwalls.ledger(self.world).remove(scope, (gate,))
        self.assertEqual({w['serial_id'] for w in airwalls.ledger(self.world).resolve(scene, scope)}, set())
