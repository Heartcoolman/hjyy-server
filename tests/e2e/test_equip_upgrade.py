"""TW equipment growth requests, client projections and temporary SQLite saves."""
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.equipment import BAG, WORN
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class Upgrade(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def update(self, client):
        packet = await client.expect(10, pb.AoiProp)
        self.assertEqual(packet.guid, client.entity.guid)
        return apply_area_updates(client.properties, packet.props)

    async def reply(self, client, name):
        msg = await client.expect(11, pb.AreaMessage)
        self.assertEqual((msg.guid, msg.method.index), (client.entity.guid, self.server.rpc_catalog.get(name).index))
        return read_prop(msg.param)

    async def prepare(self, client, *, level=39, gold=10000):
        player = await self.enter(client)
        self.admin.test_balances = True
        for cmd in (f'@exp {self.world.tw.level_start(level)}', f'@fixture gold {gold}', '@equip 101172'):
            with patch('hjyy.services.equipment.randint', side_effect=lambda low, high: low):
                await self.admin.execute(cmd, guid=player.actor.guid)
            await self.update(client)
        key, = client.properties[BAG].keys() - {'count', 'capacity'}
        await client.call(597168112, key.encode())
        await self.update(client)
        self.assertEqual(await self.reply(client, 'rpc_stuff_operation_back'), [3, 0, {}])
        return player, key

    async def test_single_multi_live_panel_ownership_and_rejoin(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            owner, key = await self.prepare(a)
            await self.enter(b, 2)
            await self.appears(a, b)
            peer = await self.appears(b, a)
            self.assertNotIn(WORN, peer)
            self.assertNotIn('XIUWEI', peer['attr'])
            iid = key.encode()
            for no in (302001, 302002, 302003):
                await self.admin.execute(f'@add {no} 1', guid=owner.actor.guid)
                await self.update(a)
            await a.call(1833539714, [b'XIUWEI', b'P_ATK_MAX'])
            before, = await self.reply(a, 'rpc_get_attr_back')
            self.assertEqual(before['XIUWEI'], 3010)
            await b.call(1390837227, iid, 302001, 1)
            self.assertEqual(await self.reply(b, 'rpc_enhance_equip_back'), [112027, 112011, 0])
            old_revision = owner.actor.properties.revision
            await a.call(822292310, iid, [[302001, 1], [302002, 2]], 1)
            self.assertEqual(await self.reply(a, 'rpc_enhance_equip_multi_back'), [112027, 112012, 0])
            self.assertEqual(owner.actor.properties.revision, old_revision)
            await a.call(1390837227, iid, 302001, 1)
            change = await self.update(a)
            self.assertEqual(change[WORN][key]['enhance_level'], 1)
            self.assertEqual(change['base']['gold'], 9600)
            self.assertEqual(change['attr']['XIUWEI'], 3011)
            panel, = await self.reply(a, 'rpc_get_attr_back')
            self.assertEqual(panel['XIUWEI'], 3011)
            self.assertGreater(panel['P_ATK_MAX'], before['P_ATK_MAX'])
            self.assertEqual(await self.reply(a, 'rpc_xiuwei_increase'),
                             [dict(old_xiuwei=3010, new_xiuwei=3011)])
            self.assertEqual(await self.reply(a, 'rpc_enhance_equip_back'), [112026, 0, 0])
            await a.call(822292310, iid, [[302002, 1], [302003, 1]], 1)
            change = await self.update(a)
            item = change[WORN][key]
            self.assertEqual((item['power'], item['enhance_level']), (80, 3))
            self.assertEqual((change['base']['gold'], change[NORMAL_BAG]['count']), (6800, 0))
            panel, = await self.reply(a, 'rpc_get_attr_back')
            peak = panel['XIUWEI']
            if peak > 3011:
                await self.reply(a, 'rpc_xiuwei_increase')
            self.assertEqual(await self.reply(a, 'rpc_enhance_equip_multi_back'), [112026, 0, 0])
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties[WORN][key], item)
            self.assertEqual(a.properties['base']['gold'], 6800)
            self.assertEqual(a.properties['attr']['XIUWEI'], peak)
            await a.call(1600172577, iid)
            change = await self.update(a)
            self.assertEqual(change[BAG][key]['power'], 80)
            self.assertLess(change['attr']['XIUWEI'], peak)
            self.assertEqual(a.properties['base']['max_xiuwei'], peak)
            self.assertEqual(await self.reply(a, 'rpc_equip_take_off'), [0])
