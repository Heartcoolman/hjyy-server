"""TW view ownership and public rendering data on two local Python clients."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.task_items import NORMAL_BAG, item_entries
from scripts.emulator_report import world_report
from tests.simulator.peer import apply_outfit, catalog_views
from tests.simulator.protocol import read_area_fields, read_prop
from .world_case import WorldCase


class CatalogOutfits(WorldCase):
    async def update(self, viewer):
        packet = await viewer.expect(10, pb.AoiProp)
        fields = read_area_fields([p for p in packet.props if not p.path])
        self.assertNotIn('equip_views', fields)
        for prop in packet.props:
            if prop.path:
                if packet.guid == viewer.entity.guid:
                    equip = viewer.properties['equip_views']
                else:
                    equip = viewer.public_outfit
                apply_outfit(equip, prop)
                fields['equip_views'] = dict(equip)
        return fields

    async def event(self, client, event, **data):
        packet = await client.expect(11, pb.AreaMessage)
        self.assertEqual(packet.method.index, self.server.rpc_catalog.get('equips_do_event').index)
        self.assertEqual(read_prop(packet.param), [dict(event=event, errcode=0, data=data)])

    async def test_use_wear_rejoin_take_off(self):
        self.config = replace(self.config, catalog_items=True)
        async with Server(self.config) as server:
            self.attach(server)
            use, wear, off = [server.rpc_catalog.get(name).index for name in
                              ('rpc_use_stuff', 'rpc_dress_equip_view', 'rpc_take_off_equip_view')]
            async with self.client() as a, self.client() as b:
                owner, peer = await self.pair(a, b)
                b.public_outfit = dict(hide_weapon=0, dress_views={}, dress_pos={})
                guid = owner.actor.guid
                await self.admin.execute('@add 201043 1', guid=guid)
                (_, item), = item_entries((await self.update(a))[NORMAL_BAG])
                before = owner.actor.properties.revision
                await b.call(use, item['ID'])
                await a.call(wear, [175], 0)
                await a.time_sync()
                await b.time_sync()
                self.assertEqual(owner.actor.properties.revision, before)
                await a.call(use, item['ID'])
                fields = await self.update(a)
                self.assertEqual(fields[NORMAL_BAG], {'capacity': self.world.normal_items.slots, 'count': 0})
                deadlines = fields['equip_views']['has_views']
                self.assertGreater(deadlines['175'], 1)
                await self.event(a, 1, No=175, first_active=1)
                await b.time_sync()
                await a.call(wear, [175], 0)
                worn = (await self.update(a))['equip_views']
                self.assertEqual(worn['dress_views'], {'6': 175})
                self.assertEqual(worn['dress_pos'], {})
                self.assertEqual(worn['175'], dict(ID=b'175', No=175))
                await self.event(a, 2, type=1, No=[175], from_type=0)
                public = dict(worn)
                with self.assertRaises(AssertionError):
                    catalog_views(public)
                del public['has_views']
                catalog_views(public)
                self.assertEqual(await self.update(b), {'equip_views': public})
                observer = peer.session.session_id
            await self.wait_empty()
        report = world_report(self.root / 'logs', observer)
        self.assertFalse(report['world']['peers'][guid]['field_issues'])
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.enter(a)
                self.assertEqual(a.properties['equip_views'], worn)
                await self.enter(b, 2)
                await self.appears(a, b)
                self.assertEqual((await self.appears(b, a))['equip_views'], public)
                b.public_outfit = public.copy()
                await a.call(off, [175], 0)
                bare = dict(hide_weapon=0, dress_views={}, dress_pos={})
                self.assertEqual(await self.update(a), {'equip_views': dict(bare, has_views=deadlines)})
                await self.event(a, 2, type=2, No=[175], from_type=0)
                self.assertEqual(await self.update(b), {'equip_views': bare})
            await self.wait_empty()

    async def test_multi_position_headwear(self):
        self.config = replace(self.config, catalog_items=True)
        async with Server(self.config) as server:
            self.attach(server)
            def index(name):
                return server.rpc_catalog.get(name).index

            async with self.client() as a, self.client() as b:
                owner, _ = await self.pair(a, b)
                b.public_outfit = dict(hide_weapon=0, dress_views={}, dress_pos={})
                await self.admin.execute('@add 205924 1', guid=owner.actor.guid)
                (_, item), = item_entries((await self.update(a))[NORMAL_BAG])
                await a.call(index('rpc_use_stuff'), item['ID'])
                self.assertEqual((await self.update(a))['equip_views']['has_views'], {'3747': -1})
                await self.event(a, 1, No=3747, first_active=1)
                await a.call(index('rpc_dress_equip_view'), [3747], 0)
                for viewer in (a, b):
                    equip = (await self.update(viewer))['equip_views']
                    self.assertEqual(equip['dress_views'], {'24': 3747})
                await self.event(a, 2, type=1, No=[3747], from_type=0)
                change = index('rpc_equip_view_no2pos')
                await b.call(change, 3747, 1, 0, [])
                await b.time_sync()
                for pos in (0, 1):
                    await a.call(change, 3747, pos, 0, [])
                    for viewer in (a, b):
                        equip = (await self.update(viewer))['equip_views']
                        self.assertEqual(equip['dress_pos'], {'3747': pos})
                        self.assertEqual(equip['3747'], dict(ID=b'3747', No=3747))
                    await self.event(a, 34, view_no=3747, pos=pos, is_offset=0)
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a:
                await self.enter(a)
                self.assertEqual(a.properties['equip_views']['dress_pos'], {'3747': 1})
            await self.wait_empty()
