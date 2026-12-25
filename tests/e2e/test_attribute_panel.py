"""TW panel requests and private responses on disposable Yunmeng characters."""
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.console import Console
from hjyy.services.equipment import BAG, WORN
from hjyy.sync.schema import View
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase

ATTR, CORE = 1833539714, 1852643127
ATTR_BACK, CHARACTER_EVENT, INCREASE = 1962627273, 805559192, 74780259
FAST_USE = 1921597561


class AttributePanel(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def update(self, client):
        while True:
            kind, packet = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                self.assertEqual(packet.guid, client.entity.guid)
                return apply_area_updates(client.properties, packet.props)
            self.assertEqual(packet.method.index, FAST_USE)

    async def reply(self, client, index):
        while True:
            msg = await client.expect(11, pb.AreaMessage)
            if msg.method.index == FAST_USE and index != FAST_USE:
                continue
            self.assertEqual((msg.id, msg.guid, msg.method.index),
                             (client.entity.id, client.entity.guid, index))
            return read_prop(msg.param)

    async def refresh(self, client, old, new):
        values, = await self.reply(client, ATTR_BACK)
        self.assertEqual(values['XIUWEI'], new)
        self.assertEqual(client.properties['attr']['XIUWEI'], new)
        if new > old:
            self.assertEqual(await self.reply(client, INCREASE),
                             [dict(old_xiuwei=old, new_xiuwei=new)])
        return values

    async def test_open_panel_level_wear_remove_skill_and_relogin(self):
        await self.start()
        admin = Console(self.world, test_balances=True)
        async with self.client() as a, self.client() as b:
            with patch.dict(CHARACTER, school=3, body_type=0):
                player = await self.enter(a)
            await self.enter(b, 2)
            await self.appears(a, b)
            self.assertNotIn('XIUWEI', (await self.appears(b, a))['attr'])
            guid, props = player.actor.guid, player.actor.properties
            old = props.revision
            await a.call(ATTR, [b'XIUWEI'])
            score = a.properties['attr']['XIUWEI']
            self.assertEqual(await self.reply(a, ATTR_BACK), [dict(XIUWEI=score)])
            await a.call(CORE, [b'CHARACTER_ATK_ADD', b'CHARACTER_HP_MAX'])
            self.assertEqual(await self.reply(a, CHARACTER_EVENT),
                             [dict(event=17, error_code=0,
                                   data=dict(CHARACTER_ATK_ADD=0., CHARACTER_HP_MAX=0))])
            await a.call(ATTR, [b'STEADY_M_ATK_MAX', b'VARI_M_ATK_MAX'])
            values, = await self.reply(a, ATTR_BACK)
            self.assertEqual(values.keys(), {'STEADY_M_ATK_MAX', 'VARI_M_ATK_MAX'})
            self.assertEqual(old, props.revision)
            command = f'@exp {self.world.tw.level_start(20)}'
            award = await admin.execute(command, guid=guid, operation='panel_xp')
            await self.update(a)
            before = await self.refresh(a, score, 2858)
            self.assertEqual(a.properties['attr']['HP_MAX'], 2115)
            await b.expect(10, pb.AoiProp)
            self.assertEqual(read_prop((await b.expect(11, pb.AreaMessage)).param),
                             [a.entity.id, 39, [{'No': 44}]])
            self.assertEqual(award, await admin.execute(command, guid=guid, operation='panel_xp'))
            await a.time_sync()
            # The reviewed 031-equipped-b lamp rolled VQI 2, HIT 3, CRI 4, M_ATK 2–3.
            with patch('hjyy.services.equipment.randint', side_effect=(2, 3, 4, 2, 3)):
                await self.admin.execute('@equip 101301', guid=guid)
            bag = (await self.update(a))[BAG]
            key, = bag.keys() - {'capacity', 'count'}
            await a.call(597168112, bag[key]['ID'])
            self.assertIn(key, (await self.update(a))[WORN])
            worn = await self.refresh(a, 2858, 2861)
            self.assertGreater(worn['STEADY_M_ATK_MAX'], before['STEADY_M_ATK_MAX'])
            self.assertEqual(read_prop((await a.expect(11, pb.AreaMessage)).param), [3, 0, {}])
            await a.call(1600172577, key.encode())
            self.assertEqual((await self.update(a))[WORN], {})
            self.assertEqual(await self.refresh(a, 2861, 2858), before)
            self.assertEqual(read_prop((await a.expect(11, pb.AreaMessage)).param), [0])
            self.assertEqual(a.properties['base']['max_xiuwei'], 2861)
            await admin.execute('@fixture gold 150', guid=guid)
            await self.update(a)
            for previous, current in ((2858, 2860), (2860, 2862), (2862, 2864)):
                await a.call(357226453, 3201)
                await self.update(a)
                await self.refresh(a, previous, current)
                self.assertEqual(await self.reply(a, 103287318), [b'enhance', 0, {'ID': 3201}])
            self.assertEqual(props.snapshot_root('base', View.STORE)['max_xiuwei'], 2864)
            self.assertNotIn('max_xiuwei', props.snapshot_root('base', View.OBSERVER))
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            await a.call(ATTR, [b'XIUWEI'])
            self.assertEqual(await self.reply(a, ATTR_BACK), [dict(XIUWEI=2864)])
            self.assertEqual(a.properties['base']['max_xiuwei'], 2864)
            await a.time_sync()

    async def test_rejected_selectors_and_empty_bag_pages_do_not_write(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            props = player.actor.properties
            old = props.revision
            for bad in (b'XIUWEI', [b'base.max_xiuwei'], [b'XIUWEI', b'AA.HP'], [1], [[]]):
                await a.call(ATTR, bad)
            await a.call(CORE, [b'XIUWEI'])
            await a.time_sync()
            self.assertIsNone(player.view.attribute_panel)
            # BagMain._sub_types['task'] includes these eight initial categories.
            for kind in (341, 4, -1, 3102, 384, 3130, 375, 3118):
                await a.call(214552155, kind)
                reply = await a.expect(11, pb.AreaMessage)
                self.assertEqual(reply.method.md5, b'rpc_stuff_operation_back')
                self.assertEqual(read_prop(reply.param), [6, 0, {'stuff_type': kind}])
            await a.call(214552155, 0)
            self.assertEqual(read_prop((await a.expect(11, pb.AreaMessage)).param), [6, 105093, {}])
            self.assertEqual(props.revision, old)
            await b.time_sync()
