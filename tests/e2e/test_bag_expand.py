"""TW capacity expansion RPC, private updates, new slots and restart recovery."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services import equipment
from hjyy.services.task_items import BAG, NORMAL_BAG, item_entries
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase

EQUIP = 'equip_stuffs_data'
DIAMOND = 'diamond_stuffs_data'
FAST_USE = 1921597561


class BagExpand(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def delta(self, client):
        while True:
            kind, packet = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                return apply_area_updates(client.properties, packet.props)
            self.assertEqual(packet.method.index, FAST_USE)

    async def reply(self, client, err):
        while True:
            packet = await client.expect(11, pb.AreaMessage)
            if packet.method.index == FAST_USE:
                continue
            self.assertEqual((packet.method.md5, packet.guid),
                             (b'rpc_stuff_operation_back', client.entity.guid))
            self.assertEqual(read_prop(packet.param), [7, err, {}])
            return

    async def commit(self, client, operation, mutate):
        receipt = await self.world.change(client.entity.guid, operation, mutate)
        await self.world.app.db.delivered(receipt)
        return await self.delta(client)

    async def fund_gem_expansion(self, client):
        # The client quotes more than the GM fixture limit. Fund only the test draft.
        def fund(data):
            data['base']['gold'] += 1000000
            return b'gem-expansion-funds'

        await self.commit(client, 'gem-expansion-funds', fund)

    async def test_expand_costs_errors_order_privacy_and_restart(self):
        async with Server(self.config) as server:
            self.attach(server)
            self.admin.test_balances = True
            index = server.rpc_catalog.get('rpc_expand_capacity').index
            async with self.client() as a, self.client() as b:
                owner, _ = await self.pair(a, b)
                guid, props = owner.actor.guid, owner.actor.properties
                self.assertEqual((a.properties[EQUIP]['capacity'],
                                  a.properties[NORMAL_BAG]['capacity'],
                                  a.properties[DIAMOND]['capacity']), (30, 40, 200))
                await self.admin.execute('@fixture gold 100000', guid=guid)
                delta = await self.delta(a)
                self.assertEqual(delta['base']['gold'], 100000)

                for kind, cap, err in ((4, 5, 3), (3, 3, 3), (303, 0, 3),
                                       (3, 1965, 30131), (1, 1975, 30131)):
                    revision = props.revision
                    await a.call(index, kind, cap)
                    await self.reply(a, err)
                    self.assertEqual(props.revision, revision)
                    self.assertEqual(props.snapshot_root('base', View.STORE)['gold'], 100000)
                self.assertEqual((props.snapshot_root(EQUIP, View.STORE)['capacity'],
                                  props.snapshot_root(NORMAL_BAG, View.STORE)['capacity'],
                                  props.snapshot_root(DIAMOND, View.STORE)['capacity']),
                                 (30, 40, 200))

                for kind, root, capacity, gold in (
                        (1, EQUIP, 35, 70000), (3, NORMAL_BAG, 45, 40000),
                        (303, DIAMOND, 205, 40000)):
                    if kind == 303:
                        revision = props.revision
                        await a.call(index, kind, 5)
                        await self.reply(a, 22)
                        self.assertEqual(props.revision, revision)
                        await self.fund_gem_expansion(a)
                    revision = props.revision
                    await a.call(index, kind, 5)
                    delta = await self.delta(a)
                    self.assertEqual(set(delta), {root, 'base'})
                    self.assertEqual(delta[root]['capacity'], capacity)
                    self.assertEqual(delta['base']['gold'], gold)
                    await self.reply(a, 0)
                    self.assertGreater(props.revision, revision)
                    self.assertEqual(props.snapshot_root(root, View.STORE)['capacity'], capacity)
                    self.assertEqual(props.snapshot_root('base', View.STORE)['gold'], gold)
                    await b.time_sync()

                # Normal bag at 45 costs row 2 * 5 = 50000, but only 40000 remains.
                revision = props.revision
                await a.call(index, 3, 5)
                await self.reply(a, 22)
                self.assertEqual(props.revision, revision)
                self.assertEqual(props.snapshot_root(NORMAL_BAG, View.STORE)['capacity'], 45)
                self.assertEqual(props.snapshot_root('base', View.STORE)['gold'], 40000)
                await a.time_sync()
                observer = props.snapshot(View.OBSERVER)
                for root in (EQUIP, NORMAL_BAG, DIAMOND, BAG):
                    self.assertNotIn(root, observer)
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.enter(a)
                self.assertEqual(a.properties['base']['gold'], 40000)
                self.assertEqual((a.properties[EQUIP]['capacity'],
                                  a.properties[NORMAL_BAG]['capacity'],
                                  a.properties[DIAMOND]['capacity']), (35, 45, 205))
                self.assertEqual((a.properties[EQUIP]['count'],
                                  a.properties[NORMAL_BAG]['count'],
                                  a.properties[DIAMOND]['count']), (0, 0, 0))
            await self.wait_empty()

    async def test_new_slots_accept_items_after_expansion_and_reload(self):
        async with Server(self.config) as server:
            self.attach(server)
            self.admin.test_balances = True
            index = server.rpc_catalog.get('rpc_expand_capacity').index
            async with self.client() as a, self.client() as b:
                owner, _ = await self.pair(a, b)
                guid, props = owner.actor.guid, owner.actor.properties

                def fill_normal(data):
                    for _ in range(40):
                        self.world.normal_items.grant(data, 201003, 1)
                    return b'fill-normal'

                await self.commit(a, 'fill-normal', fill_normal)
                self.assertEqual(a.properties[NORMAL_BAG]['count'], 40)
                revision = props.revision
                with self.assertRaises(FieldError):
                    await self.admin.execute('@add 201003 1', guid=guid)
                self.assertEqual(props.revision, revision)
                await self.admin.execute('@fixture gold 30000', guid=guid)
                await self.delta(a)
                await a.call(index, 3, 5)
                delta = await self.delta(a)
                self.assertEqual((delta[NORMAL_BAG]['capacity'], delta['base']['gold']), (45, 0))
                await self.reply(a, 0)
                await self.admin.execute('@add 201003 1', guid=guid)
                delta = await self.delta(a)
                self.assertEqual(delta[NORMAL_BAG]['count'], 41)
                stored = props.snapshot_root(NORMAL_BAG, View.STORE)
                self.assertEqual(sorted(v['index'] for _, v in item_entries(stored)),
                                 list(range(1, 42)))
                self.assertEqual(max(v['index'] for _, v in item_entries(a.properties[NORMAL_BAG])), 40)

                def fill_equip(data):
                    for _ in range(30):
                        equipment.grant(data, self.world.tw, 101001)
                    return b'fill-equip'

                await self.commit(a, 'fill-equip', fill_equip)
                self.assertEqual(a.properties[EQUIP]['count'], 30)
                with self.assertRaises(FieldError):
                    await self.admin.execute('@equip 101001', guid=guid)
                await self.admin.execute('@fixture gold 30000', guid=guid)
                await self.delta(a)
                await a.call(index, 1, 5)
                delta = await self.delta(a)
                self.assertEqual((delta[EQUIP]['capacity'], delta['base']['gold']), (35, 0))
                await self.reply(a, 0)
                await self.admin.execute('@equip 101001', guid=guid)
                delta = await self.delta(a)
                self.assertEqual(delta[EQUIP]['count'], 31)
                stored = props.snapshot_root(EQUIP, View.STORE)
                self.assertEqual(sorted(v['index'] for _, v in item_entries(stored)), list(range(31)))

                def fill_diamond(data):
                    self.world.diamond_items.grant(data, 303001, 9999 * 200)
                    return b'fill-diamond'

                await self.commit(a, 'fill-diamond', fill_diamond)
                self.assertEqual(a.properties[DIAMOND]['count'], 200)
                with self.assertRaises(FieldError):
                    await self.admin.execute('@add 303001 1', guid=guid)
                await self.fund_gem_expansion(a)
                await a.call(index, 303, 5)
                delta = await self.delta(a)
                self.assertEqual((delta[DIAMOND]['capacity'], delta['base']['gold']), (205, 0))
                await self.reply(a, 0)
                await self.admin.execute('@add 303001 1', guid=guid)
                delta = await self.delta(a)
                self.assertEqual(delta[DIAMOND]['count'], 201)
                stored = props.snapshot_root(DIAMOND, View.STORE)
                self.assertEqual(max(v['index'] for _, v in item_entries(stored)), 201)
                self.assertEqual(props.snapshot_root('base', View.STORE)['gold'], 0)
                await b.time_sync()
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.enter(a)
                self.assertEqual(a.properties['base']['gold'], 0)
                self.assertEqual((a.properties[EQUIP]['capacity'],
                                  a.properties[NORMAL_BAG]['capacity'],
                                  a.properties[DIAMOND]['capacity']), (35, 45, 205))
                self.assertEqual((a.properties[EQUIP]['count'],
                                  a.properties[NORMAL_BAG]['count'],
                                  a.properties[DIAMOND]['count']), (31, 41, 201))
                self.assertEqual(max(v['index'] for _, v in item_entries(a.properties[NORMAL_BAG])), 40)
                self.assertEqual(max(v['index'] for _, v in item_entries(a.properties[EQUIP])), 30)
                self.assertEqual(max(v['index'] for _, v in item_entries(a.properties[DIAMOND])), 200)
            await self.wait_empty()
