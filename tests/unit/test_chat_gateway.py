"""In-memory connections for testing chat delivery while a player is changing state."""
import asyncio
from collections import Counter
from types import SimpleNamespace as Record
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.protocol.entity_id import IdCodec
from hjyy.services import chat_gateway as gateway
from hjyy.services.chat import Chat, roster


async def send(player, **fields):
    await gateway.handle(player.session, 'chat_send_message', [fields])


async def stalled(*args):
    await asyncio.Event().wait()


class ChatGateway(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = Record(codec=IdCodec('base64'), counters=Counter(), space=Record(occupants={}))
        self.world = self.app.world = Record(app=self.app, chat=Chat(), players={},
                                             visits=Record(instances={74: b'local'}))
        self.a, self.b, self.c, self.d = [self.player(i) for i in range(1, 5)]

    def player(self, i):
        char = Record(id=bytes([i]) * 12, nickname=f'访客{i}', level=1, school=2,
                      body_type=3, spaceno=74, position=(i, 1, 1))
        entity = Record(guid=10 + i, wire_id=self.app.codec.wire(char.id))
        session = Record(app=self.app, session_id=f'local-{i}', state='IN_GAME',
                         entity=entity, char=char, is_simulator=True, reply=AsyncMock(), log=Mock())
        actor = Record(body=char, entity=entity, guid=entity.guid)
        player = Record(session=session, actor=actor, view=Record(epoch=1),
                        pending=False, lock=asyncio.Lock())
        self.world.players[entity.guid] = player
        self.app.space.occupants[char.id] = char
        self.world.chat.remember(char.id)
        return player

    def test_method_arity(self):
        self.assertEqual(gateway.CHAT_METHODS, {
            'chat_send_message': 1, 'chat_get_personal_chat_history': 2,
            'chat_dec_personal_unread_num': 2,
        })

    async def test_concurrent_cross_sends_release_owner_locks_before_delivery(self):
        a, b = self.a.session, self.b.session
        async with asyncio.timeout(1):
            await asyncio.gather(send(self.a, c=b'personal', msg='甲', to_pid=b.entity.wire_id),
                                 send(self.b, c=b'personal', msg='乙', to_pid=a.entity.wire_id))
        for session in (a, b):
            calls = session.reply.await_args_list
            self.assertEqual([c.args[0] for c in calls], ['chat_rpc_receive_chat_message'] * 2)
            self.assertCountEqual([c.args[1]['msg'] for c in calls], ['甲', '乙'])
        self.c.session.reply.assert_not_awaited()
        self.d.session.reply.assert_not_awaited()
        await gateway.handle(a, 'chat_get_personal_chat_history', [b.entity.wire_id, 0])
        name, event = a.reply.await_args.args
        self.assertEqual((name, event['event'], event['errcode']), ('chat_do_event', 1, 0))
        self.assertEqual(event['data']['to_pid'], b.entity.wire_id)
        self.assertCountEqual([m['unread'] for m in event['data']['c']], [0, 1])
        await gateway.handle(a, 'chat_dec_personal_unread_num', [b.entity.wire_id, 1])
        a.reply.assert_awaited_with('client_sync', 900003, dict(status='ok',
                                                               to_pid=b.entity.wire_id, unread=0))

    async def test_timeout_and_connection_loss_leave_healthy_recipients_unaffected(self):
        self.b.session.reply.side_effect = ConnectionError()
        self.c.session.reply.side_effect = stalled
        with patch.object(gateway, 'DELIVERY_TIMEOUT', 0.05):
            async with asyncio.timeout(1):
                await send(self.a, c='world', msg='出发')
        for player in self.world.players.values():
            player.session.reply.assert_awaited_once()
            self.assertFalse(player.lock.locked())
        self.assertEqual(self.app.counters, {'chat_delivery_failed': 2})
        self.assertEqual(self.d.session.reply.await_args.args[1]['msg'], '出发')

    async def test_stalled_simulator_feedback_releases_sender_and_allows_following_send(self):
        self.a.session.reply.side_effect = stalled
        with patch.object(gateway, 'DELIVERY_TIMEOUT', 0.05):
            async with asyncio.timeout(1):
                await send(self.a, c='personal', msg='缺少目标')
        self.assertFalse(self.a.lock.locked())
        self.assertEqual(self.app.counters, {'chat_delivery_failed': 1})
        self.a.session.reply.side_effect = None
        await send(self.a, c='personal', msg='准备好了', to_pid=self.b.session.entity.wire_id)
        self.b.session.reply.assert_awaited_once()

    async def test_waiting_recipient_moves_to_another_epoch_and_is_skipped(self):
        delivered = asyncio.Event()
        self.a.session.reply.side_effect = lambda *args: delivered.set()
        async with asyncio.timeout(1):
            async with self.b.lock:
                task = asyncio.create_task(send(self.a, c='space', msg='集合'))
                await delivered.wait()
                self.b.view.epoch += 1
            await task
        self.a.session.reply.assert_awaited_once()
        self.b.session.reply.assert_not_awaited()
        self.c.session.reply.assert_awaited_once()

    async def test_no_world_inactive_or_replaced_sender_cannot_publish(self):
        self.app.world = None
        await send(self.a, c='world', msg='未进世界')
        self.app.world = self.world
        self.a.session.state = 'CLOSED'
        await send(self.a, c='world', msg='已离线')
        stale = self.a
        stale.session.state = 'IN_GAME'
        self.a = self.player(1)
        await send(stale, c='world', msg='旧会话')
        stale.session.reply.assert_not_awaited()
        for player in self.world.players.values():
            player.session.reply.assert_not_awaited()
        self.a.pending = True
        await send(self.a, c='world', msg='尚未落地')
        self.a.session.reply.assert_awaited_once_with('client_sync', 900003,
                                                      dict(status='not_online'))

    async def test_simulator_retry_key_decoding_and_bounds(self):
        await send(self.a, c='world', msg='棋子', request_id=b'X')
        await send(self.a, c='world', msg='棋子', request_id='X')
        self.a.session.reply.assert_awaited_with('client_sync', 900003, dict(status='duplicate'))
        for key in (None, b'', b'\xff', [], True, -1, 2**63, b' ' * 3, b'x' * 65, '棋' * 22):
            await send(self.a, c='world', msg='棋子', request_id=key)
            self.a.session.reply.assert_awaited_with('client_sync', 900003,
                                                     dict(status='invalid_request'))
        self.b.session.reply.assert_awaited_once()

    async def test_unconfirmed_history_and_error_replies_never_go_to_non_simulator(self):
        a, b = self.a.session, self.b.session
        a.is_simulator = False
        await send(self.b, c='personal', msg='对弈', to_pid=a.entity.wire_id)
        a.reply.assert_awaited_once()
        self.assertEqual(a.reply.await_args.args[0], 'chat_rpc_receive_chat_message')
        a.reply.reset_mock()
        await gateway.handle(a, 'chat_get_personal_chat_history', [b.entity.wire_id, 0])
        await gateway.handle(a, 'chat_dec_personal_unread_num', [b.entity.wire_id, 1])
        await send(self.a, c='personal', msg='无目标')
        a.reply.assert_not_awaited()
        self.assertEqual(self.world.chat.unread(roster(self.world), a.session_id, b.char.id), 1)

    async def test_bad_personal_controls_are_local_rejections(self):
        a, b = self.a.session, self.b.session
        for method, value, status in (('chat_get_personal_chat_history', -1, 'invalid_page'),
                                      ('chat_dec_personal_unread_num', None, 'invalid_count')):
            await gateway.handle(a, method, [b.entity.wire_id, value])
            a.reply.assert_awaited_with('client_sync', 900003, dict(status=status))
            for target in (a.entity.wire_id, b'?', None):
                await gateway.handle(a, method, [target, 0])
                a.reply.assert_awaited_with('client_sync', 900003, dict(status='invalid_target'))
        b.reply.assert_not_awaited()
