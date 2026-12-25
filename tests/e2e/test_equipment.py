"""TW equipment properties using a temporary character database."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.equipment import BAG, WORN
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class Equipment(WorldCase):
    async def update(self, client):
        while True:
            kind, packet = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                return apply_area_updates(client.properties, packet.props)
            self.assertEqual(packet.method.index, 1921597561)

    async def test_equip_rejoin_remove(self):
        self.config = replace(self.config, catalog_items=True)
        async with Server(self.config) as server:
            self.attach(server)
            wear = server.rpc_catalog.get('rpc_equip_stuff').index
            off = server.rpc_catalog.get('rpc_take_off_equip').index
            async with self.client() as a, self.client() as b:
                owner, _ = await self.pair(a, b)
                guid = owner.actor.guid
                before = a.properties['attr'].copy()
                await self.admin.execute('@equip 101101', guid=guid)
                bag = (await self.update(a))[BAG]
                self.assertEqual((bag['capacity'], bag['count']), (self.world.tw.get('stuff_config', 1)['initial_num'], 1))
                key, = bag.keys() - {'capacity', 'count'}
                item = bag[key]
                self.assertEqual((item['index'], item['bind'], item['BASE_ATTR']['STR']), (0, 1, 2))
                await b.call(wear, item['ID'])
                await b.time_sync()
                await a.call(wear, item['ID'])
                update = await self.update(a)
                self.assertEqual(update[BAG]['count'], 0)
                del item['index']
                self.assertEqual(update[WORN], {key: item})
                reply = await a.expect(11, pb.AreaMessage)
                self.assertEqual(read_prop(reply.param), [3, 0, {}])
                dump = await self.admin.execute('@dump', guid=guid)
                self.assertEqual(dump['equipment']['STR'], 2)
                self.assertEqual(dump['attr']['STR'], before['STR'] + 2)
                peak = dump['attr']['XIUWEI']
                self.assertGreater(peak, before['XIUWEI'])
                await b.time_sync()
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.enter(a)
                self.assertEqual(a.properties[WORN], {key: item})
                self.assertEqual(a.properties['attr']['XIUWEI'], peak)
                await a.call(off, item['ID'])
                update = await self.update(a)
                self.assertEqual(update[WORN], {})
                self.assertEqual(update[BAG][key], dict(item, index=0))
                self.assertEqual(read_prop((await a.expect(11, pb.AreaMessage)).param), [0])
                dump = await self.admin.execute('@dump')
                self.assertEqual(dump['attr']['XIUWEI'], before['XIUWEI'])
                self.assertEqual(dump['max_xiuwei'], peak)
            await self.wait_empty()
