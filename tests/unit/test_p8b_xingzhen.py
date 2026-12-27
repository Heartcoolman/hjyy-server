"""P8-B 浮生星阵 (renwuzhi) + 紫微斗数 (ziwei): TW 63.1.1.79 tables, rules and routes."""
import asyncio
import base64
import copy
import random
import re
import time
import unittest
from collections import Counter
from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p8_xingzhen as imp
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import day_play
from hjyy.services import p8_renwuzhi as rw
from hjyy.services import p8_ziwei as zw
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import p8_xingzhen as p8
from hjyy.sync.p10_inventory import ROOTS as INVENTORY, STAR_BAG
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE, LIVE_VERSION
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions

CARD_A = 'A' * 16
CARD_B = 'B' * 16
CARD_C = 'C' * 16
CARD_Z = 'Z' * 16


def ts(*parts):
    return int(datetime(*parts, tzinfo=ZoneInfo('Asia/Taipei')).timestamp())


NOW = ts(2023, 4, 10, 12, 0, 0)
NOW11 = ts(2023, 3, 1, 12, 0, 0)
BEFORE_CHANGE = ts(2023, 1, 10, 12, 0, 0)


def bag_count(state, number):
    return sum(item.get('wrap_count', 0) for root in (NORMAL_BAG, STAR_BAG)
               for _, item in item_entries(state.get(root, {})) if item.get('No') == number)


def ref_weighted(rng, pairs, weight_index):
    pairs = tuple(pairs)
    total = sum(int(p[weight_index]) for p in pairs if int(p[weight_index]) > 0)
    if total <= 0:
        return None
    roll = rng.randrange(total)
    for pair in pairs:
        weight = int(pair[weight_index])
        if weight <= 0:
            continue
        if roll < weight:
            return pair
        roll -= weight
    return None


def fresh_state(tw, items_map=None, gold=0, level=160):
    state = {'base': {'gold': gold, 'level': level}}
    items = NormalItems.load(tw)
    items.initialize(state)
    for number, amount in (items_map or {}).items():
        items.grant(state, number, amount)
    return state, items


def make_card(cid, no, namesake=0, power=0, enhance_level=0, rank=0, refine_info=None):
    return {
        'ID': cid, 'No': no, 'namesake': namesake, 'power': power,
        'enhance_level': enhance_level, 'rank': rank, 'custom_wuzhi': 0,
        'refine_info': copy.deepcopy(refine_info or {}),
    }


def cards_state(tw, cards, bag=None, gold=0, level=160, root_extra=None):
    state, items = fresh_state(tw, bag, gold, level)
    root = {
        'equip_plans': {}, 'current_plan': 0, 'current_buffs': {},
        'current_passive_skills': {}, 'can_diy_card_nos': [],
    }
    root.update(copy.deepcopy(cards))
    if root_extra:
        root.update(copy.deepcopy(root_extra))
    state[p8.CARDS_ROOT] = root
    return state, items


def ziwei_nodes(order, stage, level, exp=0):
    return {f'{d}_{order}_{stage}': {'level': level, 'exp': exp}
            for d in (1, 2, 3, 4)}


def break_state(tw, root, count=0, gold=0):
    state, _items = fresh_state(tw, {3118023: count} if count else {}, gold)
    state[p8.ZIWEI_ROOT] = copy.deepcopy(root)
    return state


class Tables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_ziwei_tables_match_the_tw_client_rules(self):
        tw = self.tw
        base = tw.rows['ziwei_upgrade_base']
        self.assertEqual(len(base), 36)
        levels = (5, 11, 20, 25, 31, 40, 45, 51, 60)
        unlocks = (0, 5, 11, 20, 25, 31, 40, 45, 51)
        index = 0
        for stage in range(3):
            for order in (1, 2, 3):
                row = base[f'1_{order}_{stage}']
                self.assertEqual(row['level'], levels[index])
                self.assertEqual(row['unlock_level'], unlocks[index])
                self.assertEqual(row['tp_level'], stage)
                self.assertEqual(row['level_up_exp'], 3)
                index += 1
        outer = tw.rows['ziwei_break_limit']
        self.assertEqual(sorted(outer), [1, 2, 3])
        self.assertEqual([outer[i]['start_level'] for i in (1, 2, 3)], [20, 40, 60])
        self.assertEqual([outer[i]['level_up_item'] for i in (1, 2, 3)],
                         [(3118023,)] * 3)
        self.assertEqual([outer[i]['level_up_item_num'][0] for i in (1, 2, 3)],
                         [10, 12, 15])
        self.assertEqual([outer[i]['level_up_bronze'] for i in (1, 2, 3)],
                         [1500000, 2100000, 3000000])
        inner = tw.rows['ziwei_break_inner_limit']
        self.assertEqual(sorted(inner), [5, 11, 20, 25, 31, 40, 45, 51, 60])
        self.assertEqual([inner[i]['level_up_item_num'][0] for i in sorted(inner)],
                         [2, 5, 10, 3, 6, 12, 5, 8, 15])
        self.assertEqual([inner[i]['level_up_bronze'] for i in sorted(inner)],
                         [500000, 1000000, 1500000, 1700000, 1900000,
                          2100000, 2400000, 2700000, 3000000])
        limit = tw.rows['ziwei_upgrade_limit'][1]
        self.assertEqual(limit['level_all'], 60)
        for stage in range(3):
            self.assertEqual((limit[f'level_{stage}_1'], limit[f'level_{stage}_2'],
                              limit[f'level_{stage}_3']), (5, 6, 9))
        cost = tw.rows['ziwei_upgrade_cost'][1]
        self.assertEqual(cost['spend_dis'], (0.35, 0.7))
        self.assertEqual(cost['spend_times'], 2)
        self.assertEqual(cost['item_exp'], 100)
        self.assertEqual(cost['level_up_item'], (3118022,))
        self.assertEqual(cost['level_up_item_num'], (3,))
        self.assertEqual(cost['level_up_bronze'], 10000)
        self.assertEqual(tw.rows['ziwei_upgrade_prop_add'][17]['level_1'], 1)
        self.assertEqual(tw.rows['ziwei_upgrade_prop_add'][17]['level_5'], 12)
        self.assertEqual(tw.rows['ziwei_upgrade_prop_add'][17]['level_60'], 485)
        self.assertEqual(tw.rows['ziwei_level_factor'][160]['collect_factor'], 1.0)
        self.assertAlmostEqual(tw.rows['ziwei_level_factor'][1]['collect_factor'],
                               0.214285714286)
        self.assertEqual(sorted(tw.rows['ziwei_skill_data']), [20, 40, 60])

    def test_renwuzhi_draw_tables(self):
        tw = self.tw
        pools = tw.rows['renwuzhi_draw_card']
        self.assertEqual(sorted(pools), [1, 4, 5, 6, 7, 8, 10, 11, 13, 14, 15, 16, 17])
        pool1 = pools[1]
        self.assertEqual((pool1['type'], pool1['stuff_type']), (1, 2))
        self.assertEqual(pool1['stuff'], (3154012, 3154013, 3154014))
        self.assertEqual(pool1['consume'], (1, 10))
        self.assertEqual(pool1['day_limit'], 15000)
        self.assertEqual(pool1['rarity_list'], (3, 4))
        self.assertEqual(pool1['latest_trigger'], 30)
        self.assertEqual((pool1['reward_base'], pool1['reward_base_c']), (92786, 92898))
        self.assertEqual((pool1['extra_reward'], pool1['extra_reward_c']), (92811, 92923))
        self.assertEqual(pool1['reward_change_time'], (2023, 1, 20, 5, 0, 0))
        self.assertEqual(pool1['hundred_lottery'], (3154015, 1))
        pool7 = pools[7]
        self.assertEqual((pool7['type'], pool7['stuff']), (4, (3169164,)))
        pit = (pool7['start_time'], pool7['end_time'])
        self.assertEqual(pit, ((2023, 4, 7, 10, 0, 0), (2023, 4, 21, 5, 0, 0)))
        self.assertEqual(pool7['condition_times'], 500)
        self.assertEqual(pool7['condition_reward'],
                         ((508490, 1), (508491, 1), (508492, 1), (508493, 1)))
        self.assertEqual(pool7['return_reward'], (1, 2, 3, 4, 5))
        pool11 = pools[11]
        self.assertEqual(pool11['condition_times_more'], (500, 1200))
        self.assertEqual(pool11['condition_id'], (1, 2))
        self.assertEqual(pool11['return_reward'], (20, 21, 22, 23, 24, 25))
        self.assertEqual(tw.rows['renwuzhi_consts'][1]['free_stuff'], (3154010, 3154011))
        self.assertEqual(sorted(tw.rows['renwuzhi_multi_baodi']), [1, 2])
        self.assertEqual(tw.rows['renwuzhi_multi_baodi'][1]['reward_stuff'],
                         ((509404, 1), (509405, 1), (509406, 1),
                          (509407, 1), (509408, 1)))
        self.assertEqual(len(tw.rows['renwuzhi_multi_fanli']), 25)
        self.assertEqual(tw.rows['renwuzhi_multi_fanli'][1]['normal_reward_stuff'],
                         (510095, 1))
        self.assertEqual(len(tw.rows['renwuzhi_draw_card_theme_colletion_reward']), 21)
        theme1 = tw.rows['renwuzhi_draw_card_theme_colletion_reward'][1]
        self.assertEqual(theme1['unlock_condition'],
                         ((170011, 1), (170012, 1), (170013, 1), (170014, 1)))
        self.assertEqual(theme1['personal_reward'], ((3105178, 1),))
        self.assertIn(170014, tw.rows['renwuzhi_collect_effect'])
        self.assertEqual(tw.rows['renwuzhi_refine']['1']['xl_token_cost'], (3, 100000))
        self.assertEqual(tw.rows['renwuzhi_refine']['1']['xl_cost'],
                         ((3154201, 40), (3154202, 10), (3154203, 1)))
        self.assertEqual(tw.rows['renwuzhi_refine']['3']['xl_cost'],
                         ((3154201, 200), (3154202, 50), (3154203, 5),
                          (3154204, 1)))
        self.assertIn(170014, tw.rows['renwuzhi_refine']['2']['xl_exclude_nos'])
        self.assertEqual(tw.rows['renwuzhi_refine_attr'][1]['valid_numeric'],
                         ('CON', 20))
        self.assertEqual(tw.rows['renwuzhi_refine_quality']['1_1']['quality_range'],
                         (5, 19))
        self.assertEqual(tw.rows['renwuzhi_refine_attr_weight']['1']['weight_pairs'],
                         ((1, 100), (2, 100), (3, 100), (4, 100), (5, 60)))
        self.assertEqual(
            tw.rows['renwuzhi_refine_quality_weight']['1']['weight_pairs'],
            (('1_1', 200), ('1_2', 400), ('1_3', 300), ('1_4', 100), ('1_5', 40)))
        self.assertEqual(sorted(tw.rows['renwuzhi_card_enhance']), [1, 2, 3, 4, 5])
        misc = tw.rows['renwuzhi_card_misc'][1]
        self.assertEqual(misc['enhance_stuff'], (3154101, 3154102, 3154103, 3154104))
        self.assertEqual(misc['plan_switch_cd'], 3)
        self.assertEqual(misc['enhance_inherit_ratio'], 0.8)

    def test_card_task_poker_tables(self):
        tw = self.tw
        self.assertEqual(len(tw.rows['renwuzhi_card']), 457)
        card = tw.rows['renwuzhi_card'][10011]
        self.assertEqual((card['rarity'], card['enhance_mode'], card['rankup_mode'],
                          card['value_collect'], card['dismantle_reward']),
                         (1, 1, 1, 10011, (83202,)))
        card4 = tw.rows['renwuzhi_card'][170014]
        self.assertEqual((card4['rarity'], card4['enhance_mode'], card4['rankup_mode'],
                          card4['dismantle_reward']), (4, 4, 4, (83205,)))
        rankup1 = tw.rows['renwuzhi_card_rankup'][1]
        self.assertEqual(rankup1['rankup_limit'], 2)
        self.assertEqual(rankup1['rankup_cost'][0][0], (3154201, 2))
        self.assertEqual(rankup1['rankup_cost'][1][0], (3154201, 4))
        self.assertEqual(rankup1['rankup_cost_sp'], (1, 2))
        exp1 = tw.rows['renwuzhi_card_enhance_exp'][1]
        self.assertEqual((exp1['exp_1'], exp1['exp_2'], exp1['exp_3']),
                         (5000, 10000, 15000))
        exp4 = tw.rows['renwuzhi_card_enhance_exp'][4]
        self.assertEqual((exp4['exp_1'], exp4['exp_10']), (62500, 1500000))
        self.assertEqual(tw.rows['renwuzhi_card_numeric']['10011_0']['valid_numeric_list'],
                         (('HP_MAX', 62), ('M_DEF', 2), ('PVP_DMG_UP', 8)))
        self.assertEqual(tw.rows['renwuzhi_card_numeric']['10011_2']['valid_numeric_list'],
                         (('HP_MAX', 124), ('M_DEF', 4), ('PVP_DMG_UP', 16)))
        self.assertEqual(
            tw.rows['renwuzhi_card_numeric']['170014_5']['valid_numeric_list'],
            (('HP_MAX', 620), ('M_ATK_MAX', 20), ('M_ATK_MIN', 10), ('HIT', 40)))
        self.assertEqual(len(tw.rows['renwuzhi_card_numeric_factor']), 160)
        self.assertEqual(
            tw.rows['renwuzhi_card_numeric_factor'][1]['collect_factor'],
            0.214285714286)
        self.assertEqual(
            tw.rows['renwuzhi_card_numeric_factor'][160]['collect_factor'], 1.0)
        self.assertEqual(sorted(tw.rows['renwuzhi_task_story']),
                         [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 14, 15])
        story1 = tw.rows['renwuzhi_task_story'][1]
        self.assertEqual(len(story1['show_task']), 17)
        self.assertEqual(story1['show_task'][0], 42181)
        self.assertEqual((story1['stage_num_1'], story1['stage_num_2'],
                          story1['stage_num_3']), (10, 20, 30))
        self.assertEqual((story1['stage_reward_1'], story1['stage_reward_2'],
                          story1['stage_reward_3']), (83208, 83209, 83210))
        self.assertEqual(len(tw.rows['renwuzhi_task_story_node']), 495)
        nodes = tw.rows['renwuzhi_task_story_node']
        self.assertEqual(nodes[42181]['save_point'], 42181)
        self.assertNotIn('save_point', nodes[42190])
        self.assertEqual(nodes[42275]['save_point'], 42199)
        poker = tw.rows['renwuzhi_poker_param'][1]
        self.assertEqual(poker['name_limit'], 11)
        self.assertEqual(poker['buy_chouma'],
                         ((1, 10000, 1000), (2, 100000, 1000), (3, 100000, 1000)))
        self.assertEqual(tw.rows['stuff_items'][3154101]['enhance_card_exp'], 10000)
        self.assertEqual(tw.rows['stuff_items'][3154102]['enhance_card_exp'], 50000)
        self.assertEqual(tw.rows['stuff_items'][3154103]['enhance_card_exp'], 400000)
        self.assertEqual(tw.rows['stuff_items'][3154104]['enhance_card_exp'], 2000000)
        self.assertEqual(tw.rows['stuff_items'][508490]['shangcheng_box_auto_open'], 1)
        self.assertNotIn('shangcheng_box_auto_open', tw.rows['stuff_items'][508513])

    def test_service_constants_match_the_tw_client_evidence(self):
        self.assertEqual((zw.ERR_NO_MINGPU_CAN_UPGRADE, zw.ERR_NO_STUFF_UPGRADE,
                          zw.ERR_NO_GOLD_UPGRADE, zw.ERR_NO_STUFF_BREAK,
                          zw.ERR_NO_GOLD_BREAK, zw.ERR_CURRENT_LEVEL_CANNOT_BREAK),
                         (143151, 143152, 143153, 143154, 143155, 143156))
        self.assertEqual((zw.EVENT_UPGRADE, zw.EVENT_BREAK),
                         ('e_ziwei_upgrade', 'e_ziwei_break'))
        self.assertEqual((zw.LEVEL_ALL, zw.DAY_RESET_HOURS), (60, 5))
        self.assertEqual((rw.EVENT_BUY_STUFF, rw.EVENT_DRAW_ONCE, rw.EVENT_DRAW_TEN,
                          rw.EVENT_RECEIVE_EXTRA_REWARD,
                          rw.EVENT_RECEIVE_MONTHLY_BAODI_REWARD, rw.EVENT_DRAW_100,
                          rw.EVENT_EXCHANGE_STUFF,
                          rw.EVENT_RECEIVE_THEME_COLLECTION_REWARD,
                          rw.EVENT_RECEIVE_TOTAL_TIMES_REWARD,
                          rw.EVENT_RECEIVE_TOTAL_TIMES_REWARD_NEW,
                          rw.EVENT_RECEIVE_FANLI_REWARD), (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12))
        self.assertEqual((rw.EVENT_POKER_UPDATE_SIGNATURE, rw.DAY_RESET_HOURS,
                          rw.POKER_CHIP_TYPE), (5, 5, 1141))
        self.assertEqual((rw.ERR_DRAW_NOT_OPEN, rw.ERR_DRAW_PAYMENT_NOT_ENOUGH,
                          rw.ERR_DRAW_REJECT_ONLY_IN_BASE,
                          rw.ERR_DRAW_NO_EXTRA_REWARD,
                          rw.ERR_DRAW_DRAW_TOO_MANY_TIMES, rw.ERR_DRAW_REWARD_GOTTEN,
                          rw.ERR_DRAW_NOT_MEET_REWARD, rw.ERR_DRAW_PRE_REWARD),
                         (129313, 129289, 129290, 129291, 102369, 143031,
                          143124, 143332))
        self.assertEqual((rw.ERR_NO_CARD, rw.ERR_MATERIAL_INSUFFICIENT,
                          rw.ERR_ENHANCE_TO_LIMIT, rw.ERR_ENHANCE_MATERIAL_ILLEGAL,
                          rw.ERR_RANKUP_TO_LIMIT, rw.ERR_NAMESAKE_INSUFFICIENT),
                         (129266, 129267, 129268, 129269, 129270, 129271))
        self.assertEqual((rw.ERR_INHERIT_FROM_ZERO_POWER, rw.ERR_INHERIT_TO_FULL_ENHANCE,
                          rw.ERR_INHERIT_FORBID_SELF, rw.ERR_INHERIT_FROM_EQUIPED,
                          rw.ERR_RESOLVE_NOTHING), (129272, 129273, 129274, 129275, 129276))
        self.assertEqual((rw.ERR_INVALID_SLOT, rw.ERR_DUPLICATED_SLOT,
                          rw.ERR_INVALID_PLAN_INDEX, rw.ERR_INVALID_MIAOWU_LINK,
                          rw.ERR_PLAN_INDEX_NOT_CHANGE, rw.ERR_PLAN_WITHIN_SWITCH_CD),
                         (129277, 129278, 129279, 129280, 129281, 129282))
        self.assertEqual((rw.ERR_REFINE_INVALID_TYPE, rw.ERR_REFINE_INVALID_RARITY,
                          rw.ERR_REFINE_INVALID_RANK, rw.ERR_REFINE_INVALID_ENHANCE,
                          rw.ERR_REFINE_INVALID_STUFF, rw.ERR_REFINE_MONEY_INSUFFICIENT,
                          rw.ERR_REFINE_NOTHING_TO_CONFIRM),
                         (129333, 129334, 129335, 129336, 129337, 129338, 129339))
        self.assertEqual((rw.ERR_TASK_HAS_GET, rw.ERR_TASK_HAS_NOT_OPEN,
                          rw.ERR_TASK_START_NUM_NO_ENOUGH, rw.ERR_TASK_NO_CONTINUE,
                          rw.ERR_TASK_NO_BACK, rw.ERR_TASK_NO_BACK_NODE),
                         (102332, 102333, 102335, 102337, 102391, 102392))
        self.assertEqual((rw.ERR_POKER_EXCHANGE_DAY_TIMES_REACH_LIMIT,
                          rw.ERR_POKER_EXCHANGE_MONEY_NOT_ENOUGH), (129255, 129287))
        self.assertEqual((rw.EQUIP_PLAN_INDEX_NUM, rw.EQUIP_PLAN_SLOT_NUM), (3, 5))


class Root(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = replace(LIVE, children={**LIVE.children, **p8.ROOTS})

    def test_permissions_roots_and_base_fields(self):
        verify_permissions(self.schema)
        self.assertEqual(set(p8.ROOTS),
                         {'ziwei_info', 'renwuzhi_cards', 'renwuzhi_draw_card',
                          'renwuzhi_task', 'renwuzhi_poker'})
        doc = property_schema()
        owner = doc['root_entities']['avatar']['properties']
        for root, refs in p8.PERMISSIONS_GROUPS.items():
            self.assertIn(root, owner)
            self.assertEqual(owner[root]['flag_mask'], 10)
            for ref in refs:
                module, name = ref.rsplit('.', 1)
                classes = doc['modules'][
                    'hexm/common/property_define/' + module + '.py']['classes']
                self.assertTrue(any(c['name'] == name for c in classes))
            rule = p8.ROOTS[root]
            self.assertTrue(rule.allows(View.OWNER))
            self.assertTrue(rule.allows(View.STORE))
            self.assertFalse(rule.allows(View.OBSERVER))
        self.assertNotIn('festival_coins', LIVE.children['base'].children)
        coins = p8.BASE_FIELDS['festival_coins']
        self.assertTrue(coins.allows(View.OWNER))
        self.assertTrue(coins.allows(View.STORE))
        self.assertFalse(coins.allows(View.OBSERVER))
        base = LIVE.children['base']
        merged_base = replace(base, children={**base.children, **p8.BASE_FIELDS})
        merged = replace(LIVE, children={
            **LIVE.children, **p8.ROOTS, STAR_BAG: INVENTORY[STAR_BAG], 'base': merged_base})
        verify_permissions(merged)
        props = Properties(1, merged, LIVE_VERSION,
                           {'base': {'level': 1, 'festival_coins': {1141: 5}}})
        self.assertEqual(props.snapshot_root('base', View.STORE)['festival_coins'],
                         {1141: 5})

    def test_restore_fills_defaults_without_overwriting(self):
        state = {
            'base': {'gold': 5},
            'ziwei_info': {'stage': 1,
                           'level': {'1_1_0': {'level': 3, 'exp': 50}}},
            'extra': {'kept': True},
        }
        result = p8.restore(state)
        self.assertIs(result, state)
        self.assertEqual(state['base'], {'gold': 5})
        self.assertEqual(state['extra'], {'kept': True})
        ziwei = state['ziwei_info']
        self.assertEqual(ziwei['stage'], 1)
        self.assertEqual(ziwei['level']['1_1_0'], {'level': 3, 'exp': 50})
        for direction in (2, 3, 4):
            self.assertEqual(ziwei['level'][f'{direction}_1_0'], {'level': 0, 'exp': 0})
        self.assertEqual(ziwei['upgrade_daily_times'], 0)
        self.assertEqual(ziwei['dunwu_daily_times'], 0)
        self.assertEqual(ziwei['daily_reset_day'], 0)
        self.assertEqual(state['renwuzhi_cards'], {
            'equip_plans': {}, 'current_plan': 0, 'current_buffs': {},
            'current_passive_skills': {}, 'can_diy_card_nos': []})
        self.assertEqual(state['renwuzhi_draw_card'], {})
        self.assertEqual(state['renwuzhi_task'], {
            'cycle_start_num': 0, 'cycle_start_num_refresh_ts': 0, 'stories': {},
            'back_node_ending_value': {}, 'back_node_task_var': {},
            'back_node_route': {}})
        self.assertEqual(state['renwuzhi_poker'], {
            'signature': '', 'token_purchase_day_times': 0,
            'token_game_delta': 0, 'renwuzhi_couple': {}})
        self.assertEqual(p8.ziwei_default_nodes(), {
            f'{d}_1_0': {'level': 0, 'exp': 0} for d in (1, 2, 3, 4)})
        with self.assertRaises(TypeError):
            p8.restore([])

    def test_restore_pool_indices_lottery_and_progress_are_idempotent(self):
        from hjyy.sync.live import CATALOG, restore_p8
        data = {p8.DRAW_ROOT: {
            7: dict(total_draw_times_reward=dict(draw_times=500, received=NOW)),
            8: dict(xy_lottery=dict(pool_index=8, reward_records={1: NOW})),
        }, 'valentine': {'pre_task_finished': True}}
        CATALOG.validate(data)
        self.assertTrue(restore_p8(data, self.tw))
        stored = CATALOG.project(data, View.STORE)
        self.assertFalse(restore_p8(data, self.tw))
        self.assertEqual(stored, CATALOG.project(data, View.STORE))
        owner = CATALOG.project(data, View.OWNER)
        self.assertIs(owner['valentine']['pre_task_finished'], True)
        pools = owner[p8.DRAW_ROOT]
        self.assertEqual(set(pools), set(self.tw.rows[p8.DRAW_ROOT]))
        self.assertEqual(pools[7]['total_draw_times_reward']['received'], NOW)
        self.assertEqual(pools[7]['total_draw_times_reward']['draw_times'], 500)
        self.assertEqual(pools[8]['xy_lottery'], {1: dict(reward_records={1: NOW}, reward_pool={})})
        self.assertEqual(pools[13]['xy_lottery'][1]['reward_records'], {})
        self.assertFalse({p8.DRAW_ROOT, 'valentine'} & CATALOG.project(data, View.OBSERVER).keys())

    def test_properties_projection_hides_server_only_bookkeeping(self):
        state = {'base': {'level': 160, 'gold': 0}}
        p8.restore(state)
        state[p8.ZIWEI_ROOT]['daily_reset_day'] = 123
        state[p8.ZIWEI_ROOT]['upgrade_daily_times'] = 2
        cards = state[p8.CARDS_ROOT]
        cards['equip_plans'] = {
            1: {'miaowu': 0, 'miaowu_link': 0, 'link_category': 0, CARD_A: 1},
            'last_switch_ts': 999,
        }
        cards['current_plan'] = 1
        cards['current_buffs'] = {1: 2}
        cards['current_passive_skills'] = {3: 4}
        cards['diy_is_saving'] = 1
        cards['can_diy_card_nos'] = [10011]
        cards[CARD_A] = make_card(CARD_A, 10011)
        pool = rw.normalize_pool(None, 1, NOW)
        state[p8.DRAW_ROOT] = {1: pool}
        task = state[p8.TASK_ROOT]
        task['cycle_start_num_refresh_ts'] = 77
        task['back_node_route'] = {42216: 1}
        state[p8.POKER_ROOT]['token_balance'] = 5
        state[p8.POKER_ROOT]['purchase_reset_day'] = 4
        props = Properties(1, self.schema, LIVE_VERSION, state)
        ziwei_owner = props.snapshot_root(p8.ZIWEI_ROOT, View.OWNER)
        self.assertNotIn('daily_reset_day', ziwei_owner)
        self.assertEqual(ziwei_owner['upgrade_daily_times'], 2)
        self.assertEqual(props.snapshot_root(p8.ZIWEI_ROOT, View.STORE)
                         ['daily_reset_day'], 123)
        cards_owner = props.snapshot_root(p8.CARDS_ROOT, View.OWNER)
        self.assertNotIn('current_buffs', cards_owner)
        self.assertNotIn('current_passive_skills', cards_owner)
        self.assertNotIn('diy_is_saving', cards_owner)
        self.assertNotIn('last_switch_ts', cards_owner['equip_plans'])
        self.assertNotIn('link_category', cards_owner['equip_plans'][1])
        self.assertEqual(cards_owner['equip_plans'][1][CARD_A], 1)
        self.assertEqual(cards_owner['current_plan'], 1)
        self.assertEqual(cards_owner['can_diy_card_nos'], [10011])
        self.assertEqual(cards_owner[CARD_A]['No'], 10011)
        cards_store = props.snapshot_root(p8.CARDS_ROOT, View.STORE)
        self.assertNotIn('diy_is_saving', cards_store)
        self.assertEqual(cards_store['equip_plans']['last_switch_ts'], 999)
        self.assertEqual(cards_store['equip_plans'][1]['link_category'], 0)
        draw_owner = props.snapshot_root(p8.DRAW_ROOT, View.OWNER)
        draw_store = props.snapshot_root(p8.DRAW_ROOT, View.STORE)
        self.assertNotIn('draw_reset_day', draw_owner[1])
        self.assertNotIn('draw_times_today', draw_owner[1])
        self.assertNotIn('pool_index', draw_owner[1])
        self.assertEqual(draw_store[1]['draw_reset_day'], rw.day_index(NOW))
        self.assertEqual(draw_store[1]['draw_times_today'], 0)
        task_owner = props.snapshot_root(p8.TASK_ROOT, View.OWNER)
        self.assertNotIn('cycle_start_num_refresh_ts', task_owner)
        self.assertNotIn('back_node_route', task_owner)
        self.assertEqual(props.snapshot_root(p8.TASK_ROOT, View.STORE)
                         ['cycle_start_num_refresh_ts'], 77)
        poker_owner = props.snapshot_root(p8.POKER_ROOT, View.OWNER)
        self.assertNotIn('token_balance', poker_owner)
        self.assertNotIn('purchase_reset_day', poker_owner)
        poker_store = props.snapshot_root(p8.POKER_ROOT, View.STORE)
        self.assertEqual((poker_store['token_balance'],
                          poker_store['purchase_reset_day']), (5, 4))
        observer = props.snapshot(View.OBSERVER)
        for root in p8.ROOTS:
            self.assertNotIn(root, observer)


class ZiweiRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_lvup_cost_and_day_index(self):
        tw = self.tw
        self.assertEqual(zw.lvup_cost(tw, 0, 1), (1, 3500))
        self.assertEqual(zw.lvup_cost(tw, 0, 2), (3, 10500))
        self.assertEqual(zw.lvup_cost(tw, 0, 3), (6, 20500))
        self.assertEqual(zw.lvup_cost(tw, 1, 1), (2, 7000))
        self.assertEqual(zw.lvup_cost(tw, 2, 1), (3, 10000))
        self.assertEqual(zw.lvup_cost(tw, 3, 2), (6, 20000))
        # Monday after an ISO year boundary. 13:00 must not reset again.
        for h, m, s, day, week in ((4, 59, 59, date(2023, 1, 1), (2022, 52)),
                                   (5, 0, 0, date(2023, 1, 2), (2023, 1)),
                                   (12, 59, 59, date(2023, 1, 2), (2023, 1)),
                                   (13, 0, 0, date(2023, 1, 2), (2023, 1))):
            now = ts(2023, 1, 2, h, m, s)
            self.assertEqual(day_play.game_day(tw, now), day)
            self.assertEqual(day_play.week_of(day), week)
            for module in (rw, zw):
                self.assertEqual(module.day_index(now), day.toordinal())
                self.assertEqual(module.day_index(now, tw), day.toordinal())

    def test_migrate_overlapping_legacy_days_once_then_reset_at_five(self):
        tw = self.tw
        for now in (ts(2023, 4, 10, 5), ts(2023, 4, 10, 13)):
            for old_stamp in (ts(2023, 4, 10, 5), now):
                legacy = (old_stamp - 5 * 3600) // 86400
                pool = rw.normalize_pool(dict(draw_reset_day=legacy, draw_times_today=7), 1, now, tw)
                root = dict(daily_reset_day=legacy, upgrade_daily_times=2, dunwu_daily_times=1)
                zw.reset_daily(root, now, tw)
                state = {'base': {'gold': 200000}, p8.POKER_ROOT: {
                    'purchase_reset_day': legacy, 'token_purchase_day_times': 1}}
                self.assertEqual(rw.poker_exchange_token(state, tw, now)['e_c'], 0)
                self.assertEqual(state['base']['gold'], 100000)
                self.assertEqual(state[p8.POKER_ROOT]['purchase_reset_day'], rw.day_index(now))
                for stamp in (ts(2023, 4, 10, 13), ts(2023, 4, 11, 4, 59, 59)):
                    pool = rw.normalize_pool(pool, 1, stamp, tw)
                    zw.reset_daily(root, stamp, tw)
                    self.assertEqual((pool['draw_times_today'], root['upgrade_daily_times'],
                                      root['dunwu_daily_times']), (7, 2, 1))
                next_day = ts(2023, 4, 11, 5)
                zw.reset_daily(root, next_day, tw)
                self.assertEqual((root['upgrade_daily_times'], root['dunwu_daily_times']), (0, 0))
                self.assertEqual(rw.normalize_pool(pool, 1, next_day, tw)['draw_times_today'], 0)
                self.assertEqual(rw.poker_exchange_token(state, tw, next_day)['e_c'], 0)
                self.assertEqual(state['base']['gold'], 90000)
        ancient = dict(draw_reset_day=legacy - 2, draw_times_today=7)
        self.assertEqual(rw.normalize_pool(ancient, 1, now, tw)['draw_times_today'], 0)

    def test_pool_window_and_reward_switch_in_taipei(self):
        pool = self.tw.get('renwuzhi_draw_card', 7)
        start, end = ts(*pool['start_time']), ts(*pool['end_time'])
        self.assertEqual([rw._in_window(pool, t) for t in (start-1, start, end-1, end)],
                         [False, True, True, False])
        base = self.tw.get('renwuzhi_draw_card', 1)
        change = ts(*base['reward_change_time'])
        self.assertEqual(rw._base_reward_no(base, change-1), base['reward_base'])
        self.assertEqual(rw._base_reward_no(base, change), base['reward_base_c'])

    def test_insert_exp_matches_client_level_caps_and_drops_excess(self):
        tw = self.tw
        base = tw.rows['ziwei_upgrade_base']['1_1_0']
        cost = tw.rows['ziwei_upgrade_exp_cost']
        entry = {'level': 0, 'exp': 0}
        self.assertEqual(zw.insert_exp(entry, 100, base, cost), 1)
        self.assertEqual(entry, {'level': 1, 'exp': 0})
        entry = {'level': 1, 'exp': 0}
        zw.insert_exp(entry, 100, base, cost)
        self.assertEqual(entry, {'level': 1, 'exp': 100})
        entry = {'level': 0, 'exp': 0}
        zw.insert_exp(entry, 2300, base, cost)
        self.assertEqual(entry, {'level': 4, 'exp': 700})
        entry = {'level': 4, 'exp': 700}
        zw.insert_exp(entry, 100, base, cost)
        self.assertEqual(entry, {'level': 5, 'exp': 0})
        entry = {'level': 0, 'exp': 0}
        zw.insert_exp(entry, 2500, base, cost)
        self.assertEqual(entry, {'level': 5, 'exp': 0})
        entry = {'level': 5, 'exp': 0}
        zw.insert_exp(entry, 5000, base, cost)
        self.assertEqual(entry, {'level': 5, 'exp': 0})

    def test_upgrade_cost_daily_discount_and_cap(self):
        tw = self.tw
        now = 1700000000
        state, items = fresh_state(tw, {3118022: 20}, gold=1000000)
        payload = zw.upgrade(state, tw, 1, now)
        keys = [f'{d}_1_0' for d in (1, 2, 3, 4)]
        exp_nodes = {key: {'level': 1, 'exp': 0} for key in keys}
        mingpu = {key: {'mingpu_no': key, 'level': 1, 'exp': 100} for key in keys}
        self.assertEqual(payload, {
            'errcode': 0, 'event': 'e_ziwei_upgrade',
            'data': {'mingpu_dict': mingpu, 'count': 1}})
        root = state[p8.ZIWEI_ROOT]
        self.assertEqual(root['level'], exp_nodes)
        self.assertEqual((root['stage'], root['upgrade_daily_times'],
                          root['dunwu_daily_times'], root['daily_reset_day']),
                         (0, 1, 0, zw.day_index(now)))
        self.assertEqual(bag_count(state, 3118022), 19)
        self.assertEqual(state['base']['gold'], 996500)
        payload = zw.upgrade(state, tw, 1, now)
        self.assertEqual(payload['errcode'], 0)
        self.assertEqual(payload['data']['mingpu_dict'],
                         {key: {'mingpu_no': key, 'level': 1, 'exp': 100}
                          for key in keys})
        root = state[p8.ZIWEI_ROOT]
        self.assertEqual(root['level'], {key: {'level': 1, 'exp': 100} for key in keys})
        self.assertEqual((root['upgrade_daily_times'], bag_count(state, 3118022),
                          state['base']['gold']), (2, 17, 989500))
        payload = zw.upgrade(state, tw, 1, now)
        self.assertEqual(payload['errcode'], 0)
        root = state[p8.ZIWEI_ROOT]
        self.assertEqual((root['upgrade_daily_times'], bag_count(state, 3118022),
                          state['base']['gold']), (3, 14, 979500))
        # Next day restores the discounted counter.
        payload = zw.upgrade(state, tw, 1, now + 86400)
        self.assertEqual(payload['errcode'], 0)
        root = state[p8.ZIWEI_ROOT]
        self.assertEqual((root['upgrade_daily_times'], bag_count(state, 3118022),
                          state['base']['gold']), (1, 13, 976000))
        # A big multi-upgrade reaches level 5 on a fresh root and drops excess.
        state2, _ = fresh_state(tw, {3118022: 100}, gold=1000000)
        payload = zw.upgrade(state2, tw, 24, now)
        self.assertEqual(payload['errcode'], 0)
        self.assertEqual(payload['data']['count'], 24)
        self.assertEqual(payload['data']['mingpu_dict'],
                         {key: {'mingpu_no': key, 'level': 5, 'exp': 2400}
                          for key in keys})
        self.assertEqual(state2[p8.ZIWEI_ROOT]['level'],
                         {key: {'level': 5, 'exp': 0} for key in keys})
        self.assertEqual(bag_count(state2, 3118022), 100 - 69)
        self.assertEqual(state2['base']['gold'], 1000000 - 230500)
        before = copy.deepcopy(state2)
        payload = zw.upgrade(state2, tw, 1, now)
        self.assertEqual(payload, {
            'errcode': 143151, 'event': 'e_ziwei_upgrade', 'data': {}})
        self.assertEqual(state2, before)

    def test_upgrade_rejects_bad_times_missing_stuff_and_gold_without_writes(self):
        tw = self.tw
        now = 1700000000
        state, _ = fresh_state(tw, {3118022: 10}, gold=1000000)
        before = copy.deepcopy(state)
        for bad in (0, -1, 1.5, True, '1', 1001, None):
            with self.subTest(times=bad):
                payload = zw.upgrade(state, tw, bad, now)
                self.assertEqual(payload, {
                    'errcode': 3, 'event': 'e_ziwei_upgrade', 'data': {}})
                self.assertEqual(state, before)
        state, _ = fresh_state(tw, {}, gold=1000000)
        before = copy.deepcopy(state)
        payload = zw.upgrade(state, tw, 1, now)
        self.assertEqual(payload, {
            'errcode': 143152, 'event': 'e_ziwei_upgrade', 'data': {}})
        self.assertEqual(state, before)
        state, _ = fresh_state(tw, {3118022: 10}, gold=3499)
        before = copy.deepcopy(state)
        payload = zw.upgrade(state, tw, 1, now)
        self.assertEqual(payload, {
            'errcode': 143153, 'event': 'e_ziwei_upgrade', 'data': {}})
        self.assertEqual(state, before)
        state, _ = fresh_state(tw, {3118022: 10}, gold=3500)
        state[p8.ZIWEI_ROOT] = {
            'stage': 0, 'level': {
                '1_1_0': {'level': 5, 'exp': 0},
                '2_1_0': {'level': 0, 'exp': 0},
                '3_1_0': {'level': 0, 'exp': 0},
                '4_1_0': {'level': 0, 'exp': 0},
            }}
        payload = zw.upgrade(state, tw, 1, now)
        self.assertEqual(payload['errcode'], 0)
        self.assertEqual(payload['data']['mingpu_dict'], {
            '1_1_0': {'mingpu_no': '1_1_0', 'level': 5, 'exp': 0},
            '2_1_0': {'mingpu_no': '2_1_0', 'level': 1, 'exp': 100},
            '3_1_0': {'mingpu_no': '3_1_0', 'level': 1, 'exp': 100},
            '4_1_0': {'mingpu_no': '4_1_0', 'level': 1, 'exp': 100},
        })
        self.assertEqual(state[p8.ZIWEI_ROOT]['level']['1_1_0'],
                         {'level': 5, 'exp': 0})

    def test_break_inner_and_outer_migrations_use_tw_costs(self):
        tw = self.tw
        now = 1700000000
        # Inner break at level 5: d_1_0 -> d_2_0.
        state = break_state(tw, {'stage': 0, 'level': ziwei_nodes(1, 0, 5)},
                            count=2, gold=500000)
        payload = zw.break_piece(state, tw, now)
        self.assertEqual(payload, {
            'errcode': 0, 'event': 'e_ziwei_break', 'data': {'inner_break': True}})
        self.assertEqual(state[p8.ZIWEI_ROOT]['stage'], 0)
        self.assertEqual(state[p8.ZIWEI_ROOT]['level'], ziwei_nodes(2, 0, 5))
        self.assertEqual((bag_count(state, 3118023), state['base']['gold']), (0, 0))
        # Inner break at level 11: d_2_0 -> d_3_0.
        state = break_state(tw, {'stage': 0, 'level': ziwei_nodes(2, 0, 11)},
                            count=5, gold=1000000)
        payload = zw.break_piece(state, tw, now)
        self.assertEqual(payload['errcode'], 0)
        self.assertEqual(payload['data'], {'inner_break': True})
        self.assertEqual(state[p8.ZIWEI_ROOT]['level'], ziwei_nodes(3, 0, 11))
        self.assertEqual((bag_count(state, 3118023), state['base']['gold']), (0, 0))
        # Outer break at level 20: stage 0 -> stage 1, order resets to 1.
        state = break_state(tw, {'stage': 0, 'level': ziwei_nodes(3, 0, 20)},
                            count=10, gold=1500000)
        payload = zw.break_piece(state, tw, now)
        self.assertEqual(payload, {
            'errcode': 0, 'event': 'e_ziwei_break', 'data': {'inner_break': False}})
        self.assertEqual(state[p8.ZIWEI_ROOT]['stage'], 1)
        self.assertEqual(state[p8.ZIWEI_ROOT]['level'], ziwei_nodes(1, 1, 20))
        self.assertEqual((bag_count(state, 3118023), state['base']['gold']), (0, 0))
        # Stage 1 inner break at level 25 -> 3 items / 1.7M.
        state = break_state(tw, {'stage': 1, 'level': ziwei_nodes(1, 1, 25)},
                            count=3, gold=1700000)
        payload = zw.break_piece(state, tw, now)
        self.assertEqual(payload['data'], {'inner_break': True})
        self.assertEqual(state[p8.ZIWEI_ROOT]['level'], ziwei_nodes(2, 1, 25))
        self.assertEqual(state[p8.ZIWEI_ROOT]['stage'], 1)
        self.assertEqual((bag_count(state, 3118023), state['base']['gold']), (0, 0))
        # Stage 1 inner break at level 31 and outer break at level 40.
        state = break_state(tw, {'stage': 1, 'level': ziwei_nodes(2, 1, 31)},
                            count=6, gold=1900000)
        self.assertEqual(zw.break_piece(state, tw, now)['errcode'], 0)
        self.assertEqual(state[p8.ZIWEI_ROOT]['level'], ziwei_nodes(3, 1, 31))
        state = break_state(tw, {'stage': 1, 'level': ziwei_nodes(3, 1, 40)},
                            count=12, gold=2100000)
        payload = zw.break_piece(state, tw, now)
        self.assertEqual(payload['data'], {'inner_break': False})
        self.assertEqual(state[p8.ZIWEI_ROOT]['level'], ziwei_nodes(1, 2, 40))
        self.assertEqual(state[p8.ZIWEI_ROOT]['stage'], 2)
        self.assertEqual((bag_count(state, 3118023), state['base']['gold']), (0, 0))
        # Stage 2 inner breaks at 45 and 51.
        state = break_state(tw, {'stage': 2, 'level': ziwei_nodes(1, 2, 45)},
                            count=5, gold=2400000)
        self.assertEqual(zw.break_piece(state, tw, now)['errcode'], 0)
        self.assertEqual(state[p8.ZIWEI_ROOT]['level'], ziwei_nodes(2, 2, 45))
        state = break_state(tw, {'stage': 2, 'level': ziwei_nodes(2, 2, 51)},
                            count=8, gold=2700000)
        self.assertEqual(zw.break_piece(state, tw, now)['errcode'], 0)
        self.assertEqual(state[p8.ZIWEI_ROOT]['level'], ziwei_nodes(3, 2, 51))

    def test_break_errors_and_unbreakable_states_leave_state_untouched(self):
        tw = self.tw
        now = 1700000000
        cases = [
            ({'stage': 0, 'level': ziwei_nodes(3, 0, 20)}, 9, 1500000, 143154),
            ({'stage': 0, 'level': ziwei_nodes(3, 0, 20)}, 10, 1499999, 143155),
            ({'stage': 0, 'level': ziwei_nodes(1, 0, 5)}, 1, 500000, 143154),
            ({'stage': 0, 'level': ziwei_nodes(1, 0, 5)}, 2, 499999, 143155),
            ({'stage': 0, 'level': ziwei_nodes(1, 0, 4)}, 10, 2000000, 143156),
            ({'stage': 2, 'level': ziwei_nodes(3, 2, 60)}, 15, 3000000, 143156),
        ]
        for root, count, gold, code in cases:
            with self.subTest(code=code, level=next(iter(root['level'].values()))):
                state = break_state(tw, root, count=count, gold=gold)
                before = copy.deepcopy(state)
                payload = zw.break_piece(state, tw, now)
                self.assertEqual(payload, {
                    'errcode': code, 'event': 'e_ziwei_break', 'data': {}})
                self.assertEqual(state, before)
        mixed = ziwei_nodes(3, 0, 20)
        mixed['1_1_0'] = {'level': 0, 'exp': 0}
        state = break_state(tw, {'stage': 0, 'level': mixed}, count=20, gold=5000000)
        before = copy.deepcopy(state)
        payload = zw.break_piece(state, tw, now)
        self.assertEqual(payload['errcode'], 143156)
        self.assertEqual(state, before)
        # At the absolute cap every node is level 60: outer is blocked and the
        # inner target d_4_x does not exist.
        state = break_state(tw, {'stage': 2, 'level': ziwei_nodes(3, 2, 60)},
                            count=15, gold=3000000)
        self.assertEqual(zw.can_break(tw, state[p8.ZIWEI_ROOT]), (False, True))
        self.assertTrue(zw.can_inner_break(tw, state[p8.ZIWEI_ROOT]))

    def test_ziwei_attr_bonus_matches_prop_add_and_level_factor(self):
        tw = self.tw
        self.assertEqual(zw.ziwei_attr_bonus({}, tw), {})
        state = {'base': {'level': 160},
                 p8.ZIWEI_ROOT: {'level': {'1_1_0': {'level': 1, 'exp': 0}}}}
        self.assertEqual(zw.ziwei_attr_bonus(state, tw), {
            'M_ATK_MIN': 1, 'HIT': 3, 'M_ATK_MAX': 2, 'P_ATK_MAX': 2,
            'P_ATK_MIN': 1})
        state['base']['level'] = 1
        self.assertEqual(zw.ziwei_attr_bonus(state, tw), {
            'M_ATK_MIN': 1, 'HIT': 1, 'M_ATK_MAX': 1, 'P_ATK_MAX': 1,
            'P_ATK_MIN': 1})
        state = {'base': {'level': 80},
                 p8.ZIWEI_ROOT: {'level': {'1_1_0': {'level': 5, 'exp': 0}}}}
        self.assertEqual(zw.ziwei_attr_bonus(state, tw), {
            'M_ATK_MIN': 4, 'HIT': 11, 'M_ATK_MAX': 9, 'P_ATK_MAX': 9,
            'DMG_DC': 4, 'P_ATK_MIN': 4})
        # Multiple directions add up; missing base.level defaults to 160.
        state = {p8.ZIWEI_ROOT: {'level': {
            '1_1_0': {'level': 1, 'exp': 0},
            '2_1_0': {'level': 1, 'exp': 0}}}}
        expected = {}
        base_table = tw.rows['ziwei_upgrade_base']
        prop_add = tw.rows['ziwei_upgrade_prop_add']
        for key in ('1_1_0', '2_1_0'):
            row = base_table[key]
            for name in row['valid_attrs']:
                value = prop_add[row[f'{name}_GET']].get('level_1', 0)
                if value:
                    expected[name] = expected.get(name, 0) + max(int(value + 0.5), 1)
        self.assertEqual(zw.ziwei_attr_bonus(state, tw), expected)
        state[p8.ZIWEI_ROOT]['level'] = {'1_1_0': {'level': 0, 'exp': 0}}
        self.assertEqual(zw.ziwei_attr_bonus(state, tw), {})


class DrawRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def ref_roll_reward(self, tw, reward_no, rng):
        cards, stuffs = {}, {}
        row = tw.rows['rewards'].get(reward_no)
        if not row:
            return cards, stuffs
        for item in row.get('fixed_stuff') or ():
            number, low, high = item[0], item[1], item[2]
            count = low if low == high else rng.randint(low, high)
            if number and count > 0:
                stuffs[number] = stuffs.get(number, 0) + count
        picked = ref_weighted(rng, row.get('random_card') or (), 2)
        if picked and picked[0] and picked[1] > 0:
            cards[picked[0]] = cards.get(picked[0], 0) + picked[1]
        for group in row.get('random_stuff_list') or ():
            picked = ref_weighted(rng, group, 2)
            if picked and picked[0] and picked[1] > 0:
                stuffs[picked[0]] = stuffs.get(picked[0], 0) + picked[1]
        for group in row.get('sub_reward_list') or ():
            picked = ref_weighted(rng, group, 1)
            if picked:
                sub_cards, sub_stuffs = self.ref_roll_reward(tw, picked[0], rng)
                for number, count in sub_cards.items():
                    cards[number] = cards.get(number, 0) + count
                for number, count in sub_stuffs.items():
                    stuffs[number] = stuffs.get(number, 0) + count
        return cards, stuffs

    def ref_draws(self, tw, seed, reward_no, count=1):
        rng = random.Random(seed)
        records, informs, root = [], [], {}
        for _ in range(count):
            cards, _stuffs = self.ref_roll_reward(tw, reward_no, rng)
            record = {}
            for card_no, amount in cards.items():
                if amount <= 0 or card_no not in tw.rows['renwuzhi_card']:
                    continue
                existing = next(((cid, card) for cid, card in root.items()
                                 if card.get('No') == card_no), None)
                if existing is not None:
                    existing[1]['namesake'] += amount
                    informs.append((existing[0], card_no, amount, False))
                else:
                    cid = base64.b64encode(
                        rng.getrandbits(96).to_bytes(12, 'big')).decode('ascii')
                    root[cid] = make_card(cid, card_no, namesake=amount - 1)
                    informs.append((cid, card_no, amount, True))
                record[card_no] = record.get(card_no, 0) + amount
            records.append(record)
        return records, informs, root

    def test_roll_reward_and_auto_open_boxes(self):
        tw = self.tw
        rng = random.Random(0)
        self.assertEqual(rw.roll_reward(tw, 83208, rng), ({}, {500987: 1}))
        self.assertTrue(rw.is_auto_open_box(tw, 508490))
        self.assertFalse(rw.is_auto_open_box(tw, 508513))
        self.assertFalse(rw.is_auto_open_box(tw, 500987))
        self.assertEqual(rw.open_box(tw, 508490, 2, rng), ({170014: 2}, {}))
        self.assertEqual(rw.roll_reward(tw, 92665, rng), ({981014: 1}, {}))
        state, items = fresh_state(tw)
        cards = rw.grant_reward(state, tw, items, 83208, rng)
        self.assertEqual(cards, {})
        self.assertEqual(bag_count(state, 500987), 1)

    def test_draw_once_with_fixed_seed_matches_an_independent_roll(self):
        tw = self.tw
        seed = 12345
        ref_records, ref_informs, ref_root = self.ref_draws(tw, seed, 92898)
        state, items = fresh_state(
            tw, {3154012: 5, 3154013: 5, 3154014: 5})
        payload, informs = rw.draw_once(
            state, tw, items, 1, None, NOW, random.Random(seed))
        cards = ref_records[0]
        self.assertEqual(payload, {
            'event': 2, 'e_c': 0, 'data': {'reward_info': [cards]}})
        self.assertEqual(informs, ref_informs)
        cid, card_no, count, is_new = informs[0]
        self.assertEqual((count, is_new), (1, True))
        self.assertRegex(cid, r'^[A-Za-z0-9+/]{16}$')
        self.assertEqual(state[p8.CARDS_ROOT], ref_root)
        self.assertEqual(state[p8.CARDS_ROOT][cid], make_card(cid, card_no))
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['pool_index'], 1)
        self.assertEqual((pool['draw_times_today'], pool['no_rarity_times'],
                          pool['rarity_extra_reward'], pool['rarity_extra_reward_ls']),
                         (1, 1, 0, []))
        self.assertEqual(pool['monthly_rewards']['pool_index'], 1)
        self.assertEqual(pool['monthly_rewards']['draw_times'], 1)
        self.assertEqual(pool['theme_collection'], {'cards': {}, 'rewards': {}})
        total = pool['total_draw_times_reward']
        self.assertEqual((total['pool_index'], total['draw_times'], total['received']), (1, 0, 0))
        self.assertEqual(pool['xy_lottery'], {})
        self.assertEqual(pool['draw_reset_day'], rw.day_index(NOW))
        for number in (3154012, 3154013, 3154014):
            self.assertEqual(bag_count(state, number), 4)
        # The same seed on a fresh state is deterministic.
        state2, items2 = fresh_state(
            tw, {3154012: 5, 3154013: 5, 3154014: 5})
        payload2, informs2 = rw.draw_once(
            state2, tw, items2, 1, None, NOW, random.Random(seed))
        self.assertEqual((payload2, informs2), (payload, informs))
        self.assertEqual(state2[p8.CARDS_ROOT], state[p8.CARDS_ROOT])

    def test_draw_once_before_change_time_and_no_rarity_trigger(self):
        tw = self.tw
        # Before reward_change_time: reward_base=92786 and extra_reward=92811.
        ref_records, ref_informs, _ = self.ref_draws(tw, 0, 92786)
        state, items = fresh_state(tw, {3154012: 2, 3154013: 2, 3154014: 2})
        payload, informs = rw.draw_once(
            state, tw, items, 1, None, BEFORE_CHANGE, random.Random(0))
        self.assertEqual(payload['data']['reward_info'], ref_records)
        self.assertEqual(informs, ref_informs)
        # Seed 0 yields a rarity-2 card, so no_rarity_times 29 -> 30 triggers.
        state, items = fresh_state(tw, {3154012: 3, 3154013: 3, 3154014: 3})
        rw.draw_once(state, tw, items, 1, None, NOW, random.Random(0))
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['no_rarity_times'], 1)
        pool['no_rarity_times'] = 29
        state[p8.DRAW_ROOT][1] = pool
        payload, _ = rw.draw_once(
            state, tw, items, 1, None, NOW, random.Random(0))
        self.assertEqual(payload['e_c'], 0)
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['rarity_extra_reward_ls'], [92923])
        self.assertEqual(pool['no_rarity_times'], 0)
        pool['rarity_extra_reward_ls'] = []
        pool['no_rarity_times'] = 29
        state[p8.DRAW_ROOT][1] = pool
        rw.draw_once(state, tw, items, 1, None, BEFORE_CHANGE, random.Random(0))
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['rarity_extra_reward_ls'], [92811])
        # A rarity-3/4 card with a non-zero counter resets without triggering.
        state, items = fresh_state(tw, {3154012: 4, 3154013: 4, 3154014: 4})
        rw.draw_once(state, tw, items, 1, None, NOW, random.Random(6))
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['no_rarity_times'], 1)
        pool['no_rarity_times'] = 5
        state[p8.DRAW_ROOT][1] = pool
        rw.draw_once(state, tw, items, 1, None, NOW, random.Random(6))
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['no_rarity_times'], 0)
        self.assertEqual(pool['rarity_extra_reward_ls'], [])
        # The first draw (counter 0 -> falsy) still increments to 1 as in the
        # archived client for-else quirk.
        pool['no_rarity_times'] = 0
        state[p8.DRAW_ROOT][1] = pool
        rw.draw_once(state, tw, items, 1, None, NOW, random.Random(6))
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['no_rarity_times'], 1)

    def test_draw_ten_with_reject_stone_matches_seed_and_reward_table(self):
        tw = self.tw
        seed = 777
        ref_records, ref_informs, ref_root = self.ref_draws(tw, seed, 92908, 10)
        state, items = fresh_state(tw, {
            3154012: 20, 3154013: 20, 3154014: 20, 3154005: 10})
        payload, informs = rw.draw_ten_times(
            state, tw, items, 1, {'reject_stuff': 3154005}, NOW,
            random.Random(seed))
        self.assertEqual(payload['event'], 3)
        self.assertEqual(payload['e_c'], 0)
        self.assertEqual(payload['data']['reward_info'], list(reversed(ref_records)))
        self.assertEqual(informs, ref_informs)
        self.assertEqual(state[p8.CARDS_ROOT], ref_root)
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual((pool['draw_times_today'], pool['monthly_rewards']['draw_times']),
                         (10, 10))
        for number in (3154012, 3154013, 3154014):
            self.assertEqual(bag_count(state, number), 10)
        self.assertEqual(bag_count(state, 3154005), 0)
        # Each draw reports one inform; duplicate cards merge namesake counts.
        self.assertEqual(len(informs), 10)
        total_occ = sum(card['namesake'] + 1 for card in ref_root.values())
        self.assertEqual(total_occ, 10)
        # Fixed seed reproducibility.
        state2, items2 = fresh_state(tw, {
            3154012: 20, 3154013: 20, 3154014: 20, 3154005: 10})
        payload2, informs2 = rw.draw_ten_times(
            state2, tw, items2, 1, {'reject_stuff': 3154005}, NOW,
            random.Random(seed))
        self.assertEqual((payload2, informs2), (payload, informs))

    def test_draw_ten_free_stuff_skips_no_rarity_and_single_reject_cost(self):
        tw = self.tw
        state, items = fresh_state(
            tw, {3154012: 11, 3154013: 11, 3154014: 11, 3154010: 11})
        pool = rw.normalize_pool(None, 1, NOW)
        pool['no_rarity_times'] = 7
        state[p8.DRAW_ROOT] = {1: pool}
        payload, informs = rw.draw_ten_times(
            state, tw, items, 1, {'reject_stuff': 3154010}, NOW,
            random.Random(3))
        self.assertEqual(payload['event'], 3)
        self.assertEqual(payload['e_c'], 0)
        self.assertEqual(len(payload['data']['reward_info']), 10)
        self.assertEqual(len(informs), 10)
        self.assertEqual(state[p8.DRAW_ROOT][1]['no_rarity_times'], 7)
        self.assertEqual(bag_count(state, 3154010), 1)
        for number in (3154012, 3154013, 3154014):
            self.assertEqual(bag_count(state, number), 1)
        # Once with free_stuff needs one stone and returns reward 92926.
        state, items = fresh_state(
            tw, {3154012: 2, 3154013: 2, 3154014: 2, 3154010: 2})
        payload, informs = rw.draw_once(
            state, tw, items, 1, {'reject_stuff': 3154010}, NOW,
            random.Random(3))
        self.assertEqual(payload['e_c'], 0)
        self.assertEqual(bag_count(state, 3154010), 1)
        self.assertEqual(state[p8.DRAW_ROOT][1]['no_rarity_times'], 0)

    def test_draw_100_pool1_uses_hundred_lottery_and_matches_seed(self):
        tw = self.tw
        seed = 2024
        ref_records, ref_informs, ref_root = self.ref_draws(tw, seed, 92898, 100)
        state, items = fresh_state(tw, {
            3154015: 2, 3154012: 5, 3154013: 5, 3154014: 5})
        payload, informs = rw.draw_100_times(
            state, tw, items, 1, NOW, random.Random(seed))
        self.assertEqual(payload['event'], 6)
        self.assertEqual(payload['e_c'], 0)
        records = payload['data']['reward_info']
        self.assertEqual(len(records), 100)
        self.assertEqual(records, list(reversed(ref_records)))
        self.assertEqual(informs, ref_informs)
        self.assertEqual(state[p8.CARDS_ROOT], ref_root)
        self.assertEqual(len(informs), 100)
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual((pool['draw_times_today'], pool['monthly_rewards']['draw_times']),
                         (100, 100))
        self.assertTrue(0 <= pool['no_rarity_times'] < 30)
        self.assertTrue(all(value == 92923
                            for value in pool['rarity_extra_reward_ls']))
        self.assertEqual(bag_count(state, 3154015), 1)
        for number in (3154012, 3154013, 3154014):
            self.assertEqual(bag_count(state, number), 5)

    def test_draw_errors_window_limit_pending_and_pool_checks(self):
        tw = self.tw
        # Payment missing and reject validation errors leave state untouched.
        state, items = fresh_state(tw, {3154012: 1})
        before = copy.deepcopy(state)
        payload, informs = rw.draw_once(
            state, tw, items, 1, None, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 2, 'e_c': 129289, 'data': {}})
        self.assertEqual((informs, state), ([], before))
        state, items = fresh_state(tw, {3154012: 1, 3154013: 1, 3154014: 1})
        before = copy.deepcopy(state)
        payload, _ = rw.draw_once(
            state, tw, items, 1, {'reject_stuff': 3154005}, NOW,
            random.Random(1))
        self.assertEqual(payload['e_c'], 129289)
        self.assertEqual(state, before)
        payload, _ = rw.draw_once(
            state, tw, items, 1, {'reject_stuff': 999999}, NOW,
            random.Random(1))
        self.assertEqual(payload['e_c'], 3)
        self.assertEqual(state, before)
        # Reject stones are only accepted by type 1 pools.
        state7, items7 = fresh_state(tw, {3169164: 2})
        before7 = copy.deepcopy(state7)
        payload, _ = rw.draw_once(
            state7, tw, items7, 7, {'reject_stuff': 3154005}, NOW,
            random.Random(1))
        self.assertEqual(payload['e_c'], 129290)
        self.assertEqual(state7, before7)
        # Window edges: closed before start and at the end boundary.
        for now in (ts(2023, 4, 7, 9, 59, 59), ts(2023, 4, 21, 5, 0, 0)):
            payload, _ = rw.draw_once(
                state7, tw, items7, 7, None, now, random.Random(1))
            self.assertEqual(payload, {'event': 2, 'e_c': 129313, 'data': {}})
            self.assertEqual(state7, before7)
        # Pending rarity extra rewards block every draw until claimed.
        state, items = fresh_state(tw, {3154012: 1, 3154013: 1, 3154014: 1})
        pool = rw.normalize_pool(None, 1, NOW)
        pool['rarity_extra_reward'] = 92811
        state[p8.DRAW_ROOT] = {1: pool}
        before = copy.deepcopy(state)
        payload, _ = rw.draw_once(
            state, tw, items, 1, None, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 2, 'e_c': 1, 'data': {}})
        self.assertEqual(state, before)
        payload, _ = rw.draw_ten_times(
            state, tw, items, 1, None, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 3, 'e_c': 1, 'data': {}})
        self.assertEqual(state, before)
        pool['rarity_extra_reward'] = 0
        pool['rarity_extra_reward_ls'] = [92923]
        before = copy.deepcopy(state)
        payload, _ = rw.draw_100_times(state, tw, items, 1, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 6, 'e_c': 1, 'data': {}})
        self.assertEqual(state, before)
        # Day limits.
        state, items = fresh_state(tw, {3154012: 1, 3154013: 1, 3154014: 1})
        pool = rw.normalize_pool(None, 1, NOW)
        pool['draw_times_today'] = 15000
        state[p8.DRAW_ROOT] = {1: pool}
        before = copy.deepcopy(state)
        payload, _ = rw.draw_once(
            state, tw, items, 1, None, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 102369)
        self.assertEqual(state, before)
        pool['draw_times_today'] = 14995
        payload, _ = rw.draw_ten_times(
            state, tw, items, 1, None, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 102369)
        pool['draw_times_today'] = 14950
        payload, _ = rw.draw_100_times(state, tw, items, 1, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 102369)
        self.assertEqual(state, copy.deepcopy(state))
        # Bad pool indexes and 100-draw on a pool without hundred_lottery.
        state, items = fresh_state(tw, {3169164: 1})
        for index, code in ((99, 129313), ('1', 3)):
            payload, _ = rw.draw_once(
                state, tw, items, index, None, NOW, random.Random(1))
            self.assertEqual(payload['e_c'], code)
        payload, _ = rw.draw_100_times(state, tw, items, 7, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 129289)
        # buy / exchange have no archived shop tables (server draft policy).
        self.assertEqual(rw.buy_stuff(state, tw, items, 1, {}, 1, NOW),
                         ({'event': 1, 'e_c': 1, 'data': {}}, []))
        self.assertEqual(rw.exchange_stuff(state, tw, items, 1, {}, NOW),
                         ({'event': 7, 'e_c': 1, 'data': {}}, []))

    def test_daily_reset_rolls_draw_times_today(self):
        tw = self.tw
        old_day = rw.day_index(NOW) - 1
        pool = rw.normalize_pool(
            {'draw_times_today': 5, 'draw_reset_day': old_day},
            1, NOW)
        self.assertEqual((pool['draw_times_today'], pool['draw_reset_day']),
                         (0, rw.day_index(NOW)))
        state, items = fresh_state(tw, {3154012: 2, 3154013: 2, 3154014: 2})
        pool = rw.normalize_pool(None, 1, NOW)
        pool['draw_times_today'] = 5
        pool['draw_reset_day'] = old_day
        state[p8.DRAW_ROOT] = {1: pool}
        payload, _ = rw.draw_once(
            state, tw, items, 1, None, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 0)
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['draw_times_today'], 1)
        self.assertEqual(pool['draw_reset_day'], rw.day_index(NOW))
        state, items = fresh_state(tw, {3154012: 2, 3154013: 2, 3154014: 2})
        pool = rw.normalize_pool(None, 1, NOW)
        pool['draw_times_today'] = 5
        state[p8.DRAW_ROOT] = {1: pool}
        rw.draw_once(state, tw, items, 1, None, NOW, random.Random(1))
        self.assertEqual(state[p8.DRAW_ROOT][1]['draw_times_today'], 6)

    def test_rarity_extra_reward_claim_priority_and_errors(self):
        tw = self.tw
        state, items = fresh_state(tw)
        pool = rw.normalize_pool(None, 1, NOW)
        pool['rarity_extra_reward_ls'] = [92923]
        state[p8.DRAW_ROOT] = {1: pool}
        payload, informs = rw.receive_rarity_extra_reward(
            state, tw, items, 1, NOW, random.Random(11))
        self.assertEqual(payload['event'], 4)
        self.assertEqual(payload['e_c'], 0)
        records = payload['data']['reward_info']
        self.assertEqual(len(records), 1)
        self.assertEqual(len(informs), 1)
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['rarity_extra_reward_ls'], [])
        card_no = next(iter(records[0]))
        self.assertIn(card_no, {row[0] for row in
                                self.tw.rows['rewards'][92924]['random_card']} |
                      {row[0] for row in
                       self.tw.rows['rewards'][92925]['random_card']})
        cid = informs[0][0]
        self.assertEqual(state[p8.CARDS_ROOT][cid]['No'], card_no)
        before = copy.deepcopy(state)
        payload, informs = rw.receive_rarity_extra_reward(
            state, tw, items, 1, NOW, random.Random(11))
        self.assertEqual(payload, {'event': 4, 'e_c': 129291, 'data': {}})
        self.assertEqual((informs, state), ([], before))
        # Int field has priority over the list; non-auto-open theme stays.
        state, items = fresh_state(tw)
        pool = rw.normalize_pool(None, 1, NOW)
        pool['rarity_extra_reward'] = 92923
        pool['rarity_extra_reward_ls'] = [92811]
        state[p8.DRAW_ROOT] = {1: pool}
        payload, informs = rw.receive_rarity_extra_reward(
            state, tw, items, 1, NOW, random.Random(5))
        self.assertEqual(payload['e_c'], 0)
        pool = state[p8.DRAW_ROOT][1]
        self.assertEqual(pool['rarity_extra_reward'], 0)
        self.assertEqual(pool['rarity_extra_reward_ls'], [92811])
        payload, _ = rw.receive_rarity_extra_reward(
            state, tw, items, '1', NOW, random.Random(5))
        self.assertEqual(payload['e_c'], 3)
        payload, _ = rw.receive_rarity_extra_reward(
            state, tw, items, 99, NOW, random.Random(5))
        self.assertEqual(payload['e_c'], 129313)

    def test_total_times_reward_claim_marks_received_and_prevents_repeat(self):
        tw = self.tw

        def pool_state(total):
            state, items = fresh_state(tw)
            pool = rw.normalize_pool(None, 7, NOW)
            pool['total_draw_times_reward']['draw_times'] = total
            state[p8.DRAW_ROOT] = {7: pool}
            return state, items, pool

        state, items, pool = pool_state(499)
        before = copy.deepcopy(state)
        payload, informs = rw.receive_total_times_reward(
            state, tw, items, 7, 508490, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 9, 'e_c': 143124, 'data': {}})
        self.assertEqual((informs, state), ([], before))
        state, items, pool = pool_state(500)
        payload, informs = rw.receive_total_times_reward(
            state, tw, items, 7, 508490, NOW, random.Random(1))
        self.assertEqual(payload, {
            'event': 9, 'e_c': 0, 'data': {'random_reward': {170014: 1}}})
        self.assertEqual(len(informs), 1)
        self.assertEqual(informs[0][1:], (170014, 1, True))
        pool = state[p8.DRAW_ROOT][7]
        total = pool['total_draw_times_reward']
        self.assertEqual(total['received'], NOW)
        self.assertEqual(total['selected_stuffs'], {170014: 1})
        self.assertEqual(pool['theme_collection']['cards'], {170014: 1})
        self.assertEqual(state[p8.CARDS_ROOT][informs[0][0]]['No'], 170014)
        before = copy.deepcopy(state)
        payload, _ = rw.receive_total_times_reward(
            state, tw, items, 7, 508490, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 9, 'e_c': 143031, 'data': {}})
        self.assertEqual(state, before)
        # An unknown selection returns OK {} without marking received.
        state, items, pool = pool_state(500)
        before = copy.deepcopy(state)
        payload, informs = rw.receive_total_times_reward(
            state, tw, items, 7, 999999, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 9, 'e_c': 0, 'data': {}})
        self.assertEqual((informs, state), ([], before))
        payload, _ = rw.receive_total_times_reward(
            state, tw, items, 7, 508490, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 0)
        # A pool without condition_reward reports ERR_UNKNOWN (policy).
        state, items = fresh_state(tw)
        pool = rw.normalize_pool(None, 11, NOW11)
        state[p8.DRAW_ROOT] = {11: pool}
        payload, _ = rw.receive_total_times_reward(
            state, tw, items, 11, 508490, NOW11, random.Random(1))
        self.assertEqual(payload['e_c'], 1)
        payload, _ = rw.receive_total_times_reward(
            state, tw, items, '7', 508490, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 3)
        payload, _ = rw.receive_total_times_reward(
            state, tw, items, 99, 508490, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 129313)

    def test_total_times_reward_new_requires_pre_rewards_and_orders_cards(self):
        tw = self.tw

        def pool_state(total):
            state, items = fresh_state(tw)
            pool = rw.normalize_pool(None, 11, NOW11)
            pool['total_draw_times_reward']['draw_times'] = total
            state[p8.DRAW_ROOT] = {11: pool}
            return state, items, pool

        state, items, pool = pool_state(1200)
        before = copy.deepcopy(state)
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, 11, 1200, 509404, NOW11, random.Random(2))
        self.assertEqual(payload, {'event': 11, 'e_c': 143332, 'data': {}})
        self.assertEqual(state, before)
        payload, informs = rw.receive_total_times_reward_new(
            state, tw, items, 11, 500, 509404, NOW11, random.Random(2))
        self.assertEqual(payload, {
            'event': 11, 'e_c': 0, 'data': {'random_reward': {981014: 1}}})
        self.assertEqual(len(informs), 1)
        self.assertEqual(informs[0][1:], (981014, 1, True))
        pool = state[p8.DRAW_ROOT][11]
        total = pool['total_draw_times_reward']
        self.assertEqual(total['rewards'], {500: NOW11})
        self.assertEqual(total['selects'], {500: 509404})
        self.assertEqual(pool['theme_collection']['cards'], {981014: 1})
        before = copy.deepcopy(state)
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, 11, 500, 509404, NOW11, random.Random(2))
        self.assertEqual(payload, {'event': 11, 'e_c': 143031, 'data': {}})
        self.assertEqual(state, before)
        payload, informs = rw.receive_total_times_reward_new(
            state, tw, items, 11, 1200, 509408, NOW11, random.Random(3))
        self.assertEqual(payload, {
            'event': 11, 'e_c': 0, 'data': {'random_reward': {981054: 1}}})
        self.assertEqual(len(informs), 1)
        pool = state[p8.DRAW_ROOT][11]
        total = pool['total_draw_times_reward']
        self.assertEqual(total['rewards'], {500: NOW11, 1200: NOW11})
        self.assertEqual(total['selects'], {500: 509404, 1200: 509408})
        # Invalid selection returns OK {} and does not mark the reward.
        state, items, pool = pool_state(500)
        before = copy.deepcopy(state)
        payload, informs = rw.receive_total_times_reward_new(
            state, tw, items, 11, 500, 1, NOW11, random.Random(2))
        self.assertEqual(payload, {'event': 11, 'e_c': 0, 'data': {}})
        self.assertEqual((informs, state), ([], before))
        # Ordering / condition / parse errors.
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, 11, 500, 509404, NOW11, random.Random(2))
        self.assertEqual(payload['e_c'], 0)
        state, items, pool = pool_state(1200)
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, 11, 500, 509404, NOW11, random.Random(2))
        self.assertEqual(payload['e_c'], 0)
        state, items, pool = pool_state(499)
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, 11, 500, 509404, NOW11, random.Random(2))
        self.assertEqual(payload['e_c'], 143124)
        state, items, pool = pool_state(1200)
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, 11, 600, 509404, NOW11, random.Random(2))
        self.assertEqual(payload['e_c'], 143124)
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, 11, '500', 509404, NOW11, random.Random(2))
        self.assertEqual(payload['e_c'], 143124)
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, '11', 500, 509404, NOW11, random.Random(2))
        self.assertEqual(payload['e_c'], 3)
        payload, _ = rw.receive_total_times_reward_new(
            state, tw, items, 99, 500, 509404, NOW11, random.Random(2))
        self.assertEqual(payload['e_c'], 129313)

    def test_fanli_rewards_validate_options_conditions_and_duplicates(self):
        tw = self.tw

        def pool_state(total):
            state, items = fresh_state(tw)
            pool = rw.normalize_pool(None, 7, NOW)
            pool['total_draw_times_reward']['draw_times'] = total
            state[p8.DRAW_ROOT] = {7: pool}
            return state, items, pool

        state, items, pool = pool_state(0)
        payload, _ = rw.receive_fanli_reward(
            state, tw, items, 7, 2, 4, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 3)
        payload, _ = rw.receive_fanli_reward(
            state, tw, items, 7, 1, 0, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 143124)
        payload, _ = rw.receive_fanli_reward(
            state, tw, items, 7, 6, 0, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 3)
        payload, _ = rw.receive_fanli_reward(
            state, tw, items, 11, 1, 0, NOW11, random.Random(1))
        self.assertEqual(payload['e_c'], 3)
        state, items, pool = pool_state(800)
        payload, informs = rw.receive_fanli_reward(
            state, tw, items, 7, 1, -1, NOW, random.Random(1))
        self.assertEqual(payload['event'], 12)
        self.assertEqual(payload['e_c'], 0)
        card_no = next(iter(payload['data']['random_reward']))
        self.assertIn(card_no, {170013, 170023, 170033, 170043})
        self.assertEqual(len(informs), 1)
        self.assertEqual(informs[0][1:], (card_no, 1, True))
        pool = state[p8.DRAW_ROOT][7]
        total = pool['total_draw_times_reward']
        self.assertEqual(total['fanli_reward'], {1: -1})
        self.assertEqual(pool['theme_collection']['cards'], {card_no: 1})
        before = copy.deepcopy(state)
        payload, _ = rw.receive_fanli_reward(
            state, tw, items, 7, 1, 0, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 12, 'e_c': 143031, 'data': {}})
        self.assertEqual(state, before)
        # Fanli 2 option 508513 is a direct-grant stuff (not an auto-open box).
        payload, informs = rw.receive_fanli_reward(
            state, tw, items, 7, 2, 0, NOW, random.Random(1))
        self.assertEqual(payload, {'event': 12, 'e_c': 0, 'data': {}})
        self.assertEqual(informs, [])
        self.assertEqual(bag_count(state, 508513), 1)
        total = state[p8.DRAW_ROOT][7]['total_draw_times_reward']
        self.assertEqual(total['fanli_reward'], {1: -1, 2: 0})
        payload, _ = rw.receive_fanli_reward(
            state, tw, items, 7, 2, 0, NOW, random.Random(1))
        self.assertEqual(payload['e_c'], 143031)
        # Fanli 5 auto-opens 508491 -> 92524 -> card 170024.
        payload, informs = rw.receive_fanli_reward(
            state, tw, items, 7, 5, 1, NOW, random.Random(4))
        self.assertEqual(payload, {
            'event': 12, 'e_c': 0, 'data': {'random_reward': {170024: 1}}})
        self.assertEqual(len(informs), 1)
        self.assertEqual(informs[0][1:], (170024, 1, True))
        pool = state[p8.DRAW_ROOT][7]
        self.assertEqual(pool['theme_collection']['cards'][170024], 1)
        # Fanli 4 has a direct normal reward.
        payload, informs = rw.receive_fanli_reward(
            state, tw, items, 7, 4, 0, NOW, random.Random(4))
        self.assertEqual(payload, {'event': 12, 'e_c': 0, 'data': {}})
        self.assertEqual(bag_count(state, 3154204), 1)

    def test_theme_collection_claim_and_draw_hooks(self):
        tw = self.tw
        state, items = fresh_state(tw)
        pool = rw.normalize_pool(None, 7, NOW)
        pool['theme_collection']['cards'] = {
            170011: 1, 170012: 1, 170013: 1, 170014: 1}
        state[p8.DRAW_ROOT] = {7: pool}
        payload, informs = rw.receive_theme_collection_reward(
            state, tw, items, 7, 1, NOW)
        self.assertEqual(payload, {'event': 8, 'e_c': 0, 'data': {}})
        self.assertEqual(informs, [])
        self.assertEqual(bag_count(state, 3105178), 1)
        pool = state[p8.DRAW_ROOT][7]
        self.assertEqual(pool['theme_collection']['rewards'], {1: NOW})
        before = copy.deepcopy(state)
        payload, _ = rw.receive_theme_collection_reward(
            state, tw, items, 7, 1, NOW)
        self.assertEqual(payload, {'event': 8, 'e_c': 143031, 'data': {}})
        self.assertEqual(state, before)
        state, items = fresh_state(tw)
        pool = rw.normalize_pool(None, 7, NOW)
        pool['theme_collection']['cards'] = {170011: 1, 170012: 1, 170013: 1}
        state[p8.DRAW_ROOT] = {7: pool}
        before = copy.deepcopy(state)
        payload, _ = rw.receive_theme_collection_reward(
            state, tw, items, 7, 1, NOW)
        self.assertEqual(payload, {'event': 8, 'e_c': 143124, 'data': {}})
        self.assertEqual(state, before)
        state, items = fresh_state(tw)
        payload, _ = rw.receive_theme_collection_reward(
            state, tw, items, 1, 1, NOW)
        self.assertEqual(payload['e_c'], 3)
        payload, _ = rw.receive_theme_collection_reward(
            state, tw, items, 7, 999, NOW)
        self.assertEqual(payload['e_c'], 3)
        payload, _ = rw.receive_theme_collection_reward(
            state, tw, items, '7', 1, NOW)
        self.assertEqual(payload['e_c'], 3)
        # A type-4 draw records collected theme cards exactly once per card.
        state, items = fresh_state(tw, {3169164: 1})
        payload, informs = rw.draw_once(
            state, tw, items, 7, None, NOW, random.Random(42))
        self.assertEqual(payload['e_c'], 0)
        card_no = next(iter(payload['data']['reward_info'][0]))
        pool = state[p8.DRAW_ROOT][7]
        self.assertEqual(pool['theme_collection']['cards'], {card_no: 1})
        self.assertEqual(pool['total_draw_times_reward']['draw_times'], 1)
        self.assertEqual(pool['total_draw_times_reward']['ts'], 0)
        state, items = fresh_state(tw, {3169164: 10})
        payload, informs = rw.draw_ten_times(
            state, tw, items, 7, None, NOW, random.Random(5))
        self.assertEqual(payload['e_c'], 0)
        pool = state[p8.DRAW_ROOT][7]
        expected = Counter()
        for record in payload['data']['reward_info']:
            for number, amount in record.items():
                expected[number] += amount
        self.assertEqual(pool['theme_collection']['cards'], dict(expected))
        self.assertEqual(sum(pool['theme_collection']['cards'].values()), 10)
        self.assertEqual(pool['total_draw_times_reward']['draw_times'], 10)

    def test_monthly_baodi_policy_and_errors(self):
        tw = self.tw
        state, items = fresh_state(tw)
        payload, _ = rw.receive_monthly_baodi_reward(state, tw, items, 1, 1, NOW)
        self.assertEqual(payload, {'event': 5, 'e_c': 143027, 'data': {}})
        state, items = fresh_state(tw)
        pool = rw.normalize_pool(None, 1, NOW)
        pool['monthly_rewards'][1] = {
            'ts': 5, 'received': 0, 'received_times': 0}
        state[p8.DRAW_ROOT] = {1: pool}
        before = copy.deepcopy(state)
        payload, _ = rw.receive_monthly_baodi_reward(state, tw, items, 1, 1, NOW)
        self.assertEqual(payload['e_c'], 143027)
        self.assertEqual(state, before)
        pool['monthly_rewards'][1]['received'] = 1
        payload, _ = rw.receive_monthly_baodi_reward(state, tw, items, 1, 1, NOW)
        self.assertEqual(payload['e_c'], 143031)
        pool['monthly_rewards'][1]['received'] = 0
        pool['monthly_rewards'][1]['received_times'] = 1
        payload, _ = rw.receive_monthly_baodi_reward(state, tw, items, 1, 1, NOW)
        self.assertEqual(payload['e_c'], 143031)
        state, items = fresh_state(tw)
        payload, _ = rw.receive_monthly_baodi_reward(state, tw, items, 7, 1, NOW)
        self.assertEqual(payload, {'event': 5, 'e_c': 143026, 'data': {}})
        payload, _ = rw.receive_monthly_baodi_reward(state, tw, items, 99, 1, NOW)
        self.assertEqual(payload['e_c'], 129313)
        payload, _ = rw.receive_monthly_baodi_reward(state, tw, items, '1', 1, NOW)
        self.assertEqual(payload['e_c'], 3)


class CardRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_enhance_level_and_power_boundaries(self):
        tw = self.tw
        self.assertEqual(rw.enhance_level_and_power(tw, 10000, 1, 10),
                         (1, 10000))
        self.assertEqual(rw.enhance_level_and_power(tw, 15000, 1, 10),
                         (2, 15000))
        self.assertEqual(rw.enhance_level_and_power(tw, 14999, 1, 10),
                         (1, 14999))
        self.assertEqual(rw.enhance_level_and_power(tw, 2010000, 1, 10),
                         (10, 400000))

    def test_card_enhance_success_limits_and_rollback(self):
        tw = self.tw
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 10011)},
            bag={3154101: 1, 3154102: 1})
        self.assertEqual(rw.card_enhance(state, tw, items, CARD_A, {3154101: 1}), 0)
        card = state[p8.CARDS_ROOT][CARD_A]
        self.assertEqual((card['enhance_level'], card['power']), (1, 10000))
        self.assertEqual(bag_count(state, 3154101), 0)
        self.assertEqual(bag_count(state, 3154102), 1)
        self.assertEqual(rw.card_enhance(state, tw, items, CARD_A, {3154102: 1}), 0)
        card = state[p8.CARDS_ROOT][CARD_A]
        self.assertEqual((card['enhance_level'], card['power']), (4, 60000))
        self.assertEqual(bag_count(state, 3154102), 0)
        # Mixed materials add both values and cap at the table total.
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 10011)},
            bag={3154101: 1, 3154104: 1})
        self.assertEqual(rw.card_enhance(
            state, tw, items, CARD_A, {3154101: 1, 3154104: 1}), 0)
        self.assertEqual((state[p8.CARDS_ROOT][CARD_A]['enhance_level'],
                          state[p8.CARDS_ROOT][CARD_A]['power']), (10, 400000))
        # Limit check.
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 10011, power=400000, enhance_level=10)},
            bag={3154101: 1})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_enhance(state, tw, items, CARD_A, {3154101: 1}),
                         129268)
        self.assertEqual(state, before)
        # Illegal materials.
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 10011)}, bag={3154101: 2, 3154201: 1})
        before = copy.deepcopy(state)
        for materials in (None, {}, {'3154101': 1}, {3154101: 0},
                          {3154101: -1}, {3154101: True}, {3154201: 1},
                          {999999: 1}, [3154101]):
            with self.subTest(materials=materials):
                self.assertEqual(rw.card_enhance(state, tw, items, CARD_A, materials),
                                 129269)
                self.assertEqual(state, before)
        self.assertEqual(rw.card_enhance(state, tw, items, CARD_A, {3154101: 3}),
                         129267)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_enhance(state, tw, items, CARD_Z, {3154101: 1}),
                         129266)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_enhance({}, tw, items, CARD_A, {3154101: 1}),
                         129266)

    def test_card_rankup_costs_namesake_and_limits(self):
        tw = self.tw
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 10011, namesake=1)},
            bag={3154201: 6})
        self.assertEqual(rw.card_rankup(state, tw, items, CARD_A), 0)
        card = state[p8.CARDS_ROOT][CARD_A]
        self.assertEqual((card['rank'], card['namesake']), (1, 0))
        self.assertEqual(bag_count(state, 3154201), 4)
        card['namesake'] = 2
        self.assertEqual(rw.card_rankup(state, tw, items, CARD_A), 0)
        card = state[p8.CARDS_ROOT][CARD_A]
        self.assertEqual((card['rank'], card['namesake']), (2, 0))
        self.assertEqual(bag_count(state, 3154201), 0)
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_rankup(state, tw, items, CARD_A), 129270)
        self.assertEqual(state, before)
        # Insufficient namesake / materials.
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 10011, namesake=0)},
            bag={3154201: 2})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_rankup(state, tw, items, CARD_A), 129271)
        self.assertEqual(state, before)
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 10011, namesake=1)},
            bag={3154201: 1})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_rankup(state, tw, items, CARD_A), 129267)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_rankup(state, tw, items, CARD_Z), 129266)
        self.assertEqual(rw.card_rankup({}, tw, items, CARD_A), 129266)

    def test_card_resolve_grants_dismantle_rewards_and_rolls_back(self):
        tw = self.tw
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 10011, namesake=2)})
        card = state[p8.CARDS_ROOT][CARD_A]
        self.assertEqual(rw.card_resolve(state, tw, items, {CARD_A: 1}), 0)
        card = state[p8.CARDS_ROOT][CARD_A]
        self.assertEqual(card['namesake'], 1)
        self.assertEqual(bag_count(state, 3154201), 1)
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_resolve(state, tw, items, {CARD_A: 2}), 129276)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_resolve(state, tw, items, {CARD_A: 1}), 0)
        card = state[p8.CARDS_ROOT][CARD_A]
        self.assertEqual((card['namesake'], bag_count(state, 3154201)), (0, 2))
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_resolve(state, tw, items, {}), 0)
        self.assertEqual(state, before)
        for bad in (None, [], 'x', 1):
            self.assertEqual(rw.card_resolve(state, tw, items, bad), 3)
        self.assertEqual(rw.card_resolve(state, tw, items, {CARD_Z: 1}), 129266)
        for piece in (0, -1, True, '1', 1.5):
            self.assertEqual(rw.card_resolve(state, tw, items, {CARD_A: piece}), 3)
        # Multi-entry rollback: the valid entry must not be applied.
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011, namesake=2),
            CARD_B: make_card(CARD_B, 170014, namesake=1)})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_resolve(
            state, tw, items, {CARD_A: 1, CARD_Z: 1}), 129266)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_resolve(
            state, tw, items, {CARD_B: 1}), 0)
        self.assertEqual(bag_count(state, 3154204), 1)

    def test_card_inherit_transfers_power_and_checks_guards(self):
        tw = self.tw
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011),
            CARD_B: make_card(CARD_B, 10011, power=10000, enhance_level=1)})
        self.assertEqual(rw.card_inherit(state, tw, CARD_A, CARD_B), 0)
        card = state[p8.CARDS_ROOT][CARD_A]
        source = state[p8.CARDS_ROOT][CARD_B]
        self.assertEqual((card['enhance_level'], card['power']), (1, 8000))
        self.assertEqual((source['enhance_level'], source['power']), (0, 0))
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011, power=4000),
            CARD_B: make_card(CARD_B, 10011, power=10001, enhance_level=1)})
        self.assertEqual(rw.card_inherit(state, tw, CARD_A, CARD_B), 0)
        self.assertEqual((state[p8.CARDS_ROOT][CARD_A]['enhance_level'],
                          state[p8.CARDS_ROOT][CARD_A]['power']), (1, 12000))
        # Self, zero-power source, full target, equipped source, missing card.
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011, power=10000, enhance_level=1)})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_inherit(state, tw, CARD_A, CARD_A), 129274)
        self.assertEqual(state, before)
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011),
            CARD_B: make_card(CARD_B, 10011)})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_inherit(state, tw, CARD_A, CARD_B), 129272)
        self.assertEqual(state, before)
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011, power=400000, enhance_level=10),
            CARD_B: make_card(CARD_B, 10011, power=10000, enhance_level=1)})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_inherit(state, tw, CARD_A, CARD_B), 129273)
        self.assertEqual(state, before)
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011),
            CARD_B: make_card(CARD_B, 10011, power=10000, enhance_level=1)},
            root_extra={'equip_plans': {1: {
                'miaowu': 0, 'miaowu_link': 0, 'link_category': 0,
                CARD_B: 1}}})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_inherit(state, tw, CARD_A, CARD_B), 129275)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_inherit(state, tw, CARD_A, CARD_Z), 129266)

    def test_card_refine_preview_and_confirm_match_roll(self):
        tw = self.tw
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 170014, rank=5)},
            bag={3154204: 1, 3154201: 200}, gold=200000)
        seed = 1234
        rng = random.Random(seed)
        attr_pick = ref_weighted(
            rng, tw.rows['renwuzhi_refine_attr_weight']['3']['weight_pairs'], 1)
        quality_pick = ref_weighted(
            rng, tw.rows['renwuzhi_refine_quality_weight']['3']['weight_pairs'], 1)
        attr_name, attr_max = tw.rows['renwuzhi_refine_attr'][
            attr_pick[0]]['valid_numeric']
        low, high = tw.rows['renwuzhi_refine_quality'][
            quality_pick[0]]['quality_range']
        percent = rng.choice(range(low, high + 1))
        value = int(attr_max * percent / 100)
        self.assertEqual(rw.card_refine(
            state, tw, items, CARD_A, '3', 3154204, random.Random(seed)), 0)
        entry = state[p8.CARDS_ROOT][CARD_A]['refine_info']['3']
        self.assertEqual(entry, {
            'attr': {}, 'No': '',
            'candidate_attr': {attr_name: value},
            'candidate_No': quality_pick[0]})
        self.assertEqual(bag_count(state, 3154204), 0)
        self.assertEqual(bag_count(state, 3154201), 200)
        self.assertEqual(state['base']['gold'], 0)
        # Confirm with int type also resolves to the string key (policy).
        self.assertEqual(rw.card_refine_confirm(state, tw, CARD_A, 3), 0)
        entry = state[p8.CARDS_ROOT][CARD_A]['refine_info']['3']
        self.assertEqual(entry, {
            'attr': {attr_name: value}, 'No': quality_pick[0],
            'candidate_attr': {}, 'candidate_No': ''})
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_refine_confirm(state, tw, CARD_A, '3'), 129339)
        self.assertEqual(state, before)
        # Preview keeps the committed attr/No while replacing candidates.
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 170014, rank=5, refine_info={
                '3': {'attr': {'CON': 7}, 'No': '3_2',
                      'candidate_attr': {}, 'candidate_No': ''}})},
            bag={3154204: 1}, gold=200000)
        self.assertEqual(rw.card_refine(
            state, tw, items, CARD_A, '3', 3154204, random.Random(seed)), 0)
        entry = state[p8.CARDS_ROOT][CARD_A]['refine_info']['3']
        self.assertEqual((entry['attr'], entry['No']), ({'CON': 7}, '3_2'))
        self.assertEqual(entry['candidate_attr'], {attr_name: value})
        self.assertEqual(entry['candidate_No'], quality_pick[0])
        # Type 1 succeeds on rarity 4 rank 3 with its own costs.
        state, items = cards_state(
            tw, {CARD_A: make_card(CARD_A, 170014, rank=3)},
            bag={3154203: 1}, gold=100000)
        self.assertEqual(rw.card_refine(
            state, tw, items, CARD_A, '1', 3154203, random.Random(9)), 0)
        self.assertEqual(state['base']['gold'], 0)
        self.assertEqual(bag_count(state, 3154203), 0)
        self.assertEqual(rw.card_refine_confirm(state, tw, CARD_A, '1'), 0)

    def test_card_refine_validation_errors_leave_state_untouched(self):
        tw = self.tw
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 170014, rank=5),
            CARD_B: make_card(CARD_B, 10014, rank=5),
            CARD_C: make_card(CARD_C, 170013, rank=3)},
            bag={3154204: 1, 3154201: 200}, gold=200000)
        before = copy.deepcopy(state)
        for bad in ('9', None, [], 1.5, 99):
            self.assertEqual(rw.card_refine(
                state, tw, items, CARD_A, bad, 3154204, random.Random(1)), 129333)
            self.assertEqual(state, before)
        self.assertEqual(rw.card_refine(
            state, tw, items, CARD_Z, '3', 3154204, random.Random(1)), 129266)
        # Rarity (type 1 on rarity 3; type 2 exclude; type 3 include mismatch).
        self.assertEqual(rw.card_refine(
            state, tw, items, CARD_C, '1', 3154203, random.Random(1)), 129334)
        state_with_stone = cards_state(
            tw, {CARD_A: make_card(CARD_A, 170014, rank=5)},
            bag={3154204: 1}, gold=200000)
        self.assertEqual(rw.card_refine(
            state_with_stone[0], tw, state_with_stone[1], CARD_A, '2',
            3154204, random.Random(1)), 129334)
        state_c = cards_state(
            tw, {CARD_B: make_card(CARD_B, 10014, rank=5)},
            bag={3154204: 1}, gold=200000)
        self.assertEqual(rw.card_refine(
            state_c[0], tw, state_c[1], CARD_B, '3', 3154204,
            random.Random(1)), 129334)
        # Rank, enhance.
        state_r, items_r = cards_state(
            tw, {CARD_A: make_card(CARD_A, 170014, rank=2)},
            bag={3154203: 1}, gold=200000)
        self.assertEqual(rw.card_refine(
            state_r, tw, items_r, CARD_A, '1', 3154203, random.Random(1)), 129335)
        state_e, items_e = cards_state(
            tw, {CARD_A: make_card(CARD_A, 170014, rank=5, enhance_level=11)},
            bag={3154204: 1}, gold=200000)
        self.assertEqual(rw.card_refine(
            state_e, tw, items_e, CARD_A, '1', 3154204, random.Random(1)), 129336)
        # Stuff checks and gold check.
        self.assertEqual(rw.card_refine(
            state, tw, items, CARD_A, '3', 3154101, random.Random(1)), 129337)
        self.assertEqual(rw.card_refine(
            state, tw, items, CARD_A, '3', '3154204', random.Random(1)), 129337)
        state_s, items_s = cards_state(
            tw, {CARD_A: make_card(CARD_A, 170014, rank=5)}, gold=200000)
        self.assertEqual(rw.card_refine(
            state_s, tw, items_s, CARD_A, '3', 3154204, random.Random(1)), 129337)
        state_g, items_g = cards_state(
            tw, {CARD_A: make_card(CARD_A, 170014, rank=5)},
            bag={3154204: 1}, gold=199999)
        before_g = copy.deepcopy(state_g)
        self.assertEqual(rw.card_refine(
            state_g, tw, items_g, CARD_A, '3', 3154204, random.Random(1)), 129338)
        self.assertEqual(state_g, before_g)
        self.assertEqual(rw.card_refine_confirm(state, tw, CARD_A, '3'), 129339)
        self.assertEqual(rw.card_refine_confirm(state, tw, CARD_Z, '3'), 129266)
        self.assertEqual(rw.card_refine_confirm(state, tw, CARD_A, '9'), 129333)

    def test_plan_save_switch_and_cooldown(self):
        tw = self.tw
        state, items = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011),
            CARD_B: make_card(CARD_B, 10013)})
        self.assertEqual(rw.card_plan_save(
            state, tw, 1, {CARD_A: 1, CARD_B: 2}, 3), 0)
        cards = state[p8.CARDS_ROOT]
        self.assertEqual(cards['equip_plans'], {1: {
            'miaowu': 0, 'miaowu_link': 3, 'link_category': 0,
            CARD_A: 1, CARD_B: 2}})
        self.assertEqual(cards['current_plan'], 0)
        # Saving replaces the plan and drops stale dynamic card slots.
        self.assertEqual(rw.card_plan_save(state, tw, 1, {CARD_B: 5}, 1), 0)
        cards = state[p8.CARDS_ROOT]
        self.assertEqual(cards['equip_plans'][1], {
            'miaowu': 0, 'miaowu_link': 1, 'link_category': 0, CARD_B: 5})
        self.assertEqual(rw.card_plan_save(state, tw, 2, {}, 0), 0)
        cards = state[p8.CARDS_ROOT]
        self.assertEqual(cards['equip_plans'][2], {
            'miaowu': 0, 'miaowu_link': 0, 'link_category': 0})
        self.assertEqual(rw.card_plan_save(state, tw, 3, {CARD_A: 3}, 2), 0)
        cards = state[p8.CARDS_ROOT]
        before = copy.deepcopy(state)
        for bad_index in (0, 4, '1', True, 1.5):
            self.assertEqual(rw.card_plan_save(
                state, tw, bad_index, {CARD_A: 1}, 0), 129279)
            self.assertEqual(state, before)
        for bad_dict in (None, [], 'x', {CARD_Z: 1}):
            expected = 129266 if isinstance(bad_dict, dict) else 3
            self.assertEqual(rw.card_plan_save(state, tw, 1, bad_dict, 0), expected)
            self.assertEqual(state, before)
        for bad_slot in (0, 6, '1', True):
            self.assertEqual(rw.card_plan_save(
                state, tw, 1, {CARD_A: bad_slot}, 0), 129277)
            self.assertEqual(state, before)
        self.assertEqual(rw.card_plan_save(
            state, tw, 1, {CARD_A: 1, CARD_B: 1}, 0), 129278)
        self.assertEqual(state, before)
        for bad_link in (-1, '0', True, 1.5, None):
            self.assertEqual(rw.card_plan_save(
                state, tw, 1, {CARD_A: 1}, bad_link), 129280)
            self.assertEqual(state, before)
        # last_switch_ts is preserved across plan saves.
        cards['equip_plans']['last_switch_ts'] = 777
        self.assertEqual(rw.card_plan_save(state, tw, 2, {CARD_A: 4}, 5), 0)
        cards = state[p8.CARDS_ROOT]
        self.assertEqual(cards['equip_plans']['last_switch_ts'], 777)
        # Saving an empty plan creates the cards root when absent.
        empty_state, _ = fresh_state(tw)
        self.assertEqual(rw.card_plan_save(empty_state, tw, 1, {}, 0), 0)
        self.assertEqual(empty_state[p8.CARDS_ROOT]['equip_plans'][1], {
            'miaowu': 0, 'miaowu_link': 0, 'link_category': 0})
        missing_state, _ = fresh_state(tw)
        self.assertEqual(rw.card_plan_save(
            missing_state, tw, 1, {CARD_A: 1}, 0), 129266)
        # Switch, same plan, cooldown, missing plan.
        state, items = cards_state(tw, {CARD_A: make_card(CARD_A, 10011)},
                                   root_extra={'equip_plans': {
                                       1: {'miaowu': 0, 'miaowu_link': 0,
                                           'link_category': 0, CARD_A: 1},
                                       2: {'miaowu': 0, 'miaowu_link': 0,
                                           'link_category': 0}}})
        self.assertEqual(rw.card_plan_switch(state, tw, 1, 1000), 0)
        cards = state[p8.CARDS_ROOT]
        self.assertEqual((cards['current_plan'],
                          cards['equip_plans']['last_switch_ts']), (1, 1000))
        before = copy.deepcopy(state)
        self.assertEqual(rw.card_plan_switch(state, tw, 1, 2000), 129281)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_plan_switch(state, tw, 2, 1002), 129282)
        self.assertEqual(state, before)
        self.assertEqual(rw.card_plan_switch(state, tw, 2, 1003), 0)
        cards = state[p8.CARDS_ROOT]
        self.assertEqual((cards['current_plan'],
                          cards['equip_plans']['last_switch_ts']), (2, 1003))
        before = copy.deepcopy(state)
        for bad_index in (3, 0, '1', None):
            self.assertEqual(rw.card_plan_switch(state, tw, bad_index, 5000),
                             129279)
            self.assertEqual(state, before)
        empty_state, _ = fresh_state(tw)
        self.assertEqual(rw.card_plan_switch(empty_state, tw, 1, 1000), 129279)

    def test_renwuzhi_attr_bonus_formula_clamps_and_refine(self):
        tw = self.tw
        state, _ = fresh_state(tw)
        self.assertEqual(rw.renwuzhi_attr_bonus(state, tw), {})
        state, _ = cards_state(tw, {CARD_A: make_card(CARD_A, 10011)})
        self.assertEqual(rw.renwuzhi_attr_bonus(state, tw), {
            'HP_MAX': 62, 'M_DEF': 2, 'PVP_DMG_UP': 8})
        state['base']['level'] = 160
        state[p8.CARDS_ROOT][CARD_A]['enhance_level'] = 1
        self.assertEqual(rw.renwuzhi_attr_bonus(state, tw), {
            'HP_MAX': 68, 'M_DEF': 3, 'PVP_DMG_UP': 9})
        state['base']['level'] = 1
        state[p8.CARDS_ROOT][CARD_A]['enhance_level'] = 0
        self.assertEqual(rw.renwuzhi_attr_bonus(state, tw), {
            'HP_MAX': 13, 'M_DEF': 1, 'PVP_DMG_UP': 1})
        # Missing base.level defaults to 160; rank and enhance are clamped.
        state, _ = cards_state(tw, {CARD_A: make_card(
            CARD_A, 10011, rank=99, enhance_level=0)})
        del state['base']
        self.assertEqual(rw.renwuzhi_attr_bonus(state, tw), {
            'HP_MAX': 124, 'M_DEF': 4, 'PVP_DMG_UP': 16})
        state, _ = cards_state(tw, {CARD_A: make_card(
            CARD_A, 10011, rank=0, enhance_level=99)})
        self.assertEqual(rw.renwuzhi_attr_bonus(state, tw), {
            'HP_MAX': 124, 'M_DEF': 4, 'PVP_DMG_UP': 16})
        # Committed refine attrs are summed; candidates are ignored.
        state, _ = cards_state(tw, {CARD_A: make_card(
            CARD_A, 10011, refine_info={
                '1': {'attr': {'CON': 7}, 'No': '1_2',
                      'candidate_attr': {'STR': 99}, 'candidate_No': '1_3'},
                '3': {'attr': {'HIT': 5}, 'No': '3_1',
                      'candidate_attr': {}, 'candidate_No': ''}})})
        self.assertEqual(rw.renwuzhi_attr_bonus(state, tw), {
            'HP_MAX': 62, 'M_DEF': 2, 'PVP_DMG_UP': 8, 'CON': 7, 'HIT': 5})
        # Multiple cards sum; unknown card numbers and container keys skip.
        state, _ = cards_state(tw, {
            CARD_A: make_card(CARD_A, 10011),
            CARD_B: make_card(CARD_B, 170014),
            CARD_C: make_card(CARD_C, 999999)})
        self.assertEqual(rw.renwuzhi_attr_bonus(state, tw), {
            'HP_MAX': 372, 'M_DEF': 2, 'PVP_DMG_UP': 8,
            'M_ATK_MAX': 10, 'M_ATK_MIN': 5, 'HIT': 20})


class TaskPokerRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_task_start_and_continue_checkpoints(self):
        tw = self.tw
        state, items = fresh_state(tw)
        code, data = rw.task_start(state, tw, 1)
        self.assertEqual((code, data), (0, {}))
        root = state[p8.TASK_ROOT]
        self.assertEqual(root['stories'][1], {
            'ID': 1, 'finish_task': [], 'stage_reward': {},
            'continue_task_no': 42181, 'now_route': []})
        self.assertEqual((root['cycle_start_num'],
                          root['cycle_start_num_refresh_ts']), (0, 0))
        before = copy.deepcopy(state)
        self.assertEqual(rw.task_start(state, tw, 1), (102332, {}))
        self.assertEqual(state, before)
        for bad in (999, '1', None, 0, True):
            self.assertEqual(rw.task_start(state, tw, bad), (102333, {}))
        self.assertEqual(state, before)
        # Continuing the already-current first task is an OK no-op.
        self.assertEqual(rw.task_continue(state, tw, 1, 0),
                         (0, {'fetch_task': 42181}))
        self.assertEqual(state, before)
        self.assertEqual(rw.finish_node(state, tw, 1, 42181, 0), (True, True))
        self.assertEqual(rw.finish_node(state, tw, 1, 42181, 0), (True, False))
        self.assertEqual(root['stories'][1]['finish_task'], [42181])
        self.assertEqual(root['stories'][1]['now_route'], [42181])
        self.assertEqual(root['back_node_ending_value'], {42181: 0})
        self.assertEqual(rw.task_continue(state, tw, 1, 0),
                         (0, {'fetch_task': 42190}))
        root = state[p8.TASK_ROOT]
        self.assertEqual(root['stories'][1]['continue_task_no'], 42190)
        # Node without save_point cannot be a back checkpoint.
        rw.finish_node(state, tw, 1, 42190, 0)
        self.assertEqual(rw.task_continue(state, tw, 1, 42190), (102392, {}))
        # Unfinished node and bad node type.
        self.assertEqual(rw.task_continue(state, tw, 1, 42216), (102391, {}))
        for bad in ('0', None, 1.5):
            self.assertEqual(rw.task_continue(state, tw, 1, bad), (102391, {}))
        # Node 42275 saves to 42199 and can be resumed.
        state2, items2 = fresh_state(tw)
        rw.task_start(state2, tw, 1)
        self.assertEqual(rw.finish_node(state2, tw, 1, 42275, 7), (True, True))
        self.assertEqual(state2[p8.TASK_ROOT]['back_node_ending_value'], {42199: 7})
        self.assertEqual(rw.task_continue(state2, tw, 1, 42275),
                         (0, {'fetch_task': 42275}))
        self.assertEqual(rw.finish_node(state2, tw, 99, 42181), (False, False))
        self.assertEqual(rw.finish_node(state2, tw, 1, 42199), (False, False))
        # All show tasks finished -> no next task.
        state3, items3 = fresh_state(tw)
        rw.task_start(state3, tw, 1)
        for task_no in tw.rows['renwuzhi_task_story'][1]['show_task']:
            rw.finish_node(state3, tw, 1, task_no, 0)
        self.assertEqual(rw.task_continue(state3, tw, 1, 0), (102337, {}))
        self.assertEqual(rw.task_continue(state3, tw, 99, 0), (102333, {}))
        self.assertEqual(rw.task_continue({}, tw, 1, 0), (102333, {}))

    def test_task_stage_rewards_grant_fixed_stuff_once(self):
        tw = self.tw
        state, items = fresh_state(tw)
        self.assertEqual(rw.task_stage_reward(state, tw, items, 1, 1), 102333)
        rw.task_start(state, tw, 1)
        before = copy.deepcopy(state)
        self.assertEqual(rw.task_stage_reward(state, tw, items, 1, 1), 102335)
        self.assertEqual(state, before)
        for bad_stage in (0, 4, '1', None, True):
            self.assertEqual(rw.task_stage_reward(
                state, tw, items, 1, bad_stage), 3)
        show = list(tw.rows['renwuzhi_task_story'][1]['show_task'])
        for task_no in show[:10]:
            rw.finish_node(state, tw, 1, task_no, 0)
        self.assertEqual(rw.task_stage_reward(
            state, tw, items, 1, 1, now=111, rng=random.Random(0)), 0)
        self.assertEqual(state[p8.TASK_ROOT]['stories'][1]['stage_reward'],
                         {1: 111})
        self.assertEqual(bag_count(state, 500987), 1)
        before = copy.deepcopy(state)
        self.assertEqual(rw.task_stage_reward(state, tw, items, 1, 1), 102332)
        self.assertEqual(state, before)
        for task_no in show[10:17]:
            rw.finish_node(state, tw, 1, task_no, 0)
        self.assertEqual(rw.task_stage_reward(state, tw, items, 1, 2), 102335)
        extra_ids = [node_no for node_no in sorted(
            tw.rows['renwuzhi_task_story_node'])
            if node_no not in state[p8.TASK_ROOT]['stories'][1]['finish_task']]
        for task_no in extra_ids[:3]:
            rw.finish_node(state, tw, 1, task_no, 0)
        self.assertEqual(len(state[p8.TASK_ROOT]['stories'][1]['finish_task']), 20)
        self.assertEqual(rw.task_stage_reward(
            state, tw, items, 1, 2, now=222, rng=random.Random(0)), 0)
        self.assertEqual(state[p8.TASK_ROOT]['stories'][1]['stage_reward'],
                         {1: 111, 2: 222})
        self.assertEqual(bag_count(state, 500987), 3)
        for task_no in extra_ids[3:13]:
            rw.finish_node(state, tw, 1, task_no, 0)
        self.assertEqual(len(state[p8.TASK_ROOT]['stories'][1]['finish_task']), 30)
        self.assertEqual(rw.task_stage_reward(
            state, tw, items, 1, 3, now=333, rng=random.Random(0)), 0)
        self.assertEqual(bag_count(state, 500987), 7)
        self.assertEqual(state[p8.TASK_ROOT]['stories'][1]['stage_reward'],
                         {1: 111, 2: 222, 3: 333})

    def test_poker_exchange_token_daily_limit_reset_and_coins(self):
        tw = self.tw
        state, items = fresh_state(tw, gold=10000)
        payload = rw.poker_exchange_token(state, tw, NOW)
        self.assertEqual(payload, {'e_c': 0, 'token_num': 1000})
        root = state[p8.POKER_ROOT]
        self.assertEqual(state['base']['gold'], 0)
        self.assertEqual((root['token_purchase_day_times'],
                          root['token_balance'], root['purchase_reset_day'],
                          root['signature'], root['token_game_delta'],
                          root['renwuzhi_couple']),
                         (1, 1000, rw.day_index(NOW), '', 0, {}))
        self.assertNotIn('festival_coins', state['base'])
        state['base']['gold'] = 100000
        self.assertEqual(rw.poker_exchange_token(state, tw, NOW),
                         {'e_c': 0, 'token_num': 1000})
        root = state[p8.POKER_ROOT]
        self.assertEqual((root['token_purchase_day_times'],
                          root['token_balance'], state['base']['gold']),
                         (2, 2000, 0))
        state['base']['gold'] = 100000
        self.assertEqual(rw.poker_exchange_token(state, tw, NOW),
                         {'e_c': 0, 'token_num': 1000})
        root = state[p8.POKER_ROOT]
        self.assertEqual((root['token_purchase_day_times'],
                          root['token_balance']), (3, 3000))
        state['base']['gold'] = 100000
        before = copy.deepcopy(state)
        self.assertEqual(rw.poker_exchange_token(state, tw, NOW),
                         {'e_c': 129255, 'token_num': 0})
        self.assertEqual(state, before)
        # Next day resets the purchase count (and keeps token_balance).
        state['base']['gold'] = 9999
        before = copy.deepcopy(state)
        self.assertEqual(rw.poker_exchange_token(state, tw, NOW + 86400),
                         {'e_c': 129287, 'token_num': 0})
        self.assertEqual(state, before)
        state['base']['gold'] = 10000
        self.assertEqual(rw.poker_exchange_token(state, tw, NOW + 86400),
                         {'e_c': 0, 'token_num': 1000})
        root = state[p8.POKER_ROOT]
        self.assertEqual((root['token_purchase_day_times'],
                          root['purchase_reset_day'], root['token_balance'],
                          state['base']['gold']),
                         (1, rw.day_index(NOW + 86400), 4000, 0))
        # 05:00 boundary: 1 second earlier stays in the old day.
        boundary = ts(2023, 4, 11, 5)
        fresh, _ = fresh_state(tw, gold=10 ** 6)
        self.assertEqual(rw.poker_exchange_token(fresh, tw, boundary - 1),
                         {'e_c': 0, 'token_num': 1000})
        self.assertEqual(rw.poker_exchange_token(fresh, tw, boundary - 1),
                         {'e_c': 0, 'token_num': 1000})
        self.assertEqual(fresh['base']['gold'], 10 ** 6 - 10000 - 100000)
        self.assertEqual(rw.poker_exchange_token(fresh, tw, boundary),
                         {'e_c': 0, 'token_num': 1000})
        self.assertEqual(fresh['base']['gold'], 10 ** 6 - 10000 - 100000 - 10000)
        # festival_coins is only written when enabled and accumulates.
        coins, _ = fresh_state(tw, gold=110000)
        self.assertEqual(rw.poker_exchange_token(
            coins, tw, NOW, festival_coins=True), {'e_c': 0, 'token_num': 1000})
        self.assertEqual(coins['base']['festival_coins'], {1141: 1000})
        coins['base']['festival_coins'][1141] = 5
        self.assertEqual(rw.poker_exchange_token(
            coins, tw, NOW, festival_coins=True), {'e_c': 0, 'token_num': 1000})
        self.assertEqual(coins['base']['festival_coins'], {1141: 1005})
        # Insufficient gold does not create or change state.
        poor, _ = fresh_state(tw, gold=9999)
        before = copy.deepcopy(poor)
        self.assertEqual(rw.poker_exchange_token(poor, tw, NOW),
                         {'e_c': 129287, 'token_num': 0})
        self.assertEqual(poor, before)

    def test_poker_signature_validation(self):
        tw = self.tw
        state, items = fresh_state(tw)
        self.assertEqual(rw.poker_update_signature(state, tw, 'hello'),
                         {'event': 5, 'e_c': 0})
        root = state[p8.POKER_ROOT]
        self.assertEqual((root['signature'], root['token_purchase_day_times'],
                          root['token_balance'], root['purchase_reset_day']),
                         ('hello', 0, 0, 0))
        before = copy.deepcopy(state)
        self.assertEqual(rw.poker_update_signature(state, tw, 'hello'),
                         {'event': 5, 'e_c': 0})
        self.assertEqual(state, before)
        self.assertEqual(rw.poker_update_signature(state, tw, 'abcdefghijk'),
                         {'event': 5, 'e_c': 0})
        root = state[p8.POKER_ROOT]
        self.assertEqual(root['signature'], 'abcdefghijk')
        before = copy.deepcopy(state)
        for bad in ('abcdefghijkl', None, 123, b'hello', ['x']):
            with self.subTest(bad=bad):
                self.assertEqual(rw.poker_update_signature(state, tw, bad),
                                 {'event': 5, 'e_c': 3})
                self.assertEqual(state, before)
        self.assertEqual(rw.poker_update_signature(state, tw, ''),
                         {'event': 5, 'e_c': 0})
        self.assertEqual(state[p8.POKER_ROOT]['signature'], '')


class Routes(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = replace(LIVE, children={**LIVE.children, **p8.ROOTS, STAR_BAG: INVENTORY[STAR_BAG]})
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.registry = Registry(catalog=cls.catalog).current
        cls.routes = cls.registry.by_name

    def make_world(self, *, schema=None, gold=0, level=129, items_map=None,
                   roots=None, extra_base=None, normal_items=True):
        schema = schema or self.schema
        state = {'base': {'gold': gold, 'level': level}}
        items = NormalItems.load(self.tw)
        items.initialize(state)
        for number, amount in (items_map or {}).items():
            items.grant(state, number, amount)
        if extra_base:
            state['base'].update(copy.deepcopy(extra_base))
        if roots:
            state.update(copy.deepcopy(roots))
        props = Properties(1, schema, LIVE_VERSION, state)
        receipts = []
        order = []
        world = SimpleNamespace(
            tw=self.tw, flushed=0, receipts=receipts, order=order, players={})
        world.normal_items = items if normal_items else None

        async def change_locked(player, operation, mutate):
            with props.edit() as draft:
                result = mutate(draft)
            receipt = f'receipt-{len(receipts)}'
            receipts.append((operation, result))
            return receipt

        async def flush_owner(player):
            world.flushed += 1
            order.append('flush')

        world.change_locked = change_locked
        world.flush_owner = flush_owner
        world.app = SimpleNamespace(
            db=SimpleNamespace(delivered=AsyncMock()), world=world)
        session = SimpleNamespace(
            reply=AsyncMock(side_effect=lambda *args: order.append(('reply', *args))),
            conn=SimpleNamespace(abort=Mock()), state='IN_GAME', app=world.app,
            log=Mock(), entity=SimpleNamespace(guid=1))
        actor = SimpleNamespace(properties=props,
                                body=SimpleNamespace(spaceno=5, position=(0.0, 0.0, 0.0)))
        player = SimpleNamespace(
            actor=actor, session=session, lock=asyncio.Lock(), pending=False)
        world.players[1] = player
        return SimpleNamespace(
            world=world, props=props, session=session, player=player,
            receipts=receipts, order=order, items=items)

    async def call(self, env, name, *args):
        env.session.reply.reset_mock()
        env.order.clear()
        await self.routes[name].handler(env.session, name, args)

    def test_routes_follow_catalog_and_imp_p8_xingzhen_owns_them(self):
        expected = {
            'rpc_ziwei_doushu_upgrade', 'rpc_ziwei_doushu_break',
            'rpc_renwuzhi_draw_once', 'rpc_renwuzhi_draw_ten_times',
            'rpc_renwuzhi_draw_100_times', 'rpc_renwuzhi_draw_buy_stuff',
            'rpc_renwuzhi_draw_exchange_stuff',
            'rpc_renwuzhi_draw_receive_total_times_reward',
            'rpc_renwuzhi_draw_receive_total_times_reward_new',
            'rpc_renwuzhi_draw_receive_fanli_reward',
            'rpc_renwuzhi_draw_receive_monthly_baodi_reward',
            'rpc_renwuzhi_draw_receive_rarity_extra_reward',
            'rpc_renwuzhi_draw_receive_theme_collection_reward',
            'rpc_renwuzhi_card_enhance', 'rpc_renwuzhi_card_rankup',
            'rpc_renwuzhi_card_resolve', 'rpc_renwuzhi_card_inherit',
            'rpc_renwuzhi_card_refine', 'rpc_renwuzhi_card_refine_confirm',
            'rpc_renwuzhi_card_plan_save', 'rpc_renwuzhi_card_plan_switch',
            'renwuzhi_task_start', 'renwuzhi_task_continue',
            'renwuzhi_task_get_stage_reward',
            'rpc_renwuzhi_poker_exchange_token',
            'rpc_renwuzhi_poker_update_signature',
        }
        self.assertEqual(len(expected), 26)
        self.assertEqual(set(self.registry.modules['imp_p8_xingzhen']), expected)
        for module, names in self.registry.modules.items():
            if module != 'imp_p8_xingzhen':
                self.assertFalse(set(names) & expected)
        for name in expected:
            method = self.catalog.by_name[name]
            route = self.registry.by_name[name]
            self.assertEqual(route.requires, 'catalog')
            self.assertTrue(route.signatures.issubset(set(method.sampled_arities)))
        fanli = self.registry.by_name['rpc_renwuzhi_draw_receive_fanli_reward']
        self.assertEqual(fanli.wire_signatures, ((3, ()), (0, ())))
        self.assertEqual(fanli.signatures, {(3, 0), (0, 0)})
        self.assertEqual(self.catalog.by_name['rpc_ziwei_doushu_upgrade'].index,
                         1862694982)
        self.assertEqual(self.catalog.by_name['rpc_ziwei_doushu_break'].index,
                         2067694881)
        self.assertEqual(fanli.arity, (3,))
        self.assertEqual(fanli.alternatives, ((0, ()),))

    async def test_ziwei_routes_reply_event_and_error_without_writes(self):
        env = self.make_world(gold=100000, items_map={3118022: 5})
        before_t = int(time.time())
        await self.call(env, 'rpc_ziwei_doushu_upgrade', 1)
        after_t = int(time.time())
        keys = [f'{d}_1_0' for d in (1, 2, 3, 4)]
        payload = {
            'errcode': 0, 'event': 'e_ziwei_upgrade',
            'data': {'mingpu_dict': {
                key: {'mingpu_no': key, 'level': 1, 'exp': 100} for key in keys},
                'count': 1}}
        env.session.reply.assert_awaited_once_with('ziwei_do_event', payload)
        self.assertEqual(env.order, ['flush', ('reply', 'ziwei_do_event', payload)])
        self.assertEqual(env.world.flushed, 1)
        env.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        self.assertEqual(len(env.receipts), 1)
        operation, result = env.receipts[0]
        self.assertRegex(operation, r'^p8b:rpc_ziwei_doushu_upgrade:[0-9a-f]{32}$')
        self.assertEqual(result, b'rpc_ziwei_doushu_upgrade')
        stored = env.props.snapshot_root(p8.ZIWEI_ROOT, View.STORE)
        self.assertEqual(stored['level'],
                         {key: {'level': 1, 'exp': 0} for key in keys})
        self.assertIn(stored['daily_reset_day'],
                      {zw.day_index(before_t), zw.day_index(after_t)})
        self.assertEqual(bag_count({NORMAL_BAG: env.props.snapshot_root(
            NORMAL_BAG, View.STORE)}, 3118022), 4)
        self.assertEqual(env.props.snapshot_root(
            'base', View.STORE)['gold'], 96500)
        owner = env.props.snapshot_root(p8.ZIWEI_ROOT, View.OWNER)
        self.assertNotIn('daily_reset_day', owner)
        # Error: missing upgrade stuff -> reply error without commit/flush.
        env2 = self.make_world(gold=100000)
        await self.call(env2, 'rpc_ziwei_doushu_upgrade', 1)
        error = {'errcode': 143152, 'event': 'e_ziwei_upgrade', 'data': {}}
        env2.session.reply.assert_awaited_once_with('ziwei_do_event', error)
        self.assertEqual(env2.order, [('reply', 'ziwei_do_event', error)])
        self.assertEqual(env2.world.flushed, 0)
        self.assertEqual(env2.receipts, [])
        env2.world.app.db.delivered.assert_not_awaited()
        self.assertFalse(env2.props.has_root(p8.ZIWEI_ROOT))
        # Break: inner break at level 5 succeeds for all four directions.
        root = {'stage': 0, 'level': {f'{d}_1_0': {'level': 5, 'exp': 0}
                                      for d in (1, 2, 3, 4)},
                'upgrade_daily_times': 0, 'dunwu_daily_times': 0}
        env3 = self.make_world(
            gold=500000, items_map={3118023: 2},
            roots={p8.ZIWEI_ROOT: root})
        await self.call(env3, 'rpc_ziwei_doushu_break')
        payload = {'errcode': 0, 'event': 'e_ziwei_break',
                   'data': {'inner_break': True}}
        env3.session.reply.assert_awaited_once_with('ziwei_do_event', payload)
        self.assertEqual(env3.order, ['flush', ('reply', 'ziwei_do_event', payload)])
        env3.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        stored = env3.props.snapshot_root(p8.ZIWEI_ROOT, View.STORE)
        self.assertEqual(stored['level'], {
            f'{d}_2_0': {'level': 5, 'exp': 0} for d in (1, 2, 3, 4)})
        # Break error: nothing breakable -> reply 143156 without writes.
        bad_root = {'stage': 0, 'level': {f'{d}_1_0': {'level': 4, 'exp': 0}
                                          for d in (1, 2, 3, 4)}}
        env4 = self.make_world(
            gold=500000, items_map={3118023: 2},
            roots={p8.ZIWEI_ROOT: bad_root})
        await self.call(env4, 'rpc_ziwei_doushu_break')
        error = {'errcode': 143156, 'event': 'e_ziwei_break', 'data': {}}
        env4.session.reply.assert_awaited_once_with('ziwei_do_event', error)
        self.assertEqual(env4.order, [('reply', 'ziwei_do_event', error)])
        self.assertEqual((env4.world.flushed, env4.receipts), (0, []))
        env4.world.app.db.delivered.assert_not_awaited()

    async def test_draw_routes_reply_then_obtain_informs(self):
        env = self.make_world(items_map={3154012: 2, 3154013: 2, 3154014: 2})
        await self.call(env, 'rpc_renwuzhi_draw_once', 1, None)
        calls = env.session.reply.await_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[0], 'rpc_persona_drawcard_draw')
        payload = calls[0].args[1]
        self.assertEqual((payload['event'], payload['e_c']), (2, 0))
        record = payload['data']['reward_info'][0]
        card_no = next(iter(record))
        inform = calls[1].args
        self.assertEqual(inform[0], 'rpc_renwuzhi_card_obtain_inform')
        cid = inform[1]
        self.assertRegex(cid, r'^[A-Za-z0-9+/]{16}$')
        self.assertEqual(inform[2:], (card_no, 1, True))
        self.assertEqual(env.order, [
            'flush',
            ('reply', 'rpc_persona_drawcard_draw', payload),
            ('reply', 'rpc_renwuzhi_card_obtain_inform', cid, card_no, 1, True),
        ])
        env.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        operation, result = env.receipts[0]
        self.assertRegex(operation, r'^p8b:rpc_renwuzhi_draw_once:[0-9a-f]{32}$')
        self.assertEqual(result, b'rpc_renwuzhi_draw_once')
        cards = env.props.snapshot_root(p8.CARDS_ROOT, View.STORE)
        self.assertEqual(cards[cid]['No'], card_no)
        pool = env.props.snapshot_root(p8.DRAW_ROOT, View.STORE)[1]
        self.assertEqual((pool['draw_times_today'],
                          pool['monthly_rewards']['draw_times']), (1, 1))
        bag = env.props.snapshot_root(STAR_BAG, View.STORE)
        for number in (3154012, 3154013, 3154014):
            self.assertEqual(bag_count({STAR_BAG: bag}, number), 1)
        # Draw error replies once and leaves everything untouched.
        env_err = self.make_world(items_map={3154012: 1})
        await self.call(env_err, 'rpc_renwuzhi_draw_once', 1, None)
        payload = {'event': 2, 'e_c': 129289, 'data': {}}
        env_err.session.reply.assert_awaited_once_with(
            'rpc_persona_drawcard_draw', payload)
        self.assertEqual(env_err.order, [
            ('reply', 'rpc_persona_drawcard_draw', payload)])
        self.assertEqual((env_err.world.flushed, env_err.receipts), (0, []))
        env_err.world.app.db.delivered.assert_not_awaited()
        self.assertFalse(env_err.props.has_root(p8.CARDS_ROOT))

    async def test_draw_ten_and_100_routes_send_all_informs(self):
        env = self.make_world(items_map={
            3154012: 10, 3154013: 10, 3154014: 10, 3154005: 10})
        await self.call(env, 'rpc_renwuzhi_draw_ten_times', 1,
                        {'reject_stuff': 3154005})
        calls = env.session.reply.await_args_list
        self.assertEqual(len(calls), 11)
        payload = calls[0].args[1]
        self.assertEqual((calls[0].args[0], payload['event'], payload['e_c']),
                         ('rpc_persona_drawcard_draw', 3, 0))
        self.assertEqual(len(payload['data']['reward_info']), 10)
        infos = [call.args for call in calls[1:]]
        for info in infos:
            self.assertEqual(len(info), 5)
            self.assertEqual(info[0], 'rpc_renwuzhi_card_obtain_inform')
            self.assertRegex(info[1], r'^[A-Za-z0-9+/]{16}$')
            self.assertEqual(info[3], 1)
            self.assertIs(type(info[4]), bool)
        stored_cards = [value for key, value in env.props.snapshot_root(
            p8.CARDS_ROOT, View.STORE).items()
            if isinstance(value, dict) and 'No' in value]
        self.assertEqual(sum(1 for info in infos if info[4]), len(stored_cards))
        self.assertEqual(env.order[0], 'flush')
        self.assertEqual(len(env.order), 12)
        env.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        bag = env.props.snapshot_root(STAR_BAG, View.STORE)
        for number in (3154012, 3154013, 3154014, 3154005):
            self.assertEqual(bag_count({STAR_BAG: bag}, number), 0)
        env100 = self.make_world(items_map={3154015: 1})
        await self.call(env100, 'rpc_renwuzhi_draw_100_times', 1)
        calls = env100.session.reply.await_args_list
        self.assertEqual(len(calls), 101)
        payload = calls[0].args[1]
        self.assertEqual((payload['event'], payload['e_c']), (6, 0))
        self.assertEqual(len(payload['data']['reward_info']), 100)
        infos = [call.args for call in calls[1:]]
        self.assertTrue(all(info[0] == 'rpc_renwuzhi_card_obtain_inform'
                            for info in infos))
        self.assertEqual(env100.order[0], 'flush')
        self.assertEqual(len(env100.order), 102)
        env100.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        bag = env100.props.snapshot_root(STAR_BAG, View.STORE)
        self.assertEqual(bag_count({STAR_BAG: bag}, 3154015), 0)

    async def test_card_routes_reply_back_codes_and_persist(self):
        cards_root = {
            'equip_plans': {}, 'current_plan': 0, 'current_buffs': {},
            'current_passive_skills': {}, 'can_diy_card_nos': [],
            CARD_A: make_card(CARD_A, 10011),
        }
        env = self.make_world(
            items_map={3154101: 1}, roots={p8.CARDS_ROOT: cards_root})
        await self.call(env, 'rpc_renwuzhi_card_enhance', CARD_A, {3154101: 1})
        env.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_card_enhance_back', 0)
        self.assertEqual(env.order, [
            'flush', ('reply', 'rpc_renwuzhi_card_enhance_back', 0)])
        env.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        stored = env.props.snapshot_root(p8.CARDS_ROOT, View.STORE)
        self.assertEqual((stored[CARD_A]['enhance_level'],
                          stored[CARD_A]['power']), (1, 10000))
        self.assertEqual(bag_count({STAR_BAG: env.props.snapshot_root(
            STAR_BAG, View.STORE)}, 3154101), 0)
        # Error reply (missing card) is not a fallback: it sends 129266.
        await self.call(env, 'rpc_renwuzhi_card_enhance', CARD_Z, {3154101: 1})
        env.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_card_enhance_back', 129266)
        self.assertEqual(env.order, [
            ('reply', 'rpc_renwuzhi_card_enhance_back', 129266)])
        self.assertEqual(len(env.receipts), 1)
        env.world.app.db.delivered.assert_awaited_once()
        # Rankup / resolve / inherit routes.
        root_rank = copy.deepcopy(cards_root)
        root_rank[CARD_A] = make_card(CARD_A, 10011, namesake=1)
        env_rank = self.make_world(
            items_map={3154201: 2}, roots={p8.CARDS_ROOT: root_rank})
        await self.call(env_rank, 'rpc_renwuzhi_card_rankup', CARD_A)
        env_rank.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_card_rankup_back', 0)
        stored = env_rank.props.snapshot_root(p8.CARDS_ROOT, View.STORE)
        self.assertEqual((stored[CARD_A]['rank'], stored[CARD_A]['namesake']),
                         (1, 0))
        env_res = self.make_world(
            roots={p8.CARDS_ROOT: {**copy.deepcopy(cards_root),
                                   CARD_A: make_card(CARD_A, 10011, namesake=1)}})
        await self.call(env_res, 'rpc_renwuzhi_card_resolve', {CARD_A: 1})
        env_res.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_card_resolve_back', 0)
        self.assertEqual(bag_count({STAR_BAG: env_res.props.snapshot_root(
            STAR_BAG, View.STORE)}, 3154201), 1)
        root_inh = copy.deepcopy(cards_root)
        root_inh[CARD_A] = make_card(CARD_A, 10011)
        root_inh[CARD_B] = make_card(CARD_B, 10011, power=10000, enhance_level=1)
        env_inh = self.make_world(roots={p8.CARDS_ROOT: root_inh})
        await self.call(env_inh, 'rpc_renwuzhi_card_inherit', CARD_A, CARD_B)
        env_inh.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_card_inherit_back', 0)
        stored = env_inh.props.snapshot_root(p8.CARDS_ROOT, View.STORE)
        self.assertEqual((stored[CARD_A]['power'], stored[CARD_A]['enhance_level']),
                         (8000, 1))
        self.assertEqual((stored[CARD_B]['power'], stored[CARD_B]['enhance_level']),
                         (0, 0))
        # Rule 137 is level 140. A pending preview in an imported high-level
        # checkpoint is not a way around the same gate.
        self.assertEqual(self.tw.get('gameplay_opening_rule', 137)['level'], 140)
        for level in (129, 140, 160):
            root_ref = copy.deepcopy(cards_root)
            root_ref[CARD_A] = make_card(CARD_A, 170014, rank=5)
            env_ref = self.make_world(level=level, gold=200000, items_map={3154204: 1},
                                      roots={p8.CARDS_ROOT: root_ref})
            before = env_ref.props.snapshot(View.STORE)
            for op, args in [('refine', (CARD_A, '3', 3154204)), ('refine_confirm', (CARD_A, '3'))]:
                name = 'rpc_renwuzhi_card_' + op
                await self.call(env_ref, name, *args)
                env_ref.session.reply.assert_awaited_once_with(name + '_back', 112006)
                self.assertEqual(before, env_ref.props.snapshot(View.STORE))
                self.assertFalse(env_ref.receipts)
        # Plan save / switch routes.
        env_plan = self.make_world(roots={p8.CARDS_ROOT: copy.deepcopy(cards_root)})
        await self.call(env_plan, 'rpc_renwuzhi_card_plan_save',
                        1, {CARD_A: 2}, 4)
        env_plan.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_card_plan_save_back', 0)
        stored = env_plan.props.snapshot_root(p8.CARDS_ROOT, View.STORE)
        self.assertEqual(stored['equip_plans'][1], {
            'miaowu': 0, 'miaowu_link': 4, 'link_category': 0, CARD_A: 2})
        await self.call(env_plan, 'rpc_renwuzhi_card_plan_switch', 1)
        env_plan.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_card_plan_switch_back', 0)
        stored = env_plan.props.snapshot_root(p8.CARDS_ROOT, View.STORE)
        self.assertEqual(stored['current_plan'], 1)
        self.assertGreater(stored['equip_plans']['last_switch_ts'], 0)
        await self.call(env_plan, 'rpc_renwuzhi_card_plan_switch', 2)
        env_plan.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_card_plan_switch_back', 129279)

    async def test_task_routes_start_continue_stage_and_noop(self):
        env = self.make_world()
        await self.call(env, 'renwuzhi_task_start', 1)
        env.session.reply.assert_awaited_once_with(
            'renwuzhi_task_start_back', 0, {})
        self.assertEqual(env.order, [
            'flush', ('reply', 'renwuzhi_task_start_back', 0, {})])
        env.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        stored = env.props.snapshot_root(p8.TASK_ROOT, View.STORE)
        self.assertEqual(stored['stories'][1], {
            'ID': 1, 'finish_task': [], 'stage_reward': {},
            'continue_task_no': 42181, 'now_route': []})
        await self.call(env, 'renwuzhi_task_start', 1)
        env.session.reply.assert_awaited_once_with(
            'renwuzhi_task_start_back', 102332, {})
        self.assertEqual(env.order, [
            ('reply', 'renwuzhi_task_start_back', 102332, {})])
        self.assertEqual(len(env.receipts), 1)
        env.world.app.db.delivered.assert_awaited_once()
        # Continuing the current node is an OK no-op without flush/receipt.
        await self.call(env, 'renwuzhi_task_continue', 1, 0)
        env.session.reply.assert_awaited_once_with(
            'renwuzhi_task_continue_back', 0, {'fetch_task': 42181})
        self.assertEqual(env.order, [
            ('reply', 'renwuzhi_task_continue_back', 0, {'fetch_task': 42181})])
        self.assertEqual(len(env.receipts), 1)
        story = {'ID': 1, 'finish_task': [42181], 'stage_reward': {},
                 'continue_task_no': 42181, 'now_route': [42181]}
        env2 = self.make_world(roots={p8.TASK_ROOT: {'stories': {1: story}}})
        await self.call(env2, 'renwuzhi_task_continue', 1, 0)
        env2.session.reply.assert_awaited_once_with(
            'renwuzhi_task_continue_back', 0, {'fetch_task': 42190})
        self.assertEqual(env2.order, [
            'flush',
            ('reply', 'renwuzhi_task_continue_back', 0, {'fetch_task': 42190})])
        env2.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        self.assertEqual(env2.props.snapshot_root(
            p8.TASK_ROOT, View.STORE)['stories'][1]['continue_task_no'], 42190)
        await self.call(env2, 'renwuzhi_task_continue', 1, 42216)
        env2.session.reply.assert_awaited_once_with(
            'renwuzhi_task_continue_back', 102391, {})
        self.assertEqual(env2.order, [
            ('reply', 'renwuzhi_task_continue_back', 102391, {})])
        self.assertEqual(len(env2.receipts), 1)
        # Stage reward route has no S2C callback: commit + flush, no reply.
        show = list(self.tw.rows['renwuzhi_task_story'][1]['show_task'])
        story = {'ID': 1, 'finish_task': show[:10], 'stage_reward': {},
                 'continue_task_no': 42181, 'now_route': show[:10]}
        env3 = self.make_world(roots={p8.TASK_ROOT: {'stories': {1: story}}})
        before_t = int(time.time())
        await self.call(env3, 'renwuzhi_task_get_stage_reward', 1, 1)
        after_t = int(time.time())
        env3.session.reply.assert_not_awaited()
        self.assertEqual(env3.order, ['flush'])
        env3.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        operation, result = env3.receipts[0]
        self.assertRegex(operation,
                         r'^p8b:renwuzhi_task_get_stage_reward:[0-9a-f]{32}$')
        stored = env3.props.snapshot_root(p8.TASK_ROOT, View.STORE)
        stamp = stored['stories'][1]['stage_reward'][1]
        self.assertIn(stamp, {before_t, after_t})
        self.assertEqual(bag_count({NORMAL_BAG: env3.props.snapshot_root(
            NORMAL_BAG, View.STORE)}, 500987), 1)
        await self.call(env3, 'renwuzhi_task_get_stage_reward', 1, 1)
        env3.session.reply.assert_not_awaited()
        self.assertEqual(env3.order, [])
        self.assertEqual(len(env3.receipts), 1)
        env3.world.app.db.delivered.assert_awaited_once()

    async def test_poker_routes_exchange_signature_and_festival_coins(self):
        env = self.make_world(gold=10000)
        await self.call(env, 'rpc_renwuzhi_poker_exchange_token')
        env.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_poker_exchange_token_back',
            {'e_c': 0, 'token_num': 1000})
        self.assertEqual(env.order, ['flush', (
            'reply', 'rpc_renwuzhi_poker_exchange_token_back',
            {'e_c': 0, 'token_num': 1000})])
        env.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        stored = env.props.snapshot_root(p8.POKER_ROOT, View.STORE)
        self.assertEqual((stored['token_purchase_day_times'],
                          stored['token_balance'], stored['purchase_reset_day']),
                         (1, 1000, rw.day_index(int(time.time()))))
        self.assertEqual(env.props.snapshot_root(
            'base', View.STORE)['gold'], 0)
        self.assertNotIn('festival_coins', env.props.snapshot_root(
            'base', View.STORE))
        await self.call(env, 'rpc_renwuzhi_poker_update_signature', 'hello')
        env.session.reply.assert_awaited_once_with(
            'rpc_persona_poker_signature_back', {'event': 5, 'e_c': 0})
        self.assertEqual(env.order, ['flush', (
            'reply', 'rpc_persona_poker_signature_back',
            {'event': 5, 'e_c': 0})])
        self.assertEqual(env.props.snapshot_root(
            p8.POKER_ROOT, View.STORE)['signature'], 'hello')
        self.assertEqual(len(env.receipts), 2)
        # Same signature is an OK no-op; invalid signature is an error.
        await self.call(env, 'rpc_renwuzhi_poker_update_signature', 'hello')
        env.session.reply.assert_awaited_once_with(
            'rpc_persona_poker_signature_back', {'event': 5, 'e_c': 0})
        self.assertEqual(env.order, [(
            'reply', 'rpc_persona_poker_signature_back',
            {'event': 5, 'e_c': 0})])
        self.assertEqual(len(env.receipts), 2)
        await self.call(env, 'rpc_renwuzhi_poker_update_signature', 'x' * 12)
        env.session.reply.assert_awaited_once_with(
            'rpc_persona_poker_signature_back', {'event': 5, 'e_c': 3})
        self.assertEqual(env.order, [(
            'reply', 'rpc_persona_poker_signature_back',
            {'event': 5, 'e_c': 3})])
        self.assertEqual(len(env.receipts), 2)
        # Insufficient gold error leaves state untouched.
        poor = self.make_world(gold=5000)
        await self.call(poor, 'rpc_renwuzhi_poker_exchange_token')
        poor.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_poker_exchange_token_back',
            {'e_c': 129287, 'token_num': 0})
        self.assertEqual(poor.order, [(
            'reply', 'rpc_renwuzhi_poker_exchange_token_back',
            {'e_c': 129287, 'token_num': 0})])
        self.assertEqual((poor.world.flushed, poor.receipts), (0, []))
        self.assertFalse(poor.props.has_root(p8.POKER_ROOT))
        # With festival_coins declared in the merged base schema it is filled.
        base = LIVE.children['base']
        merged_base = replace(base, children={**base.children, **p8.BASE_FIELDS})
        schema2 = replace(LIVE, children={
            **LIVE.children, **p8.ROOTS, STAR_BAG: INVENTORY[STAR_BAG], 'base': merged_base})
        env2 = self.make_world(schema=schema2, gold=10000)
        await self.call(env2, 'rpc_renwuzhi_poker_exchange_token')
        env2.session.reply.assert_awaited_once_with(
            'rpc_renwuzhi_poker_exchange_token_back',
            {'e_c': 0, 'token_num': 1000})
        self.assertEqual(env2.props.snapshot_root(
            'base', View.STORE)['festival_coins'], {1141: 1000})
        env3 = self.make_world(schema=schema2, gold=110000,
                               extra_base={'festival_coins': {1141: 5}})
        await self.call(env3, 'rpc_renwuzhi_poker_exchange_token')
        self.assertEqual(env3.props.snapshot_root(
            'base', View.STORE)['festival_coins'], {1141: 1005})
        await self.call(env3, 'rpc_renwuzhi_poker_exchange_token')
        self.assertEqual(env3.props.snapshot_root(
            'base', View.OWNER)['festival_coins'], {1141: 2005})

    async def test_route_guards_and_missing_roots_record_gaps(self):
        base_only = LIVE
        env = self.make_world(
            schema=base_only, gold=100000, items_map={3118022: 5})
        gaps = Mock()
        env.world.app.gaps = gaps
        await self.call(env, 'rpc_ziwei_doushu_upgrade', 1)
        gaps.record.assert_called_once_with(
            'xingzhen', 'rpc_ziwei_doushu_upgrade', 'root_not_declared',
            session=env.session)
        env.session.reply.assert_not_awaited()
        self.assertEqual((env.order, env.receipts, env.world.flushed), ([], [], 0))
        # normal_items missing -> gap, no reply.
        env2 = self.make_world(gold=100000, items_map={3118022: 5},
                               normal_items=False)
        gaps2 = Mock()
        env2.world.app.gaps = gaps2
        await self.call(env2, 'rpc_ziwei_doushu_upgrade', 1)
        gaps2.record.assert_called_once_with(
            'xingzhen', 'rpc_ziwei_doushu_upgrade', 'normal_items_missing',
            session=env2.session)
        env2.session.reply.assert_not_awaited()
        self.assertEqual((env2.order, env2.receipts), ([], []))
        # Ownership / state / pending guards silently drop the request.
        env3 = self.make_world(gold=100000, items_map={3118022: 5})
        env3.session.state = 'LOGIN'
        await self.call(env3, 'rpc_ziwei_doushu_upgrade', 1)
        env3.session.reply.assert_not_awaited()
        env3.session.state = 'IN_GAME'
        env3.player.pending = True
        await self.call(env3, 'rpc_ziwei_doushu_upgrade', 1)
        env3.session.reply.assert_not_awaited()
        env3.player.pending = False
        real_session = env3.player.session
        env3.player.session = SimpleNamespace()
        await self.call(env3, 'rpc_ziwei_doushu_upgrade', 1)
        env3.session.reply.assert_not_awaited()
        env3.player.session = real_session
        env3.world.players.pop(1)
        await self.call(env3, 'rpc_ziwei_doushu_upgrade', 1)
        env3.session.reply.assert_not_awaited()
        self.assertEqual((env3.order, env3.receipts, env3.world.flushed),
                         ([], [], 0))
        self.assertFalse(env3.props.has_root(p8.ZIWEI_ROOT))


if __name__ == '__main__':
    unittest.main()
