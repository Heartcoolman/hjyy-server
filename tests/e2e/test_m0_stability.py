import asyncio

from .support import OfflineTest


class Stability(OfflineTest):
    async def test_reference_timers_for_ten_virtual_minutes(self):
        server = await self.start()
        async with self.client() as c:
            await c.login()
            await c.enter(await c.create())
            await c.advance(0)
            self.assertEqual(server.snapshot()['counters']['time_syncs'], 1)
            await c.advance(600)
            counters = server.snapshot()['counters']
            self.assertEqual(counters['time_syncs'], 3)  # 0, 300, 600 seconds
            self.assertEqual(counters['avatar_heartbeats'], 10)  # 1, 61, ..., 541 seconds
        await self.wait_empty()

    async def test_concurrent_streams_1000_moves_each(self):
        server = await self.start()
        barrier = asyncio.Barrier(10)

        async def play(number):
            async with self.client() as c:
                await c.login(f'test_user_{number:03d}')
                pid = await c.create(f'少侠{number}')
                await c.enter(pid)
                await barrier.wait()
                self.assertEqual(server.snapshot()['online'], 10)
                await barrier.wait()
                for offset in range(0, 1000, 25):
                    # Coalesce real nested frames while retaining the client's zlib state.
                    await c.send(b''.join(c.movement(number, 1, index / 8)
                                          for index in range(offset, offset + 25)))
                    await asyncio.sleep(0)
                await c.heartbeat()
                await c.time_sync()
                self.assertEqual(server.snapshot()['positions'][pid], (number, 1, 999 / 8))

        async with asyncio.timeout(60), asyncio.TaskGroup() as group:
            for n in range(1, 11):
                group.create_task(play(n))
        await self.wait_empty()
        self.assertEqual(server.snapshot()['counters']['moves'], 10_000)

    async def test_100_fresh_logins_and_logouts(self):
        server = await self.start()
        async with asyncio.timeout(60):
            for i in range(100):
                async with self.client() as c:
                    rows = await c.login()
                    if i == 0:
                        pid = await c.create()
                    else:
                        self.assertEqual([row['id'] for row in rows], [pid])
                    await c.enter(pid)
                    await c.heartbeat()
                    await c.time_sync()
                await self.wait_empty()
        self.assertEqual(server.snapshot()['counters']['avatar_heartbeats'], 100)
