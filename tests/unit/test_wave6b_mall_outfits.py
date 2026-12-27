"""TW 63.1.1.79 typed shop, wardrobe and festival contracts. server-only draft."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
import unittest

from hjyy.entities.avatar_members.imp_outfits import permanent_mount
from hjyy.services import day_play, item_routing, mall, p12_festival_rules as rules
from hjyy.services.outfits import OutfitError, Outfits, is_outfit_item
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import mall as sync
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.snapshot import outfit_fields

NOW = int(datetime(2026, 12, 27, 12, tzinfo=sync.TZ).timestamp())
MONDAY = int(datetime(2026, 12, 28, 5, tzinfo=sync.TZ).timestamp())
JANUARY = int(datetime(2027, 1, 1, 5, tzinfo=sync.TZ).timestamp())


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.outfits = Outfits(cls.tw)

    def fresh(self, body=1):
        state = dict(base=dict(level=129, school=1, body_type=body, diamond=100000,
                               festival_coins={2000: 100000}), equip_views={})
        self.items.initialize(state)
        self.outfits.restore_live(state, NOW)
        return state

    def buy(self, state, no, count=1, now=NOW, **kwargs):
        return mall.buy(state, self.tw, 15, no, count, now, shop=True, **kwargs)[0]

    def test_all_coupon_rows_bindings_costs_and_inconsistent_sources(self):
        rows = self.tw.rows[sync.BIND_TABLE]
        self.assertEqual(len(rows), 150)
        self.assertEqual(Counter(row['currency_no'] for row in rows.values()), {2000: 149, 0: 1})
        self.assertEqual(Counter(row.get('limit_period') for row in rows.values()),
                         {1: 68, 2: 45, 10: 35, None: 2})
        blocked = set()
        for no, row in rows.items():
            with self.subTest(no=no):
                self.assertEqual(row['id'], no)
                number, bind = day_play.split_bound(row['stuff_no'], self.tw)
                for body in self.tw.get('school_show', 1)['bodytype']:
                    state = self.fresh(body)
                    before = deepcopy(state)
                    gaps = []
                    code = self.buy(state, no, gaps=gaps)
                    if no == 15 or 57 <= no <= 65 or no == 69:
                        self.assertEqual(code, mall.FORBIDDEN if no == 15 else mall.LACK_LEVEL)
                        self.assertEqual(state, before)
                        break
                    if code:
                        self.assertEqual(state, before)
                        self.assertEqual(gaps, ['appearance_unverified_item'])
                        continue
                    base = state['base']
                    self.assertEqual(mall._available(base, row['currency_no']), 100000 - row['price'])
                    self.assertEqual(mall._available(base, 0 if row['currency_no'] else 2000), 100000)
                    self.assertEqual(state[sync.BIND][no], dict(ID=no, count=1))
                    bag = item_routing.destination(self.tw, number)
                    (key, stack), = item_entries(state[bag])
                    self.assertEqual((stack['No'], stack.get('bind', 0), stack['wrap_count']), (number, bind, 1))
                    if is_outfit_item(self.tw.get('stuff_items', number)):
                        view = self.outfits.unlock(state, key, NOW)
                        days = self.tw.get('stuff_items', number).get('add_time_num')
                        deadline = NOW + 86400 * days if days else -1
                        self.assertEqual(state['equip_views']['has_views'], {view: deadline})
                    break
                else:
                    blocked.add(no)
        # 201152 / 202152 appear in the broad mapping but not in the
        # selected equip_views.unlock_stuff_no for either body variant.
        self.assertEqual(blocked, {115, 116})

    def test_counters_private_and_renew_only_at_their_boundaries(self):
        state = self.fresh()
        for no in (70, 107, 150):
            self.assertEqual(self.buy(state, no), mall.OK)
        self.assertEqual(state[sync.BIND]['ts_refresh_week'], MONDAY)
        self.assertEqual(state[sync.BIND]['ts_refresh_month'], JANUARY)
        for view in (View.OWNER, View.STORE):
            self.assertEqual(CATALOG.project(state, view)[sync.BIND], state[sync.BIND])
        self.assertNotIn(sync.BIND, CATALOG.project(state, View.OBSERVER))
        self.assertEqual(self.buy(state, 150, 4, MONDAY - 1), mall.OK)
        self.assertEqual(self.buy(state, 150, now=MONDAY - 1), 709111)
        self.assertEqual(self.buy(state, 150, now=MONDAY), mall.OK)
        self.assertEqual(state[sync.BIND][150], dict(ID=150, count=1))
        self.assertIn(107, state[sync.BIND])
        sync.refresh(state, self.tw, JANUARY)
        self.assertNotIn(107, state[sync.BIND])
        self.assertEqual(state[sync.BIND][150]['count'], 1)
        self.assertEqual(self.buy(state, 70, now=JANUARY), 709111)

    def test_no_early_sale_bypass_invalid_count_or_partial_debit(self):
        state = self.fresh()
        row = self.tw.get('bind_diamond_item', 150)
        start = int(datetime(*row['onsell_time'], tzinfo=sync.TZ).timestamp())
        self.assertEqual((row['stuff_no'], row['price'], row['limit']), (3118023, 800, 5))
        before = deepcopy(state)
        for no, count, expected in ((150, True, 3), (150, -1, 3), (150, 6, 709111), (3, 1, mall.MALL_NO)):
            self.assertEqual(self.buy(state, no, count), expected)
            self.assertEqual(state, before)
        self.assertEqual(self.buy(state, 150, now=start-1), mall.FORBIDDEN)
        for kind in (10, 15):
            self.assertEqual(mall.buy(state, self.tw, kind, 150, 1, NOW)[0], mall.FORBIDDEN)
        self.assertEqual(state, before)
        self.assertEqual(self.buy(state, 150, now=start), 0)
        self.assertEqual(self.buy(state, 5, 3), 0)  # 软烟罗 is a material, not a theme.

    def test_all_seven_slots_and_each_effect_stack_use_their_own_expiry(self):
        from hjyy.services.outfits import view_safe
        counts = Counter()
        timed = refused = 0
        for number, item in self.tw.rows['stuff_items'].items():
            if item.get('subtype') not in (11, 15, 16) or not is_outfit_item(item):
                continue
            with self.subTest(number=number):
                state = self.fresh()
                self.items.grant(state, number, 1)
                (key, _), = item_entries(state[NORMAL_BAG])
                if not view_safe(self.tw, item['meshes']):
                    before = deepcopy(state)
                    with self.assertRaisesRegex(OutfitError, 'unsafe_resource'):
                        self.outfits.unlock(state, key, NOW)
                    self.assertEqual(state, before)
                    refused += 1
                    continue
                no = self.outfits.unlock(state, key, NOW)
                self.assertEqual(no, item['meshes'])
                self.assertIn(number, self.tw.get('equip_view_to_items', no)['unlock_stuff_no'])
                self.assertNotIn(key, state[NORMAL_BAG])
                slot = self.tw.get('equip_views', no)['view_type']
                counts[slot] += 1
                equip = state['equip_views']
                equip['dress_views'] = self.outfits.plan(state['base'], equip['has_views'], {}, [no])
                self.assertEqual(outfit_fields(state)['equip_views']['dress_views'], {str(slot): no})
                self.items.grant(state, number, 1)
                (again, _), = item_entries(state[NORMAL_BAG])
                before = deepcopy(state)
                with self.assertRaisesRegex(OutfitError, 'already_unlocked'):
                    self.outfits.unlock(state, again, NOW)
                self.assertEqual(state, before)
                if item['unlock_mode'] == 1:
                    timed += 1
                    end = NOW + item['add_time_num'] * 86400
                    self.assertEqual(equip['has_views'][no], end)
                    self.outfits.restore_live(state, end-1)
                    self.assertIn(no, equip['dress_views'])
                    self.outfits.restore_live(state, end)
                    self.assertNotIn(no, equip['has_views'])
                    self.assertNotIn(no, equip['dress_views'])
                else:
                    self.assertEqual(equip['has_views'][no], -1)
        self.assertEqual(counts, {13: 7, 15: 17, 16: 14, 17: 17, 18: 6, 19: 3, 26: 3})
        self.assertEqual((timed, refused), (7, 37))

    def test_restore_rejects_forged_duration_and_wrong_effect_slot(self):
        state = self.fresh()
        equip = state['equip_views']
        for item, end in ((215040, -1), (215026, MONDAY)):
            no = self.tw.get('stuff_items', item)['meshes']
            equip['has_views'] = {no: end}
            with self.assertRaisesRegex(OutfitError, 'invalid_deadline'):
                self.outfits.restore_live(state, NOW)
        equip['has_views'] = {10004: -1}
        equip['dress_views'] = {10004: {'index': 15}}
        with self.assertRaisesRegex(OutfitError, 'invalid_worn'):
            self.outfits.restore_live(state, NOW)

    def test_button_and_both_mount_indexes_are_required(self):
        items = self.tw.rows['stuff_items']
        # stuff_func.active_effect_replace:1251 reads effect_change by school.
        # Button 54 never authorizes a wardrobe or mount grant.
        replacements = [item for item in items.values()
                        if item.get('type') == 2 and item.get('click_button_config') == 54]
        self.assertEqual(len(replacements), 34)
        self.assertTrue(all(item.get('effect_change') and not is_outfit_item(item) for item in replacements))
        selected = {k: permanent_mount(self.tw, v) for k, v in items.items()
                    if v.get('click_button_config') == 1611 and v.get('horse_change')}
        self.assertEqual(len(selected), 30)
        self.assertEqual(selected[206143], 121)
        self.assertEqual({k for k, v in selected.items() if v is None}, {206172, 206176})
        self.assertNotIn(1611, self.tw.rows['stuff_button_config'])
        for k, v in items.items():
            if k not in selected:
                self.assertIsNone(permanent_mount(self.tw, v))
        self.assertIsNone(permanent_mount(self.tw, dict(items[206143], horse_change=122)))

    def test_send_checks_the_held_item_without_creating_a_reward(self):
        state = self.fresh()
        state['hongbao'] = dict(hongbao_refresh_time=NOW, hongbao_current_send={})
        row = self.tw.get('festival_bag_config', 4)
        modes = {row['activity_id']}
        args = (row['id'], 1, '大吉大利'.encode(), b'', {'added_player_info': {}})
        self.assertEqual(rules.hongbao_send_error(self.tw, state, args, modes, NOW), 121035)
        self.items.grant(state, row['item_id'], 1)
        before = deepcopy(state)
        self.assertEqual(rules.hongbao_send_error(self.tw, state, args, modes, NOW), mall.FORBIDDEN)
        self.assertEqual(rules.hongbao_send_error(self.tw, state, args, set(), NOW), 121032)
        self.assertEqual(rules.hongbao_send_error(self.tw, state, args[:-1], modes, NOW), 3)
        self.assertEqual(rules.hongbao_send_error(self.tw, state, (*args[:-1], []), modes, NOW), 3)
        self.assertEqual(state, before)
        state['hongbao']['hongbao_current_send'][4] = row['max_give']
        self.assertEqual(rules.hongbao_send_error(self.tw, state, args, modes, NOW), 121028)
        self.assertEqual(rules.hongbao_send_error(self.tw, state, args, modes, MONDAY), mall.FORBIDDEN)
