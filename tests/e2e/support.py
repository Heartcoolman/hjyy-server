import asyncio
from datetime import datetime, time as clock_time
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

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

    def use_lunjian_window(self):
        """Keep matchmaking inside today's TW challenge window, even at midnight."""
        from hjyy.services import day_play, lunjian, lunjian_match

        tw = self.world.tw
        row = lunjian.config(tw)
        day = day_play.game_day(tw, time.time())
        begin, end = (datetime.combine(day, clock_time(*row[key]), lunjian.TW).timestamp()
                      for key in ('begin_time', 'end_time'))
        clock = SimpleNamespace(time=lambda: (begin + end) / 2, monotonic=time.monotonic)
        self.enterContext(patch.object(lunjian_match, 'time', clock))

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
