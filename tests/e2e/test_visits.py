"""Temporary scenes must not replace saved home poses or leak across views."""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
import sqlite3
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.console import Console
from hjyy.services.movement import MoveError
from hjyy.services.tables import DEFAULT_TABLES
from scripts.emulator_report import travel_report
from tests.simulator.protocol import game_frame, read_area_fields
from .support import OfflineTest


class Visits(OfflineTest):
    def setUp(self):
        super().setUp()
        doc = json.loads(DEFAULT_TABLES.read_text())
        doc['tables']['placements'] = []
        self.table = self.root / 'visit.json'
        self.table.write_text(json.dumps(doc))
        self.config = replace(self.config, framework=True, travel_checks=True, share_avatars=True,
                              spaceno=74, world_table=self.table, tick_seconds=0.02)

    async def start_visit(self):
        self.world = (await self.start()).world
        self.admin = Console(self.world)

    async def enter(self, client, number=1):
        rows = await client.login(f'test_user_{number:03d}')
        pid = rows[0]['id'] if rows else await client.create(f'访客{number}')
        await client.enter(pid)
        return client.entity.guid

    async def land(self, client):
        await client.send(client.movement(*client.xyz, yaw=client.yaw, speed=0))
        await client.time_sync()
        self.assertFalse(self.world.players[client.entity.guid].pending)

    async def appeared(self, viewer, other):
        notice = await viewer.expect(9, pb.AoiGuid)
        self.assertEqual([*notice.init, *notice.enter], [other])
        created = await viewer.expect(12, pb.AreaCreateEntityMsg)
        self.assertEqual((created.guid, created.name), (other, b'Avatar'))
        return read_area_fields(created.props.props)

    async def removed(self, viewer, other):
        notice = await viewer.expect(9, pb.AoiGuid)
        self.assertEqual((notice.guid, list(notice.remove)), (viewer.entity.guid, [other]))

    async def test_round_trip_clears_both_views_and_rejoins_from_fresh_state(self):
        await self.start_visit()
        async with self.client() as a, self.client() as b:
            first, second = await self.enter(a), await self.enter(b, 2)
            await self.appeared(a, second)
            await self.appeared(b, first)
            home, home_id = a.xyz, a.space_id
            traveler = self.world.players[first]
            session = traveler.session.session_id
            await self.admin.execute('@map 2104', guid=first)
            await self.removed(a, second)
            await self.removed(b, first)
            self.assertEqual(await a.transferred(), 2104)
            self.assertTrue(traveler.arrival_deadline)
            await self.land(a)
            self.assertEqual(traveler.actor.body.spaceno, 2104)
            self.assertNotIn(first, self.world.candidates(74))
            self.assertNotIn(second, self.world.candidates(2104))
            await self.admin.execute('@weapon 1', guid=second)
            await b.expect(10, pb.AoiProp)
            await a.time_sync()
            await self.admin.execute('@map home', guid=first)
            self.assertEqual(await a.transferred(), 74)
            self.assertEqual((a.xyz, a.space_id), (home, home_id))
            await asyncio.sleep(0.06)
            await b.time_sync()
            await a.send(a.movement(*home, yaw=a.yaw, speed=0))
            self.assertEqual((await self.appeared(a, second))['equip_views']['hide_weapon'], 1)
            await self.appeared(b, first)
            await a.time_sync()
            await b.time_sync()
        await self.wait_empty()
        result = travel_report(self.root / 'logs', session)
        self.assertFalse(result['world']['sequence_issues'])
        self.assertEqual(result['travel']['events']['map_change'], 2)
        self.assertEqual(result['travel']['events']['map_arrival'], 2)

    async def test_pending_visit_ignores_pure_turn_and_confirms_first_finite_pose(self):
        await self.start_visit()
        async with self.client() as a:
            me = await self.enter(a)
            player = self.world.players[me]
            await self.admin.execute('@map 2104')
            await a.transferred()
            visit = a.xyz
            deadline = player.arrival_deadline
            turn = pb.ForwardPosInfo(entityid=a.entity.id, pos=pb.PositionInfo(dir=pb.Direction(yaw=1)))
            await a.send(game_frame(7, turn))
            await a.time_sync()
            self.assertTrue(player.pending)
            self.assertEqual(player.arrival_deadline, deadline)
            await a.send(a.movement(*visit, yaw=a.yaw, speed=0))
            await a.time_sync()
            self.assertFalse(player.pending)
            self.assertIn(me, self.world.candidates(2104))
            nearby = (visit[0] + 2.0, visit[1], visit[2])
            await a.send(a.movement(*nearby, yaw=a.yaw, speed=0))
            await a.time_sync()
            self.assertAlmostEqual(player.actor.body.position[0], nearby[0], places=4)
            self.assertEqual(self.server.counters['rejected_moves'], 0)
            self.assertEqual(self.server.counters['position_corrections'], 0)
        await self.wait_empty()

    async def test_disconnect_while_visiting_never_saves_guest_coordinates(self):
        await self.start_visit()
        async with self.client() as a:
            guid = await self.enter(a)
            await self.admin.execute('@tp 419.25 58.25 324.5 1.75')
            home = await a.correction()
            await self.admin.execute('@map 2104')
            await a.transferred()
            await self.land(a)
            await self.admin.execute('@tp 602 -140 530')
            await a.correction()
            self.assertNotEqual(self.world.players[guid].actor.body.position, home[0])
            await self.server.db.save_positions(self.server.space.updates())
            with closing(sqlite3.connect(self.config.database)) as db:
                self.assertEqual(db.execute(
                    'SELECT spaceno,pos_x,pos_y,pos_z,yaw FROM avatars').fetchone(),
                    (74, *home[0], home[1]))
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual((a.map_no, a.xyz, a.yaw), (74, *home))
        await self.wait_empty()

    async def test_first_finite_pose_at_home_confirms_arrival_with_current_yaw(self):
        await self.start_visit()
        async with self.client() as a:
            guid = await self.enter(a)
            await self.admin.execute('@map 2104')
            await a.transferred()
            await self.land(a)
            await self.admin.execute('@map home')
            await a.transferred()
            player = self.world.players[guid]
            self.assertTrue(player.pending)
            self.assertNotIn(guid, self.world.candidates(74))
            await a.send(a.movement(*a.xyz, yaw=-2.608, speed=0))
            await a.time_sync()
            self.assertFalse(player.pending)
            self.assertIn(guid, self.world.candidates(74))
            self.assertAlmostEqual(player.session.char.yaw, -2.608, places=5)
            self.assertEqual(self.server.counters['position_corrections'], 0)
        await self.wait_empty()

    async def test_first_nearby_pose_confirms_arrival_and_invalid_yaw_is_rejected(self):
        await self.start_visit()
        async with self.client() as a:
            guid = await self.enter(a)
            await self.admin.execute('@map 2104')
            await a.transferred()
            x, y, z = a.xyz
            player = self.world.players[guid]
            await a.send(a.movement(x + 2.0, y, z, yaw=a.yaw, speed=0))
            await a.time_sync()
            self.assertFalse(player.pending)
            self.assertIn(guid, self.world.candidates(2104))
            self.assertAlmostEqual(player.actor.body.position[0], x + 2.0, places=4)
            await a.send(a.movement(x, y - 0.03, z, yaw=7.0, speed=0))
            await a.time_sync()
            self.assertEqual(self.server.counters['rejected_moves'], 1)
            self.assertAlmostEqual(player.actor.body.position[0], x + 2.0, places=4)
            self.assertEqual(self.server.counters['position_corrections'], 0)
        await self.wait_empty()

    async def test_missing_map_before_and_during_visit_does_not_charge_or_trap_owner(self):
        await self.start_visit()
        async with self.client() as a:
            await self.enter(a)
            home, old = a.xyz, await self.admin.execute('@dump')
            await a.call('space_sync_not_download', [2104])
            await a.time_sync()
            for target in ('2104', '999', 'home'):
                with self.assertRaises(MoveError):
                    await self.admin.execute('@map '+target)
            await a.call('space_sync_not_download', [])
            await a.time_sync()
            await self.admin.execute('@map 2104')
            await a.transferred()
            await a.call('space_sync_not_download', [2104])
            self.assertEqual(await a.transferred(), 74)
            self.assertEqual(a.xyz, home)
            await self.land(a)
            self.assertEqual(old, await self.admin.execute('@dump'))
        await self.wait_empty()

    async def test_failure_callback_and_timer_each_return_once(self):
        await self.start_visit()
        async with self.client() as a:
            guid = await self.enter(a)
            for event in ('client_load_failure', 'arrival_timeout'):
                await self.admin.execute('@map 2104')
                await a.transferred()
                if event == 'client_load_failure':
                    await a.call('space_force_enter_space')
                else:
                    self.world.players[guid].arrival_deadline = 0.001
                self.assertEqual(await a.transferred(), 74)
                await self.land(a)
                await a.call('space_force_enter_space')
                await a.time_sync()
            await self.admin.execute('@map 2104')
            await a.transferred()
            await self.admin.execute('@map home')
            await a.transferred()
            self.world.players[guid].arrival_deadline = 0.001
            await a.correction()
            await a.time_sync()
            self.assertEqual(self.world.players[guid].actor.body.spaceno, 74)
            self.assertFalse(self.world.players[guid].arrival_deadline)
            self.assertTrue(self.world.players[guid].pending)
            self.assertNotIn(guid, self.world.candidates(74))
            await a.call('space_force_enter_space')
            await a.time_sync()
            for command in ('@map 2104', '@tp side'):
                with self.assertRaisesRegex(MoveError, 'awaiting_arrival'):
                    await self.admin.execute(command)
            await self.land(a)
            self.assertIn(guid, self.world.candidates(74))
        await self.wait_empty()

    async def test_loading_hint_resends_authoritative_pose_once_without_confirming(self):
        await self.start_visit()
        async with self.client() as a:
            guid = await self.enter(a)
            await a.call('loading_completed', {})
            await a.time_sync()
            await self.admin.execute('@map 2104')
            await a.transferred()
            player = self.world.players[guid]
            await a.call('loading_completed', [])
            await a.time_sync()
            self.assertFalse(player.travel.loading_hint_seen)
            self.assertTrue(player.pending)
            self.assertEqual(self.server.gaps.counts['movement', 'loading_completed', 'invalid_loading_info'], 1)
            for destination in (2104, 74):
                if destination == 74:
                    await self.admin.execute('@map home')
                    await a.transferred()
                pose, deadline = (a.xyz, a.yaw), player.arrival_deadline
                await a.call('loading_completed', {'pos': [1, 2, 3], 'yaw': 0.0})
                self.assertEqual(await a.correction(), pose)
                await a.call('loading_completed', {})
                await a.time_sync()
                self.assertEqual(player.arrival_deadline, deadline)
                self.assertNotIn(guid, self.world.candidates(destination))
                await self.land(a)
                await a.call('loading_completed', {})
                await a.time_sync()
                self.assertIn(guid, self.world.candidates(destination))
            self.assertEqual(self.server.counters['position_corrections'], 0)
        await self.wait_empty()

    async def test_send_failure_preserves_home_and_closes_incomplete_stream(self):
        await self.start_visit()
        async with self.client() as a:
            guid = await self.enter(a)
            home = a.xyz
            player = self.world.players[guid]
            with patch.object(player.session.conn, 'send_batch', side_effect=ConnectionError):
                with self.assertRaises(ConnectionError):
                    await self.admin.execute('@map 2104')
                await self.expect_closed(a)
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual((a.map_no, a.xyz), (74, home))
        await self.wait_empty()
