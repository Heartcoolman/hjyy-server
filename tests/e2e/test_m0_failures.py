import json
import math
import os

from generated import client_gate_pb2 as gate
from tests.simulator.protocol import frame
from .support import OfflineTest


class Failures(OfflineTest):
    async def test_invalid_seed_and_missing_required_field(self):
        await self.start()
        async with self.client() as c:
            await c.handshake(os.urandom(12), wrong_seed=True)
            await self.expect_closed(c)
        async with self.client() as c:
            await c.send(frame(0, b''))
            await c.expect(0, gate.SessionSeed)
            await c.send(frame(1, b''))  # No EncryptString.encryptstr.
            await self.expect_closed(c)
        await self.wait_empty()

    async def test_wrong_compression_and_out_of_order_login(self):
        await self.start()
        async with self.client() as c:
            await c.connect()
            c.zip = None
            await c.send(b'not-zlib')
            await self.expect_closed(c)
        async with self.client() as c:
            await c.connect()
            await c.call('sdk_login', {'authjson': json.dumps({'uid': 'test_user_001'})}, {}, 1001)
            await self.expect_closed(c)
        await self.wait_empty()

    async def test_local_identity_and_character_ownership(self):
        await self.start()
        async with self.client() as c:
            await c.connect()
            await c.check_version()
            self.assertTrue(await c.authenticate('not_a_local_user', rejected=True))
            self.assertEqual(await c.authenticate('test_user_001'), [])
            pid = await c.create()
            self.assertEqual(await c.create(rejected=True), 're_nickname')
            await c.call('player_login', '00' * 12)
            self.assertTrue(await c.login_error())
            await c.account_heartbeat()
        await self.wait_empty()
        async with self.client() as c:
            self.assertEqual(await c.login('test_user_002'), [])
            await c.call('player_login', pid)
            self.assertTrue(await c.login_error())
            own = await c.create('独行')
            await c.enter(own)
        await self.wait_empty()

    async def test_invalid_moves_and_unknown_methods_preserve_session(self):
        server = await self.start()
        async with self.client() as c:
            await c.login()
            await c.send(c.movement(1, 2, 3))  # No PlayerAvatar yet.
            await c.call(2147483646, {'authjson': 'PRIVATE-TEST-ONLY'}, [0, '测试'])
            await c.account_heartbeat()
            pid = await c.create()
            await c.enter(pid)
            await c.send(c.movement(4, 5, 6))
            for bad in (math.nan, math.inf):
                await c.send(c.movement(0, bad, 7))
            await c.time_sync()
            stats = server.snapshot()
            self.assertEqual(stats['counters']['rejected_moves'], 3)
            self.assertEqual(stats['counters']['moves'], 1)
            self.assertEqual(stats['positions'][pid], (4, 5, 6))
            self.assertEqual(stats['counters']['unknown_rpc'], 1)
        await self.wait_empty()
        raw = (self.root / 'logs/unknown_rpc.jsonl').read_text()
        self.assertIn('2147483646', raw)
        self.assertNotIn('PRIVATE-TEST-ONLY', raw)
        self.assertTrue(all(isinstance(json.loads(row), dict) for row in raw.splitlines()))
