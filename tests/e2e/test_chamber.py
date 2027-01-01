from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.services.chamber import BOOK
from hjyy.services.diamonds import BAG as DIAMONDS
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class Chamber(WorldCase):
    async def reply(self, client, event, err=0):
        msg = await client.expect(11, pb.AreaMessage)
        self.assertEqual((msg.guid, msg.method.index), (client.entity.guid, 563970017))
        name, code, data = read_prop(msg.param)
        self.assertEqual((name, code), (event, err))
        return data

    async def props(self, client):
        msg = await client.expect(10, pb.AoiProp)
        return apply_area_updates(client.properties, msg.props)

    async def test_diamond_bag_owner_delta_and_reentry(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        self.admin.test_balances = True
        async with self.client() as a, self.client() as b:
            owner, _ = await self.pair(a, b)
            self.assertEqual(a.properties[DIAMONDS], dict(capacity=200, count=0))
            await self.admin.execute('@add 303002 1', guid=owner.actor.guid)
            update = await self.props(a)
            self.assertNotIn(NORMAL_BAG, update)
            (key, entry), = item_entries(update[DIAMONDS])
            self.assertEqual((entry['No'], entry['index'], entry['wc']), (303002, 0, 1))
            await self.admin.execute('@fixture gold 60000', guid=owner.actor.guid)
            await self.props(a)
            await a.call(115237396, 303002, 1, 60000)
            change = await self.props(a)
            self.assertEqual((change['base']['gold'], change[DIAMONDS][key]['wc']), (0, 2))
            self.assertEqual(await self.reply(a, b'buy'), dict(No=303002, count=1, already_buy=1))
            await b.call(723461240, 303002, 1, -1)
            self.assertEqual(await self.reply(b, b'sell', 112048), dict(No=303002))
            await b.time_sync()
            self.assertNotIn(DIAMONDS, owner.actor.properties.snapshot(View.OBSERVER))
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties[DIAMONDS][key]['wc'], 2)
            await a.call(723461240, 303002, 2, -1)
            change = await self.props(a)
            self.assertEqual((change[DIAMONDS]['count'], change['base']['gold']), (0, 96000))
            self.assertEqual(await self.reply(a, b'sell'), dict(No=303002, gold=96000))

    async def test_quotes_and_personal_trades(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        self.admin.test_balances = True
        async with self.client() as a, self.client() as b:
            owner, _ = await self.pair(a, b)
            self.assertEqual(a.properties[BOOK], {})
            await a.call(189211087, 315000)
            quote = dict(price=800, price_list=[800], rate=0)
            self.assertEqual(await self.reply(a, b'find_by_no'), dict(No=315000, server_level=1, **quote))
            await a.call(877681791, 10200)
            group = await self.reply(a, b'find_by_type')
            self.assertEqual((group['type_no'], group['server_level']), (10200, 1))
            self.assertEqual(group['items'][315000], quote)
            expected = self.world.tw.get('chamber_type_items', 10200)['items_no']
            self.assertEqual(set(group['items']), set(expected))
            await a.call(877681791, 10100)
            self.assertEqual(len((await self.reply(a, b'find_by_type'))['items']), 81)
            await a.call(115237396, 315000, 1, 800)
            self.assertEqual(await self.reply(a, b'buy', 22), dict(No=315000))
            await self.admin.execute('@fixture gold 2040', guid=owner.actor.guid)
            await self.props(a)
            await a.call(115237396, 315000, 1, 800)
            change = await self.props(a)
            self.assertEqual(change['base']['gold'], 1240)
            # ChamberItem inherits common/container/item.py:38. Its ID
            # mirrors the decimal key only in the owner's wire projection.
            self.assertEqual(change[BOOK]['315000'], dict(ID=b'315000', No=315000, buy_count_day=1))
            self.assertEqual(owner.actor.properties.snapshot_root(BOOK, View.STORE)['315000'],
                             dict(No=315000, buy_count_day=1))
            self.assertGreater(change[BOOK]['ts_refresh'], 0)
            self.assertEqual(await self.reply(a, b'buy'), dict(No=315000, count=1, already_buy=1))
            await a.call(1940148432, [dict(No=315000, count=1, price=800),
                                      dict(No=316001, count=1, price=440)])
            change = await self.props(a)
            self.assertEqual(change['base']['gold'], 0)
            self.assertEqual(change[BOOK]['315000']['buy_count_day'], 2)
            self.assertEqual(change[BOOK]['316001']['buy_count_day'], 1)
            self.assertEqual({v['No']: v['wc'] for _, v in item_entries(change[NORMAL_BAG])},
                             {315000: 2, 316001: 1})
            self.assertEqual(await self.reply(a, b'batch_buy'), {})
            await b.call(723461240, 315000, 1, 800)
            self.assertEqual(await self.reply(b, b'sell', 112048), dict(No=315000))
            await a.call(723461240, 315000, 1, 640)
            self.assertEqual(await self.reply(a, b'sell', 112047), dict(No=315000))
            await a.call(723461240, 315000, 2, 800)
            change = await self.props(a)
            self.assertEqual(change['base']['gold'], 1280)
            self.assertEqual(change[NORMAL_BAG]['count'], 1)
            self.assertEqual(await self.reply(a, b'sell'), dict(No=315000, gold=1280))
            await b.time_sync()
            self.assertEqual(b.properties[BOOK], {})
            self.assertNotIn(BOOK, owner.actor.properties.snapshot(View.OBSERVER))
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['base']['gold'], 1280)
            self.assertEqual(a.properties[BOOK]['315000'], dict(ID=b'315000', No=315000, buy_count_day=2))
            await a.call(115237396, 315000, 1, 800)
            self.assertEqual((await self.props(a))[BOOK]['315000']['buy_count_day'], 3)
            self.assertEqual(await self.reply(a, b'buy'), dict(No=315000, count=1, already_buy=3))
            await a.call(723461240, 316001, 1, 440)
            self.assertEqual((await self.props(a))['base']['gold'], 832)
            self.assertEqual(await self.reply(a, b'sell'), dict(No=316001, gold=352))
