"""Check the read-only 63.1.1.79 export without reproducing its rows as fixtures."""
from collections import Counter
import json
import unittest

from hjyy.services.gameplay_catalog import GameplayCatalog
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData


class GameplayCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = GameplayCatalog(cls.tw)

    def test_experience_thresholds_and_multilevel_award(self):
        levels = self.tw.rows['player_exp_level']
        for level, row in levels.items():
            self.assertEqual(self.tw.level_for_exp(self.tw.level_start(level)), level)
            self.assertEqual(self.tw.level_for_exp(row['total_need_exp'] - 1), level)
        base = dict(level=1, exp=self.tw.level_start(1))
        amount = self.tw.get('tasks', 2490)['exp']
        self.tw.grant_exp(base, amount)
        self.assertGreater(base['level'], 2)
        self.assertEqual(base['exp'], amount)
        before = base.copy()
        for invalid in (False, -1, levels[max(levels)]['total_need_exp']):
            with self.assertRaises(TableError):
                self.tw.grant_exp(base, invalid)
            self.assertEqual(base, before)

    def test_slot_zero_and_panel_level(self):
        zero = self.catalog.panel(1, 0)
        self.assertEqual(zero['key'], [1, 0])
        self.assertEqual(zero['default_skill'], 101)
        slot = self.catalog.panel(1, 1)
        self.assertEqual(slot['avatar_skill_base']['id'], slot['default_skill'])
        self.assertEqual((slot['level'], slot['skill_sid']), (2, '130_1'))
        with self.assertRaises(TableError):
            self.catalog.skill(slot['default_skill'], slot['level'])

    def test_no_implicit_key_conversion(self):
        with self.assertRaises(TableError):
            self.catalog.panel(1, False)
        with self.assertRaises(TableError):
            self.catalog.skill(101, True)
        with self.assertRaises(TableError):
            self.catalog.goods('1')

    def test_separate_cooldowns_combo_and_single_effect(self):
        result = self.catalog.skill(101, 1)
        self.assertEqual(result['skill']['cd'], 0.5)
        self.assertEqual(result['skill']['common_cd'], 0.27)
        self.assertEqual(result['skill_all']['common_cd'], 0.27)
        self.assertEqual(result['avatar_skill_base']['common_cd'], 0)
        self.assertEqual(result['operation_config']['skill_common_cd_time'], 0)
        self.assertIn('common_cd_differs', result['gaps'])
        self.assertEqual(result['combo_sid'], '102_1')
        effect, = result['effects']
        self.assertEqual((effect['field'], effect['No']), ('with_buff', 1041))
        self.assertEqual((effect['candidate_count'], effect['row']['sid']), (1, '1041_1'))

    def test_exact_skill_key_does_not_supply_missing_level(self):
        result = self.catalog.skill(100001, 1)
        self.assertNotIn('level', result['skill'])
        self.assertIsNone(result['avatar_skill_base'])
        self.assertEqual(result['gaps'], ['missing_avatar_skill_base', 'missing_skill_level'])

    def test_ambiguous_and_unresolved_effects(self):
        for skill, number, count, gap in ((131, 1020, 200, 'multiple_buff_levels'),
                                           (217, 2008, 0, 'missing_buff'),
                                           (60100, 0, 0, 'missing_buff')):
            result = self.catalog.skill(skill, 1)
            effect, = [e for e in result['effects'] if e['No'] == number]
            self.assertEqual(effect['candidate_count'], count)
            self.assertIsNone(effect['row'])
            self.assertIn(gap, result['gaps'])

    def test_scalar_and_list_references_keep_their_own_fields(self):
        single = self.catalog.skill(310, 1)['effects']
        link, = [e for e in single if e['field'] == 'forbid_buff_no']
        self.assertEqual(link['row']['No'], 30541)
        lists = self.catalog.skill(1001012, 1)['effects']
        self.assertEqual([(e['field'], e['row']['No']) for e in lists
                          if e['field'].startswith('forbid_')],
                         [('forbid_self_buff_list', 540016), ('forbid_buff_list', 540018),
                          ('forbid_buff_list', 540016)])
        pair = self.catalog.skill(60377, 1)
        self.assertIn('grey_buff_charge_level', pair['unresolved_effect_fields'])
        self.assertNotIn('grey_buff_charge_level', [e['field'] for e in pair['effects']])

    def test_item_families_and_missing_template(self):
        for key, table, identity in ((1, 'equips', 'id'), (11, 'task_stuffs', 'no'),
                                     (81, 'stuff_items', 'no')):
            result = self.catalog.goods(key)
            item = result['item']
            self.assertEqual(item['table'], table)
            self.assertEqual(item[identity], result['goods']['prop_equip_no'])
            self.assertEqual(item['type'], self.tw.get(table, item[identity])['type'])
        first = self.catalog.goods(1)
        self.assertEqual((first['item']['id'], first['goods']['price']), (101001, 1000))
        self.assertEqual(first['token']['token_id'], 3)
        missing = self.catalog.goods(3)
        self.assertIsNone(missing['item'])
        self.assertIn('missing_item', missing['gaps'])

    def test_currency_zero_and_non_token_reference(self):
        valid = self.catalog.goods(3047)
        self.assertEqual(valid['token']['token_id'], 0)
        self.assertEqual(valid['token']['token_name'],
                         self.tw.get('wealth_token_definition', 0)['token_name'])
        missing = self.catalog.goods(347)
        self.assertIn(missing['goods']['currency_type'], self.tw.rows['stuff_items'])
        self.assertIsNone(missing['token'])
        self.assertIn('missing_token', missing['gaps'])

    def test_second_price_does_not_fill_missing_first_price(self):
        result = self.catalog.goods(2595)
        self.assertIsNone(result['token'])
        self.assertNotIn('price', result['goods'])
        self.assertIn('missing_primary_price', result['gaps'])
        self.assertIn('missing_primary_currency', result['gaps'])
        self.assertEqual((result['token2']['token_id'], result['goods']['price2']), (36, 20000))

    def test_result_arrays_are_detached_from_export(self):
        extra = self.catalog.goods(2463)['goods']['need_token_type_num']
        self.assertEqual(extra, [1035, 288])
        extra.clear()
        self.assertEqual(self.catalog.goods(2463)['goods']['need_token_type_num'], [1035, 288])

    def test_all_three_tables_round_trip_and_report_known_gaps(self):
        def scan(table, lookup):
            gaps = Counter()
            for key in self.tw.rows[table]:
                result = lookup(key)
                self.assertEqual(result['status'], 'server-only draft')
                self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
                gaps.update(result['gaps'])
            return len(self.tw.rows[table]), gaps

        self.assertEqual(scan('skill_panel', lambda k: self.catalog.panel(*k)), (151, {}))
        self.assertEqual(scan('skill', lambda k: self.catalog.skill(*map(int, k.split('_')))),
                         (2790, dict(missing_avatar_skill_base=2138, missing_skill_level=1691,
                                     common_cd_differs=537, multiple_buff_levels=21,
                                     uninterpreted_effect_fields=10, missing_buff=5)))
        self.assertEqual(scan('npcshop_items', self.catalog.goods),
                         (8398, dict(missing_item=4616, missing_token=4198,
                                     missing_primary_currency=18, missing_primary_price=18)))
