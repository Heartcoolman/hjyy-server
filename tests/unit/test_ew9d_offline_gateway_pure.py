"""TW 63.1.1.79, server-only draft. No client, archive or existing database."""
import asyncio
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from hjyy.entities.avatar_members import imp_chat
from hjyy.gateway.session import FRAME_BYTE_LIMIT, FRAME_QUEUE_LIMIT, FrameQueue
from hjyy.protocol import prop_codec as codec
from hjyy.protocol.entity_id import new_id
from hjyy.services import client_hotfix
from hjyy.storage import database, friends
from hjyy.transport.connection import Connection
from tests.unit import test_wave1e_offline as offline


class OfflineAdapters(unittest.TestCase):
    def setUp(self):
        h = self.h = offline.LoginV3()
        h.setUp()
        self.network = Mock(side_effect=AssertionError('external method called'))
        service = type(h.service)
        service._hjyy_profiles_v5 = True
        for name in client_hotfix.OFFLINE_QUERIES:
            setattr(service, name, self.network)
        module = ModuleType('hexm.common.util.uwsgi_helper')
        h.modules[module.__name__] = module

        class Common:
            path = '/storage/'
            _hjyy_stall_v3 = True
            post_to_uwsgi = self.network

        class Http(Common):
            _hjyy_offline_v2 = _hjyy_cloth_v3 = True
            post_to_uwsgi = self.network

        module.UwsgiHelper = Common
        h.http.UwsgiHttpHelper = Http
        self.helpers = Common(), Http()

    def test_v5_upgrade_blocks_unverified_envelopes_and_both_http_helpers(self):
        h = self.h
        h.apply_patch()
        h.apply_patch()
        callback = Mock()
        h.service.get_players_info_by_pids({}, [], callback)
        for helper in self.helpers:
            helper.post_to_uwsgi('find_one', {}, callback)
            helper.post_to_uwsgi('unlisted', {}, callback)
            helper.post_to_uwsgi(None, [], callback)
        self.helpers[1].post_to_uwsgi('update_one', {}, callback, force=True)
        self.network.assert_not_called()
        callback.assert_not_called()
        self.assertEqual(h.config._hjyy_offline_gaps,
                         dict(UwsgiHelper=3, UwsgiHttpHelper=4, get_players_info_by_pids=1))

    def test_rejections_complete_once_and_reinstall_obeys_changed_snapshot(self):
        h = self.h
        h.apply_patch()
        callback = Mock()
        service, pids = h.service, [b'valid']
        service.query_players_info_hostnum_pid({1: pids, 2: pids}, callback=callback)
        service.http_query_players_info(pids, callback, use_td=True)
        service.http_query_players_info(pids, callback, hostnum=None)
        service.query_player_info(b'invalid', callback)
        service.query_players_info(pids * (friends.PROFILE_LIMIT + 1), callback)
        service.query_players_fields_info(pids, {}, callback)
        service.query_players_info(callback=callback)
        service.query_player_info(None, None)
        routes = dict(imp_chat.ROUTES)
        routes['query_players_info'] = replace(routes['query_players_info'], keywords=())
        h.content = client_hotfix.entries(SimpleNamespace(catalog_items=True), routes)[0]['content']
        h.apply_patch()
        service.http_query_players_info(pids, callback)
        self.assertEqual(callback.call_args_list, [call({})] * 8)
        self.network.assert_not_called()
        h.net.call_server.assert_not_called()
        service.query_player_info(pids[0], callback)
        h.net.call_server.assert_called_once_with('query_player_info', pid=pids[0],
                                                callback=h.checked_callback(callback),
                                                hostnum=h.merged.hefu_dest.return_value)


class Budgets(unittest.TestCase):
    def test_wide_list_dictionary_and_split_subtrees_share_one_budget(self):
        huge = codec.encode([None] * (codec.MAX_ELEMENTS + 1))
        for kind in (codec.LIST, codec.DICT):
            huge.oper = kind
            with self.assertRaisesRegex(ValueError, 'element limit'):
                codec.decode(huge)
        with patch.object(codec, 'MAX_ELEMENTS', 8):
            self.assertEqual(codec.decode_args(codec.encode_args(([0, 1],), {'other': [2, 3, 4]})),
                             ([[0, 1]], {'other': [2, 3, 4]}))
            with self.assertRaisesRegex(ValueError, 'element limit'):
                codec.decode_args(codec.encode_args(([0, 1],), {'other': [2, 3, 4, 5]}))

    def test_large_nested_snapshot_round_trip(self):
        snapshot = {k: [dict(index=i, count=i, entries=[i, i]) for i in range(1000)]
                    for k in range(12)}
        self.assertEqual(codec.decode(codec.encode(snapshot)), snapshot)

    def test_one_public_projection_for_ordered_batch(self):
        ids = [new_id() for _ in range(4)]
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.execute('CREATE TABLE avatars(id, nickname, level, school, body_type, server_id, remove_ts)')
            db.executemany('INSERT INTO avatars VALUES (?, ?, 1, 1, 1, ?, ?)',
                           [(pid, str(i), 1 + (i == 2), int(i == 3)) for i, pid in enumerate(ids)])
            calls = []
            db.set_trace_callback(calls.append)
            rows = friends.profiles(db, 1, [*reversed(ids), ids[0]])
            self.assertEqual(list(rows), [ids[1], ids[0]])
            self.assertNotIn('id', rows[ids[0]])
            self.assertEqual(friends.profiles(db, 1, []), {})
            with self.assertRaises(ValueError):
                friends.profiles(db, 1, [ids[0]] * (friends.PROFILE_LIMIT + 1))
            self.assertEqual(len(calls), 1)
            self.assertIn(' IN (', calls[0])


class AsyncLimits(unittest.IsolatedAsyncioTestCase):
    async def test_byte_backpressure_resumes_in_order_and_retains_frame_cap(self):
        queue = FrameQueue(18)
        self.assertEqual(FrameQueue(2 * FRAME_BYTE_LIMIT).byte_limit, FRAME_BYTE_LIMIT)
        self.assertEqual(queue.maxsize, FRAME_QUEUE_LIMIT)
        first, second = (1., 1, b'abc'), (2., 2, b'def')
        await queue.put(first)
        await queue.put(second)
        self.assertEqual(queue.queued_bytes, 18)
        with self.assertRaises(asyncio.QueueFull):
            queue.put_nowait(first)
        pending = asyncio.create_task(queue.put(first))
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        self.assertEqual(await queue.get(), first)
        await asyncio.wait_for(pending, 1)
        self.assertEqual([await queue.get(), await queue.get()], [second, first])
        self.assertEqual(queue.queued_bytes, 0)
        with self.assertRaises(ValueError):
            await queue.put((1., 1, bytes(13)))
        queue.put_nowait((1., 1, bytes(12)))
        blocked = asyncio.create_task(queue.put(second))
        await asyncio.sleep(0)
        queue.shutdown(immediate=True)
        with self.assertRaises(asyncio.QueueShutDown):
            await asyncio.wait_for(blocked, 1)
        self.assertEqual(queue.queued_bytes, 0)

    async def test_drain_deadline_aborts_all_pending_senders(self):
        writer = Mock(drain=AsyncMock(side_effect=asyncio.Event().wait), wait_closed=AsyncMock())
        conn = Connection(asyncio.StreamReader(), writer, drain_timeout=.01)
        async with asyncio.timeout(1):
            errors = await asyncio.gather(conn.send(1, b'a'), conn.send(2, b'b'), return_exceptions=True)
            self.assertTrue(all(isinstance(e, ConnectionError) for e in errors))
            writer.transport.abort.assert_called_once()
            self.assertEqual((conn._pending_bytes, conn._pending_frames), (0, 0))
            await conn.close()

    async def test_close_deadline_is_independent_and_shared_by_shutdown_and_cleanup(self):
        writer = Mock(wait_closed=AsyncMock(side_effect=asyncio.Event().wait))
        conn = Connection(asyncio.StreamReader(), writer, close_timeout=.01)
        async with asyncio.timeout(1):
            await asyncio.gather(conn.close(), conn.close())
        writer.wait_closed.assert_awaited_once()
        writer.transport.abort.assert_called_once()

    async def test_worker_wait_measurement_includes_nested_failures_and_resets(self):
        db = database.Database(Path(':memory:'))
        self.addAsyncCleanup(db.close)
        clock = Mock()
        clock.monotonic.side_effect = [1., 1.25, 2., 2.5]
        with patch.object(database, 'time', clock):
            self.assertEqual(await db._run(int, '1'), 1)
            clock.monotonic.assert_not_called()
            with database.measure_wait() as outer:
                await db._run(int, '2')
                self.assertEqual(outer[0], .25)
                with self.assertRaises(ValueError), database.measure_wait() as inner:
                    await db._run(int, 'bad')
                self.assertEqual(inner[0], .5)
                self.assertEqual(outer[0], .75)
            await db._run(int, '3')
            self.assertEqual(clock.monotonic.call_count, 4)
