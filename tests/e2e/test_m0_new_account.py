from contextlib import closing
from dataclasses import replace
import sqlite3

from .support import OfflineTest


class NewAccount(OfflineTest):
    async def test_new_account_enters_and_moves(self):
        self.config = replace(self.config, spawn=(11.25, -4.5, 8.75), yaw=0.25, spaceno=77)
        server = await self.start()
        async with self.client() as c:
            self.assertEqual(await c.login(), [])
            await c.account_heartbeat()
            pid = await c.create()
            self.assertEqual(len(pid), 24)
            self.assertEqual(c.avatars[0]['level'], 1)
            self.assertEqual(c.avatars[0]['school'], 1)
            self.assertEqual(c.avatars[0]['remove_ts'], 0)
            # A separate SQLite reader must see the committed role before player_login.
            with closing(sqlite3.connect(self.config.database.as_uri() + '?mode=ro', uri=True)) as db:
                row = db.execute('SELECT id,nickname FROM avatars').fetchone()
                self.assertEqual(row, (bytes.fromhex(pid), '少侠测试'))
            await c.enter(pid)
            self.assertLess(c.activation_seconds, 1.0, 'PlayerAvatar.become_player')
            self.assertLess(c.teleport_seconds, 1.0, 'on_teleport_in')
            self.assertEqual((c.state, c.inspace), ('game', True))
            self.assertEqual(c.properties['hostnum'], self.config.server_id)
            self.assertEqual(c.properties['base']['nickname'], '少侠测试'.encode())
            self.assertEqual(c.properties['base']['school'], 1)
            self.assertEqual(c.properties['base']['level'], 1)
            self.assertEqual(c.properties['appearance'], c.avatars[0]['appearance'])
            self.assertEqual((c.map_no, c.xyz, c.yaw),
                             (self.config.spaceno, self.config.spawn, self.config.yaw))
            self.assertEqual(c.history, [0, 1, 2, 12, 11, 11, 11, 11, 11, 4, 12, 11, 11])
            self.assertEqual(c.calls, ['become_player', 'rpc_hotfix', 'show_player',
                                       'heart_bit_callback', 'show_player',
                                       'become_player', 'on_teleport_in'])
            await c.time_sync()
            await c.heartbeat()
            await c.send(c.movement(3, 4, 5))
            await c.time_sync()  # Ordered response also proves the previous updates were handled.
            snapshot = server.snapshot()
            self.assertEqual(snapshot['positions'][pid], (3, 4, 5))
            self.assertEqual(snapshot['counters']['avatar_heartbeats'], 1)
            self.assertEqual(snapshot['counters']['time_syncs'], 2)
            self.assertEqual(snapshot['counters']['moves'], 1)
            self.assertEqual(snapshot['online'], 1)
        await self.wait_empty()

    async def test_alternate_id_format(self):
        self.config = replace(self.config, id_format='base64')
        await self.start()
        async with self.client() as c:
            await c.login()
            pid = await c.create()
            self.assertEqual(len(pid), 16)
            await c.enter(pid, remix=True)
            self.assertEqual(c.entity.id, pid.encode())
            await c.time_sync()
        await self.wait_empty()
