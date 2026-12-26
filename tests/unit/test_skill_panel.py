"""TW panel permutations, notice gates and character score invariants."""
from copy import deepcopy
import unittest

from hjyy.services import equipment, growth, skill_panel
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View


class SkillPanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def character(self, school, level):
        data = {'base': dict(school=school, level=level, exp=self.tw.level_start(level)),
                'attr': dict(HP=100, HP_MAX=100)}
        equipment.initialize(data, self.tw)
        growth.initialize(data, self.tw)
        return data

    def test_schools_and_levels_gate_actual_notification_keys(self):
        for school, level in ((1, 39), (1, 40), (3, 20)):
            data = self.character(school, level)
            for i, no in enumerate(data['skills']['slot']):
                row = self.tw.get('skill_panel', (school, i))
                self.assertEqual(skill_panel.can_acknowledge(self.tw, data, 100000 + no),
                                 0 < row['level'] <= level)
            for key in (False, 0, [], '35', 39, 12, 100320 if school == 1 else 100130):
                self.assertFalse(skill_panel.can_acknowledge(self.tw, data, key))
            self.assertTrue(skill_panel.can_acknowledge(self.tw, data, 35))
            data['tasks_finish_map'] = {15250: True}
            self.assertTrue(skill_panel.can_acknowledge(self.tw, data, 39))
            data['gameplay_opening'] = {'has_open': {39: True}}
            self.assertFalse(skill_panel.can_acknowledge(self.tw, data, 39))
            self.assertNotIn('gameplay_opening', CATALOG.project(data, View.OBSERVER))

    def test_only_unlocked_martial_skills_can_swap(self):
        data = self.character(1, 4)
        base, slots = data['base'], data['skills']['slot']
        for index, expected in ((0, 10100), (2, 0), (3, 10101), (5, 10100), (9, 10100)):
            next_slots = slots.copy()
            next_slots[1], next_slots[index] = slots[index], slots[1]
            self.assertEqual(skill_panel.slot_error(self.tw, base, slots, next_slots), expected)
        for invalid in ([], slots[:-1], slots[:-1] + [slots[1]], slots[:-1] + [{}], b''):
            self.assertEqual(skill_panel.slot_error(self.tw, base, slots, invalid), 10100)

    def test_saved_order_never_reassigns_skill_levels_or_score(self):
        data = self.character(1, 40)
        data['base']['gold'] = 300
        original = deepcopy(data)
        slots = data['skills']['slot']
        slots[1], slots[12] = slots[12], slots[1]
        for state in (data, original):
            self.assertEqual(growth.enhance(state, self.tw, 130), 0)
            growth.initialize(state, self.tw)
        self.assertEqual(data['skills'][130]['_level'], 2)
        self.assertEqual(data['skills'][132]['_level'], 1)
        self.assertEqual(data['attr'], original['attr'])
        self.assertEqual(data['base'], original['base'])
        slots[0], slots[1] = slots[1], slots[0]
        with self.assertRaises(FieldError):
            growth.initialize(data, self.tw)
