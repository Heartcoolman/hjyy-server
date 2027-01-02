"""Jump state is driven directly. Movement, visibility and relogin use loopback."""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
import math
import sqlite3
import time
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from hjyy.services.movement import MoveError
from hjyy.services.tables import DEFAULT_TABLES
from tests.simulator.protocol import game_frame
from .support import OfflineTest
from .world_case import pump_time_sync


GROUND = (416.75, 58.125, 324.0)
YAW = 1.25


class JumpPersistence(OfflineTest):
    def setUp(self):
        super().setUp()
        doc = json.loads(DEFAULT_TABLES.read_text())
        doc['tables']['placements'] = []
        table = self.root / 'jump.json'
        table.write_text(json.dumps(doc))
        self.config = replace(self.config, framework=True, travel_checks=True, share_avatars=True,
                              spaceno=74, world_table=table, tick_seconds=0.02)

    async def enter(self, client, number=1):
        rows = await client.login(f'test_user_{number:03d}')
        pid = rows[0]['id'] if rows else await client.create(f'离地测试{number}')
        await client.enter(pid)
        return self.server.world.players[client.entity.guid]

    async def move(self, client, xyz, yaw=YAW):
        await client.send(client.movement(*xyz, yaw=yaw, speed=0))
        await client.time_sync()

    async def pair(self, a, b):
        player = await self.enter(a)
        await self.move(a, GROUND)
        await self.enter(b, 2)
        for client in (a, b):
            await client.expect(9, pb.AoiGuid)
            await client.expect(12, pb.AreaCreateEntityMsg)
        return player

    async def jump(self, client, player, rise=1.25):
        async with player.lock:
            now = time.monotonic()
            player.air.begin(player, now)
            player.air.contact(player, False, now)
            self.assertTrue(player.air.active)
        x, y, z = player.actor.body.position
        await self.move(client, (x, y + rise, z), yaw=-0.75)
        self.assertAlmostEqual(player.actor.body.position[1], y + rise, places=4)

    def assert_saved(self, player, pos=GROUND, yaw=YAW):
        with closing(sqlite3.connect(self.config.database)) as db:
            row = db.execute('SELECT spaceno,pos_x,pos_y,pos_z,yaw FROM avatars WHERE id=?',
                             (player.session.char.id,)).fetchone()
        self.assertEqual(row, (74, *pos, yaw))

    async def test_peer_sees_height_and_periodic_save_and_disconnect_persist_position(self):
        self.config = replace(self.config, save_interval=0.02)
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.pair(a, b)
            await self.jump(a, player, 2.625)
            update, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual((update.guid, update.pos.y, update.dir.yaw),
                             (a.entity.guid, GROUND[1] + 2.625, -0.75))
            saved = asyncio.Event()
            save = self.server.db.save_positions

            async def observe_save(rows):
                await save(rows)
                saved.set()

            with patch.object(self.server.db, 'save_positions', observe_save):
                await asyncio.wait_for(saved.wait(), 2)
            self.assertTrue(player.air.active)
            self.assertEqual(player.air.on_land, False)
            self.assertEqual(self.server.counters['position_corrections'], 0)
            # Periodic save while airborne must persist the pre-takeoff ground height,
            # never the live mid-air position, and never pull the body back.
            self.assertEqual(player.actor.body.position[1], GROUND[1] + 2.625)
            snap = player.air.last_ground_pose
            self.assertIsNotNone(snap)
            self.assertAlmostEqual(snap.position[1], GROUND[1], places=4)
        await self.wait_empty()
        self.assert_saved(player, tuple(snap.position), snap.yaw)
        self.assertAlmostEqual(snap.position[1], GROUND[1], places=4)
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.map_no, 74)
            self.assertLess(math.dist(a.xyz, tuple(snap.position)), .001)
            self.assertLess(math.dist(tuple(snap.position), GROUND), .01)
        await self.wait_empty()

    async def test_shutdown_in_midair_and_fresh_server_login_restore_saved_position(self):
        async with Server(self.config) as self.server:
            a = await self.enterAsyncContext(self.client())
            player = await self.enter(a)
            await self.move(a, GROUND)
            await self.jump(a, player)
            air_pos, air_yaw = tuple(player.actor.body.position), player.actor.body.yaw
            snap = player.air.last_ground_pose
            self.assertGreater(air_pos[1], snap.position[1])
        await self.expect_closed(a)
        # Disconnect save in midair also persists the safe ground snapshot.
        self.assert_saved(player, tuple(snap.position), snap.yaw)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        await self.start()
        async with self.client() as b:
            fresh = await self.enter(b)
            self.assertFalse(fresh.air.active)
            self.assertEqual(b.map_no, 74)
            self.assertLess(math.dist(b.xyz, tuple(snap.position)), .001)
            self.assertAlmostEqual(b.xyz[1], GROUND[1], places=4)
        await self.wait_empty()

    async def test_timeout_does_not_pull_back_and_landing_resumes_walking(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            await self.move(a, GROUND)
            await self.jump(a, player)
            mid_pos = tuple(player.actor.body.position)
            async with player.lock:
                player.air.deadline = time.monotonic() - 1
            await asyncio.sleep(.1)
            await pump_time_sync(a)
            # Pure state timeout: airborne flags clear without touching XYZ.
            self.assertFalse(player.air.active)
            self.assertTrue(player.air.on_land)
            self.assertEqual(player.air.jump_state, 0)
            self.assertEqual(tuple(player.actor.body.position), mid_pos)
            self.assertEqual(self.server.counters['position_corrections'], 0)
            x, y, z = GROUND
            raised = (x, y + 0.375, z)
            await self.move(a, raised, yaw=-0.75)
            self.assertAlmostEqual(player.actor.body.position[1], raised[1], places=4)
            self.assertEqual(self.server.counters['rejected_moves'], 0)
            async with player.lock:
                player.air.contact(player, True, time.monotonic())
            self.assertFalse(player.air.active)
            self.assertTrue(player.air.on_land)
            await self.move(a, (x + 0.25, y, z), yaw=YAW)
            self.assertAlmostEqual(player.actor.body.position[0], x + 0.25, places=4)
            self.assertEqual(self.server.counters['position_corrections'], 0)
            self.assertEqual(self.server.counters['rejected_moves'], 0)
        await self.wait_empty()
        self.assert_saved(player, (x + 0.25, y, z), YAW)

    async def test_inflight_save_and_late_position_during_teleport(self):
        admin = Console((await self.start()).world)
        async with self.client() as a:
            player = await self.enter(a)
            await self.move(a, GROUND)
            await self.jump(a, player, 0.375)
            expected_old = (player.actor.body.position[0], player.actor.body.position[1],
                            player.actor.body.position[2])
            old = a.movement(*expected_old, yaw=-0.75)
            destination = (417., 58.125, 324.)
            entered, resume = asyncio.Event(), asyncio.Event()
            reply = player.session.reply

            async def delayed(*args):
                entered.set()
                await resume.wait()
                await reply(*args)

            async with asyncio.timeout(3), asyncio.TaskGroup() as group:
                with patch.object(player.session, 'reply', delayed):
                    transfer = group.create_task(admin.execute('@tp 417 58.125 324 0.25'))
                    await entered.wait()
                    try:
                        await a.send(old)
                        await self.server.db.save_positions(self.server.space.updates())
                        snap = player.air.last_ground_pose
                        self.assert_saved(player, tuple(snap.position), snap.yaw)
                        self.assertAlmostEqual(snap.position[1], GROUND[1], places=4)
                        self.assertTrue(player.air.active)
                    finally:
                        resume.set()
                    await transfer
            self.assertEqual(await a.correction(), (destination, 0.25))
            await a.time_sync()
            self.assertFalse(player.air.active)
            self.assertLess(math.dist(tuple(player.actor.body.position), destination), 1e-3)
            self.assertEqual(self.server.counters['rejected_moves'], 0)
            self.assertEqual(self.server.counters['position_corrections'], 0)
            await self.move(a, destination, yaw=0.25)
        await self.wait_empty()
        self.assert_saved(player, destination, 0.25)

    async def test_explicit_landing_and_poses_update_body_and_saved_ground(self):
        await self.start()
        for number, first_end in enumerate((True, False), 1):
            async with self.client() as a:
                player = await self.enter(a, number)
                await self.move(a, GROUND)
                await self.jump(a, player)
                target = (417., 58.125, 324.)
                if not first_end:
                    await self.move(a, target)
                async with player.lock:
                    self.assertTrue(player.air.contact(player, True, time.monotonic()))
                    self.assertFalse(player.air.land(player, time.monotonic(), land_cue=True))
                if first_end:
                    await self.move(a, target)
                self.assertFalse(player.air.active)
                self.assertTrue(player.air.on_land)
                await self.move(a, target)
                self.assertFalse(player.air.active)
                self.assertIs(player.actor.body, player.session.char)
                self.assertEqual(player.session.char.position, target)
                self.assertEqual(self.server.counters['position_corrections'], 0)
            await self.wait_empty()
            self.assert_saved(player, target)
    async def test_teleport_and_two_map_changes_cancel_flight_and_return_home(self):
        admin = Console((await self.start()).world)
        async with self.client() as a:
            player = await self.enter(a)
            await self.jump(a, player)
            outside = player.travel.limits.maximum[0] + 10.
            with self.assertRaises(MoveError):
                await admin.execute(f'@tp {outside} 60 324')
            self.assertTrue(player.air.active)
            await admin.execute('@tp 416.75 58.125 324 1.25')
            self.assertEqual(await a.correction(), (GROUND, YAW))
            self.assertFalse(player.air.active)
            await self.jump(a, player, 0.375)
            await admin.execute('@map 2104')
            self.assertFalse(player.air.active)
            self.assertEqual(await a.transferred(), 2104)
            await self.move(a, a.xyz, yaw=a.yaw)
            home_pos, home_yaw = tuple(player.session.char.position), player.session.char.yaw
            guest = player.actor.body
            await self.jump(a, player)
            async with player.lock:
                player.air.contact(player, True, time.monotonic())
                self.assertFalse(player.air.land(player, time.monotonic(), land_cue=True))
            target = (601.5, -140.25, 529.75)
            for _ in range(2):
                await self.move(a, target)
            self.assertEqual(guest.position, target)
            await self.jump(a, player, 0.375)
            self.assertTrue(player.air.active)
            await self.server.db.save_positions(self.server.space.updates())
            self.assert_saved(player, home_pos, home_yaw)
            await admin.execute('@map home')
            self.assertFalse(player.air.active)
            self.assertEqual(await a.transferred(), 74)
            await self.move(a, GROUND, yaw=YAW)
            self.assertEqual(tuple(player.actor.body.position), GROUND)
            await self.server.db.save_positions(self.server.space.updates())
            self.assertEqual(self.server.counters['position_corrections'], 0)
        await self.wait_empty()
        self.assert_saved(player, GROUND, YAW)
        self.assert_saved(player)
