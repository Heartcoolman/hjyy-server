"""Real TW skill requests and owner-only awards on a temporary server."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_area_fields, read_prop
from .world_case import WorldCase


class Growth(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def reply(self, client, event, code, data):
        packet = await client.expect(11, pb.AreaMessage)
        self.assertEqual((packet.method.md5, packet.guid), (b'rpc_skill_manager', client.entity.guid))
        self.assertEqual(read_prop(packet.param), [event, code, data])

    async def test_quick_flying_skill_returns_its_own_id(self):
        await self.start()
        admin = Console(self.world, test_balances=True)
        async with self.client() as a:
            owner = await self.enter(a)
            for command in ('@lv 5', '@fixture gold 30'):
                await admin.execute(command, guid=owner.actor.guid)
                await a.expect(10, pb.AoiProp)
            await a.call(self.server.rpc_catalog.get('skill_quick_enhance').index, [1201])
            await a.expect(10, pb.AoiProp)
            await self.reply(a, b'quick_enhance_all', 0, {'ID': 1201, 'skills': {1201: 2}})
            self.assertEqual(owner.actor.properties.snapshot(View.STORE)['base']['gold'], 0)

    async def test_manual_ultimate_item_settles_at_threshold_without_spending_another_pill(self):
        await self.start()
        use = self.server.rpc_catalog.get('rpc_use_stuff').index
        multi = self.server.rpc_catalog.get('rpc_use_stuff_multi').index
        batch = self.server.rpc_catalog.get('skill_quick_enhance').index

        async def update(a):
            return apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)

        async def item_reply(a, err=0):
            packet = await a.expect(11, pb.AreaMessage)
            self.assertEqual((packet.method.md5, packet.guid), (b'rpc_stuff_operation_back', a.entity.guid))
            self.assertEqual(read_prop(packet.param), [1, err, {'No': 324001}])

        async with self.client() as a, self.client() as b:
            owner, _ = await self.pair(a, b)
            score = a.properties['attr']['XIUWEI']
            await self.admin.execute('@add 324001 11', guid=owner.actor.guid)
            (key, _), = item_entries((await update(a))[NORMAL_BAG])
            rev = owner.actor.properties.revision
            await a.call(multi, key.encode(), 1)
            await item_reply(a, 105097)
            await a.call(batch, [123])
            await self.reply(a, b'quick_enhance_all', 10106, {})
            self.assertEqual(owner.actor.properties.revision, rev)
            for remaining in range(10, 0, -1):
                await a.call(use, key.encode())
                delta = await update(a)
                self.assertEqual(delta[NORMAL_BAG][key]['wc'], remaining)
                self.assertEqual(delta['skills'][123]['exp'], (11 - remaining) * 10 % 100)
                await item_reply(a)
            await self.reply(a, b'enhance', 0, {'ID': 123})
            self.assertEqual(a.properties['attr']['XIUWEI'], score + 20)
            self.assertEqual(a.properties['skills'][123]['_level'], 2)
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['skills'][123]['_level'], 2)
            await a.call(batch, [123])
            await self.reply(a, b'quick_enhance_all', 10106, {})
            self.assertEqual(a.properties['skills'][123]['exp'], 0)
            self.assertEqual(a.properties[NORMAL_BAG][key]['wc'], 1)
            self.assertEqual(a.properties['base']['max_xiuwei'], score + 20)
            await a.call(use, key.encode())
            self.assertNotIn(key, (await update(a))[NORMAL_BAG])
            await item_reply(a)
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['attr']['XIUWEI'], score + 20)
            self.assertEqual(a.properties['base']['max_xiuwei'], score + 20)
            self.assertEqual(a.properties['skills'][123]['_level'], 2)
            self.assertEqual(a.properties['skills'][123]['exp'], 10)
            self.assertNotIn(key, a.properties[NORMAL_BAG])

    async def test_skill_upgrade_replies_after_private_changes_and_reloads(self):
        async with Server(self.config) as server:
            self.attach(server)
            admin = Console(self.world, test_balances=True)
            async with self.client() as a, self.client() as b:
                owner, _ = await self.pair(a, b)
                props, guid = owner.actor.properties, owner.actor.guid
                single = server.rpc_catalog.get('skill_enhance').index
                batch = server.rpc_catalog.get('skill_quick_enhance').index
                await a.call(single, 130)
                await self.reply(a, b'enhance', 10105, {})
                award = f'@exp {self.world.tw.level_start(4)}'
                result = await admin.execute(award, operation='xp1', guid=guid)
                self.assertEqual(result, await admin.execute(award, operation='xp1', guid=guid))
                await a.expect(10, pb.AoiProp)
                await b.expect(10, pb.AoiProp)
                self.assertEqual(read_prop((await b.expect(11, pb.AreaMessage)).param),
                                 [a.entity.id, 39, [{'No': 44}]])
                self.assertEqual(props.snapshot_root('base', View.OWNER)['level'], 4)
                await admin.execute('@fixture gold 300', guid=guid)
                await a.expect(10, pb.AoiProp)
                before = props.snapshot(View.STORE)
                await a.call(single, 130)
                delta = read_area_fields((await a.expect(10, pb.AoiProp)).props)
                self.assertEqual(delta.get('attr', delta)['XIUWEI'], before['attr']['XIUWEI'] + 1)
                await self.reply(a, b'enhance', 0, {'ID': 130})
                rev = props.revision
                await a.call(batch, [115, 115])
                await self.reply(a, b'quick_enhance_all', 10104, {})
                self.assertEqual(props.revision, rev)
                await a.call(batch, [130, 115, 123])
                await a.expect(10, pb.AoiProp)
                await self.reply(a, b'quick_enhance_all', 0, {'skills': {130: 4, 115: 4}})
                after = props.snapshot(View.STORE)
                self.assertEqual([after['skills'][n]['_level'] for n in (130, 115)], [4, 4])
                self.assertEqual(after['base']['gold'], 60)
                self.assertEqual(after['attr']['XIUWEI'], before['attr']['XIUWEI'] + 6)
                self.assertNotIn('skills', props.snapshot(View.OBSERVER))
                await b.time_sync()
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.enter(a)
                self.assertEqual(a.properties['skills'], after['skills'])
                self.assertEqual(a.properties['base']['gold'], 60)
                self.assertEqual(a.properties['base']['max_xiuwei'], after['attr']['XIUWEI'])
                self.assertEqual(a.properties['attr']['XIUWEI'], after['attr']['XIUWEI'])
            await self.wait_empty()
