"""Three independent loopback clients exercise the chat RPCs through dispatch."""
import asyncio
from dataclasses import replace

from .world_case import WorldCase


class ChatFlow(WorldCase):
    # Chat membership must not depend on model visibility.
    share = False
    users = 3

    def setup_tables(self, tables):
        super().setup_tables(tables)
        # Only the disposable test world has the extra space for boundary tests.
        tables['scenes'][0]['spawn'] = [416., 58., 324.]
        tables['movement'][0]['maximum'][0] = 460.

    async def send(self, sender, text, channel='world', **extra):
        await sender.call('chat_send_message', dict(c=channel, msg=text, **extra))

    async def feedback(self, sender, status, **fields):
        event, data = await sender._receive_rpc('client_sync', 2)
        self.assertEqual((event, data), (900003, dict(status=status.encode(), **fields)))

    async def receive(self, client, sender, text, channel='world'):
        data = await self.chat(client)
        own = sender.properties['base']
        self.assertEqual((data['c'], data['channel'], data['msg']),
                         (channel.encode(), channel.encode(), text.encode()))
        self.assertEqual((data['entity_id'], data['user_id']), (sender.entity.id,) * 2)
        self.assertEqual((data['nickname'], data['level'], data['school_id'], data['body_type']),
                         (own['nickname'], own['level'], own['school'], own['body_type']))
        self.assertEqual((data['sent_by_player'], data['system']), (1, 0))
        self.assertEqual((data['msg_type'], data['hostnum']), (1071, self.config.server_id))
        self.assertFalse({'request_id', 'appearance', 'account', 'password', 'face_info'} & data.keys())
        return data

    async def history(self, viewer, target, page=0):
        await viewer.call('chat_get_personal_chat_history', target.entity.id, page)
        event, = await viewer._receive_rpc('chat_do_event', 1)
        self.assertEqual((event['event'], event['errcode']), (1, 0))
        data = event['data']
        self.assertEqual((data['to_pid'], data['page']), (target.entity.id, page))
        return data['c']

    async def test_world_uses_server_profile_one_echo_per_character_even_across_maps(self):
        await self.start()
        async with self.client() as a, self.client() as b, self.client() as c:
            await self.pair(a, b)
            await self.enter(c, 3)
            await self.admin.execute('@map 2104', guid=c.entity.guid)
            await c.transferred()
            await self.send(c, '尚在切图')
            await self.feedback(c, 'not_online')
            await self.send(a, '在路上')
            for recipient in (a, b):
                await self.receive(recipient, a, '在路上')
            await self.arrived(c)
            # Sending text that resembles a local console command has no side effects.
            text = '@lv 57'
            await self.send(a, text, request_id='one', entity_id=b.entity.id, nickname='假名字',
                            level=88, system=1, face_info='anything', user_id=c.entity.id,
                            hostnum='not-an-authoritative-server-number')
            for recipient in (a, b, c):
                await self.receive(recipient, a, text)
            self.assertEqual(self.world.players[a.entity.guid].session.char.level, 1)
            await self.send(a, text, request_id='one')
            await self.feedback(a, 'duplicate')
            await self.send(c, text, request_id='one')
            for recipient in (a, b, c):
                await self.receive(recipient, c, text)
                await recipient.time_sync()
        await self.wait_empty()

    async def test_nearby_stops_after_boundary_and_never_leaks_across_instances(self):
        await self.start()
        async with self.client() as a, self.client() as b, self.client() as c:
            await self.pair(a, b)
            await self.enter(c, 3)
            await self.admin.execute('@map 2104', guid=c.entity.guid)
            await c.transferred()
            await self.arrived(c)
            for distance in (39, 40, 41, 39):
                await self.admin.execute(f'@tp {416+distance} 58 324', guid=b.entity.guid)
                await b.correction()
                text = f'附近{distance}'
                await self.send(a, text, 'space', axis=[600., 100., 200.])
                data = await self.receive(a, a, text, 'space')
                self.assertEqual(tuple(data['axis']), a.xyz)
                if distance <= 40:
                    self.assertEqual(await self.receive(b, a, text, 'space'), data)
                await a.time_sync()
                await b.time_sync()
                await c.time_sync()
        await self.wait_empty()

    async def test_private_messages_have_two_views_and_only_recipient_unread(self):
        self.config = replace(self.config, id_format='raw')
        await self.start()
        async with self.client() as a, self.client() as b, self.client() as c:
            await self.pair(a, b)
            await self.enter(c, 3)
            for first, second, text in ((a, b, '只给你看'), (b, a, '看到了'), (a, b, '再见')):
                await self.send(first, text, 'personal', to_pid=second.entity.id)
                own = await self.receive(first, first, text, 'personal')
                other = await self.receive(second, first, text, 'personal')
                self.assertEqual(own['to_pid'], second.entity.id)
                self.assertEqual(own['to_name'], second.properties['base']['nickname'])
                self.assertEqual((own['unread'], other['unread']), (0, 1))
                self.assertEqual({**own, 'unread': 1}, other)
            self.assertEqual(await self.history(c, a), [])
            self.assertEqual(await self.history(c, b), [])
            self.assertEqual([m['unread'] for m in await self.history(a, b)], [0, 1, 0])
            self.assertEqual([m['unread'] for m in await self.history(b, a)], [1, 0, 1])
            self.assertEqual(await self.history(b, a, 1), [])
            await b.call('chat_dec_personal_unread_num', a.entity.id, 1)
            await self.feedback(b, 'ok', to_pid=a.entity.id, unread=1)
            self.assertEqual([m['unread'] for m in await self.history(b, a)], [0, 0, 1])
            await c.time_sync()
        await self.wait_empty()

    async def test_block_unknown_offline_reconnect_and_resend(self):
        await self.start()
        async with self.client() as a:
            owner = await self.enter(a)
            async with self.client() as b:
                await self.enter(b, 2)
                block = f'@as {b.entity.guid} @block {owner.actor.guid}'
                self.assertEqual(await self.admin.execute(block + ' 1'), {'blocked': True})
                pid = b.entity.id
                await self.send(a, '仅限好友', 'personal', to_pid=pid)
                await self.feedback(a, 'blocked')
                await self.send(a, '公共频道')
                await self.receive(a, a, '公共频道')
                await a.time_sync()
                await b.time_sync()
                self.assertEqual(await self.admin.execute(block + ' 0'), {'blocked': False})
                await self.admin.execute('@mute 1', guid=b.entity.guid)
                await self.send(b, '暂时禁言')
                await self.feedback(b, 'muted')
                await self.admin.execute('@mute 0', guid=b.entity.guid)
                await self.send(a, '没有这个人', 'personal', to_pid=b'AAAAAAAAAAAAAAAA')
                await self.feedback(a, 'unknown_target')
                await self.send(b, '回头见', 'personal', to_pid=a.entity.id, request_id=42)
                await self.receive(a, b, '回头见', 'personal')
                await self.receive(b, b, '回头见', 'personal')
            await self.wait_left(b.entity.guid)
            await self.send(a, '已经下线', 'personal', to_pid=pid)
            await self.feedback(a, 'offline')
            async with self.client() as again:
                await self.enter(again, 2)
                self.assertEqual(pid, again.entity.id)
                self.assertNotEqual(b.entity.guid, again.entity.guid)
                await self.send(again, '回头见', 'personal', to_pid=a.entity.id, request_id=42)
                await self.feedback(again, 'duplicate')
                history = await self.history(a, again)
                self.assertEqual([m['msg'].decode() for m in history], ['回头见'])
                await self.send(again, '我回来了')
                await self.receive(a, again, '我回来了')
                await self.receive(again, again, '我回来了')
        await self.wait_empty()

    async def test_bad_payloads_are_private_rejections_and_no_chat_text_in_logs(self):
        await self.start()
        sentinel = 'NoChatLog-ace142'
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            for data, status in (
                ({'c': 'world', 'to_pid': b.entity.id}, 'invalid_target'),
                ({'c': 'world', 'channel': 'personal'}, 'invalid_channel'),
                ({'c': 'personal', 'to_pid': b'bad'}, 'invalid_target'),
                ({'c': 999}, 'invalid_channel'),
                ({'c': 'world', 'msg_type': 1}, 'unsupported_content'),
                ({'c': 'world', 'msg': b'\xff'}, 'invalid_text'),
                ({'c': 'world', 'msg': '文' * 100}, 'too_long'),
                ({'c': 'world', 'request_id': b'\xff'}, 'invalid_request')
            ):
                await a.call('chat_send_message', {'msg': sentinel, **data})
                await self.feedback(a, status)
            await self.send(a, sentinel, 'personal', to_pid=b.entity.id)
            for viewer in (a, b):
                await self.receive(viewer, a, sentinel, 'personal')
                await viewer.time_sync()
        await self.wait_empty()
        self.assertEqual(self.server.counters['unknown_rpc'], 0)
        logs = list((self.root / 'logs').glob('*.jsonl'))
        self.assertTrue(logs)
        for path in logs:
            self.assertNotIn(sentinel.encode(), path.read_bytes())

    async def test_simultaneous_whispers_each_arrive_once_without_lock_cycle(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            await asyncio.gather(self.send(a, '甲', 'personal', to_pid=b.entity.id),
                                 self.send(b, '乙', 'personal', to_pid=a.entity.id))
            for viewer in (a, b):
                messages = [await self.chat(viewer), await self.chat(viewer)]
                self.assertEqual({m['msg'].decode() for m in messages}, {'甲', '乙'})
                self.assertEqual(sum(m['unread'] for m in messages), 1)
                await viewer.time_sync()
        await self.wait_empty()
