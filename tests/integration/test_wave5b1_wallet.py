"""TW 63.1.1.79 server-only draft. Real loopback packets and temporary SQLite."""
import json

from hjyy.services import auction, mail, mall, p8_renwuzhi as persona
from hjyy.storage import trade as ledger
from hjyy.sync.mall import TYPE_TO_TABLE
from hjyy.sync.store import _unpack
from tests.integration.lv129_support import Loopback


class Wallet(Loopback):
    async def exchange(self, peer, target, amount, err=0):
        result = await self.rpc(peer, 'rpc_money_exchange', target, 0, amount,
                                back='rpc_money_exchange_back')
        payload = {} if err else dict(to_type=target, from_type=0, from_num=amount, to_num=amount)
        self.assertEqual(result, [err, payload])

    async def buy(self, peer, kind, no, err=0):
        result = await self.rpc(peer, 'mall_buy', kind, no, 1, back='rpc_mall')
        self.assertEqual(result, [b'buy', err, {} if err else dict(type_no=kind, No=no, count=1)])

    async def test_all_five_common_token_rows_and_auto_preference_survive_restart(self):
        peer, player = await self.new_peer(0)
        rows = {(kind, no): row for kind, table in TYPE_TO_TABLE.items()
                for no, row in self.tw.rows[table].items() if row['currency_no'] == 101}
        self.assertEqual(set(rows), {(0, 1), (2, 2), (5, 4), (5, 5), (5, 6)})
        total = sum(map(mall.unit_price, rows.values()))
        self.assertEqual(total, 545)
        await self.edit(player, lambda s: s['base'].update(diamond=total))
        self.assertEqual(peer.props['base']['auto_diamond_to_com_token'], 1)
        # Even when enabled, the TW client requests conversion separately.
        await self.buy(peer, 0, 1, mall.LACK_MONEY)
        self.assertEqual(self.base(player)['diamond'], total)
        await peer.call('rpc_set_auto_diamond_to_com_token', False)
        await peer.wait_for(lambda: peer.props['base']['auto_diamond_to_com_token'] == 0)
        await self.exchange(peer, 101, 1)
        # Re-dispatch the same decoded frame while another debit would still fit.
        await self.routes.by_name['rpc_money_exchange'].handler(player.session, 'rpc_money_exchange', (101, 0, 1))
        self.assertEqual(await self.read_event(peer, 'rpc_money_exchange_back'),
                         [0, dict(to_type=101, from_type=0, from_num=1, to_num=1)])
        self.assertEqual(peer.props['base']['com_token'], 1)
        self.assertEqual(peer.props['base']['diamond'], total - 1)
        await self.exchange(peer, 101, total - 1)
        await self.exchange(peer, 101, 1, 21)
        for (kind, no), row in sorted(rows.items(), key=lambda pair: mall.unit_price(pair[1])):
            await self.buy(peer, kind, no)
            if (kind, no) == (5, 4):
                await self.routes.by_name['mall_buy'].handler(player.session, 'mall_buy', (kind, no, 1))
                self.assertEqual(await self.read_event(peer, 'rpc_mall'),
                                 [b'buy', 0, dict(type_no=kind, No=no, count=1)])
            total -= mall.unit_price(row)
            self.assertEqual(peer.props['base']['com_token'], total)
            self.assertEqual(self.item_count(player, row['stuff_no']), 1)
        await self.buy(peer, 5, 4, mall.LACK_MONEY)
        self.assertEqual(total, 0)
        await self.restart()
        peer, player = await self.resume(0)
        base = peer.props['base']
        self.assertEqual((base['diamond'], base['com_token'], base['auto_diamond_to_com_token']), (0, 0, 0))
        for row in rows.values():
            self.assertEqual(self.item_count(player, row['stuff_no']), 1)

    async def test_two_cold_starts_then_exchange_claim_and_spend_exactly_once(self):
        peer, player = await self.new_peer(0)
        pid = player.session.char.id
        incense = self.tw.get('renwuzhi_draw_card', 1)['stuff'][0]
        price = self.tw.get('renwuzhi_goods_price', incense)['num']
        coupon = mall.lookup(self.tw, 13, 7)
        cost = mall.unit_price(coupon)

        def legacy(data):
            base = data['base']
            base.pop('com_token')
            base.update(diamond=cost, free_diamond=price, festival_coins={2000: cost, 1141: 1})

        await self.edit(player, legacy)
        for _ in range(2):
            await self.restart()
            peer, player = await self.resume(0)
            doc = await self.scalar('SELECT document FROM sync_state WHERE entity=?', pid)
            for base in (peer.props['base'], _unpack(json.loads(doc))['base']):
                self.assertEqual((base['diamond'], base['free_diamond'], base['com_token']), (cost, 0, 0))
                self.assertEqual(base['festival_coins'], {2000: price + cost, 1141: 1})
        await self.exchange(peer, 2000, cost + 1, 21)
        await self.exchange(peer, 2000, cost)
        self.assertEqual(peer.props['base']['festival_coins'][2000], price + 2 * cost)
        await self.exchange(peer, 2000, 1, 21)
        await self.exchange(peer, 101, 1, 21)
        await self.buy(peer, 13, 7)
        self.assertEqual(peer.props['base']['festival_coins'][2000], price + cost)

        fields = mail.prepare_record(self.tw, pid, title='绑定元宝', content='买香',
                                     idempotency_key='wallet-' + pid.hex(),
                                     reward={'tokens': [(2000, price), (101, 1)]})
        eid = await self.server.db.chat(ledger.immediate, mail.insert_prepared_in_transaction, fields)
        for err in (0, mail.ERR_EMAIL_RECEIVE_AGAIN):
            result = await self.rpc(peer, 'rpc_email_receive_email_reward', mail.SYS_EMAIL, eid,
                                    back='rpc_email_receive_email_reward_back')
            self.assertEqual(result, [err, mail.SYS_EMAIL, eid.encode()])
            self.assertEqual(peer.props['base']['festival_coins'][2000], 2 * price + cost)
            self.assertEqual(peer.props['base']['com_token'], 1)
        for use_bound, err in ((False, persona.ERR_DRAW_MONEY_NOT_ENOUGH), (True, 0)):
            result, = await self.rpc(peer, 'rpc_renwuzhi_draw_buy_stuff', use_bound, {incense: 2}, 1,
                                     back='rpc_persona_drawcard_draw')
            self.assertEqual(result['e_c'], err)
        self.assertEqual(peer.props['base']['festival_coins'][2000], cost)
        await self.buy(peer, 13, 7)
        await self.buy(peer, 13, 7, mall.LACK_MONEY)
        await self.restart()
        peer, player = await self.resume(0)
        base = peer.props['base']
        self.assertEqual((base['diamond'], base['free_diamond'], base['com_token']), (0, 0, 1))
        self.assertEqual(base['festival_coins'], {2000: 0, 1141: 1})
        self.assertEqual(self.item_count(player, incense), 2)
        self.assertEqual(self.item_count(player, coupon['stuff_no']), 2)

    async def test_auction_uses_paid_bid_and_only_the_seller_receives_bound_proceeds(self):
        row = self.tw.get('auction_sale_items', 301887)
        no = row['item']
        kind, price = row['starting_price']
        self.assertEqual((kind, row['earn_coin']), (0, 2000))
        level = max(auction.config(self.tw)['open_level'], row['min_level_forsale'], row['min_level_forbuy'])
        seller, a = await self.new_peer(0, level=level)
        buyer, b = await self.new_peer(1, level=level)
        key = await self.grant(a, no)
        await self.edit(b, lambda s: s['base'].update(diamond=price + 1))
        await self.exchange(buyer, 2000, 1)

        async def call(peer, name, *args, err=0):
            code, payload = await self.rpc(peer, name, *args, back='auction_rpc_event')
            self.assertEqual(code, err, payload)
            return payload.get('data')

        listing = await call(seller, 'auction_sale_sell', key, no, 1)
        # The converted unit cannot top up a type-0 bid.
        await call(buyer, 'auction_bid', listing['id'], row['id'], price + 1, 0, 0,
                   err=auction.AUCTION_NOT_ENOUGH_MONEY)
        self.assertEqual(self.base(b)['diamond'], price)
        args = (listing['id'], row['id'], price, 0, 0)
        result = await call(buyer, 'auction_bid', *args)
        await call(buyer, 'auction_bid', *args, err=auction.AUCTION_ALREADY_MAX)
        self.assertEqual(self.base(b)['diamond'], 0)
        self.assertEqual(self.base(b)['festival_coins'][2000], 1)
        for _ in range(2):
            await auction.tick(self.server, result['auction']['end_time'])
        income = price - int(price * row['fee_rate'])
        self.assertEqual(self.base(a)['festival_coins'][2000], income)
        await self.buy(seller, 13, 7)
        await self.restart()
        seller, a = await self.resume(0)
        self.assertEqual(seller.props['base']['festival_coins'][2000],
                         income - mall.unit_price(mall.lookup(self.tw, 13, 7)))
        self.assertEqual(self.base(a).get('free_diamond', 0), 0)
        self.assertEqual(await self.scalar('SELECT count(*) FROM trade_parcels WHERE claimed=0'), 0)
