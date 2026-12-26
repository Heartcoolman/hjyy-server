"""TW selection, canonical wire values and checkpoint validation."""
from struct import pack, unpack
import unittest

from hjyy.entities.avatar_members.registry import INDIRECT_CALLS, Registry
from hjyy.services import item_settings as settings
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, FieldError, LIVE
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions


class ItemSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_reviewed_call_and_owner_property_declarations(self):
        verify_permissions(CATALOG)
        self.assertNotIn(settings.DATA, LIVE.children)
        fields = CATALOG.children[settings.DATA].children
        item_fields = {key for group in settings.FIELDS.values() for key in group}
        self.assertEqual(len(item_fields), 24)
        self.assertEqual(set(fields), item_fields | {'saved_run_mode', 'friend_invite_only'})
        source = 'hexm/common/property_define/avatar/player_setting.py'
        props = property_schema()['modules'][source]['classes'][0]['properties']
        expected = {p['name']: p for p in props}
        for key, rule in fields.items():
            self.assertIs(rule.kind, type(expected[key]['default']))
            self.assertEqual(rule.flags, expected[key]['flag_mask'])
            self.assertFalse(rule.allows(View.OBSERVER))
        registry = Registry().current
        self.assertEqual(registry.modules['imp_player_setting'].keys(), settings.CALLS.keys())
        for name, group in settings.CALLS.items():
            self.assertEqual(INDIRECT_CALLS['imp_player_setting', name], (3, 0))
            self.assertEqual(registry.by_name[name].requires, 'catalog')
            if 'medicine' in group:
                actual = {no for no, row in self.tw.rows['stuff_items'].items()
                          if row.get('type') == 3 and row.get('subtype') == group['subtype']}
                self.assertEqual(set(group['medicine']), actual)

    def test_order_gaps_empty_slots_and_float_wire_precision(self):
        name = 'rpc_set_food_blood'
        held = {313001, 313076, 331141}
        for position in range(11):
            ratio = position / 10.0
            for wire in (ratio, unpack('<f', pack('<f', ratio))[0]):
                args = [1, wire, [313076, -1, 313001, 331141]]
                values = settings.updated(self.tw, name, args, 1, held, {})
                self.assertEqual(values, dict(food_blood_auto=True, food_blood_rat=ratio,
                                              food_blood_1=313076, food_blood_2=-1,
                                              food_blood_3=313001, food_blood_4=331141))
                settings.validate({'base': {'level': 1}, settings.DATA: values}, self.tw)
        # Changes to a preference cannot require buying the same old item again.
        kept = settings.updated(self.tw, name, [False, 0.5, [313076]], 1, set(), values)
        self.assertEqual(kept['food_blood_1'], 313076)
        self.assertEqual(kept['food_blood_3'], -1)
        cleared = settings.updated(self.tw, name, [0, 0.5, []], 1, set(), kept)
        self.assertTrue(all(cleared[key] == -1 for key in settings.FIELDS[name][2:]))

    def test_wrong_type_level_duplicate_and_non_finite_requests_do_not_mutate(self):
        name = 'rpc_set_food_blood'
        current = {}
        for args in ((2, 0.5, []), ('1', 0.5, []), (1, 0, []), (1, float('nan'), []),
                     (1, float('inf'), []), (1, 0.51, []), (1, 1.1, []), (1, 0.1, {}),
                     (1, 0.5, [313001]*2), (1, 0.5, [-1]*5), (1, 0.5, [True]),
                     (1, 0.5, [0]), (1, 0.5, [-1.0]), (1, 0.5, [313002]),
                     (1, 0.5, [314001]), (1, 0.5, [3121001]), (1, 0.5, [313076])):
            with self.subTest(args=args), self.assertRaises(settings.SettingError):
                held = {313001, 313002, 314001, 3121001}
                settings.updated(self.tw, name, args, 1, held, current)
        self.assertEqual(current, {})

    def test_restore_does_not_fix_or_grant_items_for_invalid_groups(self):
        state = {'base': {'level': 1}}
        settings.validate(state, self.tw)
        row = settings.updated(self.tw, 'rpc_set_drug_blood', [1, 0.8, [315000]], 1, {315000}, {})
        state[settings.DATA] = row
        settings.validate(state, self.tw)
        row['drug_blood_1'] = 316001
        with self.assertRaises(FieldError):
            settings.validate(state, self.tw)
        self.assertEqual(row['drug_blood_1'], 316001)
        row.pop('drug_blood_1')
        with self.assertRaises(FieldError):
            settings.validate(state, self.tw)
