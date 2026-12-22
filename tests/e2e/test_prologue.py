"""TW prologue: fresh character, movement, correct ownership, replay and rollback."""
from dataclasses import replace
from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, game_frame, prop, read_prop
from .world_case import WorldCase


class Prologue(WorldCase):
    share = False

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True, auto_chapter=True)

    async def packet(self, c, name):
        message = await c.expect(11, pb.AreaMessage)
        self.assertEqual(message.method.index, self.server.rpc_catalog.get(name).index)
        return read_prop(message.param)

    async def delta(self, c):
        msg = await c.expect(10, pb.AoiProp)
        self.assertEqual(msg.guid, c.entity.guid)
        return apply_area_updates(c.properties, msg.props)

    def tid(self, c, number):
        tasks = c.properties['tasks_data']
        previous, key = tasks['current_task_id']
        self.assertEqual(previous, b'')
        self.assertEqual(tasks[key.decode()]['No'], number)
        self.assertEqual(tasks[key.decode()]['state'], 3)
        return key

    async def call(self, c, name, *args):
        await c.call(self.server.rpc_catalog.get(name).index, *args)

    async def named(self, c, name, **values):
        request = pb.AreaMessage(type=pb.AreaMessage.MT_CLIENT_GAME, id=c.entity.id, guid=c.entity.guid,
                                 method=pb.Md5OrIndex(index=self.server.rpc_catalog.get(name).index),
                                 param=prop(values))
        await c.send(game_frame(9, request))

    async def notice(self, c, key, no, code, fields=()):
        self.assertEqual(await self.packet(c, 'task_event_from_server'),
                         [key, {'task_no': no}, code, list(fields)])

    async def completed(self, c, key, no):
        shown = (await self.delta(c))['tasks_data']
        self.assertEqual(shown[key.decode()]['state'], 4)
        self.assertEqual(shown['current_task_id'][0], key)
        await self.notice(c, key, no, 7970005)
        result = await self.delta(c)
        self.assertNotIn(key.decode(), result['tasks_data'])
        return result

    async def finish(self, c, no, post):
        key = self.tid(c, no)
        for _ in range(2):
            await self.call(c, 'finish_task', key)
        result = await self.completed(c, key, no)
        self.assertEqual(result['tasks_finish_map'][no], 1)
        self.assertNotIn(key.decode(), result['tasks_data'])
        self.assertEqual(await self.packet(c, 'finish_task_back'), [1, 0, {'task_no': no}, key])
        await self.notice(c, self.tid(c, post), post, 7970002)
        await c.time_sync()
        return result

    async def approach(self, c):
        target = await self.admin.execute('@tp task', guid=c.entity.guid)
        xyz, yaw = await self.packet(c, 'on_transform_updated')
        for actual, expected in zip(xyz, target['position'], strict=True):
            self.assertAlmostEqual(actual, expected, places=3)
        await c.send(c.movement(*xyz, yaw=yaw, speed=0))

    async def test_fresh_offer_and_successor_replay_wrong_distance_and_relogin(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                owner, _ = await self.pair(a, b)
                await self.call(a, 'loading_completed', {})
                await self.delta(a)
                tid = self.tid(a, 15229)
                await self.notice(a, tid, 15229, 7970002)
                self.assertEqual(await self.packet(a, 'task_play_fetch_animation'), [{'task_no': 15229}])
                before = owner.actor.properties.revision
                await self.call(a, 'loading_completed', {})
                await self.call(a, 'fetch_task', tid)
                self.assertEqual(await self.packet(a, 'fetch_task_back'), [0, 5])
                await self.call(b, 'finish_task', tid)
                await b.time_sync()
                await self.admin.execute('@chapter replay', guid=a.entity.guid)
                await self.notice(a, tid, 15229, 7970002)
                self.assertEqual(owner.actor.properties.revision, before)
                for number, post in ((15229, 15251), (15251, 50591)):
                    tid = self.tid(a, number)
                    await self.approach(a)
                    await self.delta(a)
                    await self.notice(a, tid, number, 7970003, [b'finish_enter_trap'])
                    await self.finish(a, number, post)
                self.assertEqual(a.properties['base']['gold'], 1000)
                key = self.tid(a, 50591)
                self.assertNotIn('tasks_data', owner.actor.properties.snapshot(View.OBSERVER))
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                owner = await self.enter(a)
                self.assertEqual(self.tid(a, 50591), key)
                await self.call(a, 'loading_completed', {})
                await self.admin.execute('@tp task', guid=a.entity.guid)
                await self.packet(a, 'on_transform_updated')
                await self.call(a, 'finish_task_position', key)
                await self.delta(a)
                await self.notice(a, key, 50591, 7970003, [b'finish_target_position'])
                await self.finish(a, 50591, 15230)
                key = self.tid(a, 15230)
                await self.admin.execute('@tp home', guid=a.entity.guid)
                await self.packet(a, 'on_transform_updated')
                rev = owner.actor.properties.revision
                await self.call(a, 'try_finish_task_event', key)
                self.assertEqual(await self.packet(a, 'finish_task_event_back'),
                                 [0, 18, key, {'task_no': 15230}])
                self.assertEqual(owner.actor.properties.revision, rev)
                await self.approach(a)
                await self.call(a, 'try_finish_task_event', key)
                await self.delta(a)
                await self.notice(a, key, 15230, 7970003, [b'finish_task_event'])
                self.assertEqual(await self.packet(a, 'finish_task_event_back'),
                                 [1, 0, key, {'task_no': 15230}])
                await self.finish(a, 15230, 15252)
                normal = self.world.normal_items
                size = normal.limits(366003)[0]

                def fill(draft):
                    normal.grant(draft, 366003, (normal.slots - 1) * size)
                    return b'filled'

                await self.world.change(owner.actor.guid, 'test.capacity', fill)
                await self.delta(a)
                before = owner.actor.properties.snapshot(View.STORE)
                key = self.tid(a, 15252)
                await self.call(a, 'finish_task', key)
                self.assertEqual(await self.packet(a, 'finish_task_back'),
                                 [0, 119, {'task_no': 15252}, key])
                self.assertEqual(owner.actor.properties.snapshot(View.STORE), before)

                def free(draft):
                    draft[NORMAL_BAG] = {'capacity': normal.slots}
                    return b'freed'

                await self.world.change(owner.actor.guid, 'test.release', free)
                await self.delta(a)
                result = await self.finish(a, 15252, 15235)
                self.assertEqual(result['base']['gold'], 2000)
                self.assertEqual({v['No']: v['wc'] for _, v in item_entries(result[NORMAL_BAG])},
                                 {315000: 30, 316001: 30})
            await self.wait_empty()

    async def test_disconnect_during_and_after_reward_then_recover_once(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                owner = await self.enter(a)
                await self.call(a, 'loading_completed', {})
                await self.delta(a)
                first = self.tid(a, 15229)
                await self.notice(a, first, 15229, 7970002)
                await self.packet(a, 'task_play_fetch_animation')
                for no in (15229, 15251):
                    key = self.tid(a, no)
                    await self.approach(a)
                    await self.delta(a)
                    await self.notice(a, key, no, 7970003, [b'finish_enter_trap'])
                    if no == 15229:
                        await self.finish(a, no, 15251)
                before = owner.actor.properties.snapshot(View.STORE)
                revision = owner.actor.properties.revision
                with self.assertRaises(ValueError):
                    await self.admin.execute('@chapter interrupt rollback')
                lab = Console(self.world, test_settlement=True)
                await lab.execute('@chapter interrupt lost')
                with self.assertRaises(ValueError):
                    await lab.execute('@chapter interrupt rollback')
                await lab.execute('@chapter interrupt cancel')
                await lab.execute('@chapter interrupt rollback')
                await self.call(a, 'finish_task', key)
                await self.expect_closed(a)
            await self.wait_empty()
            async with self.client() as a:
                owner = await self.enter(a)
                props = owner.actor.properties
                # Relogin starts a new online JP recovery interval.
                restored = props.snapshot(View.STORE)
                self.assertGreaterEqual(restored['jump'].pop('JP_resume_ts'), before['jump'].pop('JP_resume_ts'))
                self.assertEqual(restored, before)
                self.assertEqual(props.revision, revision)
                self.assertEqual(self.tid(a, 15251), key)
                self.assertFalse(await server.db.pending(props.entity_id))
                await lab.execute('@chapter interrupt lost')
                await self.call(a, 'finish_task', key)
                await self.expect_closed(a)
            await self.wait_empty()
            pending, = await server.db.pending(props.entity_id)
            self.assertEqual(pending.revision, revision + 1)
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                owner = await self.enter(a)
                after = self.tid(a, 50591)
                self.assertEqual(a.properties['base']['gold'], 1000)
                for _ in range(2):
                    await self.call(a, 'loading_completed', {})
                    await self.call(a, 'finish_task', key)
                await self.notice(a, after, 50591, 7970002)
                await a.time_sync()
                props = owner.actor.properties
                self.assertEqual(props.revision, revision + 1)
                self.assertEqual(props.snapshot(View.STORE)['base']['gold'], 1000)
                self.assertEqual(await server.db.pending(props.entity_id), [])
            await self.wait_empty()

    async def go_to_receiver(self, client):
        if client.map_no != 5:
            await self.admin.execute('@map 5', guid=client.entity.guid)
            self.assertEqual(await client.transferred(), 5)
            await self.arrived(client)
        await self.admin.execute('@tp task', guid=client.entity.guid)
        await client.correction()
        await client.expect(9, pb.AoiGuid)
        npc = await client.expect(12, pb.AreaCreateEntityMsg)
        self.assertEqual((npc.name, npc.guid), (b'Npc', self.world.task_receiver.guid))

    async def test_jiangnan_debits_one_verified_instance_and_resumes_dialogue(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as c:
                owner = await self.enter(c)
                guid = c.entity.guid
                await self.call(c, 'loading_completed', {})
                await self.delta(c)
                main = self.tid(c, 15229)
                await self.notice(c, main, 15229, 7970002)
                await self.packet(c, 'task_play_fetch_animation')
                with self.assertRaises(ValueError):
                    await self.admin.execute('@chapter offer 19080', guid=guid)
                await self.admin.execute('@map 5', guid=guid)
                self.assertEqual(await c.transferred(), 5)
                await self.arrived(c)
                await self.admin.execute('@chapter offer 19080', guid=guid)
                await self.delta(c)
                key = self.tid(c, 19080)
                await self.notice(c, key, 19080, 7970002)
                task = c.properties['tasks_data'][key.decode()]
                self.assertEqual(task['normal_stuffs_num'], {902001: 0})
                self.assertEqual(task['normal_stuffs_num_need'], {902001: 1})
                await self.admin.execute('@add 902001 2', guid=guid)
                change = await self.delta(c)
                self.assertEqual(change['tasks_data'][key.decode()]['normal_stuffs_num'], {902001: 2})
                await self.notice(c, key, 19080, 7970003, [b'normal_stuffs_num'])
                iid, _ = next(item_entries(change[NORMAL_BAG]))
                item = {iid: {'No': 902001, 'count': 1}}
                prior = owner.actor.properties.snapshot(View.STORE)
                await self.call(c, 'task_finish_hand_in_npc', key, item)
                await self.call(c, 'finish_npc_dialog', key)
                await c.time_sync()
                self.assertEqual(owner.actor.properties.snapshot(View.STORE), prior)
                await self.go_to_receiver(c)
                await self.call(c, 'finish_task_position', key)
                await self.delta(c)
                await self.notice(c, key, 19080, 7970003, [b'finish_target_position'])
                before = owner.actor.properties.revision
                for fake in ({}, {iid: {'No': 902001, 'count': 2}}, {'0' * 24: item[iid]}):
                    await self.call(c, 'task_finish_hand_in_npc', key, fake)
                await c.time_sync()
                self.assertEqual(owner.actor.properties.revision, before)
                for _ in range(2):
                    await self.call(c, 'task_finish_hand_in_npc', key, item)
                delta = await self.delta(c)
                self.assertEqual(delta[NORMAL_BAG][iid]['wc'], 1)
                await self.notice(c, key, 19080, 7970003,
                                  [b'finish_hand_in_npc', b'finish_hand_normal_stuffs', b'normal_stuffs_num'])
                await c.time_sync()
                self.assertEqual(owner.actor.properties.revision, before + 1)
                self.assertNotIn('tasks_data', owner.actor.properties.snapshot(View.OBSERVER))
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as c:
                owner = await self.enter(c)
                self.assertEqual(self.tid(c, 19080), key)
                self.assertEqual(c.properties[NORMAL_BAG][iid]['wc'], 1)
                await self.go_to_receiver(c)
                await self.call(c, 'finish_task', key)
                self.assertEqual(await self.packet(c, 'finish_task_back'),
                                 [0, 10, {'task_no': 19080}, key])
                await self.call(c, 'finish_npc_dialog', key)
                await self.delta(c)
                await self.notice(c, key, 19080, 7970003, [b'finish_dialog'])
                for _ in range(2):
                    await self.call(c, 'finish_task', key)
                result = await self.completed(c, key, 19080)
                self.assertEqual(self.tid(c, 15229), main)
                self.assertEqual(result['tasks_finish_map'][19080], 1)
                self.assertEqual(result['base']['level'], 3)
                self.assertEqual(result['base']['exp'], 500)
                self.assertEqual(await self.packet(c, 'finish_task_back'), [1, 0, {'task_no': 19080}, key])
                await c.time_sync()
                with self.assertRaises(ValueError):
                    await self.admin.execute('@chapter offer 19080', guid=c.entity.guid)
            await self.wait_empty()

    async def test_tutorial_glider_requires_matching_start_end_and_does_not_finish_task(self):
        from hjyy.services import chapter, chapter_rules as rules
        await self.start()
        async with self.client() as c, self.client() as other:
            player, _ = await self.pair(c, other)

            def prepare(state):
                chain = rules.route(self.world.tw, state['base']['school'])
                state[chapter.FINISHED] = dict.fromkeys(chain[:chain.index(15257)], True)
                chapter._start(state[chapter.TASKS], 15257)
                return b'prepared'

            await self.world.change(player.actor.guid, 'test.summit', prepare)
            await self.delta(c)
            await self.approach(c)
            key = self.tid(c, 15257)
            await self.call(c, 'finish_task_position', key)
            await self.delta(c)
            await self.notice(c, key, 15257, 7970003, [b'finish_target_position'])
            await self.call(c, 'finish_task', key)
            await self.packet(c, 'task_play_finish_animation')
            await self.call(c, 'finish_task_animation', key)
            await self.delta(c)
            await self.notice(c, key, 15257, 7970003, [b'finish_animation'])
            await self.call(c, 'finish_task', key)
            await self.completed(c, key, 15257)
            await self.packet(c, 'finish_task_back')
            await self.notice(c, self.tid(c, 15259), 15259, 7970002)
            self.assertEqual(await self.packet(c, 'task_play_fetch_animation'), [{'task_no': 15259}])
            summit, revision = player.actor.pose, player.actor.properties.revision
            intro = dict(cutscene_no=15242, cutscene_id=c.entity.id, skill_id_interrupted=0)
            end = dict(cutscene_no=15242, cutscene_id=c.entity.id, skip=False, save=True)
            await self.named(c, 'rpc_stop_cutscene', **end)
            await self.named(c, 'rpc_start_cutscene', **intro)
            await self.named(other, 'rpc_stop_cutscene', **end)
            await other.time_sync()
            for wrong in (dict(cutscene_no=15251), dict(cutscene_id=other.entity.id), dict(save=False)):
                await self.named(c, 'rpc_stop_cutscene', **(end | wrong))
            await c.time_sync()
            self.assertEqual(player.actor.pose, summit)
            await self.named(c, 'rpc_stop_cutscene', **end)
            pos, yaw = await c.correction()
            self.assertEqual(tuple(pos), (130., -24., 181.))
            self.assertAlmostEqual(yaw, 2.6, places=5)
            await self.named(c, 'rpc_start_cutscene', **intro)
            await self.named(c, 'rpc_stop_cutscene', **end)
            ground = self.world.tw.get('spaces.s74.trap', 14)['position'][1]
            await c.send(c.movement(pos[0], ground, pos[2], yaw=yaw, speed=0))
            await c.time_sync()
            self.assertEqual(player.actor.properties.revision, revision)
            self.assertNotIn(15259, player.actor.properties.snapshot_root(chapter.FINISHED, View.OWNER))
            self.assertEqual(self.server.counters['rejected_moves'], 0)

    async def test_validated_chapter_exit_uses_the_archived_position_once(self):
        from hjyy.services import chapter, chapter_rules
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as c:
                player = await self.enter(c)
                guid = player.actor.guid

                def prepare(state):
                    chain = chapter_rules.route(self.world.tw, state['base']['school'])
                    state[chapter.FINISHED] = dict.fromkeys(chain[:chain.index(15246)], True)
                    chapter._start(state[chapter.TASKS], 15246)
                    return b'prepared'

                await self.world.change(guid, 'test.exit', prepare)
                await self.delta(c)
                key = self.tid(c, 15246)
                expected_yaw = player.actor.body.yaw
                for _ in range(2):
                    await self.call(c, 'finish_task', key)
                xyz, yaw = await c.correction()
                expected = self.world.tw.get('tasks', 15246)['finish_space_position']
                for a, b in zip(xyz, expected, strict=True):
                    self.assertAlmostEqual(a, b, places=4)
                self.assertAlmostEqual(yaw, expected_yaw, places=4)
                await self.completed(c, key, 15246)
                await self.packet(c, 'finish_task_back')
                await self.notice(c, self.tid(c, 15247), 15247, 7970002)
                if 2 in self.world.tw.get('tasks', 15247).get('animation_type', ()):
                    await self.packet(c, 'task_play_fetch_animation')
                await c.time_sync()
                self.assertEqual(player.actor.body.position, expected)
            await self.wait_empty()

    async def test_visible_npc_dialog_needs_both_ids_and_closes_outside_range(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as c:
                player = await self.enter(c)
                guid, npc = c.entity.guid, self.world.task_receiver
                action = 'chat_with_npc_begin'
                row = dict(npc_no=npc.template, npc_id=npc.entity.wire_id)
                await self.call(c, action, row)
                await c.time_sync()
                self.assertIsNone(player.view.dialog_npc)
                await self.admin.execute('@map 5', guid=guid)
                await c.transferred()
                await self.arrived(c)
                await self.admin.execute('@chapter offer 19080', guid=guid)
                await self.delta(c)
                await self.notice(c, self.tid(c, 19080), 19080, 7970002)
                await self.go_to_receiver(c)
                for fake in (dict(row, npc_no=2032), dict(row, npc_id=c.entity.id),
                             dict(row, npc_no=True), {}, None):
                    await self.call(c, action, fake)
                await c.time_sync()
                self.assertIsNone(player.view.dialog_npc)
                prior = player.actor.properties.revision
                await self.call(c, action, row)
                await self.call(c, 'chat_with_npc_end', dict(row, npc_no=2032))
                await c.time_sync()
                self.assertIs(player.view.dialog_npc, npc)
                await self.call(c, 'chat_with_npc_end', row)
                await c.time_sync()
                self.assertIsNone(player.view.dialog_npc)
                await self.call(c, action, row)
                await c.time_sync()
                await self.admin.execute('@tp home', guid=guid)
                await c.correction()
                await c.expect(9, pb.AoiGuid)
                await self.call(c, action, row)
                await c.time_sync()
                self.assertIsNone(player.view.dialog_npc)
                self.assertEqual(prior, player.actor.properties.revision)
            await self.wait_empty()
