"""TW 63.1.1.79 server-only draft. Loopback, disposable SQLite, no client files.

The replay rows below use 2026-12-28 phone *accepted* XYZ/yaw and elapsed
server milliseconds only. The old logger omitted rejected XYZ. True/False
are change_on_land, integers are StateJump codes. No client time is trusted.
"""
from dataclasses import replace
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.gateway import session as gateway_session
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import actions, mounts, qinggong
from hjyy.services.movement import Motion
from hjyy.services.tw_contracts import sync_event
from tests.integration import test_dungeon_coop as coop, test_wave1c_story as story
from tests.integration.lv129_support import Loopback


# P21220–21299
JINLING = (
    (0, (-1196.550293, -5.7752695, -42.2315636, 0.0274836)),
    (240, 401),
    (454, False),
    (454, (-1196.5441895, -5.5894637, -41.7419624, 0.0562882)),
    (454, (-1196.501709, -3.1803384, -40.2645111, 0.0974106)),
    (454, (-1196.2702637, -1.0530658, -38.8759232, 0.1498742)),
    (583, (-1195.7727051, 1.1615119, -36.823246, 0.2628191)),
    (701, (-1195.4709473, 1.0001916, -35.8201637, 0.2968881)),
    (770, 402),
    (983, (-1195.338623, 0.0235427, -35.4857712, 0.3128427)),
    (983, (-1195.0008545, -0.5834732, -35.1268196, 0.3249403)),
    (1050, (-1194.7440186, -0.8339253, -34.5135612, 0.3340989)),
    (1192, (-1194.246582, 5.6806197, -32.6936646, 0.3423418)),
    (1302, (-1193.8596191, 8.514863, -30.7331886, 0.3559836)),
    (1410, (-1192.9997559, 9.6328592, -29.048769, 0.3733409)),
    (1533, (-1192.6712646, 9.9646235, -28.0963421, 0.3958234)),
    (1648, (-1192.2689209, 9.8696814, -27.1772232, 0.4241428)),
    (1714, 403),
    (1911, (-1192.2265625, 10.269207, -27.0339222, 0.4433997)),
    (1911, (-1192.0871582, 11.0483236, -26.682703, 0.4788078)),
    (2020, (-1191.5544434, 11.8302479, -25.6962852, 0.5359704)),
    (2121, (-1190.6220703, 12.6047945, -24.2723103, 0.6250765)),
    (2232, (-1189.2258301, 13.3816595, -22.6032982, 0.7414573)),
    (2343, (-1187.3568115, 14.1650171, -20.9549847, 0.9151213)),
    (2478, (-1185.0452881, 14.9368525, -19.6035976, 1.1134255)),
    (2589, (-1182.4747314, 15.715168, -18.7822533, 1.3395464)),
    (2739, (-1179.0306396, 16.5216103, -17.6733742, 1.1343356)),
    (2821, (-1174.6403809, 17.3547955, -14.1439686, 0.7856996)),
    (2935, (-1171.5690918, 18.0861588, -9.5980768, 0.4938136)),
    (3074, (-1170.2841797, 18.5761166, -6.0106192, 0.2447117)),
    (3187, (-1169.8155518, 18.9040451, -3.1080272, 0.037061)),
    (3304, (-1169.9068604, 19.1557026, -0.3614225, -0.1391416)),
    (3370, 404),
    (3592, (-1170.6136475, 18.9168339, 0.3087161, -0.3988145)),
    (3593, (-1172.2272949, 19.0183048, 0.322822, -0.6208291)),
    (3663, (-1174.3485107, 19.3042946, 2.5648997, -0.7705193)),
    (3782, (-1176.8139648, 19.9854889, 4.6778159, -0.8712511)),
    (3902, (-1179.4801025, 19.8706398, 6.7321563, -0.9355971)),
    (3925, True),
    (4018, 2180),
    (4245, (-1182.0026855, 20.5702477, 8.6174393, -0.9105927)),
    (4245, 0),
    (4339, (-1183.1381836, 21.0881081, 9.6718321, -0.6347096)),
    (4580, (-1182.7462158, 20.9855995, 9.4631195, -0.5763802)),
    (4811, (-1183.3859863, 21.4630451, 10.4352179, -0.5911139)),
    (5043, (-1184.050293, 21.9542484, 11.4353313, -0.5832565)),
    (5554, (-1184.6964111, 22.4473362, 12.4392815, -0.5600321)),
    (5554, (-1185.2587891, 22.5855198, 12.7206335, -0.4289856)),
    (5764, (-1185.7473145, 22.5855198, 12.7206326, -0.4503064)),
)

# Q2770–2817
ROOF = (
    (0, (316.6043701, -201.8351135, 569.5067139, -0.0464584)),
    (490, 401),
    (673, (316.0157776, -200.742981, 570.2042847, -0.7634422)),
    (673, False),
    (673, (315.4583435, -199.8411407, 570.7602539, -0.7020508)),
    (673, (314.5391235, -197.2095337, 571.9596558, -0.6032593)),
    (942, (312.1930542, -194.2060547, 575.7197266, -0.8722327)),
    (1020, 1169),
    (1243, (311.210907, -195.3704529, 576.2270508, -1.1859915)),
    (1243, (309.5865479, -196.9220886, 576.5175781, -1.4850175)),
    (1287, (307.9255981, -198.6251526, 576.4208374, -1.6914191)),
    (1402, (306.312561, -200.4541321, 576.0651245, -1.8312966)),
    (1532, (304.7335815, -202.4425201, 575.5252075, -1.9266429)),
    (1642, (303.1950378, -204.5679016, 574.8880615, -1.9826853)),
    (1778, (301.723877, -206.8274689, 574.1199951, -2.0940371)),
    (1882, (300.3672485, -209.2184753, 573.1743164, -2.2193098)),
    (2001, (299.1030273, -211.7443695, 572.1116333, -2.2887886)),
    (2119, (297.8848267, -214.4063416, 570.9987183, -2.3194637)),
    (2191, True),
    (2237, (296.6856384, -216.0105591, 569.8623047, -2.3330383)),
    (2283, 2177),
    (2499, (295.4942017, -216.0407104, 568.7175293, -2.3375494)),
    (2499, (295.4942017, -216.0407104, 568.7175293, -2.3385825)),
)

# Q2910–3013
SLOPE = (
    (0, (315.4076538, -200.2310638, 570.6459351, 0.0922936)),
    (71, 4352),
    (297, 5120),
    (482, (315.5552368, -199.767395, 571.4849854, 0.1921959)),
    (482, False),
    (482, 6144),
    (667, (315.7340698, -199.4674377, 572.1863403, 0.265214)),
    (667, (315.9827271, -199.1495819, 572.989624, 0.3189836)),
    (667, 0),
    (849, (316.1639099, -199.5547791, 573.4794922, 0.3829703)),
    (849, (316.5215759, -200.7309113, 574.5806885, 0.147381)),
    (1024, (316.3471069, -202.4682617, 575.7262573, -0.2548738)),
    (1264, (316.0357361, -204.7610779, 576.885376, -0.2415369)),
    (1472, True),
    (1472, (315.0647278, -206.6351318, 577.7821045, -0.385431)),
    (1717, False),
    (1717, True),
    (1717, False),
    (1718, (314.390686, -206.8504639, 578.3067627, -1.1379936)),
    (1952, (313.2679138, -207.4565277, 578.6394653, -1.3450147)),
    (2172, (312.0955811, -208.6269684, 578.8389893, -1.4366162)),
    (2308, True),
    (2353, False),
    (2410, (310.9333801, -209.7088776, 578.9341431, -1.530013)),
    (2638, (309.7366943, -210.1267242, 578.9405518, -1.5973529)),
    (2796, True),
    (2836, 4352),
    (3083, (308.6747742, -210.9364929, 578.8618774, -1.6643618)),
    (3084, 5120),
    (3279, False),
    (3279, (307.8492432, -211.0781097, 578.7746582, -1.6875455)),
    (3279, 6144),
    (3464, (306.9866638, -211.368042, 578.6651611, -1.7028098)),
    (3464, 0),
    (3648, (306.1908264, -212.7693787, 578.5509644, -1.721079)),
    (3649, True),
    (3743, False),
    (3781, (305.8063354, -212.862793, 578.5445557, -1.4571886)),
    (4008, (304.7211914, -213.8926392, 579.0485229, -1.044577)),
    (4475, True),
)

class Mobility(Loopback):
    checkpoint = story.Story.checkpoint

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    def clock(self):
        self.ms = 0
        base = time.monotonic() + 60
        clock = SimpleNamespace(monotonic=lambda: base + self.ms / 1000, time=time.time)
        for module in (gateway_session, actions, player_avatar, qinggong, mounts):
            self.enterContext(patch.object(module, 'time', clock))
        # The dispatcher keeps a separate copy of each reloadable handler.
        handler = self.routes.by_name['rpc_start_cutscene'].handler
        self.enterContext(patch.dict(handler.__globals__, time=clock))
        self.now = clock.monotonic

    async def barrier(self):
        await self.peer.call('time_sync', self.ms)
        await self.peer.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == self.ms)

    async def pose(self, xyz, yaw=0.):
        await self.peer.raw.send(self.peer.raw.movement(*xyz, yaw=yaw, speed=0))
        await self.barrier()

    async def harbor(self):
        self.peer, self.role = await self.new_peer(0, level=129, school=4)
        await self.peer.call('team_create', 5)
        await self.peer.call('apply_enter_space', 2042, b'', {'call_from_client': True})
        await self.peer.wait_for(lambda: self.peer.teleports, desc='enter harbor')
        await self.peer.confirm_arrival()
        await self.stop_loop()
        self.clock()
        return self.mgr.instance_for_player(self.role)

    async def replay(self, rows, *, mounted=False):
        role, peer = self.role, self.peer
        start = self.ms
        for elapsed, value in rows:
            self.ms = start + elapsed
            if type(value) is tuple:
                xyz = value[:3]
                await self.pose(xyz, value[3])
                self.assertLess(math.dist(xyz, role.actor.body.position), .001, elapsed)
            elif type(value) is bool:
                await peer.call('jump_change_land_state', int(value))
                await self.barrier()
            else:
                await peer.call('rpc_jump_state_change', value, list(xyz), xyz[1])
                if mounted and value == 401:  # P20854–56
                    await peer.call('rpc_mount_down', b'')
                await self.barrier()
                if mounted and value == 401:
                    self.assertFalse(peer.props['mount']['is_riding'])
                    self.assertEqual(role.air.jump_state, value)
            async with role.lock:
                self.assertFalse(await role.air.tick(role, self.now()), elapsed)
        self.assertFalse(role.air.active)
        self.assertTrue(role.air.on_land)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertNotIn('action_rejected', (self.root / 'logs/protocol.jsonl').read_text())

    async def test_mounted_jump_to_jinling_platform_then_remount(self):
        self.peer, self.role = await self.new_peer(0, school=4)
        await self.arrive(self.peer, self.role, 7)
        await self.move_to(self.role, JINLING[0][1][:3])
        item = 206043
        key = await self.grant(self.role, item)
        result = await self.rpc(self.peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
        self.assertEqual(result[1], 0)
        no = self.tw.get('stuff_items', item)['horse_change']
        await self.peer.call('rpc_dress_mount_by_No', no, 1)
        await self.peer.call('rpc_mount_ride')
        await self.peer.wait_for(lambda: self.peer.props['mount']['is_riding'])
        coop.IDX_MAP[calculate_rpc_index('sync_by_id')] = 'sync_by_id'
        self.clock()
        await self.replay(JINLING, mounted=True)
        self.assertAlmostEqual(self.role.actor.body.position[1], 22.58552, places=4)
        downs = [a for a in self.peer.seen('sync_by_id') if a[1] == sync_event('RideDown')]
        self.assertEqual(len(downs), 1)
        await self.peer.call('rpc_mount_ride')
        await self.peer.wait_for(lambda: self.peer.props['mount']['is_riding'])
        await self.peer.call('rpc_mount_down', b'')
        await self.barrier()
        await self.restart()
        peer, role = await self.resume(0)
        self.assertFalse(role.air.active)
        self.assertFalse(peer.props['mount']['is_riding'])
        self.assertEqual(peer.props['mounts_data']['dress_mounts'][1], no)

    async def test_roof_descent_and_running_slope(self):
        await self.harbor()
        for rows in (ROOF, SLOPE):
            await self.move_to(self.role, rows[0][1][:3])
            self.ms += 2000
            await self.replay(rows)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        await self.restart()
        _, role = await self.resume(0)
        self.assertNotEqual(role.actor.body.spaceno, 2042)
        self.assertFalse(role.air.active)

    async def test_dungeon_cutscene_is_owner_bound_single_use_and_time_limited(self):
        inst = await self.harbor()
        flow = inst.flow
        origin = (160.416275, -220.264526, 408.989349)  # Q5741
        await self.move_to(self.role, origin)
        row = flow.events[22]
        far = flow.navipoints[75]['position']

        async def notice(info, start):
            method, extra = (('rpc_start_cutscene', dict(skill_id_interrupted=0)) if start
                             else ('rpc_stop_cutscene', dict(skip=0, save=1)))
            await self.keyword_call(self.peer, method, **info, **extra)
            await self.barrier()

        for timeout in (False, True):
            await self.move_to(self.role, origin)
            flow._emit_event(row['serial_id'], row)
            await flow.flush(self.world, inst, self.mgr)
            token = flow.emitted_events[-1][1]['id']
            info = dict(cutscene_no=row['anim_id'], cutscene_id=token)
            wrong = dict(info, cutscene_id=self.peer.raw.entity.id)
            await notice(wrong, True)
            self.assertIsNone(self.role.air.playback)
            await notice(info, True)
            self.assertIs(self.role.air.mode(self.role, self.now()), Motion.CUTSCENE)
            deadline = self.role.air.playback.deadline
            await notice(wrong, False)
            self.ms += 22000
            await notice(info, True)
            self.assertEqual(self.role.air.playback.deadline, deadline)
            for _ in range(3):
                await self.pose(far)
            self.assertLess(math.dist(origin, self.role.actor.body.position), .02)
            self.assertEqual(self.server.counters['position_corrections'], 0)
            if timeout:
                self.ms += max(1, math.ceil(1000 * (deadline - self.now()))) + 20
                await notice(info, True)
            else:
                await notice(info, False)
            await notice(info, True)
            self.assertIsNone(self.role.air.playback)
            self.ms += 170
            await self.pose(far)
            self.assertLess(math.dist(far, self.role.actor.body.position), .001)
            self.assertEqual(self.server.counters['position_corrections'], 0)
            self.assertEqual(self.server.counters['rejected_moves'], 0)
        await self.restart()
        _, role = await self.resume(0)
        self.assertIsNone(role.air.playback)

    async def test_active_wall_and_far_pose_are_accepted_in_flight(self):
        inst = await self.harbor()
        wall = next(w for w in inst.flow.dynamic_airwalls.values() if w['serial_id'] in inst.flow.active_walls)
        self.assertIn(wall['serial_id'], inst.flow.active_walls)
        x, y, z = wall['barrier_position']
        start = (x, y + 1., z - 1.)
        await self.move_to(self.role, start)
        await self.peer.call('rpc_jump_state_change', 401, list(start), y + 1.)
        await self.peer.call('jump_change_land_state', 0)
        self.ms += 500
        mid = (x, y + 1., z + 1.)
        far = inst.flow.navipoints[75]['position']
        await self.pose(mid)
        self.assertLess(math.dist(self.role.actor.body.position, mid), .001)
        await self.pose(far)
        self.assertLess(math.dist(self.role.actor.body.position, far), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        log = (self.root / 'logs/protocol.jsonl').read_text()
        self.assertNotIn('active_airwall', log)

    async def test_local_move_and_free_jump_takeoff_and_stop(self):
        inst = await self.harbor()
        first = inst.flow.navipoints[50]
        await self.move_to(self.role, first['position'])
        await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        await self.barrier()
        self.assertTrue(self.role.travel.local_moving)
        await self.peer.call('rpc_jump_state_change', 401, list(first['position']), 0.)
        await self.barrier()
        self.assertEqual(self.role.air.jump_state, 401)
        self.assertTrue(self.role.air.active)
        await self.peer.call('rpc_jump_state_change', 2177, list(first['position']), 0.)
        await self.barrier()
        self.assertFalse(self.role.air.active)
        for serial in (50, 51, 75):
            point = inst.flow.navipoints[serial]
            start, end = point['position'], point['qinggong_coordinate']
            if math.dist(start, self.role.actor.body.position) > .001:
                start, end = end, start
            self.assertLess(math.dist(start, self.role.actor.body.position), .001)
            await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
            data = dict(graph=self.tw.get('model', 1003)['navigation_fly_graph'],
                        flag=point['qinggong_choice'], anim_name='qfly', dest=list(end))
            await self.keyword_call(self.peer, 'call_other_clients', rpc_name='client_sync',
                                    args=[], kwargs=dict(event=sync_event('JumpDes'), data=[data]))
            await self.peer.call('jump_change_land_state', 0)
            await self.barrier()
            mid = tuple((a + b) / 2 for a, b in zip(start, end))
            await self.pose(mid)
            self.assertLess(math.dist(self.role.actor.body.position, mid), .001)
            await self.pose(end)
            self.assertLess(math.dist(self.role.actor.body.position, end), .001)
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(end), b=True)
            await self.barrier()
            self.assertFalse(self.role.travel.local_moving)
            self.assertLess(math.dist(self.role.actor.body.position, end), .001)
            self.assertIs(self.role.air.mode(self.role, self.now()), Motion.GROUND)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_manual_guide_local_move_and_cold_restart(self):
        self.peer, self.role = await self.checkpoint(6, 50606, 1)
        dest = tuple(self.tw.get('tasks', 50606)['target_position'])
        start = tuple(self.role.actor.body.position)
        self.clock()
        await self.peer.call('guide_start', 12)
        for step in (17, 18):
            await self.peer.call('guide_process_step', 12, step, 1)
            await self.peer.call('guide_process_step', 12, step, 0)
        await self.peer.call('guide_process_step', 12, 19, 1)
        await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        await self.pose(start)
        self.assertTrue(self.role.travel.local_moving)
        mid = tuple((a + b) / 2 for a, b in zip(start, dest))
        await self.pose(mid)
        self.assertLess(math.dist(self.role.actor.body.position, mid), .001)
        await self.pose(dest)
        self.assertLess(math.dist(self.role.actor.body.position, dest), .001)
        await self.keyword_call(self.peer, 'stop_local_move', pos=list(dest), b=True)
        await self.peer.call('jump_change_land_state', 1)
        await self.barrier()
        self.assertTrue(self.role.air.on_land)
        self.assertFalse(self.role.travel.local_moving)
        await self.restart()
        _, role = await self.resume(0)
        self.assertFalse(role.air.active)
        self.assertTrue(role.air.on_land)
        self.assertLess(math.dist(role.actor.body.position, dest), .001)


class MountedCheckpoint(Loopback):
    async def start(self):
        # A forbidden home could mask a stale ride during logout or login.
        self.config = replace(self.config, spaceno=2001)
        return await super().start()

    async def test_restart_after_401_before_down_keeps_charge_and_selection(self):
        peer, role = await self.new_peer(0, school=4)
        self.assertFalse(self.tw.get('scene_info', role.actor.body.spaceno).get('fb_riding'))
        original = peer.props['attr']['SPD_RIDE_FAST']
        item = 206043
        no = self.tw.get('stuff_items', item)['horse_change']
        key = await self.grant(role, item)
        result = await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
        self.assertEqual(result[1], 0)
        await peer.call('rpc_dress_mount_by_No', no, 1)
        await peer.call('rpc_mount_ride')
        await peer.wait_for(lambda: peer.props['mount']['is_riding'])
        position = role.actor.body.position
        prior = peer.props['jump']['JP']
        await self.rpc(peer, 'rpc_jump_state_change', 401, list(position), position[1],
                       back='rpc_client_jump_on_syn_info')
        self.assertTrue(role.air.active)
        charged = peer.props['jump']['JP']
        self.assertLess(charged, prior)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertFalse(role.air.active)
        self.assertFalse(peer.props['mount']['is_riding'])
        self.assertEqual(peer.props['mounts_data']['dress_mounts'][1], no)
        self.assertEqual(peer.props['attr']['SPD_RIDE_FAST'], original)
        self.assertEqual(peer.props['jump']['JP'], charged)
