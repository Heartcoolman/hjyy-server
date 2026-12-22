"""TW bag requests, terminal-only operations and durable rollback."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class Stacks(WorldCase):
    async def reply(self, client, action, code, extra):
        packet = await client.expect(11, pb.AreaMessage)
        self.assertEqual((packet.method.md5, packet.guid), (b'rpc_stuff_operation_back', client.entity.guid))
        self.assertEqual(read_prop(packet.param), [action, code, extra])

    async def test_move_refreshes_only_owner_after_slot_updates_and_keeps_split_stacks(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            guid = player.actor.guid

            async def slots():
                packet = await a.expect(10, pb.AoiProp)
                bag = apply_area_updates(a.properties, packet.props)[NORMAL_BAG]
                return {row['index']: (key, row['wc']) for key, row in item_entries(bag)}

            await self.admin.execute('@add 313001 9', guid=guid)
            first, _ = (await slots())[0]
            await self.admin.execute('@split 1 7 8', guid=guid)
            second, _ = (await slots())[7]
            receipt = await self.admin.execute('@move 8 7', guid=guid, operation='move')
            self.assertEqual(await slots(), {0: (first, 2), 6: (second, 7)})
            await self.reply(a, 6, 0, {'stuff_type': 3})
            self.assertEqual(await self.admin.execute('@move 8 7', guid=guid, operation='move'), receipt)
            with self.assertRaises(FieldError):
                await self.admin.execute('@move 8 1', guid=guid)
            self.assertEqual(player.actor.properties.revision, receipt['revision'])
            await a.time_sync()
            await self.admin.execute('@move 1 7', guid=guid)
            self.assertEqual(await slots(), {0: (second, 7), 6: (first, 2)})
            await self.reply(a, 6, 0, {'stuff_type': 3})
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties[NORMAL_BAG][first]['index'], 6)
            self.assertEqual(a.properties[NORMAL_BAG][second]['index'], 0)

    async def test_split_owner_merge_by_id_compact_replay_and_login(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            owner, _ = await self.pair(a, b)
            props, guid = owner.actor.properties, owner.actor.guid
            await self.admin.execute('@add 313001 9', guid=guid)
            await a.expect(10, pb.AoiProp)
            receipt = await self.admin.execute('@split 1 3 8', guid=guid, operation='splitting')
            await a.expect(10, pb.AoiProp)
            self.assertEqual(await self.admin.execute('@split 1 3 8', guid=guid, operation='splitting'),
                             receipt)
            with self.assertRaises(FieldError):
                await self.admin.execute('@split 8 4 3', guid=guid)
            self.assertEqual(props.revision, receipt['revision'])
            bag = props.snapshot_root(NORMAL_BAG, View.STORE)
            keys = [k.encode() for k, _ in item_entries(bag)]
            self.assertEqual(len(keys), 2)
            await b.call(1743321033, keys)
            await self.reply(b, 14, 105096, {})
            await a.call(1743321033, keys)
            await a.expect(10, pb.AoiProp)
            await self.reply(a, 14, 0, {})
            await self.admin.execute('@move 1 8', guid=guid)
            await a.expect(10, pb.AoiProp)
            await self.reply(a, 6, 0, {'stuff_type': 3})
            await a.call(214552155, 3)
            await a.expect(10, pb.AoiProp)
            await self.reply(a, 6, 0, {'stuff_type': 3})
            revision = props.revision
            await a.call(214552155, 0)
            await self.reply(a, 6, 105093, {})
            await a.call(214552155, 3)
            await self.reply(a, 6, 0, {'stuff_type': 3})
            self.assertEqual(revision, props.revision)
            self.assertNotIn(NORMAL_BAG, props.snapshot(View.OBSERVER))
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            (key, row), = item_entries(a.properties[NORMAL_BAG])
            self.assertEqual((key.encode(), row['wc'], row['index']), (keys[0], 9, 0))
