"""TW 63.1.1.79 server-only draft. No client, existing saves or external traffic."""
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch

from hjyy.services import (chamber, day_play, economy_core as core, equip_growth, equip_upgrade,
                           money_exchange as money, new_identity, p8_achieve_book as book,
                           p10_fuben_shop as fuben, p12_festival_rules as festival, shop, trade,
                           xingdang_growth)
from hjyy.services.outfits import item_view
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import mall, p10_fuben_shop


def stamp(year, month, day):
    return int(datetime(year, month, day, 5, tzinfo=core.TZ).timestamp())


EDGE = stamp(2029, 1, 1)  # Monday, TW daily/weekly/monthly boundary
BEFORE = EDGE - 1
EARLIER = stamp(2028, 11, 1)


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def test_taipei_year_week_and_leap_month(self):
        self.assertEqual(self.tw.get('refresh_config', 1)['default_refresh_time'], (5, 0, 0))
        for period in (core.DAY, core.WEEK, core.MONTH):
            self.assertEqual(core.next_reset(self.tw, BEFORE, period), EDGE)
            self.assertFalse(core.expired(self.tw, BEFORE, EARLIER, period))
            self.assertFalse(core.expired(self.tw, BEFORE, BEFORE, period))
            self.assertTrue(core.expired(self.tw, BEFORE, EDGE, period))
        self.assertIsNone(core.next_reset(self.tw, BEFORE, core.PERMANENT))
        self.assertFalse(core.expired(self.tw, EARLIER, EDGE, core.PERMANENT))
        self.assertEqual(core.next_reset(self.tw, stamp(2028, 2, 29), core.MONTH), stamp(2028, 3, 1))
        self.assertEqual(new_identity.next_week(self.tw, EDGE), stamp(2029, 1, 8))

    def test_npc_record_and_login_keep_the_highest_observed_stamp(self):
        state = {}
        for no in (197, 2158, 1485, 847):  # npcshop_items daily, weekly, monthly, lifetime
            shop.record_purchase(state, no, 1, BEFORE)
            shop.record_purchase(state, no, 2, EARLIER)
        for now in (EARLIER, BEFORE):
            shop.refresh_shop(state, self.tw, now)
            for no in (197, 2158, 1485, 847):
                self.assertEqual(state[shop.SHOP][no], dict(ID=no, count=2, ts_refresh=BEFORE))
        shop.refresh_shop(state, self.tw, EDGE)
        self.assertEqual(state[shop.SHOP], {847: dict(ID=847, count=2, ts_refresh=BEFORE)})

    def test_preserve_undated_and_permanent_entries_then_clear_only_due_periods(self):
        state = {book.SHOP: {no: dict(count=1) for no in (5, 15, 1032)},
                 mall.BIND: {150: dict(ID=150, count=1)},
                 mall.MALL: {'buy_count_normal': dict.fromkeys((235, 254, 245, 217), 1)}}
        for now in (BEFORE, EARLIER, BEFORE):
            book.refresh_yayun_shop(state, self.tw, now)
            mall.initialize(state, now, self.tw)
            self.assertEqual(state[book.SHOP]['ts_refresh_month'], EDGE)
            self.assertEqual(state[book.SHOP]['ts_refresh_week'], EDGE)
            self.assertEqual(state[mall.BIND][150]['count'], 1)
            self.assertEqual(state[mall.MALL]['buy_count_normal'], dict.fromkeys((235, 254, 245, 217), 1))
        book.refresh_yayun_shop(state, self.tw, EDGE)
        mall.initialize(state, EDGE, self.tw)
        self.assertEqual({i for i in state[book.SHOP] if type(i) is int}, {15})
        self.assertNotIn(150, state[mall.BIND])
        self.assertEqual(state[mall.MALL]['buy_count_normal'], {217: 1})

    def test_future_shop_mirror_outlives_an_older_mall_root(self):
        data = {mall.MALL: dict(ts_day_refresh=EARLIER, shop_data=dict(ts_day_refresh=EDGE),
                                buy_count_normal={235: 1})}
        state = mall.initialize(data, BEFORE, self.tw)
        self.assertEqual(state['ts_day_refresh'], EDGE)
        self.assertEqual(state['buy_count_normal'], {235: 1})
        mall.initialize(data, EDGE, self.tw)
        self.assertFalse(state['buy_count_normal'])

    def test_dungeon_month_week_level_and_milestones_do_not_regress(self):
        data = {'base': {'level': 50}}
        p10_fuben_shop.restore(data)
        fuben.refresh(data, self.tw, BEFORE)
        bag = data[fuben.ROOT]
        bag.update({i: dict(ID=i, count=1) for i in (1, 105)})
        data['base']['level'] = 69
        threshold = self.tw.get('fuben_shops_common', 1)['dule_box'][0][0]
        data['base']['fuben_token_rewards'].append(threshold)
        data['money_limit_data']['bag'][fuben.HIGH_TOKEN] = threshold
        before = deepcopy(data)
        for now in (EARLIER, BEFORE):
            fuben.refresh(data, self.tw, now)
            self.assertEqual(data, before)
        fuben.refresh(data, self.tw, EDGE)
        self.assertFalse({1, 105} & bag.keys())
        self.assertEqual(bag['level_refresh_week'], 69)
        self.assertFalse(data['base']['fuben_token_rewards'])
        self.assertNotIn(fuben.HIGH_TOKEN, data['money_limit_data']['bag'])

    def test_chamber_and_identity_wait_until_original_window_expires(self):
        data = {chamber.BOOK: {'ts_refresh': BEFORE, '315000': dict(No=315000, buy_count_day=1)}}
        identity = {'new_identity_change_cd': new_identity.next_week(self.tw, BEFORE)}
        for now in (EARLIER, BEFORE):
            new_identity.expire(identity, now)
            self.assertEqual(identity['new_identity_change_cd'], EDGE)
            self.assertFalse(chamber.refresh_chamber(data, self.tw, now))
            self.assertEqual(data[chamber.BOOK]['315000']['buy_count_day'], 1)
        new_identity.expire(identity, EDGE)
        self.assertEqual(identity['new_identity_change_cd'], 0)
        self.assertTrue(chamber.refresh_chamber(data, self.tw, EDGE))
        self.assertEqual(data[chamber.BOOK]['315000']['buy_count_day'], 0)

    def test_debits_aggregate_overlaps_and_never_create_wallet_on_failure(self):
        base = dict(gold=7, silver=3, free_diamond=2, diamond=5, com_token=1, festival_coins={2000: 2})
        before = deepcopy(base)
        lines = [money.debit(base, kind, amount) for kind, amount in
                 ((3, 7), (2, 3), (0, 4), (101, 1), (2000, 2))]
        for extra in (money.debit(base, 0, 4, paid_only=True), money.debit(base, 3, 1),
                      money.debit(base, 2000, 1), core.Debit(base, 'yueli', 1),
                      core.Debit(base, 'gold', -1), core.Debit(base, 'silver', True)):
            self.assertFalse(core.pay(*lines, extra))
            self.assertEqual(base, before)
        self.assertTrue(core.pay(*lines))
        self.assertEqual(base, dict(gold=0, silver=0, free_diamond=0, diamond=3, com_token=0,
                                    festival_coins={2000: 0}))

    def test_paid_only_trade_and_conversion_do_not_spend_gifts_or_tokens(self):
        state = {'base': dict(diamond=1, free_diamond=3, festival_coins={2000: 4, 1157: 2},
                              token_hongfu=2, silver=3, gold=4)}
        before = deepcopy(state)
        with self.assertRaises(trade.Refused):
            trade.debit(state, trade.TYPE_DIAMOND, 2)
        self.assertEqual(money.exchange(state, self.tw, 2000, 0, 2)[0], money.ERR_LACK_YUANBAO)
        self.assertFalse(xingdang_growth.pay(state, 0, 2))
        self.assertEqual(state, before)
        festival._spend(state, self.tw, 0, 3)
        festival._spend(state, self.tw, 25, 1)
        festival._spend(state, self.tw, 1157, 2)
        self.assertEqual(state['base'], dict(diamond=1, free_diamond=0, festival_coins={2000: 4, 1157: 0},
                                            token_hongfu=1, silver=3, gold=4))

    def test_materials_revalidate_last_stack_before_charging_anything(self):
        data = {'base': {'gold': 1200}}
        self.items.initialize(data)
        for no in (302001, 302002):
            self.items.grant(data, no, 1)
        bag = data[NORMAL_BAG]
        goods = {302001: 1, 302002: 1}
        plan = core.materials(bag, goods)
        cost = core.Debit(data['base'], 'gold', 1200)
        key = next(key for key, item in item_entries(bag) if item['No'] == 302002)
        del bag[key]
        before = deepcopy(data)
        self.assertFalse(plan.consume(bag, cost))
        self.assertEqual(equip_upgrade.pay(data, cost.amount, goods), equip_upgrade.NO_MATERIAL)
        with self.assertRaises(festival.Refused):
            festival._consume(data, goods)
        self.assertEqual(data, before)

    def test_binding_comes_from_consumed_stacks_in_slot_order_only(self):
        data = {'base': {'gold': 0}}
        self.items.initialize(data)
        no = 322002
        for offset in (0, day_play.BIND_OFFSET):
            day_play.grant(data, self.tw, {no + offset: 1}, bound=True)
        bag = data[NORMAL_BAG]
        holder = {}
        self.assertFalse(equip_growth._uses_bound_material(data, self.tw, {no: 1}))
        self.assertTrue(core.materials(bag, {no: 1}, bound_first=True).bound)
        self.assertEqual(equip_upgrade.pay(data, 0, {no: 1}, tw=self.tw, inherit=holder), 0)
        self.assertEqual(holder, {})
        self.assertTrue(equip_growth._uses_bound_material(data, self.tw, {no: 1}))
        self.assertEqual(equip_upgrade.pay(data, 0, {no: 1}, tw=self.tw, inherit=holder), 0)
        self.assertEqual(holder, {'bind': 1})

    def test_exact_selection_and_template_reservations_cannot_double_spend(self):
        state = {'base': dict(gold=0)}
        self.items.initialize(state)
        self.items.grant(state, 307001, 2)
        bag = state[NORMAL_BAG]
        (key, _), = item_entries(bag)
        before = deepcopy(bag)
        self.assertIsNone(core.materials(bag, {307001: 2}, selected={key: 1}))
        plan = core.materials(bag, {307001: 1}, tw=self.tw, selected={key: 1})
        self.assertTrue(plan.bound)  # stuff_items.bind_on_gift
        self.assertFalse(plan.consume(bag, core.Debit(state['base'], 'gold', 1)))
        self.assertEqual(bag, before)
        self.assertTrue(plan.consume(bag))
        self.assertNotIn(key, bag)

    def test_all_reback_themes_require_full_groups_and_prior_progress_not_prior_claims(self):
        themes, groups = book._reback_tables()
        self.assertEqual((len(themes), len(groups)), (4, 17))
        when = book._parse_ts(self.tw.get('yayun_reback_open_index', 1)['time'][0])
        school = 10  # school_show[10] has all four body types.
        for body in self.tw.get('school_show', school)['bodytype']:
            views = {}
            data = {'base': dict(school=school, body_type=body), 'equip_views': {'has_views': views}}
            for theme, row in sorted(themes.items()):
                payload = dict(event=book.REBACK_EVENT, theme_id=theme)
                for index in row['view'][:row['collect_num']]:
                    for number in groups[index]['stuff_ids']:
                        self.assertEqual(book.plan_reback(data, self.tw, payload, when).code,
                                         book.REBACK_REWARD_ERR)
                        no = item_view(self.tw.get('stuff_items', number), school, body)
                        views[no] = -1
                plan = book.plan_reback(data, self.tw, payload, when)
                self.assertEqual((plan.code, plan.items), (0, row['reward_stuff']))
                self.assertFalse(plan.gaps)

    def test_missing_or_changed_reback_extract_is_a_hard_refusal(self):
        data = {'base': {}, 'equip_views': {'has_views': {}}}
        payload = dict(event=book.REBACK_EVENT, theme_id=1)
        when = book._parse_ts(self.tw.get('yayun_reback_open_index', 1)['time'][0])
        before = deepcopy(data)
        self.addCleanup(book._reback_tables.cache_clear)
        for key, value in (('REBACK_PATH', book.REBACK_PATH.with_suffix('.missing')), ('REBACK_SHA256', '')):
            with patch.object(book, key, value):
                book._reback_tables.cache_clear()
                plan = book.plan_reback(data, self.tw, payload, when)
                self.assertEqual((plan.code, plan.gaps), (book.REBACK_TABLE_ERR, ('reback_table_missing',)))
                with self.assertRaises(day_play.Unsupported):
                    book.apply_reback(data, self.tw, plan, bound=True)
                self.assertEqual(data, before)
