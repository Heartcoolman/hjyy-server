"""TW 63.1.1.79 server-only draft. No production fallback or fixture row overrides."""
from collections import ChainMap
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import SkipTest, TestCase

from hjyy.protocol.entity_id import new_id
from hjyy.services import day_play, fuyuan, item_routing, life_skills as life, trade
from hjyy.services import xingdang_growth as growth, xingdang_specials as special, xingshang_yabiao as escort
from hjyy.services.task_items import item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import p7_life_craft, xingdang
from hjyy.sync.live import CATALOG
from tests.unit.test_p7b_xingdang_growth import NOW, TW, character, count
from hjyy.services.tw_table_loader import load_table


def with_extra(tw):
    extra = {}
    folder = Path(__file__).resolve().parents[2] / 'data/tw/supplements/tw-typed-wave3d1-life-xingdang/tables'
    for name in ('spaces.s5.interactSpStuff', 'spaces.s5.interactSpStuffDetail',
                 'elite_chef_flow_path', 'elite_chef_menu_normal', 'elite_chef_reborn_menu_unlock_rule',
                 'grave_rob_auto_level', 'grave_rob_auto_grow'):
        if name not in tw.rows:
            path = folder / (name + '.json')
            if not path.is_file():
                raise SkipTest(f'Pending typed export: {name}')
            extra[name] = load_table(path)
    return TwData(ChainMap(extra, tw.rows))


def process():
    # elite_chef_flow_path[3158242] via chef_cook_process.get_process_data:167.
    return dict(add_stuff=[[3158910]], op=[1], undertake=[[]], shenxiangu=0)


class Contracts(TestCase):
    def test_level_costs_use_current_or_next_rows_as_shown(self):
        tw = with_extra(TW)
        for job, token, cost in ((1, 49, 5), (2, 52, 100), (3, 60, 250), (4, 62, 200)):
            with self.subTest(job=job):
                state = character(identity=job)
                identity = state['identity']
                field = growth.LEVEL_FIELDS[job]
                identity[field] = 1
                identity['business_fee_value'] = {token: cost - 1}
                before = deepcopy(state)
                self.assertEqual(growth.upgrade_level(state, tw)[0], growth.ERR_NOT_ENOUGH_BUNISS_TOKEN)
                self.assertEqual(state, before)
                identity['business_fee_value'][token] += 1
                self.assertEqual(growth.upgrade_level(state, tw), (0, {'level': 2}))
                self.assertEqual(identity['business_fee_value'][token], 0)
                identity[field] = 50
                self.assertEqual(growth.upgrade_level(state, tw)[0], growth.ERR_MAX_LEVEL)
                CATALOG.validate(state)

    def test_victory_and_turtle_reward_wallets_are_distinct(self):
        for job, token, reward, gain in (
                (4, 62, TW.get('haoxia_npc_config', 1)['hero_success'], 75),
                (3, 60, TW.get('trader_turtle_level', 1)['reward_be_touched'], 100)):
            state = character(identity=job)
            for _ in range(3):
                growth.reward(state, TW, reward, bound=True, now=NOW)
            self.assertEqual(state['identity']['business_fee_value'], {token: gain * 3})
            self.assertEqual(growth.upgrade_level(state, TW)[0], 0)
            if job == 4:
                self.assertEqual(state['identity']['haoxia_level_progress'], 25)
            self.assertEqual(state['identity']['business_fee_value'][token], 25 if job == 4 else 50)

    def test_fuyuan_sign_47_credits_only_the_active_escort_bonus(self):
        state = character(level=50, exp=TW.level_start(50), gold=fuyuan.price(TW, 0, 0))
        xingdang.initialize(state, TW, NOW)

        def sign_47(numbers, weights):
            self.assertIn(47, numbers)
            return [47]

        self.assertEqual(fuyuan.draw(state, TW, 18010, 0, NOW, SimpleNamespace(choices=sign_47)), (0, 47))
        self.assertEqual(fuyuan.accept(state, SimpleNamespace(tw=TW), NOW), (0, 47))
        before = deepcopy(state)
        self.assertEqual(fuyuan.active_buffs(state, TW, NOW), (140049, 140002))
        self.assertEqual(fuyuan.bonus_rewards(state, TW, 88099, NOW), (55578,))
        expiry = fuyuan.summary(state, TW, NOW)['expires_at']
        self.assertTrue(fuyuan.active_buffs(state, TW, expiry - 1))
        self.assertFalse(fuyuan.active_buffs(state, TW, expiry))
        self.assertEqual(state, before)
        growth.reward(state, TW, 88099, bound=True, now=NOW)
        bonus = state['base']['yueli']
        self.assertTrue(180 <= bonus <= 200)
        growth.reward(state, TW, 88099, bound=True, now=expiry)
        self.assertEqual(state['base']['yueli'], bonus)

    def test_herbal_formula_is_learned_once_and_needs_a_cauldron(self):
        state = character(gold=1000)
        p7_life_craft.initialize(state, TW)
        self.assertEqual(life.learn_skill(state, TW, 1, 2, 1)[0], 0)
        item_routing.grant_stacks(state, TW, [(343052, 2), (904002, 2), (341004, 2)], bind=0)
        key, = (key for key, _ in item_entries(state['normal_stuffs_data']))
        self.assertEqual(life.learn_formula(state, TW, key), 0)
        self.assertEqual(life.learn_formula(state, TW, key), life.HAS_GET_FORMULA)
        self.assertEqual(count(state, 343052), 1)

        def make(when, roll=0):
            return life.craft_formula(state, TW, 3, 2032, '-1', when,
                                      rng=SimpleNamespace(random=lambda: roll))

        before = deepcopy(state)
        with self.assertRaises(trade.Refused) as exc:
            make(NOW)
        self.assertEqual(exc.exception.code, life.COLLECT_TOOL_DUR)
        self.assertEqual(state, before)
        item_routing.grant_stacks(state, TW, [(910001, 1)], bind=0)
        self.assertEqual(make(NOW)['No'], 315001)
        before = deepcopy(state)
        with self.assertRaises(trade.Refused):
            make(NOW)
        self.assertEqual(state, before)
        self.assertEqual(make(NOW + 1, .95)['No'], 0)
        self.assertEqual(count(state, 315001), 1)
        self.assertEqual(state['base']['vitality'], 5996)
        self.assertEqual(count(state, 341004, 'identity_stuffs_data'), 0)
        before = deepcopy(state)
        with self.assertRaises(trade.Refused) as exc:
            make(NOW + 2)
        self.assertEqual(exc.exception.code, life.LACK_STUFF)
        self.assertEqual(state, before)
        CATALOG.validate(state)

    def test_untrusted_dish_and_insufficient_energy_cannot_charge(self):
        tw = with_extra(TW)
        state = character(identity=1)
        state['identity'].update(new_identity_level=1, new_identity_jingli=99)
        item_routing.grant_stacks(state, tw, [(3158910, 1)], bind=0)
        before = deepcopy(state)
        for args in (process(), dict(process(), op=[5]), dict(process(), undertake=[[0]]),
                     dict(process(), add_stuff=[[]]), dict(process(), shenxiangu=1)):
            self.assertNotEqual(special.cook(state, tw, args)[0], 0)
            self.assertEqual(state, before)

    def test_failed_sale_cannot_charge_either_wallet(self):
        seller = character(identity=1, gold=1000)
        buyer = character()
        item_routing.grant_stacks(seller, TW, [(3158242, 1)], bind=0)
        iid, = (k for k, _ in item_entries(seller[special.DISHES]))
        price = TW.get('chef_commerce_shop_goods', 3158242)['price']
        code, sale = special.shop_sell(seller, TW, NOW, iid, price, [], market=True)
        self.assertEqual(code, 0)
        sid = sale['sid']
        before = deepcopy((seller, buyer))
        self.assertEqual(special.purchase(buyer, seller, TW, sid, price, 3158242)[0],
                         special.ERR_NOT_ENOUGH_MONEY)
        self.assertEqual(special.purchase(seller, seller, TW, sid, price, 3158242)[0],
                         special.ERR_NOT_BUY_SELF)
        self.assertEqual((seller, buyer), before)
        buyer['base']['silver'] = price
        item_routing.grant_stacks(buyer, TW, [(3158242, TW.get('stuff_config', 28)['initial_num'])], bind=0)
        before = deepcopy((seller, buyer))
        self.assertEqual(special.purchase(buyer, seller, TW, sid, price, 3158242)[0],
                         special.ERR_STUFF_FULL)
        self.assertEqual((seller, buyer), before)
        self.assertEqual(special.shop_unsell(seller, TW, sid)[0], 0)
        self.assertEqual(count(seller, 3158242, special.DISHES), 1)

    def test_escort_checks_entry_position_and_refunds_original_binding_once(self):
        data = character()
        roster = tuple(sorted(new_id() for _ in range(TW.get('play_index', 33)['require_players'])))
        def at(npc):
            return escort.party(escort.Party(escort.OK, roster, *escort.stop(TW, npc)))

        with at(0):
            self.assertEqual(escort.request(data, TW, NOW, False)[0], escort.ERR_CONSUME_FAIL)
        item_routing.grant_stacks(data, TW, [(323009, 1)], bind=1)
        with at(1):
            self.assertEqual(escort.request(data, TW, NOW, False)[0], escort.ERR_MACHE_FAR)
        with at(0):
            self.assertEqual(escort.request(data, TW, NOW, False)[0], 1)
            self.assertEqual(escort.change_dest(data, TW, NOW, 8)[0], escort.ERR_FINISH)
            self.assertEqual(escort.change_dest(data, TW, NOW, 1)[0], 1)
        with at(1):
            escort.inventory(data, TW, NOW, 1)
            self.assertEqual(escort.buy(data, TW, NOW, 1, 409505, 10, 134, False)[0], 1)
            self.assertEqual(escort.sell(data, TW, NOW, 1, {409505: 10},
                                         escort.price_rows(TW, 1)[409505]['sale_exp'], False)[0],
                             escort.ERR_INVALID_NPC)
            partial = deepcopy(data)
            partial['base']['yinbing'] = 200000
            with self.assertRaises(day_play.Unsupported):
                escort.finish(partial, TW, NOW, bound=True)
        self.assertEqual(escort.cancel(data, TW, NOW, bound=True)[0], escort.OK)
        self.assertEqual(escort.cancel(data, TW, NOW, bound=True)[0], escort.ERR_NOT_DURING)
        self.assertEqual((data['base']['yinbing'], data['xingshang']['goods']), (0, {}))
        ticket, = (item for _, item in item_entries(data['normal_stuffs_data']))
        self.assertEqual((ticket['No'], ticket['wrap_count'], ticket['bind']), (323009, 1, 1))
        self.assertFalse(data['yabiao']['reward_count'])
