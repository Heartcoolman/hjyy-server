"""TW view ownership and public rendering data on two local Python clients."""
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.task_items import NORMAL_BAG, item_entries
from scripts.emulator_report import world_report
from tests.simulator.client import CHARACTER
from tests.simulator.peer import apply_outfit, catalog_views
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class CatalogOutfits(WorldCase):
    async def update(self, viewer):
        while True:
            kind, packet = await viewer.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                break
            self.assertEqual(packet.method.index, 1921597561)
        if packet.guid == viewer.entity.guid:
            return apply_area_updates(viewer.properties, packet.props)
        fields = {}
        for prop in packet.props:
            apply_outfit(viewer.public_outfit, prop)
            fields['equip_views'] = dict(viewer.public_outfit)
        return fields

    async def used(self, client, number):
        packet = await client.expect(11, pb.AreaMessage)
        self.assertEqual(packet.method.md5, b'rpc_stuff_operation_back')
        expected = [1, 0, {'No': number}] if number else [1, 105096, {}]
        self.assertEqual(read_prop(packet.param), expected)

    async def event(self, client, event, **data):
        want = self.server.rpc_catalog.get('equips_do_event').index
        while True:
            packet = await client.expect(11, pb.AreaMessage)
            if packet.method.index == 1921597561:
                continue
            break
        self.assertEqual(packet.method.index, want)
        self.assertEqual(read_prop(packet.param), [dict(event=event, errcode=0, data=data)])

    async def test_visible_school_weapons_replace_one_slot_and_survive_rejoin(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        use, wear = (self.server.rpc_catalog.get(name).index
                     for name in ('rpc_use_stuff', 'rpc_dress_equip_view'))
        saved = []
        async with self.client() as a, self.client() as b:
            await self.enter(a)
            with patch.dict(CHARACTER, school=3, body_type=0):
                await self.enter(b, 2)
            a.public_outfit = (await self.appears(a, b))['equip_views']
            b.public_outfit = (await self.appears(b, a))['equip_views']
            for owner, peer, pairs in ((a, b, ((203023, 63), (203003, 33))),
                                       (b, a, ((203025, 68), (203005, 28)))):
                for source, no in pairs:
                    await self.admin.execute(f'@add {source} 1', guid=owner.entity.guid)
                    (_, item), = item_entries((await self.update(owner))[NORMAL_BAG])
                    await owner.call(use, item['ID'])
                    fields = await self.update(owner)
                    self.assertEqual(fields[NORMAL_BAG]['count'], 0)
                    self.assertGreater(fields['equip_views']['has_views'][str(no)], 1)
                    await self.event(owner, 1, No=no, first_active=1)
                    await self.used(owner, source)
                    await peer.time_sync()
                    await owner.call(wear, [no], 0)
                    worn = (await self.update(owner))['equip_views']
                    self.assertEqual(worn['dress_views'], {'4': no})
                    await self.event(owner, 2, type=1, No=[no], from_type=0)
                    seen = (await self.update(peer))['equip_views']
                    self.assertEqual(seen, {k: v for k, v in worn.items() if k != 'has_views'})
                self.assertEqual(set(worn['has_views']), {str(n) for _, n in pairs})
                saved.append(worn)
        await self.wait_empty()
        async with self.client() as a, self.client() as b:
            owner, _ = await self.pair(a, b)
            self.assertEqual([c.properties['equip_views'] for c in (a, b)], saved)
            b.public_outfit = {k: v for k, v in saved[0].items() if k != 'has_views'}
            deadline = max(saved[0]['has_views'].values())
            async with owner.lock:
                await self.world.outfits.expire(self.world, owner, deadline)
            self.assertEqual((await self.update(a))['equip_views']['has_views'], {})
            self.assertEqual((await self.update(b))['equip_views']['dress_views'], {})
            await a.call(wear, [33], 0)
            await a.time_sync()
            self.assertEqual(a.properties['equip_views']['dress_views'], {})
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['equip_views']['has_views'], {})
            self.assertEqual(a.properties['equip_views']['dress_views'], {})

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
                self.assertEqual((await a.expect(11, pb.AreaMessage)).method.index, 1921597561)
                before = owner.actor.properties.revision
                await b.call(use, item['ID'])
                await self.used(b, None)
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
                await self.used(a, 201043)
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
                await self.used(a, 205924)
                notice = await a.expect(11, pb.AreaMessage)
                self.assertEqual(notice.method.index, index('rpc_yayun_achieve_finish'))
                self.assertEqual(read_prop(notice.param), [922, []])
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

    async def test_dye_weapon_material_guard_observer_rewear_and_restart(self):
        self.config = replace(self.config, catalog_items=True)
        async with Server(self.config) as server:
            self.attach(server)
            def rpc(name):
                return server.rpc_catalog.get(name).index

            async with self.client() as a, self.client() as b:
                owner, _ = await self.pair(a, b)
                b.public_outfit = dict(hide_weapon=0, dress_views={}, dress_pos={})
                guid = owner.actor.guid

                async def grant(no, amount):
                    await self.admin.execute(f'@add {no} {amount}', guid=guid)
                    bag = (await self.update(a))[NORMAL_BAG]
                    return next(v for _, v in item_entries(bag) if v['No'] == no)

                for no, view in ((202095, 176), (203043, 177)):
                    item = await grant(no, 1)
                    await a.call(rpc('rpc_use_stuff'), item['ID'])
                    await self.update(a)
                    await self.event(a, 1, No=view, first_active=1)
                    await self.used(a, no)
                await a.call(rpc('rpc_dress_equip_view'), [176, 177], 0)
                await self.update(a)
                await self.update(b)
                await self.event(a, 2, type=1, No=[176, 177], from_type=0)
                show = rpc('rpc_equip_view_hide_weapon')
                await a.call(show, 1)
                for who in (a, b):
                    self.assertEqual((await self.update(who))['equip_views']['hide_weapon'], 1)
                packet = await a.expect(11, pb.AreaMessage)
                self.assertEqual(packet.method.index, rpc('rpc_equip_view_hide_weapon_back'))
                self.assertEqual(read_prop(packet.param), [0])
                dye = rpc('rpc_equip_view_dyeing')
                values = [.25, .75, .75]
                await grant(366003, 10)
                rev = owner.actor.properties.revision
                for args in ((176, 0, [0, 0, 0]), (176, 1, values), (176, 0, [1, 2, 0]),
                             (176, 0, [1, 0]), (175, 0, values), (176, -1, values)):
                    await a.call(dye, *args)
                await a.call(show, 2)
                await a.time_sync()
                self.assertEqual(owner.actor.properties.revision, rev)
                await a.call(dye, 176, 0, values)
                fields = await self.update(a)
                self.assertEqual(fields[NORMAL_BAG]['count'], 0)
                own = fields['equip_views']
                self.assertEqual(own['dyeing'][176]['dyeing_plan_cost'], [10])
                await self.event(a, 9, view_no=176)
                public = (await self.update(b))['equip_views']
                catalog_views(public)
                self.assertEqual(own['176'], public['176'])
                self.assertEqual(public['176']['dyeing_color'], [118, 167, 0])
                self.assertEqual(len(public['176']['dyeing_param']), 13)
                for name, kind in (('rpc_take_off_equip_view', 2), ('rpc_dress_equip_view', 1)):
                    await a.call(rpc(name), [176], 0)
                    await self.update(a)
                    await self.event(a, 2, type=kind, No=[176], from_type=0)
                    view = (await self.update(b))['equip_views']
                    catalog_views(view)
                    self.assertEqual('176' in view, kind == 1)
                self.assertEqual(view, public)
                price = self.world.tw.get('cloth_color_plan_cost', 2)['price']
                def seed(draft):
                    draft['base']['gold'] = price
                    return b'fixture'
                await self.world.change(guid, 'test.plan.budget', seed)
                await self.update(a)
                await a.call(rpc('rpc_unlock_dyeing_plan'), 176, 1)
                self.assertEqual((await self.update(a))['base']['gold'], 0)
                await self.event(a, 7, view_no=176)
                for idx in (1, 0):
                    await a.call(rpc('rpc_use_dyeing_plan'), 176, idx)
                    own = (await self.update(a))['equip_views']
                    await self.event(a, 8, view_no=176)
                    view = (await self.update(b))['equip_views']
                    catalog_views(view)
                    self.assertEqual('dyeing_param' in view['176'], idx == 0)
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.enter(a)
                self.assertEqual(a.properties['equip_views'], own)
                await self.enter(b, 2)
                await self.appears(a, b)
                seen = (await self.appears(b, a))['equip_views']
                self.assertEqual(seen, public)
                catalog_views(seen)
            await self.wait_empty()
