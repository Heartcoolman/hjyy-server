"""One continuous offline trip with two users, a map change and a fresh process state."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.app import Server
from scripts.emulator_report import travel_report
from tests.simulator.peer import public_fields
from tests.simulator.protocol import read_area_fields
from .world_case import WorldCase


class Tour(WorldCase):
    def setup_tables(self, tables):
        # Keep the single active NPC and both maps from the real local tables.
        pass

    @asynccontextmanager
    async def running(self):
        async with Server(self.config) as server:
            self.attach(server)
            yield
            await self.wait_empty()
            self.assertEqual(server.counters['rejected_moves'], 0)
            self.assertEqual(server.counters['unknown_rpc'], 0)

    async def scene(self, viewer, other=None, *, npc=True):
        expected = {}
        if other:
            expected[other.entity.guid] = b'Avatar'
        if npc:
            expected[self.world.npcs[3].guid] = b'Npc'
        event = await viewer.expect(9, pb.AoiGuid)
        self.assertEqual((event.guid, [*event.init, *event.enter]),
                         (viewer.entity.guid, sorted(expected)))
        values = {}
        for guid, kind in sorted(expected.items()):
            msg = await viewer.expect(12, pb.AreaCreateEntityMsg)
            self.assertEqual((msg.guid, msg.props.guid, msg.name), (guid, guid, kind))
            values[kind] = read_area_fields(msg.props.props)
            if kind == b'Npc':
                self.assertEqual((values[kind]['No'], values[kind]['serial_id']), (15147, 90003))
            else:
                self.assertEqual(msg.id, other.entity.id)
                public_fields(msg.props.props, initial=True)
        return values.get(b'Avatar')

    async def left(self, viewer, *guids):
        notice = await viewer.expect(9, pb.AoiGuid)
        self.assertEqual((notice.guid, list(notice.remove)), (viewer.entity.guid, sorted(guids)))

    async def update(self, viewer, target, roots):
        packet = await viewer.expect(10, pb.AoiProp)
        self.assertEqual(packet.guid, target.entity.guid)
        if viewer is not target:
            public_fields(packet.props, initial=False)
        self.assertFalse(any(item.path for item in packet.props))
        fields = read_area_fields(packet.props)
        self.assertEqual(fields.keys(), set(roots))
        return fields

    async def talk(self, sender, recipient, channel, text):
        fields = {'c': channel, 'msg': text}
        if channel == 'personal':
            fields['to_pid'] = recipient.entity.id
        await sender.call('chat_send_message', fields)
        for viewer in (sender, recipient):
            data = await self.chat(viewer)
            self.assertEqual((data['entity_id'], data['channel'], data['msg']),
                             (sender.entity.id, channel.encode(), text.encode()))
            if channel == 'personal':
                self.assertEqual(data['unread'], int(viewer is recipient))

    async def visit(self, owner, peer):
        guid = owner.entity.guid
        await self.admin.execute('@map 2104', guid=guid)
        await self.left(owner, peer.entity.guid, self.world.npcs[3].guid)
        await self.left(peer, guid)
        self.assertEqual(await owner.transferred(), 2104)

    async def test_continuous_walk_npc_dress_chat_visit_and_restart(self):
        async with self.running():
            async with self.client() as a, self.client() as b:
                player = await self.enter(a)
                await self.scene(a)
                await self.enter(b, 2)
                await self.scene(a, b, npc=False)
                initial = await self.scene(b, a)
                self.assertEqual(initial['equip_views'], {'hide_weapon': 0})
                primary = a.entity.guid
                session_id = player.session.session_id
                home = (417., 58.25, 324.)
                await a.send(a.movement(*home, yaw=1.25, speed=0))
                pos, = (await b.expect(8, pb.AoiInfo)).pos
                self.assertEqual((pos.guid, pos.pos.x, pos.pos.y, pos.pos.z, pos.dir.yaw),
                                 (primary, *home, 1.25))
                await self.admin.execute('@action roll', guid=primary)
                await self.admin.execute('@action cancel', guid=primary)
                for viewer in a, b:
                    await self.cue(viewer, a, 'roll', 'start', 1)
                    await self.cue(viewer, a, 'roll', 'cancel', 2)
                await self.admin.execute('@wardrobe grant 91001 7', guid=primary, operation='tickets')
                await self.update(a, a, ['wardrobe', 'normal_stuffs_data'])
                await self.admin.execute('@wardrobe unlock 92001', guid=primary)
                private = await self.update(a, a, ['wardrobe', 'normal_stuffs_data'])
                bag = private['normal_stuffs_data']
                self.assertEqual(sum(v['wrap_count'] for v in bag.values()), 6)
                preview = await self.admin.execute('@preview wear 92001', guid=primary)
                await self.admin.execute('@wardrobe wear 92001', guid=primary)
                for viewer in a, b:
                    self.assertEqual(await self.update(viewer, a, ['equip_views']), preview)
                await self.talk(b, a, 'world', '在这里集合')
                await self.talk(a, b, 'space', '我在树旁')
                await self.talk(a, b, 'personal', '一起出发')
                await self.visit(a, b)
                # Two changes during loading must result in just the final appearance.
                await self.admin.execute('@wardrobe dye 92001 2', guid=primary)
                await self.admin.execute('@wardrobe weapon 1', guid=primary)
                await a.time_sync()
                await b.time_sync()
                await a.send(a.movement(*a.xyz, yaw=a.yaw, speed=0))
                final = await self.update(a, a, ['wardrobe', 'equip_views'])
                worn = final['equip_views']
                self.assertEqual(worn['hide_weapon'], 1)
                self.assertEqual(worn['dress_views'][92001]['dyeing_color'], [170, 64, 59])
                await self.talk(a, b, 'world', '已到达')
                await a.call('chat_send_message', dict(c='space', msg='只在新图'))
                self.assertEqual((await self.chat(a))['msg'], '只在新图'.encode())
                await a.time_sync()
                await b.time_sync()
                await self.admin.execute('@map 2104', guid=b.entity.guid)
                await self.left(b, self.world.npcs[3].guid)
                await b.transferred()
                await b.send(b.movement(*b.xyz, yaw=b.yaw, speed=0))
                await self.scene(a, b, npc=False)
                new_view = await self.scene(b, a, npc=False)
                self.assertEqual(new_view['equip_views'], worn)
                await self.talk(b, a, 'space', '又见面了')
                await self.admin.execute('@map home', guid=primary)
                await self.left(a, b.entity.guid)
                await self.left(b, primary)
                await a.transferred()
                self.assertEqual((a.map_no, a.xyz, a.yaw), (74, home, 1.25))
                await a.send(a.movement(*a.xyz, yaw=a.yaw, speed=0))
                await self.scene(a)
                await a.time_sync()
                await b.time_sync()

        report = travel_report(self.root / 'logs', session_id)
        self.assertEqual(report['server_errors'], 0)
        self.assertEqual(report['travel']['events']['map_arrival'], 2)
        self.assertFalse(report['world']['sequence_issues'])
        self.assertFalse(any(p['field_issues'] for p in report['world']['peers'].values()))
        async with self.running():
            async with self.client() as a, self.client() as b:
                await self.enter(a)
                self.assertEqual((a.map_no, a.xyz, a.yaw), (74, home, 1.25))
                self.assertEqual(a.properties['normal_stuffs_data'], bag)
                self.assertEqual(a.properties['wardrobe'], final['wardrobe'])
                self.assertEqual(a.properties['equip_views'], worn)
                await self.scene(a)
                await self.enter(b, 2)
                self.assertEqual(b.map_no, 74)
                await self.scene(a, b, npc=False)
                self.assertEqual((await self.scene(b, a))['equip_views'], worn)
                await self.admin.execute('@wardrobe grant 91001 7', guid=a.entity.guid,
                                         operation='tickets')
                await b.call('chat_get_personal_chat_history', a.entity.id, 0)
                event, = await b._receive_rpc('chat_do_event', 1)
                self.assertEqual(event['data']['c'], [])
                await self.talk(a, b, 'personal', '重启后再聊')
                await a.time_sync()
                await b.time_sync()

    async def test_disconnect_while_loading_keeps_outfit_without_leaking_to_alt_character(self):
        self.config = replace(self.config, save_interval=.025)
        async with self.running():
            async with self.client() as b:
                await self.enter(b, 2)
                await self.scene(b)
                async with self.client() as a:
                    await self.enter(a, name='主角色')
                    await self.scene(a, b)
                    await self.scene(b, a, npc=False)
                    main = a.entity.guid
                    await self.visit(a, b)
                    for line in ('grant 91001 2', 'unlock 92001', 'wear 92001', 'dye 92001 1'):
                        await self.admin.execute('@wardrobe ' + line, guid=main)
                    await a.time_sync()
                    self.assertTrue(self.world.players[main].pending)
                await self.wait_left(main)
                async with self.client() as alt:
                    await self.enter(alt, name='另一角色', new=True)
                    self.assertNotIn('wardrobe', alt.properties)
                    self.assertFalse(alt.properties['normal_stuffs_data'])
                    await self.scene(alt, b)
                    self.assertEqual((await self.scene(b, alt, npc=False))['equip_views'],
                                     {'hide_weapon': 0})
                await self.left(b, alt.entity.guid)
                async with self.client() as again:
                    await self.enter(again, name='主角色')
                    self.assertEqual(again.map_no, 74)
                    self.assertEqual(again.properties['normal_stuffs_data'][1]['wrap_count'], 1)
                    await self.scene(again, b)
                    observed = await self.scene(b, again, npc=False)
                    self.assertEqual(observed['equip_views']['dress_views'][92001]['dyeing_color'],
                                     [31, 113, 119])
                    await self.talk(b, again, 'personal', '回来了')
                    await asyncio.gather(again.time_sync(), b.time_sync())
