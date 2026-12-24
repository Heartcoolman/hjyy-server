"""Merged Wave P4 handlers on temporary, local-only sessions."""
import asyncio
from dataclasses import replace
import time
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.services.console import Console
from hjyy.services import guild
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, game_frame, prop, read_prop
from .world_case import WorldCase


class WaveP4(WorldCase):
    share = False

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def request(self, client, method=None, /, *args, **kwargs):
        if method:
            index = self.server.rpc_catalog.get(method).index
            if kwargs:
                msg = pb.AreaMessage(type=pb.AreaMessage.MT_CLIENT_GAME, id=client.entity.id,
                                     guid=client.entity.guid, method=pb.Md5OrIndex(index=index))
                msg.param.CopyFrom(prop(kwargs))
                await client.send(game_frame(9, msg))
            else:
                await client.call(index, *args)
        await client.call('time_sync', time.time())
        packets = {4: pb.EntityInfo, 8: pb.AoiInfo, 9: pb.AoiGuid, 10: pb.AoiProp,
                   11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg}
        replies = {}
        async with asyncio.timeout(6):
            while True:
                index, msg = await client.receive(packets)
                if index == 10 and msg.guid == client.entity.guid:
                    apply_area_updates(client.properties, msg.props)
                elif index == 11 and msg.id == client.entity.id:
                    name = msg.method.md5.decode()
                    if name == 'client_sync':
                        return replies
                    replies[name] = read_prop(msg.param) or []
                    if name == 'on_teleport_in':
                        client.map_no, client.space_id, xyz, client.yaw = replies[name]
                        client.xyz = tuple(xyz)

    async def ready(self, client, number):
        player = await self.enter(client, number)
        await Console(self.world, test_balances=True).execute('@lv 64', guid=player.actor.guid)
        await self.request(client)
        return player

    async def test_school_task_cannot_be_completed_from_spawn(self):
        await self.start()
        async with self.client() as client:
            player = await self.ready(client, 1)
            props = player.actor.properties
            entries = props.snapshot_root('cycled_tasks_data', View.OWNER)
            tid, entry = next(iter(entries.items()))
            replies = await self.request(client, 'start_to_play_cycled_task',
                                         int(tid), entry['random_list'][0])
            self.assertEqual(replies['start_to_play_back'], [True, 0])
            self.assertIn(tid, props.snapshot_root('tasks_data', View.OWNER))
            await self.request(client, 'finish_task', tid.encode())
            self.assertEqual(props.snapshot_root('cycled_tasks_data', View.OWNER)[tid]['total_cnt'], 0)
            await self.request(client, 'abandon_task', tid.encode())
            self.assertNotIn(tid, props.snapshot_root('tasks_data', View.OWNER))

    async def test_solo_task_and_scene_entry_have_separate_instances(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            one, two = await self.ready(a, 1), await self.ready(b, 2)
            for client in (a, b):
                await self.request(client, 'piaomiaolu_add_ins', 100)
            tid = one.actor.properties.snapshot_root('piaomiaolu', View.OWNER)['task_ins_id']
            await self.request(b, 'try_transfer_to_task_inst', tid.encode())
            self.assertEqual(two.actor.body.spaceno, 74)
            await self.request(a, 'try_transfer_to_task_inst', tid.encode())
            await self.request(b, 'apply_enter_space', 7103, b'', {})
            for client in (a, b):
                self.assertEqual(client.map_no, 7103)
                await client.send(client.movement(*client.xyz, yaw=client.yaw, speed=0))
                await self.request(client)
            self.assertNotEqual(a.space_id, b.space_id)
            manager = self.world.piaomiaolu
            self.assertIsNotNone(manager.instance_for_player(one))
            self.assertIsNotNone(manager.instance_for_player(two))
            await self.request(a, 'apply_exit_space')
            self.assertIsNone(manager.instance_for_player(one))
            self.assertIsNotNone(manager.instance_for_player(two))

    async def test_created_guild_channel_excludes_outsiders(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.ready(a, 1)
            await self.ready(b, 2)

            def fund(state):
                state['base']['gold'] = 1000000
                return b'fund'

            async with player.lock:
                receipt = await self.world.change_locked(player, uuid4().hex, fund)
                await self.server.db.delivered(receipt)
            result = await self.request(a, 'rpc_guild_create_guild', name='青雲', intro='同道相助',
                                        force_id=4, gold_num=1000000)
            self.assertEqual(result['rpc_guild_create_guild_back'][0], guild.OK)
            self.assertEqual(player.actor.properties.snapshot_root('base', View.OWNER)['gold'], 0)
            chat = 'chat_rpc_receive_chat_message'
            replies = await self.request(a, 'chat_send_message', dict(c='guild', msg='同門相聚'))
            self.assertIn(chat, replies)
            self.assertNotIn(chat, await self.request(b))
            props = player.actor.properties
            gid = props.snapshot_root('guild', View.OWNER)['gid']
            await self.request(b, 'apply_enter_space', 10001, gid, {})
            self.assertEqual(b.map_no, 74)
            await self.request(a, 'apply_enter_space', 10001, gid, {})
            self.assertEqual(a.map_no, 10001)
            await a.send(a.movement(*a.xyz, yaw=a.yaw, speed=0))
            reply = await self.request(a, 'start_to_play_cycled_task', 5, -1)
            self.assertFalse(reply['start_to_play_back'][0])
            npc = self.world.tw.get('spaces.s10001.npc', 1)
            async with player.lock:
                await self.world.transform_locked(player, npc['position'], a.yaw, source='guild_test')
            reply = await self.request(a, 'start_to_play_cycled_task', 5, -1)
            self.assertEqual(reply['start_to_play_back'], [True, 0])
            self.assertEqual(props.snapshot_root('tasks_data', View.OWNER)['5']['No'], 11023)
            await self.request(a, 'finish_task', b'5')
            self.assertIn('5', props.snapshot_root('tasks_data', View.OWNER))
            await self.request(a, 'abandon_task', b'5')
            self.assertNotIn('5', props.snapshot_root('tasks_data', View.OWNER))
