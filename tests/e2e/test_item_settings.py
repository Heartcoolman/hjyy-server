"""Recorded TW item-setting indices, in-memory loopback players and a disposable DB."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.services.item_settings import DATA
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class ItemSettings(WorldCase):
    async def expect_drug_refresh(self, client, prefix):
        msg = await client.expect(11, pb.AreaMessage)
        self.assertEqual(msg.method.md5, f'rpc_set_{prefix}_back'.encode())
        self.assertEqual(read_prop(msg.param), [0, 0])

    async def test_owner_only_four_groups_nested_change_and_relogin(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            player, other = await self.pair(a, b)
            props = player.actor.properties
            self.assertNotIn(DATA, a.properties)
            for index, prefix, no in (
                    (1189085090, 'food_blood', 313001), (593932299, 'food_magic', 314001),
                    (1859001287, 'drug_blood', 315000), (419142673, 'drug_magic', 316001)):
                await self.admin.execute(f'@add {no} 1', guid=a.entity.guid)
                apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
                await a.call(index, 1, 0.5, [no, -1, -1, -1])
                packet = await a.expect(10, pb.AoiProp)
                self.assertEqual(packet.guid, a.entity.guid)
                fields = apply_area_updates(a.properties, packet.props)
                self.assertEqual(fields.keys(), {DATA})
                self.assertEqual(fields[DATA][prefix + '_1'], no)
                self.assertEqual(fields[DATA][prefix + '_auto'], 1)
                self.assertEqual(fields[DATA][prefix + '_rat'], 0.5)
                self.assertIs(props.snapshot_root(DATA, View.STORE)[prefix + '_auto'], True)
                if prefix.startswith('drug_'):
                    await self.expect_drug_refresh(a, prefix)
            self.assertEqual(len(a.properties[DATA]), 24)
            inventory = props.snapshot_root(NORMAL_BAG, View.STORE)
            old = props.revision
            await a.call(419142673, 1, 0.5, [316001])  # unchanged after padding
            await a.call(419142673, 0, 0.5, [315000])  # incorrect potion
            await b.call(419142673, 1, 0.5, [316001])  # not owned by this character
            await a.time_sync()
            await b.time_sync()
            self.assertEqual(props.revision, old)
            self.assertFalse(other.actor.properties.has_root(DATA))
            self.assertNotIn(DATA, props.snapshot(View.OBSERVER))
            await a.call(419142673, 1, 0.7, [316001])
            packet = await a.expect(10, pb.AoiProp)
            write, = packet.props
            self.assertEqual(([k.svalue for k in write.path], write.name.svalue),
                             ([DATA.encode()], b'drug_magic_rat'))
            apply_area_updates(a.properties, packet.props)
            saved = a.properties[DATA]
            self.assertAlmostEqual(saved['drug_magic_rat'], 0.7)
            await self.expect_drug_refresh(a, 'drug_magic')
            self.assertEqual(props.snapshot_root(NORMAL_BAG, View.STORE), inventory)
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a, self.client() as b:
            await self.enter(a)
            await self.enter(b, 2)
            self.assertEqual(a.properties[DATA], saved)
            self.assertNotIn(DATA, b.properties)
            await self.appears(a, b)
            self.assertNotIn(DATA, await self.appears(b, a))
