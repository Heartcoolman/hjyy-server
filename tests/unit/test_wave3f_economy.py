"""TW 63.1.1.79 server-only draft. Archive-backed wallet and quota boundaries."""
from copy import deepcopy
from datetime import datetime
from random import Random
import unittest

from hjyy.services import auction, chamber, day_play, mail, money_exchange as exchange
from hjyy.services import p10_fuben_shop as shop, silver_bank as bank
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync import p10_fuben_shop as shop_sync
from hjyy.sync.mall import TYPE_TO_TABLE


class Limits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        reset = cls.tw.get('refresh_config', 1)['default_refresh_time']
        cls.month = int(datetime(2027, 1, 1, *reset, tzinfo=day_play.TZ).timestamp())

    def test_common_token_is_not_yuanbao_or_the_auto_exchange_setting(self):
        classes = property_schema()['modules']['hexm/common/property_define/avatar/player_base.py']['classes']
        fields = {p['name']: (p['flag_mask'], p['default']) for c in classes for p in c['properties']}
        self.assertEqual(fields['com_token'], (10, 0))
        self.assertEqual(fields['auto_diamond_to_com_token'], (10, 1))
        self.assertEqual(self.tw.get('wealth_token_definition', 101)['token_name'], '赤金')
        self.assertEqual(exchange._rate(self.tw, 101, 0), 1)
        self.assertEqual(exchange._rate(self.tw, 2000, 0), 1)
        entries = {(kind, n) for kind, table in TYPE_TO_TABLE.items()
                   for n, row in self.tw.rows[table].items() if row['currency_no'] == 101}
        self.assertEqual(entries, {(0, 1), (2, 2), (5, 4), (5, 5), (5, 6)})
        state = {'base': dict(diamond=8, festival_coins={2000: 5}, auto_diamond_to_com_token=1)}
        self.assertEqual(exchange.exchange(state, self.tw, 101, 0, 1)[0], 0)
        self.assertEqual((state['base']['diamond'], state['base']['com_token']), (7, 1))
        self.assertEqual(state['base']['auto_diamond_to_com_token'], 1)
        before = deepcopy(state)
        self.assertEqual(exchange.exchange(state, self.tw, 2000, 0, 8), (21, {}))
        self.assertEqual(state, before)
        self.assertEqual(exchange.exchange(state, self.tw, 2000, 0, 7)[0], 0)
        self.assertEqual((state['base']['diamond'], state['base']['festival_coins'][2000]), (0, 12))

    def test_personal_and_joint_bank_overflow_and_single_reset(self):
        state = {'base': {'silver': exchange.MAX_BALANCE}}
        boundary = self.month
        ledger = bank.begin(state, self.tw, boundary - 1)
        limit = self.tw.get('silver_bank_setting', 1)['day_limit']
        ledger.update(principal=limit, principal_jy=limit, open_jieyuan_fund=True,
                      day_exchanged=limit, day_exchanged_jy=limit)
        self.assertEqual(bank.withdraw(state, self.tw, 1, boundary - 1),
                         bank.ERR_SILVER_BANK_WITHDRAW_LIMIT)
        self.assertTrue(bank.refresh_day(self.tw, ledger, boundary))
        self.assertFalse(bank.refresh_day(self.tw, ledger, boundary))
        earned = bank.daily_interest(limit, self.tw.get('silver_bank_setting', 1)['APR'])
        self.assertEqual((ledger['interest'], ledger['interest_jy']), (earned, earned))
        before = deepcopy(state)
        for method, args in ((bank.withdraw, (1,)), (bank.jieyuan_try_withdraw, (1,)),
                             (bank.fetch_interest, ()), (bank.jieyuan_fetch_interest, ())):
            self.assertNotEqual(method(state, self.tw, *args, boundary), 0)
            self.assertEqual(state, before)
        self.assertEqual(bank.deposit(state, self.tw, earned, boundary), 0)
        self.assertEqual(bank.fetch_interest(state, self.tw, boundary), 0)
        self.assertEqual(bank.fetch_interest(state, self.tw, boundary), bank.ERR_SILVER_BANK_INTEREST_ZERO)
        self.assertEqual((ledger['day_exchanged'], ledger['day_exchanged_jy']), (earned, 0))
        ledger['principal'] = exchange.MAX_BALANCE
        before = deepcopy(state)
        self.assertEqual(bank.deposit(state, self.tw, 1, boundary), bank.INVALID)
        self.assertEqual(state, before)

    def test_chamber_level_seal_changes_do_not_destroy_paid_quota(self):
        tw, now = self.tw, self.month
        bag = NormalItems.load(tw)
        no = 301003
        row = tw.get('chamber_items', no)
        cap = tw.get('chamber_limit_modes', row['limit_mode'])['server_level_129']
        state = {'base': dict(server_level=129, gold=row['price'] * (cap + 1))}
        bag.initialize(state)
        for op, key in (('find_by_no', no), ('find_by_type', row['type_id'])):
            self.assertEqual(chamber.handle(state, bag, op, [key], now)[1]['server_level'], 129)
        self.assertEqual(chamber.handle(state, bag, 'buy', [no, cap, row['price']], now)[0], 0)
        del state['base']['server_level']  # owner-only field absent when restoring a checkpoint
        chamber.refresh_chamber(state, tw, now)
        before = deepcopy(state)
        self.assertEqual(chamber.handle(state, bag, 'buy', [no, 1, row['price']], now)[0], chamber.LIMIT)
        self.assertEqual(state, before)
        hidden = {n for n, d in tw.rows['chamber_items'].items()
                  if d['type_id'] not in tw.rows['chamber_types_name']}
        self.assertEqual(hidden, set(tw.get('chamber_type_items', 10700)['items_no']))
        self.assertEqual(len(hidden), 29)
        for n in hidden:
            price = tw.get('chamber_items', n)['price']
            self.assertEqual(chamber.handle(state, bag, 'buy', [n, 1, price], now)[0], chamber.MISSING)
        self.assertEqual(state, before)
        self.assertEqual(chamber.handle(state, bag, 'buy', [no, 1, row['price']], now + 86400)[0], 0)
        self.assertEqual(state['base']['gold'], 0)

    def test_shop_month_week_and_paid_refresh_have_distinct_quotas(self):
        tw, now = self.tw, self.month - 1
        state = {'base': {'level': 129}, 'instance_data': {'finished_inst_no': {}}}
        shop_sync.restore(state)
        shop.refresh(state, tw, now)
        common = tw.get('fuben_shops_common', 1)
        base, bag = state['base'], state[shop.ROOT]
        base.update(fuben_low=common['bm_cost'] + tw.get('fuben_shops_items', 1)['price'],
                    fuben_share=tw.get('fuben_shops_items', 105)['price'])
        for i in (1, 105):
            self.assertEqual(shop.buy(state, tw, i, 1, now), shop.OK)
        self.assertEqual(shop.refresh_market(state, tw, now, Random(42)), shop.OK)
        offers = base['fuben_market']
        self.assertEqual(len(set(offers)), common['bm_stuff_num'])
        i = offers[0]
        row = tw.get('fuben_shops_items', i)
        base['fuben_high'] = row['price'] * row['limit']
        self.assertEqual(shop.buy(state, tw, i, row['limit'], now), shop.OK)
        self.assertEqual(shop.buy(state, tw, i, 1, now), shop.LIMIT)
        before = deepcopy(state)
        self.assertEqual(shop.refresh_market(state, tw, now), shop.REFRESH_LACK)
        self.assertEqual(state, before)
        shop.refresh(state, tw, self.month)
        self.assertNotIn(105, bag)
        self.assertIn(1, bag)
        self.assertIn(i, bag)
        shop.refresh(state, tw, self.month + 3 * 86400)  # Monday, 05:00 Taipei
        self.assertNotIn(1, bag)
        self.assertIn(i, bag)
        self.assertEqual(base['fuben_market'], offers)
        base['fuben_low'] = common['bm_cost']
        self.assertEqual(shop.refresh_market(state, tw, self.month + 3 * 86400, Random(42)), shop.OK)
        self.assertNotIn(i, bag)
        self.assertEqual(base['fuben_low'], 0)

    def test_repeated_late_bids_stop_at_two_hours_without_editing_the_counter(self):
        lot = {'end_time': self.month, 'extend_total': 0}
        self.assertEqual(auction.extended_deadline(self.tw, lot, self.month - 90), (self.month, 0))
        for i in range(1, 85):
            end, used = auction.extended_deadline(self.tw, lot, lot['end_time'] - 1)
            self.assertEqual(used, min(i * 89, 7200))
            self.assertEqual(end, self.month + used)
            lot.update(end_time=end, extend_total=used)

    def test_unknown_attachment_does_not_become_a_partial_reward(self):
        # RewardPack:88 declares richang_exp. No offline grant implementation exists.
        partial = {'tokens': [(3, 1)], 'richang_exp': 1}
        with self.assertRaises(mail.MailError):
            mail.normalize_reward(self.tw, partial)
        with self.assertRaises(mail.MailError):
            mail.normalize_reward(self.tw, {'exp': 2**31, 'tokens': [(3, 1)]})
        for raw in ('{"tokens":[[3,1]],"richang_exp":1}', '{"tokens":[[3,1],[2]]}',
                    '{"tokens":[[3,1]],"stuffs":{}}', '{"tokens":[[3,1]],"tokens":[[2,1]]}'):
            with self.subTest(raw=raw), self.assertRaises(mail.MailError):
                mail.normalize_stored_reward({'source': 'system', 'reward_json': raw})
