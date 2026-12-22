from .support import OfflineTest


class ExistingAccount(OfflineTest):
    async def test_fresh_session_multiple_roles(self):
        await self.start()
        async with self.client() as first:
            await first.login()
            a = await first.create('花间客')
            b = await first.create('石中玉')
            await first.enter(a)
        await self.wait_empty()
        async with self.client() as second:
            rows = await second.login()
            self.assertEqual([r['id'] for r in rows], [a, b])
            self.assertEqual([r['nickname'] for r in rows], ['花间客', '石中玉'])
            await second.enter(b)
            self.assertNotEqual(second.entity.id, first.entity.id)
            await second.heartbeat()
            await second.time_sync()
        await self.wait_empty()

    async def test_online_character_cannot_enter_twice(self):
        server = await self.start()
        async with self.client() as a, self.client() as b:
            await a.login()
            pid = await a.create()
            await a.enter(pid)
            rows = await b.login()
            self.assertEqual(rows[0]['online'], 1)
            await b.call('player_login', pid)
            self.assertEqual(await b.login_error(), 'already_online')
            self.assertEqual(server.snapshot()['online'], 1)
            await a.time_sync()
            await b.account_heartbeat()
        await self.wait_empty()
