"""Stable TW character attributes and Xiuwei on detached character copies."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from hjyy.services import equipment, growth
from hjyy.services.tables import TableError
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, LIVE, FieldError
from hjyy.sync.schema import View


class GrowthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        growth.check_tables(cls.tw)

    def character(self, level=1, school=1, old_school=0):
        data = dict(base=dict(school=school, level=level, exp=self.tw.level_start(level)),
                    attr=dict(HP=100, HP_MAX=100))
        if old_school:
            data['base']['old_school'] = old_school
        equipment.initialize(data, self.tw)
        growth.initialize(data, self.tw)
        return data

    def test_school_levels_and_saved_skill_weights(self):
        # Two real previous schools select Guan Shan's two attack variants.
        seen = set()
        for school in self.tw.rows['school_attrs_summary']:
            for old in ((1, 3) if school in self.tw.rows['second_school_base_config'] else (0,)):
                state = self.character(school=school, old_school=old)
                base = state['base']
                for level in sorted(self.tw.rows['player_exp_level']):
                    if level > 1:
                        self.tw.grant_exp(base, self.tw.level_start(level) - base['exp'])
                    key, _ = growth.school_keys(self.tw, base)
                    seen.add(key)
                    if key == '1_200_0':
                        with self.assertRaises(TableError):
                            growth.recalculate(state, self.tw)
                        continue
                    growth.recalculate(state, self.tw)
                    score = state['attr']['XIUWEI']
                    saved = CATALOG.project(state, View.STORE)
                    self.assertEqual(saved['base']['max_xiuwei'], score, key)
                    self.assertEqual(saved['attr']['XIUWEI'], score, key)
                    if level == 39:
                        self.check_skill_weights(state, school)
        self.assertEqual(seen, set(self.tw.rows['avatar_attrs']))

    def check_skill_weights(self, state, school):
        for (sid, _), panel in self.tw.rows['skill_panel'].items():
            if sid != school or not panel.get('xiuwei_weight'):
                continue
            no = panel['default_skill']
            trial = deepcopy(state)
            _, gold, exp = growth._cost(self.tw, no, 1)
            trial['base']['gold'] = gold
            trial['skills'][no]['exp'] = exp
            self.assertEqual(growth.enhance(trial, self.tw, no), 0, no)
            growth.recalculate(trial, self.tw)
            saved = CATALOG.project(trial, View.STORE)
            saved['base']['school'] = school  # Public school comes from the login record.
            growth.initialize(saved, self.tw)
            expected = state['attr']['XIUWEI'] + panel['xiuwei_weight']
            self.assertEqual(saved['attr']['XIUWEI'], expected, no)
            self.assertEqual(saved['base']['max_xiuwei'], expected, no)

    def test_templates_and_public_vitals(self):
        for school in range(1, 11):
            with self.subTest(school=school):
                data = self.character(30, school)
                base, attr = data['base'], data['attr']
                self.assertEqual(base['max_xiuwei'], attr['XIUWEI'])
                self.assertEqual(attr['HP'], attr['HP_MAX'])
                self.assertEqual(attr['MP'], attr['MP_MAX'])
                self.assertEqual(attr['QINGGONG_VALUE'], self.tw.get('jump_resume', school)['QP_total'])
                peer = CATALOG.project(data, View.OBSERVER)
                self.assertEqual(peer['base'], dict(school=school, level=30))
                self.assertEqual(peer['attr'], {k: attr[k] for k in ('HP', 'HP_MAX', 'QINGGONG_VALUE')})
                self.assertNotIn('skills', peer)
                self.assertNotIn('attr', LIVE.project(data, View.OBSERVER))
                self.assertNotIn('QINGGONG_VALUE', LIVE.project(data, View.STORE)['attr'])
        self.assertEqual(growth.school_keys(self.tw, dict(school=10, level=5)), ('10_5_1', '10_0_1'))
        with self.assertRaises(TableError):
            self.character(200, 1)  # 1_200_0 has no HP_MAX in the reviewed TW export.

    def test_actual_sword_and_score_sources_survive_removal_as_a_peak(self):
        state = self.character()
        attr = state['attr']
        self.assertEqual((attr['HP'], attr['P_ATK_MIN'], attr['XIUWEI']), (357, 10.3, 2745))
        key = equipment.grant(state, self.tw, 101101)
        equipment.move(state, self.tw, key, remove=False)
        growth.recalculate(state, self.tw)
        score = attr['XIUWEI']
        self.assertGreater(score, 2745)
        self.assertGreater(attr['P_ATK_MIN'], 10.3)
        bonuses = equipment.bonuses(state, self.tw)
        with patch.object(equipment, 'bonuses', return_value=dict(bonuses, CF_SCORE=17)):
            growth.recalculate(state, self.tw)
            self.assertEqual(attr['XIUWEI'], score + 17)
        equipment.move(state, self.tw, key, remove=True)
        growth.initialize(state, self.tw)
        self.assertEqual((attr['P_ATK_MIN'], attr['XIUWEI']), (10.3, 2745))
        self.assertEqual(state['base']['max_xiuwei'], score + 17)

    def test_skill_preflight_and_each_cost_source(self):
        state = self.character(5)
        panel = state['skills']
        self.assertEqual(growth.enhance(state, self.tw, 130), growth.LACK_GOLD)
        state['base']['gold'] = 250
        before = deepcopy(state)
        for request, err in (([130, 119], growth.LEVEL_TOO_LOW), ([123], growth.LACK_EXP),
                             ([130, 130], growth.CANNOT_ENHANCE), ([130, 999], growth.CANNOT_ENHANCE),
                             ([False], growth.CANNOT_ENHANCE), ([{}], growth.CANNOT_ENHANCE),
                             ([102], growth.CANNOT_ENHANCE), ([], growth.CANNOT_ENHANCE)):
            self.assertEqual(growth.enhance(state, self.tw, request, quick=True), err)
            self.assertEqual(state, before)
        score = state['attr']['XIUWEI']
        self.assertEqual(growth.enhance(state, self.tw, [130], quick=True), 0)
        self.assertEqual(panel[130]['_level'], 5)
        self.assertEqual(state['base']['gold'], 250 - 20 - 40 - 60 - 82)
        self.assertEqual(growth.enhance(state, self.tw, 1201), 0)
        self.assertEqual(state['base']['gold'], 18)
        panel[123]['exp'] = 105
        self.assertEqual(growth.enhance(state, self.tw, 123), 0)
        self.assertEqual(panel[123]['exp'], 5)
        growth.initialize(state, self.tw)
        self.assertEqual(state['attr']['XIUWEI'], score + 4 + 2 + 20)
        panel[130]['_level'] = 10**6
        with self.assertRaises(FieldError):
            growth.initialize(state, self.tw)

    def test_quick_enhance_uses_actual_page_order_and_affordable_levels(self):
        # Hua Shan at level 4 submits both unlocked moves and the ultimate.
        ids = [130, 115, 123]
        for money, expected in ((19, (1, 1, 19)), (20, (1, 2, 0)), (80, (2, 3, 0)), (300, (4, 4, 60))):
            for request in (ids, ids[::-1]):
                state = self.character(4)
                state['base']['gold'] = money
                before = deepcopy(state)
                result = growth.enhance(state, self.tw, request, quick=True)
                if money == 19:
                    self.assertEqual(result, growth.LACK_GOLD)
                    self.assertEqual(state, before)
                else:
                    self.assertEqual(result, growth.OK)
                skills = state['skills']
                self.assertEqual((skills[130]['_level'], skills[115]['_level'], state['base']['gold']), expected)
                self.assertEqual(skills[123], before['skills'][123])

    def test_quick_uses_stored_ultimate_exp_even_when_other_skills_are_capped(self):
        state = self.character(4)
        score = state['attr']['XIUWEI']
        skills = state['skills']
        for no in (130, 115):
            skills[no]['_level'] = 4
        skills[123]['exp'] = 105
        self.assertEqual(growth.enhance(state, self.tw, [130, 115, 123], quick=True), growth.OK)
        self.assertEqual((skills[123]['_level'], skills[123]['exp']), (2, 5))
        growth.initialize(state, self.tw)
        self.assertEqual(state['attr']['XIUWEI'], score + 6 + 20)

    def test_manual_ultimate_item_uses_native_skill_and_only_selected_stack(self):
        items = NormalItems.load(self.tw)
        for school in self.tw.rows['school_attrs_summary']:
            state = self.character(school=school)
            items.grant(state, 324001, 10000)
            (first, _), (last, _) = sorted(item_entries(state[NORMAL_BAG]), key=lambda p: p[1]['index'])
            no = state['skills']['slot'][9]
            self.assertEqual(growth.use_ultimate_item(state, self.tw, last), growth.OK)
            self.assertNotIn(last, state[NORMAL_BAG])
            self.assertEqual(state[NORMAL_BAG][first]['wrap_count'], 9999)
            self.assertEqual(state['skills'][no]['exp'], 10)
            self.assertEqual(state['skills'][no]['_level'], 1)
            before = deepcopy(state)
            self.assertEqual(growth.enhance(state, self.tw, [no], quick=True), growth.LACK_EXP)
            self.assertEqual(state, before)

    def test_manual_ultimate_item_refuses_ambiguous_missing_and_maxed_targets(self):
        state = self.character()
        items = NormalItems.load(self.tw)
        items.grant(state, 324001, 2)
        items.grant(state, 315000, 1)
        key, other = [k for k, _ in item_entries(state[NORMAL_BAG])]

        def refused(instance):
            before = deepcopy(state)
            self.assertEqual(growth.use_ultimate_item(state, self.tw, instance), growth.CANNOT_ENHANCE)
            self.assertEqual(state, before)

        for invalid in (None, [], 'capacity', 'count', '0' * 24, other):
            refused(invalid)
        state[BAG] = {key: {}}
        refused(key)
        del state[BAG]
        state['skills']['slot'][9] = 217
        refused(key)
        state['skills']['slot'][9] = 123
        state['skills'][123]['_level'] = 20
        refused(key)
        state['skills'][123].update(_level=19, exp=9450)
        self.assertEqual(growth.use_ultimate_item(state, self.tw, key), growth.OK)
        self.assertEqual(state['skills'][123]['exp'], 9460)
        refused(key)
        self.assertEqual(growth.enhance(state, self.tw, [123], quick=True), growth.OK)
        self.assertEqual(state['skills'][123]['_level'], 20)
        self.assertEqual(state[NORMAL_BAG][key]['wrap_count'], 1)
        refused(key)

    def test_recalculation_never_revives_or_overfills_resources(self):
        state = self.character(50)
        state['attr'].update(HP=0, MP=10)
        self.tw.grant_exp(state['base'], self.tw.level_start(55) - state['base']['exp'])
        growth.initialize(state, self.tw)
        self.assertEqual((state['attr']['HP'], state['attr']['MP']), (0, 10))
        state['attr'].update(HP=state['attr']['HP_MAX'], MP=state['attr']['MP_MAX'])
        state['base'].update(level=1, exp=0)
        growth.recalculate(state, self.tw)
        self.assertEqual((state['attr']['HP'], state['attr']['MP']), (357, 5000))
        state['base']['exp'] = 100
        with self.assertRaises(TableError):
            growth.recalculate(state, self.tw)
