"""TW 63.1.1.79 server-only draft. Loopback RPC/HTTP, disposable SQLite only."""
import asyncio
from dataclasses import replace
import json
import sqlite3
from unittest.mock import patch

from hjyy.app import Server
from hjyy.entities.avatar_members.imp_local_queries import NOT_OPEN
from hjyy.gm import GmServer, GmService
from hjyy.gm.security import TOKEN_HEADER
from hjyy.protocol.entity_id import new_id
from hjyy.services import kill_rewards
from hjyy.services.console import Console
from hjyy.storage import friends
from hjyy.storage.database import Database
from scripts import serve_lab
from tests.e2e.chapter_case import ChapterCase
from tests.e2e.support import OfflineTest
from tests.e2e.test_android_local import android_identity
from tests.integration.test_gm_http import raw_http


class LocalQueries(ChapterCase):
    async def test_native_callback_errors_then_success_on_same_connection(self):
        self.config = replace(self.config, auto_chapter=False)
        await self.start()
        async with self.client() as c:
            await c.connect()
            await c.check_version()
            await c.authenticate_identity(android_identity(self.config.users[0]))
            await c.enter(await c.create('踏青'))
            player = self.world.players[c.entity.guid]
            self.assertFalse(player.session.is_simulator)
            host, pid = self.config.server_id, c.entity.id
            missing = self.server.codec.wire(new_id())
            helper = 'rpc_helper_from_server'
            for i, (name, values) in enumerate((
                ('query_player_info', dict(pid=b'bad', hostnum=host)),
                ('query_player_info', dict(pid=missing, hostnum=host)),
                ('query_player_info', dict(pid=pid, hostnum=host+1)),
                ('query_player_info', dict(hostnum=host)),
                ('query_players_info', dict(pids=pid, hostnum=host)),
                ('query_players_fields_info', dict(pids=[pid], hostnum=host, fields={})),
                ('query_players_info', dict(pids=[pid] * (friends.PROFILE_LIMIT + 1), hostnum=host)),
            ), 1):
                with self.subTest(name=name, case=i):
                    await self.named(c, name, callback_id=i, **values)
                    self.assertEqual(await self.packet(c, helper), [i, {}])
            for args in ((1,), ()):
                await self.call(c, 'rpc_get_next_guild_competition_info', *args)
                self.assertEqual(await self.packet(c, 'rpc_get_next_guild_competition_info_back'), [{}])
            for args in ((0, 2), (None, 1), (0,)):
                await self.call(c, 'rpc_formation_get_all_benefit_event', *args)
                self.assertEqual(await self.packet(c, 'rpc_formation_operation_back'), [11, NOT_OPEN, {}])
            # An invalid callback ID cannot complete someone else's request.
            await self.named(c, 'query_player_info', pid=pid, hostnum=host, callback_id=b'bad')
            with patch.object(friends, 'profiles', side_effect=sqlite3.OperationalError('busy')):
                await self.named(c, 'query_players_info', pids=[pid], hostnum=host, callback_id=8)
                self.assertEqual(await self.packet(c, helper), [8, {}])
            # This must complete even while another task holds the owner's lock.
            async with player.lock, asyncio.timeout(2):
                await self.named(c, 'query_players_info', pids=[pid] * friends.PROFILE_LIMIT,
                                 hostnum=host, callback_id=9)
                callback, records = await self.packet(c, helper)
            self.assertEqual((callback, set(records)), (9, {pid.decode()}))
            self.assertNotIn('gold', records[pid.decode()]['base'])
            reasons = {key[2] for key in self.server.gaps.counts if key[0] == 'local_query'}
            self.assertTrue({'invalid_callback', 'invalid_target', 'invalid_request', 'invalid_host',
                             'storage_unavailable', 'unknown_target', 'batch_limit'} <= reasons)


class PureLab(ChapterCase):
    def setUp(self):
        super().setUp()
        self.lab = self.root.resolve() / 'HJYY-Dev'
        keys = self.lab / 'server/keys'
        keys.mkdir(parents=True)
        for name in ('private.pem', 'public.pem'):
            (keys / name).touch()
        (self.lab / 'emulator.toml').write_text(
            'users=["test_user_001"]\nport=19001\nspaceno=74\nid_format="base64"\n')

    def config_for(self, resume=None, **options):
        cfg, _ = serve_lab.lab_config(self.lab, False, catalog_fresh=resume is None,
                                      catalog_resume=resume, **options)
        return replace(cfg, port=0)

    def test_resume_without_switches_cannot_inherit_new_trial_defaults(self):
        for pure in (True, False):
            cfg = self.config_for(pure=pure)
            cfg.database.parent.mkdir()
            cfg.database.touch()
            path = cfg.runtime / '.lab-switches.json'
            saved = json.loads(path.read_text())
            self.assertEqual(saved['mode'], 'pure' if pure else 'trial')
            self.assertEqual(self.config_for(cfg.runtime.name), cfg)
            if pure:
                with self.assertRaises(ValueError):
                    replace(cfg, trial_charge_enabled=True)
                path.write_text(json.dumps(dict(saved, trial_charge=True)))
                with self.assertRaises(ValueError):
                    self.config_for(cfg.runtime.name)
                saved.pop('mode')
                path.write_text(json.dumps(saved))
                self.assertEqual(self.config_for(cfg.runtime.name), cfg)
            path.unlink()
            resumed = self.config_for(cfg.runtime.name)
            self.assertEqual(resumed.runtime_mode, 'pure')
            self.assertFalse(any(serve_lab.trial_settings(resumed).values()))
            with self.assertRaises(ValueError):
                self.config_for(cfg.runtime.name, trial_charge=True)

    async def test_pure_terminal_web_and_mail_read_only_with_timer_health(self):
        self.config = self.config_for(pure=True)
        await self.start()
        console = Console(self.world, test_inventory=True, test_balances=True, test_actions=True,
                          chat_controls=True, test_settlement=True)
        self.assertFalse(any((console.test_inventory, console.test_actions, console.test_balances,
                              console.chat_controls, console.test_settlement)))
        svc = GmService(app=self.server, console=console, mode='catalog-resume', repo_root=self.root)
        async with self.client() as c, GmServer(svc, port=0) as gm:
            player = await self.enter(c)
            guid, pid = player.actor.guid, player.session.char.id
            revision = player.actor.properties.revision
            for command in ('@lv 2', '@fixture gold 1', '@gm 1', '@trade lost', '@chapter interrupt lost',
                            '@reload tables', '@festival publish', f'@as {guid} @exp 1'):
                with self.assertRaises(PermissionError):
                    await console.execute(command)
            self.assertIsNone(player.session.trade_probe)
            self.assertIsNone(player.session.lab_console)
            self.assertEqual((await console.execute('@dump'))['level'], 1)
            headers = {TOKEN_HEADER: gm.auth.launch_token, 'Content-Type': 'application/json'}
            for endpoint, payload in (
                ('action', dict(action='preset_growth_lab', guid=guid)),
                ('action', dict(action='outfit_grant_suit', guid=guid)),
                ('action', dict(action='fixture', guid=guid, currency='gold', amount=1)),
                ('command', dict(line=f'@as {guid} @hp 1')),
                ('festivals', dict(action='publish')),
            ):
                status, _, body = await raw_http(gm.port, 'POST', '/api/' + endpoint, headers=headers,
                                                 body=json.dumps(payload).encode())
                self.assertEqual(status, 400, body)
                self.assertIn('纯净模式', json.loads(body)['error'])
            self.assertFalse((await svc.festivals())['writable'])
            self.assertTrue((await svc.run_action(dict(action='chapter_status', guid=guid)))['ok'])
            with self.assertRaises(ValueError):
                await svc.send_mail(pid, '受限', '受限')
            browser = GmService(db_path=self.config.database, repo_root=self.root)
            with self.assertRaises(PermissionError):
                await browser.send_mail(pid, '受限', '受限')
            self.assertFalse(await svc.list_emails(pid))
            self.assertEqual(revision, player.actor.properties.revision)
            self.assertFalse(await self.server.db.chat(lambda db: db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='gm_batches'").fetchone()))

            attempts, blocked = 0, asyncio.Event()

            async def tick():
                nonlocal attempts
                attempts += 1
                if attempts in (2, 3):
                    raise OSError('unavailable')
                if attempts == 4:
                    blocked.set()
                    await asyncio.Event().wait()

            timer = asyncio.create_task(self.server.periodic('probe', .01, tick, immediate=True))
            try:
                await asyncio.wait_for(blocked.wait(), 2)
                status, _, body = await raw_http(gm.port, 'GET', '/api/overview', headers=headers)
                self.assertEqual(status, 200, body)
                data = json.loads(body)['data']
                self.assertEqual((data['runtime_mode'], data['writable']), ('pure', False))
                result = data['timers']['probe']
                self.assertEqual(result, (await console.execute('@status'))['timers']['probe'])
                self.assertEqual((result['alive'], result['failures'], result['last_error']),
                                 (True, 2, 'OSError'))
                self.assertIsNotNone(result['last_success'])
            finally:
                timer.cancel()
                await asyncio.gather(timer, return_exceptions=True)
            self.assertFalse((await console.execute('@status'))['timers']['probe']['alive'])


class ShutdownAndStorage(OfflineTest):
    async def test_failed_rewards_and_stop_log_do_not_skip_dungeons_db_or_journal(self):
        app = Server(replace(self.config, framework=True, spaceno=74, catalog_items=True))
        await app.__aenter__()
        with (patch.object(kill_rewards, 'drain', side_effect=OSError('checkpoint')),
              patch.object(app.world.piaomiaolu, 'shutdown', wraps=app.world.piaomiaolu.shutdown) as tower,
              patch.object(app.world.dungeons, 'shutdown', wraps=app.world.dungeons.shutdown) as dungeon,
              patch.object(app.logs, 'write', side_effect=OSError('journal')),
              patch.object(app.logs, 'close', wraps=app.logs.close) as logs):
            with self.assertRaises(ExceptionGroup) as errors:
                await app.__aexit__(None, None, None)
        self.assertEqual([str(e) for e in errors.exception.exceptions], ['checkpoint', 'journal'])
        tower.assert_awaited_once()
        dungeon.assert_awaited_once()
        logs.assert_called_once()
        self.assertFalse(any(status['alive'] for status in app.timer_status().values()))
        self.assertIsNone(app.db.db)
        self.assertIsNone(app.db.checkpoints)
        self.assertTrue(all(handler.stream is None for handler in app.logs.handlers.values()))

    async def test_both_connections_reject_orphans_and_use_same_busy_timeout(self):
        db = Database(self.config.database)
        self.addAsyncCleanup(db.close)
        await db.open()
        await db.enable_properties()

        def check(conn):
            self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
            conn.executescript('CREATE TEMP TABLE parent(id INTEGER PRIMARY KEY);'
                               'CREATE TEMP TABLE child(pid INTEGER REFERENCES parent(id));')
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute('INSERT INTO child VALUES (1)')
            conn.rollback()
            return conn.execute('PRAGMA busy_timeout').fetchone()[0]

        main = await db.chat(check)
        self.assertGreater(main, 0)
        self.assertEqual(main, await db._run(check, db.checkpoints.db))
