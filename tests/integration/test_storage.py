"""Run the real migration and worker in a disposable local database."""

import asyncio
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest

from hjyy.config import Config, ROOT
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services.character import build_character, listing
from hjyy.services.local_auth import local_uid
from hjyy.storage.database import Database, DuplicateName


class LocalConfigTests(unittest.TestCase):
    def setUp(self):
        self.config = Config.for_test(Path('.'))

    def test_loopback_only(self):
        self.assertEqual(self.config.port, 0)
        local = Config.load(ROOT / 'config/local.toml', Path('.'))
        self.assertEqual((local.host, self.config.host), ('127.0.0.1', '127.0.0.1'))
        for address in ('0.0.0.0', '::', '192.0.2.1', '', 'example.invalid'):
            with self.subTest(host=address), self.assertRaises(ValueError):
                replace(self.config, host=address)

    def test_only_configured_test_users_on_requested_server(self):
        uid = 'test_user_001'
        login = {'authjson': b'{"uid":"test_user_001"}', '37wanpc': {}}
        server = self.config.server_id
        self.assertEqual(local_uid(login, {}, server, self.config), uid)
        self.assertIsNone(local_uid(login, {}, server + 1, self.config))
        self.assertIsNone(local_uid(login, [], server, self.config))
        for payload in ('{"uid":"unknown"}', '[]', '{', b'\xff', ' ' * 4097, None):
            self.assertIsNone(local_uid({'authjson': payload}, {}, server, self.config))

    def test_creation_validation(self):
        for invalid in ({'school': 0}, {'body_type': -1}, {'nickname': '   '},
                        {'nickname': b'\xff'}, {'appearance': []}, {'hair': bytes(256 * 1024)}):
            with self.subTest(field=next(iter(invalid))), self.assertRaises(ValueError):
                build_character({'nickname': '少侠', 'school': 1, **invalid}, self.config)


class StorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Config.for_test(Path(temp.name))
        self.server = self.config.server_id
        self.db = Database(self.config.database)
        self.addAsyncCleanup(self.close_db)
        await self.db.open()
        self.a, self.b = await asyncio.gather(*(self.db.login(u) for u in self.config.users[:2]))
        self.assertNotEqual(self.a, self.b)

    async def close_db(self):
        await self.db.close()

    def character(self, name, **fields):
        return build_character({'nickname': name, 'school': 1, **fields}, self.config)

    async def test_concurrent_login_and_nickname_conflict(self):
        ids = await asyncio.gather(*(self.db.login(self.config.users[0]) for _ in range(8)))
        self.assertEqual(set(ids), {self.a})
        # Both spellings normalize to the same NFC nickname.
        outcomes = await asyncio.gather(
            self.db.create(self.a, self.server, *self.character(' E\u0301 ')),
            self.db.create(self.b, self.server, *self.character('É')),
            return_exceptions=True,
        )
        self.assertCountEqual([type(outcome) for outcome in outcomes], [type(None), DuplicateName])
        first, second = await asyncio.gather(*(self.db.characters(u, self.server) for u in (self.a, self.b)))
        self.assertEqual([char.nickname for char in first + second], ['É'])
        await self.db.create(self.b, self.server + 1, *self.character('É'))

    async def test_account_and_server_isolation(self):
        char, data = self.character('甲')
        await self.db.create(self.a, self.server, char, data)
        self.assertEqual(await self.db.select(self.a, self.server, char.id), char)
        for account, server in ((self.b, self.server), (self.a, self.server + 1)):
            self.assertEqual(await self.db.characters(account, server), [])
            self.assertIsNone(await self.db.select(account, server, char.id))
        self.assertIsNone(await self.db.select(self.a, self.server, new_id()))

    async def test_drafts_survive_restart_and_duplicate_name_rollback(self):
        draft = {'face_info': b'\x00\xff', 'parts': [1, 2]}
        await self.db.save_face_draft(self.a, self.server, draft, '甲')
        await self.db.save_face_draft(self.a, self.server + 1, {}, '乙')
        await self.db.save_face_draft(self.b, self.server, {}, '丙')
        await self.db.create(self.b, self.server, *self.character('甲'))
        with self.assertRaises(DuplicateName):
            await self.db.create(self.a, self.server, *self.character('甲'))
        await self.db.close()
        self.db = Database(self.config.database)
        await self.db.open()
        self.assertEqual(await self.db.face_draft(self.a, self.server),
                         {'face_data': draft, 'nickname': '甲'})
        self.assertEqual((await self.db.face_draft(self.b, self.server))['nickname'], '丙')
        await self.db.create(self.a, self.server + 1, *self.character('乙'))
        self.assertEqual(await self.db.face_draft(self.a, self.server + 1),
                         {'face_data': {}, 'nickname': ''})
        self.assertEqual((await self.db.face_draft(self.a, self.server))['face_data'], draft)

    async def test_restart_preserves_binary_appearance_and_location(self):
        appearance = {'face_info': b'\xff\x00\x82', 'cloth': [1, 0], 'hair': {b'\x80': b'\xfe'}}
        char, data = self.character('少侠'.encode(), **appearance)
        await self.db.create(self.a, self.server, char, data)
        await self.db.save_positions([(1.5, 2.5, -3.5, 0.75, char.id)])
        await self.db.close()
        self.db = Database(self.config.database)
        await self.db.open()
        self.assertEqual(await self.db.login(self.config.users[0]), self.a)
        restored = await self.db.select(self.a, self.server, char.id)
        self.assertEqual(restored, replace(char, position=(1.5, 2.5, -3.5), yaw=0.75))
        self.assertEqual(restored.appearance, appearance)
        for codec in (IdCodec(), IdCodec('base64')):
            preview = listing(restored, codec, {char.id})
            self.assertEqual(codec.parse(preview['id']), char.id)
            self.assertEqual(preview['online'], 1)
            self.assertEqual(listing(restored, codec, set())['online'], 0)

    async def test_failed_write_rolls_back_whole_batch_and_worker_recovers(self):
        char, data = self.character('乙')
        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.create(new_id(), self.server, char, data)
        await self.db.create(self.a, self.server, char, data)
        valid = (1.0, 2.0, 3.0, 4.0, char.id)
        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.save_positions([valid, (None, 0, 0, 0, char.id)])
        self.assertEqual(await self.db.select(self.a, self.server, char.id), char)
        await self.db.save_positions([valid])
        self.assertEqual((await self.db.select(self.a, self.server, char.id)).position, valid[:3])
