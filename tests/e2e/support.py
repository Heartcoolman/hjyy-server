import asyncio
from pathlib import Path
import tempfile
import unittest

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.config import Config
from tests.simulator.client import SimulatedClient


class OfflineTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = Config.for_test(self.root)

    async def start(self):
        self.server = await self.enterAsyncContext(Server(self.config))
        return self.server

    def client(self):
        return SimulatedClient(self.server.port, self.server.public_key, self.config.id_format)

    async def wait_empty(self):
        async with asyncio.timeout(5):
            while self.server.snapshot()['sessions']:
                await asyncio.sleep(0.005)
        self.assertEqual(self.server.snapshot()['online'], 0)

    async def expect_closed(self, client):
        async with asyncio.timeout(3):
            try:
                while True:
                    _, msg = await client.receive({11: pb.AreaMessage})
                    self.fail(f'unexpected server reply before close: {msg.method.index}')
            except EOFError:
                pass
            except (ConnectionResetError, asyncio.IncompleteReadError):
                pass
