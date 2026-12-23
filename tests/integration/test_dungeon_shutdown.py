import asyncio
from dataclasses import replace

from hjyy.app import Server
from tests.e2e.support import OfflineTest


class DungeonShutdown(OfflineTest):
    async def test_shutdown_waits_for_loop_and_jobs_before_closing_db(self):
        events = []
        running = asyncio.Event()

        async def job():
            try:
                running.set()
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                events.append('job stopped')
                manager._schedule_coro(late_job())

        async def late_job():
            events.append('late job ran')

        async with Server(replace(self.config, framework=True, spaceno=74, catalog_items=True)) as server:
            manager = server.world.dungeons
            manager.ensure_loop()
            loop = manager._loop_task
            manager._schedule_coro(job())
            await running.wait()
            close = server.db.close

            async def record_close():
                events.append(('close', loop.cancelled()))
                await close()

            server.db.close = record_close
        await manager.shutdown()
        manager.ensure_loop()
        await asyncio.sleep(0)
        self.assertEqual(events, ['job stopped', ('close', True)])
        self.assertIsNone(manager._loop_task)
        self.assertFalse(manager._jobs)
