"""Loopback TW RPC shapes and a disposable social store. No device or client files."""
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.chat_contract import FRIENDS
from tests.simulator.protocol import game_frame, prop, read_area_fields, read_prop
from .test_android_local import android_identity
from .world_case import WorldCase


class Social(WorldCase):
    share = False
    users = 3

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def fields(self, client):
        update = await client.expect(10, pb.AoiProp)
        self.assertEqual(update.guid, client.entity.guid)
        return read_area_fields(update.props)

    async def callback(self, client, name):
        packet = await client.expect(11, pb.AreaMessage)
        method = self.server.rpc_catalog.get(name)
        self.assertEqual((packet.id, packet.method.index), (client.entity.id, method.index))
        return read_prop(packet.param)

    async def test_profile_keywords_private_round_trip_offline_restart_and_block(self):
        host, now = self.config.server_id, 1_800_000_000_000
        self.enterContext(patch('hjyy.services.chat_social.wall_ms', side_effect=lambda: now))
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as c:
                await self.enter(a)
                await self.enter(c, 3)
                aid = a.entity.id
                async with self.client() as b:
                    await b.connect()
                    await b.check_version()
                    await b.authenticate_identity(android_identity(self.config.users[1]))
                    await b.enter(await b.create('清月'))
                    plans = b.properties['jingmai_data']
                    self.assertEqual(set(plans), set(range(1, 11)))
                    for key, plan in plans.items():
                        self.assertEqual(plan, dict(ID=key, No=key, points={}, lines={}))
                    bid, guid = b.entity.id, b.entity.guid
                    for peer, code in ((bid, 116118), (aid, 116059)):
                        await b.call('chat_send_message', dict(c='personal', to_pid=peer, msg='试送'))
                        self.assertEqual(await self.callback(b, 'chat_do_event'),
                                         [dict(event=3, errcode=code, data={})])
                    for viewer in (a, b):
                        await self.admin.execute(f"@lv {FRIENDS['stranger_send_message_lv_limit']}",
                                                 guid=viewer.entity.guid)
                        await self.fields(viewer)
                    for name, values in (
                        ('query_player_info', dict(pid=aid)),
                        ('query_players_info', dict(pids=[aid])),
                        ('query_players_fields_info', dict(pids=[aid], fields=['base', 'appearance'])),
                    ):
                        req = pb.AreaMessage(type=pb.AreaMessage.MT_CLIENT_GAME, id=bid, guid=guid,
                            method=pb.Md5OrIndex(index=server.rpc_catalog.get(name).index),
                            param=prop(dict(callback_id=1, hostnum=host, **values)))
                        await b.send(game_frame(9, req))
                        callback, doc = await self.callback(b, 'rpc_helper_from_server')
                        self.assertEqual((callback, set(doc)), (1, {aid.decode()}))
                        info = doc[aid.decode()]
                        self.assertEqual((info['id'], info['online']), (aid, 1))
                        summary = {'nickname', 'school', 'body_type', 'server_hostnum', 'level'}
                        if name == 'query_player_info':
                            self.assertTrue(summary <= info['base'].keys())
                            self.assertEqual(info['base']['exp'], server.world.tw.level_start(info['base']['level']))
                            self.assertEqual(info['appearance'], {k: a.properties['appearance'][k]
                                                                  for k in ('hair', 'face', 'cloth')})
                            self.assertGreater(info['attr']['HP'], 0)
                            self.assertGreater(info['attr']['XIUWEI'], 0)
                            self.assertTrue({'gold', 'silver', 'face_info'}.isdisjoint(info['base']))
                            self.assertTrue({'position', 'team', 'has_views'}.isdisjoint(info))
                        else:
                            self.assertEqual(set(info['base']), summary)
                            self.assertEqual(info['appearance'], {})
                            self.assertNotIn('attr', info)
                    await b.call(518824059, aid, host)
                    await self.fields(b)
                    await self.callback(b, 'friend_do_event')
                    await b.call('chat_send_message', dict(c='personal', to_pid=aid, msg='不应出现'))
                    self.assertEqual((await self.callback(b, 'chat_do_event'))[0]['errcode'], 112072)
                    await b.call(server.rpc_catalog.get('friend_remove_blacklist').index, aid)
                    self.assertEqual((await self.fields(b))['friends']['blacklist'], {})
                    self.assertEqual((await self.callback(b, 'friend_do_event'))[0]['event'], 11)
                    await b.call(472666853, aid, host)  # FriendService.friend_set_chat_history
                    self.assertEqual((await self.fields(b))['friends']['chat_history'], [aid])
                    event, = await self.callback(b, 'friend_do_event')
                    self.assertEqual((event['event'], event['errcode']), (27, 1))
                    for src, dst in ((a, b), (b, a)):
                        await src.call('chat_send_message', dict(c='personal', to_pid=dst.entity.id,
                                                                 msg='传书', user_id=c.entity.id))
                        for viewer in (src, dst):
                            await self.fields(viewer)
                            msg = await self.chat(viewer)
                            self.assertEqual((msg['user_id'], msg['to_pid'], msg['unread']),
                                             (src.entity.id, dst.entity.id, int(viewer is dst)))
                    await b.call('chat_dec_personal_unread_num', aid, 1)
                    self.assertEqual((await self.fields(b))['chat']['personal_unread'], {})
                    self.assertEqual((await self.callback(b, 'chat_do_event'))[0]['event'], 2)
                await self.wait_left(guid)
                # Same timestamp as the last online text, including a second offline delivery.
                await a.call('chat_send_message', dict(c='personal', to_pid=bid, msg='第一封'))
                await self.fields(a)
                self.assertEqual((await self.chat(a))['msg'], '第一封'.encode())
                await a.call('chat_send_message', dict(c='personal', to_pid=bid, msg='离线'))
                await self.fields(a)
                self.assertEqual((await self.chat(a))['msg'], '离线'.encode())
                await c.call('chat_get_personal_chat_history', aid, 0)
                self.assertEqual((await self.callback(c, 'chat_do_event'))[0]['data']['c'], [])
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as b:
                await self.enter(b, 2)
                self.assertEqual(b.properties['chat']['personal_unread'], {aid.decode(): 2})
                await b.call('chat_get_personal_chat_history', aid, 0)
                history, = await self.callback(b, 'chat_do_event')
                self.assertEqual([r['unread'] for r in history['data']['c']], [0, 0, 1, 1])
                await b.call(518824059, aid, host)  # FriendService.add_blacklist
                self.assertEqual((await self.fields(b))['friends']['blacklist'], {aid.decode(): host})
                self.assertEqual((await self.callback(b, 'friend_do_event'))[0]['event'], 10)
            await self.wait_empty()
            async with self.client() as a:
                await self.enter(a)
                await a.call('chat_send_message', dict(c='personal', to_pid=bid, msg='拒收'))
                self.assertEqual((await a._receive_rpc('client_sync', 2))[1]['status'], b'blocked')
            await self.wait_empty()
