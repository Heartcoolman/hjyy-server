from copy import deepcopy
from dataclasses import replace
from datetime import datetime
import unittest

from generated import common_pb2 as pb
from hjyy.services import shop
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class Limits(unittest.TestCase):
    def test_daily_and_full_bag(self):
        tw = TwData.load()
        bag = NormalItems.load(tw)
        goods = tw.get('npcshop_items', 1565)
        now = int(datetime(2026, 12, 22, *tw.get('refresh_config', 1)['default_refresh_time'],
                           tzinfo=shop.TW).timestamp())
        state = {'base': dict(level=1, gold=goods['price'] * (goods['limit_max'] + 1))}
        bag.initialize(state)
        self.assertEqual(shop.buy(state, bag, 1565, goods['limit_max'], now - 1), shop.OK)
        self.assertEqual(shop.buy(state, bag, 1565, 1, now - 1), shop.LIMIT)
        shop.refresh_shop(state, tw, now)
        self.assertEqual(state[shop.SHOP], {})
        self.assertEqual(shop.buy(state, bag, 1565, 1, now), shop.OK)
        self.assertEqual(state['base']['gold'], 0)
        state = {'base': dict(level=1, gold=goods['price'])}
        bag.initialize(state)
        bag.grant(state, 301401, bag.slots * tw.get('stuff_items', 301401)['wraplimit'])
        before = deepcopy(state)
        self.assertEqual(shop.buy(state, bag, 1565, 1, now), shop.FULL)
        self.assertEqual(state, before)


class Trade(WorldCase):
    async def test_purchase_recycle_and_rejoin(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        self.admin.test_balances = True
        price = self.world.tw.get('npcshop_items', 644)['price']
        buy, sell = [self.server.rpc_catalog.get(k).index for k in ('npcshop_buy', 'rpc_sell_stuff')]

        async def reply(c, name, *args):
            want = self.server.rpc_catalog.get(name).index
            while True:
                msg = await c.expect(11, pb.AreaMessage)
                if msg.method.index == 1921597561 and want != 1921597561:
                    continue
                self.assertEqual(msg.method.index, want)
                self.assertEqual(read_prop(msg.param), list(args))
                return

        async with self.client() as a, self.client() as b:
            owner, _ = await self.pair(a, b)
            await a.call(buy, 644, 1)
            await reply(a, 'rpc_npcshop', b'buy', shop.LACK, dict(errcode=shop.LACK))
            await self.admin.execute(f'@fixture gold {price}', guid=owner.actor.guid)
            await a.expect(10, pb.AoiProp)
            await a.call(buy, 644, 1)
            update = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
            self.assertEqual(update[shop.SHOP], {644: dict(ID=644, count=1)})
            self.assertEqual(update['base']['gold'], 0)
            (_, book), = item_entries(update[NORMAL_BAG])
            await reply(a, 'rpc_npcshop', b'buy', 0, dict(errcode=0))
            await b.call(sell, book['ID'], 1)
            await reply(b, 'rpc_stuff_operation_back', 5, shop.BAD_ID, {})
            await a.call(sell, book['ID'], 1)
            update = apply_area_updates(a.properties, (await a.expect(10, pb.AoiProp)).props)
            self.assertEqual((update['base']['gold'], update[NORMAL_BAG]['count']), (1, 0))
            await reply(a, 'rpc_stuff_operation_back', 5, 0, {})
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['base']['gold'], 1)
            await a.call(buy, 644, 1)
            await reply(a, 'rpc_npcshop', b'buy', shop.LIMIT, dict(errcode=shop.LIMIT))
