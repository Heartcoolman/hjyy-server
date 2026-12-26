"""The Android development client sends a separate test identity dictionary."""
from dataclasses import replace
import json
from pathlib import Path
import unittest

from hjyy.config import Config
from hjyy.services.local_auth import local_uid
from tests.simulator.protocol import read_prop
from .support import OfflineTest


def android_identity(uid='test_user_001'):
    return {'authjson': json.dumps({'sdkuid': uid}),
            '37wanpc': {'uid': uid, 'channel': 'dev_local'}}


class AndroidIdentity(unittest.TestCase):
    def setUp(self):
        self.cfg = Config.for_test(Path('.'))

    def test_accept_only_matching_local_fields(self):
        auth = android_identity()
        self.assertEqual(local_uid(auth, {}, 1001, self.cfg), 'test_user_001')
        self.assertIsNone(local_uid(auth, {}, 1002, self.cfg))
        self.assertIsNone(local_uid(android_identity('unknown'), {}, 1001, self.cfg))
        for bad in (None, [], {}, {'uid': 'test_user_001'},
                    {'channel': 'dev_local', 'uid': 'test_user_002'},
                    {'channel': 'dev_local', 'uid': b'\xff'},
                    {'channel': 'other', 'uid': 'test_user_001'}):
            with self.subTest(bad=bad):
                self.assertIsNone(local_uid({**auth, '37wanpc': bad}, {}, 1001, self.cfg))

    def test_reject_ambiguous_or_missing_identity(self):
        for payload in ('{"uid":"test_user_001","sdkuid":"test_user_001"}',
                        '{"sdkuid":"other","sdkuid":"test_user_001"}',
                        '{"uid":"other","uid":"test_user_001"}',
                        '{"uid":"test_user_001"}', '{"sdkuid":[]}', '{}',
                        json.dumps({'sdkuid': chr(0xd800)})):
            auth = {**android_identity(), 'authjson': payload}
            self.assertIsNone(local_uid(auth, {}, 1001, self.cfg))


class AndroidLogin(OfflineTest):
    async def test_select_face_only_for_current_owner(self):
        from tests.simulator.client import CHARACTER
        self.config = replace(self.config, id_format='base64')
        await self.start()
        face = b'\xff\x00face'
        async with self.client() as c:
            await c.login()
            await c.call('create_player', dict(CHARACTER, nickname='江南客', face_info=face))
            await c._show_players()
            pid = c.avatars[0]['id']
            await c.call('face_info_fetch_avatar_data', pid)
            self.assertEqual(await c._receive_rpc('face_info_fetch_avatar_data_back', 1),
                             [{'_id': pid.encode(), 'face_data': face}])
        await self.wait_empty()
        async with self.client() as c:
            await c.login('test_user_002')
            for key in (pid, 'bad'):
                await c.call('face_info_fetch_avatar_data', key)
                self.assertEqual(await c._receive_rpc('face_info_fetch_avatar_data_back', 1), [{}])
        await self.wait_empty()

    async def read_draft(self, c):
        await c.call('get_chat_face_and_nickname')
        result, = await c._receive_rpc('get_chat_face_and_nickname_back', 1)
        return result

    async def test_saved_draft_survives_reconnect_and_is_consumed_on_creation(self):
        await self.start()
        face = {'hair': 5, 'face_info': b'\xff\x00', 'parts': [18, 1.25]}
        async with self.client() as c:
            await c.login()
            await c.call('insert_chat_face_info', face, ' 花间客 ')
            self.assertEqual(await c._receive_rpc('insert_chat_face_info_back', 2),
                             [0, '花间客'.encode()])
        await self.wait_empty()
        async with self.client() as c:
            await c.login('test_user_002')
            self.assertEqual(await self.read_draft(c), {'nickname': b'', 'face_data': {}})
        await self.wait_empty()
        async with self.client() as c:
            self.assertEqual(await c.login(), [])
            self.assertEqual(await self.read_draft(c),
                             {'nickname': '花间客'.encode(), 'face_data': face})
            await c.create('花间客')
            self.assertEqual(await self.read_draft(c), {'nickname': b'', 'face_data': {}})
        await self.wait_empty()

    async def test_invalid_draft_preserves_previous_and_parts_clear_separately(self):
        await self.start()
        async with self.client() as c:
            await c.login()
            await c.call('insert_chat_face_info', {'hair': 7}, '甲')
            await c._receive_rpc('insert_chat_face_info_back', 2)
            for face, name in [([], '甲'), ({}, b'\xff'), ({'data': bytes(262144)}, '大')]:
                await c.call('insert_chat_face_info', face, name)
                self.assertEqual(await c._receive_rpc('insert_chat_face_info_back', 2), [1, b''])
            self.assertEqual((await self.read_draft(c))['face_data'], {'hair': 7})
            for part, expected in [('face_info', '甲'.encode()), ('nickname', b'')]:
                await c.call('remove_chat_' + part)
                self.assertEqual(await c._receive_rpc('remove_chat_' + part + '_back', 1), [1])
                self.assertEqual(await self.read_draft(c), {'nickname': expected, 'face_data': {}})
        await self.wait_empty()

    async def test_account_identifies_configured_server_before_creation(self):
        self.config = replace(self.config, server_id=1735, id_format='base64')
        await self.start()
        async with self.client() as c:
            await c.connect()
            self.assertEqual(read_prop(c.entity.param), {})
            self.assertEqual(c.entity.props.guid, c.entity.guid)
            field, = c.entity.props.props
            self.assertEqual(field.name.svalue, b'hostnum')
            self.assertEqual(field.oper, 6)
            self.assertEqual(field.value.ivalue, 1735)
            await c.account_heartbeat()
        await self.wait_empty()

    async def test_face_draft_requires_authenticated_account(self):
        await self.start()
        async with self.client() as c:
            await c.connect()
            await c.check_version()
            await c.call('get_chat_face_and_nickname')
            await self.expect_closed(c)
        await self.wait_empty()

    async def test_empty_face_draft_does_not_block_creation(self):
        await self.start()
        async with self.client() as c:
            self.assertEqual(await c.login(), [])
            for _ in range(2):
                await c.call('get_chat_face_and_nickname')
                info, = await c._receive_rpc('get_chat_face_and_nickname_back', 1)
                self.assertEqual(info, {'face_data': {}, 'nickname': b''})
            await c.enter(await c.create())
        await self.wait_empty()

    async def test_android_login_only_lists_own_characters(self):
        await self.start()
        async with self.client() as c:
            await c.login()
            pid = await c.create()
        await self.wait_empty()
        for uid, expected in (('test_user_001', [pid]), ('test_user_002', [])):
            async with self.client() as c:
                await c.connect()
                await c.check_version()
                bad = android_identity(uid)
                bad['37wanpc']['channel'] = 'other'
                self.assertEqual(await c.authenticate_identity(bad, rejected=True), 'local_auth_failed')
                await c.authenticate_identity(android_identity(uid))
                self.assertEqual([r['id'] for r in c.avatars], expected)
                await c.account_heartbeat()
            await self.wait_empty()

    async def test_android_creation_and_map_reports_in_both_entities(self):
        self.config = replace(self.config, id_format='base64', spaceno=74,
                              spawn=(416.635, 58.157, 324.037), yaw=0.677)
        server = await self.start()
        name = '云中客'
        appearance = dict(face_info=b'\x00\xff' * 155, face_info_version=2,
                          hair=8, cloth=11, init_cloth_color=[1, 2, 3])
        async with self.client() as c:
            await c.connect()
            await c.check_version()
            self.assertEqual(await c.authenticate_identity(android_identity()), [])
            await c.call('space_sync_not_download', [74, 986543])
            await c.account_heartbeat()
            await c.call('insert_chat_face_info', appearance, name)
            self.assertEqual(await c._receive_rpc('insert_chat_face_info_back', 2),
                             [0, name.encode()])
            await c.call('create_player', dict(appearance, nickname=name, school=3, body_type=0))
            await c._show_players()
            row, = c.avatars
            self.assertEqual((row['nickname'], row['appearance']), (name, appearance))
            await c.enter(row['id'])
            self.assertEqual((c.map_no, c.xyz), (74, self.config.spawn))
            self.assertEqual(c.properties['appearance'], appearance)
            self.assertEqual(c.properties['base']['face_info_version'], 2)
            self.assertEqual(c.properties['base']['face_info'], appearance['face_info'])
            self.assertEqual(c.properties['tasks_finish_map'], {})
            await c.call('space_sync_not_download', [])
            await c.heartbeat()
            await c.call('time_sync', 123.25)
            self.assertEqual(server.space.number, 74)
        await self.wait_empty()
        protocol = (self.root / 'logs/protocol.jsonl').read_text()
        self.assertEqual(server.snapshot()['counters']['time_syncs'], 1)
        self.assertNotIn('"client_sync"', protocol)
        self.assertNotIn('[74,986543]', protocol)
        reports = [r for r in map(json.loads, protocol.splitlines()) if r['event'] == 'map_resources']
        self.assertEqual([(r['state'], r['missing_count'], r['current_map_missing']) for r in reports],
                         [('CHARACTER_SELECT', 2, True), ('IN_GAME', 0, False)])
        for report in reports:
            self.assertEqual(set(report), {'timestamp', 'session_id', 'state', 'event',
                                           'missing_count', 'current_map_missing'})

    async def test_map_report_requires_a_single_integer_list_after_login(self):
        await self.start()
        async with self.client() as c:
            await c.connect()
            await c.check_version()
            await c.call('space_sync_not_download', [])
            await self.expect_closed(c)
        for args in [(), (74,), ([b'74'],), ([{}],), ([], [])]:
            with self.subTest(args=args):
                async with self.client() as c:
                    await c.login()
                    await c.call('space_sync_not_download', *args)
                    await self.expect_closed(c)
        await self.wait_empty()

    async def test_unrepresentable_appearance_never_leaves_a_broken_character(self):
        await self.start()
        async with self.client() as c:
            await c.login()
            for value in (None, float('nan'), float('inf'), {1.5: 1}):
                await c.call('create_player', dict(nickname='同名', school=1, appearance={'hair': value}))
                self.assertEqual(await c.login_error(), 're_char')
            await c.enter(await c.create('同名'))
        await self.wait_empty()
