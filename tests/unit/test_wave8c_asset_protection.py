"""TW 63.1.1.79 server-only draft. Isolated owner states and real catalog rows."""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
import unittest

from hjyy.services import b1_bag_daily as daily, b1_equip_combat as plans, bag_decompose
from hjyy.services import day_play, diamonds, equip_gems, equip_growth, equip_upgrade, equipment
from hjyy.services import p8_renwuzhi as rw, p9_equip_deep as deep, p10_inventory as inventory
from hjyy.services import p12_growth_trade_gaps as exchange, stacks, trade
from hjyy.services.item_routing import destination
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import p12_growth_trade
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.unit.test_p8b_xingzhen import CARD_A, CARD_B, cards_state, make_card

MONDAY = int(datetime(2026, 12, 28, 5, tzinfo=day_play.TZ).timestamp())
VOUCHERS = (301664, 301665, 301666, 301667, 301192, 301193, 391013, *range(3130124, 3130128))
SWEEPS = (*range(3118001, 3118007), 3118009, 3118010)


class Assets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.world = SimpleNamespace(tw=cls.tw)
        cls.items = NormalItems.load(cls.tw)

    def setUp(self):
        self.state = dict(base=dict(school=1, level=109, exp=self.tw.level_start(109),
                                    gold=1_000_000), attr={}, tasks_data={})
        self.items.initialize(self.state)
        diamonds.DiamondItems.load(self.tw).initialize(self.state)
        equipment.initialize(self.state, self.tw)

    def grant(self, no, count=1, bind=0):
        self.items.grant(self.state, no, count, bind=bind)
        bag = self.state[destination(self.tw, no)]
        return next(k for k, v in item_entries(bag) if v['No'] == no and v.get('bind', 0) == bind)

    def use(self, keys, counts, now=MONDAY):
        return inventory.use_multi(self.world, self.state, keys, counts, now=now)

    def refused(self, keys, counts, code=None, now=MONDAY):
        before = deepcopy(self.state)
        with self.assertRaises(trade.Refused) as error:
            self.use(keys, counts, now)
        if code is not None:
            self.assertEqual(error.exception.code, code)
        self.assertEqual(self.state, before)

    def test_every_signed_and_unsigned_item_consumes_only_useful_units(self):
        for no in (*range(509030, 509048), *range(509049, 509059)):
            with self.subTest(no=no):
                key = self.grant(no, 4)
                rid, = self.tw.get('stuff_items', no)['related_box_num']
                (axis, step), = self.tw.get('rewards', rid)['zhijie_zengjia_guding_xingge']
                row = self.tw.get('character_attr', axis)
                stop = row['up_limit' if step > 0 else 'down_limit']
                values = self.state.setdefault('character', {}).setdefault('character_values', {})
                values[axis] = stop - step - (1 if step > 0 else -1)
                self.use([key], [4])
                self.assertEqual(self.state['character']['character_values'][axis], stop)
                self.assertEqual(self.state[NORMAL_BAG][key]['wrap_count'], 2)
                self.refused([key], [2])

    def test_cancelled_and_clipped_opposites_and_two_bound_stacks(self):
        a, b = self.grant(509036, 3), self.grant(509037, 3)
        self.refused([a, b], [2, 2])
        cap = self.tw.get('character_attr', 17)['up_limit']
        self.state['character'] = {'character_values': {17: cap - 1}}
        self.use([a, b], [3, 1])
        self.assertEqual(self.state['character']['character_values'][17], cap - 5)
        self.assertEqual([self.state[NORMAL_BAG][k]['wrap_count'] for k in (a, b)], [2, 2])
        second = self.grant(509036, 1, bind=1)
        self.use([second, a], [1, 2])
        self.assertNotIn(second, self.state[NORMAL_BAG])
        self.assertEqual(self.state[NORMAL_BAG][a]['wrap_count'], 2)
        self.assertEqual(self.state['character']['character_values'][17], cap)

    def test_open_limit_is_per_template_and_guarantee_is_required(self):
        first, second = self.grant(508930), self.grant(508930, bind=1)
        self.refused([first, second], [1, 1], stacks.BAD_COUNT)
        self.refused([first], [1], 6)

    def test_game_day_before_first_pill_and_after_periodic_refresh(self):
        key = self.grant(500504, 600)
        daily.refresh(self.state, self.tw, MONDAY - 1)
        limit = self.tw.get('player_max_exp', 109)['routine_exp_max_init']
        unit = self.tw.get('rewards', 61530)['exp'][0]
        self.state[daily.LOCAL].setdefault('events', {})['today_richang_exp'] = limit
        self.refused([key], [1], now=MONDAY - 1)
        self.use([key], [300])
        daily.refresh(self.state, self.tw, MONDAY + 1)
        self.assertEqual(self.state[daily.LOCAL]['events']['today_richang_exp'], limit)
        self.assertEqual(self.state[NORMAL_BAG][key]['wrap_count'], 600 - limit // unit)
        self.refused([key], [1], now=MONDAY + 1)

    def test_sword_box_shares_weekly_currency_budget_even_after_spending(self):
        key = self.grant(503705, 25)
        maximum = self.tw.get('top_limit_wanfa', 10)['max']
        total = maximum // 90
        self.use([key], [total], MONDAY - 1)
        base = self.state['base']
        self.assertEqual(base['black_coin'], 300 * total)
        self.assertEqual(base['festival_coins'][1017], total * 90)
        base['festival_coins'][1017] = 0
        self.refused([key], [1], now=MONDAY - 1)
        self.use([key], [1])
        self.assertEqual(self.state['money_limit_data']['bag'][1017], 90)
        self.assertEqual(self.state['base']['festival_coins'][1017], 90)
        self.state['money_limit_data']['bag'][1017] = maximum
        self.refused([key], [1])

    def test_all_eight_sweeps_require_real_entitlement_and_own_bag(self):
        box = self.grant(503705)
        for no in SWEEPS:
            with self.subTest(no=no):
                key = self.grant(no)
                row = self.tw.get('stuff_items', no)
                self.assertIn(row['clear_instance_no'], self.tw.rows['fuben_rewards'])
                self.refused([key, box], [1, 1], 235259)
                self.state['base']['level'] = row['level_require'] - 1
                self.refused([key], [1], 113838)
                self.state['base']['level'] = row['level_require']
                self.refused([key], [1], 6)

    def test_sword_boxes_keep_distinct_mode_caps_and_one_token_limit(self):
        normal, first = self.grant(503733, 7), self.grant(503705, 17)
        self.use([normal], [6])
        self.refused([normal], [1])
        self.use([first], [16])
        bag = self.state['money_limit_data']['bag']
        self.assertEqual(bag[1017], 6 * 100 + 16 * 90)
        self.refused([first], [1])
        self.use([normal, first], [1, 1], now=MONDAY + 7 * 86400)
        self.assertEqual(self.state['money_limit_data']['bag'][1017], 190)

    def test_all_voucher_recipes_and_unsupported_level_160_goods(self):
        allowed, closed = set(), 0
        for row in self.tw.rows['npcshop_items'].values():
            no = row.get('currency_type')
            if no not in VOUCHERS:
                continue
            with self.subTest(goods=row['goods_no']):
                target = row['prop_equip_no']
                real, bind = day_play.split_bound(target, self.tw)
                state = dict(base={'level': 129})
                self.items.initialize(state)
                self.items.grant(state, no, row['price'], bind=1)
                args = row['npcshop_np'], target, 1, no, row['price']
                if self.tw.get('stuff_items', real).get('level_require', 0) > 129:
                    before = deepcopy(state)
                    with self.assertRaises(trade.Refused):
                        exchange.npc_exchange(state, self.tw, args, MONDAY, True)
                    self.assertEqual(state, before)
                    closed += 1
                    continue
                self.assertEqual(exchange.npc_exchange(state, self.tw, args, MONDAY, True), {})
                allowed.add(no)
                bag = state[destination(self.tw, real)]
                (_, item), = item_entries(bag)
                self.assertEqual((item['No'], item.get('bind', 0), item['wrap_count']), (real, bind, 1))
                self.assertFalse(any(v['No'] == no for _, v in item_entries(state[destination(self.tw, no)])))
        self.assertEqual(allowed, set(VOUCHERS))
        self.assertEqual(closed, 17)

    def test_socketed_or_improved_equipment_stops_entire_decomposition(self):
        state = self.state
        plain = equipment.grant(state, self.tw, 101101)
        gem = equipment.grant(state, self.tw, 101101)
        jade = equipment.grant(state, self.tw, 103107)
        powered = equipment.grant(state, self.tw, 101101)
        self.grant(303002)
        self.grant(302001)
        self.assertEqual(equip_gems.socket(state, self.tw, gem.encode(), 1, 303002)[0], 0)
        self.assertEqual(equip_upgrade.enhance(state, self.tw, powered.encode(), 302001, 1), 0)
        state[BAG][jade]['mingzhui_slot'] = 3165003
        equipment.validate(state, self.tw)
        for key in (jade, gem, powered):
            before = deepcopy(state)
            self.assertNotEqual(bag_decompose.decompose_one(self.world, state, key.encode(), 1).err, 0)
            result = bag_decompose.decompose_many(self.world, state, [plain.encode(), key.encode()])
            self.assertNotEqual(result.err, 0)
            self.assertEqual(state, before)
        self.assertEqual(bag_decompose.decompose_one(self.world, state, plain.encode(), 1).err, 0)

    def test_only_server_sees_binding_through_replacement_transfer_and_clear(self):
        verify_permissions(CATALOG)
        s = self.state
        source, target = (equipment.grant(s, self.tw, 101101) for _ in range(2))
        self.grant(303002, bind=1)
        self.grant(303020)
        for no in (303002, 303020, 303002):
            self.assertEqual(equip_gems.socket(s, self.tw, source.encode(), 1, no)[0], 0)
        gear = s[BAG][source]
        self.assertNotIn('_diamond_bind', CATALOG.children[BAG].item.project(gear, View.OWNER))
        self.assertEqual(gear['_diamond_bind'], {1: 1})
        gear['_diamond_bind'][2] = 1
        with self.assertRaises(FieldError):
            equipment.validate(s, self.tw)
        del gear['_diamond_bind'][2]
        exchange.transfer_gems(s, self.tw, (source, target, {}, 1))
        self.assertNotIn('_diamond_bind', gear)
        self.assertEqual(s[BAG][target]['_diamond_bind'], {1: 1})
        plans.clear(s, self.tw, target, stages_only=False)
        equipment.validate(s, self.tw)
        self.assertEqual({v['No']: v.get('bind', 0) for _, v in item_entries(s[diamonds.BAG])},
                         {303002: 1, 303020: 0})

    def test_plan_switch_preserves_bound_and_unbound_instances(self):
        s = self.state
        p12_growth_trade.restore(s)
        key = equipment.grant(s, self.tw, 101101)
        equipment.move(s, self.tw, key, remove=False)
        self.grant(303002, bind=1)
        self.grant(303020)
        self.assertEqual(equip_gems.socket(s, self.tw, key.encode(), 1, 303002)[0], 0)
        plans.diamond_plan(s, self.tw, 2, MONDAY, unlock=True)
        gem = self.tw.get('stuff_items', 303020)
        s[p12_growth_trade.PLANS][2] = {1: {1: dict(diamond_type=gem['gem_prop'],
                                                    diamond_level=gem['gem_level'])}}
        plans.diamond_plan(s, self.tw, 2, MONDAY, unlock=False)
        self.assertNotIn('_diamond_bind', s[WORN][key])
        (_, item), = item_entries(s[diamonds.BAG])
        self.assertEqual((item['No'], item['bind']), (303002, 1))
        cd = self.tw.get('diamond_fangan', 1)['diamonds_config_switch_cd']
        plans.diamond_plan(s, self.tw, 1, MONDAY + cd, unlock=False)
        self.assertEqual(s[WORN][key]['_diamond_bind'], {1: 1})
        equipment.validate(s, self.tw)

    def test_normal_and_advanced_inherit_reject_low_power_and_wrong_slot(self):
        s = self.state
        src, dst, wrong = (equipment.grant(s, self.tw, no) for no in (109107, 109108, 101101))
        self.grant(302001, 3)
        for key, count in ((src, 1), (dst, 2)):
            self.assertEqual(equip_upgrade.enhance(s, self.tw, key.encode(), 302001, count), 0)
        s[BAG][src]['passive_skill'] = 18
        for slots in ([], [-1]):
            for target, code in ((dst, equip_growth.INHERIT_EMPTY), (wrong, equip_growth.INHERIT_SLOT)):
                before = deepcopy(s)
                args = src, target, True, False, False, slots, slots, b''
                self.assertEqual(deep.inherit(s, self.tw, *args), code)
                self.assertEqual(s, before)

    def test_card_exact_capacity_overflow_and_three_wallets(self):
        rule = self.tw.get('renwuzhi_card_enhance', 1)
        curve = self.tw.get('renwuzhi_card_enhance_exp', rule['enhance_exp_mode'])
        cap = sum(curve[f'exp_{i}'] for i in range(1, rule['enhance_limit'] + 1))
        power = curve['exp_1']
        gain = int(power * self.tw.get('renwuzhi_card_misc', 1)['enhance_inherit_ratio'])
        state, items = cards_state(self.tw, {
            CARD_A: make_card(CARD_A, 10011, power=cap-gain+1, enhance_level=rule['enhance_limit']-1),
            CARD_B: make_card(CARD_B, 10011, power=power, enhance_level=1)}, level=129)
        before = deepcopy(state)
        self.assertEqual(rw.card_inherit(state, self.tw, CARD_A, CARD_B), rw.ERR_INHERIT_TO_FULL_ENHANCE)
        self.assertEqual(state, before)
        state[rw.CARDS_ROOT][CARD_A]['power'] -= 1
        self.assertEqual(rw.card_inherit(state, self.tw, CARD_A, CARD_B), 0)
        self.assertEqual(state[rw.CARDS_ROOT][CARD_A]['power'], cap)
        no = self.tw.get('renwuzhi_draw_card', 1)['stuff'][0]
        price = self.tw.get('renwuzhi_goods_price', no)['num']
        state['base'].update(diamond=price-2, free_diamond=1, festival_coins={2000: 1})
        before = deepcopy(state)
        self.assertEqual(rw.buy_stuff(state, self.tw, items, False, {no: 1}, 1, MONDAY)[0]['e_c'],
                         rw.ERR_DRAW_MONEY_NOT_ENOUGH)
        self.assertEqual(state, before)
        self.assertEqual(rw.buy_stuff(state, self.tw, items, True, {no: 1}, 1, MONDAY)[0]['e_c'], 0)
        base = state['base']
        self.assertEqual((base['diamond'], base['free_diamond'], base['festival_coins'][2000]), (0, 0, 0))
