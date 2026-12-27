"""TW 63.1.1.79 server-only draft. Wallet ownership, limits and SQLite repair."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from hjyy.services import b1_bag_daily, b2_guild_force, mail, mall, money_exchange as money, trade
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync import mall as mall_sync, tw_permissions
from hjyy.sync.live import CATALOG, FieldError, LIVE_VERSION, restore_p8
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints


class Wallet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_private_persistent_owner_and_independent_auto_setting(self):
        tw_permissions.verify_permissions(CATALOG)
        state = {'base': dict(com_token=1, auto_diamond_to_com_token=0, festival_coins={2000: 1})}
        for view in (View.OWNER, View.STORE):
            self.assertEqual(CATALOG.project(state, view), state)
        self.assertFalse(CATALOG.project(state, View.OBSERVER).get('base'))

    def test_exchange_overflow_or_wrong_source_cannot_move_either_balance(self):
        for target in (101, 2000):
            state = {'base': dict(diamond=1, com_token=money.MAX_BALANCE,
                                  festival_coins={2000: money.MAX_BALANCE})}
            before = deepcopy(state)
            for source in (0, 2):
                self.assertEqual(money.exchange(state, self.tw, target, source, 1), (32001, {}))
                self.assertEqual(state, before)
            state = {'base': dict(diamond=1, auto_diamond_to_com_token=0)}
            self.assertEqual(money.exchange(state, self.tw, target, 0, 1),
                             (0, dict(to_type=target, from_type=0, from_num=1, to_num=1)))
            self.assertEqual(money.balance(state['base'], target), 1)
            self.assertEqual(state['base']['auto_diamond_to_com_token'], 0)
            before = deepcopy(state)
            for other in (101, 2000, 2):
                self.assertEqual(money.exchange(state, self.tw, other, 0, 1), (21, {}))
                self.assertEqual(state, before)

    def test_discount_cap_still_applies_with_enough_red_gold_to_buy_more(self):
        row = mall.lookup(self.tw, 2, 2)
        cap, period = mall.limit_of(row)
        self.assertEqual((cap, period, mall.unit_price(row)), (10, 1, 21))
        state = {'base': dict(level=40, com_token=(cap + 1) * row['rate_price'])}
        NormalItems.load(self.tw).initialize(state)
        self.assertEqual(mall.buy(state, self.tw, 2, 2, cap, 1798000000)[0], mall.OK)
        self.assertEqual(state['base']['com_token'], row['rate_price'])
        before = deepcopy(state)
        self.assertEqual(mall.buy(state, self.tw, 2, 2, 1, 1798000000), (mall.BUY_LIMIT, {}))
        self.assertEqual(state, before)

    def test_all_four_bound_offers_only_charge_token_2000(self):
        offers = {no: row for no, row in self.tw.rows['mall_items_super_value'].items()
                  if row['currency_no'] == 2000}
        self.assertEqual(set(offers), {7, 8, 22, 27})
        # Exercise the two time-limited rows inside their archived sale window.
        now = datetime(*offers[22]['onsell_time'], tzinfo=mall_sync.TZ).timestamp()
        for no, row in offers.items():
            with self.subTest(no=no):
                price = mall.unit_price(row)
                state = {'base': dict(level=row['level_limit'], diamond=price, free_diamond=price,
                                      com_token=price, festival_coins={2000: price - 1})}
                NormalItems.load(self.tw).initialize(state)
                before = deepcopy(state)
                self.assertEqual(mall.buy(state, self.tw, 13, no, 1, now), (mall.LACK_MONEY, {}))
                self.assertEqual(state, before)
                state['base']['festival_coins'][2000] += 1
                self.assertEqual(mall.buy(state, self.tw, 13, no, 1, now)[0], mall.OK)
                self.assertEqual(state['base'], {**before['base'], 'festival_coins': {2000: 0}})

    def test_mixed_legacy_checkpoint_repair_and_overflow_are_atomic(self):
        pid = bytes(range(12))
        for saved in ({}, {1141: 1, 2000: 25}, {2000: money.MAX_BALANCE}):
            with self.subTest(saved=saved), TemporaryDirectory() as root:
                path = Path(root) / 'wallet.db'
                old = dict(diamond=21, free_diamond=8)
                if saved:
                    old['festival_coins'] = saved
                args = (pid, 1, CATALOG, LIVE_VERSION, {'base': {}})
                with Checkpoints(path) as store:
                    def seed(state):
                        state['base'].update(deepcopy(old))
                        return b'legacy'
                    store.execute(pid, store.load(*args), 'legacy', seed)
                for _ in range(2):
                    with Checkpoints(path) as store:
                        if saved.get(2000) == money.MAX_BALANCE:
                            with self.assertRaises(FieldError):
                                store.load(*args, post_restore=restore_p8)
                            raw = store.load(*args)
                            self.assertEqual(raw.snapshot_root('base', View.STORE), old)
                            self.assertEqual(raw.revision, 1)
                            continue
                        props = store.load(*args, post_restore=restore_p8)
                        expected = dict(diamond=21, free_diamond=0, com_token=0,
                                        festival_coins={**saved, 2000: saved.get(2000, 0) + 8})
                        self.assertEqual(props.snapshot_root('base', View.OWNER), expected)
                        self.assertEqual(props.revision, 2)
                        self.assertEqual(store.load(*args).snapshot_root('base', View.STORE), expected)

    def test_mail_token_names_and_shared_bag_guild_and_trade_wallet(self):
        reward = mail.normalize_reward(self.tw, {'tokens': [('free_diamond', 8), (2000, 21),
                                                            ('com_token', 1)]})
        self.assertEqual(reward['tokens'], [[101, 1], [2000, 29]])
        state = {'base': dict(diamond=0, festival_coins={1141: 1})}
        for token, amount in reward['tokens']:
            b1_bag_daily._credit(state, self.tw, token, amount)
            self.assertEqual(trade.money(state, token), amount)
            b1_bag_daily._pay(state, self.tw, token, amount)
            self.assertEqual(trade.money(state, token), 0)
            trade.credit(state, token, amount)
            b2_guild_force._spend(state, token, amount)
            with self.assertRaises(trade.Refused) as refused:
                trade.debit(state, token, 1)
            self.assertEqual(refused.exception.code, money.ERR_LACK_MONEY)
        self.assertEqual(state['base'], dict(diamond=0, com_token=0, festival_coins={1141: 1, 2000: 0}))
