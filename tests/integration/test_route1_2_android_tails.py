"""63.1.1.79 Android combo/roll frames and local_move state on loopback, without pullbacks."""
import math
from unittest.mock import patch

from hjyy.services import actions, qinggong
from tests.integration.test_route1_1_android_wire import LoopbackWire, _ledger

MAIN = _ledger('route1_1_android_20261231.json', 'main')
PURE = _ledger('route1_1_android_20261231.json', 'pure')


class AndroidTails(LoopbackWire):
    async def pose_frame(self, log, n):
        _, xyz, yaw = log[n]
        await self.pose(xyz, self.p.actor.body.yaw if yaw is None else yaw)

    async def test_paid_roll_combo_positions_commit_without_correction(self):
        peer, p = await self.hero(17, 7849, MAIN)
        room = await self.enter_room()
        await self.pause_ticks(p)
        self.clock()
        mob, = room.monsters.values()
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        mx, my, mz = mob.body.position
        start = (mx + 3., my, mz)
        await self.move_to(p, start)
        await self.barrier()
        peer.transforms.clear()
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            await self.cast(peer, p, 407, mob.entity.wire_id)
            for k in (1, 2, 3, 4):
                point = (mx + 3. - k * .4, my, mz)
                await self.pose(point, p.actor.body.yaw)
                self.assertLess(math.dist(p.actor.body.position, point), .001, k)
            await self.end(peer, p, 407)
            await self.cast(peer, p, 401, mob.entity.wire_id)
            await peer.call('jump_change_land_state', 0)
            await self.end(peer, p, 401)

        jp_before = self.jp(p)
        await self.cast(peer, p, 400)
        await peer.call(actions.ROLL_COST)
        await self.barrier()
        self.assertIsNone(p.travel.unpaid_roll(p, self.now()))
        self.assertLess(self.jp(p), jp_before)
        for k in (1, 2, 3, 4):
            point = (start[0], my, mz + k * .6)
            await self.pose(point, p.actor.body.yaw)
            self.assertLess(math.dist(p.actor.body.position, point), .001, k)
        await peer.call(actions.GROUND, 1)
        await self.barrier()
        end_point = (start[0] - 2., my, start[2] + 2.)
        await self.pose(end_point, p.actor.body.yaw)
        self.assertLess(math.dist(p.actor.body.position, end_point), .001)
        await self.end(peer, p, 400)
        self.assertFalse(peer.transforms)
        self.clean()


class Ship(LoopbackWire):
    async def test_server_transform_then_walk_and_lift_positions_commit(self):
        self.peer, self.role = await self.new_peer(0, school=6, level=89)
        await self.arrive(self.peer, self.role, 74, PURE[2710][1])
        await self.pause_ticks(self.role)
        self.clock()
        await self.move_to(self.role, PURE[2710][1])
        await self.peer.drain(0.05)
        self.peer.transforms.clear()
        for n in sorted(k for k in PURE if 2711 <= k <= 2723):
            value = PURE[n][1]
            if type(value) is tuple:
                await self.pose(value, (PURE[n][2] if len(PURE[n]) > 2 else None) or self.role.actor.body.yaw)
                self.assertLess(math.dist(self.role.actor.body.position, value), .001)
        x, y, z = self.role.actor.body.position
        lifted = (x, y + 6., z)
        await self.pose(lifted, self.role.actor.body.yaw)
        self.assertAlmostEqual(self.role.actor.body.position[1], y + 6., places=3)
        self.assertFalse(self.peer.transforms)
        self.clean()

    async def test_local_move_pairs_toggle_flag_without_teleporting_server_actor(self):
        self.peer, self.role = await self.new_peer(0, school=6, level=89)
        await self.arrive(self.peer, self.role, 74, PURE[2160][1])
        await self.pause_ticks(self.role)
        self.clock()
        self.p = self.role
        await self.move_to(self.role, PURE[2160][1])
        await self.peer.drain(0.05)
        self.peer.transforms.clear()
        for n in (2186, 2209):
            point = PURE[n][1]
            await self.local()
            self.assertTrue(self.role.travel.local_moving)
            await self.local(point)
            self.assertFalse(self.role.travel.local_moving)
            self.assertEqual(self.role.actor.body.position, PURE[2160][1])
            await self.pose(point, PURE[n][2] or self.role.actor.body.yaw)
            self.assertLess(math.dist(self.role.actor.body.position, point), .001)
            await self.move_to(self.role, PURE[2160][1])
            await self.peer.drain(0.05)
        # Exactly the two explicit move_to resets may transform; local_move start/stop
        # and local pose updates must never add server transforms of their own.
        self.assertEqual(len(self.peer.transforms), 2)
        for xyz, _ in self.peer.transforms:
            self.assertLess(math.dist(xyz, PURE[2160][1]), .01)
        self.clean()
