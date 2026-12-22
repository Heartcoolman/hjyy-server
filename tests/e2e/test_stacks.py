"""TW bag requests, terminal-only operations and durable rollback."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from tests.simulator.protocol import read_prop
from .world_case import WorldCase


class Stacks(WorldCase):
    async def reply(self, client, action, code, extra):
        packet = await client.expect(11, pb.AreaMessage)
        self.assertEqual((packet.method.md5, packet.guid), (b'rpc_stuff_operation_back', client.entity.guid))
        self.assertEqual(read_prop(packet.param), [action, code, extra])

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
