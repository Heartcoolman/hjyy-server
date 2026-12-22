"""Native TW methods over loopback, with separate disposable local accounts."""
import asyncio
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.storage import friends as store
from tests.simulator.protocol import read_area_fields, read_prop
from .world_case import WorldCase


class Friends(WorldCase):
    share = False
    users = 3

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)
        self.host = self.config.server_id

    async def fields(self, client):
        update = await client.expect(10, pb.AoiProp)
        self.assertEqual(update.guid, client.entity.guid)
        return read_area_fields(update.props)

    async def packet(self, client, method='friend_do_event'):
        message = await client.expect(11, pb.AreaMessage)
        self.assertEqual((message.id, message.guid), (client.entity.id, client.entity.guid))
        self.assertEqual(message.method.index, self.server.rpc_catalog.get(method).index)
        event, = read_prop(message.param)
        return event

    async def event(self, client, kind, status=1, *, method='friend_do_event'):
        event = await self.packet(client, method)
        self.assertEqual((event['event'], event['errcode']), (kind, status))
        return event['data']

    async def load(self, client, number=1):
        player = await self.enter(client, number)
        await client.call('loading_completed', {})
        return player

    async def qualify(self, client):
        level = self.world.tw.get('friends', 1)['add_friend_level']
        await self.admin.execute(f'@lv {level}', guid=client.entity.guid)
        await self.fields(client)

    async def request(self, client, target, *, code=1, host=None):
        await client.call(calculate_rpc_index('friend_send_friend_request'),
                          target, self.host if host is None else host)
        data = await self.event(client, 3, code)
        if code == 1:
            self.assertEqual(data['pid'], target)
        else:
            self.assertNotIn('pid', data)

    async def approved(self, a, b):
        aid, bid = a.entity.id, b.entity.id
        await self.qualify(a)
        await self.request(a, bid)
        requests = (await self.fields(b))['friends']['friend_requests']
        self.assertEqual(requests, [[aid, '踏青1'.encode(), 5, 1, 1, self.host]])
        self.assertEqual(await self.event(b, 28), dict(pid=aid, nickname=requests[0][1]))
        await b.call(1594973474, aid)
        self.assertEqual((await self.fields(b))['friends']['friend_requests'], [])
        self.assertEqual((await self.event(b, 4))['id'], aid)
        self.assertEqual(await self.event(b, 26), dict(pid=aid))
        self.assertEqual((await self.event(a, 5))['id'], bid)

    async def test_directory_level_request_cooldown_refusal_and_privacy(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            pa, pb_ = await self.pair(a, b)
            aid, bid = a.entity.id, b.entity.id
            for sex, count in ((2, 1), (1, 1), (0, 0)):
                await a.call(1189064960, sex)
                rows = await self.event(a, 17)
                self.assertEqual(len(rows), count)
                if rows:
                    self.assertEqual(rows[0], dict(_id=bid, server_hostnum=self.host,
                        hostnum=self.host, online=1, chat={'custom_show': {}}, base=dict(
                            nickname='踏青2'.encode(), level=1, body_type=1, school=1,
                            server_hostnum=self.host)))
            for search, count in (('踏青2', 1), (bid, 1), ('踏青1', 0), ('不存在', 0)):
                await a.call(975132099, search)
                rows = await self.event(a, 32)
                self.assertEqual([r['_id'] for r in rows], [bid] * count)
            await a.call(975132099, b'\xff')
            self.assertEqual(await self.event(a, 32, 16), [])
            await a.call(1189064960, 3)
            self.assertEqual(await self.event(a, 17, 16), [])
            await self.request(a, aid, code=19)
            await self.request(a, bid, code=108856, host=self.host + 1)
            await self.request(a, b'bad', code=308023)
            await self.request(a, bid, code=152891)
            await a.call(1594973474, bid)  # no application
            await self.event(a, 4, 16)
            await self.qualify(a)
            async with self.client() as witness:
                await self.enter(witness, 3)
                with patch('hjyy.services.friends.time') as clock:
                    clock.time.return_value = 1_800_000_000
                    await self.request(a, bid)
                    first = (await self.fields(b))['friends']['friend_requests']
                    self.assertEqual(first, [[aid, '踏青1'.encode(), 5, 1, 1, self.host]])
                    await self.event(b, 28)
                    await self.request(a, bid, code=116055)
                    await a.call(1594973474, bid)  # author cannot approve their own request
                    await self.event(a, 4, 16)
                    await b.call(1290594971, aid)
                    self.assertEqual((await self.fields(b))['friends']['friend_requests'], [])
                    await self.event(b, 26)
                    await b.call(1594973474, aid)
                    await self.event(b, 4, 16)
                    clock.time.return_value += self.world.tw.get('friends', 1)['reguest_cd'] - 1
                    await self.request(a, bid, code=116055)
                    clock.time.return_value += 1
                    await self.request(a, bid)
                    self.assertEqual((await self.fields(b))['friends']['friend_requests'], first)
                    await self.event(b, 28)
                    await b.call(518824059, aid, self.host)
                    values = (await self.fields(b))['friends']
                    self.assertEqual(values['friend_requests'], [])
                    self.assertEqual(values['blacklist'], {aid.decode(): self.host})
                    await self.event(b, 26)
                    await self.event(b, 10)
                    await self.request(a, bid, code=17)
                await witness.time_sync()  # No unrelated update reached this account.
                for player in (pa, pb_):
                    self.assertEqual(await self.server.db.chat(store.friend_ids,
                                                               player.session.char.id), set())
        await self.wait_empty()

    async def test_offline_application_restart_login_and_private_history(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as b:
                await self.load(b, 2)
                bid = b.entity.id
            await self.wait_empty()
            async with self.client() as a:
                await self.load(a)
                await self.qualify(a)
                aid = a.entity.id
                await a.call(975132099, '踏青2')
                self.assertEqual((await self.event(a, 32))[0]['online'], 0)
                await self.request(a, bid)
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as b:
                await self.load(b, 2)
                self.assertEqual(b.properties['friends']['friend_requests'][0][0], aid)
                await b.call(1594973474, aid)
                self.assertEqual((await self.fields(b))['friends']['friend_requests'], [])
                self.assertEqual((await self.event(b, 4))['online'], 0)
                await self.event(b, 26)
                # Level-one recipient can reply to the accepted friend while offline.
                await b.call('chat_send_message', dict(c='personal', to_pid=aid, msg='江南见'))
                self.assertEqual((await self.fields(b))['chat']['personal_unread'], {})
                self.assertEqual((await self.chat(b))['to_pid'], aid)
                self.assertEqual((await self.event(b, 27))['id'], aid)
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as witness:
                pa = await self.load(a)
                self.assertEqual(a.properties['chat']['personal_unread'], {bid.decode(): 1})
                self.assertEqual(a.properties['friends']['chat_history'], [bid])
                row = (await self.event(a, 12))[bid.decode()]
                self.assertEqual((row['id'], row['online'], row['chat']),
                                 (bid, 0, {'custom_show': {}}))
                self.assertEqual(await self.event(a, 27), row)
                await a.call('chat_get_personal_chat_history', bid, 0)
                data = await self.event(a, 1, 0, method='chat_do_event')
                self.assertEqual([(v['msg'], v['unread']) for v in data['c']],
                                 [('江南见'.encode(), 1)])
                await a.call('chat_dec_personal_unread_num', bid, 1)
                self.assertEqual((await self.fields(a))['chat']['personal_unread'], {})
                await self.event(a, 2, 0, method='chat_do_event')
                await self.load(witness, 3)
                async with self.client() as b:
                    pb_ = await self.load(b, 2)
                    self.assertEqual((await self.event(b, 12))[aid.decode()]['online'], 1)
                    self.assertEqual((await self.event(b, 27))['id'], aid)
                    self.assertEqual(await self.event(a, 8), dict(id=bid))
                    await b.call('loading_completed', {})
                    await b.time_sync()
                    await a.time_sync()  # Loading a new map did not repeat the login.
                    self.assertEqual(await server.db.chat(store.friend_ids, pa.session.char.id),
                                     {pb_.session.char.id})
                    await a.call(1189064960, 2)
                    self.assertEqual(await self.event(a, 17), [dict(
                        _id=witness.entity.id, hostnum=self.host, online=1,
                        server_hostnum=self.host, chat={'custom_show': {}}, base=dict(
                            nickname='踏青3'.encode(), body_type=1, school=1, level=1,
                            server_hostnum=self.host))])
                    for src, dst in ((a, b), (b, a)):
                        await src.call('chat_send_message',
                                       dict(c='personal', to_pid=dst.entity.id, msg='收到'))
                        for viewer in (src, dst):
                            await self.fields(viewer)
                            msg = await self.chat(viewer)
                            self.assertEqual((msg['user_id'], msg['to_pid'], msg['unread']),
                                             (src.entity.id, dst.entity.id, int(viewer is dst)))
                            peer = dst if viewer is src else src
                            self.assertEqual((await self.event(viewer, 27))['id'], peer.entity.id)
                    await witness.time_sync()
                self.assertEqual(await self.event(a, 9), dict(id=bid))
                await a.call(1345617681, bid)
                self.assertEqual(await self.event(a, 6), dict(id=bid))
                self.assertEqual(await server.db.chat(store.friend_ids, pa.session.char.id), set())
                await witness.time_sync()
            await self.wait_empty()
            async with self.client() as b:
                await self.load(b, 2)
                self.assertEqual(b.properties['friends']['friend_requests'], [])
                self.assertEqual((await self.event(b, 27))['id'], aid)
                await b.call('chat_send_message', dict(c='personal', to_pid=aid, msg='陌生人'))
                self.assertEqual((await b._receive_rpc('client_sync', 2))[1]['status'],
                                 b'level_required')
            await self.wait_empty()

    async def test_block_severs_both_sides_and_unblock_does_not_restore_friendship(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            pa, pb_ = await self.pair(a, b)
            aid, bid = a.entity.id, b.entity.id
            await self.approved(a, b)
            await self.request(a, bid, code=5)
            await a.call('chat_send_message', dict(c='personal', to_pid=bid,
                                                   to_hostnum=self.host + 1, msg='异服'))
            self.assertEqual((await a._receive_rpc('client_sync', 2))[1]['status'],
                             b'invalid_target')
            await b.call(518824059, aid, self.host)
            self.assertEqual((await self.fields(b))['friends']['blacklist'],
                             {aid.decode(): self.host})
            self.assertEqual(await self.event(b, 6), dict(id=aid))
            self.assertEqual((await self.event(b, 10))['id'], aid)
            self.assertEqual(await self.event(a, 7), dict(id=bid))
            for p in (pa, pb_):
                self.assertFalse(await self.server.db.chat(store.friend_ids, p.session.char.id))
            for src, dst in ((a, b), (b, a)):
                await src.call('chat_send_message',
                               dict(c='personal', to_pid=dst.entity.id, msg='拒收'))
                self.assertEqual((await src._receive_rpc('client_sync', 2))[1]['status'],
                                 b'blocked')
            await b.call(735149899, aid)
            self.assertEqual((await self.fields(b))['friends']['blacklist'], {})
            self.assertEqual(await self.event(b, 11), dict(pid=aid))
            await b.call(1345617681, aid)
            await self.event(b, 6, 7)
        await self.wait_empty()

    async def test_crossed_requests_simultaneous_acceptance_and_bilateral_removal(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            pa, pb_ = await self.pair(a, b)
            await self.qualify(a)
            await self.qualify(b)
            aid, bid = a.entity.id, b.entity.id
            for sender, recipient in ((a, b), (b, a)):
                await self.request(sender, recipient.entity.id)
                inbox = (await self.fields(recipient))['friends']['friend_requests']
                self.assertEqual([row[0] for row in inbox], [sender.entity.id])
                await self.event(recipient, 28)
            await asyncio.gather(a.call(1594973474, bid), b.call(1594973474, aid))
            events = set()
            for viewer, peer in ((a, b), (b, a)):
                self.assertEqual((await self.fields(viewer))['friends']['friend_requests'], [])
                first = await self.packet(viewer)
                events.add(first['event'])
                self.assertEqual((first['errcode'], first['data']['id']), (1, peer.entity.id))
                self.assertEqual(await self.event(viewer, 26), dict(pid=peer.entity.id))
                if first['event'] == 5:
                    await self.event(viewer, 4, 5)  # second approval found the existing pair
                await viewer.time_sync()
            self.assertEqual(events, {4, 5})
            self.assertEqual(await self.server.db.chat(store.friend_ids, pa.session.char.id),
                             {pb_.session.char.id})
            await a.call(1345617681, bid)
            self.assertEqual(await self.event(a, 6), dict(id=bid))
            self.assertEqual(await self.event(b, 7), dict(id=aid))
            self.assertFalse(await self.server.db.chat(store.friend_ids, pb_.session.char.id))
        await self.wait_empty()
