"""Use documented TW numbers and the mobile developer profile, independent of clothing fixtures."""
from dataclasses import replace
import json
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from hjyy.services.tables import TableError
from hjyy.services.task_items import BAG
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from scripts.import_tw_tables import build
from tests.simulator.protocol import read_area_fields
from .test_android_local import android_identity
from .world_case import WorldCase


class CatalogItems(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True, chat_tariff=True)

    async def mobile(self, c):
        await c.connect()
        await c.check_version()
        rows = await c.authenticate_identity(android_identity(self.config.users[0]))
        await c.enter(rows[0]['id'] if rows else await c.create('背包核对'))
        owner = self.world.players[c.entity.guid]
        self.assertFalse(owner.session.is_simulator)
        return owner

    async def test_task_item_delta_is_private_and_reloads_under_the_same_key(self):
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                owner = await self.mobile(a)
                await self.enter(b, 2)
                await self.appears(a, b)
                self.assertNotIn(BAG, await self.appears(b, a))
                self.assertNotIn(BAG, a.properties)
                guid = owner.actor.guid
                receipt = await self.admin.execute('@add 700203 1', guid=guid, operation='item1')
                fields = read_area_fields((await a.expect(10, pb.AoiProp)).props)
                self.assertEqual(set(fields), {BAG})
                (key, item), = fields[BAG].items()
                self.assertRegex(key, r'^[0-9a-f]{24}$')
                self.assertEqual(item, dict(No=700203, wrap_count=1, index=1, remain_use_times=0))
                self.assertNotIn(BAG, owner.actor.properties.snapshot(View.OBSERVER))
                await b.time_sync()
                same = await self.admin.execute('@add 700203 1', guid=guid, operation='item1')
                self.assertEqual(receipt, same)
                with self.assertRaises(FieldError):
                    await self.admin.execute('@add 700203 1', guid=guid)
                self.assertEqual((await self.admin.execute('@dump', guid=guid))['revision'],
                                 receipt['revision'])
                await b.time_sync()
            await self.wait_empty()
        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as a, self.client() as b:
                await self.mobile(a)
                self.assertEqual(a.properties[BAG], fields[BAG])
                self.assertEqual(a.properties['normal_stuffs_data'], {})
                await self.enter(b, 2)
                self.assertNotIn(BAG, b.properties)
                self.assertNotIn(BAG, await self.appears(b, a))
                await self.appears(a, b)
            await self.wait_empty()

    async def test_chat_grant_rejects_other_tables_and_feedback_is_local(self):
        await self.start()
        control = Console(self.world, chat_controls=True)
        async with self.client() as a, self.client() as b:
            x, _ = await self.pair(a, b)
            await control.execute('@gm 1', guid=x.actor.guid)
            for bad in ('1 1', '91001 1', '369001 1', '700203 2', '700203 0'):
                await a.call('chat_send_message', dict(c='space', msg='@add ' + bad))
                self.assertEqual((await self.chat(a))['msg'], '本機指令未執行'.encode())
            self.assertNotIn(BAG, x.actor.properties.snapshot(View.OWNER))
            await a.call('chat_send_message', dict(c='space', msg='@add 700203 1'))
            received = {}
            for _ in range(2):
                method, pkt = await a.receive({10: pb.AoiProp, 11: pb.AreaMessage})
                received[method] = pkt
            self.assertEqual(set(received), {10, 11})
            self.assertEqual(set(read_area_fields(received[10].props)), {BAG})
            self.assertNotIn(BAG, x.actor.properties.snapshot(View.OBSERVER))
            await b.time_sync()
        await self.wait_empty()

    async def test_invalid_table_switch_is_atomic_and_old_tariff_remains(self):
        path = self.root / 'chat_channel_params.py'
        target = self.root / 'index.json'
        def write(price):
            path.write_text("table = {3: {'cd_fenduan': (60,), 'lv_fenduan': (10,), "
                            "'tongbi_fenduan': (" + str(price) + ",)}}")
            index, report = build([path])
            self.assertFalse(report['errors'])
            target.write_text(json.dumps(index))
        write(1800)
        self.config = replace(self.config, table_index=target)
        await self.start()
        tw = self.world.tw
        self.assertEqual(self.world.chat_tariff.price(3), 1800)
        result = await self.admin.execute('@lookup chat_channel_params 3')
        self.assertEqual(result['source'], 'chat_channel_params.py')
        self.assertEqual(result['numbers']['tongbi_fenduan'], (1800,))
        with self.assertRaises(TableError):
            await self.admin.execute('@lookup chat_channel_params 4')
        for amount in (0, -1):
            write(amount)
            with self.assertRaises(TableError):
                await self.admin.execute('@reload tables')
            self.assertIs(self.world.tw, tw)
        write(2200)
        async with self.client() as a:
            await self.enter(a)
            with self.assertRaises(TableError):
                await self.admin.execute('@reload tables')
            self.assertIs(self.world.tw, tw)
        await self.wait_empty()
        await self.admin.execute('@reload tables')
        self.assertEqual(self.world.chat_tariff.price(3), 2200)

    async def test_disabled_catalog_does_not_import_task_samples_as_training_items(self):
        self.config = replace(self.config, catalog_items=False)
        with patch('hjyy.services.runtime.Wardrobe.load', side_effect=AssertionError):
            await self.start()
            async with self.client() as a:
                await self.mobile(a)
                with self.assertRaises(ValueError):
                    await self.admin.execute('@add 700203 1')
                self.assertNotIn(BAG, a.properties)
            await self.wait_empty()
