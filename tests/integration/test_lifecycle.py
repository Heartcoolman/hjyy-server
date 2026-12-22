"""Local shutdown, timers, log hygiene and protocol boundary tests."""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.config import Config
from hjyy.services.local_auth import local_uid
from tests.e2e.support import OfflineTest
from tests.simulator.protocol import game_frame, rpc_frame


class LocalIdentity(unittest.TestCase):
    def test_exact_test_identity_and_server_type(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Config.for_test(root)
            with self.assertRaises(ValueError):
                replace(config, users='test_user_001')
            invalid = root / 'invalid.toml'
            invalid.write_text('users = "test_user_001"')
            with self.assertRaises(ValueError):
                Config.load(invalid, root)
            auth = {'authjson': '{"uid":"test_user_001"}'}
            self.assertIsNone(local_uid(auth, {}, 1001.0, config))


class Lifecycle(OfflineTest):
    async def test_server_shutdown_with_active_clients(self):
        async with asyncio.timeout(5):
            async with Server(self.config) as self.server:
                c = await self.enterAsyncContext(self.client())
                idle = await self.enterAsyncContext(self.client())
                await c.login()
                pid = await c.create()
                await c.enter(pid)
                await c.send(c.movement(4.5, -2.5, 88))
                await c.time_sync()
                self.assertEqual(self.server.snapshot()['sessions'], 2)
            await self.expect_closed(c)
            await self.expect_closed(idle)
            await self.wait_empty()
            self.assertFalse({t.get_name() for t in asyncio.all_tasks()} &
                             {'gate-session', 'gate-writer', 'save-positions'})
            with closing(sqlite3.connect(self.config.database)) as db:
                self.assertEqual(db.execute('SELECT pos_x,pos_y,pos_z FROM avatars').fetchone(),
                                 (4.5, -2.5, 88))

    async def test_periodic_save_before_disconnect(self):
        self.config = replace(self.config, save_interval=0.02)
        await self.start()
        async with self.client() as c:
            await c.login()
            await c.enter(await c.create())
            await c.send(c.movement(6.5, 0, 0))
            await c.time_sync()
            with closing(sqlite3.connect(self.config.database)) as db:
                async with asyncio.timeout(3):
                    while db.execute('SELECT pos_x FROM avatars').fetchone()[0] != 6.5:
                        await asyncio.sleep(0.01)
            self.assertEqual(self.server.snapshot()['online'], 1)

    async def test_handshake_and_idle_timeout_cleanup(self):
        self.config = replace(self.config, handshake_timeout=0.25, idle_timeout=0.15)
        await self.start()
        async with self.client() as c:
            await self.expect_closed(c)
        async with self.client() as c:
            await c.connect()
            await self.expect_closed(c)
        await self.wait_empty()
        self.assertEqual(self.server.snapshot()['counters']['rejected_sessions'], 2)

    async def test_old_account_cannot_address_avatar(self):
        await self.start()
        async with self.client() as c:
            await c.login()
            account = c.entity
            await c.enter(await c.create())
            await c.heartbeat()
            await c.send(rpc_frame(account, 'time_sync', 0.0))
            await self.expect_closed(c)
        await self.wait_empty()
        self.assertEqual(self.server.snapshot()['counters']['time_syncs'], 0)
        row = json.loads((self.root / 'logs' / 'errors.log').read_text())
        self.assertNotIn('rpc_index', row)

    async def test_rejected_game_call_records_bounded_signature_without_values(self):
        await self.start()
        async with self.client() as c:
            await c.login()
            await c.enter(await c.create())
            await c.call('time_sync', 0.0, 'HIDDEN-VALUE')
            await self.expect_closed(c)
        await self.wait_empty()
        lines = (self.root / 'logs' / 'errors.log').read_text()
        self.assertNotIn('HIDDEN-VALUE', lines)
        row = json.loads(lines)
        self.assertEqual(row['event'], 'reject')
        self.assertEqual(row['rpc_name'], 'time_sync')
        self.assertEqual((row['positional_count'], row['keyword_count']), (2, 0))
        self.assertEqual(row['arguments'], ['float', 'bytes'])
        self.assertIn('validate_arity', [fun for fun, _ in row['stack']])

    async def test_known_but_unhandled_method_aggregates_without_payload(self):
        await self.start()
        async with self.client() as c:
            await c.login()
            for _ in range(6):
                await c.call(1752834338, 'HIDDEN-VALUE')
            await c.account_heartbeat()
        await self.wait_empty()
        logs = self.root / 'logs'
        self.assertNotIn('HIDDEN-VALUE', ''.join(p.read_text() for p in logs.iterdir()))
        records = [json.loads(line) for line in (logs / 'unknown_rpc.jsonl').read_text().splitlines()]
        self.assertEqual([r['occurrence_count'] for r in records], [1, 2, 4])
        self.assertEqual(records[0]['rpc_name'], 'remove_player')
        self.assertEqual(self.server.snapshot()['counters']['unknown_rpc'], 6)

    async def test_android_explicit_position_without_guid_and_direction_only(self):
        self.config = replace(self.config, id_format='base64', spawn=(3., 4., 5.), yaw=1.5)
        await self.start()
        async with self.client() as c:
            await c.login()
            pid = await c.create()
            await c.enter(pid)
            for info in (
                pb.PositionInfo(pos=pb.Position(x=5, y=6, z=7), dir=pb.Direction(yaw=1.0),
                                sextra=b'LOCAL', stamp=37),
                pb.PositionInfo(pos=pb.Position(x=0, z=4)),
                pb.PositionInfo(dir=pb.Direction(yaw=0.25)),
            ):
                await c.send(game_frame(7, pb.ForwardPosInfo(entityid=c.entity.id, pos=info)))
            await c.time_sync()
            state = self.server.snapshot()
            self.assertEqual(state['counters']['moves'], 3)
            self.assertEqual(state['positions'][pid], (0., 6., 4.))
        await self.wait_empty()
        async with self.client() as c:
            await c.login()
            await c.enter(pid)
            self.assertEqual((c.xyz, c.yaw), ((0., 6., 4.), 0.25))
        await self.wait_empty()

    async def test_optional_ids_cannot_contradict_owner_or_erase_position(self):
        self.config = replace(self.config, spawn=(2., 5., 7.))
        await self.start()
        async with self.client() as c:
            await c.login()
            pid = await c.create()
            await c.enter(pid)
            pos = pb.Position(x=5, y=6, z=7)
            cases = (pb.PositionInfo(pos=pos, guid=0), pb.PositionInfo(pos=pos, eid=b'wrong'),
                     pb.PositionInfo(pos=pos, eid=b''), pb.PositionInfo(pos=pb.Position(y=0)),
                     pb.PositionInfo(), pb.PositionInfo(posxyz=b'12345'),
                     pb.PositionInfo(pos=pos, speed=-1), pb.PositionInfo(dir=pb.Direction(yaw=float('nan'))))
            for info in cases:
                await c.send(game_frame(7, pb.ForwardPosInfo(entityid=c.entity.id, pos=info)))
            await c.send(game_frame(7, pb.ForwardPosInfo(entityid=b'other', pos=pb.PositionInfo(pos=pos))))
            await c.time_sync()
            state = self.server.snapshot()
            self.assertEqual(state['counters']['rejected_moves'], len(cases) + 1)
            self.assertEqual(state['positions'][pid], c.xyz)
        await self.wait_empty()

    async def test_position_and_guid_must_refer_to_current_entity(self):
        await self.start()
        async with self.client() as c:
            await c.login()
            pid = await c.create()
            await c.enter(pid)
            pos = pb.PositionInfo(pos=pb.Position(x=3, y=6, z=-8), guid=c.entity.guid)
            for eid, guid in ((b'wrong', c.entity.guid), (c.entity.id, c.entity.guid + 1)):
                pos.guid = guid
                await c.send(game_frame(7, pb.ForwardPosInfo(entityid=eid, pos=pos)))
            await c.time_sync()
            state = self.server.snapshot()
            self.assertEqual(state['counters']['rejected_moves'], 2)
            self.assertEqual(state['positions'][pid], c.xyz)
