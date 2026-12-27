"""TW 63.1.1.79 formula_player with isolated server-only draft coefficients."""
from collections import ChainMap
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import battle_math, draft_policy, formula
from hjyy.services.monsters import MonsterPoint
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData


DRAFT = SimpleNamespace(draft_kill_rewards=True)
PURE = SimpleNamespace(draft_kill_rewards=False)


class ElementalDamage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.avatar = cls.tw.get('avatar_attrs', '1_120_0')
        cls.victim = MonsterPoint.load(cls.tw, 5, 10032, True).attrs
        cls.refine = cls.tw.get('refine_data', 3120)

    def hit(self, attacker, config, *, tw=None, victim=None, skill=101, level=1):
        tw = tw or self.tw
        return battle_math.calculate(
            tw, 'player', attacker, victim or self.victim, tw.get('skill', f'{skill}_1'),
            tw.get('skill_dmg', f'{skill}_{level}'), tw.get('hit_points', f'{skill}_1_{skill}01'),
            config=config, random_float=lambda: .5)

    def test_school_origins_and_formal_transfers(self):
        self.assertNotIn('school_c_pro_atk', self.tw.rows)
        for school, primary in enumerate('CBEDAEADC', 1):
            with self.subTest(school=school):
                expected = {'AA.C_PRO_ATK_' + k: 1.0 if k == primary else .5 for k in 'ABCDE'}
                self.assertEqual(self.tw.get('school_attrs_summary', school)['pro_atk_type'],
                                 'PRO_ATK_' + primary)
                for attrs in (dict(school=school), dict(m_school=10, old_school=school)):
                    self.assertEqual(battle_math.elements(self.tw, attrs, {}, config=DRAFT), expected)

    def test_missing_or_invalid_origin_never_selects_a_default(self):
        for attrs in (dict(m_school=10), dict(m_school=10, old_school=10),
                      dict(m_school=10, old_school=True), dict(school=0), {}):
            self.assertIsNone(battle_math.elements(self.tw, attrs, {}, config=DRAFT))
        for value in ('-1', 'PRO_ATK_F', 'C', None):
            tw = TwData({'school_attrs_summary': {1: dict(pro_atk_type=value)}})
            self.assertIsNone(battle_math.elements(tw, self.avatar, {}, config=DRAFT))

    def test_real_table_wins_and_never_falls_back_on_a_broken_row(self):
        attacker = dict(self.avatar, PRO_ATK_C=self.refine['item_max_11'])
        baseline = self.hit(attacker, PURE)
        # A zero coefficient distinguishes this isolated future-table fixture
        # from both draft weights. Never write to the shared export.
        with patch.object(draft_policy, 'load', side_effect=AssertionError('policy consulted')):
            for config in (None, PURE, DRAFT):
                tw = TwData(ChainMap({'school_c_pro_atk': {1: {'C_PRO_ATK_C': 0}}}, self.tw.rows))
                self.assertEqual(battle_math.elements(tw, attacker, {}, config=config),
                                 {'AA.C_PRO_ATK_C': 0})
                self.assertEqual(self.hit(attacker, config, tw=tw), baseline)
                for rows in ({}, {1: {}}):
                    tw = TwData(ChainMap({'school_c_pro_atk': rows}, self.tw.rows))
                    with self.assertRaises(TableError) as caught:
                        self.hit(attacker, config, tw=tw)
                    self.assertEqual(caught.exception.table, 'school_c_pro_atk')

    def test_pure_default_and_disabled_modes_omit_only_the_element(self):
        attacker = dict(self.avatar, PRO_ATK_C=self.refine['item_max_11'])
        with patch.object(draft_policy, 'load', side_effect=AssertionError('policy consulted')):
            baseline = self.hit(self.avatar, PURE)
            for config in (None, PURE, SimpleNamespace(), SimpleNamespace(draft_kill_rewards=1)):
                self.assertIsNone(battle_math.elements(self.tw, attacker, {}, config=config))
                self.assertEqual(self.hit(attacker, config), baseline)
        self.assertEqual(self.hit(self.avatar, DRAFT), baseline)
        doc = json.loads(draft_policy.PATH.read_bytes())
        doc['elemental_damage']['enabled'] = False
        with patch.object(draft_policy, 'load', return_value=draft_policy.parse(doc)):
            self.assertIsNone(battle_math.elements(self.tw, attacker, {}, config=DRAFT))
            self.assertEqual(self.hit(attacker, DRAFT), baseline)

    def test_equal_attack_primary_secondary_and_pure(self):
        amount = self.refine['item_max_11']
        primary = dict(self.avatar, PRO_ATK_C=amount)
        secondary = dict(self.avatar, PRO_ATK_A=amount)
        self.assertEqual(self.hit(primary, PURE), self.hit(secondary, PURE))
        self.assertGreater(self.hit(primary, DRAFT).amount, self.hit(secondary, DRAFT).amount)
        self.assertGreater(self.hit(secondary, DRAFT).amount, self.hit(secondary, PURE).amount)

    def test_archived_nodes_feed_final_damage_with_penetration_modifiers_and_skill(self):
        # refine_data[3120] lines 9–13, 16 and 23. Buff rows supply the
        # attacker and defender adjustments for the C term (node 3263).
        attrs = dict(self.avatar)
        for i in range(9, 14):
            name = self.tw.get('attr_name_consts', self.refine[f'item_prop_{i}'])['prop_name_en']
            attrs[name] = self.refine[f'item_max_{i}']
        up = self.tw.get('buffs', '11141_1')['PRO_ATK_C_DMG_UP']
        reduction = self.tw.get('buffs', '11241_1')['PRO_ATK_C_DMG_RE']
        attrs.update(PRO_PEN_C=self.refine['item_min_23'], PRO_ATK_C_DMG_UP=up,
                     DIR_HP_DMG=self.tw.get('buffs', '10007_1')['DIR_HP_DMG'])
        victim = dict(self.victim, PRO_DEF_C=self.refine['item_max_16'], PRO_ATK_C_DMG_RE=reduction)
        growth = self.tw.get('skill_dmg', '104_120')
        with patch.object(battle_math, 'evaluate', wraps=formula.evaluate) as evaluate:
            hit = self.hit(attrs, DRAFT, victim=victim, skill=104, level=120)
        # Inspect the actual inputs to DAMAGE_FINAL and evaluate the archived
        # intermediate targets with the same deterministic roll.
        leaves = evaluate.call_args.args[3]
        self.assertNotIn('ADD_DAMAGE_BASE', leaves)
        terms = ['PRO_DMG_' + k for k in 'ABCDE']
        targets = terms + ['PEN_RATE_C', 'SKILL_PRO_DMG_ratio', 'PRO_DMG', 'DIR_DMG',
                           'SKILL_EXTRA_DMG', 'ADD_DAMAGE_BASE', 'DAMAGE_FINAL']
        out = formula.evaluate(self.tw, 'player', targets, leaves, random_float=lambda: .5)
        self.assertTrue(all(out[k] > 0 for k in terms))
        self.assertAlmostEqual(out['PEN_RATE_C'], (attrs['PRO_PEN_C'] - victim['PRO_DEF_C']) / 100)
        ratio = (growth['SKILL_POWER'] + growth['SKILL_POWER_PRO'] - 1.8) / 10
        self.assertAlmostEqual(out['SKILL_PRO_DMG_ratio'], ratio)
        raw = attrs['PRO_ATK_C'] * (1 + ratio) + growth['SKILL_ADD_ATK_C']
        self.assertAlmostEqual(out['PRO_DMG_C'], raw * (1 + out['PEN_RATE_C']) * (1 + up - reduction))
        self.assertAlmostEqual(out['PRO_DMG'], sum(out[k] for k in terms))
        self.assertEqual(out['DIR_DMG'], attrs['DIR_HP_DMG'])
        self.assertAlmostEqual(out['ADD_DAMAGE_BASE'],
                               out['PRO_DMG'] + out['DIR_DMG'] + out['SKILL_EXTRA_DMG'])
        self.assertEqual(hit.amount, out['DAMAGE_FINAL'])
        with patch.object(battle_math, 'evaluate', wraps=formula.evaluate) as evaluate:
            pure = self.hit(attrs, PURE, victim=victim, skill=104, level=120)
        self.assertEqual(evaluate.call_args.args[3]['ADD_DAMAGE_BASE'], out['DIR_DMG'] + out['SKILL_EXTRA_DMG'])
        self.assertGreater(hit.amount, pure.amount)
        self.assertGreater(self.hit(self.avatar, DRAFT, skill=104, level=120).amount,
                           self.hit(self.avatar, PURE, skill=104, level=120).amount)

    def test_invalid_policy_rejected_even_if_disabled(self):
        doc = json.loads(draft_policy.PATH.read_bytes())
        section = doc['elemental_damage']
        section['enabled'] = False
        for key in ('primary_coefficient', 'secondary_coefficient'):
            for value in (-1, False, True, 10.01, float('nan'), float('inf'), -float('inf'), '1', None):
                with self.subTest(key=key, value=value), self.assertRaises(TableError):
                    draft_policy.parse(dict(doc, elemental_damage=dict(section, **{key: value})))
        for key, value in (('policy', 'TW'), ('enabled', 1), ('note', None), ('extra', 0)):
            with self.subTest(key=key), self.assertRaises(TableError):
                draft_policy.parse(dict(doc, elemental_damage=dict(section, **{key: value})))
        section.update(enabled=True, primary_coefficient=0, secondary_coefficient=10.0)
        with patch.object(draft_policy, 'load', return_value=draft_policy.parse(doc)):
            values = battle_math.elements(self.tw, self.avatar, {}, config=DRAFT)
            self.assertEqual((values['AA.C_PRO_ATK_C'], values['AA.C_PRO_ATK_A']), (0, 10))

    def test_invalid_read_is_not_cached_or_replaced_with_defaults(self):
        raw = draft_policy.PATH.read_bytes()
        invalid = json.loads(raw)
        invalid['elemental_damage']['primary_coefficient'] = float('nan')
        draft_policy.load.cache_clear()
        self.addCleanup(draft_policy.load.cache_clear)
        with patch.object(draft_policy, 'PATH') as path:
            path.read_bytes.side_effect = [json.dumps(invalid).encode(), raw]
            with self.assertRaises(TableError):
                battle_math.elements(self.tw, self.avatar, {}, config=DRAFT)
            self.assertEqual(draft_policy.load()['elemental_damage']['primary_coefficient'], 1.0)
