"""Two Python clients, one disposable world and the real per-viewer update stream."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
import json

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from hjyy.services.tables import DEFAULT_TABLES
from scripts.emulator_report import world_report
from tests.simulator.peer import PeerView
from tests.simulator.protocol import read_area_fields
from .support import OfflineTest

BAG = 'normal_stuffs_data'
PRIVATE = 'wardrobe'
PUBLIC = 'equip_views'


class WardrobeFlow(OfflineTest):
    def setUp(self):
        super().setUp()
        world = json.loads(DEFAULT_TABLES.read_text(encoding='utf8'))
        for placement in world['tables']['placements']:
            placement['active'] = False
        table = self.root / 'world.json'
        table.write_text(json.dumps(world), encoding='utf8')
        self.config = replace(self.config, host='127.0.0.1', port=0, framework=True,
                              share_avatars=True, spaceno=74, id_format='base64',
                              tick_seconds=0.025, world_table=table)

    async def enter(self, client, number):
        rows = await client.login(f'test_user_{number:03d}')
        avatar = rows[0]['id'] if rows else await client.create(f'衣柜测试{number}')
        await client.enter(avatar)
        return client.entity.guid

    async def nearby(self, client, other):
        view = PeerView(client.entity.guid)
        entry = view.consume(9, await client.expect(9, pb.AoiGuid))
        self.assertEqual(entry['entering'], [other])
        packet = await client.expect(12, pb.AreaCreateEntityMsg)
        self.assertEqual(view.consume(12, packet)['kind'], 'Avatar')
        fields = read_area_fields(packet.props.props)
        self.assertEqual(set(fields), {'base', 'attr', PUBLIC})
        self.assertEqual(set(fields['base']), {'nickname', 'level', 'school', 'body_type'})
        self.assertEqual(fields['attr'], {'HP': 1, 'HP_MAX': 1})
        return view, fields

    @asynccontextmanager
    async def pair(self):
        async with Server(self.config) as self.server:
            self.admin = Console(self.server.world, test_inventory=True)
            async with self.client() as self.owner, self.client() as self.observer:
                self.guid = await self.enter(self.owner, 1)
                second = await self.enter(self.observer, 2)
                await self.nearby(self.owner, second)
                self.view, self.visible = await self.nearby(self.observer, self.guid)
                self.assertEqual(self.visible[PUBLIC], self.owner.properties[PUBLIC])
                self.assertNotIn(PRIVATE, self.observer.properties)
                self.assertEqual(self.observer.properties[BAG], {})
                session = self.server.world.players[second].session.session_id
                yield
                # A queued extra update on either connection fails this ordered echo.
                await self.owner.time_sync()
                await self.observer.time_sync()
            await self.wait_empty()
        report = world_report(self.root / 'logs', session)
        self.assertEqual(report['server_errors'], 0)
        self.assertFalse(report['world']['sequence_issues'])
        self.assertFalse(report['world']['peers'][self.guid]['field_issues'])

    async def update(self, client, document, roots, *, peer=False):
        message = await client.expect(10, pb.AoiProp)
        self.assertEqual(message.guid, self.guid if peer else client.entity.guid)
        if peer:
            self.assertEqual(self.view.consume(10, message)['event'], 'peer_update')
        changed = set()
        for item in message.props:
            (key, value), = read_area_fields([item]).items()
            if item.path:
                self.assertEqual([part.svalue for part in item.path], [b'equip_views'])
                self.assertEqual((key, item.oper), ('hide_weapon', 6))
                document[PUBLIC][key] = value
                key = PUBLIC
            else:
                document[key] = value
            self.assertNotIn(key, changed)
            changed.add(key)
        self.assertEqual(changed, roots)

    async def command(self, line, operation=None):
        return await self.admin.execute(line, guid=self.guid, operation=operation)

    async def change(self, line, *roots, operation=None):
        receipt = await self.command(line, operation)
        await self.update(self.owner, self.owner.properties, set(roots))
        if PUBLIC in roots:
            await self.update(self.observer, self.visible, {PUBLIC}, peer=True)
            self.assertEqual(self.visible[PUBLIC], self.owner.properties[PUBLIC])
        else:
            await self.observer.time_sync()
        return receipt

    async def test_private_stacks_public_changes_and_restart(self):
        key = 'wardrobe-test-grant'
        label = '@wardrobe grant 91001 7'
        async with self.pair():
            await self.change('@add 1 1', BAG)
            receipt = await self.change(label, BAG, PRIVATE, operation=key)
            bag = self.owner.properties[BAG]
            self.assertEqual(sorted((r['index'], r['No'], r['wrap_count']) for r in bag.values()),
                             [(1, 1, 1), (2, 91001, 5), (3, 91001, 2)])
            self.assertEqual(await self.command(label, key), receipt)
            await self.change('@wardrobe unlock 92001', BAG, PRIVATE)
            tickets = [r for r in self.owner.properties[BAG].values() if r['No'] == 91001]
            self.assertEqual(sum(r['wrap_count'] for r in tickets), 6)
            before = await self.command('@dump')
            preview = await self.command('@preview wear 92001')
            self.assertEqual(preview, {PUBLIC: {'hide_weapon': False, 'dress_views': {
                92001: {'index': 1, 'dyeing_color': []}}}})
            self.assertEqual(await self.command('@dump'), before)
            await self.change('@wardrobe wear 92001', PUBLIC)
            self.assertEqual(self.visible[PUBLIC], preview[PUBLIC])
            await self.change('@wardrobe dye 92001 1', PUBLIC, PRIVATE)
            await self.change('@wardrobe weapon 1', PUBLIC)
            worn = deepcopy(self.visible[PUBLIC])
            self.assertEqual(worn['dress_views'][92001]['dyeing_color'], [31, 113, 119])
            self.assertEqual(worn['hide_weapon'], 1)
            await self.change('@wardrobe off 92001', PUBLIC)
            self.assertEqual(self.visible[PUBLIC], {'hide_weapon': 1})
            await self.change('@wardrobe wear 92001', PUBLIC)
            self.assertEqual(self.visible[PUBLIC], worn)
            saved = {k: deepcopy(self.owner.properties[k]) for k in (BAG, PRIVATE, PUBLIC)}
            status = await self.command('@dump')

        async with self.pair():
            self.assertEqual({k: self.owner.properties[k] for k in saved}, saved)
            self.assertEqual(self.visible[PUBLIC], worn)
            self.assertEqual(await self.command(label, key), receipt)
            self.assertEqual(await self.command('@dump'), status)
            await self.change('@wardrobe reset', PUBLIC)
            self.assertEqual(self.visible[PUBLIC], {'hide_weapon': 0})
            await self.change('@add 1 1', BAG)
            self.assertEqual(self.owner.properties[BAG][1]['wrap_count'], 2)
            await self.change('@wardrobe wear 92001', PUBLIC)
            self.assertEqual(self.visible[PUBLIC]['dress_views'], worn['dress_views'])

    async def test_rejections_leave_revision_and_appearance_unchanged(self):
        async with self.pair():
            disabled = Console(self.server.world)
            with self.assertRaises(ValueError):
                await disabled.execute('@wardrobe grant 91003 1', guid=self.guid)
            await self.change('@wardrobe grant 91003 1', BAG, PRIVATE)
            await self.change('@wardrobe unlock 92003', BAG, PRIVATE)
            await self.change('@wardrobe wear 92003', PUBLIC)
            before = await self.command('@dump')
            for line in ('@wardrobe unlock 92003', '@wardrobe wear 92001', '@preview wear 92001',
                         '@wardrobe dye 92003 1', '@wardrobe grant 91001 76', '@preview grant 1 1'):
                with self.subTest(line=line):
                    with self.assertRaises(ValueError):
                        await self.command(line)
                    self.assertEqual(await self.command('@dump'), before)
            for ticket, style in ((91002, 92002), (91004, 92004)):
                await self.change(f'@wardrobe grant {ticket} 1', BAG, PRIVATE)
                await self.change(f'@wardrobe unlock {style}', BAG, PRIVATE)
                await self.change(f'@wardrobe wear {style}', PUBLIC)
                self.assertEqual(set(self.visible[PUBLIC]['dress_views']), {92003, style})

    async def test_simultaneous_grants_deduplicate_per_character(self):
        async with self.pair():
            key = 'same-key-for-two-characters'
            ticket = '@wardrobe grant 91001 3'
            first, again, other = await asyncio.gather(
                self.command(ticket, key), self.command(ticket, key),
                self.admin.execute('@wardrobe grant 91002 1', guid=self.observer.entity.guid,
                                   operation=key))
            self.assertEqual(first, again)
            self.assertEqual((first['revision'], other['revision']), (1, 1))
            for client, number, count in ((self.owner, 91001, 3), (self.observer, 91002, 1)):
                await self.update(client, client.properties, {PRIVATE, BAG})
                entry, = client.properties[BAG].values()
                self.assertEqual(entry, dict(No=number, index=1, wrap_count=count))
                self.assertEqual(client.properties[PRIVATE]['unlocked'], {})
