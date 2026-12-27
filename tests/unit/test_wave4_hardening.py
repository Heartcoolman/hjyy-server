"""Local-only startup and session error handling, with disposable runtime paths."""
import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hjyy.app import Server
from hjyy.config import Config, ROOT
from hjyy.gm import GmService
from hjyy.services import tw_contracts, tw_export
from scripts.serve_lab import lab_config


class FailingSession:
    rpc_shape = {}

    def __init__(self, error):
        self.error = error

    async def run(self):
        raise self.error

    async def cleanup(self):
        pass

    def log(self, stream, **fields):
        pass


class Hardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.config = replace(Config.load(ROOT / 'config/local.toml', self.root), port=0)
        self.export = self.root / 'hjyy-server-research/exported_tw_data'
        self.m2 = self.export / 'm2de_supplement'
        self.lab = self.root / 'runtime/HJYY-Dev'
        self.group = self.lab / tw_export.SUPPLEMENTS[-1].name
        for module in (tw_contracts, tw_export):
            self.enterContext(patch.multiple(module, EXPORT=self.export, M2DE=self.m2))
        self.enterContext(patch.object(tw_export, 'SUPPLEMENTS', (self.group,)))

    async def test_recent_exceptions_bounded_but_counter_includes_evictions(self):
        server = Server(self.config)
        with self.assertRaises(ExceptionGroup) as caught:
            async with server:
                for error in [EOFError(), ValueError(), *(RuntimeError(i) for i in range(300))]:
                    session = FailingSession(error)
                    server._sessions[session] = asyncio.current_task()
                    await server._serve(session)
        self.assertFalse(server._sessions)
        self.assertEqual(server.counters['rejected_sessions'], 1)
        self.assertEqual(server.snapshot()['counters']['unexpected_errors'], 300)
        self.assertEqual([e.args[0] for e in server._errors], list(range(44, 300)))
        self.assertEqual(caught.exception.exceptions, tuple(server._errors))

    async def test_local_toml_starts_without_research_or_supplements(self):
        self.assertFalse(self.config.exported_world)
        async with Server(self.config) as server:
            self.assertTrue(server.listener.is_serving())
            self.assertIsNone(server.rpc_catalog)
            self.assertIsNone(server.world)
        self.assertFalse(self.export.exists())
        self.assertFalse(self.lab.exists())

    async def check_missing(self, path):
        server = Server(replace(self.config, framework=True, catalog_items=True, spaceno=74))
        with self.assertRaises(tw_export.MissingTwData) as failed:
            async with server:
                self.fail('Started with incomplete TW data')
        self.assertIn(str(path), str(failed.exception))
        self.assertFalse(self.config.database.exists())
        self.assertFalse(hasattr(server, 'listener'))
        service = GmService(mode='offline', repo_root=self.root)
        with self.assertRaises(tw_export.MissingTwData) as gm:
            await service.get_catalog()
        self.assertIn(str(path), str(gm.exception))
        with self.assertRaises(tw_export.MissingTwData) as lab:
            lab_config(self.lab, False, catalog_fresh=True)
        self.assertIn(str(path), str(lab.exception))
        self.assertFalse(self.lab.exists())

    async def test_missing_research_directory_and_empty_export(self):
        await self.check_missing(self.export)
        self.export.mkdir(parents=True)
        await self.check_missing(self.export / 'tables')

    async def test_missing_supplement_is_reported_before_any_table_is_read(self):
        # Unreadable as JSON on purpose. Only the directory layout is relevant.
        for folder in (self.export, self.m2):
            (folder / 'tables').mkdir(parents=True)
            (folder / 'exported_tables_manifest.json').touch()
        await self.check_missing(self.group)

    async def test_server_names_missing_rpc_catalog_before_loading_routes(self):
        for folder in (self.export, self.m2, self.group):
            (folder / 'tables').mkdir(parents=True)
            (folder / 'exported_tables_manifest.json').touch()
        with self.assertRaises(tw_export.MissingTwData) as failed:
            async with Server(replace(self.config, framework=True, spaceno=74)):
                self.fail('Started without a client RPC catalog')
        self.assertIn(str(self.export / 'rpc_catalog_full.json'), str(failed.exception))
