"""Check independent client constants and watchdogs with no server imports."""

import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock

from generated import common_pb2 as pb
from tests.simulator.client import SimulatedClient
from tests.simulator.protocol import frame, game_frame, prop, read_prop


class SimulatorChecks(unittest.IsolatedAsyncioTestCase):
    def test_fixed_vectors(self):
        vectors = Path(__file__).parents[1] / 'fixtures/protocol_vectors/m0.json'
        samples = {k: bytes.fromhex(v) for k, v in json.loads(vectors.read_text()).items()}
        self.assertEqual(frame(0, b''), samples['seed_request'])
        pos = pb.ForwardPosInfo(entityid=b'0123456789ab')
        self.assertEqual(game_frame(7, pos), samples['position_envelope'])
        for key, expected in [('hotfix_arguments', [[]]), ('no_arguments', [])]:
            with self.subTest(key):
                self.assertEqual(prop(expected).SerializeToString(), samples[key])
                self.assertEqual(read_prop(pb.PropItem.FromString(samples[key])), expected)

    async def test_both_player_watchdogs(self):
        for missing, state in [('become_player', 'wait_become_player'),
                               ('on_teleport_in', 'wait_teleport')]:
            with self.subTest(missing):
                c = SimulatedClient(0, None)
                self.assertEqual((c.activation_timeout, c.teleport_timeout), (5, 5))
                # Use shorter deadlines only for these deliberately missing responses.
                c.activation_timeout = c.teleport_timeout = 0.02
                c.state = 'select'
                c.entity = pb.AreaCreateEntityMsg(id=b'x' * 12)
                c.call = AsyncMock()
                c.expect = AsyncMock(return_value=pb.EntityInfo(id=c.entity.id))
                c._new_entity = AsyncMock()

                async def scripted(name, count):
                    if name == missing:
                        await asyncio.Event().wait()
                    return []

                c._receive_rpc = scripted
                async with asyncio.timeout(1):
                    with self.assertRaises(TimeoutError):
                        await c.enter(c.entity.id.hex())
                self.assertEqual(c.state, state)
                self.assertFalse(c.inspace)
