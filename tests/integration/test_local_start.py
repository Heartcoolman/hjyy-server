"""The public checkout starts from empty storage, without any emulator files."""
import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from hjyy.app import Server
from hjyy.config import Config, ROOT
from hjyy.gateway.handshake import local_pair
from hjyy.services.tw_export import SUPPLEMENTS, catalog_files
from tests.simulator.__main__ import visit


class LocalStart(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_login_and_persistent_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            asyncio.get_running_loop().slow_callback_duration = 10
            cfg = replace(Config.load(ROOT / 'config/local.toml', Path(tmp)), port=0)
            expected = catalog_files(extra=SUPPLEMENTS, m2=True)
            results = []
            for _ in range(2):
                async with Server(cfg, local_pair(cfg.runtime / 'keys')) as app:
                    self.assertEqual(app.world.tw.rows.keys(), expected.keys())
                    self.assertEqual(len(app.rpc_catalog.by_name), 6787)
                    self.assertEqual(app.listener.sockets[0].getsockname()[0], '127.0.0.1')
                    results.append(await visit(app.port, app.public_key, cfg.id_format, cfg.users[0]))
            self.assertEqual(results[0], results[1])
            self.assertEqual(results[0][1], cfg.spaceno)
            self.assertIsInstance(results[0][2], int)
