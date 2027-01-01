"""TW 63.1.1.79 server-only draft. Loopback and per-test SQLite only."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.app import Server
from hjyy.gm import http
from hjyy.gm.security import CSRF_HEADER, SESSION_COOKIE, TOKEN_HEADER
from hjyy.services import kill_rewards
from tests.e2e.chapter_case import ChapterCase
from tests.e2e.support import OfflineTest
from tests.integration import test_ew9_cross_track_seams as seams
from tests.integration.test_gm_http import raw_http


class Shutdown(OfflineTest):
    async def test_drain_list_and_later_exception_preserved_in_order(self):
        app = Server(replace(self.config, framework=True, spaceno=74, catalog_items=True))
        failed = [OSError('checkpoint'), RuntimeError('participant')]
        later = OSError('journal')
        await app.__aenter__()
        with (patch.object(kill_rewards, 'drain', return_value=failed),
              patch.object(app.world.dungeons, 'shutdown', wraps=app.world.dungeons.shutdown) as dungeon,
              patch.object(app.logs, 'write', side_effect=later),
              self.assertRaises(ExceptionGroup) as group):
            await app.__aexit__(None, None, None)
        self.assertEqual(group.exception.exceptions, (*failed, later))
        dungeon.assert_awaited_once()
        self.assertIsNone(app.db.db)
        self.assertIsNone(app.db.checkpoints)
        self.assertTrue(all(h.stream is None for h in app.logs.handlers.values()))


class KillRestart(seams.CombatWire):
    async def test_unconfirmed_kill_is_reported_and_restart_reads_old_checkpoint(self):
        # Same TW encounter and hit point as EW9 KillWire. Fail *every* attempt,
        # including any shutdown retry, without changing the retry policy.
        peer, player, mob = await self.encounter(0, 6)
        await self.pause_ticks(player)
        previous = await self.stored(player)
        app = self.server
        commit = app.db.commit_properties

        async def fail_kill(draft, operation, *args, **kwargs):
            if operation.startswith('kill:'):
                raise OSError('checkpoint unavailable')
            return await commit(draft, operation, *args, **kwargs)

        with patch.object(app.db, 'commit_properties', fail_kill):
            mob.body.attrs['HP'] = 1
            await self.cast(peer, player, 606, mob.entity.wire_id)
            await self.cue(peer, player, 606, 60603, mob.entity.wire_id)
            await self.wait_empty()
            self.assertTrue(player.session.checkpoint_invalid)
            self.assertGreater(self.base(player)['gold'], previous['base'].get('gold', 0))
            self.assertEqual(await self.stored(player), previous)
            await peer.close()
            self.open_peers.remove(peer)
            with self.assertRaises(ExceptionGroup) as group:
                await self.stack.aclose()
        error, = group.exception.exceptions
        self.assertIsInstance(error, OSError)
        self.assertEqual(str(error), 'checkpoint unavailable')
        self.assertIsNone(app.db.db)
        self.assertIsNone(app.db.checkpoints)
        self.assertTrue(all(h.stream is None for h in app.logs.handlers.values()))
        await self.restart()
        self.assertEqual(await self.stored(player), previous)


class OfflineProfiles(ChapterCase):
    async def test_corrupt_creation_returns_empty_then_same_connection_can_query(self):
        self.config = replace(self.config, auto_chapter=False)
        await self.start()
        async with self.client() as other:
            target = await self.enter(other, 2)
            pid, key = other.entity.id, target.session.char.id
        await self.wait_empty()

        def corrupt(db):
            with db:
                db.execute('UPDATE avatars SET creation_data=? WHERE id=?', (b'\x80', key))

        await self.server.db.chat(corrupt)
        async with self.client() as viewer:
            await self.enter(viewer)
            host = self.config.server_id
            await self.named(viewer, 'query_player_info', pid=pid, callback_id=1, hostnum=host)
            self.assertEqual(await self.packet(viewer, 'rpc_helper_from_server'), [1, {}])
            gap = ('local_query', 'query_player_info', 'profile_decode_error')
            self.assertEqual(self.server.gaps.counts[gap], 1)
            await self.named(viewer, 'query_players_info', pids=[pid], callback_id=2, hostnum=host)
            cid, records = await self.packet(viewer, 'rpc_helper_from_server')
            self.assertEqual((cid, set(records)), (2, {pid.decode()}))
            self.assertNotIn('gold', records[pid.decode()]['base'])


class WebMethods(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = SimpleNamespace(set_gm_endpoint=Mock(), live=False, mode='offline',
                                       overview=AsyncMock(return_value={}), festivals=AsyncMock(return_value={}),
                                       run_action=AsyncMock(return_value={'ok': True}),
                                       run_command=AsyncMock(return_value={'ok': True}),
                                       festival_action=AsyncMock(return_value={'ok': True}))
        self.gm = await self.enterAsyncContext(http.GmServer(self.service, port=0))
        session = self.gm.auth.issue_session()
        self.cookie = {'Cookie': f'{SESSION_COOKIE}={session.session_id}'}
        self.write = {**self.cookie, CSRF_HEADER: session.csrf_token}
        self.token = {TOKEN_HEADER: self.gm.auth.launch_token}

    async def request(self, method, path, headers, expected, body=b'{}'):
        status, response, data = await raw_http(self.gm.port, method, '/api/' + path,
                                                headers=headers, body=body)
        self.assertEqual(status, expected, (method, path, data))
        if method == 'HEAD':
            self.assertEqual(data, b'')
        return response

    async def test_only_authenticated_post_reaches_each_writer(self):
        for path, write in [('action', self.service.run_action), ('command', self.service.run_command),
                            ('festivals', self.service.festival_action)]:
            with self.subTest(path=path):
                for method in ('GET', 'HEAD'):
                    await self.request(method, path, self.cookie, 200 if path == 'festivals' else 405)
                for method in ('PUT', 'DELETE', 'OPTIONS', 'PATCH', 'post'):
                    await self.request(method, path, self.write, 405)
                for headers, status in (({}, 401), (self.cookie, 403),
                                        ({**self.cookie, CSRF_HEADER: 'invalid'}, 403),
                                        ({**self.write, 'Origin': 'null'}, 403),
                                        ({**self.token, 'Origin': 'null'}, 403)):
                    await self.request('POST', path, headers, status)
                write.assert_not_awaited()
                await self.request('POST', path, self.write, 200)
                await self.request('POST', path, self.token, 200)
                self.assertEqual(write.await_count, 2)
        self.assertEqual(self.service.festivals.await_count, 2)

    async def test_head_metadata_login_and_read_only_routes(self):
        for path in ('overview', 'session'):
            await self.request('HEAD', path, {}, 401)
            headers = await self.request('HEAD', path, self.cookie, 200)
            get = await self.request('GET', path, self.cookie, 200)
            self.assertEqual(headers['content-length'], get['content-length'])
            await self.request('POST', path, self.write, 405)
        for method in ('HEAD', 'GET', 'PUT'):
            headers = await self.request(method, 'login', self.write, 405)
            self.assertEqual(headers['allow'], 'POST')
            self.assertNotIn('set-cookie', headers)
        await self.request('POST', 'login', {}, 401, b'{"token":true}')

    async def test_stalled_stream_close_aborts_under_its_own_deadline(self):
        reader = asyncio.StreamReader()
        reader.feed_eof()
        writer = Mock(wait_closed=AsyncMock(side_effect=asyncio.Event().wait))
        with patch.object(http, 'CLOSE_TIMEOUT', .01):
            async with asyncio.timeout(1):
                await self.gm._handle(reader, writer)
        writer.close.assert_called_once()
        writer.transport.abort.assert_called_once()
