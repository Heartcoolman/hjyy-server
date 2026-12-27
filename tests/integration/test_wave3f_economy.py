"""TW 63.1.1.79 server-only draft. Real local sockets and a temporary SQLite file.

Only prerequisites are test mail (player_exp_level and fixed rewards rows).
No direct character edits, GM, seeded listings, SQL balance changes or post-sale
adjustments. The private clock advances publicity and Taipei auction deadlines.
"""
from datetime import datetime, timedelta
import json
from unittest.mock import patch

from hjyy.services import auction, mail, trade
from hjyy.services.item_routing import destination
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.storage import trade as ledger
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class Economy(Loopback):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = int(datetime.now(auction.TAIPEI).replace(
            hour=13, minute=0, second=0, microsecond=0).timestamp())
        for service in (auction, trade):
            self.enterContext(patch.object(service, 'clock', lambda: self.now))

    async def create(self, index):
        raw = await self.client().__aenter__()
        await raw.login(self.config.users[index])
        await raw.enter(await raw.create(f'少侠{index + 1}号'))
        peer = coop.Peer(raw, raw.properties)
        self.open_peers.append(peer)
        return peer, self.world.players[raw.entity.guid]

    async def leave(self, peer, player):
        await peer.close()
        self.open_peers.remove(peer)
        await peer.wait_for(lambda: player.session.char.id not in self.server.space.occupants,
                            desc='disconnected character released')

    async def claim(self, peer, eid, kind=mail.TRAN_EMAIL, code=0):
        result = await self.rpc(peer, 'rpc_email_receive_email_reward', kind, eid,
                                back='rpc_email_receive_email_reward_back')
        self.assertEqual(result, [code, kind, eid.encode()])

    async def prerequisites(self, peer, player, *numbers):
        # Fixed rewards only, no rerolls. The mail goes through the same catalog
        # validation and claim transaction as a real delayed reward.
        owner = player.session.char.id
        pack = dict(exp=self.tw.level_start(self.tw.get('auction_sale_setting', 1)['open_level'])
                    - self.base(player)['exp'], tokens=[], stuffs=[])
        for number in numbers:
            row = self.tw.get('rewards', number)
            self.assertFalse(row['is_random'])
            for field, dest in (('gamescore', 'tokens'), ('fixed_stuff', 'stuffs')):
                for no, low, high in row.get(field, ()):
                    self.assertEqual(low, high)
                    pack[dest].append((no, low))
        fields = mail.prepare_record(self.tw, owner, title='测试起始物资', content=str(numbers),
                                     reward=pack, catalog_tokens=True,
                                     idempotency_key='starting-mail.' + owner.hex())
        eid = await self.server.db.chat(ledger.immediate, mail.insert_prepared_in_transaction, fields)
        await self.claim(peer, eid, mail.SYS_EMAIL)

    def stack_id(self, player, no):
        bag = self.snapshot(player)[destination(self.tw, no)]
        return next(key for key, obj in item_entries(bag) if obj['No'] == no)

    async def sale(self, peer, name, *args, code=0):
        event, err, data = await self.rpc(peer, name, *args, back='rpc_' + name.split('_')[0])
        self.assertEqual(err, code, (name, event, data))
        return data

    async def bid_call(self, peer, name, *args, code=0):
        err, payload = await self.rpc(peer, name, *args, back='auction_rpc_event')
        self.assertEqual(err, code, (name, payload))
        return payload['data']

    async def test_empty_then_offline_market_stall_and_purchase_order(self):
        seller, a = await self.create(0)
        buyer, b = await self.create(1)
        self.assertNotEqual(a.session.char.id, b.session.char.id)
        stall = self.tw.get('mall_items_normal', 6)['stuff_no']
        price = self.tw.get('peddler_items', stall)['price']
        book = self.tw.get('rewards', 44179)['fixed_stuff'][1][0]
        for kind, no in (('peddler', stall), ('market', book)):
            empty = await self.sale(buyer, kind + '_find_by_no', no)
            self.assertEqual((empty['total'], empty['sales']), (0, []))
        self.assertEqual(await self.bid_call(buyer, 'auction_sale_get_all_auctions_info'), {'ret': {}})
        for table in ('trade_listings', 'p12_purchase', 'auction_lots'):
            self.assertEqual(await self.scalar(f'SELECT count(*) FROM {table}'), 0)

        await self.prerequisites(seller, a, 70731, 50248, 44179)
        await self.prerequisites(buyer, b, 70731, 70751)
        self.assertEqual((await self.rpc(seller, 'mall_buy', 0, 6, 3, back='rpc_mall'))[1], 0)
        self.assertEqual((await self.rpc(buyer, 'rpc_money_exchange', 2, 0, 300,
                                         back='rpc_money_exchange_back'))[0], 0)
        pid, host = a.session.entity.wire_id, self.config.server_id
        stall_id = (await self.sale(seller, 'peddler_sell', self.stack_id(a, stall), 2, price))['ID']
        quote = self.base(b)['black_coin'] // 2  # seller's chosen unit price
        market_id = (await self.sale(seller, 'market_sell', self.stack_id(a, book), 1, quote))['ID']
        await self.leave(seller, a)
        await self.sale(buyer, 'market_buy', pid, market_id, 1, quote, book, host,
                        code=trade.ERR_PUBLICITY)
        self.now += self.tw.get('market_setting', 1)['gongshi_time'] * 3600 + 1
        for kind, sid, no, cost in (('market', market_id, book, quote), ('peddler', stall_id, stall, price)):
            listing, = (await self.sale(buyer, kind + '_find_by_no', no))['sales']
            self.assertEqual((listing['ID'], listing['pid']), (sid, pid))
            await self.sale(buyer, kind + '_buy', pid, sid, 1, cost, no, host)
        req = (await self.sale(buyer, 'peddler_pub_purchase', stall, 2, price, {'pub_days': 1}))['req_id']
        buyer_id = b.session.entity.wire_id
        self.assertEqual(self.base(b)['silver'], 0)
        await self.restart()
        seller, a = await self.resume(0)
        await self.sale(seller, 'peddler_pub_sell', self.stack_id(a, stall), 1, price,
                        buyer_id, host, {'req_id': req})
        await self.sale(seller, 'peddler_unsell', stall_id)
        await self.sale(seller, 'peddler_draw_money', stall_id)
        await self.sale(seller, 'market_draw_money', market_id)
        self.assertEqual(self.base(a)['silver'], 18400)
        self.assertEqual(self.snapshot(a)['silver_bank_data']['principal'], 920)
        await self.restart()
        seller, a = await self.resume(0)
        buyer, b = await self.resume(1)
        for op, sid in (('peddler_unsell', stall_id), ('peddler_draw_money', stall_id),
                        ('market_draw_money', market_id)):
            await self.sale(seller, op, sid, code=trade.ERR_SALE_SID)
        await self.sale(buyer, 'peddler_get_pub_reward', req)
        await self.sale(buyer, 'peddler_end_pub_purchase', req, {'is_unpub': 1})
        self.assertEqual((self.base(b)['silver'], self.base(b)['black_coin']), (price, 1000))
        self.assertEqual((self.item_count(a, stall), self.item_count(b, stall)), (1, 2))
        self.assertTrue(self.stack_id(b, book))
        self.assertEqual(await self.scalar('SELECT count(*) FROM trade_listings'), 0)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p12_purchase_fill WHERE claimed=1'), 1)

    async def test_cross_day_unsold_retry_extension_and_winner_mail(self):
        seller, a = await self.create(0)
        buyer, b = await self.create(1)
        await self.prerequisites(seller, a, 3302951, 70731)
        await self.prerequisites(buyer, b, 70731)
        no = self.tw.get('rewards', 3302951)['fixed_stuff'][0][0]
        row = self.tw.get('auction_sale_items', no)
        price = row['starting_price'][1]
        first = await self.bid_call(seller, 'auction_sale_sell', self.stack_id(a, no), no, 1)
        lot = await self.bid_call(buyer, 'auction_sale_get_single_auction_info', first['id'])
        self.assertEqual(lot['end_time'], self.now + int(timedelta(days=1, hours=9).total_seconds()))
        await self.restart()
        self.now = lot['end_time']
        await auction.tick(self.server)
        await auction.tick(self.server)
        seller, a = await self.resume(0)
        buyer, b = await self.resume(1)
        key = 'auction-' + first['id'].decode() + '-unsold'
        self.assertEqual(await self.scalar('SELECT count(*) FROM character_emails WHERE idempotency_key=? '
                                           'AND expire_at=-1', key), 1)
        eid = await self.scalar('SELECT eid FROM character_emails WHERE idempotency_key=?', key)
        await self.claim(seller, eid)
        await self.claim(seller, eid, code=mail.ERR_EMAIL_RECEIVE_AGAIN)
        second = await self.bid_call(seller, 'auction_sale_sell', self.stack_id(a, no), no, 1)
        lot = await self.bid_call(buyer, 'auction_sale_get_single_auction_info', second['id'])
        self.now = lot['end_time'] - 30
        args = (second['id'], row['id'])
        await self.bid_call(seller, 'auction_bid', *args, price, 0, 0, code=auction.OWN_LOT)
        await self.bid_call(buyer, 'auction_bid', *args, price - 1, 0, 0, code=auction.INVALID_PRICE)
        result = await self.bid_call(buyer, 'auction_bid', *args, price, 0, 0)
        end = result['auction']['end_time']
        self.assertEqual(end, self.now + 90)
        await self.bid_call(buyer, 'auction_bid', *args, price, 0, 0, code=auction.AUCTION_ALREADY_MAX)
        await self.restart()
        self.now = end - 1
        self.assertFalse(await auction.settlement(self.server))
        self.now = end
        await auction.tick(self.server)
        await auction.tick(self.server)
        seller, a = await self.resume(0)
        buyer, b = await self.resume(1)
        for peer in (seller, buyer):
            await self.bid_call(peer, 'auction_sale_get_all_auctions_info')
        self.assertEqual((self.base(a)['diamond'], self.base(b)['diamond']), (2120, 200))
        key = 'auction-' + second['id'].decode() + '-won'
        eid = await self.scalar('SELECT eid FROM character_emails WHERE idempotency_key=?', key)
        await self.claim(buyer, eid)
        await self.restart()
        buyer, b = await self.resume(1)
        await self.claim(buyer, eid, code=mail.ERR_EMAIL_RECEIVE_AGAIN)
        for item in row['related_stuff']:
            self.assertEqual(self.item_count(b, item), 1)
        self.assertEqual(await self.scalar('SELECT count(*) FROM trade_parcels WHERE claimed=0'), 0)

    async def test_full_bag_withdrawal_and_batch_retry_after_restart(self):
        peer, player = await self.create(0)
        await self.prerequisites(peer, player, 70731, 50248, 211005)
        quote = await self.rpc(peer, 'chamber_find_by_no', 301003, back='chamber_event')
        self.assertEqual(quote[2]['server_level'], self.config.level_cap)
        no = self.tw.get('rewards', 211005)['fixed_stuff'][0][0]
        price = self.tw.get('peddler_items', no)['price']
        sid = (await self.sale(peer, 'peddler_sell', self.stack_id(player, no), 1, price))['ID']
        self.assertEqual((await self.rpc(peer, 'rpc_money_exchange', 3, 0, 300,
                                         back='rpc_money_exchange_back'))[0], 0)
        # Fill each free slot by purchasing a different ordinary chamber product.
        bag = self.snapshot(player)[NORMAL_BAG]
        held = {item['No'] for _, item in item_entries(bag)}
        candidates = [dict(No=n, price=row['price'], count=1)
                      for n, row in self.tw.rows['chamber_items'].items()
                      if n not in held and row['type_id'] in self.tw.rows['chamber_types_name']
                      and self.tw.get('stuff_item_no_to_type', n)['stuff_type'] == 3
                      and destination(self.tw, n) == NORMAL_BAG]
        goods = sorted(candidates, key=lambda line: line['price'])[:bag['capacity'] - len(held)]
        result = await self.rpc(peer, 'chamber_batch_buy', goods, back='chamber_event')
        self.assertEqual(result[:2], [b'batch_buy', 0])
        await self.sale(peer, 'peddler_unsell', sid, code=trade.ERR_BAG_NORMAL_FULL)
        self.assertEqual(self.item_count(player, no), 0)
        self.assertEqual(await self.scalar('SELECT wc FROM trade_listings'), 1)
        gold = self.base(player)['gold']
        owner = player.session.char.id
        cash = self.tw.get('rewards', 50248)['gamescore'][0][1]
        cloth = self.tw.get('rewards', 3302951)['fixed_stuff'][0][0]
        a = await mail.send_mail(self.server, owner, title='银钱', content='', reward={'tokens': [(3, cash)]})
        b = await mail.send_mail(self.server, owner, title='物资', content='',
                                 reward={'tokens': [(3, cash)], 'stuffs': [(cloth, 1)]})
        await self.claim(peer, b, mail.SYS_EMAIL, mail.ERR_EMAIL_RECEIVE_REWARD_FAILED)
        request, back = 'rpc_email_receive_multi_emails_reward', 'rpc_email_receive_email_reward_back'
        self.assertEqual(await self.rpc(peer, request, 3, [a, b], back=back), [0, 3, a.encode()])
        self.assertEqual(await self.read_event(peer, back),
                         [mail.ERR_EMAIL_RECEIVE_REWARD_FAILED, 3, b.encode()])
        self.assertEqual(self.base(player)['gold'], gold + cash)
        self.assertEqual(await self.scalar('SELECT is_claimed FROM character_emails WHERE eid=?', b), 0)
        await self.restart()
        peer, player = await self.resume(0)
        for line in goods[:2]:
            reply = await self.rpc(peer, 'chamber_sell', line['No'], 1, line['price'], back='chamber_event')
            self.assertEqual(reply[:2], [b'sell', 0])
        await self.sale(peer, 'peddler_unsell', sid)
        before = self.base(player)['gold']
        self.assertEqual(await self.rpc(peer, request, 3, [a, b, b], back=back),
                         [mail.ERR_EMAIL_RECEIVE_AGAIN, 3, a.encode()])
        self.assertEqual(await self.read_event(peer, back), [0, 3, b.encode()])
        await self.restart()
        peer, player = await self.resume(0)
        await self.claim(peer, b, mail.SYS_EMAIL, mail.ERR_EMAIL_RECEIVE_AGAIN)
        self.assertEqual(self.base(player)['gold'], before + cash)
        self.assertEqual((self.item_count(player, no), self.item_count(player, cloth)), (1, 1))
        self.assertEqual(await self.scalar('SELECT count(*) FROM trade_listings'), 0)

    async def test_legacy_unknown_component_never_grants_the_preview(self):
        peer, player = await self.create(0)
        owner = player.session.char.id
        token, amount, _ = self.tw.get('rewards', 50248)['gamescore'][0]
        good = {'tokens': [[token, amount]]}
        # Model an older external writer. RewardPack:88 knows richang_exp but
        # this server has no grant implementation. Keep the entire pack intact.
        fields = mail.prepare_record(self.tw, owner, title='旧版邮件', content='', reward=good,
                                     idempotency_key='legacy.' + owner.hex())
        fields['reward_json'] = json.dumps(dict(good, richang_exp=1))
        eid = await self.server.db.chat(ledger.immediate, mail.insert_prepared_in_transaction, fields)
        before = self.base(player).get('gold', 0)
        await self.claim(peer, eid, mail.SYS_EMAIL, mail.ERR_EMAIL_RECEIVE_REWARD_FAILED)
        await self.restart()
        peer, player = await self.resume(0)
        reply = await self.rpc(peer, 'rpc_email_receive_multi_emails_reward', 3, [eid],
                               back='rpc_email_receive_email_reward_back')
        self.assertEqual(reply, [mail.ERR_EMAIL_RECEIVE_REWARD_FAILED, 3, eid.encode()])
        self.assertEqual(self.base(player).get('gold', 0), before)
        self.assertEqual(await self.scalar('SELECT count(*) FROM character_emails WHERE eid=? '
                                           'AND is_claimed=0 AND reward_json=?', eid, fields['reward_json']), 1)
        self.assertEqual(await self.scalar('SELECT count(*) FROM sync_results WHERE operation=?',
                                           'email.claim.' + eid), 0)
