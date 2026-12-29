"""TW 63.1.1.79 typed offers and character drafts. server-only draft."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
import unittest

from hjyy.services import day_play, equipment, item_routing, mall, p8_achieve_book as book
from hjyy.services import p12_festival_rules as festival, replace_effects as effects, shop
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import tw_permissions
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View

MONDAY = int(datetime(2026, 12, 28, 5, tzinfo=day_play.TZ).timestamp())
JANUARY = int(datetime(2027, 1, 1, 5, tzinfo=day_play.TZ).timestamp())
NOW = MONDAY - 1


class Shops(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def fresh(self, school=1):
        state = dict(base=dict(level=129, school=school))
        self.items.initialize(state)
        return state

    def test_all_438_goods_use_native_wallet_binding_and_bag(self):
        rows = {i: r for i, r in self.tw.rows['npcshop_items'].items() if r.get('currency_type') in (5, 6, 20, 27)}
        self.assertEqual(Counter(r['currency_type'] for r in rows.values()), {5: 152, 6: 121, 20: 120, 27: 45})
        levels = 0
        for no, row in rows.items():
            with self.subTest(no=no):
                root, field = shop.TOKENS[row['currency_type']]
                state = self.fresh(row.get('school_limit', (1,))[0])
                state['base']['body_type'] = self.tw.get('school_show', state['base']['school'])['bodytype'][0]
                state['mentor'] = {'mentor_level': row.get('mentorship_level_limit', 0)}
                state.setdefault(root, {})[field] = row['price']
                before = deepcopy(state)
                code = shop.buy(state, self.items, no, 1, NOW)
                if no in (2891, 2892, 2894, 2898, 2901, 2904):  # home furnishings
                    self.assertEqual(code, shop.FORBIDDEN)
                    self.assertEqual(state, before)
                    continue
                if row.get('level_limit', 0) > 129:
                    self.assertEqual(code, shop.LEVEL)
                    self.assertEqual(state, before)
                    levels += 1
                    continue
                self.assertEqual(code, shop.OK)
                self.assertEqual(state[root][field], 0)
                self.assertEqual(state[shop.SHOP][no], dict(ID=no, count=1, ts_refresh=NOW))
                real, bind = day_play.split_bound(row['prop_equip_no'], self.tw)
                if real in self.tw.rows['equips']:
                    equipment.validate(state, self.tw)
                    bag = state[equipment.BAG]
                    bind = int(self.tw.get('equips', real)['bind_type'] == 2)
                else:
                    bag = state[item_routing.destination(self.tw, real)]
                (_, stack), = item_entries(bag)
                self.assertEqual((stack['No'], stack.get('bind', 0)), (real, bind))
        self.assertEqual(levels, 10)

    def test_refusals_and_periods(self):
        for no, expected in ((21, shop.SCHOOL), (634, shop.MENTOR_LEVEL), (627, shop.LACK)):
            state = self.fresh(2)
            before = deepcopy(state)
            self.assertEqual(shop.buy(state, self.items, no, 1, NOW), expected)
            self.assertEqual(state, before)
        state = self.fresh()
        state['arena'] = dict(arena_score=10000)
        equipment.initialize(state, self.tw)
        state[equipment.BAG]['capacity'] = 0
        before = deepcopy(state)
        self.assertEqual(shop.buy(state, self.items, 21, 1, NOW), shop.FULL)
        self.assertEqual(state, before)
        state[equipment.BAG]['capacity'] = self.tw.get('stuff_config', 1)['initial_num']
        # 21 is daily (limit_time=3), 551 weekly (7).
        for no in (21, 551):
            self.assertEqual(shop.buy(state, self.items, no, 1, NOW - 86400), 0)
            self.assertEqual(shop.buy(state, self.items, no, 1, NOW - 86400), shop.LIMIT)
        shop.refresh_shop(state, self.tw, NOW)
        self.assertEqual(set(state[shop.SHOP]), {551})
        shop.refresh_shop(state, self.tw, MONDAY)
        self.assertFalse(state[shop.SHOP])

    def test_all_calendar_and_unusable_offers_leave_no_charge_or_quota(self):
        state = self.fresh()
        state['base'].update(diamond=1000000, gold=1000000, silver=1000000, festival_coins={2000: 100000})
        before = deepcopy(state)
        cases = Counter()
        for kind, table in ((0, 'mall_items_normal'), (6, 'mall_items_makeup'),
                            (13, 'mall_items_super_value'), (15, 'bind_diamond_item')):
            for no, row in self.tw.rows[table].items():
                real, _ = day_play.split_bound(row['stuff_no'], self.tw)
                item = self.tw.get('stuff_items', real)
                if kind == 6 and item['subtype'] == 903:
                    cases['furniture'] += 1
                elif item.get('pet_function_type') == 9:
                    cases['cub'] += 1
                elif real == 207001:
                    cases['box'] += 1
                elif row.get('offsell_time'):
                    cases[kind] += 1
                else:
                    continue
                self.assertEqual(mall.buy(state, self.tw, kind, no, 1, NOW, shop=kind == 15),
                                 (mall.FORBIDDEN, {}), (kind, no))
                self.assertEqual(state, before)
        self.assertEqual(cases, {'furniture': 163, 'cub': 16, 'box': 2, 0: 8, 13: 15})
        self.assertEqual(mall.buy(state, self.tw, 1, 18, 1, NOW), (mall.LACK_LEVEL, {}))
        self.assertEqual(state, before)

    def test_34_item_entitlements_slots_and_visibility(self):
        tw_permissions.verify_permissions(CATALOG)
        rows = [r for r in self.tw.rows['stuff_items'].values() if r.get('effect_change')]
        self.assertEqual(Counter(r['effect_time'] for r in rows), {0: 23, 72: 10, 720: 1})
        for item in rows:
            no, school = next((n, s) for n, s in item['effect_change'] if effects._slot(self.tw, s, n))
            state = self.fresh(school)
            self.items.grant(state, item['no'], 1)
            (key, _), = item_entries(state[NORMAL_BAG])
            self.assertEqual(effects.activate(state, self.tw, key, NOW)[0], 0)
            self.assertNotIn(key, state[NORMAL_BAG])
            end = NOW + 3600 * item['effect_time'] if item['effect_time'] else 0
            root = state[effects.ROOT]
            self.assertEqual(root['bag'][no], dict(ID=no, expire_ts=end, ts=NOW))
            self.assertEqual(effects.equip(state, self.tw, no, False, NOW), 0)
            public = CATALOG.project(state, View.OBSERVER)[effects.ROOT]
            self.assertEqual(set(public), {'equip_no', 'fly_no', 'effects'})
            self.assertNotIn('ts', CATALOG.project(state, View.OWNER)[effects.ROOT]['bag'][no])
            if no == 28:
                self.assertEqual(public['effects'], {'28': 11})
            else:
                self.assertEqual(public['fly_no' if no == 24 else 'equip_no'], no)
            if end:
                self.assertFalse(effects.initialize(state, self.tw, end))
                self.assertNotIn('yayun_achieve', state)
                self.assertTrue(effects.initialize(state, self.tw, end + 1))
                self.assertNotIn(no, root['bag'])
                self.assertEqual(root['equip_no'], 0)
                self.assertEqual(effects.equip(state, self.tw, no, False, end + 1), effects.NOT_UNLOCKED)
            else:
                self.assertEqual(effects.equip(state, self.tw, no, True, NOW), 0)
                self.assertFalse(root['effects'] or root['equip_no'] or root['fly_no'])

    def test_school_renewal_upgrade_and_permanent_duplicate(self):
        state = self.fresh()
        for number, expected in ((204002, effects.SCHOOL), (204006, 0), (204012, 0),
                                 (204001, 0), (204006, effects.PERMANENT)):
            keys = set(state[NORMAL_BAG])
            self.items.grant(state, number, 1)
            key, = set(state[NORMAL_BAG]) - keys
            before = deepcopy(state)
            self.assertEqual(effects.activate(state, self.tw, key, NOW)[0], expected)
            if expected:
                self.assertEqual(state, before)
            elif number == 204012:
                self.assertEqual(state[effects.ROOT]['bag'][1]['expire_ts'], NOW + (72 + 720) * 3600)
        self.assertEqual(state['yayun_achieve']['charm_score'], self.tw.get('yayun_achievement', 159)['charm_num'])
        state['base']['diamond'] = 1200
        before = deepcopy(state)
        self.assertEqual(mall.buy(state, self.tw, 4, 13, 1, NOW), (effects.PERMANENT, {}))
        self.assertEqual(state, before)

    def test_448_yayun_rows_all_prices_binding_and_limits(self):
        rows = self.tw.rows['yayun_shop_item']
        self.assertEqual(len(rows), 448)
        self.assertEqual(rows, self.tw.rows['yayun_shop_data'])
        self.assertEqual({r['currency_no'] for r in rows.values()}, {0, 2, 3, 25, 2000, 301820, 397607, 397276})
        for no, row in rows.items():
            with self.subTest(no=no):
                state = self.fresh()
                state['base']['body_type'] = self.tw.get('school_show', 1)['bodytype'][0]
                state['yayun_achieve'] = {'charm_score': self.tw.get('yayun_class_range', 1)['ranges'][-1]}
                currency, price = row['currency_no'], row['price']
                before = deepcopy(state)
                self.assertNotEqual(mall.buy(state, self.tw, 12, no, 1, NOW, shop=True)[0], 0)
                self.assertEqual(state, before)
                if currency in (301820, 397607, 397276):
                    self.items.grant(state, currency, price, bind=1)
                elif currency == 2000:
                    state['base']['festival_coins'] = {2000: price}
                else:
                    state['base'][{0: 'diamond', 2: 'silver', 3: 'gold', 25: 'token_hongfu'}[currency]] = price
                real, bind = day_play.split_bound(row['stuff_no'], self.tw)
                if (self.tw.get('stuff_items', real).get('subtype') == 903
                        or no in (24, 104, 235, 91, 346, 423, 425, 426, 427, 304)):
                    before = deepcopy(state)
                    self.assertEqual(mall.buy(state, self.tw, 12, no, 1, NOW, shop=True), (mall.FORBIDDEN, {}))
                    self.assertEqual(state, before)
                    continue
                self.assertEqual(mall.buy(state, self.tw, 12, no, 1, NOW, shop=True), (0, dict(No=no, count=1)))
                self.assertEqual(state[book.SHOP][no]['count'], 1)
                (_, stack), = item_entries(state[item_routing.destination(self.tw, real)])
                self.assertEqual((stack['No'], stack.get('bind', 0)), (real, bind))
                if currency <= 2000:
                    self.assertEqual(festival.balance(self.tw, state['base'], currency), 0)
                if 'limit' in row:
                    self.assertEqual(mall.buy(state, self.tw, 12, no, row['limit'], NOW, shop=True),
                                     (book.SHOP_COUNT, {}))

    def test_shared_jfx_and_yayun_refresh_and_hongfu_balance(self):
        state = self.fresh()
        state['base']['body_type'] = self.tw.get('school_show', 1)['bodytype'][0]
        state['yayun_achieve'] = dict(charm_score=1066)
        state['base'].update(festival_coins={2000: 10000, 25: 10000}, token_hongfu=10000)
        plan = book.plan_jfx_buy(state, self.tw, {51: 19}, NOW)
        book.apply_jfx_buy(state, self.tw, plan, bound=True, now=NOW)
        self.assertFalse(book.plan_jfx_buy(state, self.tw, {3: 1}, NOW).ok)
        for no in (51, 1032, 89):
            self.assertEqual(mall.buy(state, self.tw, 12, no, 1, NOW, shop=True)[0], 0)
        self.assertEqual(state['base']['token_hongfu'], 0)
        self.assertEqual(state['base']['festival_coins'][25], 10000)
        self.assertFalse(book.plan_jfx_buy(state, self.tw, {51: 1}, NOW).ok)
        book.refresh_yayun_shop(state, self.tw, MONDAY)
        self.assertNotIn(51, state[book.SHOP])
        self.assertIn(1032, state[book.SHOP])
        book.refresh_yayun_shop(state, self.tw, JANUARY)
        self.assertNotIn(1032, state[book.SHOP])
        self.assertIn(89, state[book.SHOP])
