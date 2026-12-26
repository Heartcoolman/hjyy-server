"""Independent TW guide wire vectors and reconnects in a temporary world."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase

START, STEP, FINISH, BACK = 1509534927, 1993531744, 797300811, 1234474784


class GuideSession(WorldCase):
    async def update(self, client):
        packet = await client.expect(10, pb.AoiProp)
        self.assertEqual(packet.guid, client.entity.guid)
        fields = apply_area_updates(client.properties, packet.props)
        self.assertEqual(fields.keys(), {'guides'})
        return fields['guides'], packet.props

    async def finish(self, client, key, no, step):
        await client.call(STEP, no, step, True)
        await client.call(FINISH, no)
        await client.call(STEP, no, step, False)
        bag, writes = await self.update(client)
        self.assertEqual({item.name.svalue for item in writes}, {b'is_finished', b'finish_time'})
        for item in writes:
            self.assertEqual([k.svalue for k in item.path], [b'guides', key.encode()])
        self.assertEqual(bag[key]['is_finished'], 1)
        self.assertGreaterEqual(bag[key]['finish_time'], bag[key]['begin_time'])
        packet = await client.expect(11, pb.AreaMessage)
        self.assertEqual((packet.guid, packet.id), (client.entity.guid, client.entity.id))
        self.assertEqual((packet.method.index, read_prop(packet.param)), (BACK, [no]))

    async def test_owner_updates_callbacks_private_snapshot_and_resume(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            player, other = await self.pair(a, b)
            self.assertNotIn('guides', a.properties)
            await a.call(START, 1)  # Section 72 has not finished.
            await a.time_sync()
            await a.call(START, 72)
            bag, _ = await self.update(a)
            key, = bag.keys() - {'count', 'capacity'}
            self.assertEqual((len(key), bag[key]['ID'], bag[key]['No']), (16, key.encode(), 72))
            self.assertEqual((bag[key]['is_finished'], bag['count']), (0, 1))
            old = player.actor.properties.revision
            await b.call(START, key.encode())  # Instance ids are never section numbers.
            await b.call(FINISH, 72)
            await a.call(START, 72)
            await a.call(STEP, 72, 1, True)
            await a.call(FINISH, 72)
            await a.time_sync()
            await b.time_sync()
            self.assertEqual(old, player.actor.properties.revision)
            self.assertFalse(other.actor.properties.has_root('guides'))
            await self.finish(a, key, 72, 154)
            await a.call(FINISH, 72)
            await a.call(START, 1)
            bag, _ = await self.update(a)
            pending, = bag.keys() - {'count', 'capacity', key}
            self.assertEqual((bag['count'], bag[pending]['is_finished']), (2, 0))
            await a.call(STEP, 1, 1, True)
            await a.time_sync()
            # A local UI tutorial must not prevent ordinary inventory updates.
            await self.admin.execute('@add 206043 1', guid=a.entity.guid)
            packet = await a.expect(10, pb.AoiProp)
            self.assertIn(NORMAL_BAG, apply_area_updates(a.properties, packet.props))
            await b.time_sync()
            saved = player.actor.properties.snapshot(View.STORE)['guides']
            self.assertEqual(saved[key]['ID'], key)
            self.assertTrue(saved[key]['is_finished'])
            self.assertFalse(saved[pending]['is_finished'])
        await self.wait_empty()
        async with self.client() as a, self.client() as b:
            await self.enter(a)
            await self.enter(b, 2)
            self.assertEqual(a.properties['guides'], bag)
            self.assertNotIn('guides', b.properties)
            await self.appears(a, b)
            self.assertNotIn('guides', await self.appears(b, a))
            await a.call(FINISH, 1)  # No step cursor carried across sessions.
            await a.call(START, 1)
            await a.time_sync()
            await self.finish(a, pending, 1, 1)
            self.assertEqual(a.properties['guides']['count'], 2)
            await b.time_sync()
