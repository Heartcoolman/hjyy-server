"""TW 63.1.1.79 server-only draft. Real loopback TCP and temporary SQLite."""
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import coach, story_navigation
from tests.e2e.world_case import WorldCase
from tests.integration.lv129_support import Loopback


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
        with patch.object(role.combat, 'in_battle', True):
            await self.start_move()
            await self.stop_move(target)
        await self.start_move()
        await self.barrier()
        self.assertIsNotNone(role.air.scripted)
        deadline = role.air.scripted.started + 5
        clock = SimpleNamespace(monotonic=lambda: deadline)
        with patch.object(story_navigation, 'time', clock):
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
