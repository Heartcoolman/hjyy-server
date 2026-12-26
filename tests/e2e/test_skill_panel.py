"""Local catalog sessions, including wire order and the observer's view."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class PanelTraffic(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def update(self, client, state):
        packet = await client.expect(10, pb.AoiProp)
        return apply_area_updates(state, packet.props)

    async def test_skill_queue_and_saved_layout_are_private_and_survive_relogin(self):
        await self.start()
        ack = self.server.rpc_catalog.get('rpc_gameplay_open_one').index
        slot = self.server.rpc_catalog.get('skill_slot_confirm').index
        async with self.client() as a, self.client() as b:
            owner = await self.enter(a)
            await self.admin.execute('@lv 40', guid=a.entity.guid)
            await self.update(a, a.properties)
            await self.enter(b, 2)
            await self.appears(a, b)
            peer = await self.appears(b, a)
            self.assertNotIn('skills', peer)
            props = owner.actor.properties
            seen = {}
            for key in (100130, 100115, 101201, 100133, 100136, 100131, 100116, 100119, 100132, 35):
                await a.call(ack, key)
                seen[key] = 1
                self.assertEqual(await self.update(a, a.properties), {'gameplay_opening': {'has_open': seen}})
            rev = props.revision
            for key in (100130, 100320, 39, 12, 0, [], b''):
                await a.call(ack, key)
            await a.time_sync()
            self.assertEqual(rev, props.revision)
            self.assertNotIn('gameplay_opening', props.snapshot(View.OBSERVER))
            self.assertNotIn(15250, props.snapshot(View.STORE).get('tasks_finish_map', {}))
            before = props.snapshot(View.STORE)
            slots = a.properties['skills']['slot'].copy()
            slots[1], slots[12] = slots[12], slots[1]
            await a.call(slot, slots)
            changed = await self.update(a, a.properties)
            self.assertEqual(set(changed), {'skills'})
            self.assertEqual(changed['skills']['slot'], slots)
            for error in (0, 10100):
                if error:
                    await a.call(slot, slots[:-1])
                message = await a.expect(11, pb.AreaMessage)
                self.assertEqual(message.method.md5, b'rpc_skill_manager')
                self.assertEqual(read_prop(message.param), [b'slot_confirm', error, {'__slot': slots}])
            self.assertEqual(props.snapshot(View.STORE)['attr'], before['attr'])
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a, self.client() as b:
            await self.enter(a)
            self.assertEqual(a.properties['skills']['slot'], slots)
            self.assertEqual(a.properties['gameplay_opening']['has_open'], seen)
            await self.enter(b, 2)
            await self.appears(a, b)
            peer = await self.appears(b, a)
            self.assertNotIn('skills', peer)
            self.assertNotIn('gameplay_opening', peer)
            await a.call(ack, 100130)
            await a.time_sync()

    async def test_manual_mode_is_public_transient_and_does_not_start_aggro(self):
        await self.start()
        report = self.server.rpc_catalog.get('rpc_report_manual_combat').index
        async with self.client() as a, self.client() as b:
            owner, _ = await self.pair(a, b)
            props, peer = owner.actor.properties, {}
            for flag in (1, 0, 1):
                await a.call(report, flag)
                for viewer, state in ((a, a.properties), (b, peer)):
                    delta = await self.update(viewer, state)
                    self.assertEqual(delta['combat']['in_manual_battle'], flag)
                self.assertFalse(owner.combat.in_battle)
                self.assertNotIn('combat', props.snapshot(View.STORE))
                rev = props.revision
                for ignored in (flag, 2, -1, b'1'):
                    await a.call(report, ignored)
                await a.time_sync()
                self.assertEqual(props.revision, rev)
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertNotIn('combat', a.properties)
