"""TW equipment growth requests, client projections and temporary SQLite saves."""
from copy import deepcopy
from dataclasses import replace
import json
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.chamber import BOOK
from hjyy.services.diamonds import BAG as GEM_BAG
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.equipment import BAG, WORN
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class Upgrade(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def update(self, client):
        while True:
            kind, packet = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                self.assertEqual(packet.guid, client.entity.guid)
                return apply_area_updates(client.properties, packet.props)
            self.assertEqual(packet.method.index, 1921597561)

    async def reply(self, client, name):
        want = self.server.rpc_catalog.get(name).index
        while True:
            msg = await client.expect(11, pb.AreaMessage)
            if msg.method.index == 1921597561 and want != 1921597561:
                continue
            self.assertEqual((msg.guid, msg.method.index), (client.entity.guid, want))
            return read_prop(msg.param)

    async def prepare(self, client, *, level=39, gold=10000):
        player = await self.enter(client)
        self.admin.test_balances = True
        for cmd in (f'@exp {self.world.tw.level_start(level)}', f'@fixture gold {gold}', '@equip 101172'):
            with patch('hjyy.services.equipment.randint', side_effect=lambda low, high: low):
                await self.admin.execute(cmd, guid=player.actor.guid)
            await self.update(client)
        key, = client.properties[BAG].keys() - {'count', 'capacity'}
        await client.call(597168112, key.encode())
        await self.update(client)
        self.assertEqual(await self.reply(client, 'rpc_stuff_operation_back'), [3, 0, {}])
        return player, key

    async def test_single_multi_live_panel_ownership_and_rejoin(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            owner, key = await self.prepare(a)
            await self.enter(b, 2)
            await self.appears(a, b)
            peer = await self.appears(b, a)
            self.assertNotIn(WORN, peer)
            self.assertNotIn('XIUWEI', peer['attr'])
            iid = key.encode()
            for no in (302001, 302002, 302003):
                await self.admin.execute(f'@add {no} 1', guid=owner.actor.guid)
                await self.update(a)
            await a.call(1833539714, [b'XIUWEI', b'P_ATK_MAX'])
            before, = await self.reply(a, 'rpc_get_attr_back')
            self.assertEqual(before['XIUWEI'], 3010)
            await b.call(1390837227, iid, 302001, 1)
            self.assertEqual(await self.reply(b, 'rpc_enhance_equip_back'), [112027, 112011, 0])
            old_revision = owner.actor.properties.revision
            await a.call(822292310, iid, [[302001, 1], [302002, 2]], 1)
            self.assertEqual(await self.reply(a, 'rpc_enhance_equip_multi_back'), [112027, 112012, 0])
            self.assertEqual(owner.actor.properties.revision, old_revision)
            await a.call(1390837227, iid, 302001, 1)
            change = await self.update(a)
            self.assertEqual(change[WORN][key]['enhance_level'], 1)
            self.assertEqual(change['base']['gold'], 9600)
            self.assertEqual(change['attr']['XIUWEI'], 3011)
            panel, = await self.reply(a, 'rpc_get_attr_back')
            self.assertEqual(panel['XIUWEI'], 3011)
            self.assertGreater(panel['P_ATK_MAX'], before['P_ATK_MAX'])
            self.assertEqual(await self.reply(a, 'rpc_xiuwei_increase'),
                             [dict(old_xiuwei=3010, new_xiuwei=3011)])
            self.assertEqual(await self.reply(a, 'rpc_enhance_equip_back'), [112026, 0, 0])
            await a.call(822292310, iid, [[302002, 1], [302003, 1]], 1)
            change = await self.update(a)
            item = change[WORN][key]
            self.assertEqual((item['power'], item['enhance_level']), (80, 3))
            self.assertEqual((change['base']['gold'], change[NORMAL_BAG]['count']), (6800, 0))
            panel, = await self.reply(a, 'rpc_get_attr_back')
            peak = panel['XIUWEI']
            if peak > 3011:
                await self.reply(a, 'rpc_xiuwei_increase')
            self.assertEqual(await self.reply(a, 'rpc_enhance_equip_multi_back'), [112026, 0, 0])
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties[WORN][key], item)
            self.assertEqual(a.properties['base']['gold'], 6800)
            self.assertEqual(a.properties['attr']['XIUWEI'], peak)
            await a.call(1600172577, iid)
            change = await self.update(a)
            self.assertEqual(change[BAG][key]['power'], 80)
            self.assertLess(change['attr']['XIUWEI'], peak)
            self.assertEqual(a.properties['base']['max_xiuwei'], peak)
            self.assertEqual(await self.reply(a, 'rpc_equip_take_off'), [0])

    async def test_refinement_saved_preview_confirm_and_cancel(self):
        await self.start()
        async with self.client() as a:
            owner, key = await self.prepare(a)
            iid = key.encode()
            for no, count in ((304001, 6), (305001, 1)):
                await self.admin.execute(f'@add {no} {count}', guid=owner.actor.guid)
                await self.update(a)
            with patch('hjyy.services.equip_refine.random', side_effect=[0., .05, .99]):
                await a.call(558575087, iid, 1, -1, [], 0)
                change = await self.update(a)
            self.assertEqual(change[WORN][key]['refine_info_new'], {1: [2, 3]})
            self.assertEqual(change['base']['gold'], 5000)
            self.assertEqual(a.properties['attr']['XIUWEI'], 3010)
            self.assertEqual(await self.reply(a, 'rpc_refine_equip_back'), [112026, 0])
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties[WORN][key]['refine_info_new'], {1: [2, 3]})
            await a.call(1457768726, iid, 1, 0)
            change = await self.update(a)
            self.assertEqual(change[WORN][key]['refine_info'], {1: [2, 3]})
            self.assertEqual(change[WORN][key]['refine_info_new'], {})
            self.assertEqual(change['attr']['XIUWEI'], 3011)
            self.assertEqual(await self.reply(a, 'rpc_confirm_refine_back'), [112026, 0])
            await a.call(1457768726, iid, 1, 0)
            self.assertEqual(await self.reply(a, 'rpc_confirm_refine_back'), [112027, 3])
            await a.call(558575087, iid, 1, 305001, [1], 0)
            change = await self.update(a)
            self.assertEqual(change['base']['gold'], 0)
            self.assertEqual(change[NORMAL_BAG]['count'], 0)
            self.assertEqual(change[WORN][key]['refine_info_new'][1], [2, 3])
            self.assertEqual(await self.reply(a, 'rpc_refine_equip_back'), [112026, 0])
            await a.call(1457768726, iid, 0, 0)
            change = await self.update(a)
            self.assertEqual(change[WORN][key]['refine_info_new'], {})
            self.assertEqual(change[WORN][key]['refine_info'], {1: [2, 3]})
            self.assertEqual(await self.reply(a, 'rpc_confirm_refine_back'), [112026, 0])
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties[WORN][key]['refine_info'], {1: [2, 3]})
            self.assertEqual(a.properties[WORN][key]['limit_refine_count'], 2)
            self.assertEqual(a.properties['base']['max_xiuwei'], 3011)
            self.assertEqual(a.properties['attr']['XIUWEI'], 3011)

    async def test_diamond_socket_replace_remove_and_reload(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            owner, key = await self.prepare(a)
            await self.enter(b, 2)
            await self.appears(a, b)
            self.assertNotIn(GEM_BAG, await self.appears(b, a))
            iid = key.encode()
            for no in (303002, 303020):
                await self.admin.execute(f'@add {no} 1', guid=owner.actor.guid)
                await self.update(a)
            await b.call(1485920397, iid, 1, 303002)
            self.assertEqual(await self.reply(b, 'rpc_take_on_diamond_back'), [112027, 112011, 0, b'', 0])
            await a.call(1833539714, [b'XIUWEI', b'STR'])
            await self.reply(a, 'rpc_get_attr_back')
            for no, strength, score in ((303002, 49, 3012), (303020, 54, 3014)):
                await a.call(1485920397, iid, 1, no)
                change = await self.update(a)
                self.assertEqual(change[WORN][key]['diamond_info'], {1: no})
                self.assertEqual(change[GEM_BAG]['count'], 1)
                self.assertEqual(change['attr']['XIUWEI'], score)
                panel, = await self.reply(a, 'rpc_get_attr_back')
                self.assertEqual(panel, dict(XIUWEI=score, STR=strength))
                await self.reply(a, 'rpc_xiuwei_increase')
                self.assertEqual(await self.reply(a, 'rpc_take_on_diamond_back'), [112026, 112026, 1, iid, no])
            await a.call(1485920397, iid, 1, 303020)
            self.assertEqual(await self.reply(a, 'rpc_take_on_diamond_back'), [112027, 112022, 1, iid, 303020])
            await self.admin.execute('@add 303020 1', guid=owner.actor.guid)
            await self.update(a)
            spare = deepcopy(a.properties[GEM_BAG])
            await a.call(1485920397, iid, 1, 303020)
            self.assertEqual(await self.reply(a, 'rpc_take_on_diamond_back'), [112026, 112026, 1, iid, 303020])
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties[GEM_BAG], spare)
            self.assertEqual(a.properties[WORN][key]['diamond_info'], {1: 303020})
            self.assertEqual(a.properties['attr']['XIUWEI'], 3014)
            await a.call(720333513, iid, 1)
            change = await self.update(a)
            self.assertNotIn('diamond_info', change[WORN][key])
            self.assertEqual(change['attr']['XIUWEI'], 3010)
            self.assertEqual(a.properties['base']['max_xiuwei'], 3014)
            self.assertEqual(change[GEM_BAG]['count'], 2)
            self.assertEqual(await self.reply(a, 'rpc_take_off_diamond_back'), [112026, 112026, 1, iid, 303020])

    async def test_quick_compound_rounding_and_rejection_diagnostics(self):
        await self.start()
        async with self.client() as a:
            owner, _ = await self.prepare(a, level=89, gold=100000)
            for no, count in ((303002, 1), (303020, 2), (303074, 1)):
                await self.admin.execute(f'@add {no} {count}', guid=owner.actor.guid)
                await self.update(a)
            rev = owner.actor.properties.revision
            await a.call(1243092938, 303092, 1, {303074: 1}, {303038: 4})
            self.assertEqual(await self.reply(a, 'rpc_quick_sym_diamond_back'), [112027, 112018, {}])
            await a.call(1816558308, 303092, 1, 303074)
            self.assertEqual(await self.reply(a, 'rpc_sym_diamond_back'), [112027, 112018, {}])
            await a.call(1243092938, 303038, 1, {b'private-bad-key': 1}, {})
            self.assertEqual(await self.reply(a, 'rpc_quick_sym_diamond_back'), [112027, 112021, {}])
            self.assertEqual(owner.actor.properties.revision, rev)
            await a.call(1243092938, 303038, 1, {303002: 1, 303020: 2}, {})
            change = await self.update(a)
            self.assertEqual(change[GEM_BAG]['count'], 2)
            self.assertEqual(a.properties['base']['gold'], 100000)
            self.assertEqual(await self.reply(a, 'rpc_quick_sym_diamond_back'),
                             [112026, 112026, {'des_No': 303038, 'des_count': 1}])
            log = (self.root / 'logs/protocol.jsonl').read_text()
            self.assertNotIn('private-bad-key', log)
            fields = ('rpc_name', 'level', 'No', 'count', 'source', 'purchases', 'err')
            self.assertEqual([tuple(entry[k] for k in fields) for entry in map(json.loads, log.splitlines())
                              if entry.get('event') == 'diamond_combine_rejected'], [
                ('rpc_quick_sym_diamond', 89, 303092, 1, {'303074': 1}, {'303038': 4}, 112018),
                ('rpc_sym_diamond', 89, 303092, 1, 303074, {}, 112018),
                ('rpc_quick_sym_diamond', 89, 303038, 1, None, {}, 112021),
            ])

    async def test_compound_inventory_and_auto_purchase_atomic_rejoin(self):
        await self.start()
        async with self.client() as a:
            owner, key = await self.prepare(a, level=50, gold=100000)
            await self.admin.execute('@add 303002 3', guid=owner.actor.guid)
            await self.update(a)
            original = a.properties['attr']['XIUWEI']
            await a.call(1816558308, 303020, 1, 303002)
            change = await self.update(a)
            self.assertEqual(change[GEM_BAG]['count'], 2)
            self.assertEqual(await self.reply(a, 'rpc_sym_diamond_back'),
                             [112026, 112026, {'des_No': 303020, 'des_count': 1}])
            rev = owner.actor.properties.revision
            await a.call(1243092938, 303038, 1, {303002: 1}, {303002: 3})
            self.assertEqual(await self.reply(a, 'rpc_quick_sym_diamond_back'), [112027, 3, {}])
            await a.call(1243092938, 303056, 1, {303002: 1, 303020: 1}, {303002: 5})
            self.assertEqual(await self.reply(a, 'rpc_quick_sym_diamond_back'), [112027, 22, {}])
            self.assertEqual(owner.actor.properties.revision, rev)
            await a.call(1243092938, 303038, 1, {303002: 1, 303020: 1}, {303002: 1})
            change = await self.update(a)
            self.assertEqual(change[GEM_BAG]['count'], 1)
            self.assertEqual(change['base']['gold'], 40000)
            self.assertEqual(change[BOOK]['303002']['buy_count_day'], 1)
            self.assertEqual(a.properties['attr']['XIUWEI'], original)
            self.assertEqual(await self.reply(a, 'rpc_quick_sym_diamond_back'),
                             [112026, 112026, {'des_No': 303038, 'des_count': 1}])
            await a.call(1485920397, key.encode(), 1, 303038)
            change = await self.update(a)
            self.assertEqual(change[GEM_BAG]['count'], 0)
            self.assertGreater(change['attr']['XIUWEI'], original)
            await self.reply(a, 'rpc_take_on_diamond_back')
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties[GEM_BAG]['count'], 0)
            self.assertEqual(a.properties[WORN][key]['diamond_info'], {1: 303038})
            self.assertEqual(a.properties[BOOK]['303002']['buy_count_day'], 1)
            self.assertEqual(a.properties['base']['gold'], 40000)
