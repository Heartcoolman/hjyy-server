"""Jump state is driven directly. Movement, visibility and relogin use loopback."""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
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
            self.assertTrue(player.air.begin(player, now))
            player.air.contact(player, False, now)
        x, y, z = player.actor.body.position
        await self.move(client, (x, y + rise, z), yaw=-0.75)
        self.assertAlmostEqual(player.actor.body.position[1], y + rise, places=4)

    def assert_saved(self, player, pos=GROUND, yaw=YAW):
        with closing(sqlite3.connect(self.config.database)) as db:
            row = db.execute('SELECT spaceno,pos_x,pos_y,pos_z,yaw FROM avatars WHERE id=?',
                             (player.session.char.id,)).fetchone()
        self.assertEqual(row, (74, *pos, yaw))

    async def test_peer_sees_height_but_periodic_save_and_disconnect_keep_ground(self):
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
            self.assert_saved(player)
        await self.wait_empty()
        self.assert_saved(player)
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual((a.map_no, a.xyz, a.yaw), (74, GROUND, YAW))
        await self.wait_empty()

    async def test_shutdown_in_midair_and_fresh_server_login_use_last_ground(self):
        async with Server(self.config) as self.server:
            a = await self.enterAsyncContext(self.client())
            player = await self.enter(a)
            await self.move(a, GROUND)
            await self.jump(a, player)
        await self.expect_closed(a)
        self.assert_saved(player)
        await self.start()
        async with self.client() as b:
            fresh = await self.enter(b)
            self.assertFalse(fresh.air.active)
            self.assertEqual((b.map_no, b.xyz, b.yaw), (74, GROUND, YAW))
        await self.wait_empty()

    async def test_timeout_corrects_owner_and_peer_then_walking_resumes(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.pair(a, b)
            await self.jump(a, player)
            await b.expect(8, pb.AoiInfo)
            async with player.lock:
                player.air.deadline = time.monotonic() - 1
            self.assertEqual(await a.correction(), (GROUND, YAW))
            restored, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual((restored.pos.y, restored.dir.yaw, restored.speed),
                             (GROUND[1], YAW, 0))
            # The late height is inside the post-correction distance allowance.
            x, y, z = GROUND
            await a.send(a.movement(x, y + 0.375, z))
            self.assertEqual(await a.correction(), (GROUND, YAW))
            await self.move(a, (x + 0.25, y, z))
            walk, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual((walk.pos.x, walk.pos.y), (x + 0.25, y))
            self.assertEqual(self.server.counters['rejected_moves'], 1)
        await self.wait_empty()
        self.assert_saved(player, (x + 0.25, y, z))

    async def test_inflight_save_and_late_position_during_teleport(self):
        admin = Console((await self.start()).world)
        async with self.client() as a:
            player = await self.enter(a)
            await self.move(a, GROUND)
            await self.jump(a, player, 0.375)
            old = a.movement(*player.actor.body.position, yaw=-0.75)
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
                        self.assert_saved(player)
                        self.assertTrue(player.air.active)
                    finally:
                        resume.set()
                    await transfer
            # The queued frame is within 0.5 units of the new position. The
            # jump guard must still reject it after the transfer lock opens.
            for _ in range(2):
                self.assertEqual(await a.correction(), (destination, 0.25))
            await a.time_sync()
            self.assertFalse(player.air.active)
            self.assertEqual(self.server.counters['rejected_moves'], 1)
        await self.wait_empty()
        self.assert_saved(player, destination, 0.25)

    async def test_landing_before_or_after_first_sample_requires_two_explicit_heights(self):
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
                    player.air.contact(player, True, time.monotonic())
                    self.assertFalse(player.air.land(player, time.monotonic(), land_cue=True))
                if first_end:
                    await self.move(a, target)
                absent = pb.PositionInfo(pos=pb.Position(x=target[0], z=target[2]))
                await a.send(game_frame(7, pb.ForwardPosInfo(entityid=a.entity.id, pos=absent)))
                await a.time_sync()
                self.assertTrue(player.air.active)
                self.assertEqual(player.session.char.position, GROUND)
                await self.move(a, target)
                self.assertFalse(player.air.active)
                self.assertIs(player.actor.body, player.session.char)
                self.assertEqual(player.session.char.position, target)
            await self.wait_empty()
            self.assert_saved(player, target)

    async def test_teleport_and_two_map_changes_cancel_flight_without_saving_guest(self):
        admin = Console((await self.start()).world)
        async with self.client() as a:
            player = await self.enter(a)
            await self.jump(a, player)
            with self.assertRaises(MoveError):
                await admin.execute('@tp 490 60 324')
            self.assertTrue(player.air.active)
            await admin.execute('@tp 416.75 58.125 324 1.25')
            self.assertEqual(await a.correction(), (GROUND, YAW))
            self.assertFalse(player.air.active)
            await self.jump(a, player, 0.375)
            await admin.execute('@map 2104')
            self.assertFalse(player.air.active)
            self.assertEqual(await a.transferred(), 2104)
            await self.move(a, a.xyz, yaw=a.yaw)
            guest = player.actor.body
            await self.jump(a, player)
            async with player.lock:
                player.air.contact(player, True, time.monotonic())
                self.assertFalse(player.air.land(player, time.monotonic(), land_cue=True))
            target = (601.5, -140.25, 529.75)
            for _ in range(2):
                await self.move(a, target)
            self.assertIs(player.actor.body, guest)
            self.assertEqual(guest.position, target)
            await self.jump(a, player, 0.375)
            await self.server.db.save_positions(self.server.space.updates())
            self.assert_saved(player)
            await admin.execute('@map home')
            self.assertFalse(player.air.active)
            self.assertEqual(await a.transferred(), 74)
            self.assertEqual((a.xyz, a.yaw), (GROUND, YAW))
            await self.move(a, a.xyz, yaw=a.yaw)
            self.assertIs(player.actor.body, player.session.char)
        await self.wait_empty()
        self.assert_saved(player)
