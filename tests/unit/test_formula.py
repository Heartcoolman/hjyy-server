"""Check the locked graphs against independent arithmetic on TW table rows."""
import math
import unittest
from unittest.mock import patch

from hjyy.services import formula
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData


class FormulaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_graph_counts_and_references(self):
        for kind, (targets, leaves, nodes) in formula.COUNTS.items():
            graph = formula.graphs()[kind]
            self.assertEqual(len(graph['targets']), targets)
            self.assertEqual(len(graph['nodes']), nodes)
            self.assertEqual(sum(n[0] == 'NameExpr' and n[2] == -1 for n in graph['nodes']), leaves)
            with self.assertRaises(TypeError):
                graph['targets']['HP_MAX'] = 0

    def test_real_player_calculation_splits_steady_and_transient(self):
        school = self.tw.get('school_attrs', 1)
        avatar = self.tw.get('avatar_attrs', '1_1_0')
        sword = self.tw.get('equips', 101101)
        inputs = dict(school=1, school_level=avatar['sid'], REBIRTH_STR=0, REBIRTH_P_ATK_MIN=0,
                      EQUIP_STR=sword['STR_MIN'], EQUIP_P_ATK_MIN=sword['P_ATK_MIN_MIN'])
        targets = ('P_ATK_MIN', 'STEADY_P_ATK_MIN')
        values = formula.evaluate(self.tw, 'player', targets, inputs)
        base = avatar['P_ATK_MIN'] + sword['P_ATK_MIN_MIN']
        expected = base + (avatar['STR'] + sword['STR_MIN']) * school['STR_PATK_MIN_X']
        self.assertEqual(values, dict.fromkeys(targets, expected))
        values = formula.evaluate(self.tw, 'player', targets, dict(inputs, BUFF_P_ATK_MIN=1))
        self.assertEqual(values, dict(P_ATK_MIN=expected + 1, STEADY_P_ATK_MIN=expected))

    def test_monster_joins_three_tables_and_spawn_multiplier(self):
        monster = self.tw.get('monsters', 3061)
        proto = self.tw.get('proto_monsters', monster['prototype_id'])
        row = self.tw.get('monster_attrs', monster['level'])
        hp = formula.evaluate(self.tw, 'monster', ['HP_MAX'], {
            'monster_id': 3061, 'sys_d_name': 'monsters', 'monster_level': monster['level'],
            'prototype_id': monster['prototype_id'], 'MO_X4_HP_MAX': 1,
        })
        self.assertEqual(hp['HP_MAX'], row['HP_MAX'] * proto['HP_MAX'] * monster['HP_MAX'])

    def test_xiuwei_rounds_once_after_all_sources(self):
        panel = self.tw.get('skill_panel', (1, 1))
        inputs = dict(ALIVE_ABILITY=17.8, OUTPUT_ABILITY=15.8, skill_1_lv=panel['level'],
                      skill_1_wt=panel['xiuwei_weight'], EQUIP_CF_SCORE=1)
        data = formula.evaluate(self.tw, 'player', ['XIUWEI', 'SKILL_ADD_XIUWEI'], inputs)
        self.assertEqual(data['SKILL_ADD_XIUWEI'], panel['level'] * panel['xiuwei_weight'])
        self.assertEqual(data['XIUWEI'], math.floor(2600 + 17.8 + 15.8 + 1 + data['SKILL_ADD_XIUWEI']))

    def test_shared_random_node_and_unknown_config(self):
        with patch('random.random', return_value=0.5) as roll:
            values = formula.evaluate(self.tw, 'player', ['OUT_IS_CRI', 'IS_HEAL_CRI'],
                                      dict(CRI_RATE=100, HEAL_CRI_RATE=0))
            self.assertEqual(values, dict(OUT_IS_CRI=True, IS_HEAL_CRI=False))
            roll.assert_called_once()
        with self.assertRaises(TableError):
            formula.evaluate(self.tw, 'player', ['P_ATK_MIN'], {})
        with self.assertRaises(TableError):
            formula.evaluate(self.tw, 'player', ['OUT_IS_CRI'], {'CRI_RATE': 1},
                             random_float=lambda: math.nan)
