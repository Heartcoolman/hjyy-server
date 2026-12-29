"""TW 63.1.1.79 server-only draft. Loopback TCP/HTTP and disposable SQLite."""
import asyncio
from dataclasses import replace
import json
import math
from unittest.mock import patch

from hjyy.gm import GmServer, GmService
from hjyy.gm.security import TOKEN_HEADER
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import guild_sit, xiuwei_rank
from hjyy.services.console import Console
from tests.e2e.support import OfflineTest
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as combat
from tests.integration import test_wave10a_story_motion as motion
from tests.integration.lv129_support import Loopback
from tests.integration.test_gm_http import raw_http


class Persona(Loopback):
    enter = motion.Stories.enter
    land = motion.Stories.land
    walk = motion.Stories.walk
    advance = motion.Stories.advance

    async def test_two_mowen_owners_are_invisible_until_public_return(self):
        players = [await self.new_peer(i, level=129, school=3) for i in range(2)]
        for peer, role in players:
            self.assertEqual(await self.rpc(peer, 'renwuzhi_task_start', 1, back='renwuzhi_task_start_back'),
                             [0, {}])
            number = self.tw.get('renwuzhi_task_story', 1)['show_task'][0]
            await self.enter(peer, role, number, number)
            for expected in (42261, 42182, 42184):
                number = await self.advance(peer, role, number)
                self.assertEqual(number, expected)
        await asyncio.gather(*(self.advance(peer, role, 42184) for peer, role in players))
        for peer, role in players:
            self.assertTrue(self.active(role, 42185))
            self.assertEqual(peer.raw.map_no, 21045)
        await self.restart()
        (a, first), (b, second) = players = [await self.resume(i) for i in range(2)]
        room = self.tw.get('tasks', 42185)['parallel_universes']
        flags = dict(call_from_client=True, not_has_map_change=True)
        await asyncio.gather(*(peer.call('apply_enter_space', room, b'', flags) for peer, _ in players))
        await asyncio.gather(*(self.land(peer, role, room) for peer, role in players))
        self.assertNotEqual(a.raw.space_id, b.raw.space_id)
        self.assertEqual(a.raw.xyz, b.raw.xyz)
        for peer, role, other in ((a, first, second), (b, second, first)):
            async with role.lock:
                await self.world.flush_owner(role)
                self.assertNotIn(other.actor.guid, self.world.candidates(room, viewer=role))
                self.assertNotIn(other.actor.guid, role.view.members)
            self.assertNotIn(other.actor.guid, peer.nearby)
        dest = self.tw.get('scene_info', room)['out_space_no_online']
        await asyncio.gather(*(peer.call('apply_enter_space', dest, b'', flags) for peer, _ in players))
        await asyncio.gather(*(self.land(peer, role, dest) for peer, role in players))
        await a.wait_for(lambda: second.actor.guid in a.nearby and first.actor.guid in b.nearby)
        self.assertEqual(a.raw.space_id, b.raw.space_id)

    async def test_guild_sit_has_one_nonoverlapping_worker_for_two_players(self):
        a, first = await self.new_peer(0)
        await self.new_peer(1)
        workers = []
        block = asyncio.Event()

        async def expire(world):
            workers.append(asyncio.current_task())
            if len(workers) > 1:
                await block.wait()

        with patch.object(guild_sit, 'expire', expire), patch.object(guild_sit, 'hall'):
            await self.world.start_activities()
            await a.wait_for(lambda: len(workers) >= 2)
            await a.drain(self.config.tick_seconds * 3)
            self.assertEqual(len(workers), 2)
            self.assertIs(workers[0], workers[1])
            self.assertIsNot(workers[0], first.task)
            self.assertIsNotNone(self.server.timers['guild-sit']['last_success'])
        await self.stack.aclose()
        self.assertTrue(workers[0].done())


class Dummy(Loopback):
    cast = combat.Realtime.cast
    cue = combat.Realtime.cue
    end = combat.Realtime.end
    packet = combat.Realtime.packet
    damage = combat.Realtime.damage

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('rpc_dummy_stat_start', 'rpc_dummy_stat_end', 'sync_by_id', 'rpc_sync'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5
        self.door = self.tw.get('dummy_npcs', 8052)
        self.peer, self.role = await self.new_peer(0, school=self.door['school'], level=89)
        # Wave 1 P5500, the last confirmed pose before entering the Wudang dummy.
        await self.arrive(self.peer, self.role, self.door['scene'],
                          (130.02418518066406, 33.93117141723633, 64.9254150390625))
        self.peer.take('on_teleport_in')

    async def pending_start(self):
        peer, role = self.peer, self.role
        entry = await self.rpc(peer, 'apply_enter_space', self.door['instance'], b'',
                               dict(call_from_client=1, not_has_map_change=1), back='on_teleport_in')
        self.assertEqual(entry[0], 811)
        room = self.world.p11_team.dummy.instance_for_player(role)
        self.assertLess(math.dist(entry[2], room.home[1]), .001)
        self.assertTrue(role.pending)
        await peer.call('rpc_dummy_stat_start', 60, 0)
        await peer.wait_for(lambda: role.arrival_actions, desc='queued start')
        self.assertIsNone(room.stat)
        self.assertFalse(peer.seen('rpc_dummy_stat_start'))
        return room

    async def test_first_60s_start_waits_for_valid_pose_then_scores_and_persists(self):
        peer, role = self.peer, self.role
        manager = self.world.p11_team
        now = manager.clock()
        manager.clock = lambda: now
        room = await self.pending_start()
        mob, = room.monsters.values()
        before = mob.body.attrs['HP']
        await peer.call('rpc_dummy_stat_start', 60, 0)
        await peer.call('rpc_dummy_stat_start', 30, 1)
        await self.cue(peer, role, 401, 40101, mob.entity.wire_id)
        rejected = self.server.counters['rejected_moves']
        bad_xyz = self.tw.get('scene_info', room.scene)['entrance']
        bad_yaw = self.tw.get('scene_info', 7)['orientation']
        for xyz, yaw in ((bad_xyz, peer.raw.yaw), (peer.raw.xyz, bad_yaw)):
            await peer.raw.send(peer.raw.movement(*xyz, yaw=yaw, speed=0))
        await peer.wait_for(lambda: self.server.counters['rejected_moves'] >= rejected + 2)
        self.assertTrue(role.pending)
        self.assertEqual(len(role.arrival_actions), 1)
        self.assertIsNone(room.stat)
        self.assertNotIn(mob.guid, peer.scene_objects)
        self.assertEqual(mob.body.attrs['HP'], before)
        self.assertFalse(peer.seen('rpc_dummy_stat_start'))
        now += 3.94  # Wave 2 Android trace, time between the first click and landing.
        await peer.confirm_arrival()
        self.assertEqual(await self.read_event(peer, 'rpc_dummy_stat_start'), [0, 60])
        self.assertFalse(role.arrival_actions)
        self.assertEqual((room.stat['ts_start'], room.stat['ts_end']), (int(now), int(now) + 60))
        self.assertEqual(peer.props['dummy_stat_data']['time_limit'], 60)
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        await self.damage(peer, role, mob, 401, 40101)
        await self.end(peer, role, 401)
        dealt = before - mob.body.attrs['HP']
        self.assertGreater(dealt, 0)
        await peer.wait_for(lambda: peer.props['dummy_stat_data']['sum_damage'] == dealt)
        now = room.stat['ts_end']
        code, stat = await self.read_event(peer, 'rpc_dummy_stat_end')
        self.assertEqual((code, stat['sum_damage'], stat['cnt_hit'], stat['rank_damage']), (0, dealt, 1, 1))
        self.assertFalse(peer.seen('rpc_dummy_stat_start'))
        await peer.call('apply_quit_space')
        await self.acknowledge_transfer([peer], [role])
        await self.restart()
        peer, role = await self.resume(0)
        mode = xiuwei_rank.DUMMY_MODES[60, 0]
        board, = await self.rpc(peer, 'rank_get_ranklist', f"wood_pile_{self.door['school']}_{mode}_1",
                                1, back='rank_rpc_get_ranklist')
        self.assertEqual(board['rank'][0]['score'], dealt)
        self.assertFalse(role.arrival_actions)

    async def test_quit_and_disconnect_cancel_queued_starts(self):
        peer, role = self.peer, self.role
        room = await self.pending_start()
        await peer.call('apply_quit_space')
        await self.acknowledge_transfer([peer], [role])
        self.assertEqual(role.actor.body.spaceno, self.door['scene'])
        self.assertFalse(role.arrival_actions)
        self.assertIsNone(room.stat)
        self.assertFalse(peer.seen('rpc_dummy_stat_start'))
        self.assertFalse(self.world.p11_team.dummy.rooms)
        room = await self.pending_start()
        peer, current = await self.reconnect(peer, role)
        self.assertFalse(role.arrival_actions or current.arrival_actions)
        self.assertFalse(self.world.p11_team.dummy.rooms)
        self.assertIsNone(room.stat)
        self.assertFalse(peer.seen('rpc_dummy_stat_start'))

    async def test_landing_rechecks_room_time_and_mode(self):
        peer, role = self.peer, self.role
        manager = self.world.p11_team
        await peer.call('apply_enter_space', self.door['instance'], b'', {})
        await self.read_event(peer, 'on_teleport_in')
        room = manager.dummy.instance_for_player(role)
        await peer.call('rpc_dummy_stat_start', 60, 2)
        await self.rpc(peer, 'message_board_get_msg', b'', back='rpc_message_board_event')
        self.assertFalse(role.arrival_actions)
        await peer.call('rpc_dummy_stat_start', 60, 0)
        await peer.wait_for(lambda: role.arrival_actions)
        manager.clock = lambda: room.deadline - 30
        await peer.confirm_arrival()
        self.assertFalse(role.pending or role.arrival_actions)
        self.assertIsNone(room.stat)
        self.assertFalse(peer.seen('rpc_dummy_stat_start'))


class SceneHttp(OfflineTest):
    async def test_scene_details_with_all_archived_markers(self):
        self.config = replace(self.config, framework=True, catalog_items=True, auto_chapter=True,
                              spaceno=7, travel_checks=True)
        world = (await self.start()).world
        service = GmService(app=self.server, console=Console(world), mode='catalog-copy', repo_root=self.root)
        async with GmServer(service, port=0) as gm:
            async def check(scene, count):
                status, _, raw = await raw_http(gm.port, 'GET', f'/api/scene?scene_id={scene}',
                                                headers={TOKEN_HEADER: gm.auth.launch_token})
                self.assertEqual(status, 200, raw)
                data = json.loads(raw)['data']
                self.assertEqual((data['scene_id'], data['markers_total']), (scene, count))
                self.assertEqual(len(data['markers']), min(200, count))
                for marker in data['markers']:
                    point = world.tw.get(f'spaces.s{scene}.npc', marker['id'])
                    self.assertEqual(marker['position'], [round(v, 3) for v in point['position']])
                    yaw = point.get('orientation')
                    self.assertEqual(marker['yaw'], None if yaw is None else round(yaw, 4))

            for scene in (7, 5, 11):
                with self.subTest(scene=scene):
                    # catalog_world only materializes home markers. Project the
                    # same real rows for the other two maps in this test world.
                    markers = {r['serial']: dict(r, name=f"point{r['serial']}")
                               for r in world.scenes.points(scene)}
                    if scene == 7:
                        await check(scene, len(markers))
                    else:
                        tables = replace(world.tables, rows=dict(world.tables.rows, markers=markers))
                        with patch.object(world, 'tables', tables):
                            await check(scene, len(markers))
                    # All missing headings are beyond the API's first 200 rows.
                    missing = {k: v for k, v in markers.items() if v['yaw'] is None}
                    self.assertTrue(missing)
                    tables = replace(world.tables, rows=dict(world.tables.rows, markers=missing))
                    with patch.object(world, 'tables', tables):
                        await check(scene, len(missing))
