from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from generated import common_pb2 as pb
from hjyy.entities.base import Entity
from hjyy.gateway.dispatcher import dispatch
from hjyy.gateway.session import Session
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.methods import GAME_SERVICE
from hjyy.protocol.prop_codec import encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.transport.framing import MAX_FRAME, PASSTHROUGH, pack_frame


class LoginTransition(IsolatedAsyncioTestCase):
    def setUp(self):
        self.logs = Mock()
        members = SimpleNamespace(by_index={}, by_name={})
        app = SimpleNamespace(logs=self.logs, world=None, space=SimpleNamespace(number=74),
                              avatar_members=SimpleNamespace(current=members),
                              config=SimpleNamespace(max_frame=MAX_FRAME))
        self.account = Entity('Account', new_id(), 1)
        self.avatar = Entity('PlayerAvatar', new_id(), 2)
        self.session = Session(app, None)

    def enter(self):
        self.session.entity = self.account
        self.session.state = 'CHARACTER_SELECT'
        self.session.transition('ENTERING_WORLD')
        self.session.entity = self.avatar
        self.session.transition('IN_GAME')
        self.logs.reset_mock()

    def request(self, target, name, *args):
        return pb.AreaMessage(id=target.wire_id, guid=target.guid, type=pb.AreaMessage.MT_CLIENT_GAME,
                              method=pb.Md5OrIndex(index=calculate_rpc_index(name), md5=name.encode()),
                              param=encode_args(args))

    async def send(self, msg):
        await dispatch(self.session, PASSTHROUGH,
                       pack_frame(GAME_SERVICE['entity_method'], msg.SerializeToString()))

    async def test_stale_or_unrelated_selection_never_reaches_handler_or_logs_identity(self):
        for target, match in ((self.account, True), (Entity('Account', new_id(), 3), False),
                              (Entity('Account', self.account.wire_id, self.avatar.guid), False),
                              (Entity('Account', b'', 0), False)):
            with self.subTest(match=match), patch('hjyy.gateway.dispatcher.decode_args') as decode:
                self.enter()
                with self.assertRaisesRegex(ValueError, 'Wrong RPC direction or target'):
                    await self.send(self.request(target, 'player_login', self.avatar.wire_id))
                decode.assert_not_called()
                self.logs.write.assert_called_once_with(
                    'protocol', session_id=self.session.session_id, state='IN_GAME',
                    event='reject_rpc_target', rpc_index=144050359, previous_account_match=match)

    async def test_wrong_direction_is_rejected_even_with_matching_entity(self):
        for target in (self.avatar, self.account):
            self.enter()
            msg = self.request(target, 'account_heart_bit')
            msg.type = pb.AreaMessage.MT_GAME_CLIENT
            with self.assertRaisesRegex(ValueError, 'Wrong RPC direction or target'):
                await self.send(msg)
            self.assertEqual(self.logs.write.call_args.kwargs['event'], 'reject_rpc_direction')

    async def test_first_avatar_request_expires_old_target(self):
        self.enter()
        await self.send(self.request(self.avatar, 'space_sync_not_download', []))
        self.assertIsNone(self.session.previous_account)
        self.assertEqual(self.logs.write.call_args.kwargs['event'], 'map_resources')
        with self.assertRaisesRegex(ValueError, 'Wrong RPC direction or target'):
            await self.send(self.request(self.account, 'account_heart_bit'))
        self.assertFalse(self.logs.write.call_args.kwargs['previous_account_match'])
        with self.assertRaisesRegex(ValueError, 'not allowed'):
            await self.send(self.request(self.avatar, 'player_login', self.avatar.wire_id))

    async def test_one_delayed_heartbeat_is_discarded_without_execution(self):
        msg = self.request(self.account, 'account_heart_bit')
        for minimal in (False, True):
            self.enter()
            if minimal:
                msg.ClearField('param')
                msg.ClearField('guid')
                msg.method.ClearField('md5')
            with patch('hjyy.gateway.dispatcher.account.handle') as handle:
                await self.send(msg)
                handle.assert_not_called()
            self.assertIsNone(self.session.last_heartbeat)
            self.assertEqual(self.session.rpc_shape, {})
            self.logs.write.assert_called_once_with(
                'protocol', session_id=self.session.session_id, state='IN_GAME',
                event='discard_previous_account_heartbeat', rpc_index=450422438,
                previous_account_match=True)
            with self.assertRaisesRegex(ValueError, 'Wrong RPC direction or target'):
                await self.send(msg)

    async def test_valid_avatar_traffic_follows_discarded_heartbeat(self):
        self.enter()
        await self.send(self.request(self.account, 'account_heart_bit'))
        await self.send(self.request(self.avatar, 'space_sync_not_download', []))
        self.assertEqual(self.logs.write.call_args.kwargs['event'], 'map_resources')

    async def test_wrong_or_incomplete_heartbeat_target_and_nonempty_payload_rejected(self):
        wrong_name = self.request(self.account, 'account_heart_bit')
        wrong_name.method.md5 = b'player_login'
        alternate = self.request(self.account, 'account_heart_bit')
        alternate.sbson = b'payload'
        for msg in (wrong_name, alternate,
                    self.request(self.account, 'account_heart_bit', 1),
                    self.request(self.account, 'get_chat_face_and_nickname'),
                    self.request(Entity('Account', b'', self.account.guid), 'account_heart_bit'),
                    self.request(Entity('Account', new_id(), self.account.guid), 'account_heart_bit'),
                    self.request(Entity('Account', self.account.wire_id, 0), 'account_heart_bit'),
                    self.request(Entity('Account', self.account.wire_id, 3), 'account_heart_bit')):
            self.enter()
            with self.assertRaisesRegex(ValueError, 'Wrong RPC direction or target'):
                await self.send(msg)
            self.assertIsNone(self.session.previous_account)

    async def test_invalid_first_movement_also_expires_old_target(self):
        self.enter()
        with self.assertRaisesRegex(ValueError, 'missing required fields'):
            await dispatch(self.session, PASSTHROUGH, pack_frame(GAME_SERVICE['update_pos_info'], b''))
        with self.assertRaisesRegex(ValueError, 'Wrong RPC direction or target'):
            await self.send(self.request(self.account, 'account_heart_bit'))
