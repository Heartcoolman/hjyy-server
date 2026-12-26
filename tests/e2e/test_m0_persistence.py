from hjyy.app import Server
from .support import OfflineTest


class Restart(OfflineTest):
    async def test_shutdown_restart_loads_last_position(self):
        async with Server(self.config) as self.server:
            async with self.client() as c:
                await c.login()
                pid = await c.create()
                await c.enter(pid)
                await c.send(c.movement(12.5, -1.25, 7.75))
                await c.time_sync()
            await self.wait_empty()
        async with Server(self.config) as self.server:
            async with self.client() as new:
                self.assertEqual(await new.login(), c.avatars)
                await new.enter(pid)
                self.assertEqual(new.xyz, (12.5, -1.25, 7.75))
                self.assertAlmostEqual(new.yaw, 0.5)
                await new.time_sync()
            await self.wait_empty()
