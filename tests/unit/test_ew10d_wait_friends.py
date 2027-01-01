"""Task-local SQLite wait measurements and bounded public profile scans."""
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import threading
import unittest
from unittest.mock import Mock, patch

from hjyy.protocol.entity_id import new_id
from hjyy.storage import database, friends


class TaskWait(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = database.Database(Path(':memory:'))
        self.addAsyncCleanup(self.db.close)
        self.clock = self.enterContext(patch.object(database, 'time')).monotonic

    async def test_parent_without_queries_excludes_concurrent_children(self):
        async def child():
            with database.measure_wait() as elapsed:
                await self.db._run(int, '1')
            return elapsed[0]

        self.clock.side_effect = [1., 2., 3., 4.]
        with database.measure_wait() as parent:
            first, second, plain = await asyncio.gather(child(), child(), self.db._run(int, '3'))
            # The worker can finish before or after the second submission.
            self.assertGreater(first, 0.)
            self.assertGreater(second, 0.)
            self.assertEqual(plain, 3)
            self.assertEqual(parent[0], 0.)
        self.assertEqual(self.clock.call_count, 4)

    async def blocked(self, nested):
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), threading.Event()
        self.addCleanup(release.set)

        def wait():
            loop.call_soon_threadsafe(started.set)
            if not release.wait(3):
                raise TimeoutError('worker not released')

        async def query():
            if not nested:
                return await self.db._run(wait)
            with database.measure_wait() as child:
                await self.db._run(wait)
            return child[0]

        task = asyncio.create_task(query())
        await asyncio.wait_for(started.wait(), 2)
        return task, release

    async def test_late_worker_cannot_change_exited_parent(self):
        self.clock.side_effect = [1., 1.5]
        for nested in (False, True):
            with self.subTest(nested=nested):
                with database.measure_wait() as parent:
                    task, release = await self.blocked(nested)
                self.assertEqual(parent[0], 0.)
                release.set()
                self.assertEqual(await task, .5 if nested else None)
                self.assertEqual(parent[0], 0.)

    async def test_cancelled_child_wait_does_not_charge_parent(self):
        self.clock.side_effect = [1., 1.5, 2., 2.25]
        with database.measure_wait() as parent:
            task, release = await self.blocked(True)
            task.cancel()
            try:
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
            self.assertEqual(parent[0], 0.)
            await self.db._run(int, '1')
        self.assertEqual(parent[0], .25)

    async def test_same_task_three_levels_roll_up_once_on_exception(self):
        self.clock.side_effect = [1., 1.5, 2., 2.25, 3., 3.125]
        with database.measure_wait() as outer:
            await self.db._run(int, '1')
            with database.measure_wait() as middle:
                await self.db._run(int, '2')
                with self.assertRaises(ValueError), database.measure_wait() as inner:
                    await self.db._run(int, 'bad')
                self.assertEqual(inner[0], .125)
            self.assertEqual(middle[0], .375)
        self.assertEqual(outer[0], .875)
        self.assertIsNone(database._WAIT_ACCUM.get())


class Batches(unittest.TestCase):
    def test_chunk_limit_order_visibility_and_request_budget(self):
        ids = [new_id() for _ in range(friends.PROFILE_LIMIT)]
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.execute('CREATE TABLE avatars(id, nickname, level, school, body_type, server_id, remove_ts)')
            db.executemany('INSERT INTO avatars (id, server_id, remove_ts) VALUES (?, ?, ?)',
                           [(pid, 1 + (i == 250), int(i == 500)) for i, pid in enumerate(ids)])
            db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 251)
            reader = Mock(wraps=db)
            rows = friends.profiles(reader, 1, [*reversed(ids[1:]), ids[1]])
            self.assertEqual(list(rows), [pid for pid in reversed(ids[1:]) if pid not in (ids[250], ids[500])])
            self.assertTrue(all(set(row) == {'nickname', 'level', 'school', 'body_type', 'server_hostnum'}
                                for row in rows.values()))
            self.assertEqual([len(c.args[1]) - 1 for c in reader.execute.call_args_list], [250, 250, 11])
            with self.assertRaises(ValueError):
                friends.profiles(reader, 1, [ids[0]] * (friends.PROFILE_LIMIT + 1))
            self.assertEqual(reader.execute.call_count, 3)
