"""P6-C welfare growth: level gifts, funds, silver bank, beginner treasury. server-only draft.

Rows are the locked TW 63.1.1.79 tables. Harness runs the real member handlers,
RPC codec, property schema and SQLite checkpoints with the integrated schema
composed from sync/welfare.py on top of the live catalog.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_gifts, imp_welfare
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import beginner_treasury, day_play, silver_bank, welfare
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import daily
from hjyy.sync import welfare as sync_welfare
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from hjyy.sync.tw_permissions import verify_permissions

TW = TwData.load()
RPCS = RpcCatalog.load(EXPORT)
GUID, ENTITY = 424243, b'p6c-welf-001'
BANK = sync_welfare.BANK


def compose(schema):
    base = schema.children['base']
    bank = schema.children[BANK]
    return replace(schema, children={
        **schema.children, **sync_welfare.ROOTS,
        'base': replace(base, children={**base.children, **sync_welfare.BASE_FIELDS}),
        BANK: replace(bank, children={**bank.children, **sync_welfare.BANK_EXTRA_FIELDS}),
    })


SCHEMA = daily.with_bound_items(compose(CATALOG))


def without_welfare(schema):
    children = dict(schema.children)
    for name in sync_welfare.ROOTS:
        children.pop(name, None)
    for name, extra in (('base', sync_welfare.BASE_FIELDS), (BANK, sync_welfare.BANK_EXTRA_FIELDS)):
        rule = children[name]
        children[name] = replace(rule, children={k: v for k, v in rule.children.items() if k not in extra})
    return replace(schema, children=children)


PRE_SCHEMA = without_welfare(SCHEMA)

C2S = {
    'get_level_gift_bag': (40,),
    'rpc_level_gift_get_free_gift': (40,),
    'fund_unlock_fund': (),
    'fund_get_level_reward': (1, 40),
    'fund_get_level_reward_multi': (1,),
    'fund_get_login_reward': (1,),
    'silver_bank_deposit': (100,),
    'silver_bank_withdraw': (100,),
    'silver_bank_fetch_interest': (),
    'jieyuan_fund_fetch_interest': (),
    'jieyuan_fund_try_withdraw': (100,),
    'jieyuan_fund_set_open': (1,),
    'jieyuan_fund_set_drawwith_lock': (1,),
    'base_get_welfare_reward': (1,),
    'rpc_beginner_treasury_fetch_task': (1,),
    'rpc_beginner_treasury_get_reward': (1,),
    'rpc_beginner_treasury_get_all_reward': (),
    'rpc_beginner_treasury_get_token_reward': (1,),
    'rpc_green_hand_reward_receive_by_no': (1, 0, 105043),
}
S2C = ('rpc_get_level_gift', 'level_gift_do_event', 'fund_do_event', 'rpc_silver_bank',
       'rpc_jieyuan_fund_back', 'base_get_welfare_reward_back',
       'rpc_beginner_treasury_do_event', 'do_green_hand_event')

NOW = datetime(2026, 3, 2, 12, tzinfo=day_play.TZ).timestamp()
NEXT_DAY = datetime(2026, 3, 3, 12, tzinfo=day_play.TZ).timestamp()
TWO_DAYS = datetime(2026, 3, 4, 12, tzinfo=day_play.TZ).timestamp()
THREE_DAYS = datetime(2026, 3, 5, 12, tzinfo=day_play.TZ).timestamp()


def character(school=1, level=60, silver=0, diamond=0, free_diamond=0):
    state = dict(base=dict(level=level, school=school, silver=silver, diamond=diamond,
                           free_diamond=free_diamond),
                 normal_stuffs_data={'capacity': 40})
    daily.initialize(state, TW)
    sync_welfare.initialize(state, TW, NOW)
    return state


def stacks(state, number):
    return sorted((item.get('bind', 0), item['wrap_count'])
                  for _, item in item_entries(state[NORMAL_BAG]) if item['No'] == number)


def count(state, number):
    return sum(amount for _, amount in stacks(state, number))


def put(state, number, amount=1, *, bind=0, slot=1):
    item = dict(No=number, wrap_count=amount, index=slot)
    if bind:
        item['bind'] = 1
    state[NORMAL_BAG][f'{slot:024x}'] = item


def fill(state):
    # 206064 has no wraplimit, so every stack holds one.
    for slot in range(1, 41):
        put(state, 206064, slot=slot)


def daily_interest(principal):
    return int(principal * TW.get('silver_bank_setting', 1)['APR'] / 100 / 365)


class Contract(unittest.TestCase):
    def test_routes_are_the_nineteen_reviewed_client_calls(self):
        routes = Registry(catalog=RPCS).current.by_name
        self.assertEqual(len(imp_welfare.ROUTES), 19)
        for name, args in C2S.items():
            method = routes[name]
            self.assertEqual((method.arity, method.requires), ((len(args),), 'catalog'), name)
            self.assertIn('C2S', RPCS.get(calculate_rpc_index(name)).directions)
        for name in S2C:
            self.assertEqual(RPCS.get(calculate_rpc_index(name)).directions, ('S2C',), name)
            self.assertNotIn(name, routes)

    def test_gift_member_routes_are_never_registered_twice(self):
        self.assertFalse(set(imp_welfare.ROUTES) & set(imp_gifts.ROUTES))
        for name in ('silver_bank_refresh', 'jieyuan_fund_refresh', 'online_gift_fetch',
                     'online_gift_refresh', 'mall_fetch_gift', 'mall_try_refresh',
                     'hongbao_get_current_visible', 'rpc_trader_stock_pull_info'):
            self.assertIn(name, imp_gifts.ROUTES)
            self.assertNotIn(name, imp_welfare.ROUTES)

    def test_schema_composition_keeps_owner_and_store_views(self):
        verify_permissions(SCHEMA)
        self.assertTrue(daily.supports_bound_items(SCHEMA))
        for root in sync_welfare.ROOTS:
            self.assertIn(root, SCHEMA.children)
        self.assertNotIn('welfare_reward', PRE_SCHEMA.children['base'].children)
        self.assertNotIn('day_exchanged', PRE_SCHEMA.children[BANK].children)
        state = character(level=60)
        silver_bank.begin(state, TW, NOW)
        owner = SCHEMA.project(state, View.OWNER)
        self.assertEqual(sorted(owner[BANK]), ['day_exchanged', 'day_exchanged_jy', 'interest', 'interest_jy',
                                               'open_jieyuan_fund', 'principal', 'principal_jy',
                                               'ts_day_refresh', 'ts_day_refresh_jy'])
        self.assertNotIn('drawwith_lock', owner[BANK])
        self.assertIn('welfare_reward', owner['base'])
        self.assertIn(40, owner['benefit_data']['level_gift_data'])
        self.assertNotIn('beginner_treasury', owner)
        self.assertIn('beginner_treasury_reward', owner)
        self.assertNotIn('level_rewards', owner['fund'])
        self.assertNotIn('login_rewards', owner['fund'])
        self.assertNotIn('received', owner['green_hand'])
        self.assertFalse(set(sync_welfare.ROOTS).intersection(SCHEMA.project(state, View.OBSERVER)))
        stored = SCHEMA.project(state, View.STORE)
        self.assertIn('beginner_treasury', stored)
        self.assertIn('drawwith_lock', stored[BANK])
        SCHEMA.validate(state)

    def test_reviewed_table_values_match_the_policy(self):
        self.assertEqual(len(TW.rows['level_gift_conf']), 13)
        self.assertEqual(sorted(TW.rows['fund_return']), [40, 50, 60, 70, 80, 90, 100, 110, 120])
        self.assertEqual(sorted(TW.rows['login_fund_return']), [1, 2, 3, 6, 9, 12, 15, 18, 21])
        self.assertEqual(TW.get('silver_bank_setting', 1)['day_limit'], 100_000_000)
        self.assertEqual(TW.get('silver_bank_setting', 1)['APR'], 3.0)
        self.assertEqual(TW.get('jieyuan_fund', 1)['day_limit'], 100_000_000)
        self.assertEqual(TW.get('fund', 1)['money_1_direct'], 880)
        self.assertEqual(TW.get('login_fund', 1)['money_3_direct'], 880)
        self.assertEqual(len(TW.rows['beginner_treasury_task']), 47)
        self.assertEqual(sorted(TW.rows['beginner_treasury_reward']), [1, 2, 3, 4, 5])
        self.assertEqual({tab['reward_id'] for tab in TW.rows['guider_activity_tab'].values()},
                         set(range(105043, 105052)))


class ServiceTests(unittest.TestCase):
    def test_level_gift_requires_level_pays_once_and_rolls_back_on_full_bag(self):
        low = character(level=39)
        before = deepcopy(low)
        self.assertEqual(welfare.level_gift_claim(low, TW, 40, bound=True),
                         welfare.ERROR_LEVEL_GIFT_LEVEL_NOT_ENOUGH)
        self.assertEqual(low, before)
        self.assertEqual(welfare.level_gift_claim(low, TW, 41, bound=True),
                         welfare.ERROR_LEVEL_GIFT_NO_LEVEL_FREE_REWARD)
        self.assertEqual(low, before)

        state = character(level=40)
        self.assertEqual(welfare.level_gift_claim(state, TW, 40, bound=True), 0)
        expected = day_play.roll(TW, TW.get('level_gift_conf', 40)['f_rwd_id'], 40)
        for number, amount in expected.items():
            real, bind = day_play.split_bound(number, TW)
            self.assertEqual(stacks(state, real), [(bind, amount)], number)
        self.assertEqual(state['benefit_data']['level_gift_data'][40], {'idx': 40, 'got': 1})
        self.assertEqual(state['level_gift']['level_free_gifts'][40], 1)
        paid = deepcopy(state)
        self.assertEqual(welfare.level_gift_claim(state, TW, 40, bound=True),
                         welfare.ERROR_LEVEL_GIFT_ALREADY_GET)
        self.assertEqual(state, paid)

        full = character(level=45)
        sync_welfare.initialize(full, TW, NEXT_DAY)
        full['green_hand']['task_stage'][2]['stage_status'] = beginner_treasury.FINISHED
        fill(full)
        before = deepcopy(full)
        self.assertEqual(welfare.level_gift_claim(full, TW, 40, bound=True), day_play.BAG_FULL)
        self.assertEqual(full, before)
        self.assertEqual(full['benefit_data']['level_gift_data'][40]['got'], 0)
        SCHEMA.validate(state)

    def test_silver_bank_deposit_withdraw_day_limit_and_interest(self):
        state = character(silver=2_000_000)
        bank = state[BANK]
        self.assertEqual(silver_bank.deposit(state, TW, 0, NOW), silver_bank.INVALID)
        self.assertEqual(silver_bank.deposit(state, TW, -1, NOW), silver_bank.INVALID)
        self.assertEqual(silver_bank.deposit(state, TW, True, NOW), silver_bank.INVALID)
        self.assertEqual(silver_bank.withdraw(state, TW, 0, NOW), silver_bank.INVALID)
        self.assertEqual(silver_bank.deposit(state, TW, 3_000_000, NOW),
                         silver_bank.ERR_SILVER_BANK_LACK)
        self.assertEqual(silver_bank.deposit(state, TW, 1_000_000, NOW), 0)
        self.assertEqual((state['base']['silver'], bank['principal'], bank['day_exchanged'],
                          bank['ts_day_refresh']), (1_000_000, 1_000_000, 1_000_000, NOW))
        # Same game day: no interest yet and the day counter is kept.
        self.assertFalse(silver_bank.refresh_day(TW, bank, NOW + 3600))
        self.assertEqual(bank['day_exchanged'], 1_000_000)
        # Next game day: day_exchanged clears and one day of simple interest accrues.
        self.assertTrue(silver_bank.refresh_day(TW, bank, NEXT_DAY))
        self.assertEqual(bank['interest'], daily_interest(1_000_000))
        self.assertEqual(bank['day_exchanged'], 0)
        self.assertEqual(silver_bank.withdraw(state, TW, 400_000, NEXT_DAY), 0)
        self.assertEqual((bank['principal'], state['base']['silver'], bank['day_exchanged']),
                         (600_000, 1_400_000, 400_000))
        self.assertEqual(silver_bank.withdraw(state, TW, 700_000, NEXT_DAY),
                         silver_bank.ERR_SILVER_BANK_LACK)
        bank['day_exchanged'] = TW.get('silver_bank_setting', 1)['day_limit']
        self.assertEqual(silver_bank.withdraw(state, TW, 1, NEXT_DAY),
                         silver_bank.ERR_SILVER_BANK_WITHDRAW_LIMIT)
        bank['day_exchanged'] = 0
        bank['principal'] = 1_000_000
        bank['interest'] = daily_interest(1_000_000)
        self.assertEqual(silver_bank.fetch_interest(state, TW, NEXT_DAY), 0)
        self.assertEqual(bank['interest'], 0)
        self.assertEqual(silver_bank.fetch_interest(state, TW, NEXT_DAY),
                         silver_bank.ERR_SILVER_BANK_INTEREST_ZERO)
        SCHEMA.validate(state)

        limit = TW.get('silver_bank_setting', 1)['day_limit']
        big = character(silver=limit * 2)
        self.assertEqual(silver_bank.deposit(big, TW, limit, NOW), 0)
        self.assertEqual(silver_bank.deposit(big, TW, 1, NOW),
                         silver_bank.ERR_SILVER_BANK_WITHDRAW_LIMIT)
        self.assertEqual(big['base']['silver'], limit)

        multi = character(silver=1_000_000)
        self.assertEqual(silver_bank.deposit(multi, TW, 1_000_000, NOW), 0)
        bank = multi[BANK]
        self.assertTrue(silver_bank.refresh_day(TW, bank, THREE_DAYS))
        self.assertEqual(bank['interest'], 3 * daily_interest(1_000_000))
        self.assertEqual(bank['day_exchanged'], 0)

    def test_jieyuan_fund_open_fetch_interest_lock_and_withdraw(self):
        state = character(silver=5_000_000)
        bank = state[BANK]
        self.assertEqual(silver_bank.jieyuan_fetch_interest(state, TW, NOW),
                         silver_bank.ERR_JIEYUAN_FUND_NOT_OPENED)
        self.assertEqual(silver_bank.jieyuan_set_open(state, TW, 2), silver_bank.INVALID)
        self.assertEqual(silver_bank.jieyuan_set_open(state, TW, True), silver_bank.INVALID)
        self.assertEqual(silver_bank.jieyuan_set_drawwith_lock(state, TW, 2), silver_bank.INVALID)
        self.assertEqual(silver_bank.jieyuan_set_open(state, TW, 1), 0)
        self.assertTrue(bank['open_jieyuan_fund'])
        self.assertEqual(silver_bank.jieyuan_deposit(state, TW, 1_000_000, NOW), 0)
        self.assertEqual((bank['principal_jy'], bank['day_exchanged_jy'], state['base']['silver']),
                         (1_000_000, 1_000_000, 4_000_000))
        self.assertTrue(silver_bank.refresh_day(TW, bank, NEXT_DAY))
        self.assertEqual(bank['interest_jy'], daily_interest(1_000_000))
        self.assertEqual(silver_bank.jieyuan_fetch_interest(state, TW, NEXT_DAY), 0)
        self.assertEqual((bank['interest_jy'], state['base']['silver']),
                         (0, 4_000_000 + daily_interest(1_000_000)))
        self.assertEqual(silver_bank.jieyuan_fetch_interest(state, TW, NEXT_DAY),
                         silver_bank.ERR_JIEYUAN_FUND_NO_INTEREST_TO_FETCH)
        self.assertEqual(silver_bank.jieyuan_set_drawwith_lock(state, TW, 1), 0)
        self.assertEqual(bank['drawwith_lock'], 1)
        self.assertEqual(silver_bank.jieyuan_try_withdraw(state, TW, 100, NEXT_DAY),
                         silver_bank.ERR_JIEYUAN_FUND_WITHDRAW_LIMIT)
        self.assertEqual(silver_bank.jieyuan_set_drawwith_lock(state, TW, 0), 0)
        self.assertEqual(silver_bank.jieyuan_try_withdraw(state, TW, 0, NEXT_DAY),
                         silver_bank.ERR_JIEYUAN_FUND_MONEY_ERR)
        self.assertEqual(silver_bank.jieyuan_try_withdraw(state, TW, 500_000, NEXT_DAY), 0)
        self.assertEqual((bank['principal_jy'], bank['day_exchanged_jy'], state['base']['silver']),
                         (500_000, 500_000, 4_500_000 + daily_interest(1_000_000)))
        self.assertEqual(silver_bank.jieyuan_try_withdraw(state, TW, 600_000, NEXT_DAY),
                         silver_bank.ERR_JIEYUAN_FUND_FUND_NOT_ENOUGH)
        bank['day_exchanged_jy'] = TW.get('jieyuan_fund', 1)['day_limit']
        self.assertEqual(silver_bank.jieyuan_try_withdraw(state, TW, 1, NEXT_DAY),
                         silver_bank.ERR_JIEYUAN_FUND_WITHDRAW_LIMIT)
        bank['day_exchanged_jy'] = 0
        self.assertEqual(silver_bank.jieyuan_set_open(state, TW, 0), 0)
        self.assertEqual(silver_bank.jieyuan_try_withdraw(state, TW, 1, NEXT_DAY),
                         silver_bank.ERR_JIEYUAN_FUND_NOT_OPENED)
        SCHEMA.validate(state)

    def test_level_fund_unlock_single_multi_and_login_rewards(self):
        poor = character(level=60, diamond=100, free_diamond=50)
        before = deepcopy(poor)
        self.assertEqual(welfare.fund_unlock(poor, TW, NOW),
                         (welfare.ERR_LACK_YUANBAO, welfare.EVENT_UNLOCK_FUND))
        self.assertEqual(poor, before)
        self.assertEqual(welfare.fund_level_reward(poor, TW, 1, 40), (welfare.ERR_FUND_NO_BUY, 0))
        self.assertEqual(welfare.fund_level_reward(poor, TW, 0, 40), (welfare.INVALID, 0))
        self.assertEqual(welfare.fund_level_reward(poor, TW, 1, 45), (welfare.INVALID, 0))

        exact = character(level=60, diamond=800, free_diamond=80)
        self.assertEqual(welfare.fund_unlock(exact, TW, NOW), (0, welfare.EVENT_CHARGE_SUCC))
        self.assertEqual((exact['base']['diamond'], exact['base']['free_diamond']), (0, 0))
        self.assertEqual((exact['fund']['fund_type'], exact['fund']['buy_time']), (1, NOW))

        state = character(level=60, diamond=5000)
        self.assertEqual(welfare.fund_unlock(state, TW, NOW), (0, welfare.EVENT_CHARGE_SUCC))
        self.assertEqual(state['base']['diamond'], 4120)
        self.assertEqual(welfare.fund_unlock(state, TW, NOW), (0, welfare.EVENT_UNLOCK_FUND))
        self.assertTrue(state['fund']['reset_fund'])
        self.assertEqual(welfare.fund_unlock(state, TW, NOW), (0, welfare.EVENT_CHARGE_SUCC))
        fund = state['fund']
        self.assertEqual((fund['login_fund'], fund['login_fund_day'], fund['login_fund_day_time']),
                         (True, 1, NOW))
        self.assertEqual(state['base']['diamond'], 3240)
        self.assertEqual(welfare.fund_unlock(state, TW, NOW),
                         (welfare.ERR_FUND_LOGIN_BUY_LIMIT, welfare.EVENT_UNLOCK_FUND))

        self.assertEqual(welfare.fund_level_reward(state, TW, 2, 40), (welfare.ERR_FUND_NO_BUY, 0))
        self.assertEqual(welfare.fund_level_reward(state, TW, 1, 70),
                         (welfare.ERR_FUND_LEVEL_LIMIT, 0))
        self.assertEqual(welfare.fund_level_reward(state, TW, 1, 40), (0, 400))
        self.assertEqual(state['base']['diamond'], 3640)
        self.assertEqual((fund['funds'][40], fund['level_rewards'][40]), (1, 1))
        self.assertEqual(welfare.fund_level_reward(state, TW, 1, 40),
                         (welfare.ERR_FUND_HAS_GET, 0))
        self.assertEqual(welfare.fund_level_reward_multi(state, TW, 1), (0, 900))
        self.assertEqual(state['base']['diamond'], 4540)
        self.assertEqual({tier: fund['funds'][tier] for tier in (40, 50, 60)}, {40: 1, 50: 1, 60: 1})
        self.assertEqual(welfare.fund_level_reward_multi(state, TW, 1),
                         (welfare.ERR_FUND_HAS_GET, 0))

        self.assertEqual(welfare.fund_login_reward(state, TW, 1), (0, 400))
        self.assertEqual(state['base']['diamond'], 4940)
        self.assertEqual((fund['login_fund_reward'][1], fund['login_rewards'][1]), (1, 1))
        self.assertEqual(welfare.fund_login_reward(state, TW, 1),
                         (welfare.ERR_FUND_LOGIN_REWARD_LIMIT, 0))
        self.assertEqual(welfare.fund_login_reward(state, TW, 2),
                         (welfare.ERR_FUND_LOGIN_DAY_LIMIT, 0))
        self.assertEqual(welfare.fund_login_reward(state, TW, 4), (welfare.INVALID, 0))
        self.assertTrue(welfare.tick_login_fund(state, TW, NEXT_DAY))
        self.assertFalse(welfare.tick_login_fund(state, TW, NEXT_DAY + 60))
        self.assertEqual((fund['login_fund_day'], fund['login_fund_day_time']), (2, NEXT_DAY))
        self.assertEqual(welfare.fund_login_reward(state, TW, 2), (0, 400))
        self.assertEqual(welfare.fund_login_reward(state, TW, 3),
                         (welfare.ERR_FUND_LOGIN_DAY_LIMIT, 0))
        self.assertTrue(welfare.tick_login_fund(state, TW, TWO_DAYS))
        self.assertEqual(fund['login_fund_day'], 3)
        self.assertEqual(welfare.fund_login_reward(state, TW, 3), (0, 500))
        self.assertTrue(welfare.tick_login_fund(state, TW, THREE_DAYS))
        self.assertEqual(fund['login_fund_day'], 4)
        # Without a login fund the clock never advances.
        self.assertFalse(welfare.tick_login_fund(character(), TW, NEXT_DAY))
        SCHEMA.validate(state)

        aggressive = character(level=120)
        aggressive['fund'].update(fund_type=2, funds={})
        self.assertEqual(welfare.fund_level_reward(aggressive, TW, 1, 40),
                         (welfare.ERR_FUND_NO_BUY, 0))
        self.assertEqual(welfare.fund_level_reward(aggressive, TW, 2, 40), (0, 320))
        remaining = sum(TW.get('fund_return', tier)['money_2_back_min']
                        for tier in sorted(TW.rows['fund_return']) if tier != 40)
        self.assertEqual(welfare.fund_level_reward_multi(aggressive, TW, 2), (0, remaining))
        self.assertEqual(welfare.fund_level_reward_multi(aggressive, TW, 2),
                         (welfare.ERR_FUND_HAS_GET, 0))

    def test_level_welfare_all_five_stages_age_gate_and_full_bag(self):
        config = TW.get('welfare_newperson_help_config', 1)
        for stage, level in enumerate(config['stage_by_level'], 1):
            state = character(level=level - 1)
            claim = welfare.welfare_reward
            self.assertEqual(claim(state, TW, stage, bound=True),
                             welfare.ERROR_LEVEL_GIFT_LEVEL_NOT_ENOUGH)
            state['base']['level'] = level
            self.assertEqual(claim(state, TW, stage, bound=True, offset_days=6), welfare.INVALID)
            self.assertEqual(claim(state, TW, stage, bound=True), 0)
            for number, amount in TW.get('welfare_newperson_data_config', 7)[f'stage_{stage}_reward']:
                self.assertEqual(count(state, number), amount)
            self.assertEqual(claim(state, TW, stage, bound=True), welfare.ALREADY)
        self.assertEqual(claim(state, TW, 6, bound=True), welfare.INVALID)
        full = character(level=70)
        fill(full)
        before = deepcopy(full)
        self.assertEqual(claim(full, TW, 1, bound=True), day_play.BAG_FULL)
        self.assertEqual(full, before)

    def test_old_gift_and_fund_markers_cannot_be_replayed(self):
        state = character(level=80)
        state['level_gift']['level_free_gifts'][40] = 1
        state['fund'].update(fund_type=1, level_rewards={50: 1}, login_fund=True,
                             login_rewards={1: 1}, login_fund_day=1, login_fund_day_time=int(NOW))
        sync_welfare.initialize(state, TW, NOW)
        self.assertEqual(state['benefit_data']['level_gift_data'][40]['got'], 1)
        owner = SCHEMA.project(state, View.OWNER)['fund']
        self.assertEqual((owner['funds'], owner['login_fund_reward']), ({50: 1}, {1: 1}))
        self.assertEqual(welfare.fund_level_reward(state, TW, 1, 50), (welfare.ERR_FUND_HAS_GET, 0))
        self.assertEqual(welfare.fund_login_reward(state, TW, 1),
                         (welfare.ERR_FUND_LOGIN_REWARD_LIMIT, 0))
        self.assertTrue(welfare.tick_login_fund(state, TW, THREE_DAYS))
        self.assertEqual(state['fund']['login_fund_day'], 2)
        self.assertEqual(state['base']['diamond'], 0)

    def test_legacy_shared_bank_clock_splits_before_first_refresh(self):
        data = {BANK: dict(principal=1_000_000, principal_jy=2_000_000,
                           ts_day_refresh=int(NOW), day_exchanged=100)}
        sync_welfare.initialize(data, TW, NEXT_DAY)
        bank = data[BANK]
        self.assertEqual(bank['ts_day_refresh_jy'], int(NOW))
        self.assertEqual(bank['day_exchanged_jy'], 0)
        bank['ts_day_refresh_jy'] = int(NEXT_DAY)
        bank['day_exchanged_jy'] = 50
        for _ in range(2):
            sync_welfare.initialize(data, TW, NEXT_DAY)
            silver_bank.begin(data, TW, NEXT_DAY)
        self.assertEqual((bank['interest'], bank['interest_jy']), (daily_interest(1_000_000), 0))
        self.assertEqual((bank['day_exchanged'], bank['day_exchanged_jy']), (0, 50))

    def test_bank_legacy_accounts_cross_five_independently_once(self):
        before = int(datetime(2026, 3, 2, 4, 59, 59, tzinfo=day_play.TZ).timestamp())
        data = {'base': {'silver': 0}, BANK: dict(principal=1_000_000, interest=5,
                principal_jy=2_000_000, interest_jy=7, open_jieyuan_fund=True)}
        bank = silver_bank.begin(data, TW, before)
        bank['day_exchanged'] = TW.get('silver_bank_setting', 1)['day_limit']
        self.assertEqual(silver_bank.jieyuan_try_withdraw(data, TW, 1, before), 0)
        self.assertEqual(silver_bank.withdraw(data, TW, 1, before), silver_bank.ERR_SILVER_BANK_WITHDRAW_LIMIT)
        silver_bank.begin(data, TW, before + 1)
        silver_bank.begin(data, TW, before + 1)
        self.assertEqual((bank['interest'], bank['interest_jy']),
                         (5 + daily_interest(1_000_000), 7 + daily_interest(1_999_999)))
        self.assertEqual((bank['day_exchanged'], bank['day_exchanged_jy']), (0, 0))

    def test_treasury_legacy_claims_survive_stale_projection(self):
        state = character(school=2, level=40)
        state['beginner_treasury'].update(rewarded={2: 1}, token_rewarded={1: 1}, integral=10)
        state['beginner_treasury_reward'].update(id_to_reward={2: 0, 8: 1},
                                                token_reward={1: 0}, total_token=10,
                                                current_token=4)
        state['green_hand']['login_count'] = 5
        sync_welfare.initialize(state, TW, NOW)
        sync_welfare.initialize(state, TW, NOW)
        self.assertEqual(state['login_reward']['login_days'], 5)
        self.assertEqual(state['beginner_treasury']['rewarded'], {2: 1, 8: 1})
        self.assertEqual(state['beginner_treasury_reward']['id_to_reward'], {2: 1, 8: 1})
        self.assertEqual(state['beginner_treasury_reward']['current_token'], 4)
        self.assertEqual(beginner_treasury.get_token_reward(state, TW, 1, bound=True),
                         (beginner_treasury.ERR_HAS_GET_TOKEN_REWARD, {}))
        self.assertEqual(beginner_treasury.get_reward(state, TW, 2, bound=True),
                         (beginner_treasury.ERR_HAS_GET, {}))

    def test_old_fetch_completion_marker_is_not_reward_evidence(self):
        state = character(school=2, level=40)
        state['beginner_treasury']['tasks'][2] = 2
        before = deepcopy(state)
        self.assertEqual(beginner_treasury.get_reward(state, TW, 2, bound=True),
                         (beginner_treasury.ERR_NOT_FINISH_TASK, {}))
        self.assertEqual(beginner_treasury.get_all_reward(state, TW, bound=True),
                         (beginner_treasury.ERR_HAS_ALL_GET, {}))
        self.assertEqual(state, before)

    def test_beginner_treasury_fetch_claim_all_and_token_tiers(self):
        early = character(school=1, level=3)
        self.assertEqual(beginner_treasury.fetch_task(early, TW, 1),
                         (beginner_treasury.ERR_NOT_XIN_SHOU_TASK, {}))
        wrong_school = character(school=2, level=4)
        self.assertEqual(beginner_treasury.fetch_task(wrong_school, TW, 1),
                         (beginner_treasury.ERR_NOT_XIN_SHOU_TASK, {}))
        self.assertEqual(beginner_treasury.fetch_task(wrong_school, TW, 32),
                         (beginner_treasury.ERR_NOT_XIN_SHOU_TASK, {}))
        self.assertEqual(beginner_treasury.fetch_task(wrong_school, TW, 999),
                         (beginner_treasury.ERR_NOT_XIN_SHOU_TASK, {}))
        self.assertEqual(beginner_treasury.get_reward(wrong_school, TW, 999, bound=True),
                         (beginner_treasury.ERR_NOT_XIN_SHOU_TASK, {}))
        # The adventure trigger level_change (20, 200) lifts task 32's level gate.
        at_20 = character(school=2, level=20)
        self.assertEqual(beginner_treasury.fetch_task(at_20, TW, 32),
                         (0, {'idx': 32, 'task_no': 16824}))

        state = character(school=2, level=10)
        self.assertEqual(beginner_treasury.fetch_task(state, TW, 2),
                         (0, {'idx': 2, 'task_no': 8061}))
        self.assertEqual(beginner_treasury.fetch_task(state, TW, 2),
                         (beginner_treasury.ERR_TASK_HAS_BEEN_FETCH, {}))
        self.assertEqual(beginner_treasury.fetch_task(state, TW, 1),
                         (beginner_treasury.ERR_NOT_XIN_SHOU_TASK, {}))
        self.assertEqual(beginner_treasury.fetch_task(state, TW, 8),
                         (0, {'idx': 8, 'task_no': 16004}))
        self.assertEqual(beginner_treasury.get_reward(state, TW, 12, bound=True),
                         (beginner_treasury.ERR_NOT_FINISH_TASK, {}))
        self.assertEqual(beginner_treasury.get_reward(state, TW, 2, bound=True),
                         (beginner_treasury.ERR_NOT_FINISH_TASK, {}))
        self.assertEqual(beginner_treasury.get_all_reward(state, TW, bound=True),
                         (beginner_treasury.ERR_HAS_ALL_GET, {}))
        state['tasks_finish_map'] = {8065: True, 16004: True}
        self.assertEqual(beginner_treasury.get_reward(state, TW, 2, bound=True),
                         (0, {'idx': 2, 'gain': 5}))
        self.assertEqual(state['beginner_treasury']['integral'], 5)
        self.assertEqual(state['beginner_treasury']['rewarded'], {2: 1})
        self.assertEqual(beginner_treasury.get_reward(state, TW, 2, bound=True),
                         (beginner_treasury.ERR_HAS_GET, {}))
        self.assertEqual(beginner_treasury.fetch_task(state, TW, 2),
                         (beginner_treasury.ERR_HAS_GET, {}))
        self.assertEqual(beginner_treasury.get_all_reward(state, TW, bound=True),
                         (0, {'ids': [8], 'gain': 5}))
        self.assertEqual(state['beginner_treasury']['integral'], 10)
        self.assertEqual(state['beginner_treasury']['rewarded'], {2: 1, 8: 1})
        self.assertEqual(beginner_treasury.get_all_reward(state, TW, bound=True),
                         (beginner_treasury.ERR_HAS_ALL_GET, {}))

        # Each reviewed exclusion group has one task per school, so a regular
        # character can only reach the guard with a pre-existing marker for a
        # sibling task (e.g. legacy state). It must still fail closed.
        grouped = character(school=2, level=19)
        self.assertEqual(beginner_treasury.fetch_task(grouped, TW, 2),
                         (0, {'idx': 2, 'task_no': 8061}))
        self.assertEqual(beginner_treasury.fetch_task(grouped, TW, 12),
                         (0, {'idx': 12, 'task_no': 8052}))
        grouped['tasks_finish_map'] = {8065: True}
        grouped['adventure'] = {'finished': {345: int(NOW)}}
        self.assertEqual(beginner_treasury.get_reward(grouped, TW, 2, bound=True),
                         (0, {'idx': 2, 'gain': 5}))
        self.assertEqual(beginner_treasury.get_all_reward(grouped, TW, bound=True),
                         (0, {'ids': [12], 'gain': 5}))
        self.assertEqual(grouped['beginner_treasury']['integral'], 10)
        conflict = character(school=2, level=10)
        conflict['beginner_treasury']['tasks'] = {1: 2}
        self.assertEqual(beginner_treasury.fetch_task(conflict, TW, 2),
                         (beginner_treasury.ERR_HAS_TASK, {}))
        conflict['beginner_treasury']['rewarded'] = {1: 1}
        conflict['beginner_treasury']['tasks'] = {2: 2}
        self.assertEqual(beginner_treasury.get_reward(conflict, TW, 2, bound=True),
                         (beginner_treasury.ERR_HAS_GET, {}))
        self.assertEqual(beginner_treasury.get_all_reward(conflict, TW, bound=True),
                         (beginner_treasury.ERR_HAS_ALL_GET, {}))

        # The main task history is a read-only finished signal.
        mapped = character(school=1, level=4)
        mapped['tasks_finish_map'] = {8022: True}
        self.assertEqual(beginner_treasury.get_reward(mapped, TW, 1, bound=True),
                         (0, {'idx': 1, 'gain': 5}))
        self.assertEqual(mapped['tasks_finish_map'], {8022: True})
        self.assertEqual(mapped['beginner_treasury']['tasks'], {})

        # Token tiers pay once and roll back on a full bag.
        self.assertEqual(beginner_treasury.get_token_reward(state, TW, 2, bound=True),
                         (beginner_treasury.ERR_NOT_ENOUGH_TOKEN, {}))
        self.assertEqual(beginner_treasury.get_token_reward(state, TW, 6, bound=True),
                         (beginner_treasury.INVALID, {}))
        self.assertEqual(beginner_treasury.get_token_reward(state, TW, 1, bound=True),
                         (0, {'reward_id': 1, 'reward_no': 508796}))
        self.assertEqual(count(state, 508796), 1)
        self.assertEqual(state['beginner_treasury']['token_rewarded'], {1: 1})
        self.assertEqual(beginner_treasury.get_token_reward(state, TW, 1, bound=True),
                         (beginner_treasury.ERR_HAS_GET_TOKEN_REWARD, {}))
        full = character(school=2, level=10)
        full['beginner_treasury']['integral'] = 10
        fill(full)
        before = deepcopy(full)
        self.assertEqual(beginner_treasury.get_token_reward(full, TW, 1, bound=True),
                         (day_play.BAG_FULL, {}))
        self.assertEqual(full, before)
        owner = SCHEMA.project(state, View.OWNER)['beginner_treasury_reward']
        self.assertEqual(owner['total_token'], 10)
        self.assertEqual(owner['current_token'], 10)
        self.assertEqual(owner['token_reward'], {1: 1})
        self.assertEqual(owner['id_to_reward'], {2: 1, 8: 1})
        SCHEMA.validate(state)

    def test_green_hand_task_gates_and_progress(self):
        state = character(level=40)
        claim = beginner_treasury.green_hand_receive
        self.assertEqual(claim(state, TW, 1, 3, 105055, bound=True)[0], 4)
        self.assertEqual(claim(state, TW, 2, 3, 105055, bound=True)[0], 2)
        self.assertEqual(claim(state, TW, 1, 3, 105056, bound=True)[0], 2)
        self.assertEqual(claim(state, TW, 1, 0, 105043, bound=True)[0], 3)
        state['identity'] = {'new_identity': 1}
        self.assertEqual(claim(state, TW, 1, 3, 105055, bound=True)[0], 0)
        self.assertEqual(claim(state, TW, 1, 3, 105055, bound=True)[0], 4)
        self.assertEqual(stacks(state, 304001), [(1, 3)])
        self.assertEqual(state['green_hand']['task_stage'][1]['task'][3]['status'], 3)
        state['base']['level'] = 45
        self.assertEqual(claim(state, TW, 2, 0, 105044, bound=True)[0], 3)
        sync_welfare.initialize(state, TW, THREE_DAYS)
        sync_welfare.initialize(state, TW, THREE_DAYS + 60)
        self.assertEqual(state['login_reward']['login_days'], 2)
        self.assertIn(2, state['green_hand']['task_stage'])

    def test_green_hand_receive_once_unknown_ids_and_rollback(self):
        state = character(level=40)
        for item in state['green_hand']['task_stage'][1]['task'].values():
            item['status'] = beginner_treasury.FINISHED
        self.assertEqual(beginner_treasury.green_hand_receive(state, TW, 1, 0, 105043, bound=True),
                         (0, {'stage_no': 1, 'task_no': 0, 'reward_no': 105043}))
        expected = day_play.roll(TW, 105043, 40)
        for number, amount in expected.items():
            real, bind = day_play.split_bound(number, TW)
            self.assertEqual(stacks(state, real), [(bind, amount)], number)
        self.assertEqual(state['green_hand']['received'], {105043: 1})
        self.assertEqual(beginner_treasury.green_hand_receive(state, TW, 1, 0, 105043, bound=True),
                         (beginner_treasury.GREEN_HAND_ALREADY, {}))
        before = deepcopy(state)
        self.assertEqual(beginner_treasury.green_hand_receive(state, TW, 1, 0, 105237, bound=True),
                         (beginner_treasury.GREEN_HAND_NOT_EXIST, {}))
        self.assertEqual(state, before)
        full = character(level=45)
        sync_welfare.initialize(full, TW, NEXT_DAY)
        full['green_hand']['task_stage'][2]['stage_status'] = beginner_treasury.FINISHED
        fill(full)
        before = deepcopy(full)
        self.assertEqual(beginner_treasury.green_hand_receive(full, TW, 2, 0, 105044, bound=True),
                         (day_play.BAG_FULL, {}))
        self.assertEqual(full, before)
        SCHEMA.validate(state)


class Harness:
    """One disposable character behind the real handlers and SQLite checkpoints."""
    def __init__(self, path, *, tw=TW, schema=SCHEMA, state=None):
        self.path, self.tw, self.schema = path, tw, schema
        self.defaults = state or character()
        self.registry = Registry(catalog=RPCS)
        self.gaps, self.sent = [], []
        self.open()

    def open(self):
        self.db = Checkpoints(self.path).__enter__()
        properties = self.db.load(ENTITY, GUID, self.schema, 1, deepcopy(self.defaults))
        self.app = SimpleNamespace(world=self, db=self, gaps=self)
        self.session = SimpleNamespace(app=self.app, entity=SimpleNamespace(guid=GUID),
                                       state='IN_GAME', reply=self.reply)
        self.player = SimpleNamespace(session=self.session, lock=asyncio.Lock(), pending=False,
                                      actor=SimpleNamespace(guid=GUID, properties=properties))
        self.players = {GUID: self.player}

    def relog(self):
        self.db.__exit__()
        self.open()

    def state(self, view=View.STORE):
        return self.player.actor.properties.snapshot(view)

    async def change_locked(self, player, operation, mutate):
        assert player.lock.locked()
        properties = player.actor.properties
        draft = properties.fork()
        receipt = self.db.execute(ENTITY, draft, operation, mutate)
        properties.publish(draft)
        return receipt

    async def server_event(self, operation, mutate):
        async with self.player.lock:
            def apply(state):
                mutate(state)
                return operation.encode()
            await self.delivered(await self.change_locked(self.player, operation, apply))

    async def flush_owner(self, player):
        assert player.lock.locked()

    async def delivered(self, receipt):
        self.db.delivered(receipt)

    def record(self, category, subject, reason, *, session=None):
        self.gaps.append((subject, reason))

    async def reply(self, name, *args):
        assert 'S2C' in RPCS.get(calculate_rpc_index(name)).directions
        self.sent.append((name, decode_args(encode_args(args))[0]))

    async def call(self, name, *args):
        self.sent.clear()
        wire = decode_args(encode_args(args))[0]
        await self.registry.current.by_name[name].handler(self.session, name, wire)
        return list(self.sent)


class Protocol(unittest.IsolatedAsyncioTestCase):
    def harness(self, state=None, **kwargs):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        harness = Harness(Path(temp.name) / 'welfare.db', state=state, **kwargs)
        self.addCleanup(lambda: harness.db.__exit__())
        return harness

    async def test_level_gift_rpc_levels_duplicates_full_bag_and_shared_marker(self):
        low = self.harness(character(level=39))
        self.assertEqual(await low.call('get_level_gift_bag', 40),
                         [('rpc_get_level_gift', [welfare.ERROR_LEVEL_GIFT_LEVEL_NOT_ENOUGH, {}])])
        self.assertEqual(await low.call('get_level_gift_bag', 41),
                         [('rpc_get_level_gift', [welfare.ERROR_LEVEL_GIFT_NO_LEVEL_FREE_REWARD, {}])])

        game = self.harness(character(level=40))
        self.assertEqual(await game.call('get_level_gift_bag', 40),
                         [('rpc_get_level_gift', [0, {}])])
        state = game.state()
        self.assertEqual(state['benefit_data']['level_gift_data'][40]['got'], 1)
        self.assertEqual(state['level_gift']['level_free_gifts'][40], 1)
        held = state[NORMAL_BAG]
        self.assertEqual(await game.call('get_level_gift_bag', 40),
                         [('rpc_get_level_gift', [welfare.ERROR_LEVEL_GIFT_ALREADY_GET, {}])])
        self.assertEqual(game.state()[NORMAL_BAG], held)
        game.relog()
        self.assertEqual(game.state()['benefit_data']['level_gift_data'][40]['got'], 1)

        free = self.harness(character(level=50))
        self.assertEqual(await free.call('rpc_level_gift_get_free_gift', 50),
                         [('level_gift_do_event', [{'err_code': 0, 'event': b'get_free_gift',
                                                    'back_data': {'level': 50}}])])
        self.assertEqual(free.state()['level_gift']['level_free_gifts'][50], 1)
        self.assertEqual(await free.call('rpc_level_gift_get_free_gift', 50),
                         [('level_gift_do_event', [{'err_code': welfare.ERROR_LEVEL_GIFT_ALREADY_GET,
                                                    'event': b'get_free_gift', 'back_data': {}}])])
        self.assertEqual(await free.call('get_level_gift_bag', 50),
                         [('rpc_get_level_gift', [welfare.ERROR_LEVEL_GIFT_ALREADY_GET, {}])])
        self.assertEqual(await free.call('rpc_level_gift_get_free_gift', 60),
                         [('level_gift_do_event', [{'err_code': welfare.ERROR_LEVEL_GIFT_LEVEL_NOT_ENOUGH,
                                                    'event': b'get_free_gift', 'back_data': {}}])])

        full = self.harness(character(level=40))
        await full.server_event('fill', lambda state: fill(state))
        before = full.state()
        self.assertEqual(await full.call('get_level_gift_bag', 40),
                         [('rpc_get_level_gift', [day_play.BAG_FULL, {}])])
        self.assertEqual(full.state(), before)
        self.assertEqual(full.state()['benefit_data']['level_gift_data'][40]['got'], 0)

    async def test_fund_rpc_unlock_claim_multi_login_and_relog(self):
        poor = self.harness(character(level=60, diamond=0, free_diamond=0))
        self.assertEqual(await poor.call('fund_unlock_fund'),
                         [('fund_do_event', [{'event': 4, 'errcode': welfare.ERR_LACK_YUANBAO,
                                              'data': {}}])])
        self.assertEqual(poor.state()['fund']['fund_type'], 0)

        game = self.harness(character(level=60, diamond=5000))
        self.assertEqual(await game.call('fund_get_level_reward', 1, 40),
                         [('fund_do_event', [{'event': 1, 'errcode': welfare.ERR_FUND_NO_BUY,
                                              'data': {}}])])
        self.assertEqual(await game.call('fund_unlock_fund'),
                         [('fund_do_event', [{'event': 3, 'errcode': 0, 'data': {}}])])
        self.assertEqual((game.state()['fund']['fund_type'], game.state()['base']['diamond']),
                         (1, 4120))
        self.assertEqual(await game.call('fund_unlock_fund'),
                         [('fund_do_event', [{'event': 4, 'errcode': 0, 'data': {}}])])
        self.assertTrue(game.state()['fund']['reset_fund'])
        self.assertEqual(await game.call('fund_unlock_fund'),
                         [('fund_do_event', [{'event': 3, 'errcode': 0, 'data': {}}])])
        self.assertTrue(game.state()['fund']['login_fund'])
        self.assertEqual(game.state()['base']['diamond'], 3240)
        self.assertEqual(await game.call('fund_unlock_fund'),
                         [('fund_do_event', [{'event': 4,
                                              'errcode': welfare.ERR_FUND_LOGIN_BUY_LIMIT,
                                              'data': {}}])])

        self.assertEqual(await game.call('fund_get_level_reward', 1, 40),
                         [('fund_do_event', [{'event': 1, 'errcode': 0,
                                              'data': {'return_money': 400}}])])
        self.assertEqual(await game.call('fund_get_level_reward', 1, 40),
                         [('fund_do_event', [{'event': 1, 'errcode': welfare.ERR_FUND_HAS_GET,
                                              'data': {}}])])
        self.assertEqual(await game.call('fund_get_level_reward', 1, 70),
                         [('fund_do_event', [{'event': 1, 'errcode': welfare.ERR_FUND_LEVEL_LIMIT,
                                              'data': {}}])])
        self.assertEqual(await game.call('fund_get_level_reward_multi', 1),
                         [('fund_do_event', [{'event': 2, 'errcode': 0,
                                              'data': {'return_money': 900}}])])
        self.assertEqual(await game.call('fund_get_level_reward_multi', 1),
                         [('fund_do_event', [{'event': 1, 'errcode': welfare.ERR_FUND_HAS_GET,
                                              'data': {}}])])
        self.assertEqual(await game.call('fund_get_login_reward', 1),
                         [('fund_do_event', [{'event': 6, 'errcode': 0,
                                              'data': {'return_money': 400}}])])
        self.assertEqual(await game.call('fund_get_login_reward', 1),
                         [('fund_do_event', [{'event': 6,
                                              'errcode': welfare.ERR_FUND_LOGIN_REWARD_LIMIT,
                                              'data': {}}])])
        self.assertEqual(await game.call('fund_get_login_reward', 2),
                         [('fund_do_event', [{'event': 6,
                                              'errcode': welfare.ERR_FUND_LOGIN_DAY_LIMIT,
                                              'data': {}}])])

        saved = game.state()
        self.assertEqual(saved['base']['diamond'], 4940)
        game.relog()
        self.assertEqual(game.state(), saved)
        self.assertEqual(await game.call('fund_get_level_reward', 1, 50),
                         [('fund_do_event', [{'event': 1, 'errcode': welfare.ERR_FUND_HAS_GET,
                                              'data': {}}])])

    async def test_silver_bank_and_jieyuan_rpc(self):
        game = self.harness(character(silver=5_000_000))
        self.assertEqual(await game.call('silver_bank_deposit', 0), [])
        self.assertEqual(game.gaps[-1], ('silver_bank_deposit', 'invalid_argument'))
        self.assertEqual(await game.call('silver_bank_deposit', 1_000_000),
                         [('rpc_silver_bank', [b'deposit', 0, {'money': 1_000_000}])])
        self.assertEqual(await game.call('silver_bank_deposit', 10_000_000),
                         [('rpc_silver_bank', [b'deposit', silver_bank.ERR_SILVER_BANK_LACK, {}])])
        self.assertEqual(await game.call('silver_bank_fetch_interest'),
                         [('rpc_silver_bank', [b'fetch_interest',
                                               silver_bank.ERR_SILVER_BANK_INTEREST_ZERO, {}])])
        self.assertEqual(await game.call('silver_bank_withdraw', 400_000),
                         [('rpc_silver_bank', [b'withdraw', 0, {'money': 400_000}])])
        self.assertEqual(await game.call('silver_bank_withdraw', 2_000_000),
                         [('rpc_silver_bank', [b'withdraw', silver_bank.ERR_SILVER_BANK_LACK, {}])])
        state = game.state()
        self.assertEqual((state[BANK]['principal'], state[BANK]['day_exchanged'],
                          state['base']['silver']), (600_000, 1_400_000, 4_400_000))

        stamp = int(datetime(2026, 3, 2, 12, tzinfo=day_play.TZ).timestamp())

        def age(state):
            state[BANK]['ts_day_refresh'] = stamp

        await game.server_event('age', age)
        days = (day_play.game_day(TW, time.time()) - day_play.game_day(TW, stamp)).days
        self.assertGreaterEqual(days, 1)
        before = game.state()
        expected = before['base']['silver'] + days * daily_interest(before[BANK]['principal'])
        self.assertEqual(await game.call('silver_bank_fetch_interest'),
                         [('rpc_silver_bank', [b'fetch_interest', 0, {}])])
        after = game.state()
        self.assertEqual((after[BANK]['interest'], after[BANK]['day_exchanged'],
                          after['base']['silver']), (0, 0, expected))
        self.assertEqual(await game.call('silver_bank_fetch_interest'),
                         [('rpc_silver_bank', [b'fetch_interest',
                                               silver_bank.ERR_SILVER_BANK_INTEREST_ZERO, {}])])

        self.assertEqual(await game.call('jieyuan_fund_fetch_interest'),
                         [('rpc_jieyuan_fund_back', [
                             {'event': b'jieyuan_fund_fetch_interest',
                              'errcode': silver_bank.ERR_JIEYUAN_FUND_NOT_OPENED,
                              'data': {}}])])
        self.assertEqual(await game.call('jieyuan_fund_set_open', 1),
                         [('rpc_jieyuan_fund_back', [{'event': b'jieyuan_fund_set_open',
                                                      'errcode': 0, 'data': {}}])])
        self.assertTrue(game.state()[BANK]['open_jieyuan_fund'])
        self.assertEqual(await game.call('jieyuan_fund_set_drawwith_lock', 1),
                         [('rpc_jieyuan_fund_back', [{'event': b'jieyuan_fund_set_drawwith_lock',
                                                      'errcode': 0, 'data': {}}])])
        self.assertEqual(game.state()[BANK]['drawwith_lock'], 1)

        def seed(state):
            state[BANK].update(principal_jy=1_000_000, interest_jy=82)

        await game.server_event('seed', seed)
        silver = game.state()['base']['silver']
        self.assertEqual(await game.call('jieyuan_fund_fetch_interest'),
                         [('rpc_jieyuan_fund_back', [{'event': b'jieyuan_fund_fetch_interest',
                                                      'errcode': 0, 'data': {}}])])
        state = game.state()
        self.assertEqual((state[BANK]['interest_jy'], state['base']['silver']), (0, silver + 82))
        self.assertEqual(await game.call('jieyuan_fund_fetch_interest'),
                         [('rpc_jieyuan_fund_back', [
                             {'event': b'jieyuan_fund_fetch_interest',
                              'errcode': silver_bank.ERR_JIEYUAN_FUND_NO_INTEREST_TO_FETCH,
                              'data': {}}])])
        self.assertEqual(await game.call('jieyuan_fund_try_withdraw', 100),
                         [('rpc_jieyuan_fund_back', [
                             {'event': b'jieyuan_fund_try_withdraw',
                              'errcode': silver_bank.ERR_JIEYUAN_FUND_WITHDRAW_LIMIT,
                              'data': {}}])])
        self.assertEqual(await game.call('jieyuan_fund_set_drawwith_lock', 0),
                         [('rpc_jieyuan_fund_back', [{'event': b'jieyuan_fund_set_drawwith_lock',
                                                      'errcode': 0, 'data': {}}])])
        self.assertEqual(await game.call('jieyuan_fund_try_withdraw', 100),
                         [('rpc_jieyuan_fund_back', [{'event': b'jieyuan_fund_try_withdraw',
                                                      'errcode': 0, 'data': {'money': 100}}])])
        self.assertEqual(await game.call('jieyuan_fund_try_withdraw', 2_000_000),
                         [('rpc_jieyuan_fund_back', [
                             {'event': b'jieyuan_fund_try_withdraw',
                              'errcode': silver_bank.ERR_JIEYUAN_FUND_FUND_NOT_ENOUGH,
                              'data': {}}])])
        end = game.state()
        self.assertEqual(end[BANK]['principal_jy'], 999_900)
        self.assertEqual(end[BANK]['day_exchanged_jy'], 100)
        self.assertEqual(end[BANK]['day_exchanged'], 0)
        self.assertEqual(end['base']['silver'], silver + 82 + 100)
        game.relog()
        self.assertEqual(game.state(), end)

    async def test_base_welfare_reward_and_premerge_fail_closed(self):
        game = self.harness(character(level=70))
        self.assertEqual(await game.call('base_get_welfare_reward', 1),
                         [('base_get_welfare_reward_back', [0, {}])])
        self.assertFalse(game.gaps)
        self.assertEqual(count(game.state(), 310001), 2)
        self.assertEqual(game.state()['base']['welfare_reward'], {1: 1})
        self.assertEqual(await game.call('base_get_welfare_reward', 1),
                         [('base_get_welfare_reward_back', [welfare.ALREADY, {}])])
        self.assertEqual(await game.call('base_get_welfare_reward', 6),
                         [('base_get_welfare_reward_back', [welfare.INVALID, {}])])

        pre_state = dict(base=dict(level=60, school=1, silver=1000, diamond=0, free_diamond=0),
                         normal_stuffs_data={'capacity': 40})
        daily.initialize(pre_state, TW)
        pre = self.harness(pre_state, schema=PRE_SCHEMA)
        for name, args, reason in (
                ('base_get_welfare_reward', (1,), 'welfare_roots_not_integrated'),
                ('silver_bank_deposit', (10,), 'welfare_roots_not_integrated'),
                ('get_level_gift_bag', (40,), 'daily_roots_not_integrated'),
                ('fund_get_level_reward', (1, 40), 'daily_roots_not_integrated'),
                ('rpc_beginner_treasury_fetch_task', (1,), 'daily_roots_not_integrated')):
            pre.gaps.clear()
            self.assertEqual(await pre.call(name, *args), [], name)
            self.assertEqual(pre.gaps, [(name, reason)], name)

    async def test_beginner_treasury_rpc_flow_and_token_rollback(self):
        game = self.harness(character(school=2, level=10))
        self.assertEqual(await game.call('rpc_beginner_treasury_fetch_task', 2),
                         [('rpc_beginner_treasury_do_event',
                           [4, 0, {'idx': 2, 'task_no': 8061}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_fetch_task', 2),
                         [('rpc_beginner_treasury_do_event', [4, 157257, {}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_fetch_task', 1),
                         [('rpc_beginner_treasury_do_event',
                           [4, beginner_treasury.ERR_NOT_XIN_SHOU_TASK, {}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_fetch_task', 8),
                         [('rpc_beginner_treasury_do_event',
                           [4, 0, {'idx': 8, 'task_no': 16004}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_get_reward', 2),
                         [('rpc_beginner_treasury_do_event', [1, 157248, {}])])
        await game.server_event('complete', lambda data: data.update(tasks_finish_map={8065: True, 16004: True}))
        self.assertEqual(await game.call('rpc_beginner_treasury_get_reward', 2),
                         [('rpc_beginner_treasury_do_event', [1, 0, {'idx': 2, 'gain': 5}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_get_reward', 2),
                         [('rpc_beginner_treasury_do_event',
                           [1, beginner_treasury.ERR_HAS_GET, {}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_get_reward', 12),
                         [('rpc_beginner_treasury_do_event',
                           [1, beginner_treasury.ERR_NOT_FINISH_TASK, {}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_get_all_reward'),
                         [('rpc_beginner_treasury_do_event', [2, 0, {'ids': [8], 'gain': 5}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_get_all_reward'),
                         [('rpc_beginner_treasury_do_event',
                           [2, beginner_treasury.ERR_HAS_ALL_GET, {}])])
        state = game.state()
        self.assertEqual(state['beginner_treasury']['integral'], 10)
        self.assertEqual(await game.call('rpc_beginner_treasury_get_token_reward', 1),
                         [('rpc_beginner_treasury_do_event',
                           [3, 0, {'reward_id': 1, 'reward_no': 508796}])])
        self.assertEqual(count(game.state(), 508796), 1)
        self.assertEqual(await game.call('rpc_beginner_treasury_get_token_reward', 1),
                         [('rpc_beginner_treasury_do_event',
                           [3, beginner_treasury.ERR_HAS_GET_TOKEN_REWARD, {}])])
        self.assertEqual(await game.call('rpc_beginner_treasury_get_token_reward', 2),
                         [('rpc_beginner_treasury_do_event',
                           [3, beginner_treasury.ERR_NOT_ENOUGH_TOKEN, {}])])
        game.relog()
        self.assertEqual(game.state()['beginner_treasury']['rewarded'], {2: 1, 8: 1})
        self.assertEqual(game.state()['beginner_treasury']['token_rewarded'], {1: 1})

        full = self.harness(character(school=2, level=10))

        def seed(state):
            state['beginner_treasury']['integral'] = 10
            fill(state)

        await full.server_event('seed', seed)
        before = full.state()
        self.assertEqual(await full.call('rpc_beginner_treasury_get_token_reward', 1),
                         [('rpc_beginner_treasury_do_event', [3, day_play.BAG_FULL, {}])])
        self.assertEqual(full.state(), before)

    async def test_green_hand_rpc_receive_duplicate_unknown_and_rollback(self):
        state = character(level=40)
        state['green_hand']['task_stage'][1]['stage_status'] = beginner_treasury.FINISHED
        game = self.harness(state)
        self.assertEqual(await game.call('rpc_green_hand_reward_receive_by_no', 1, 0, 105043),
                         [('do_green_hand_event', [b'e_green_hand_reward',
                                                   {'stage_no': 1, 'task_no': 0,
                                                    'reward_no': 105043, 'errcode': 0}])])
        expected = day_play.roll(TW, 105043, 40)
        for number, amount in expected.items():
            real, bind = day_play.split_bound(number, TW)
            self.assertEqual(stacks(game.state(), real), [(bind, amount)], number)
        self.assertEqual(await game.call('rpc_green_hand_reward_receive_by_no', 1, 0, 105043),
                         [('do_green_hand_event', [b'e_green_hand_reward',
                                                   {'errcode': beginner_treasury.GREEN_HAND_ALREADY}])])
        before = game.state()
        self.assertEqual(await game.call('rpc_green_hand_reward_receive_by_no', 1, 0, 105237),
                         [('do_green_hand_event', [b'e_green_hand_reward',
                                                   {'errcode': beginner_treasury.GREEN_HAND_NOT_EXIST}])])
        self.assertFalse(game.gaps)
        self.assertEqual(game.state(), before)

        state = character(level=45)
        sync_welfare.initialize(state, TW, NEXT_DAY)
        state['green_hand']['task_stage'][2]['stage_status'] = beginner_treasury.FINISHED
        full = self.harness(state)
        await full.server_event('fill', lambda state: fill(state))
        before = full.state()
        self.assertEqual(await full.call('rpc_green_hand_reward_receive_by_no', 2, 0, 105044),
                         [('do_green_hand_event', [b'e_green_hand_reward',
                                                   {'errcode': day_play.BAG_FULL}])])
        self.assertEqual(full.state(), before)
        self.assertEqual(full.state()['green_hand']['received'], {})

    async def test_invalid_arguments_fail_closed_without_mutation(self):
        game = self.harness(character(level=60, silver=100))
        cases = [
            ('get_level_gift_bag', (0,)),
            ('get_level_gift_bag', (-1,)),
            ('get_level_gift_bag', ('40',)),
            ('get_level_gift_bag', (2**31,)),
            ('get_level_gift_bag', (40, 41)),
            ('rpc_level_gift_get_free_gift', (0,)),
            ('fund_get_level_reward', (-1, 40)),
            ('fund_get_level_reward', (1, 2**31)),
            ('fund_get_level_reward_multi', (-1,)),
            ('fund_get_login_reward', (0,)),
            ('silver_bank_deposit', (0,)),
            ('silver_bank_deposit', (-5,)),
            ('silver_bank_withdraw', (0,)),
            ('silver_bank_withdraw', ('1',)),
            ('jieyuan_fund_try_withdraw', (0,)),
            ('jieyuan_fund_set_open', (2,)),
            ('jieyuan_fund_set_open', (-1,)),
            ('jieyuan_fund_set_drawwith_lock', (2,)),
            ('base_get_welfare_reward', (0,)),
            ('rpc_beginner_treasury_fetch_task', (0,)),
            ('rpc_beginner_treasury_get_reward', (-2,)),
            ('rpc_beginner_treasury_get_token_reward', (0,)),
            ('rpc_green_hand_reward_receive_by_no', (1, 0, 0)),
            ('rpc_green_hand_reward_receive_by_no', (-1, 0, 105043)),
            ('rpc_green_hand_reward_receive_by_no', (1, 0, 105043, 1)),
        ]
        for name, args in cases:
            game.gaps.clear()
            before = game.state()
            self.assertEqual(await game.call(name, *args), [], (name, args))
            self.assertEqual(game.gaps, [(name, 'invalid_argument')], (name, args))
            self.assertEqual(game.state(), before, (name, args))
        # Zero-argument routes still refuse extra arguments.
        for name in ('fund_unlock_fund', 'silver_bank_fetch_interest',
                     'jieyuan_fund_fetch_interest', 'rpc_beginner_treasury_get_all_reward'):
            game.gaps.clear()
            self.assertEqual(await game.call(name, 1), [], name)
            self.assertEqual(game.gaps, [(name, 'invalid_argument')], name)


if __name__ == '__main__':
    unittest.main()
