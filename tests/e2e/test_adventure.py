"""TW chat, confirm and collection RPCs on a disposable loopback server."""
from dataclasses import replace
import time
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services import adventure, task_collection
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_area_fields, read_prop
from .world_case import WorldCase


class Adventure(WorldCase):
    client = WorldCase.client_with_residents

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True, auto_chapter=True)

    @staticmethod
    def current(c):
        return c.properties['tasks_data']['current_task_id'][1]

    async def call(self, client, name, *args):
        await client.call(self.server.rpc_catalog.get(name).index, *args)

    async def reply(self, client, name):
        msg = await client.expect(11, pb.AreaMessage)
        self.assertEqual((msg.id, msg.method.index), (client.entity.id, self.server.rpc_catalog.get(name).index))
        return read_prop(msg.param) or []

    async def notice(self, c, tid, no, event, *fields):
        self.assertEqual(await self.reply(c, 'task_event_from_server'),
                         [tid, {'task_no': no}, event, list(fields)])

    async def delta(self, client):
        msg = await client.expect(10, pb.AoiProp)
        self.assertEqual(msg.guid, client.entity.guid)
        return apply_area_updates(client.properties, msg.props)

    async def jiangnan(self, c):
        await self.admin.execute('@map 5', guid=c.entity.guid)
        self.assertEqual(await c.transferred(), 5)
        await self.arrived(c)

    async def approach(self, c, marker, kind):
        await self.admin.execute('@tp ' + marker, guid=c.entity.guid)
        await c.correction()
        await c.expect(9, pb.AoiGuid)
        msg = await c.expect(12, pb.AreaCreateEntityMsg)
        self.assertEqual(msg.name, kind)
        return msg

    async def meet(self, c):
        await self.jiangnan(c)
        npc = await self.approach(c, 'point663', b'BattleNpc')
        self.assertEqual(read_area_fields(npc.props.props), {'No': 3669, 'serial_id': 663})
        return dict(npc_id=npc.id, npc_no=3669)

    async def offer(self, c, npc):
        with patch('hjyy.services.adventure.random.random', return_value=.299):
            await self.call(c, 'chat_with_npc_begin', npc)
            await self.call(c, 'chat_with_npc_end', npc)
            state = (await self.delta(c))['adventure']
        expires = state['waiting_adventure'][295]
        self.assertLessEqual(abs(expires - int(time.time()) - 300), 2)
        self.assertEqual(await self.reply(c, 'adventure_do_event'),
                         [dict(event=1, errcode=1, data=dict(idx=295, expire_ts=expires))])
        self.assertNotIn('finished', state)
        return expires

    async def open(self, c):
        player = await self.enter(c)
        await self.admin.execute('@lv 68', guid=c.entity.guid)
        await self.delta(c)
        npc = await self.meet(c)
        await self.offer(c, npc)
        await self.call(c, 'adventure_confirm_trig', 295, True)
        state = await self.delta(c)
        self.assertEqual(state['adventure']['finished'], {295: 1})
        tid = self.current(c)
        await self.notice(c, tid, 5292, 7970002)
        self.assertEqual(await self.reply(c, 'adventure_do_event'),
                         [dict(event=3, errcode=1, data=dict(idx=295))])
        await self.call(c, 'adventure_confirm_trig', 295)
        await c.time_sync()
        return player, tid

    async def finish(self, c, tid, no):
        await self.call(c, 'finish_npc_dialog', tid)
        await self.call(c, 'finish_task', tid)
        await self.call(c, 'finish_task', tid)
        await self.delta(c)
        await self.notice(c, tid, no, 7970003, b'finish_dialog')
        final = await self.delta(c)
        self.assertEqual(final['tasks_data'][tid.decode()]['state'], 4)
        self.assertEqual(final['tasks_finish_map'][no], 1)
        await self.notice(c, tid, no, 7970005)
        changes = await self.delta(c)
        self.assertNotIn('tasks_finish_map', changes)
        self.assertEqual(await self.reply(c, 'finish_task_back'), [1, 0, {'task_no': no}, tid])
        nxt = self.current(c)
        await self.notice(c, nxt, no + 1, 7970002)
        if no + 1 == 5311:
            # This dog is only 5.47 away from 林客. The next world tick
            # publishes it even if the player has not moved yet.
            change = await c.expect(9, pb.AoiGuid)
            self.last_dog = await c.expect(12, pb.AreaCreateEntityMsg)
            self.assertEqual(list(change.enter), [self.last_dog.guid])
            self.assertEqual(self.last_dog.name, b'CollectedEntity')
            fields = read_area_fields(self.last_dog.props.props)
            self.assertEqual(fields['No'], adventure.COLLECTIONS[5311])
        await c.time_sync()
        return nxt

    async def counter(self, c, node, count):
        msg = await c.expect(10, pb.AoiProp)
        self.assertEqual((msg.guid, read_area_fields(msg.props)), (node.guid, dict(collector_num=count)))

    async def begin(self, c, node, no):
        await self.call(c, 'collect_in_task', node.id)
        self.assertEqual(await self.reply(c, 'rpc_start_show_collect_bar'), [str(no).encode(), node.id])
        await self.counter(c, node, 1)

    async def complete(self, c, node, tid, no):
        changed = await self.delta(c)
        self.assertEqual(changed['tasks_data'][tid.decode()]['need_collection_stuff_num'],
                         {adventure.COLLECTIONS[no]: 1})
        await self.notice(c, tid, no, 7970003, b'need_collection_stuff_num')
        self.assertEqual(await self.reply(c, 'rpc_hide_collect_bar'), [])
        self.assertEqual(list((await c.expect(9, pb.AoiGuid)).remove), [node.guid])

    async def test_chat_gates_probability_decline_and_expiry(self):
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            npc = await self.meet(c)
            with patch('hjyy.services.adventure.random.random', return_value=.3) as roll:
                await self.call(c, 'chat_with_npc_begin', npc)
                await self.call(c, 'chat_with_npc_end', npc)
                await c.time_sync()
                roll.assert_not_called()
                await self.admin.execute('@lv 68', guid=c.entity.guid)
                await self.delta(c)
                await self.call(c, 'chat_with_npc_end', npc)
                await self.call(c, 'chat_with_npc_begin', dict(npc, npc_id=c.entity.id))
                await self.call(c, 'chat_with_npc_end', npc)
                await self.call(c, 'adventure_confirm_trig', 295, True)
                await self.call(c, 'chat_with_npc_begin', npc)
                await self.call(c, 'chat_with_npc_end', npc)
                await self.call(c, 'chat_with_npc_end', npc)
                await c.time_sync()
                roll.assert_called_once_with()
            self.assertFalse(player.actor.properties.has_root('adventure'))
            await self.offer(c, npc)
            for idx, opt in [(1, 1), (295, -1), (295, b'1')]:
                await self.call(c, 'adventure_confirm_trig', idx, opt)
            await c.time_sync()
            await self.call(c, 'adventure_confirm_trig', 295, False)
            self.assertEqual((await self.delta(c))['adventure'], {})
            self.assertEqual(await self.reply(c, 'adventure_do_event'),
                             [dict(event=3, errcode=1, data=dict(idx=295))])
            expires = await self.offer(c, npc)
            async with player.lock:
                with patch('hjyy.services.adventure.time.time', return_value=expires):
                    await adventure.expire_locked(self.world, player)
            self.assertEqual((await self.delta(c))['adventure'], {})
            self.assertEqual(await self.reply(c, 'adventure_do_event'),
                             [dict(event=3, errcode=2, data=dict(idx=295))])
            await self.call(c, 'adventure_confirm_trig', 295)
            await c.time_sync()
            self.assertEqual(player.actor.properties.snapshot_root('tasks_data', View.OWNER), {})

    async def test_prompt_survives_login_and_separate_tracking_survives_completion(self):
        await self.start()
        async with self.client() as c:
            await self.enter(c)
            await self.call(c, 'loading_completed', {})
            await self.delta(c)
            main = self.current(c)
            await self.notice(c, main, 15229, 7970002)
            await self.reply(c, 'task_play_fetch_animation')
            await self.admin.execute('@lv 68', guid=c.entity.guid)
            await self.delta(c)
            expires = await self.offer(c, await self.meet(c))
        await self.wait_empty()
        async with self.client() as c:
            await self.enter(c)
            self.assertEqual(self.current(c), main)
            self.assertEqual(c.properties['adventure']['waiting_adventure'], {295: expires})
            await self.meet(c)
            await self.call(c, 'adventure_confirm_trig', 295)
            await self.delta(c)
            tid = self.current(c)
            await self.notice(c, tid, 5292, 7970002)
            await self.reply(c, 'adventure_do_event')
            await self.call(c, 'rpc_change_current_task', [tid, main])
            await self.delta(c)
            await self.call(c, 'finish_npc_dialog', tid)
            await self.call(c, 'finish_task', tid)
            await self.delta(c)
            await self.notice(c, tid, 5292, 7970003, b'finish_dialog')
            await self.delta(c)
            await self.notice(c, tid, 5292, 7970005)
            await self.delta(c)
            await self.reply(c, 'finish_task_back')
            nxt = next(k for k, item in c.properties['tasks_data'].items()
                       if isinstance(item, dict) and item.get('No') == 5293)
            await self.notice(c, nxt.encode(), 5293, 7970002)
            self.assertEqual(self.current(c), main)
            await c.time_sync()

    async def test_private_dog_distance_interrupt_duration_reconnect_and_durable_counter(self):
        await self.start()
        async with self.client() as c:
            player, tid = await self.open(c)
            await self.call(c, 'finish_task', tid)
            self.assertEqual(await self.reply(c, 'finish_task_back'), [0, 10, {'task_no': 5292}, tid])
            tid = await self.finish(c, tid, 5292)
            await self.call(c, 'finish_npc_dialog', tid)
            await self.call(c, 'finish_task', tid)
            self.assertEqual(await self.reply(c, 'finish_task_back'), [0, 55, {'task_no': 5293}, tid])
            node = await self.approach(c, 'task', b'CollectedEntity')
            self.assertEqual(read_area_fields(node.props.props), dict(
                No=3012, collect_tag=1, collector_num=0, extra_data=dict(task_id=tid), VPlayer=c.entity.id))
            self.assertNotIn(node.guid, self.world.candidates(5))
            x, y, z = self.world.tw.get('tasks', 5293)['collection_stuff_pos']
            self.assertEqual(c.xyz, (x, y, z))
            async with self.client() as b:
                visitor = await self.enter(b, 2)
                await self.jiangnan(b)
                async with visitor.lock:
                    await self.world.transform_locked(visitor, c.xyz, c.yaw, source='test')
                await b.correction()
                public = await self.appears(b, c)
                await self.appears(c, b)
                self.assertNotIn('adventure', public)
                self.assertNotIn('tasks_data', public)
                self.assertNotIn(node.guid, visitor.view.members)
                await self.call(b, 'collect_in_task', node.id)
                self.assertEqual(await self.reply(b, 'rpc_cannot_collect'), [b'', b''])
                await self.call(b, 'finish_npc_dialog', tid)
                await self.call(b, 'finish_task', tid)
                await b.time_sync()
                self.assertIsNone(player.view.collection.deadline)
                await self.begin(c, node, 3012)
                self.assertEqual(await self.reply(b, 'sync_by_id'),
                                 [c.entity.id, 28, [dict(No=3012, fake=0, yaw=c.yaw, bubble_idx=-1)]])
                await self.call(c, 'rpc_abandon_collect')
                self.assertEqual(await self.reply(c, 'rpc_hide_collect_bar'), [])
                await self.counter(c, node, 0)
                self.assertEqual(await self.reply(b, 'sync_by_id'),
                                 [c.entity.id, 29, [dict(bubble_idx=-1, normal_leave=0)]])
            await self.removed(c, b)
            async with player.lock:
                await self.world.transform_locked(player, (x, y + 4.1, z), c.yaw, source='test')
            await c.correction()
            await self.call(c, 'collect_in_task', node.id)
            self.assertEqual(await self.reply(c, 'rpc_cannot_collect'), [node.id, b''])
            await self.admin.execute('@tp task', guid=c.entity.guid)
            await c.correction()
            await self.begin(c, node, 3012)
            await self.call(c, 'collect_in_task', node.id)
            await self.call(c, 'rpc_abandon_collect', b'E_GIVEUP')
            self.assertEqual(await self.reply(c, 'rpc_hide_collect_bar'), [])
            await self.counter(c, node, 0)
            await self.begin(c, node, 3012)
            await c.send(c.movement(x + .1, y, z, yaw=c.yaw, speed=1))
            self.assertEqual(await self.reply(c, 'rpc_hide_collect_bar'), [])
            await self.counter(c, node, 0)
            await self.begin(c, node, 3012)
            self.assertNotIn('need_collection_stuff_num', c.properties['tasks_data'][tid.decode()])
        await self.wait_empty()
        async with self.client() as c:
            player = await self.enter(c)
            self.assertNotIn('need_collection_stuff_num', c.properties['tasks_data'][tid.decode()])
            await self.jiangnan(c)
            fresh = await self.approach(c, 'task', b'CollectedEntity')
            self.assertNotEqual(fresh.id, node.id)
            for stale in [node.id, tid, 3012]:
                await self.call(c, 'collect_in_task', stale)
                self.assertEqual(await self.reply(c, 'rpc_cannot_collect'), [b'', b''])
            started = time.monotonic()
            await self.begin(c, fresh, 3012)
            await self.call(c, 'finish_task', tid)
            self.assertEqual(await self.reply(c, 'finish_task_back'), [0, 55, {'task_no': 5293}, tid])
            await self.complete(c, fresh, tid, 5293)
            self.assertGreaterEqual(time.monotonic() - started, 3.0)
            await self.call(c, 'collect_in_task', fresh.id)
            self.assertEqual(await self.reply(c, 'rpc_cannot_collect'), [b'', b''])
        await self.wait_empty()
        async with self.client() as c:
            player = await self.enter(c)
            self.assertEqual(c.properties['tasks_data'][tid.decode()]['need_collection_stuff_num'], {3012: 1})
            await self.jiangnan(c)
            await self.admin.execute('@tp task', guid=c.entity.guid)
            await c.correction()
            await c.time_sync()
            self.assertIsNone(player.view.collection)
            await self.finish(c, tid, 5293)
            self.assertEqual(c.properties['base']['exp'], self.world.tw.level_start(68) + 1000)
            self.assertNotIn('adventure', player.actor.properties.snapshot(View.OBSERVER))

    async def test_ten_verified_collections_and_block_final_partial_payout(self):
        self.config = replace(self.config, draft_kill_rewards=False)
        await self.start()
        async with self.client() as c:
            # This test advances only collection deadlines. Keep periodic HP/MP
            # regeneration packets out of the strictly ordered task assertions.
            self.enterContext(patch('hjyy.services.recovery.wall_ms', return_value=int(time.time() * 1000)))
            player, tid = await self.open(c)
            for number in range(5292, 5313):
                if number in adventure.COLLECTIONS:
                    if number == 5311:
                        node = self.last_dog
                        await self.admin.execute('@tp task', guid=c.entity.guid)
                        await c.correction()
                    else:
                        node = await self.approach(c, 'task', b'CollectedEntity')
                    await self.begin(c, node, adventure.COLLECTIONS[number])
                    async with player.lock:
                        # The separate reconnect test runs the actual three seconds.
                        deadline = player.view.collection.deadline
                        await task_collection.tick_locked(self.world, player, deadline - .001)
                        self.assertIsNotNone(player.view.collection)
                        await task_collection.tick_locked(self.world, player, deadline)
                    await self.complete(c, node, tid, number)
                elif number == 5312:
                    # The last dog is 5.47 from 林客, visible but too far to talk.
                    self.assertIn(self.world.adventure_npc.guid, player.view.members)
                    await self.call(c, 'finish_npc_dialog', tid)
                    await self.call(c, 'finish_task', tid)
                    self.assertEqual(await self.reply(c, 'finish_task_back'), [0, 18, {'task_no': 5312}, tid])
                    await self.admin.execute('@tp task', guid=c.entity.guid)
                    await c.correction()
                elif number != 5292:
                    await self.approach(c, 'task', b'BattleNpc')
                tid = await self.finish(c, tid, number)
            self.assertEqual(c.properties['base']['exp'], self.world.tw.level_start(68) + 21 * 500)
            await self.call(c, 'finish_npc_dialog', tid)
            await self.delta(c)
            await self.notice(c, tid, 5313, 7970003, b'finish_dialog')
            before = player.actor.properties.snapshot(View.STORE)
            await self.call(c, 'finish_task', tid)
            self.assertEqual(await self.reply(c, 'finish_task_back'), [0, 5, {'task_no': 5313}, tid])
            self.assertEqual(before, player.actor.properties.snapshot(View.STORE))
            self.assertNotIn(5313, before['tasks_finish_map'])
            self.assertNotIn('finally_finished', before['adventure'])
