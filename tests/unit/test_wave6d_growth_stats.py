"""TW 63.1.1.79, server-only draft. All characters are temporary test inputs."""
import json
from random import Random
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import battle_hits, battle_math, draft_policy, equipment, growth
from hjyy.services import p8_renwuzhi as cards, p8_ziwei as ziwei, p9_equip_deep as deep
from hjyy.services.attribute_panel import ATTR_REQUEST, AttributePanel
from hjyy.services.tables import TableError
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View

DRAFT = SimpleNamespace(draft_kill_rewards=True)
PURE = SimpleNamespace(draft_kill_rewards=False)
NOW = 1798234500


def character(tw, *, level=129, school=4):
    state = dict(base=dict(school=school, level=level, exp=tw.level_start(level)),
                 attr=dict(HP=100, HP_MAX=100))
    NormalItems.load(tw).initialize(state)
    equipment.initialize(state, tw)
    growth.initialize(state, tw)
    return state


def suit(tw, state):
    # 4310 has six Lv120 pieces. Fix the rolls at each template's upper limit.
    worn = state[equipment.WORN]
    for no in range(103420, 109420, 1000):
        row = tw.get('equips', no)
        item = equipment._entry(row, {k: row.get(k + '_MAX') for k in equipment.ATTRS})
        item['stage'] = row['upstep_num']
        worn[new_id().hex()] = item
    equipment.validate(state, tw)
    return worn


class GrowthStats(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.state = character(self.tw)

    def test_policy_closed_and_strict_booleans(self):
        state, tw = self.state, self.tw
        baseline = growth.formula_inputs(state, tw)
        cards.obtain_cards(state, tw, {10011: 1}, Random(1), [])
        self.assertNotEqual(growth.formula_inputs(state, tw, config=DRAFT), baseline)
        with patch.object(draft_policy, 'load', side_effect=AssertionError('consulted draft in pure mode')):
            for config in (None, PURE, SimpleNamespace(), SimpleNamespace(draft_kill_rewards=1)):
                self.assertEqual(growth.formula_inputs(state, tw, config=config), baseline)
        name = 'growth_panel_aggregation'
        doc = json.loads(draft_policy.PATH.read_bytes())
        rule = doc[name]
        for change in ({'policy': None}, {'enabled': 1}, {'note': None}, {'score': 1}):
            with self.assertRaises(TableError):
                draft_policy.parse({**doc, name: {**rule, **change}})
        rule['enabled'] = False
        with patch.object(draft_policy, 'load', return_value=draft_policy.parse(doc)):
            self.assertEqual(growth.formula_inputs(state, tw, config=DRAFT), baseline)

    def test_each_borrowed_slot_is_a_single_steady_addend(self):
        graph = growth.graphs()['player']
        nodes = graph['nodes']
        for i, node in enumerate(nodes):
            if node[0] != 'NameExpr' or not node[1].startswith('HOME_'):
                continue
            target = graph['targets']['STEADY_' + node[1][5:]]
            self.assertEqual([j for j, row in enumerate(nodes)
                              if row[0] == 'BinopListExpr' and i in row[1::2]], [target])
            expr = nodes[target]
            self.assertEqual(expr[1::2].count(i), 1)
            self.assertTrue(expr[1] == i or expr[expr.index(i) - 1] == '+')

    def test_zero_plan_repairs_only_valid_nonempty_plans_in_pure_too(self):
        state, tw = self.state, self.tw
        cards.obtain_cards(state, tw, {10011: 1, 10012: 1}, Random(1), [])
        root = state[cards.CARDS_ROOT]
        a, b = [cid for cid, _ in cards._iter_cards(root)]
        root.update(current_plan=0, equip_plans={1: {a: 1, b: 1}, 2: {a: 2}, 3: {b: 1}})
        growth.initialize(state, tw, config=PURE)
        self.assertEqual(root['current_plan'], 2)
        self.assertNotIn('last_switch_ts', root['equip_plans'])
        self.assertEqual(cards.card_plan_save(state, tw, 2, {}, 0), 0)
        growth.initialize(state, tw, config=DRAFT)
        self.assertEqual(state[cards.CARDS_ROOT]['current_plan'], 2)
        self.assertNotIn('renwuzhi_wear', growth.source_totals(state, tw))
        self.assertEqual(cards.card_plan_switch(state, tw, 3, NOW), 0)
        self.assertEqual(cards.card_plan_switch(state, tw, 3, NOW), cards.ERR_PLAN_INDEX_NOT_CHANGE)
        self.assertEqual(cards.card_plan_switch(state, tw, 2, NOW), cards.ERR_PLAN_WITHIN_SWITCH_CD)

    def test_confirmed_refine_only_and_current_wear_multiplier(self):
        # Separate high-level fixture for rule 137. Do not lower its level gate.
        tw = self.tw
        state = character(tw, level=tw.get('gameplay_opening_rule', 137)['level'])
        items = NormalItems.load(tw)
        cards.obtain_cards(state, tw, {170014: 1}, Random(1), [])
        cid, = state[cards.CARDS_ROOT]
        state[cards.CARDS_ROOT][cid]['rank'] = 5
        self.assertEqual(cards.card_plan_save(state, tw, 1, {cid: 1}, 0), 0)
        state['base']['gold'] = 200000
        items.grant(state, 3154204, 1)
        before = growth.panel_bonuses(state, tw, config=DRAFT)
        self.assertEqual(cards.card_refine(state, tw, items, cid, '3', 3154204, Random(1234)), 0)
        self.assertEqual(growth.panel_bonuses(state, tw, config=DRAFT), before)
        self.assertEqual(cards.card_refine_confirm(state, tw, cid, '3'), 0)
        (key, amount), = state[cards.CARDS_ROOT][cid]['refine_info']['3']['attr'].items()
        after = growth.panel_bonuses(state, tw, config=DRAFT)
        self.assertEqual(after[key] - before.get(key, 0),
                         amount * (1 + tw.get('renwuzhi_refine_misc', 1)['ji_wear_power']))

    def test_ziwei_passive_uses_lowest_board_and_does_not_stack(self):
        state, tw = self.state, self.tw
        for limit, bonus, score in ((20, .02, 50), (40, .04, 100), (60, .06, 150)):
            levels = {f'{i}_3_{limit // 20 - 1}': {'level': limit} for i in ziwei.DIRECTIONS}
            state[ziwei.ROOT] = dict(level=levels, stage=limit // 20 - 1)
            growth.recalculate(state, tw, config=DRAFT)
            self.assertEqual(state['attr']['RATE_UP_FINAL'], bonus)
            self.assertEqual(growth.formula_inputs(state, tw, config=DRAFT)['PASSIVE_SKILL_SCORE'], score)
            self.assertNotIn('PASSIVE_SKILL_SCORE', growth.formula_inputs(state, tw, config=PURE))
            next(iter(levels.values()))['level'] -= 1
            self.assertLess(growth.formula_inputs(state, tw, config=DRAFT).get('PASSIVE_SKILL_SCORE', 0), score)

    def test_secondary_school_uses_original_attack_and_element(self):
        tw = self.tw
        data = {'base': {'school': 10, 'level': 129},
                'memory_wuxue': {'slots': dict.fromkeys(range(1, 5), 1)}}
        slot = tw.get('memory_wuxue_hole', '10_3_1')
        element = tw.get('memory_wuxue_hole', '10_4_1')
        for old, atk, pro in ((4, 'M_ATK_MAX', 'PRO_ATK_D'), (1, 'P_ATK_MAX', 'PRO_ATK_C')):
            data['base']['old_school'] = old
            bonus = growth.panel_bonuses(data, tw, config=DRAFT)
            self.assertEqual(bonus[atk], slot['MAIN_ATK_MAX'])
            self.assertEqual(bonus[pro], element['PRO_ATK_MAIN'])
            self.assertNotIn('MAIN_ATK_MAX', bonus)
            self.assertNotIn('PRO_ATK_MAIN', bonus)

    def test_4310_real_pve_and_pvp_hits_and_stage_thresholds(self):
        state, tw = self.state, self.tw
        foe = dict(state['attr'], level=129, m_school=4)
        worn = suit(tw, state)
        growth.recalculate(state, tw, config=PURE)
        self.assertEqual(equipment.suit_passives(worn, tw, 4),
                         {'M_DMG_RATE_UP': .24, 'PVP_DMG_RATE_UP': .18})
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        actor = SimpleNamespace(properties=props, body=SimpleNamespace(level=129, school=4))
        regular = battle_math.player_attrs(actor)
        pve = battle_hits._combat_attrs(actor, tw)
        pvp = battle_hits._combat_attrs(actor, tw, pvp=True)
        self.assertNotIn('PVP_DMG_RATE_UP', pve)
        self.assertNotIn('M_DMG_RATE_UP', regular)
        monster = battle_math.monster_attrs(tw, tw.get('monsters', 10114))

        def damage(attrs, duel):
            return battle_math.calculate(tw, 'player', attrs, foe if duel else monster,
                                         tw.get('skill', '401_1'), tw.get('skill_dmg', '401_1'),
                                         tw.get('hit_points', '401_1_40101'), pvp=duel, config=PURE,
                                         random_float=lambda: .5).amount

        self.assertEqual([damage(a, False) for a in (regular, pve)], [1145, 1419])
        self.assertEqual([damage(a, True) for a in (regular, pve, pvp)], [422, 523, 616])
        # 47 stages keep the two previous tiers. Broken items lose both gates.
        item = next(iter(worn.values()))
        item['stage'] = 2
        self.assertEqual(equipment.suit_passives(worn, tw, 4)['M_DMG_RATE_UP'],
                         tw.get('buffs', '16406_4')['M_DMG_RATE_UP'])
        item['durability'] = 0
        self.assertNotIn('M_DMG_RATE_UP', equipment.suit_passives(worn, tw, 4))
        for item in list(worn.values())[1:3]:
            item['durability'] = 0
        self.assertEqual(equipment.suit_passives(worn, tw, 4), {})

    def test_six_jades_use_stats_once_never_preview_or_link_score(self):
        state, tw = self.state, self.tw
        worn = suit(tw, state)
        for config in (PURE, DRAFT):
            growth.recalculate(state, tw, config=config)
            before = state['attr'].copy()
            for index, item in enumerate(worn.values()):
                item['mingzhui_slot'] = deep._jade_no(tw, 8, index % 2)
            equipment.validate(state, tw)
            preview = deep.mingzhui_effects(state, tw)
            self.assertEqual((preview['xiuwei'], preview['skills']), (1692, {316001: 12}))
            growth.recalculate(state, tw, config=config)
            self.assertAlmostEqual(state['attr']['M_ATK_MAX'] - before['M_ATK_MAX'], 272)
            self.assertEqual(state['attr']['XIUWEI'] - before['XIUWEI'], 831)
            self.assertNotIn('EQUIP_OWN_SKILL_SCORE', growth.formula_inputs(state, tw, config=config))
            for item in worn.values():
                item['mingzhui_slot'] = 0
            growth.recalculate(state, tw, config=config)
            self.assertEqual(state['attr'], before)

    def test_detail_subscription_refreshes_after_collection(self):
        state, tw = self.state, self.tw
        state['attr']['DMG_DC_FIRST'] = 1
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        owner = props.join('owner', 1, 1)
        props.sent(props.prepare(owner))
        panel = AttributePanel(config=DRAFT)
        keys = [b'M_ATK_MAX', b'STEADY_M_ATK_MAX', b'STEADY_DMG_DC', b'XIUWEI']
        _, old = panel.query(props, tw, ATTR_REQUEST, keys)
        with props.edit() as change:
            cards.obtain_cards(change, tw, {950021: 1, 110021: 1, 210022: 1}, Random(1), [])
            growth.recalculate(change, tw, config=DRAFT)
        messages = list(panel.updates(props, tw, props.prepare(owner)))
        self.assertEqual([k for k, _ in messages], ['rpc_get_attr_back', 'rpc_xiuwei_increase'])
        updated = messages[0][1]
        self.assertEqual(updated['M_ATK_MAX'], updated['STEADY_M_ATK_MAX'])
        self.assertGreater(updated['XIUWEI'], old['XIUWEI'])
        raw = growth.source_totals(props.snapshot(View.STORE), tw)['renwuzhi']
        self.assertEqual(updated['STEADY_DMG_DC'], raw['DMG_DC'])
