"""TW 63.1.1.79 server-only draft. Purchases, eligibility and period boundaries."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
import unittest

from hjyy.services import b2_guild_force as force, day_play, guild, guild_skills, item_routing, mall
from hjyy.services import p8_achieve_book as book, p10_fuben_shop as fuben, p11_dmj as dmj
from hjyy.services import replace_effects, shop
from hjyy.services.task_items import NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import p10_fuben_shop, p11_dmj_pve, tw_permissions
from hjyy.sync.live import CATALOG, FieldError, restore_p8
from hjyy.sync.schema import View


def stamp(day, hour, minute=0):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=day_play.TZ).timestamp())


NOW = stamp(26, 17)


class Economy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def fresh(self):
        state = {'base': dict(level=129, school=1, body_type=1)}
        self.items.initialize(state)
        return state

    def test_all_298_offers_debit_only_the_earned_currency(self):
        rows = [r for r in self.tw.rows['npcshop_items'].values() if r.get('currency_type') in (1157, 25, 8)]
        self.assertEqual(Counter(r['currency_type'] for r in rows), {1157: 291, 25: 6, 8: 1})
        for row in rows:
            no, price, currency = row['goods_no'], row['price'], row['currency_type']
            with self.subTest(no=no):
                state = self.fresh()
                base = state['base']
                base.update(token_hongfu=price, yueli=price, festival_coins={1157: price, 25: price, 8: price})
                expected = deepcopy(base)
                if currency == 1157:
                    expected['festival_coins'][1157] = 0
                else:
                    expected[{25: 'token_hongfu', 8: 'yueli'}[currency]] = 0
                self.assertEqual(shop.buy(state, self.items, no, 1, NOW), 0)
                self.assertEqual(base, expected)
                self.assertEqual(state[shop.SHOP][no], dict(ID=no, count=1, ts_refresh=NOW))
                real, bind = day_play.split_bound(row['prop_equip_no'], self.tw)
                (_, stack), = item_entries(state[item_routing.destination(self.tw, real)])
                self.assertEqual((stack['No'], stack['wrap_count'], stack.get('bind', 0)), (real, 1, bind))
                before = deepcopy(state)
                self.assertEqual(shop.buy(state, self.items, no, row['limit_max'], NOW), shop.LIMIT)
                self.assertEqual(state, before)

    def test_dated_stars_and_failed_grants_do_not_reserve_quota(self):
        dated = [r for r in self.tw.rows['npcshop_items'].values()
                 if r.get('currency_type') == 1157 and r.get('is_auto_sell')]
        self.assertEqual(len(dated), 135)
        for row in dated:
            state = self.fresh()
            start = int(datetime(*row['onsell_time'], tzinfo=day_play.TZ).timestamp())
            no = row['goods_no']
            before = deepcopy(state)
            self.assertEqual(shop.buy(state, self.items, no, 1, start - 1), shop.CLOSED)
            self.assertEqual(shop.buy(state, self.items, no, 1, start), shop.LACK)
            self.assertEqual(state, before)
            state['base'].update(level=row['level_limit'] - 1, festival_coins={1157: row['price']})
            before = deepcopy(state)
            self.assertEqual(shop.buy(state, self.items, no, 1, start), shop.LEVEL)
            self.assertEqual(state, before)
            state['base']['level'] += 1
            self.assertEqual(shop.buy(state, self.items, no, 1, start), 0)
        state = self.fresh()
        state['base']['yueli'] = self.tw.get('npcshop_items', 647)['price']
        self.items.grant(state, 502006, self.tw.get('stuff_items', 502006)['wraplimit']
                         * self.items.slots)
        before = deepcopy(state)
        self.assertEqual(shop.buy(state, self.items, 647, 1, NOW), shop.FULL)
        self.assertEqual(state, before)

    def test_fixed_random_and_unpriced_token_boxes_never_charge(self):
        state = self.fresh()
        state['base'].update(diamond=100000, fuben_high=100000)
        p10_fuben_shop.restore(state)
        fuben.refresh(state, self.tw, NOW)
        self.assertEqual([n for n, _, _ in self.tw.get('rewards', 115053)['fixed_stuff']],
                         list(range(3162014, 3162021)))
        before = deepcopy(state)
        for kind, no, reason in ((6, 229, 'unsupported_furniture'), (2, 6, 'missing_token_curve'),
                                 (2, 7, 'missing_token_curve'), (2, 13, 'missing_token_curve'),
                                 (2, 30, 'missing_token_curve')):
            gaps = []
            self.assertEqual(mall.buy(state, self.tw, kind, no, 1, NOW, gaps=gaps), (mall.FORBIDDEN, {}))
            self.assertEqual(gaps, [reason])
        self.assertEqual(mall.buy(state, self.tw, 13, 1, 1, NOW, shop=True), (mall.FORBIDDEN, {}))
        for no in (283, 284):
            self.assertEqual(fuben.buy(state, self.tw, no, 1, NOW), fuben.LOCKED)
        self.assertEqual(state, before)

    def test_box_does_not_bypass_a_pending_outfit(self):
        state = self.fresh()
        row = self.tw.get('mall_items_normal', 218)
        box = self.tw.get('stuff_items', row['stuff_no'])
        first = self.tw.get('rewards', box['item_box'])['fixed_stuff'][0][0]
        state['base']['diamond'] = mall.unit_price(row)
        self.assertEqual(mall.buy(deepcopy(state), self.tw, 0, 218, 1, NOW)[0], 0)
        self.items.grant(state, first, 1)
        before = deepcopy(state)
        gaps = []
        self.assertEqual(mall.buy(state, self.tw, 0, 218, 1, NOW, gaps=gaps), (mall.FORBIDDEN, {}))
        self.assertEqual(gaps, ['unusable_box_appearance'])
        self.assertEqual(state, before)

    def test_yayun_pending_attachments_and_permanent_skill_effects(self):
        for no in (5, 6, 7, 8, 9, 13, 30, 31, 25):
            with self.subTest(no=no):
                state = self.fresh()
                state['yayun_achieve'] = dict(charm_score=self.tw.get('yayun_class_range', 1)['ranges'][-1])
                row = self.tw.get('yayun_shop_item', no)
                if no == 25:
                    self.assertEqual((row['price'], row['currency_no']), (7600, 2000))
                    state['base']['festival_coins'] = {2000: row['price']}
                    real, _ = day_play.split_bound(row['stuff_no'], self.tw)
                    self.items.grant(state, real, 1)
                    before = deepcopy(state)
                    self.assertEqual(mall.buy(state, self.tw, 12, no, 1, NOW, shop=True),
                                     (replace_effects.PERMANENT, {}))
                    self.assertEqual(state, before)
                    key, = (k for k, _ in item_entries(state['normal_stuffs_data']))
                    self.assertEqual(replace_effects.activate(state, self.tw, key, NOW)[0], 0)
                else:
                    self.items.grant(state, row['currency_no'], 2 * row['price'])
                    before = deepcopy(state)
                    self.assertEqual(mall.buy(state, self.tw, 12, no, 2, NOW, shop=True), (mall.FORBIDDEN, {}))
                    self.assertEqual(state, before)
                    self.assertEqual(mall.buy(state, self.tw, 12, no, 1, NOW, shop=True)[0], 0)
                before = deepcopy(state)
                self.assertEqual(mall.buy(state, self.tw, 12, no, 1, NOW, shop=True),
                                 (replace_effects.PERMANENT if no == 25 else mall.FORBIDDEN, {}))
                self.assertEqual(state, before)

    def test_one_time_wallet_marker_and_chat_expiry(self):
        tw_permissions.verify_permissions(CATALOG)
        state = {'base': dict(free_diamond=8, festival_coins={2000: 25})}
        self.assertTrue(restore_p8(state))
        self.assertEqual(state['base'], dict(com_token=0, free_diamond=0, festival_coins={2000: 33}))
        state['base']['free_diamond'] = 1
        state['base']['festival_coins'][2000] = 2**63 - 1
        self.assertFalse(restore_p8(state))
        self.assertEqual(state['base']['free_diamond'], 1)
        self.assertFalse(CATALOG.project(state, View.OBSERVER).get('base'))
        legacy = {'base': dict(free_diamond=1, festival_coins={2000: 2**63 - 1})}
        before = deepcopy(legacy['base'])
        with self.assertRaises(FieldError):
            restore_p8(legacy)
        self.assertEqual(legacy['base'], before)
        custom = self.tw.get('chat_custom_stuffs', 3105010)['custom_no']
        state['chat'] = dict(custom_show=dict(touxiang=custom, head_icon=book.HEAD_ICON_DEFAULT),
                             custom_show_expire_ts={'touxiang': {custom: NOW, 137: -1}})
        self.assertFalse(book.repair_expired_chat_custom(state, self.tw, NOW - 1))
        self.assertTrue(book.repair_expired_chat_custom(state, self.tw, NOW))
        self.assertEqual(state['chat']['custom_show'], {'head_icon': book.HEAD_ICON_DEFAULT})
        self.assertEqual(book.chat_equip(state, 'touxiang', custom, NOW)[0], book.CHAT_ERR_NOT_UNLOCK)
        self.assertEqual(book.chat_equip(state, 'touxiang', 137, NOW)[0], 0)
        self.assertFalse(book.repair_expired_chat_custom(state, self.tw, NOW + 1))

    def test_solo_clear_unlocks_eleven_offers_and_the_five_bonus_steps(self):
        state = self.fresh()
        p10_fuben_shop.restore(state)
        p11_dmj_pve.restore(state)
        fuben.refresh(state, self.tw, NOW)
        rows = self.tw.rows['fuben_shops_items']
        offers = set(range(269, 281)) - {278}
        for no in offers:
            self.assertEqual(fuben.quota(state, self.tw, rows[no], NOW), 0)
        bonus = rows[278]
        amount = bonus['limit']
        world = SimpleNamespace(tw=self.tw)
        for i in range(1, 6):
            required = self.tw.get('fuben_shops_condition', bonus[f'limit_unlock_{i}'])['jf_week']
            tier, floor = divmod(required - 1, 100)
            tier, floor = tier + 1, floor + 1
            state[dmj.SOLO].update(duanwei=tier, trial_week_max_level=floor - 1)
            run = SimpleNamespace(mode=dmj.SOLO, cleared_at=NOW + i, duration=7, phase=dmj.PASS,
                                  tier=tier, level=floor, previous=floor - 1,
                                  row=dmj.floor_row(self.tw, dmj.SOLO, tier, floor))
            dmj._record(world, None, run, state, [])
            self.assertEqual(state[fuben.ROOT]['jf_level_up_time'], NOW + i)
            amount += self.tw.get('fuben_shops_unlock_bonus', bonus[f'limit_case_{i}'])['add']
            self.assertEqual(fuben.quota(state, self.tw, bonus, NOW + i), amount)
        for no in offers:
            self.assertEqual(fuben.quota(state, self.tw, rows[no], NOW + 5), rows[no]['limit'])
            self.assertEqual(fuben.quota(state, self.tw, rows[no], stamp(28, 5)), 0)
        self.assertEqual(fuben.quota(state, self.tw, bonus, stamp(28, 5)), bonus['limit'])

    def test_hall_requires_actual_level_and_finished_instance(self):
        for no in range(14, 21):
            (_, hall, level), = self.tw.get('guild_skill_data', no)['unlock_build_id_level']
            for status, lv, allowed in ((1, level, False), (2, 1, False), (2, level, True),
                                        (3, level, True), (4, level, False)):
                record = {'guild_home_world': {'building_info': {
                    hall: {'buildings': {hall: dict(state=status, level=lv)}}}}}
                buildings = guild.skill_buildings(self.tw, record)
                self.assertEqual(guild_skills.hall_unlocked(self.tw, no, buildings), allowed)

    def test_personal_and_shared_guild_stock_have_independent_refresh_periods(self):
        rows = self.tw.rows['guild_mall_prop']
        daily = {n for n, row in rows.items() if row['refresh_rule_text'].endswith('每日18:00')}
        weekly = {n for n, row in rows.items() if row['refresh_rule_text'].endswith('每周六20:40')}
        self.assertEqual((len(daily), len(weekly)), (37, 30))
        state, ledger = {'guild': {}}, {}
        force.refresh(state, self.tw, NOW)
        force.stock(self.tw, ledger, NOW)
        for at, expected in ((stamp(26, 18) - 1, set(rows)), (stamp(26, 18), weekly),
                             (stamp(26, 20, 40) - 1, set(rows)), (stamp(26, 20, 40), daily),
                             (stamp(27, 5), set(rows)), (stamp(27, 18), weekly)):
            state['guild']['item_times'] = dict.fromkeys(rows, 1)
            ledger['sold'] = dict.fromkeys(rows, 1)
            force.refresh(state, self.tw, at)
            force.stock(self.tw, ledger, at)
            self.assertEqual(set(state['guild']['item_times']), expected)
            self.assertEqual(set(ledger['sold']), expected)
        legacy = dict(refill=force._mall_periods(self.tw, NOW)[0], sold=dict.fromkeys(weekly, 1))
        force.stock(self.tw, legacy, stamp(27, 5))
        self.assertEqual(legacy['sold'], {})
