"""Use documented TW numbers and the mobile developer profile, independent of clothing fixtures."""
import asyncio
from dataclasses import replace
import json
import threading
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from hjyy.services.tables import TableError
from hjyy.services.task_items import BAG, NORMAL_BAG, item_entries
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from hjyy.services.tw_data import TwData
from tests.simulator.peer import public_fields
from tests.simulator.protocol import apply_area_updates, read_area_fields, read_prop
from .test_android_local import android_identity
from .world_case import WorldCase


class CatalogItems(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True, chat_tariff=True)

    async def mobile(self, c):
        await c.connect()
        await c.check_version()
        rows = await c.authenticate_identity(android_identity(self.config.users[0]))
        await c.enter(rows[0]['id'] if rows else await c.create('背包核对'))
        owner = self.world.players[c.entity.guid]
        self.assertFalse(owner.session.is_simulator)
        return owner

    async def observed_call(self, client, index, value):
        session = self.world.players[client.entity.guid].session
        key = ('entity', 'PlayerAvatar', index)
        before = session.unknown_counts[key]
        await client.call(index, value)
        async with asyncio.timeout(3):
            while session.unknown_counts[key] <= before:
                await asyncio.sleep(.01)

    async def test_task_item_delta_is_private_and_reloads_under_the_same_key(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                owner = await self.mobile(a)
                await self.enter(b, 2)
                await self.appears(a, b)
                peer = await self.appears(b, a)
                self.assertNotIn(BAG, peer)
                self.assertEqual(peer['jingmai_data'], {
                    key: dict(ID=key, No=key, points={}, lines={})
                    for key in self.world.tw.rows['jingmai_data']})
                self.assertEqual(a.properties[BAG], {'capacity': self.world.task_items.slots, 'count': 0})
                guid = owner.actor.guid
                receipt = await self.admin.execute('@add 700203 1', guid=guid, operation='item1')
                fields = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
                self.assertEqual(set(fields), {BAG})
                (key, item), = item_entries(fields[BAG])
                self.assertEqual(fields[BAG]['capacity'], self.world.tw.get('stuff_config', 3)['initial_num'])
                self.assertRegex(key, r'^[0-9a-f]{24}$')
                self.assertEqual(fields[BAG]['count'], 1)
                self.assertEqual(item, dict(ID=key.encode(), No=700203, wc=1,
                                            index=0, remain_use_times=0))
                self.assertNotIn('ID', owner.actor.properties.snapshot(View.STORE)[BAG][key])
                self.assertNotIn(BAG, owner.actor.properties.snapshot(View.OBSERVER))
                await b.time_sync()
                same = await self.admin.execute('@add 700203 1', guid=guid, operation='item1')
                self.assertEqual(receipt, same)
                with self.assertRaises(FieldError):
                    await self.admin.execute('@add 700203 2', guid=guid)
                self.assertEqual((await self.admin.execute('@dump', guid=guid))['revision'],
                                 receipt['revision'])
                await b.time_sync()
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.mobile(a)
                self.assertEqual(a.properties[BAG], fields[BAG])
                self.assertEqual(a.properties[NORMAL_BAG],
                                 {'capacity': self.world.normal_items.slots, 'count': 0})
                await self.enter(b, 2)
                self.assertEqual(b.properties[BAG], {'capacity': self.world.task_items.slots, 'count': 0})
                self.assertNotIn(BAG, await self.appears(b, a))
                await self.appears(a, b)
            await self.wait_empty()

    async def test_chat_grant_rejects_other_tables_and_feedback_is_local(self):
        await self.start()
        control = Console(self.world, chat_controls=True)
        async with self.client() as a, self.client() as b:
            x, _ = await self.pair(a, b)
            await control.execute('@gm 1', guid=x.actor.guid)
            for bad in ('409998 1', f'204001 {self.world.normal_items.slots + 1}', '700203 2', '700203 0'):
                await a.call('chat_send_message', dict(c='space', msg='@add ' + bad))
                self.assertEqual((await self.chat(a))['msg'], '本機指令未執行'.encode())
            self.assertEqual(x.actor.properties.snapshot(View.OWNER)[BAG],
                             {'capacity': self.world.task_items.slots})
            await a.call('chat_send_message', dict(c='space', msg='@add 700203 1'))
            received = {}
            for _ in range(2):
                method, pkt = await a.receive({10: pb.AoiProp, 11: pb.AreaMessage})
                received[method] = pkt
            self.assertEqual(set(received), {10, 11})
            self.assertEqual(set(apply_area_updates(a.properties, received[10].props)), {BAG})
            self.assertNotIn(BAG, x.actor.properties.snapshot(View.OBSERVER))
            await b.time_sync()
        await self.wait_empty()

    async def test_invalid_table_switch_is_atomic_and_old_tariff_remains(self):
        with patch('hjyy.services.runtime.Tables.load', side_effect=AssertionError):
            await self.start()
            tw = self.world.tw
            self.assertEqual(self.world.chat_tariff.price(3), 2000)
            result = await self.admin.execute('@lookup chat_channel_params 3')
            self.assertEqual(result['source'], 'chat_channel_params.json')
            expected = tw.get('chat_channel_params', 3)['tongbi_fenduan']
            self.assertEqual(result['numbers']['tongbi_fenduan'], expected)
            with patch.object(TwData, 'load', side_effect=TableError('manifest')):
                with self.assertRaises(TableError):
                    await self.admin.execute('@reload tables')
            self.assertIs(self.world.tw, tw)
            await self.admin.execute('@reload tables')
            self.assertEqual(self.world.chat_tariff.costs, expected)

    async def test_table_reload_keeps_old_generation_available_for_live_players(self):
        await self.start()
        world = self.world
        loop = asyncio.get_running_loop()
        entered, released = asyncio.Event(), threading.Event()
        before = world.tw
        load = TwData.load

        def held_read():
            loop.call_soon_threadsafe(entered.set)
            if not released.wait(timeout=5):
                raise TimeoutError('A catalog read blocked the loop')
            return load()

        async with self.client() as a:
            await self.enter(a)
            chat = world.chat
            with patch.object(TwData, 'load', side_effect=held_read):
                reload = asyncio.create_task(self.admin.execute('@reload tables'))
                try:
                    async with asyncio.timeout(3):
                        await entered.wait()
                        await a.time_sync()
                    self.assertIs(world.tw, before)
                    self.assertFalse(reload.done())
                finally:
                    released.set()
                    await reload
            self.assertIsNot(world.tw, before)
            self.assertIs(world.chat, chat)
            row = world.tw.get('chat_config_table', 1)
            self.assertEqual(chat.limits, (row['chat_word_limit_no'], row['friend_chat_word_limit']))
            await a.time_sync()
        await self.wait_empty()

    async def test_normal_stacks_are_private_and_recover_after_restart(self):
        with patch('hjyy.services.runtime.Wardrobe.load', side_effect=AssertionError):
            async with Server(self.config) as server:
                self.attach(server)
                async with self.client() as a, self.client() as b:
                    owner = await self.mobile(a)
                    await self.enter(b, 2)
                    await self.appears(a, b)
                    await self.appears(b, a)
                    template = self.world.tw.get('stuff_items', 369001)
                    limit = template['wraplimit']
                    cmd = f"@add {template['no']} {limit + 1}"
                    args = dict(guid=owner.actor.guid, operation='normal-instance')
                    receipt = await self.admin.execute(cmd, **args)
                    packet = await a.expect(10, pb.AoiProp)
                    raw = apply_area_updates(a.properties, packet.props)
                    self.assertEqual(set(raw), {'normal_stuffs_data'})
                    bag = raw['normal_stuffs_data']
                    self.assertEqual(bag['capacity'], self.world.tw.get('stuff_config', 2)['initial_num'])
                    self.assertEqual(bag['count'], 2)
                    self.assertEqual(sorted(v['wc'] for _, v in item_entries(bag)), [1, limit])
                    self.assertTrue(all('wrap_count' not in v for _, v in item_entries(bag)))
                    stored = owner.actor.properties.snapshot(View.STORE)[NORMAL_BAG]
                    self.assertNotIn('count', stored)
                    self.assertEqual(sorted(v['wrap_count'] for _, v in item_entries(stored)), [1, limit])
                    self.assertEqual({v['No'] for _, v in item_entries(bag)}, {369001})
                    self.assertTrue(all(v['ID'] == k.encode() for k, v in item_entries(bag)))
                    self.assertEqual(sorted(v['index'] for _, v in item_entries(bag)), [0, 1])
                    self.assertEqual(await self.admin.execute(cmd, **args), receipt)
                    self.assertNotIn('normal_stuffs_data', owner.actor.properties.snapshot(View.OBSERVER))
                    await b.time_sync()
                await self.wait_empty()
            async with Server(self.config) as server:
                self.attach(server)
                async with self.client() as a:
                    await self.mobile(a)
                    self.assertEqual(a.properties['normal_stuffs_data'], bag)
                await self.wait_empty()

    async def test_catalog_console_uses_only_archived_placements_and_call_sites(self):
        await self.start()
        query = self.admin.execute
        self.assertFalse(self.world.npcs)
        for button in ('dress', 'bag'):
            self.assertEqual((await query(f'@button {button}'))['need_task'], 15250)
            self.assertEqual((await query(f'@start {button}'))['task'], 15229)
        self.assertTrue((await query('@chain 15250'))['edges'])
        self.assertEqual((await query('@scene 74'))['points'], 88)
        self.assertIn(15240, (await query('@point 74 63'))['local_tasks'])
        self.assertIn(15147, (await query('@task 15240'))['create_local_npc'])
        with self.assertRaises(TableError):
            await query('@spawn 63')
        placement = await query('@spawn 64')
        self.assertEqual(placement['pose'][:3], self.world.tw.get('spaces.s74.npc', 64)['position'])
        self.assertEqual(placement, await query('@spawn 64'))
        self.assertTrue((await query('@despawn 64'))['removed'])
        method = await query('@rpc rpc_dress_equip_view')
        self.assertEqual(await query(f"@rpc {method['index']}"), method)
        self.assertTrue(method['callers'])
        self.assertTrue((await query('@rpc rpc_equip_view_hide_weapon_back'))['declarations'])
        for cmd in ('@lookup skill_panel 1 1', '@panel 1 1', '@skill 101 1', '@goods 1',
                    '@view 160', '@suit 38', '@variant 175 3 0'):
            self.assertTrue(await query(cmd))

    async def test_owner_experience_follows_admin_level_and_survives_reload(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                owner = await self.mobile(a)
                await self.enter(b, 2)
                await self.appears(a, b)
                self.assertNotIn('exp', (await self.appears(b, a))['base'])
                levels = self.world.tw.rows['player_exp_level']
                for current in levels:
                    self.assertEqual(self.world.tw.level_start(current),
                                     levels.get(current - 1, {}).get('total_need_exp', 0))
                start = levels[39]['total_need_exp']
                await self.admin.execute('@lv 40', guid=owner.actor.guid)
                old_score = a.properties['attr']['XIUWEI']
                first = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
                base, attr = first['base'], first['attr']
                self.assertEqual((base['level'], base['exp']), (40, start))
                self.assertGreater(attr['XIUWEI'], old_score)
                self.assertEqual(base['max_xiuwei'], attr['XIUWEI'])
                public = (await b.expect(10, pb.AoiProp)).props
                fields = public_fields(public, initial=False, catalog=True)
                self.assertIn('base.level', fields)
                self.assertIn('attr.HP_MAX', fields)
                fx = await b.expect(11, pb.AreaMessage)
                self.assertEqual((fx.guid, fx.method.md5), (b.entity.guid, b'sync_by_id'))
                self.assertEqual(read_prop(fx.param), [a.entity.id, 39, [{'No': 44}]])
                with self.assertRaises(TableError):
                    await self.admin.execute(f'@lv {max(levels) + 1}', guid=owner.actor.guid)
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.mobile(a)
                self.assertEqual(a.properties['base']['exp'], start)
                self.assertEqual(a.properties['base']['level'], 40)
                self.assertEqual(a.properties['attr']['XIUWEI'], attr['XIUWEI'])
                self.assertEqual(a.properties['base']['max_xiuwei'], base['max_xiuwei'])
            await self.wait_empty()

    async def task_rpc(self, client, name, *expected):
        message = await client.expect(11, pb.AreaMessage)
        self.assertEqual((message.method.md5, message.method.index, message.guid),
                         (name.encode(), self.server.rpc_catalog.get(name).index, client.entity.guid))
        self.assertEqual(read_prop(message.param), list(expected))

    async def task_event(self, client, tid, event, no=15229, *keys):
        await self.task_rpc(client, 'task_event_from_server', tid.encode(),
                            {'task_no': no}, event, [k.encode() for k in keys])

    async def test_offer_survives_restart_and_is_not_a_completion(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                owner = await self.mobile(a)
                await self.enter(b, 2)
                await self.appears(a, b)
                self.assertNotIn('tasks_data', await self.appears(b, a))
                command = dict(guid=owner.actor.guid, operation='chapter-one')
                result = await self.admin.execute('@offer dress', **command)
                fields = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
                self.assertEqual(set(fields), {'tasks_data'})
                (tid, instance), = fields['tasks_data'].items()
                self.assertEqual(instance, dict(ID=tid.encode(), No=15229, state=2))
                await self.task_event(a, tid, 7970001)
                self.assertEqual(result, await self.admin.execute('@offer dress', **command))
                with self.assertRaises(FieldError):
                    await self.admin.execute('@offer bag', guid=owner.actor.guid)
                await b.time_sync()
                index = server.rpc_catalog.get('fetch_task').index
                await a.call(index, 15229)  # Template numbers cannot claim an instance.
                await b.call(index, tid.encode())
                await b.time_sync()
                async with asyncio.timeout(3):
                    while server.gaps.counts['task', 'fetch_task', 'no_owner_task'] < 2:
                        await asyncio.sleep(.01)
                snapshot = owner.actor.properties.snapshot(View.OWNER)
                self.assertEqual(snapshot['tasks_finish_map'], {})
                self.assertEqual(snapshot['tasks_data'][tid]['state'], 2)
            await self.wait_empty()
        self.assertNotIn(tid, (self.root / 'logs/gaps.jsonl').read_text())
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.mobile(a)
                self.assertEqual(a.properties['tasks_data'], fields['tasks_data'])
                self.assertEqual(a.properties['tasks_finish_map'], {})
                guid = a.entity.guid
                with self.assertRaises(FieldError):
                    await self.admin.execute('@track dress', guid=guid)
                await self.admin.execute('@accept dress', guid=guid)
                doing = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)['tasks_data']
                self.assertEqual(doing, {tid: dict(instance, state=3)})
                await self.task_event(a, tid, 7970002)
                await self.task_rpc(a, 'task_play_fetch_animation', {'task_no': 15229})
                await self.admin.execute('@track dress', guid=guid)
                tracked = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)['tasks_data']
                self.assertEqual(tracked, dict(doing, current_task_id=[b'', tid.encode()]))
                with self.assertRaises(FieldError):
                    await self.admin.execute('@accept bag', guid=guid)
            await self.wait_empty()
            async with self.client() as a:
                await self.mobile(a)
                self.assertEqual(a.properties['tasks_data'], tracked)
                self.assertEqual(a.properties['tasks_finish_map'], {})
            await self.wait_empty()

    async def test_opening_traps_are_private_and_only_successor_pays_once(self):
        server = await self.start()
        fetch = server.rpc_catalog.get('fetch_task').index
        finish = server.rpc_catalog.get('finish_task').index
        tw = self.world.tw
        async with self.client() as a:
            owner = await self.enter(a)
            await self.admin.execute('@offer bag', guid=owner.actor.guid)
            fields = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
            (tid,) = fields['tasks_data']
            await self.task_event(a, tid, 7970001)
            # One real waypoint between the entrance and the first trap.
            await a.send(a.movement(*tw.get('spaces.s74.npc', 1)['position']))
            completed = {}
            for number in (15229, 15251):
                row = tw.get('tasks', number)
                await a.call(fetch, tid.encode())
                tasks = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)['tasks_data']
                self.assertEqual(tasks[tid]['state'], 3)
                await self.task_event(a, tid, 7970002, number)
                await self.task_rpc(a, 'fetch_task_back', 1, 0)
                if number == 15229:
                    await self.task_rpc(a, 'task_play_fetch_animation', {'task_no': number})
                await a.call(finish, tid.encode())
                await self.task_rpc(a, 'finish_task_back', 0, 24, {'task_no': number}, tid.encode())
                xyz = tw.get('spaces.s74.trap', row['target_trap'])['position']
                limits = owner.travel.limits
                await asyncio.sleep(limits.burst / a.properties['move_data']['speed'])
                await a.send(a.movement(*xyz))
                tasks = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)['tasks_data']
                self.assertEqual(tasks[tid]['finish_enter_trap'], 1)
                await self.task_event(a, tid, 7970003, number, 'finish_enter_trap')
                await a.send(a.movement(*xyz))
                await a.call(finish, tid.encode())
                await a.call(finish, tid.encode())
                shown = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
                self.assertEqual(shown['tasks_data'][tid]['state'], 4)
                completed[number] = 1
                self.assertEqual(shown['tasks_finish_map'], completed)
                await self.task_event(a, tid, 7970005, number)
                fields = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
                self.assertNotIn('tasks_finish_map', fields)
                await self.task_rpc(a, 'finish_task_back', 1, 0, {'task_no': number}, tid.encode())
                if number == 15229:
                    self.assertNotIn('gold', fields.get('base', {}))
                    (tid,) = fields['tasks_data']
                    await self.task_event(a, tid, 7970001, 15251)
                else:
                    self.assertEqual(fields['base']['gold'], row['gold'])
                    self.assertEqual(fields['tasks_data'], {})
                await a.time_sync()
            peer = owner.actor.properties.snapshot(View.OBSERVER)
            self.assertNotIn('tasks_finish_map', peer)
            self.assertNotIn('gold', peer['base'])
        await self.wait_empty()
        async with self.client() as a:
            owner = await self.enter(a)
            await a.call(finish, tid.encode())
            await a.time_sync()
            self.assertEqual(a.properties['tasks_finish_map'], completed)
            self.assertEqual(owner.actor.properties.snapshot(View.OWNER)['base']['gold'],
                             tw.get('tasks', 15251)['gold'])
            with self.assertRaises(FieldError):
                await self.admin.execute('@offer dress', guid=owner.actor.guid)

    async def test_android_task_selection_commits_only_the_owned_doing_instance(self):
        async def processed(client, session):
            last = session.last_heartbeat
            await client.heartbeat()
            async with asyncio.timeout(3):
                while session.last_heartbeat == last:
                    await asyncio.sleep(.01)

        async with Server(self.config) as server:
            self.attach(server)
            index = server.rpc_catalog.get('rpc_change_current_task').index
            async with self.client() as a, self.client() as b:
                owner = await self.mobile(a)
                await self.enter(b, 2)
                await self.appears(a, b)
                await self.appears(b, a)
                query = self.admin.execute
                await query('@offer bag', guid=owner.actor.guid)
                offered = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)['tasks_data']
                (tid,) = offered
                await self.task_event(a, tid, 7970001)
                pair = [b'', tid.encode()]
                await a.call(index, pair)
                await b.call(index, pair)
                await b.time_sync()
                await processed(a, owner.session)
                self.assertFalse((await query('@dump', guid=owner.actor.guid))['tracking'])
                self.assertEqual((await query('@dump', guid=b.entity.guid))['tasks'], [])
                await query('@accept bag', guid=owner.actor.guid)
                doing = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)['tasks_data']
                await self.task_event(a, tid, 7970002)
                await self.task_rpc(a, 'task_play_fetch_animation', {'task_no': 15229})
                before = owner.actor.properties.revision
                await a.call(index, pair[1:])
                await a.call(index, [pair[1], pair[1]])
                await a.call(index, [pair[1][:1], pair[1]])
                await processed(a, owner.session)
                self.assertEqual(owner.actor.properties.revision, before)
                await a.call(index, pair)
                fields = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
                tracked = dict(doing, current_task_id=pair)
                self.assertEqual(fields, {'tasks_data': tracked})
                for old in (pair[0], pair[1], pair[1][:1]):
                    await a.call(index, [old, pair[1]])
                await b.time_sync()
                await processed(a, owner.session)
                self.assertEqual(owner.actor.properties.revision, before + 1)
                self.assertEqual(server.gaps.counts['task', 'rpc_change_current_task', 'invalid_id'], 2)
                self.assertNotIn('tasks_data', owner.actor.properties.snapshot(View.OBSERVER))
                self.assertNotIn(tid, (self.root / 'logs/protocol.jsonl').read_text())
                self.assertNotIn(tid, (self.root / 'logs/gaps.jsonl').read_text())
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.mobile(a)
                self.assertEqual(a.properties['tasks_data'], tracked)
                self.assertEqual(a.properties['tasks_finish_map'], {})
            await self.wait_empty()

    async def test_use_observation_exposes_only_matched_owner_template(self):
        server = await self.start()
        async with self.client() as a, self.client() as b:
            owner = await self.mobile(a)
            await self.enter(b, 2)
            await self.appears(a, b)
            await self.appears(b, a)
            await self.admin.execute('@add 700203 1', guid=owner.actor.guid)
            fields = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
            (key, item), = item_entries(fields[BAG])
            index = server.rpc_catalog.get('rpc_use_stuff').index
            before = owner.actor.properties.revision
            await self.observed_call(a, index, item['ID'])
            await self.observed_call(b, index, item['ID'])
            self.assertEqual(owner.actor.properties.revision, before)
            log = (self.root/'logs/unknown_rpc.jsonl').read_text()
            hits = [json.loads(row)['observation'] for row in log.splitlines()
                    if json.loads(row).get('rpc_name') == 'rpc_use_stuff']
            self.assertEqual(hits, [dict(match='owner_item', template=700203, container=BAG),
                                    dict(match='no_unique_owner_item')])
            self.assertNotIn(key, log)
        await self.wait_empty()

    async def test_disabled_catalog_does_not_import_task_samples_as_training_items(self):
        self.config = replace(self.config, catalog_items=False)
        with patch('hjyy.services.runtime.Wardrobe.load', side_effect=AssertionError):
            await self.start()
            async with self.client() as a:
                await self.mobile(a)
                with self.assertRaises(ValueError):
                    await self.admin.execute('@add 700203 1')
                self.assertNotIn(BAG, a.properties)
            await self.wait_empty()
