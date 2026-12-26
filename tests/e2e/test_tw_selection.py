import base64
from dataclasses import replace

from hjyy.app import Server
from .support import OfflineTest


class TWClient(OfflineTest):
    async def test_tw_selection_new_and_existing_character(self):
        for mode in ('raw', 'base64'):
            self.config = replace(self.config, id_format=mode)
            async with Server(self.config) as self.server:
                async with self.client() as c:
                    rows = await c.login()
                    self.assertEqual(len(base64.b64decode(c.client_id, validate=True)), 12)
                    if mode == 'raw':
                        self.assertEqual(rows, [])
                        await c.call('create_player', dict(nickname='云梦', school=3, body_type=1))
                        self.assertEqual(await c.login_error(), 're_char')
                        await c.call('create_player', dict(nickname='云梦', school=3, body_type=0,
                                                         face_info_version=2, hair=13,
                                                         appearance={'face': 21}))
                        await c._show_players()
                    self.assertEqual(len(c.avatars), 1)
                    row, = c.avatars
                    self.assertEqual((row['school'], row['body_type']), (3, 0))
                    self.assertEqual(row['face_info_version'], 2)
                    self.assertEqual(row['appearance']['hair'], 13)
                    self.assertEqual(row['appearance']['face'], 21)
                    await c.enter(row['id'])
                    self.assertEqual(c.properties['base']['face_info_version'], 2)
                    self.assertEqual(c.properties['base']['body_type'], 0)
                await self.wait_empty()

    async def test_old_raw_connection_id_with_base64_entities(self):
        self.config = replace(self.config, id_format='base64')
        await self.start()
        async with self.client() as c:
            await c.handshake(bytes(range(12)))
            await c._new_entity(b'Account')
            self.assertEqual(len(c.entity.id), 16)
        await self.wait_empty()
