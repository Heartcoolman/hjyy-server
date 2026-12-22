from copy import deepcopy
import unittest

from hjyy.services import equipment as gear
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError


class EquipmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_requirements_replacement_and_roll_integrity(self):
        state = dict(base=dict(school=1, level=1))
        gear.initialize(state, self.tw)
        for no in (101301, 101002):
            key = gear.grant(state, self.tw, no)
            before = deepcopy(state)
            with self.assertRaises(FieldError):
                gear.move(state, self.tw, key, remove=False)
            self.assertEqual(state, before)
        sword = gear.grant(state, self.tw, 101101)
        gear.move(state, self.tw, sword, remove=False)
        knife = gear.grant(state, self.tw, 101001)
        gear.move(state, self.tw, knife, remove=False)
        self.assertEqual(set(state[gear.WORN]), {knife})
        self.assertIn(sword, state[gear.BAG])
        self.assertNotIn('STR', gear.bonuses(state))
        gear.validate(state, self.tw)
        del state[gear.WORN][knife]['BASE_ATTR']['VQI']
        with self.assertRaises(FieldError):
            gear.validate(state, self.tw)

    def test_full_equipment_bag_rejects_removal(self):
        state = dict(base=dict(school=1, level=1))
        gear.initialize(state, self.tw)
        sword = gear.grant(state, self.tw, 101101)
        gear.move(state, self.tw, sword, remove=False)
        for _ in range(state[gear.BAG]['capacity']):
            gear.grant(state, self.tw, 101001)
        with self.assertRaises(FieldError):
            gear.move(state, self.tw, sword, remove=True)
        self.assertIn(sword, state[gear.WORN])
        gear.validate(state, self.tw)
