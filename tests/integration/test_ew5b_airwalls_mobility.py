"""TW movement samples and monster/world airwall geometry on offline loopback."""
import math
from types import SimpleNamespace

from hjyy.services import actions, airwalls, movement
from tests.integration.test_route1_1_android_wire import LoopbackWire


# P5945–5997
SHORT = (
    (0, (-982.221008, -3.6032, 360.438904, 3.112)),
    (0, 305),
    (281, True),
    (376, False),
    (384, (-982.221008, -0.865548, 360.438904, 3.112)),
    (417, 2081),
    (522, 305),
    (522, (-982.221008, -0.961979, 360.438904, 3.112)),
    (558, (-982.221008, 0.466712, 360.438904, 3.112)),
    (671, (-982.221008, 1.570241, 360.438904, 3.112)),
    (795, (-982.221008, 1.761393, 360.438904, 3.112)),
    (912, (-982.221008, 1.361224, 360.438904, 3.112)),
    (1030, (-982.221008, 0.348833, 360.438904, 3.112)),
    (1151, 1073),
    (1152, (-982.221008, -1.087328, 360.438904, 3.112)),
    (1272, (-982.221008, -2.720269, 360.438904, 3.112)),
    (1351, True),
    (1403, 2081),
    (1403, (-982.221008, -3.603245, 360.438904, 3.112)),
    (1432, (-982.221008, -3.603245, 360.438904, 3.112)),
)

# P6062–6147
JINLING = (
    (0, (-982.220703, -3.603245, 360.428101, 3.112)),
    (0, 305),
    (58, True),
    (58, False),
    (59, (-982.220703, -3.481564, 360.428101, 3.112)),
    (146, (-982.220703, -2.202943, 360.428101, 3.112)),
    (264, (-982.220703, -1.3992, 360.428101, 3.112)),
    (390, (-982.220703, -1.359614, 360.428101, 3.112)),
    (424, 306),
    (505, (-982.220703, -2.101032, 360.428101, 3.112)),
    (626, (-982.220703, 0.322932, 360.428101, 3.112)),
    (743, (-982.220703, 2.069598, 360.428101, 3.112)),
    (864, (-982.220703, 2.579659, 360.428101, 3.112)),
    (987, (-982.220703, 2.737235, 360.428101, 3.112)),
    (1112, 307),
    (1182, (-982.220703, 2.47427, 360.428101, 3.112)),
    (1221, (-982.242615, 4.399452, 360.554779, 3.112)),
    (1341, (-982.217712, 6.684361, 360.614319, 3.112)),
    (1462, (-982.254883, 8.069815, 360.630829, 3.112)),
    (1583, (-982.270874, 8.698034, 360.582275, 3.112)),
    (1704, (-982.200256, 8.658741, 360.593994, 3.112)),
    (1822, (-982.192444, 8.53673, 360.677673, 3.112)),
    (1942, (-982.272278, 8.523068, 360.674561, 3.112)),
    (2062, (-982.267639, 7.950634, 360.600433, 3.112)),
    (2182, (-982.250305, 6.30859, 360.553162, 3.112)),
    (2224, 1075),
    (2303, (-982.243225, 2.745547, 360.513672, 3.112)),
    (2481, (-982.242004, -0.531345, 360.471863, 3.112)),
    (2558, True),
    (2558, (-982.240861, -3.6032, 360.433044, 3.112)),
    (2644, 2083),
    (2719, (-982.240479, -3.603246, 360.420074, 3.112)),
    (2725, (-982.240479, -3.603246, 360.420074, 3.112)),
)

# P6801–6876
RESTART = (
    (0, (122.748413, 35.067127, 96.954552, 1.023628)),
    (0, 305),
    (120, False),
    (120, (122.748421, 35.314373, 96.960182, 1.021951)),
    (174, (122.748421, 36.878521, 96.960182, 1.021951)),
    (292, (122.748421, 37.346642, 96.960182, 1.021951)),
    (414, 2081),
    (504, (122.748421, 37.277317, 96.960182, 1.021951)),
    (532, (122.748421, 37.086918, 96.960182, 1.021951)),
    (613, 305),
    (651, (122.748421, 37.054348, 96.960182, 1.021951)),
    (773, (122.748421, 38.762428, 96.960182, 1.021951)),
    (893, (122.444702, 39.075077, 96.960182, 1.021951)),
    (1011, (122.413879, 39.027069, 96.960182, -2.194272)),
    (1051, 306),
    (1130, (122.413879, 38.266338, 96.960182, -2.150883)),
    (1250, (122.024269, 39.558456, 96.712166, -2.146211)),
    (1369, (120.884308, 41.332275, 95.999283, -2.138791)),
    (1491, (120.072845, 41.858093, 95.498344, -2.117533)),
    (1612, (119.275314, 42.01955, 95.006004, -2.117522)),
    (1732, (118.442574, 41.753105, 94.489159, -2.120828)),
    (1852, (117.51622, 40.845947, 93.920135, -2.12326)),
    (1972, (116.575699, 38.644356, 93.346199, -2.122633)),
    (2092, (115.805153, 36.222862, 92.873589, -2.12436)),
    (2213, True),
    (2214, 1106),
    (2214, (115.168694, 33.931175, 92.485489, -2.116496)),
    (2294, 2114),
    (2335, (115.14418, 33.931175, 92.470398, -2.121414)),
    (2373, (115.14418, 33.931175, 92.470398, -2.121506)),
)

# P6803–6902
STAIRS = (
    (0, (125.320473, 42.124146, 97.921745, 1.029068)),
    (0, 305),
    (86, (125.310966, 42.124146, 97.916023, 1.029068)),
    (86, False),
    (86, (125.269112, 42.772377, 97.890839, 1.029068)),
    (193, (125.317757, 44.285805, 97.920105, 1.029068)),
    (313, (125.385666, 44.987362, 97.960976, 1.029068)),
    (410, 306),
    (470, (125.397614, 45.142632, 97.968163, 1.029068)),
    (553, (125.397614, 45.652817, 97.968163, 1.029068)),
    (675, (125.397614, 46.958172, 97.968163, 1.029068)),
    (794, (125.397614, 48.943726, 97.968163, 1.029068)),
    (915, (125.397614, 49.487724, 97.968163, -2.324179)),
    (1035, (125.397614, 49.162876, 97.968163, -2.126748)),
    (1156, 339),
    (1201, (125.312347, 48.568081, 97.915161, -2.1268)),
    (1275, (124.16494, 50.306747, 97.210312, -2.120159)),
    (1396, (122.958145, 52.468857, 96.488365, -2.121848)),
    (1515, (121.744026, 54.656082, 95.757767, -2.118792)),
    (1636, (120.538399, 56.482201, 95.0392, -2.103681)),
    (1755, (119.367439, 57.294628, 94.340187, -2.103937)),
    (1877, (118.250496, 57.126732, 93.669724, -2.106887)),
    (1998, (117.225471, 56.600983, 93.058716, -2.10916)),
    (2116, (116.160675, 55.475639, 92.423264, -2.108827)),
    (2237, (115.046356, 53.494473, 91.760223, -2.110511)),
    (2358, (113.891342, 50.608421, 91.07312, -2.110115)),
    (2476, (112.740608, 46.790356, 90.390144, -2.103817)),
    (2598, (111.515045, 42.705757, 89.662132, -2.105509)),
    (2680, 1107),
    (2726, (110.471861, 39.6013, 89.044291, -2.105509)),
    (2842, (109.012399, 34.2169, 88.179903, -2.105509)),
    (2882, True),
    (2922, 2115),
    (2967, (107.601459, 33.9312, 87.344253, -2.105509)),
    (3001, (107.601459, 33.9312, 87.344253, -2.105509)),
)


class Wire(LoopbackWire):
    async def replay(self, rows):
        role, peer = self.role, self.peer
        start = self.ms
        last = role.actor.body.position
        for elapsed, value in rows:
            self.ms = start + elapsed
            if type(value) is tuple:
                xyz = value[:3]
                await self.pose(xyz, value[3])
                self.assertLess(math.dist(xyz, role.actor.body.position), .001, elapsed)
                last = xyz
            elif type(value) is bool:
                await peer.call('jump_change_land_state', int(value))
                await self.barrier()
            else:
                await peer.call(actions.JUMP, value, list(last), last[1])
                await self.barrier()
            async with role.lock:
                self.assertFalse(await role.air.tick(role, self.now()), elapsed)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertNotIn('action_rejected', (self.root / 'logs/protocol.jsonl').read_text())

    async def test_both_schools_fall_and_all_seven_action_transitions(self):
        self.clock()
        for index, school, routes in ((0, 4, ((7, SHORT), (7, JINLING), (17, RESTART))),
                                      (1, 3, ((17, STAIRS),))):
            self.peer, self.role = await self.new_peer(index, school=school)
            await self.pause_ticks(self.role)
            for scene, frames in routes:
                if scene != self.role.actor.body.spaceno:
                    await self.arrive(self.peer, self.role, scene)
                await self.move_to(self.role, frames[0][1][:3])
                self.ms += 5000
                await self.replay(frames)
                self.assertFalse(await self.role.air.tick(self.role, self.now() + 5))
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_world_wall_segment_blocks_geometry_not_player_walk(self):
        self.peer, self.role = await self.new_peer(0, school=3)
        await self.arrive(self.peer, self.role, 17)
        await self.pause_ticks(self.role)
        self.clock()
        wall = airwalls.initial(17)[0]
        x, y, z = wall['barrier_position']
        old, new = (x, y+1, z-1), (x, y+1, z+1)
        self.assertTrue(airwalls.blocked_segment(self.world, 17, self.role.space_id, old, new))
        await self.move_to(self.role, old)
        self.ms += 500
        await self.pose(new)
        self.assertLess(math.dist(self.role.actor.body.position, new), .001)
        await self.move_to(self.role, old)
        self.ms += 500
        # First echo of pre-relocation `new` is discarded; confirming `old` then crossing commits.
        await self.pose(old)
        await self.pose(new)
        self.assertLess(math.dist(self.role.actor.body.position, new), .001)
        self.clean()

    async def test_cutscene_pose_is_ignored_then_ground_move_commits(self):
        self.peer, self.role = await self.new_peer(0, school=3)
        origin = (400., 60., 400.)
        await self.arrive(self.peer, self.role, 74, origin)
        await self.pause_ticks(self.role)
        self.clock()
        await self.move_to(self.role, origin)
        await self.peer.drain(0.05)
        await self.peer.drain(0.05)
        self.peer.transforms.clear()
        role = self.role
        async with role.lock:
            cb = b'cutscene-test'
            role.story_movie = SimpleNamespace(number=15259, client_id=cb, epoch=role.view.epoch)
            role.air.play(role, 15259, cb, self.now())
        far = (origin[0]+4., origin[1], origin[2])
        self.ms += 100
        await self.pose(far)
        self.assertEqual(role.actor.body.position, origin)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        async with role.lock:
            self.assertTrue(role.air.stop_playback(role, 15259, cb, self.now()))
        await self.pose(far)
        self.assertLess(math.dist(role.actor.body.position, far), .001)
        self.assertFalse(self.peer.transforms)
        self.clean()

    async def test_harbor_complete_target_dash_positions_commit(self):
        origin = (298.216339, -216.04071, 579.891785)
        yaw = 2.637932
        target = await self.harbor_cast(420, 6, origin, yaw)
        dest = target.body.position
        self.assertAlmostEqual(math.dist(origin[::2], dest[::2]), 8.869115, delta=.001)
        await self.peer.drain(0.05)
        self.peer.transforms.clear()
        for dt, point in ((718, dest), (758, dest), (2843, origin), (2881, origin), (2900, dest)):
            self.ms = 500 + dt
            await self.pose(point, yaw)
            self.assertLess(math.dist(self.role.actor.body.position, point), .001, dt)
        self.clean()

    async def test_harbor_backstep_positions_commit(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.clock()
        start = (155.719116, -220.264526, 402.908264)
        first = (155.604919, -220.264526, 402.734192)
        yaw = .58061153
        async with self.role.lock:
            target = inst.flow._station(self.world, inst, 80)
            target.body.position = (156.2061, -220.2645, 405.1143)
            await self.world.transform_locked(self.role, start, yaw, source='integration')
            await self.world.flush_owner(self.role)
        await self.peer.drain(0.05)
        self.peer.transforms.clear()
        self.ms = 500
        await self.pose(start, yaw)
        await self.cast(self.peer, self.role, 407, target.entity.wire_id)
        for dt, dist in ((559, 0.), (633, 6.537102), (714, 7.521803), (754, 7.521803), (800, 0.)):
            self.ms = 500 + dt
            pos = first[0]-math.sin(yaw)*dist, first[1], first[2]-math.cos(yaw)*dist
            await self.pose(pos, yaw)
            self.assertLess(math.dist(pos, self.role.actor.body.position), .001)
        self.assertFalse(self.peer.transforms)
        self.clean()

    async def test_camp_skill_chain_and_local_move_positions_commit(self):
        self.peer, self.role = await self.new_peer(0, school=6)
        await self.arrive(self.peer, self.role, 74)
        await self.pause_ticks(self.role)
        self.clock()
        origin = (361.014465, 67.677528, 397.913727)
        yaw = -1.557422
        await self.move_to(self.role, origin)
        await self.peer.drain(0.05)
        self.peer.transforms.clear()
        self.ms = 500
        await self.pose(origin, yaw)
        await self.local()
        self.assertTrue(self.role.travel.local_moving)
        self.ms += 4188
        await self.cast(self.peer, self.role, 607)
        await self.keyword_call(self.peer, 'combat_skill_start_cd', skill_id=[607])
        self.ms += 237
        await self.peer.call('jump_change_land_state', 0)
        self.ms += 40
        await self.peer.call('jump_change_land_state', 1)
        await self.barrier()

        async def end(no):
            await self.peer.call('rpc_combat_skill_end', [no, 0, self.role.combat.last_tid+1])
            await self.barrier()

        self.ms = 6700
        await end(607)
        for no, at in ((601, 6710), (602, 7110), (603, 7750),
                       (601, 8680), (602, 10080), (603, 10690),
                       (601, 11490), (602, 11890), (603, 12500),
                       (601, 13490), (602, 13890), (603, 14530)):
            self.ms = at
            await self.cast(self.peer, self.role, no)
            if no == 603:
                await self.keyword_call(self.peer, 'combat_skill_start_cd', skill_id=[self.role.combat.cast.main])
                await self.barrier()
        self.ms = 16887
        await end(603)

        def point(dist, dy):
            return origin[0]+math.sin(yaw)*dist, origin[1]+dy, origin[2]+math.cos(yaw)*dist

        dest = point(6.825226, 1.355)
        await self.local(dest)
        self.assertFalse(self.role.travel.local_moving)
        for dt, dist, dy in (
                (0, 6.825226, 1.355), (37, 6.825226, 1.355), (112, 7.025195, 1.3904),
                (234, 7.625103, 1.5193), (356, 8.22501, 1.6481), (474, 8.824917, 1.7805),
                (592, 9.424824, 1.9094), (710, 10.024731, 2.0384), (831, 10.624638, 2.1692),
                (952, 11.224546, 2.3335), (1071, 11.824452, 2.5109), (1193, 12.23483, 2.6448),
                (1311, 12.567718, 2.7535), (1431, 12.919907, 2.8699), (1552, 13.28986, 2.9896),
                (1675, 13.676138, 3.1294), (1794, 14.077396, 3.259), (1913, 14.492391, 3.3835),
                (2031, 14.919974, 3.5214), (2152, 15.359155, 3.6482)):
            self.ms = 16895 + dt
            dest = point(dist, dy)
            await self.pose(dest, yaw)
            self.assertLess(math.dist(self.role.actor.body.position, dest), .001, dt)
        self.ms += 22369
        dest = point(100.0, 0.0)
        await self.pose(dest, yaw)
        self.assertLess(math.dist(self.role.actor.body.position, dest), .001)
        self.assertFalse(self.peer.transforms)
        self.clean()
