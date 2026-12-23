"""TW toy collection over loopback with an owner and an observer."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.task_items import item_entries
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase

TOY = 319510
NO_TOY_TYPE = 369035


class ToyCollect(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def call(self, client, name, *args):
        await client.call(self.server.rpc_catalog.get(name).index, *args)

    async def reply(self, client, name):
        message = await client.expect(11, pb.AreaMessage)
        self.assertEqual((message.id, message.method.index),
                         (client.entity.id, self.server.rpc_catalog.get(name).index))
        return read_prop(message.param) or []

    async def delta(self, client):
        message = await client.expect(10, pb.AoiProp)
        self.assertEqual(message.guid, client.entity.guid)
        return apply_area_updates(client.properties, message.props)

    async def test_collect_duplicate_notify_observer_and_restart(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                owner = await self.enter(a)
                await self.enter(b, 2)
                peer_view = await self.appears(b, a)
                await self.appears(a, b)
                self.assertNotIn('toy_stuffs_data', peer_view)
                self.assertNotIn('story_collect', peer_view)
                guid = owner.actor.guid
                await self.call(a, 'tianji_collect_toy', TOY)
                self.assertEqual(await self.reply(a, 'tianji_toy_do_event'),
                                 [dict(event=4, errcode=3)])
                await a.time_sync()
                await self.admin.execute('@add 319510 2', guid=guid, operation='toy-add')
                added = await self.delta(a)
                self.assertEqual(set(added), {'normal_stuffs_data'})
                bag = added['normal_stuffs_data']
                self.assertEqual(bag['capacity'],
                                 self.world.tw.get('stuff_config', 2)['initial_num'])
                self.assertEqual(bag['count'], 2)
                self.assertEqual({item['No'] for _, item in item_entries(bag)}, {TOY})
                self.assertEqual(sorted(item['wc'] for _, item in item_entries(bag)), [1, 1])
                self.assertEqual(sorted(item['index'] for _, item in item_entries(bag)), [0, 1])

                await self.call(a, 'tianji_collect_toy', NO_TOY_TYPE)
                self.assertEqual(await self.reply(a, 'tianji_toy_do_event'),
                                 [dict(event=4, errcode=6)])
                await a.time_sync()
                revision = owner.actor.properties.revision
                await self.call(a, 'tianji_collect_toy', TOY)
                collected = await self.delta(a)
                self.assertEqual(set(collected),
                                 {'normal_stuffs_data', 'toy_stuffs_data', 'story_collect'})
                bag = collected['normal_stuffs_data']
                self.assertEqual(bag['count'], 1)
                remaining_key, remaining = next(item_entries(bag))
                self.assertRegex(remaining_key, r'^[0-9a-f]{24}$')
                self.assertEqual((remaining['No'], remaining['wc']), (TOY, 1))
                toys = collected['toy_stuffs_data']
                self.assertEqual((toys['capacity'], toys['count']), (2000, 1))
                key, toy = next(item_entries(toys))
                self.assertRegex(key, r'^[0-9a-f]{24}$')
                self.assertEqual(toy, dict(toy, ID=key.encode(), No=TOY, index=0, wc=1))
                self.assertIs(type(toy['stuff_add_ts']), int)
                self.assertGreater(toy['stuff_add_ts'], 0)
                self.assertEqual(collected['story_collect'], {
                    'toy_collected': {TOY: 1},
                    'toy_collect_notify': {TOY: 1},
                })
                self.assertEqual(await self.reply(a, 'tianji_toy_do_event'),
                                 [dict(event=4, errcode=1)])
                self.assertGreater(owner.actor.properties.revision, revision)
                self.assertNotIn('toy_stuffs_data',
                                 owner.actor.properties.snapshot(View.OBSERVER))
                self.assertNotIn('story_collect',
                                 owner.actor.properties.snapshot(View.OBSERVER))
                self.assertNotIn('toy_stuffs_data', b.properties)
                self.assertNotIn('story_collect', b.properties)
                await b.time_sync()

                revision = owner.actor.properties.revision
                await self.call(a, 'tianji_collect_toy', TOY)
                self.assertEqual(await self.reply(a, 'tianji_toy_do_event'),
                                 [dict(event=4, errcode=4)])
                await a.time_sync()
                self.assertEqual(owner.actor.properties.revision, revision)
                self.assertEqual(a.properties['normal_stuffs_data'], bag)
                self.assertEqual(a.properties['toy_stuffs_data'], toys)
                await b.time_sync()

                await self.call(a, 'clear_toy_collect_notify', [TOY])
                cleared = await self.delta(a)
                self.assertEqual(set(cleared), {'story_collect'})
                self.assertEqual(cleared['story_collect'], {
                    'toy_collected': {TOY: 1},
                    'toy_collect_notify': {},
                })
                self.assertEqual(await self.reply(a, 'rpc_toy_collect_notify_back'), [])
                await b.time_sync()

                revision = owner.actor.properties.revision
                await self.call(a, 'clear_toy_collect_notify', [TOY])
                self.assertEqual(await self.reply(a, 'rpc_toy_collect_notify_back'), [])
                await a.time_sync()
                self.assertEqual(owner.actor.properties.revision, revision)
                await self.call(a, 'clear_toy_collect_notify', [])
                self.assertEqual(await self.reply(a, 'rpc_toy_collect_notify_back'), [])
                await a.time_sync()
                self.assertEqual(owner.actor.properties.revision, revision)
                await b.time_sync()
            await self.wait_empty()

        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                owner = await self.enter(a)
                await self.enter(b, 2)
                peer_view = await self.appears(b, a)
                await self.appears(a, b)
                self.assertEqual(a.properties['normal_stuffs_data'], bag)
                self.assertEqual(a.properties['toy_stuffs_data'], toys)
                self.assertEqual(a.properties['story_collect'], cleared['story_collect'])
                self.assertNotIn('toy_stuffs_data', peer_view)
                self.assertNotIn('story_collect', peer_view)
                self.assertNotIn('toy_stuffs_data',
                                 owner.actor.properties.snapshot(View.OBSERVER))
                self.assertNotIn('story_collect',
                                 owner.actor.properties.snapshot(View.OBSERVER))
                await b.time_sync()
            await self.wait_empty()
