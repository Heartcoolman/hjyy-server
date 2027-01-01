"""TW 63.1.1.79 server-only draft. Real loopback TCP and temporary SQLite."""
import json
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.gateway import session as gateway_session
from hjyy.protocol.entity_id import new_id
from hjyy.services import actions, coach, qinggong, runtime, story_navigation, xianyu_roof
from tests.e2e.world_case import WorldCase
from tests.integration import test_engine_e2_combat as combat
from tests.integration.lv129_support import Loopback


# Offline Android jl, protocol.jsonl:1059–1124. Seconds from the last accepted
# ground pose, horizontal distance and signed Y delta. Rejected packets lost
# their XZ, so reconstruct them along the takeoff → destination ray.
JL = (
    (0.239326, 4.554335, 12.6734),
    (0.476740, 7.918971, 20.7744),
    (0.715789, 11.931536, 29.9743),
    (0.915967, 16.190825, 43.5331),
    (1.155398, 19.744640, 52.6020),
    (1.391745, 23.280027, 59.4935),
    (1.629138, 27.029833, 72.0934),
    (1.867454, 30.916209, 83.2749),
    (2.112053, 34.843987, 92.6664),
    (2.346351, 37.820158, 99.3257),
    (2.581823, 40.280947, 104.2613),
    (2.819273, 42.713102, 107.8893),
    (3.057375, 45.372589, 109.4968),
    (3.295432, 47.672285, 109.3264),
    (3.536201, 48.046851, 109.2800),
    (3.575561, 48.046851, 109.2800),
    (5.622909, 48.046851, 109.2637),
)
# jl2:1402–1439. Actual ground samples after the coach STOP, in milliseconds.
JL2 = (
    (18, -1196.679688, -3.632200, -221.149292),
    (41, -1196.679688, -3.632200, -221.149292),
    (409, -1196.679688, -3.815333, -221.149292),
    (436, -1196.679688, -3.815333, -221.149292),
    (477, -1196.580322, -3.815334, -220.866211),
    (711, -1195.984131, -3.815333, -219.167725),
    (949, -1195.387939, -3.815334, -217.469238),
    (1187, -1194.791748, -3.707490, -215.770752),
    (1426, -1194.195557, -3.815335, -214.072266),
    (1665, -1193.599365, -3.815335, -212.373779),
    (1903, -1193.003174, -3.815334, -210.675293),
    (2142, -1192.406982, -3.815334, -208.976807),
    (2378, -1191.810791, -3.815334, -207.278320),
    (2617, -1191.214600, -3.815333, -205.579834),
    (2856, -1190.618408, -3.815332, -203.881180),
    (3095, -1190.022827, -3.815332, -202.182510),
    (3352, -1189.427368, -3.815332, -200.483841),
    (3571, -1189.052124, -3.815332, -198.793808),
    (3811, -1189.777954, -3.815332, -197.146957),
    (4049, -1190.503784, -3.815332, -195.500107),
    (4287, -1191.229614, -3.815331, -193.853256),
    (4526, -1191.955444, -3.815331, -192.206406),
    (4764, -1192.682007, -3.815331, -190.559738),
    (5004, -1193.408813, -3.815331, -188.913071),
    (5242, -1194.135620, -3.815331, -187.266403),
    (5481, -1194.862427, -3.707491, -185.619736),
    (5722, -1195.589233, -3.815332, -183.973068),
    (5960, -1196.469727, -3.815331, -182.560379),
    (6197, -1197.937866, -3.815332, -181.311829),
    (6435, -1198.158203, -3.815332, -181.128021),
    (6636, -1198.233765, -3.815332, -181.065002),
    (6675, -1198.233765, -3.815332, -181.065002),
)


class OwnerProjection(WorldCase):
    async def test_non_catalog_owner_gets_empty_space_data(self):
        self.assertFalse(self.config.catalog_items)
        await self.start()
        async with self.client() as client:
            await self.enter(client)
            self.assertEqual(client.properties['space_data'], {})
            self.assertNotIn('reverse_aggro_table', client.properties)


class Navigation(Loopback):
    async def barrier(self):
        stamp = time.monotonic()
        await self.peer.call('time_sync', stamp)
        await self.peer.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == stamp)

    async def start_move(self, sid=None):
        await self.keyword_call(self.peer, 'start_local_move',
                                space_id=self.peer.raw.space_id if sid is None else sid)

    async def stop_move(self, pos, change=True):
        await self.keyword_call(self.peer, 'stop_local_move', pos=list(pos), b=change)
        await self.barrier()

    def gameplay_clock(self):
        self.elapsed = 0.
        base = time.monotonic() + 1.
        clock = SimpleNamespace(monotonic=lambda: base + self.elapsed, time=time.time)
        for module in (gateway_session, actions, player_avatar, qinggong, runtime, story_navigation, xianyu_roof):
            self.enterContext(patch.object(module, 'time', clock))

    async def pose(self, point):
        await self.peer.raw.send(self.peer.raw.movement(*point, yaw=2.6331317, speed=0))
        await self.barrier()

    async def takeoff(self):
        self.peer, role = await self.new_peer(0, school=4)
        origin = (-1140.3843994140625, -1.5867595672607422, -196.8513641357422)
        await self.arrive(self.peer, role, 7, origin)
        await self.stop_loop()
        self.gameplay_clock()
        await self.pose(origin)
        self.assertTrue(role.air.on_land)
        point = self.tw.get('spaces.s7.navipoint', 630)
        end = point['qinggong_coordinate']
        self.elapsed = .001577
        await self.start_move()
        await self.barrier()
        self.assertFalse(role.air.scripted.armed)
        self.elapsed = .002509
        data = dict(graph=self.tw.get('model', 1003)['navigation_fly_graph'], anim_name='qfly',
                    flag=point['qinggong_choice'], dest=list(end))
        await self.keyword_call(self.peer, 'call_other_clients', rpc_name='client_sync',
                                args=[], kwargs=dict(event=20, data=[data]))
        await self.barrier()
        self.assertTrue(role.air.scripted.announced)
        self.assertTrue(role.air.on_land)
        return role, origin, end

    async def test_jl_recorded_qfly_and_late_terrain_frame_only_commit_one_roof(self):
        role, origin, end = await self.takeoff()
        transforms = len(self.peer.transforms)
        saved = role.session.char.position  # Temporary visits keep the original home map.
        budget = role.travel.updated, role.travel.remaining
        dx, dz = (b-a for a, b in zip(origin[::2], end[::2]))
        span = math.hypot(dx, dz)
        self.assertEqual(len(JL), 17)
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            for index, (dt, horizontal, rise) in enumerate(JL):
                if index == 16:  # P1118 STOP precedes the 17th terrain sample.
                    self.elapsed = 5.543808
                    await self.stop_move(end)
                    self.assertEqual(role.actor.body.position, end)
                    self.assertIsNone(role.air.scripted)
                    self.elapsed = 5.583508
                    await self.peer.call('jump_change_land_state', 1)
                    await self.barrier()
                self.elapsed = dt
                await self.pose((origin[0]+dx*horizontal/span, origin[1]+rise,
                                 origin[2]+dz*horizontal/span))
                if index < 16:
                    self.assertFalse(role.air.on_land)
                    self.assertEqual(role.actor.body.position, origin)
                    self.assertEqual(role.session.char.position, saved)
                    self.assertEqual((role.travel.updated, role.travel.remaining), budget)
                    self.assertEqual(len(self.peer.transforms), transforms)
        for self.elapsed, pos in ((5.662653, end), (24.222, end), (33.243078, origin)):
            await self.stop_move(pos)
            self.assertEqual(role.actor.body.position, end)
            self.assertEqual(len(self.peer.transforms), transforms+1)
        self.assertTrue(role.air.on_land)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertNotIn('observer_sync_rejected', (self.root/'logs/protocol.jsonl').read_text())

    async def test_invalid_qfly_pose_logs_all_coordinates_and_selected_route(self):
        role, origin, end = await self.takeoff()
        self.elapsed = JL[0][0]
        await self.pose(end)
        self.assertIsNone(role.air.scripted)
        self.assertEqual(role.actor.body.position, origin)
        rows = [json.loads(r) for r in (self.root/'logs/protocol.jsonl').read_text().splitlines()]
        error, = (r for r in rows if r['event'] == 'rejected_move')
        self.assertLess(math.dist(error['position'], end), .001)
        self.assertTrue(error['on_land'])
        self.assertIn(630, error['candidates'])
        self.assertEqual((error['stage'], error['jump_state'], error['nav'], error['choice']),
                         ('curve', 0, 630, 3))

    async def test_disconnect_revokes_private_motion_and_relogin_has_no_stop_authority(self):
        role, origin, end = await self.takeoff()
        flight = role.air.scripted
        dt, xyz = flight.motion.keys[6]
        self.elapsed += dt
        await self.pose(xyz)
        self.assertIs(flight, role.air.scripted)
        self.assertEqual(role.actor.body.position, origin)
        await self.restart()
        self.assertFalse(flight.valid(role, flight.started + dt))
        self.peer, current = await self.resume(0)
        home = current.actor.body.position
        self.assertIsNone(current.air.scripted)
        await self.stop_move(end)
        self.assertEqual(current.actor.body.position, home)
        self.assertNotEqual(home, end)
        self.assertFalse(self.peer.transforms)

    async def test_jl_ground_adjustment_then_jl2_coach_and_ordinary_run(self):
        self.peer, role = await self.new_peer(0, school=4)
        # P947–948 request payload omitted. Use P953 as the 0.30 m correction.
        await self.arrive(self.peer, role, 7, (-980.7642822, -3.7262223, 311.2268372))
        # JL2 advances about 1.8 m per 240 ms (move_speed[1].crash).
        # Ask the server for the corresponding run mode before replay.
        await self.peer.call('rpc_run_set_mode_manually', 1)
        await self.peer.wait_for(lambda: self.peer.props['move_data']['speed']
                                 == self.tw.get('move_speed', 1)['crash'], desc='fast run')
        await self.stop_loop()
        self.gameplay_clock()
        origin = role.actor.body.position
        correction = (-981.0483398, -3.7262225, 311.1304321)
        await self.start_move()
        await self.barrier()
        self.elapsed = .000409
        await self.stop_move(correction)
        self.assertEqual(role.actor.body.position, origin)
        self.assertIsNone(role.air.scripted)
        self.assertFalse(self.peer.transforms)
        self.elapsed = .091635
        await self.pose(correction)
        self.assertLess(math.dist(role.actor.body.position, correction), .001)
        self.elapsed = 1.
        await self.move_to(role, (-970.3110962, -3.6836224, 271.422699))
        await self.start_move()
        await self.barrier()
        self.elapsed += .00114
        await self.stop_move(JL2[0][1:])
        self.assertLess(math.dist(role.actor.body.position, JL2[0][1:]), .001)
        for ms, *point in JL2:
            self.elapsed = 1.00114 + ms / 1000
            await self.pose(point)
            self.assertLess(math.dist(role.actor.body.position, point), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_jinling_and_jiangnan_local_pose_visibility_and_continued_walk(self):
        self.peer, role = await self.new_peer(0)
        watcher, other = await self.new_peer(1)
        for scene, flag in ((7, True), (5, 1)):
            with self.subTest(scene=scene):
                rows = self.tw.rows[f'spaces.s{scene}.transportation_npc']
                origin, _ = coach.coach_stand_point(rows[1])
                # s5/s7 nav_data.nav_points type 10, NPC 2: radius and heading
                # are both 1.5. The heading differs from transportation_npc.
                row = rows[2]
                x, y, z = row['position']
                radius = row['radius']
                target = (x + math.sin(1.5) * radius, y, z + math.cos(1.5) * radius)
                await self.arrive(self.peer, role, scene, origin)
                await self.arrive(watcher, other, scene, target)
                self.assertNotIn(role.actor.guid, watcher.nearby)
                epoch, sid = role.view.epoch, role.space_id
                await self.start_move()
                await self.stop_move(target, flag)
                self.assertLess(math.dist(role.actor.body.position, target), .001)
                self.assertEqual((role.view.epoch, role.space_id), (epoch, sid))
                self.assertIsNone(role.air.scripted)
                self.assertIsNone(role.travel.relocation)
                self.assertFalse(role.pending)
                self.assertLess(math.dist(self.peer.transforms[-1][0], target), .001)
                await watcher.wait_for(lambda: role.actor.guid in watcher.nearby, desc='coach arrival')
                for step in range(1, 5):
                    point = (target[0] + step * .1, y, target[2])
                    await self.peer.raw.send(self.peer.raw.movement(*point, yaw=role.actor.body.yaw))
                await self.barrier()
                self.assertLess(math.dist(role.actor.body.position, point), .001)
                self.assertEqual(self.server.counters['rejected_moves'], 0)
                self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_invalid_trip_cannot_move_or_reuse_an_old_start(self):
        self.peer, role = await self.new_peer(0)
        rows = self.tw.rows['spaces.s5.transportation_npc']
        origin, _ = coach.coach_stand_point(rows[1])
        target, _ = coach.coach_stand_point(rows[7])
        await self.arrive(self.peer, role, 5, origin)
        anchor = role.actor.body.position
        for pos, flag in ((origin, 1), (self.tw.get('spaces.s5.npc', 25)['position'], 1),
                          (self.tw.get('scene_info', 5)['entrance'], 1), (target, False), (target, 0)):
            await self.start_move()
            await self.stop_move(pos, flag)
            await self.stop_move(target)
            self.assertEqual(role.actor.body.position, anchor)
        await self.start_move(self.world.app.codec.wire(new_id()))
        await self.stop_move(target)
        self.assertEqual(role.actor.body.position, anchor)
        # A background Combat.tick would clear the synthetic battle flag
        # before the server handles START. Keep the real gateway and clock.
        await combat.Realtime.pause_ticks(self, role)
        with patch.object(role.combat, 'in_battle', True):
            await self.start_move()
            await self.barrier()
            self.assertTrue(role.combat.in_battle)
            self.assertIsNone(role.air.scripted)
            await self.stop_move(target)
            self.assertEqual(role.actor.body.position, anchor)
        await self.start_move()
        await self.barrier()
        self.assertIsNotNone(role.air.scripted)
        deadline = role.air.scripted.started + 5
        clock = SimpleNamespace(monotonic=lambda: deadline, time=time.time)
        with patch.object(story_navigation, 'time', clock), patch.object(gateway_session, 'time', clock):
            await self.stop_move(target)
        self.assertEqual(role.actor.body.position, anchor)
        self.assertFalse(self.peer.transforms)
        await self.arrive(self.peer, role, 7)
        anchor = role.actor.body.position
        await self.start_move()
        await self.stop_move(self.tw.get('spaces.s7.transportation_npc', 1)['position'])
        self.assertEqual(role.actor.body.position, anchor)

    async def test_direct_exit_and_open_world_without_active_coaches(self):
        self.peer, role = await self.new_peer(0)
        self.assertIn('space_data', self.peer.props)
        for source, dest, npc, station in ((6014, 5, 379, 17), (42, 7, 1530, 6)):
            with self.subTest(source=source):
                await self.arrive(self.peer, role, source)
                self.assertFalse(coach.coaches(self.tw, source))
                scene = self.tw.get('scene_info', source)
                self.assertTrue(scene.get('inner_direct_goto_others') or scene['space_type'] == 0)
                remote = self.tw.get(f'spaces.s{dest}.npc', npc)['position']
                row = self.tw.get(f'spaces.s{dest}.transportation_npc', station)
                stand, yaw = coach.coach_stand_point(row)
                flags = dict(require_max_sepline_no=2, force_enter_sepline=True, from_follow=True,
                             call_from_client=True, not_has_map_change=True, direction=role.actor.body.yaw)
                await self.peer.call('apply_enter_space', dest, b'', dict(flags, position=list(remote)))
                await self.barrier()
                self.assertEqual(self.peer.raw.map_no, dest)
                self.assertLess(math.dist(self.peer.raw.xyz, stand), .001)
                self.assertAlmostEqual(self.peer.raw.yaw, yaw, places=5)
                await self.peer.confirm_arrival()
                self.assertFalse(role.pending)
        await self.peer.call('apply_enter_space', 5, b'', {})
        await self.barrier()
        self.assertEqual(self.peer.raw.map_no, 5)
        self.assertLess(math.dist(self.peer.raw.xyz, self.tw.get('scene_info', 5)['entrance']), .001)

    async def test_dungeon_is_not_a_coach_origin(self):
        self.peer, role = await self.new_peer(0, level=129)
        await self.peer.call('team_create', 5)
        await self.barrier()
        await self.peer.call('apply_enter_space', 2050, b'', {})
        await self.peer.wait_for(lambda: self.peer.raw.map_no == 2050, desc='dungeon entry')
        await self.peer.confirm_arrival()
        self.assertIsNotNone(self.mgr.instance_for_player(role))
        anchor = role.actor.body.position
        target = self.tw.get('spaces.s5.transportation_npc', 7)['position']
        await self.start_move()
        await self.stop_move(target)
        await self.peer.call('apply_enter_space', 5, b'', dict(position=list(target)))
        await self.peer.wait_rpc('rpc_enter_space_back', lambda a: a[:2] == [5, 10400])
        self.assertEqual((role.actor.body.spaceno, role.actor.body.position), (2050, anchor))
