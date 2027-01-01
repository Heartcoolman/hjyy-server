"""TW 63.1.1.79 server-only draft. Engine Wave 1 Android timing over local TCP.

Accepted poses and action codes are from main-protocol. For rejected moves
only height and XZ distance survived. Project along the previous step, hold
the final reported height (or takeoff floor where absent). The qfly and
movie probes below use table points, not purportedly captured coordinates.
"""
from dataclasses import replace
import math
from types import ModuleType, SimpleNamespace
import sys
from unittest.mock import Mock, patch

from generated import common_pb2 as pb
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import island_story, movement
from hjyy.services.tw_contracts import sync_event
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop, test_engine_e1_mobility as wave1
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import game_frame


# P1667–1715
CARRIAGE = (
    (0, (-970.341309, -3.683622, 271.48233, 2.636634)),
    (0, 305),
    (40, True),
    (40, False),
    (40, (-970.341309, -3.534342, 271.48233, 2.636634)),
    (142, (-970.341309, -2.301003, 271.48233, 2.636634)),
    (264, (-970.341309, -1.478244, 271.48233, 2.636634)),
    (383, (-970.341309, -1.449743, 271.48233, 2.636634)),
    (505, (-970.341309, -2.051135, 271.48233, 2.636634)),
    (588, 306),
    (626, (-970.341309, -3.121675, 271.48233, 2.636634)),
    (747, (-970.341309, -0.687122, 271.48233, 2.636634)),
    (869, (-970.341309, 1.06609, 271.48233, 2.636634)),
    (990, (-970.341309, 1.575423, 271.48233, 2.636634)),
    (1111, (-970.341309, 1.72912, 271.48233, 2.636634)),
    (1233, 307),
    (1268, (-970.341309, 1.446112, 271.48233, 2.636634)),
    (1352, (-970.412964, 3.441658, 271.581909, 2.636634)),
    (1474, (-970.427307, 5.719476, 271.652924, 2.636634)),
    (1594, (-970.464417, 7.057476, 271.645569, 2.636634)),
    (1717, (-970.455261, 7.676229, 271.5961, 2.636634)),
    (1834, (-970.398132, 7.629791, 271.640717, 2.636634)),
    (1953, (-970.43219, 7.514115, 271.717224, 2.636634)),
    (2070, (-970.499573, 7.501457, 271.678436, 2.636634)),
    (2191, (-970.461914, 6.924629, 271.614075, 2.636634)),
    (2314, (-970.424072, 5.235779, 271.579742, 2.636634)),
    (2355, 1075),
    (2433, (-970.400513, 1.718578, 271.548157, 2.636634)),
    (2553, (-970.377614, -1.2624, 271.517457, 2.636634)),
    (2678, True),
    (2679, (-970.377614, -3.683622, 271.517457, 2.636634)),
    (2723, 2083),
    (2773, (-970.377614, -3.683622, 271.517457, 2.636634)),
)

# P3640–3685
TOWER = (
    (0, (-875.494873, -4.994035, -144.281021, -2.010623)),
    (0, 305),
    (72, False),
    (72, (-875.573425, -4.576864, -144.317993, -2.010623)),
    (192, (-875.582031, -3.14255, -144.322037, -2.010623)),
    (312, (-875.582031, -2.699641, -144.322037, -2.010623)),
    (432, (-875.582031, -2.879517, -144.322037, -2.010623)),
    (515, 306),
    (557, (-875.582031, -3.743614, -144.322037, -2.010623)),
    (677, (-875.582031, -1.251286, -144.322037, -2.010623)),
    (799, (-875.582031, 0.453199, -144.322037, -2.010623)),
    (918, (-875.582031, 0.944835, -144.322037, -2.010623)),
    (1038, (-875.582031, 1.097078, -144.322037, -2.010623)),
    (1162, 307),
    (1206, (-875.582031, 0.80662, -144.322037, -2.010623)),
    (1280, (-875.475708, 2.755256, -144.253265, -2.010623)),
    (1401, (-875.408081, 5.048348, -144.248901, -2.010623)),
    (1522, (-875.410461, 6.410075, -144.209808, -2.010623)),
    (1644, (-875.460938, 7.03462, -144.215317, -2.010623)),
    (1767, (-875.417358, 6.982831, -144.277542, -2.010623)),
    (1885, (-875.34137, 6.874905, -144.243103, -2.010623)),
    (2007, (-875.379211, 6.8052, -144.174362, -2.010623)),
    (2124, (-875.44397, 6.196838, -144.211853, -2.010623)),
    (2243, (-875.479431, 4.485632, -144.245804, -2.010623)),
    (2283, 1075),
    (2363, (-875.512573, 0.908394, -144.267258, -2.010623)),
    (2484, (-875.54587, -2.2344, -144.288813, -2.010623)),
    (2603, True),
    (2603, (-875.589528, -4.994, -144.317073, -2.010623)),
    (2684, 2083),
    (2724, (-875.589528, -4.994, -144.317073, -2.010623)),
    (2764, (-875.589528, -4.994, -144.317073, -2.010623)),
)

# P8300–8365
STAIRS = (
    (0, (112.653809, 33.931171, 63.985073, -1.777512)),
    (0, 305),
    (46, True),
    (46, (112.653809, 33.931168, 63.985073, -1.777512)),
    (46, (112.653809, 34.001064, 63.985073, -1.777512)),
    (71, False),
    (151, (112.653809, 35.354076, 63.985073, -1.777512)),
    (272, (112.653809, 36.151894, 63.985073, -1.777512)),
    (392, (112.653809, 36.162888, 63.985073, -1.777512)),
    (513, 306),
    (552, (112.653809, 35.159706, 63.985073, -1.777512)),
    (632, (112.653809, 36.423264, 63.985073, -1.777512)),
    (752, (112.653809, 38.807434, 63.985073, -1.777512)),
    (870, (112.653809, 39.545082, 63.985073, -1.777512)),
    (992, (112.653809, 39.778454, 63.985073, -1.777512)),
    (1112, (112.653809, 39.694458, 63.985073, -1.777512)),
    (1153, 307),
    (1232, (112.825974, 40.546036, 63.967796, -1.382279)),
    (1351, (112.776688, 43.026596, 63.921158, -1.434874)),
    (1474, (112.594597, 44.468285, 63.982197, -1.45115)),
    (1593, (112.24839, 44.715088, 64.029945, -1.457125)),
    (1714, (111.94899, 44.799267, 64.083588, -1.442196)),
    (1835, (111.680649, 44.737453, 64.092484, -1.448841)),
    (1954, (111.413719, 44.419662, 64.068924, -1.452583)),
    (2075, (111.091751, 43.86055, 64.052467, -1.456219)),
    (2196, (110.65976, 43.039597, 64.117882, -1.458223)),
    (2317, (110.017128, 41.504704, 64.213493, -1.450801)),
    (2437, (109.138428, 38.892265, 64.334137, -1.452961)),
    (2556, 1107),
    (2599, (108.113656, 35.0353, 64.474836, -1.452961)),
    (2600, True),
    (2678, 2115),
    (2723, (107.347567, 33.9312, 64.580019, -1.452961)),
    (2723, (107.347567, 33.9312, 64.580019, -1.452961)),
    (2876, 0),
    (2917, (107.347567, 33.9312, 64.580019, -1.452961)),
)

# P8617–8679
SLOPE = (
    (0, (89.765221, 34.218674, 72.183411, -1.274252)),
    (0, 305),
    (45, False),
    (45, (89.765594, 34.422474, 72.187622, -1.274252)),
    (141, (89.765594, 35.642723, 72.187622, -1.274252)),
    (259, (89.765594, 36.427692, 72.187622, -1.274252)),
    (380, (89.765594, 36.456154, 72.187622, -1.274252)),
    (503, 306),
    (543, (89.765594, 35.585957, 72.187622, -1.274252)),
    (620, (89.765594, 36.932552, 72.187622, -1.274252)),
    (739, (89.765594, 39.316727, 72.187622, -1.274252)),
    (860, (89.765594, 40.054371, 72.187622, -1.274252)),
    (981, (89.765594, 40.286312, 72.187622, -1.274252)),
    (1102, (89.765594, 40.200157, 72.187622, -1.274252)),
    (1146, 307),
    (1222, (89.924934, 41.077427, 72.115028, -1.001605)),
    (1341, (89.85643, 43.394772, 72.096176, -1.035011)),
    (1461, (89.5411, 44.73542, 72.325943, -1.044424)),
    (1583, (89.201195, 45.031025, 72.510735, -1.04212)),
    (1700, (88.93837, 45.137043, 72.682121, -1.046234)),
    (1821, (88.695763, 45.123997, 72.803223, -1.067541)),
    (1942, (88.438866, 44.87962, 72.888077, -1.063092)),
    (2062, (88.157677, 44.389683, 72.975899, -1.062866)),
    (2183, (87.795204, 43.657154, 73.179688, -1.062679)),
    (2303, (87.294182, 42.357075, 73.481377, -1.060053)),
    (2424, (86.569336, 39.989967, 73.909233, -1.06018)),
    (2544, (85.694949, 36.4005, 74.425359, -1.06018)),
    (2585, True),
    (2586, 1107),
    (2668, 2115),
    (2708, (85.02279, 35.506, 74.822115, -1.06018)),
    (2708, (85.02279, 35.506, 74.822115, -1.06018)),
    (2866, 0),
    (2913, (85.02279, 35.506, 74.822115, -1.06018)),
)

# P10081–10147
WATER = (
    (0, (306.440491, -224.185333, 585.305847, -0.539069)),
    (0, 305),
    (47, False),
    (47, (306.440491, -224.108917, 585.305847, -0.539069)),
    (152, (306.440491, -222.733994, 585.305847, -0.539069)),
    (269, (306.440491, -221.961624, 585.305847, -0.539069)),
    (390, (306.440491, -221.949661, 585.305847, -0.539069)),
    (510, (306.440491, -222.559235, 585.305847, -0.539069)),
    (592, 306),
    (632, (306.440491, -223.637375, 585.305847, -0.539069)),
    (749, (306.440491, -221.263031, 585.305847, -0.539069)),
    (870, (306.440491, -219.46521, 585.305847, -0.539069)),
    (991, (306.440491, -218.937454, 585.305847, -0.539069)),
    (1112, (306.440491, -218.777451, 585.305847, -0.539069)),
    (1236, 307),
    (1277, (306.440491, -219.05571, 585.305847, -0.539069)),
    (1356, (306.515503, -217.060165, 585.208801, -0.539069)),
    (1478, (306.534027, -214.750702, 585.136536, -0.539069)),
    (1599, (306.56897, -213.420609, 585.148926, -0.539069)),
    (1724, (306.557068, -212.819229, 585.19635, -0.539069)),
    (1841, (306.501465, -212.87471, 585.147217, -0.539069)),
    (1959, (306.542877, -212.984039, 585.074158, -0.539069)),
    (2079, (306.607178, -213.019653, 585.118103, -0.539069)),
    (2199, (306.562653, -213.595032, 585.180115, -0.539069)),
    (2321, (306.524506, -215.365845, 585.211792, -0.539069)),
    (2361, 1075),
    (2441, (306.501495, -218.832062, 585.242798, -0.539069)),
    (2561, (306.477213, -221.9175, 585.275517, -0.539069)),
    (2683, True),
    (2683, (306.477213, -224.185333, 585.275517, -0.539069)),
    (2723, 2083),
    (2764, (306.477213, -224.185333, 585.275517, -0.539069)),
)


class Mobility(Loopback):
    clock = wave1.Mobility.clock
    barrier = wave1.Mobility.barrier
    replay = wave1.Mobility.replay

    async def start(self):
        self.config = replace(self.config, auto_chapter=True, id_format='base64')
        return await super().start()

    async def pose(self, xyz, yaw=0.):
        # Same full, speedless shape as P1706, P9854 and P17428. The
        # contents of sextra were not captured and have no authority.
        info = pb.PositionInfo(pos=pb.Position(x=xyz[0], y=xyz[1], z=xyz[2]),
                               dir=pb.Direction(yaw=yaw), stamp=self.ms, sextra=b'')
        msg = pb.ForwardPosInfo(entityid=self.peer.raw.entity.id, pos=info)
        await self.peer.raw.send(game_frame(7, msg))
        await self.barrier()

    async def harbor(self):
        self.peer, self.role = await self.new_peer(0, level=129, school=4)
        await self.peer.call('team_create', 5)
        await self.peer.call('apply_enter_space', 2040, b'', {})
        await self.peer.wait_for(lambda: self.peer.teleports, desc='harbor')
        await self.peer.confirm_arrival()
        await self.stop_loop()
        self.clock()
        return self.mgr.instance_for_player(self.role)

    async def trace(self, rows):
        await self.move_to(self.role, rows[0][1][:3])
        self.ms += 2000
        await self.replay(rows)
        self.ms += 5000
        self.assertFalse(await self.role.air.tick(self.role, self.now()))
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertLess(math.dist(self.role.actor.body.position, rows[-1][1][:3]), .001)

    async def test_jinling_and_wudang_steered_third_stage(self):
        self.peer, self.role = await self.new_peer(0, school=4)
        await self.arrive(self.peer, self.role, 7)
        start = CARRIAGE[0][1]
        await self.move_to(self.role, start[:3])
        item = 206043  # TW stuff_items -> horse_change, same ride as Wave 1.
        key = await self.grant(self.role, item)
        result = await self.rpc(self.peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
        self.assertEqual(result[1], 0)
        await self.peer.call('rpc_dress_mount_by_No', self.tw.get('stuff_items', item)['horse_change'], 1)
        await self.peer.call('rpc_mount_ride')
        await self.peer.wait_for(lambda: self.peer.props['mount']['is_riding'])
        self.clock()
        await self.pose(start[:3], start[3])
        await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        await self.peer.call('rpc_jump_state_change', CARRIAGE[1][1], list(start[:3]), start[1])
        await self.barrier()
        self.assertFalse(self.peer.props['mount']['is_riding'])
        await self.peer.call('rpc_mount_down', b'')  # P1669 after the automatic dismount
        await self.replay(CARRIAGE[2:])
        self.ms = 4603
        end = CARRIAGE[-1][1][:3]
        await self.peer.call('rpc_jump_state_change', 0, list(end), end[1])
        await self.keyword_call(self.peer, 'stop_local_move', pos=list(end), b=True)
        await self.barrier()
        self.ms = 6410  # P1728
        self.assertFalse(await self.role.air.tick(self.role, self.now()))
        self.assertLess(math.dist(self.role.actor.body.position, end), .001)
        await self.trace(TOWER)
        await self.arrive(self.peer, self.role, 17)
        await self.trace(STAIRS)
        await self.trace(SLOPE)

    async def test_harbor_downhill_navigation_and_water_jump(self):
        inst = await self.harbor()
        point = inst.flow.navipoints[75]
        # P9806–9854. The downward direction reverses the stored edge.
        origin = (316.353455, -201.61618, 569.140625)
        target = point['position']
        await self.move_to(self.role, origin)
        await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        data = dict(graph=self.tw.get('model', 1003)['navigation_fly_graph'],
                    flag=point['qinggong_choice'], anim_name='qfly', dest=list(target))
        await self.keyword_call(self.peer, 'call_other_clients', rpc_name='client_sync',
                                args=[], kwargs=dict(event=sync_event('JumpDes'), data=[data]))
        await self.peer.call('jump_change_land_state', 0)
        await self.barrier()
        for self.ms in (2755, 5400):
            await self.pose(tuple((a + b) / 2 for a, b in zip(origin, target))
                            if self.ms == 2755 else target)
            self.assertEqual(self.role.actor.body.position, origin)
        self.ms = 5511
        await self.keyword_call(self.peer, 'stop_local_move', pos=list(target), b=True)
        await self.peer.call('jump_change_land_state', 1)
        await self.barrier()
        self.assertEqual(self.role.actor.body.position, target)
        self.ms = 5744
        await self.pose(target)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        # No water flag changed during P10081–10164. The actual contact
        # and LAND messages follow the same sequence as the Jinling jumps.
        await self.trace(WATER)

    async def escape_movie(self):
        inst = await self.harbor()
        flow = inst.flow
        origin = (156.031357, -220.264526, 396.680908)
        far = flow.navipoints[75]['position']
        await self.move_to(self.role, origin)
        row = flow.events[22]
        flow._emit_event(row['serial_id'], row)
        await flow.flush(self.world, inst, self.mgr)
        token = flow.emitted_events[-1][1]['id']
        info = dict(cutscene_no=row['anim_id'], cutscene_id=token)
        await self.keyword_call(self.peer, 'rpc_start_cutscene', **info, skill_id_interrupted=0)
        await self.barrier()
        travel = self.role.travel
        budget = travel.updated, travel.remaining
        for self.ms in (25090, 25168, 25208, 25248, 25408, 25447, 25608, 25650, 25691, 25731,
                        25890, 25931, 26098, 26173, 26214, 26253, 26414, 26454, 26616, 26657,
                        26697, 26737):
            await self.pose(far)
        self.ms = 26916
        await self.keyword_call(self.peer, 'rpc_stop_cutscene', **info, skip=0, save=1)
        await self.barrier()
        self.assertIsNone(self.role.air.playback)
        self.ms = 26948
        return flow, origin, info, budget

    async def test_escape_movie_and_one_late_pose_cannot_relocate(self):
        flow, origin, info, budget = await self.escape_movie()
        travel = self.role.travel
        # P17428 recorded the sender shape and delay, not coordinates.
        # Probe a bounded unknown sample beyond ordinary movement credit.
        point = flow.navipoints[74]['position']
        self.assertLess(travel.limits.burst, math.dist(origin, point))
        self.assertLess(math.dist(origin, point), travel.limits.max_speed * movement.DELIVERY_TIMEOUT)
        await self.pose(point)
        self.assertEqual(self.role.actor.body.position, origin)
        self.assertEqual(budget, (travel.updated, travel.remaining))
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        # Duplicate STOP cannot arm another grace. An identical second
        # probe must hit the ordinary distance guard.
        await self.keyword_call(self.peer, 'rpc_stop_cutscene', **info, skip=0, save=1)
        self.ms += 1
        await self.pose(point)
        self.assertEqual(self.server.counters['position_corrections'], 1)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertEqual(self.role.actor.body.position, origin)

    async def test_remote_navigation_point_after_movie_requires_correction(self):
        flow, origin, _, budget = await self.escape_movie()
        travel = self.role.travel
        far = flow.navipoints[75]['position']
        self.assertGreater(math.dist(origin, far), travel.limits.max_speed * movement.DELIVERY_TIMEOUT)
        await self.pose(far)
        self.assertEqual(self.role.actor.body.position, origin)
        self.assertEqual(budget, (travel.updated, travel.remaining))
        self.assertEqual(self.server.counters['position_corrections'], 1)
        self.assertEqual(self.server.counters['rejected_moves'], 1)

    async def test_tutorial_drop_is_an_owner_notice_only(self):
        self.peer, self.role = await self.new_peer(0, school=island_story.SCHOOL, level=1)
        self.ms = 0
        await self.stop_loop()
        name = 'rpc_xinshou_drop_die'
        self.assertEqual(self.routes.by_name[name].wire_signatures, ((0, ()),))
        await self.move_to(self.role, (396.78, 62.087, 377.576))  # pure P1320

        def state():
            return self.role.actor.pose, self.role.actor.properties.snapshot(View.STORE)

        before = state()
        await self.peer.call(name)
        await self.barrier()
        self.assertEqual(before, state())
        self.assertFalse(self.role.combat.dead)
        self.assertFalse(self.peer.seen(name))
        log = (self.root / 'logs/protocol.jsonl').read_text()
        self.assertIn('"event":"action_notice","rpc_name":"' + name + '"', log)
        self.assertNotIn(name, (self.root / 'logs/unknown_rpc.jsonl').read_text())

    async def test_v4_upgrade_and_relogin_send_one_profile_request_per_callback(self):
        # Simulate only the client helper boundary. Both login patches and
        # every callback_id exchange below use the actual local TCP protocol.
        peer, role = await self.new_peer(0, school=4)
        pid, host = peer.raw.entity.id, self.config.server_id
        net = Mock()
        original = Mock(side_effect=AssertionError('unexpected HTTP fallback'))

        class Service:
            _hjyy_player_lookup_v4 = _hjyy_team_lookup_v3 = True
            _hjyy_guild_lookup_v4 = _hjyy_member_lookup_v4 = True
            query_player_info = query_players_info = query_players_info_hostnum_pid = original
            query_players_fields_info = original

            def get_net_helper(self):
                return net

        config, misc = ModuleType('config'), ModuleType('hexm.client.service.misc')
        config.client = SimpleNamespace(HTTP_REDIS=True)
        misc.misc_service = SimpleNamespace(
            MiscService=Service, IdManager=SimpleNamespace(is_valid_id=lambda p: p == pid),
            hefu_map_consts=SimpleNamespace(hefu_dest=lambda h: h))
        service = Service()
        reply = 'rpc_helper_from_server'
        coop.IDX_MAP[calculate_rpc_index(reply)] = reply
        for login in range(2):
            if login:
                peer, role = await self.reconnect(peer, role)
            item, = peer.raw.hotfixes
            self.assertEqual(item['version'], 7)
            with patch.dict(sys.modules, {'config': config, misc.__name__: misc}):
                exec(item['content'], {})
            if login:
                self.assertIs(Service.query_player_info, installed)
            installed = Service.query_player_info
            callbacks = [Mock() for _ in range(4)]
            service.query_player_info(pid, callbacks[0], None, 'float_menu')
            service.query_players_info([pid], callbacks[1], host, system='chat')
            service.query_players_fields_info([pid], ['base'], callbacks[2])
            service.query_players_info_hostnum_pid({host: [pid]}, callback=callbacks[3])
            self.assertEqual(net.call_server.call_count, 4)
            for index, call in enumerate(net.call_server.call_args_list, 1):
                request, = call.args
                params = dict(call.kwargs)
                callback = params.pop('callback')
                self.assertIsNot(callback, callbacks[index-1])
                await self.keyword_call(peer, request, callback_id=index, **params)
                cid, records = await peer.wait_rpc(reply)
                self.assertEqual(cid, index)
                self.assertEqual(set(records), {pid.decode()})
                self.assertNotIn('silver', records[pid.decode()]['base'])
                callback(records)
                callback({})
                callbacks[index-1].assert_called_once_with(records)
            self.assertEqual([cb.call_count for cb in callbacks], [1] * 4)
            self.assertFalse(peer.seen(reply))
            net.reset_mock()
