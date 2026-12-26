"""Loopback item use, deferred recovery and re-entry on a disposable character."""
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.recovery import DATA, TIMERS
from hjyy.sync.schema import View
from tests.simulator.protocol import read_area_fields, read_prop
from .world_case import WorldCase


class Recovery(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)
        self.now = 1_800_000_000_000
        self.enterContext(patch('hjyy.services.recovery.wall_ms', side_effect=lambda: self.now))

    async def rpc(self, client, method, params):
        packet = await client.expect(11, pb.AreaMessage)
        self.assertEqual((packet.method.md5, packet.guid), (method, client.entity.guid))
        self.assertEqual(read_prop(packet.param), params)

    async def test_mp_recovery_cooldown_and_effect_are_private(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            owner, _ = await self.pair(a, b)
            guid, props = owner.actor.guid, owner.actor.properties

            def spend(data):
                data['attr']['MP'] = 1
                return b'spent'

            await self.world.app.db.delivered(await self.world.change(guid, 'spent', spend))
            await a.expect(10, pb.AoiProp)
            await self.admin.execute('@add 316001 1', guid=guid)
            await a.expect(10, pb.AoiProp)
            (key, _), = item_entries(props.snapshot_root(NORMAL_BAG, View.OWNER))
            await a.call(self.server.rpc_catalog.get('rpc_use_stuff').index, key.encode())
            await a.expect(10, pb.AoiProp)
            await self.rpc(a, b'sync_by_id', [a.entity.id, 1, [[1042, 2600, a.entity.id]]])
            await self.rpc(a, b'rpc_stuff_operation_back', [1, 0, {'No': 316001}])
            self.assertEqual(props.snapshot_root(DATA, View.OWNER)['drug_mp_cd'], 60)
            self.now += 1000
            await a.expect(10, pb.AoiProp)
            await self.rpc(a, b'sync_by_id', [a.entity.id, 1, [[1042, 176, a.entity.id]]])
            self.assertEqual(props.snapshot_root('attr', View.STORE)['MP'], 2777)
            await b.time_sync()
        await self.wait_empty()

    async def test_timed_food_is_spent_once_and_does_not_restart_on_login(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                owner, _ = await self.pair(a, b)
                props, guid = owner.actor.properties, owner.actor.guid
                await self.admin.execute('@add 313001 2', guid=guid)
                await a.expect(10, pb.AoiProp)
                (key, _), = item_entries(props.snapshot_root(NORMAL_BAG, View.OWNER))
                use = server.rpc_catalog.get('rpc_use_stuff').index
                multi = server.rpc_catalog.get('rpc_use_stuff_multi').index
                reply = b'rpc_stuff_operation_back'
                entry = {'No': 313001}
                await a.call(use, key.encode())
                await self.rpc(a, reply, [1, 105102, entry])
                await self.admin.execute('@hp 1', guid=guid)
                for viewer in (a, b):
                    await viewer.expect(10, pb.AoiProp)
                await a.call(multi, key.encode(), 3)
                await self.rpc(a, reply, [1, 105077, entry])
                await a.call(use, key.encode())
                await a.expect(10, pb.AoiProp)
                await self.rpc(a, reply, [1, 0, entry])
                revision = props.revision
                await a.call(use, key.encode())
                await self.rpc(a, reply, [1, 105105, entry])
                self.assertEqual(props.revision, revision)
                self.assertEqual(props.snapshot_root(NORMAL_BAG, View.STORE)[key]['wrap_count'], 1)
                await b.time_sync()
                self.now += 1000
                for viewer in (a, b):
                    packet = await viewer.expect(10, pb.AoiProp)
                    fields = read_area_fields(packet.props)
                    self.assertEqual(fields.get('attr', fields)['HP'], 135)
                    await self.rpc(viewer, b'sync_by_id', [a.entity.id, 1, [[3041, 134, a.entity.id]]])
            await self.wait_empty()
        self.now += 1000
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                owner = await self.enter(a)
                self.assertEqual(a.properties['attr']['HP'], 269)
                self.assertEqual(a.properties[DATA]['food_hp_cd'], 8)
                self.assertEqual(a.properties[NORMAL_BAG][key]['wc'], 1)
                self.assertNotIn(TIMERS, a.properties)
                self.now += 8000
                await a.expect(10, pb.AoiProp)
                total = a.properties['attr']['HP_MAX']
                await self.rpc(a, b'sync_by_id', [a.entity.id, 1, [[3041, total - 269, a.entity.id]]])
                self.assertEqual(owner.actor.properties.snapshot_root(TIMERS, View.STORE), {})
                self.assertEqual(owner.actor.properties.snapshot_root(DATA, View.OWNER)['food_hp_cd'], 0)
                await self.admin.execute('@hp 1')
                await a.expect(10, pb.AoiProp)
                await a.call(multi, key.encode(), 1)
                await a.expect(10, pb.AoiProp)
                await self.rpc(a, reply, [1, 0, entry])
                self.assertNotIn(key, owner.actor.properties.snapshot_root(NORMAL_BAG, View.STORE))
            await self.wait_empty()
