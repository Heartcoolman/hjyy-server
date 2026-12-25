"""TW 63.1.1.79 P6, temporary SQLite and two loopback clients. server-only draft."""
import asyncio
from dataclasses import replace
import json
import time
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import trade
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.storage import trade as store
from hjyy.sync import mall, welfare, zongmen_draw
from hjyy.sync.gifts import BANK, MALL
from hjyy.sync.live import P6_ROOTS
from hjyy.sync.schema import View
from hjyy.sync.store import _dump, _unpack
from tests.simulator.protocol import apply_area_updates, read_prop
from .world_case import WorldCase


class WaveP6(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def call(self, client, name, *args):
        """Use the name-derived index even for SaleServiceBase dynamic calls."""
        await client.call(calculate_rpc_index(name), *args)
        await client.call('time_sync', time.time())
        replies = {}
        async with asyncio.timeout(5):
            while True:
                kind, msg = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
                self.assertEqual(msg.guid, client.entity.guid)
                if kind == 10:
                    apply_area_updates(client.properties, msg.props)
                elif msg.method.md5 == b'client_sync':
                    return replies
                else:
                    replies[msg.method.md5.decode()] = read_prop(msg.param)

    async def test_pre_p6_checkpoint_first_login_and_restart(self):
        # Model the previous gift-only roots in this test's isolated checkpoint.
        def legacy(db, entity, until):
            with db:
                row = db.execute('SELECT document FROM sync_state WHERE entity=?', (entity,)).fetchone()
                data = _unpack(json.loads(row[0]))
                for key in P6_ROOTS:
                    data.pop(key, None)
                data['base'].pop('welfare_reward', None)
                data[MALL] = {'ts_gift_fetch': {1: until}}
                data[BANK] = dict(principal=1000000, interest=7, principal_jy=2000000,
                                  interest_jy=8, open_jieyuan_fund=True)
                db.execute('UPDATE sync_state SET document=? WHERE entity=?', (_dump(data), entity))
                store.queue_parcel(db, 'prior-refund', entity, {'money': {trade.TYPE_SILVER: 100}})

        async with Server(self.config) as server:
            self.attach(server)
            async with self.client() as client:
                player = await self.enter(client)
                entity = player.actor.properties.entity_id

                def setup(data):
                    data['base'].update(silver=1000, diamond=1000)
                    self.world.normal_items.grant(data, 3171046, 1)  # rewards[114108]
                    return b'old-character'

                await self.world.change(player.actor.guid, 'old-character', setup)
            await self.wait_empty()
            until = int(time.time()) + self.world.tw.get('mall_items_gift', 1)['free_cooldown']
            await server.db.chat(legacy, entity, until)

        for attempt in range(2):
            async with Server(self.config) as server:
                self.attach(server)
                async with self.client() as client:
                    player = await self.enter(client)
                    fields = client.properties
                    self.assertEqual(fields[MALL]['ts_gift_fetch'], {1: until})
                    self.assertTrue(mall.LOCAL_FIELDS.isdisjoint(fields[MALL]))
                    self.assertNotIn('drawwith_lock', fields[BANK])
                    self.assertNotIn(welfare.TREASURY, fields)
                    self.assertNotIn('limit_reward_got', fields[zongmen_draw.DRAW])
                    self.assertEqual(fields[zongmen_draw.BAG]['count'], 1)
                    self.assertFalse(any(i['No'] == 3171046 for _, i in item_entries(fields[NORMAL_BAG])))
                    self.assertEqual(fields[BANK]['principal_jy'], 2000000)
                    self.assertEqual(fields[BANK]['interest_jy'], 8)
                    reply = await self.call(client, 'silver_bank_refresh')
                    self.assertEqual(reply['rpc_silver_bank'], [b'refresh', 0, {}])
                    self.assertEqual(fields[BANK]['interest'], 7)
                    if not attempt:
                        self.assertEqual((await self.call(client, 'silver_bank_deposit', 100))
                                         ['rpc_silver_bank'][1], 0)
                    self.assertEqual(fields[BANK]['principal'], 1000100)
                    async with asyncio.timeout(5):
                        while await server.db.chat(store.parcels, entity):
                            await asyncio.sleep(.01)
                    self.assertEqual(player.actor.properties.snapshot(View.STORE)['base']['silver'], 1000)
                await self.wait_empty()

    async def test_stall_sale_and_mall_updates_are_private(self):
        await self.start()
        # SaleServiceBase.sell/buy, peddler_items[205047], mall_items_normal[3].
        row = self.world.tw.get('peddler_items', 205047)
        price = row['price']
        # Establish public levels before either avatar enters the other's view.
        for n in (1, 2):
            async with self.client() as client:
                player = await self.enter(client, n)

                def prepare(data):
                    level = self.world.tw.get('peddler_setting', 1)['level_condition']
                    data['base'].update(level=level, exp=self.world.tw.level_start(level),
                                        gold=1000000, silver=price, diamond=1000)
                    if n == 1:
                        self.world.normal_items.grant(data, 205047, 1)
                    return b'fixture'
                await self.world.change(player.actor.guid, 'funds', prepare)
            await self.wait_empty()
        async with self.client() as seller, self.client() as buyer:
            await self.enter(seller)
            await self.enter(buyer, 2)
            peer = await self.appears(buyer, seller)
            self.assertTrue(set(P6_ROOTS).union((MALL, BANK, NORMAL_BAG)).isdisjoint(peer))
            self.assertTrue({'welfare_reward', 'black_coin', 'silver', 'diamond'}.isdisjoint(peer['base']))
            await self.appears(seller, buyer)
            reply = await self.call(seller, 'mall_buy', 0, 3, 1)
            self.assertEqual(reply['rpc_mall'][:2], [b'buy', 0])
            self.assertEqual(seller.properties[MALL]['buy_count_normal'], {3: 1})
            key = next(k for k, item in item_entries(seller.properties[NORMAL_BAG]) if item['No'] == 205047)
            now = int(time.time())
            with patch.object(trade, 'clock', return_value=now):
                reply = await self.call(seller, 'peddler_sell', key, 1, price)
            event, code, listing = reply['rpc_peddler']
            self.assertEqual((event, code), (b'sell', 0))
            sid = listing['ID']
            self.assertEqual(seller.properties['peddler_data'][sid.decode()]['wc'], 1)
            await buyer.time_sync()  # no private seller deltas queued ahead of the echo
            with patch.object(trade, 'clock', return_value=now + row['delay_time'] + 1):
                reply = await self.call(buyer, 'peddler_buy', seller.entity.id, sid, 1, price, 205047)
            self.assertEqual(reply['rpc_peddler'][:2], [b'real_buy', 0])
            self.assertEqual(buyer.properties['base']['silver'], 0)
            self.assertEqual(buyer.properties['peddler_data']['buy_history'][0]['wc'], 1)
            reply = await self.call(seller, 'peddler_draw_money', sid)
            income = price - price * self.world.tw.get('peddler_setting', 1)['rate'] // 1000
            self.assertEqual(reply['rpc_peddler'][2]['money'], income)
            self.assertEqual(seller.properties['base']['silver'], price + income)
            self.assertNotIn(sid.decode(), seller.properties['peddler_data'])
            await buyer.time_sync()
        await self.wait_empty()
        async with self.client() as client:
            await self.enter(client)
            self.assertEqual(client.properties['peddler_data']['sell_history'][0]['money'], income)
            self.assertEqual(client.properties[MALL]['buy_count_normal'], {3: 1})
            self.assertEqual(client.properties['base']['silver'], price + income)
