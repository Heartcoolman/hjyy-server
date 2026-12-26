"""TW 63.1.1.79 sync_by_id is received on the viewer's PlayerAvatar."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.services.tw_contracts import sync_event
from tests.simulator.protocol import read_prop
from .world_case import WorldCase


class EntityEvents(WorldCase):
    async def event(self, viewer, source, name, data):
        msg = await viewer.expect(11, pb.AreaMessage)
        self.assertEqual((msg.id, msg.guid), (viewer.entity.id, viewer.entity.guid))
        self.assertEqual(msg.method.index, self.server.rpc_catalog.get('sync_by_id').index)
        self.assertEqual(read_prop(msg.param), [source.entity.id, sync_event(name), [data]])

    async def test_interleaved_sources_recipient_flags_and_fresh_subscriptions(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            source = await self.enter(a)
            source.actor.sync(sync_event('Jump'), {'jump_state': 305})
            target = await self.enter(b, 2)
            await self.appears(a, b)
            await self.appears(b, a)
            await a.time_sync()
            await b.time_sync()
            jump = {'jump_state': 337}
            source.actor.sync(sync_event('Jump'), jump)
            target.actor.sync(sync_event('RideDown'), {})
            source.actor.sync(sync_event('JumpEnd'), {'jump_state': 2113})
            jump['jump_state'] = 0
            await self.event(a, b, 'RideDown', {})
            await self.event(b, a, 'Jump', {'jump_state': 337})
            await self.event(b, b, 'RideDown', {})
            await self.event(b, a, 'JumpEnd', {'jump_state': 2113})
            with self.assertRaises(ValueError):
                source.actor.sync(sync_event('Jump'), jump, observers=False)
            with self.assertRaises(ValueError):
                source.actor.sync(-1, {})
            await a.time_sync()
            await b.time_sync()
