"""TW prologue: fresh character, movement, correct ownership, replay and rollback."""
import math
import time
from types import SimpleNamespace
from unittest.mock import patch
from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from hjyy.services.movement import MoveError
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from tests.movement_clock import movement_clock
from tests.simulator.client import CHARACTER
from .chapter_case import ChapterCase


class Prologue(ChapterCase):
    client = ChapterCase.client_with_residents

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
        # Isolate settlement revisions from unrelated online-gift seconds.
        now = time.time()
        self.enterContext(patch('hjyy.services.runtime.time',
                                SimpleNamespace(time=lambda: now, monotonic=time.monotonic)))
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

    async def flight_task(self, c, player, number, origin):
        from hjyy.services import chapter, chapter_rules as rules

        def prepare(state):
            chain = rules.route(self.world.tw, state['base']['school'])
            state[chapter.FINISHED] = dict.fromkeys(chain[:chain.index(number)], True)
            state[chapter.TASKS].clear()
            chapter._start(state[chapter.TASKS], number)
            return b'prepared'

        old = c.properties.get(chapter.TASKS, {})
        previous = old.get(chapter.CURRENT)
        await self.world.change(player.actor.guid, 'test.flight.' + str(number), prepare)
        if previous and previous[1]:
            await self.completed(c, previous[1], old[previous[1].decode()]['No'])
        else:
            await self.delta(c)
        async with player.lock:
            await self.world.transform_locked(player, origin, 0., source='test')
        await c.correction()
        return self.tid(c, number)

    async def test_qfly_three_verified_routes_only_publish_the_ground_endpoint(self):
        from hjyy.services import story_navigation

        await self.start()
        space = self.server.codec.wire(self.server.space.id)
        async with self.client() as c, self.client() as other:
            player, _ = await self.pair(c, other)
            for number, serial, origin, seconds in (
                    (50605, 22, (113.588, -24.696, 159.686), 4.19),
                    (50606, 48, (123.794, -15.429, 151.249), 10.05),
                    (50608, 31, (48.534, -27.148, 79.913), 10.30)):
                key = await self.flight_task(c, player, number, origin)
                end = self.world.tw.get('spaces.s74.navipoint', serial)['qinggong_coordinate']
                ground = self.world.tw.get('tasks', number)['target_position']
                now = time.monotonic()
                clock = SimpleNamespace(monotonic=lambda: now)
                with movement_clock(clock, story_navigation):
                    await self.named(c, 'start_local_move', space_id=space)
                    school = self.world.tw.get('school_show', player.actor.body.school)
                    models = dict(zip(school['bodytype'], school['model_id_2'], strict=True))
                    model = self.world.tw.get('model', models[player.actor.body.body_type])
                    point = self.world.tw.get('spaces.s74.navipoint', serial)
                    data = dict(graph=model['navigation_fly_graph'], flag=point['qinggong_choice'],
                                anim_name='qfly', dest=end)
                    await self.named(c, 'call_other_clients', rpc_name='client_sync', args=[],
                                     kwargs=dict(event=20, data=[data]))
                    await self.call(c, 'jump_change_land_state', 0)
                    await c.send(c.movement(*origin, speed=0))
                    await c.time_sync()
                    self.assertTrue(player.roof.announced)
                    self.assertIsNotNone(player.roof.anchor)
                    now += seconds / 2
                    mid = [(x + y) / 2 for x, y in zip(origin, end)]
                    mid[1] += 7
                    await c.send(c.movement(*mid, speed=0))
                    await c.time_sync()
                    self.assertEqual(player.actor.body.position, origin)
                    self.assertEqual(player.session.char.position, origin)
                    self.assertTrue(player.roof.passed)
                    now += seconds / 2
                    await c.send(c.movement(*end, speed=0))
                    await self.named(other, 'stop_local_move', pos=end, b=True)
                    await other.time_sync()
                    await c.time_sync()
                    self.assertEqual(player.actor.body.position, origin)
                    await self.named(c, 'stop_local_move', pos=end, b=True)
                    await c.correction()
                    self.assertIsNone(player.roof)
                    self.assertEqual(player.actor.body.position, ground)
                    self.assertNotIn(number, c.properties['tasks_finish_map'])
                    if number != 50608:
                        await self.delta(c)
                        await self.notice(c, key, number, 7970003, [b'finish_enter_trap'])
                    else:
                        self.assertNotEqual(ground, end)
                        self.assertNotIn('finish_target_position', c.properties['tasks_data'][key.decode()])
                        await c.send(c.movement(ground[0], -17.1535, ground[2], speed=0))
                        await self.call(c, 'finish_task_position', key)
                        await self.delta(c)
                        await self.notice(c, key, number, 7970003, [b'finish_target_position'])
                    await self.named(c, 'stop_local_move', pos=end, b=True)
                    await c.time_sync()
            self.assertEqual(self.server.counters['rejected_moves'], 0)

    async def test_qfly_android_first_samples_spend_distance_from_the_last_ground(self):
        await self.check_first_samples((
            (50605, .116, (113.5449447631836, -24.699748992919922, 159.91175842285156),
             (113.73734283447266, -24.10896873474121, 159.50790405273438)),
            (50606, .116, (123.78001403808594, -15.716853141784668, 151.4299774169922),
             (123.51183319091797, -13.413199424743652, 150.7186279296875)),
            (50608, .119, (48.3253059387207, -27.14374542236328, 79.68611907958984),
             (48.80563735961914, -24.898189544677734, 80.23971557617188)),
        ))

    async def test_qfly_phone_deck_and_rooftop_origins(self):
        await self.check_first_samples((
            # TW phone, Wudang. Starts at 50604's objective; the next
            # jump begins in range but its first sample is past the edge.
            (50605, .023, (116.17303466796875, -24.861974716186523, 163.73861694335938),
             (116.2873764038086, -24.62803840637207, 163.55360412597656)),
            (50606, .135, (123.59538269042969, -15.690470695495605, 150.3996124267578),
             (123.20660400390625, -14.47346305847168, 149.67347717285156)),
        ))

    async def check_first_samples(self, samples):
        from types import SimpleNamespace
        from hjyy.services import story_navigation

        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            for number, delay, origin, first in samples:
                key = await self.flight_task(c, player, number, origin)
                travel, limits = player.travel, player.travel.limits
                now = travel.updated + limits.burst / c.properties['move_data']['speed']
                clock = SimpleNamespace(monotonic=lambda: now)
                with movement_clock(clock, story_navigation):
                    await c.send(c.movement(*origin, speed=0))
                    await self.named(c, 'start_local_move', space_id=c.space_id)
                    await self.call(c, 'jump_change_land_state', 0)
                    await c.time_sync()
                    now += delay
                    await c.send(c.movement(*first, speed=0))
                    await c.time_sync()
                    self.assertEqual((player.roof.anchor, player.roof.last), (origin, first))
                    self.assertAlmostEqual(travel.remaining, limits.burst - math.dist(origin[::2], first[::2]))
                    self.assertFalse(player.roof.passed)
                    end = player.roof.air_end
                    await self.named(c, 'stop_local_move', pos=end, b=True)
                    await c.time_sync()
                    self.assertIsNone(player.roof)
                    self.assertEqual((player.actor.body.position, player.session.char.position), (origin, origin))
                    self.assertEqual(self.tid(c, number), key)
            self.assertEqual(self.server.counters['rejected_moves'], 0)

    async def test_qfly_sloped_roof_projects_only_valid_50606_landing(self):
        from hjyy.services.story_navigation import Flight
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            tw = self.world.tw
            nav = tw.get('spaces.s74.navipoint', 48)
            end = nav['qinggong_coordinate']
            origin = (123.89002990722656, -16.71955680847168, 149.7568817138672)
            key = await self.flight_task(c, player, 50606, origin)
            flight = Flight(key, 50606, player.view.epoch, 0., nav['position'], end, end,
                            tw.get('npc_navigate', 1)['find_npc_radius'], anchor=origin,
                            last=(87.23570251464844, -9.001019477844238, 82.4895248413086), passed=True)
            limits = player.travel.limits
            self.assertTrue(flight.starts_at(player.actor, (123.61343, -15.35478, 149.64624), limits))
            self.assertTrue(flight.arrived(tw, (87.22742, -8.95870, 82.47396), limits, 9.555))
            for bad in ((87.22, -10., 82.46), (88.32, end[1], 82.46)):
                self.assertFalse(flight.arrived(tw, bad, limits, 9.555))

    async def test_qfly_stranded_rejoin_corrects_to_previous_roof_only(self):
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            # Real saved position after 50606 flight was rejected on the phone.
            low = (114.39903259277344, -21.51388168334961, 125.4461898803711)
            key = await self.flight_task(c, player, 50606, low)
            roof = self.world.tw.get('tasks', 50605)['target_position']
            end = self.world.tw.get('tasks', 50606)['target_position']
            revision = player.actor.properties.revision
            await c.send(c.movement(*end))
            await c.correction()
            self.assertEqual(player.actor.body.position, low)
            await self.named(c, 'start_local_move', space_id=c.space_id)
            await self.named(c, 'stop_local_move', pos=end, b=True)
            await c.send(c.movement(*end))
            await c.correction()
            self.assertEqual(player.actor.body.position, roof)
            self.assertEqual(self.tid(c, 50606), key)
            self.assertEqual(player.actor.properties.revision, revision)

    async def test_qfly_rejects_over_budget_speed_and_backwards_first_samples(self):
        from types import SimpleNamespace
        from hjyy.services import story_navigation

        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            point = self.world.tw.get('spaces.s74.navipoint', 48)
            origin = point['position']
            await self.flight_task(c, player, 50606, origin)
            travel, limits = player.travel, player.travel.limits
            now = travel.updated
            clock = SimpleNamespace(monotonic=lambda: now)
            first = (123.51183319091797, -13.413199424743652, 150.7186279296875)
            with movement_clock(clock, story_navigation):
                await self.call(c, 'jump_change_land_state', 0)
                for speed in (0, limits.max_speed + 1):
                    await self.named(c, 'start_local_move', space_id=c.space_id)
                    await c.send(c.movement(*first, speed=speed))
                    await c.time_sync()
                    await self.named(c, 'stop_local_move', pos=first, b=True)
                    await c.correction()
                    self.assertIsNone(player.roof)
                    self.assertLess(math.dist(player.actor.body.position, origin), 1e-4)
                    now += 1
                    await c.send(c.movement(*origin, speed=0))
                    await c.time_sync()
                self.assertEqual(self.server.counters['rejected_moves'], 2)
                backwards = tuple(2 * a - b for a, b in zip(origin, first))
                backwards = (backwards[0], first[1], backwards[2])
                await self.named(c, 'start_local_move', space_id=c.space_id)
                await c.send(c.movement(*backwards, speed=0))
                await c.time_sync()
                self.assertIsNone(player.roof)

    async def test_qfly_rejects_missing_wrong_and_expired_evidence(self):
        from hjyy.services.visits import ARRIVAL_TIMEOUT
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            space = self.server.codec.wire(self.server.space.id)
            route = self.world.tw.get('spaces.s74.navipoint', 22)
            origin, end = route['position'], route['qinggong_coordinate']
            key = await self.flight_task(c, player, 50605, origin)
            revision = player.actor.properties.revision
            await self.named(c, 'start_local_move', space_id=c.entity.id)
            await c.time_sync()
            self.assertIsNone(player.roof)
            await self.named(c, 'stop_local_move', pos=end, b=True)
            await self.named(c, 'start_local_move', space_id=space)
            await self.call(c, 'jump_change_land_state', 0)
            await c.send(c.movement(*origin, speed=0))
            await self.named(c, 'stop_local_move', pos=end, b=True)
            await c.time_sync()
            self.assertEqual(player.actor.body.position, origin)
            for invalid in ('wrong_end', 'outside_trap', 'expired', 'cancelled', 'epoch'):
                await self.named(c, 'start_local_move', space_id=space)
                await c.send(c.movement(*origin, speed=0))
                await c.time_sync()
                player.roof.started -= 5.
                await c.send(c.movement(*[(x + y) / 2 for x, y in zip(origin, end)]))
                await c.send(c.movement(*end))
                await c.time_sync()
                self.assertTrue(player.roof.passed)
                if invalid == 'expired':
                    player.roof.started -= ARRIVAL_TIMEOUT
                if invalid == 'epoch':
                    player.roof.epoch -= 1
                pos = origin if invalid == 'wrong_end' else end
                if invalid == 'outside_trap':
                    pos = (end[0] + 1.1, *end[1:])
                await self.named(c, 'stop_local_move', pos=pos, b=invalid != 'cancelled')
                await c.time_sync()
                self.assertIsNone(player.roof)
                self.assertEqual(player.actor.body.position, origin)
            await self.named(c, 'start_local_move', space_id=space)
            await c.send(c.movement(*origin, speed=0))
            await c.send(c.movement(*end))
            await c.time_sync()
            await self.named(c, 'stop_local_move', pos=end, b=True)
            await c.correction()
            self.assertIsNone(player.roof)
            self.assertEqual(self.server.counters['rejected_moves'], 1)
            self.assertEqual(player.actor.properties.revision, revision)
            self.assertEqual(self.tid(c, 50605), key)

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

    async def school_arrival(self, c, task):
        row = self.world.tw.get('tasks', task)
        scene = row['fetch_space_no']
        self.assertEqual(await c.transferred(), scene)
        for actual, expected in zip(c.xyz, row['fetch_space_position'], strict=True):
            self.assertAlmostEqual(actual, expected, places=4)
        self.assertAlmostEqual(c.yaw, self.world.tw.get('scene_info', scene)['orientation'], places=5)
        await self.arrived(c)
        await self.call(c, 'loading_completed', {})
        await c.time_sync()
        self.assertFalse(c.properties['tasks_data'])
        self.assertNotIn(task, c.properties['tasks_finish_map'])

    async def fetch_final_movie(self, a):
        key = await self.last_stage(a, 15248)
        await self.call(a, 'finish_task', key)
        self.assertEqual(await self.packet(a, 'task_play_finish_animation'), [{'task_no': 15248}])
        await self.call(a, 'finish_task_animation', key)
        await self.delta(a)
        await self.notice(a, key, 15248, 7970003, [b'finish_animation'])
        await self.call(a, 'finish_task', key)
        await self.completed(a, key, 15248)
        await self.packet(a, 'finish_task_back')
        last = self.tid(a, 15250)
        await self.notice(a, last, 15250, 7970002)
        self.assertEqual(await self.packet(a, 'task_play_fetch_animation'), [{'task_no': 15250}])
        return last

    async def test_final_hand_in_keeps_movies_and_leaves_once_for_the_owners_school(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, peer = await self.pair(a, b)
            last = await self.fetch_final_movie(a)
            await self.call(a, 'loading_completed', {})
            await a.time_sync()
            self.assertEqual(player.actor.body.spaceno, 74)
            for _ in range(2):
                await self.call(a, 'finish_task', last)
            await self.completed(a, last, 15250)
            self.assertEqual(await self.packet(a, 'finish_task_back'), [1, 0, {'task_no': 15250}, last])
            # On Android both schools handed in the task before starting its
            # fetch movie. A peer, an unrelated start or a stale end cannot cut it short.
            intro = dict(cutscene_no=15250, cutscene_id=a.entity.id, skill_id_interrupted=0)
            end = dict(cutscene_no=15250, cutscene_id=a.entity.id, skip=False, save=True)
            await self.named(a, 'rpc_stop_cutscene', **end)
            await self.named(a, 'rpc_start_cutscene', **intro)
            await self.named(b, 'rpc_stop_cutscene', **end)
            await self.named(a, 'rpc_start_cutscene', **(intro | dict(cutscene_id=b.entity.id)))
            for wrong in (dict(cutscene_no=15242), dict(cutscene_id=b.entity.id), dict(save=False)):
                await self.named(a, 'rpc_stop_cutscene', **(end | wrong))
            await self.call(a, 'loading_completed', {})
            await a.time_sync()
            self.assertEqual(player.actor.body.spaceno, 74)
            for _ in range(2):
                await self.named(a, 'rpc_stop_cutscene', **end)
            await self.school_arrival(a, 2430)
            self.assertEqual(player.session.char.spaceno, 74)
            self.assertEqual(peer.actor.body.spaceno, 74)
            await b.time_sync()
            with self.assertRaisesRegex(MoveError, 'unknown_route'):
                await self.admin.execute('@map 19286', guid=peer.actor.guid)
            # Queue the school's residents before transfer, even when the
            # next visibility tick would otherwise happen after departure.
            async with player.lock:
                await self.world.flush_owner(player)
            await self.admin.execute('@map 5', guid=player.actor.guid)
            self.assertEqual(await a.transferred(), 5)
            await self.arrived(a)
            await self.admin.execute('@map home', guid=player.actor.guid)
            self.assertEqual(await a.transferred(), 74)
            await self.arrived(a)
            await self.call(a, 'loading_completed', {})
            await a.time_sync()
            self.assertEqual(player.actor.body.spaceno, 74)
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            await self.call(a, 'loading_completed', {})
            await self.school_arrival(a, 2430)
            self.assertEqual(a.properties['base']['gold'], 2000)

    async def test_skipping_the_movie_cannot_submit_the_task_or_force_a_missing_map(self):
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            last = await self.fetch_final_movie(c)
            await self.named(c, 'rpc_start_cutscene', cutscene_no=15250, cutscene_id=c.entity.id,
                             skill_id_interrupted=0)
            await self.named(c, 'rpc_stop_cutscene', cutscene_no=15250, cutscene_id=c.entity.id,
                             skip=True, save=True)
            await c.time_sync()
            self.assertEqual(self.tid(c, 15250), last)
            self.assertEqual(player.actor.body.spaceno, 74)
            await self.call(c, 'finish_task', last)
            await self.completed(c, last, 15250)
            await self.packet(c, 'finish_task_back')
            self.assertEqual(await c.transferred(), 11)
            # A late resource report for map 19 must cancel scene 11, once.
            await c.call('space_sync_not_download', [19])
            self.assertEqual(await c.transferred(), 74)
            await self.arrived(c)
            await c.call('space_sync_not_download', [])
            await self.call(c, 'loading_completed', {})
            await c.time_sync()
            self.assertEqual(player.actor.body.spaceno, 74)

    async def test_final_lost_reply_relogin_missing_map_then_yunmeng_failure_and_retry(self):
        await self.start()
        async with self.client() as c:
            with patch.dict(CHARACTER, school=3, body_type=0):
                player = await self.enter(c)
            key = await self.last_stage(c)
            await Console(self.world, test_settlement=True).execute('@chapter interrupt lost')
            await self.call(c, 'finish_task', key)
            await self.expect_closed(c)
        await self.wait_empty()
        uid = player.actor.properties.entity_id
        self.assertEqual(len(await self.server.db.pending(uid)), 1)
        for outcome in ('missing', 'dead', 'failed', 'accepted'):
            async with self.client() as c:
                player = await self.enter(c)
                self.assertEqual(c.properties['tasks_finish_map'][15250], 1)
                self.assertEqual(c.properties['base']['gold'], 1000)
                self.assertEqual([(x['No'], x['wc']) for _, x in item_entries(c.properties[NORMAL_BAG])],
                                 [(3391049, 1)])
                if outcome == 'missing':
                    await c.call('space_sync_not_download', [16])
                if outcome == 'accepted':
                    await c.call('space_sync_not_download', [19])
                if outcome == 'dead':
                    player.combat.dead = True
                await self.call(c, 'loading_completed', {})
                if outcome == 'accepted':
                    await self.school_arrival(c, 2320)
                else:
                    if outcome == 'failed':
                        self.assertEqual(await c.transferred(), 19286)
                        await c.call('space_force_enter_space')
                        self.assertEqual(await c.transferred(), 74)
                        await self.arrived(c)
                    await self.call(c, 'loading_completed', {})
                    await c.time_sync()
                    self.assertEqual(player.actor.body.spaceno, 74)
                    self.assertFalse(player.pending)
                self.assertFalse(await self.server.db.pending(uid))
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
                self.assertEqual(prior, player.actor.properties.revision)
                # Returning home can legitimately change the safe-area timer.
                saved = player.actor.properties.snapshot(View.STORE)
                await self.admin.execute('@tp home', guid=guid)
                await c.correction()
                await c.expect(9, pb.AoiGuid)
                await self.call(c, action, row)
                await c.time_sync()
                self.assertIsNone(player.view.dialog_npc)
                after = player.actor.properties.snapshot(View.STORE)
                for state in (saved, after):
                    state.get('safe_area', {}).pop('leave_time', None)
                self.assertEqual(saved, after)
            await self.wait_empty()
