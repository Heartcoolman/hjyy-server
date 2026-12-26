"""TW potential points: tables, permissions, allocation, plans, washing and exchange."""
from copy import deepcopy
import unittest

from hjyy.services import equipment, growth, potential
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import (CATALOG, LIVE, FieldError, _validate_potential)
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions


class PotentialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        growth.check_tables(cls.tw)

    def character(self, level=1, school=1, old_school=0, rebirth=0, exp=None):
        if exp is None:
            exp = (self.tw.level_start(level) if rebirth == 0
                   else potential.floor_exp(self.tw, dict(level=level, rebirth_level=rebirth)))
        data = dict(base=dict(school=school, level=level, exp=exp), attr=dict(HP=100, HP_MAX=100))
        if old_school:
            data['base']['old_school'] = old_school
        if rebirth:
            data['base']['rebirth_level'] = rebirth
        equipment.initialize(data, self.tw)
        growth.initialize(data, self.tw)
        return data

    def rebirth_character(self, exp_extra=0, exp_potential=0):
        floor = potential.floor_exp(self.tw, dict(level=160, rebirth_level=1))
        return self.character(160, 1, 0, 1, exp=floor + exp_extra) if not exp_potential else (
            self._character_with_exp_potential(floor + exp_extra, exp_potential))

    def _character_with_exp_potential(self, exp, exp_potential):
        data = dict(base=dict(school=1, level=160, exp=exp, rebirth_level=1,
                              exp_potential=exp_potential),
                    attr=dict(HP=100, HP_MAX=100))
        equipment.initialize(data, self.tw)
        growth.initialize(data, self.tw)
        return data

    def bag(self, state, amount=0):
        items = NormalItems.load(self.tw)
        items.initialize(state)
        if amount:
            items.grant(state, 306001, amount)
        return items

    def assert_unchanged(self, state, before, err, expected):
        self.assertEqual(err, expected)
        self.assertEqual(state, before)

    def test_permissions_and_observer_privacy(self):
        verify_permissions(LIVE)
        verify_permissions(CATALOG)
        state = self.character(68)
        state['base'].update(diamond=123, free_diamond=45)
        fields = (
            'diamond', 'free_diamond', 'total_potential_point', 'potential_point',
            'potential_plan', 'open_potential_plan', 'used_potential_plan',
            'last_potential_plan', 'wash_time', 'exp_potential',
        )
        for view in (View.OWNER, View.STORE):
            base = LIVE.project(state, view)['base']
            for field in fields:
                self.assertIn(field, base)
            self.assertIn('total_potential_point', CATALOG.project(state, view)['base'])
        for schema in (LIVE, CATALOG):
            base = schema.project(state, View.OBSERVER)['base']
            for field in fields + ('gold', 'silver', 'exp', 'max_xiuwei', 'rebirth_level'):
                self.assertNotIn(field, base)
        self.assertEqual(set(CATALOG.project(state, View.OBSERVER)['base']),
                         {'school', 'level'})

    def test_level_and_rebirth_potential_points_and_defaults(self):
        expected = {1: 0, 19: 0, 20: 4, 68: 196, 160: 564}
        for school, old in ((1, 0), (10, 0)):
            for level, points in expected.items():
                with self.subTest(school=school, level=level):
                    state = self.character(level, school)
                    base = state['base']
                    level_key, _ = growth.school_keys(self.tw, base)
                    self.assertEqual(base['total_potential_point'],
                                     self.tw.get('avatar_attrs', level_key)['ATTR_POINT'])
                    self.assertEqual(base['total_potential_point'], points)
                    self.assertEqual(base['used_potential_plan'], 0)
                    self.assertEqual(base['last_potential_plan'], -1)
                    self.assertEqual(base['wash_time'], 0)
                    self.assertEqual(base['exp_potential'], 0)
                    self.assertEqual(base['open_potential_plan'], {})
                    self.assertEqual(base['potential_plan'], {0: {}})
                    self.assertEqual(base['potential_point'], {0: points})
        for school, old in ((1, 0), (10, 0)):
            state = self.character(160, school, old, 1)
            _, rebirth_key = growth.school_keys(self.tw, state['base'])
            rebirth_points = self.tw.get('avatar_rebirth_attrs', rebirth_key)['ATTR_POINT']
            self.assertEqual(rebirth_points, 3)
            self.assertEqual(state['base']['total_potential_point'], 564 + 3)
            self.assertEqual(state['base']['potential_point'][0], 567)

    def test_upgrade_sync_preserves_allocations_and_downgrade_resets_overflow(self):
        state = self.character(19)
        base = state['base']
        self.assertEqual((base['level'], base['total_potential_point']), (19, 0))
        self.tw.grant_exp(base, self.tw.level_start(20) - base['exp'])
        growth.recalculate(state, self.tw)
        self.assertEqual((base['level'], base['total_potential_point'], base['potential_point'][0]),
                         (20, 4, 4))
        self.assertEqual(potential.allocate(state, self.tw, 0, {'CON': 2}), potential.ERR_OK)
        growth.recalculate(state, self.tw)
        self.assertEqual(base['potential_point'][0], 2)
        self.tw.grant_exp(base, self.tw.level_start(68) - base['exp'])
        growth.recalculate(state, self.tw)
        self.assertEqual((base['level'], base['total_potential_point'],
                          base['potential_point'][0], base['potential_plan'][0]),
                         (68, 196, 194, {'CON': 2}))
        self.assertEqual(potential.allocate(state, self.tw, 0, {'STR': 194}), potential.ERR_OK)
        growth.recalculate(state, self.tw)
        self.assertEqual(state['base']['potential_point'][0], 0)
        peak = state['attr']['XIUWEI']
        # Simulated GM @level downgrade: invalid allocations reset rather than break validation.
        base.update(level=20, exp=self.tw.level_start(20))
        growth.recalculate(state, self.tw)
        self.assertEqual(base['total_potential_point'], 4)
        self.assertEqual(base['potential_plan'], {0: {}})
        self.assertEqual(base['potential_point'], {0: 4})
        self.assertEqual(base['max_xiuwei'], peak)
        self.assertLess(state['attr']['XIUWEI'], peak)
        base.update(level=1, exp=0)
        growth.recalculate(state, self.tw)
        self.assertEqual((base['total_potential_point'], base['potential_point']), (0, {0: 0}))
        self.assertEqual(base['potential_plan'], {0: {}})

    def test_sync_points_cleans_unopened_plans_and_used_fallback(self):
        state = self.character(68)
        base = state['base']
        base.update(
            used_potential_plan=1,
            open_potential_plan={1: False, 2: True},
            potential_plan={0: {'CON': 10}, 1: {'STR': 1}, 2: {'GUA': 5}, 3: {'END': 1}},
            potential_point={0: 1, 1: 2, 2: 3, 3: 4},
        )
        potential.sync_points(state, self.tw)
        self.assertEqual(base['open_potential_plan'], {2: True})
        self.assertEqual(base['used_potential_plan'], 0)
        self.assertEqual(base['total_potential_point'], 196)
        self.assertEqual(base['potential_plan'], {0: {'CON': 10}, 2: {'GUA': 5}})
        self.assertEqual(base['potential_point'], {0: 186, 2: 191})

    def test_each_free_add_attribute_changes_real_stats_and_score(self):
        baseline = self.character(68)
        for key in potential.ATTRS:
            with self.subTest(key=key):
                state = deepcopy(baseline)
                before_xiuwei = state['attr']['XIUWEI']
                before_peak = state['base']['max_xiuwei']
                self.assertEqual(potential.allocate(state, self.tw, 0, {key: 5}), potential.ERR_OK)
                growth.recalculate(state, self.tw)
                self.assertEqual(state['attr'][key], baseline['attr'][key] + 5)
                self.assertEqual(state['base']['potential_plan'][0], {key: 5})
                self.assertEqual(state['base']['potential_point'][0], 191)
                self.assertGreaterEqual(state['attr']['XIUWEI'], before_xiuwei)
                if key != 'VQI':
                    self.assertGreater(state['attr']['XIUWEI'], before_xiuwei)
                self.assertEqual(state['base']['max_xiuwei'],
                                 max(before_peak, state['attr']['XIUWEI']))
        state = deepcopy(baseline)
        deltas = {'CON': 5, 'STR': 5, 'VQI': 5, 'END': 5, 'GUA': 5}
        request = {key.encode('ascii'): value for key, value in deltas.items()}
        self.assertEqual(potential.allocate(state, self.tw, 0, request), potential.ERR_OK)
        growth.recalculate(state, self.tw)
        for key, value in deltas.items():
            self.assertEqual(state['attr'][key], baseline['attr'][key] + value)
        self.assertGreater(state['attr']['XIUWEI'], baseline['attr']['XIUWEI'])
        self.assertEqual(state['base']['max_xiuwei'], state['attr']['XIUWEI'])
        self.assertGreater(state['attr']['HP_MAX'], baseline['attr']['HP_MAX'])

    def test_allocate_success_bytes_and_all_errors(self):
        state = self.character(20)
        self.assertEqual(state['base']['total_potential_point'], 4)
        for plan in (-1, 3, True, '0', None, 1, 2):
            trial, before = deepcopy(state), deepcopy(state)
            self.assert_unchanged(trial, before, potential.allocate(trial, self.tw, plan, {'CON': 1}),
                                  potential.ERR_ERROR_PLAN)
        for attrs in (None, [], {}, {'BAD': 1}, {b'\xff': 1}, {1: 1}, {'CON': True},
                      {'CON': -1}, {'CON': 1.0}, {'CON': '1'}, {b'CON': 0}, {'CON': 0}):
            trial, before = deepcopy(state), deepcopy(state)
            self.assert_unchanged(trial, before, potential.allocate(trial, self.tw, 0, attrs),
                                  potential.ERR_ERROR_ATTR)
        for attrs in ({'CON': 5}, {'CON': 3, 'STR': 2}):
            trial, before = deepcopy(state), deepcopy(state)
            self.assert_unchanged(trial, before, potential.allocate(trial, self.tw, 0, attrs),
                                  potential.ERR_MORE_THAN_POTENTIAL)
        trial = deepcopy(state)
        self.assertEqual(potential.allocate(trial, self.tw, 0, {b'CON': 2, 'STR': 2}), potential.ERR_OK)
        self.assertEqual(trial['base']['potential_plan'][0], {'CON': 2, 'STR': 2})
        self.assertEqual(trial['base']['potential_point'][0], 0)
        trial, before = deepcopy(state), deepcopy(state)
        self.assertEqual(potential.allocate(trial, self.tw, 0, {'CON': 3, 'STR': 1}), potential.ERR_OK)
        self.assertNotEqual(trial, before)

    def test_open_plan_costs_errors_and_diamond_priority(self):
        state = self.character(20)
        for idx in (-1, 0, 3, True, '1', None):
            trial, before = deepcopy(state), deepcopy(state)
            self.assert_unchanged(trial, before, potential.open_plan(trial, self.tw, idx),
                                  potential.ERR_ERROR_PLAN)
        trial, before = deepcopy(state), deepcopy(state)
        self.assert_unchanged(trial, before, potential.open_plan(trial, self.tw, 1),
                              potential.ERR_LACK_GOLD)
        trial, before = deepcopy(state), deepcopy(state)
        trial['base']['gold'] = 99999
        before['base']['gold'] = 99999
        self.assert_unchanged(trial, before, potential.open_plan(trial, self.tw, 1),
                              potential.ERR_LACK_GOLD)
        trial = deepcopy(state)
        trial['base']['gold'] = 100000
        self.assertEqual(potential.open_plan(trial, self.tw, 1), potential.ERR_OK)
        self.assertEqual(trial['base']['gold'], 0)
        self.assertEqual(trial['base']['open_potential_plan'], {1: True})
        self.assertEqual(trial['base']['potential_plan'][1], {})
        self.assertEqual(trial['base']['potential_point'][1], 4)
        before = deepcopy(trial)
        self.assert_unchanged(trial, before, potential.open_plan(trial, self.tw, 1),
                              potential.ERR_ERROR_PLAN)
        trial, before = deepcopy(state), deepcopy(state)
        trial['base'].update(free_diamond=100, diamond=100)
        before['base'].update(free_diamond=100, diamond=100)
        self.assert_unchanged(trial, before, potential.open_plan(trial, self.tw, 2),
                              potential.ERR_LACK_DIAMOND)
        trial = deepcopy(state)
        trial['base'].update(free_diamond=120, diamond=500)
        self.assertEqual(potential.open_plan(trial, self.tw, 2), potential.ERR_OK)
        self.assertEqual((trial['base']['free_diamond'], trial['base']['diamond']), (0, 320))
        self.assertEqual(trial['base']['open_potential_plan'], {2: True})
        trial = deepcopy(state)
        trial['base'].update(free_diamond=300, diamond=7)
        self.assertEqual(potential.open_plan(trial, self.tw, 2), potential.ERR_OK)
        self.assertEqual((trial['base']['free_diamond'], trial['base']['diamond']), (0, 7))

    def test_use_plan_errors_switch_and_score_follow_active_plan(self):
        state = self.character(68)
        for idx in (-1, 3, True, '1', None):
            trial, before = deepcopy(state), deepcopy(state)
            self.assert_unchanged(trial, before, potential.use_plan(trial, self.tw, idx),
                                  potential.ERR_ERROR_PLAN)
        for idx in (1, 2):
            trial, before = deepcopy(state), deepcopy(state)
            self.assert_unchanged(trial, before, potential.use_plan(trial, self.tw, idx),
                                  potential.ERR_ERROR_PLAN)
        trial = deepcopy(state)
        trial['base']['gold'] = 100000
        self.assertEqual(potential.open_plan(trial, self.tw, 1), potential.ERR_OK)
        self.assertEqual(potential.allocate(trial, self.tw, 0, {'CON': 10}), potential.ERR_OK)
        self.assertEqual(potential.allocate(trial, self.tw, 1, {'STR': 10}), potential.ERR_OK)
        growth.recalculate(trial, self.tw)
        self.assertEqual(trial['attr']['CON'], state['attr']['CON'] + 10)
        self.assertEqual(trial['attr']['STR'], state['attr']['STR'])
        self.assertEqual(potential.use_plan(trial, self.tw, 1), potential.ERR_OK)
        self.assertEqual((trial['base']['used_potential_plan'],
                          trial['base']['last_potential_plan']), (1, 0))
        growth.recalculate(trial, self.tw)
        self.assertEqual(trial['attr']['CON'], state['attr']['CON'])
        self.assertEqual(trial['attr']['STR'], state['attr']['STR'] + 10)
        self.assertEqual(potential.use_plan(trial, self.tw, 0), potential.ERR_OK)
        self.assertEqual((trial['base']['used_potential_plan'],
                          trial['base']['last_potential_plan']), (0, 1))

    def test_wash_errors_and_first_wash_is_free(self):
        state = self.character(68)
        for idx in (-1, 3, True, '0', 1, 2):
            trial, before = deepcopy(state), deepcopy(state)
            self.assert_unchanged(trial, before, potential.wash_plan(trial, self.tw, idx),
                                  potential.ERR_ERROR_PLAN)
        trial, before = deepcopy(state), deepcopy(state)
        self.assert_unchanged(trial, before, potential.wash_plan(trial, self.tw, 0),
                              potential.ERR_HAS_NOT_ALLOCATED)
        trial = deepcopy(state)
        self.bag(trial)
        trial['base'].update(free_diamond=200, diamond=200)
        self.assertEqual(potential.allocate(trial, self.tw, 0, {'CON': 10}), potential.ERR_OK)
        before = deepcopy(trial)
        self.assertEqual(potential.wash_plan(trial, self.tw, 0), potential.ERR_OK)
        self.assertEqual(trial['base']['wash_time'], 1)
        self.assertEqual(trial['base']['potential_plan'][0], {})
        self.assertEqual(trial['base']['potential_point'][0], 196)
        self.assertEqual(trial['base']['free_diamond'], before['base']['free_diamond'])
        self.assertEqual(trial['base']['diamond'], before['base']['diamond'])
        self.assertEqual(trial[NORMAL_BAG], before[NORMAL_BAG])
        before = deepcopy(trial)
        self.assert_unchanged(trial, before, potential.wash_plan(trial, self.tw, 0),
                              potential.ERR_HAS_NOT_ALLOCATED)

    def test_wash_exact_item_then_shortfall_free_diamond_and_diamond(self):
        state = self.character(68)
        self.bag(state, 2)
        self.assertEqual(potential.allocate(state, self.tw, 0, {'CON': 10}), potential.ERR_OK)
        self.assertEqual(potential.wash_plan(state, self.tw, 0), potential.ERR_OK)
        self.assertEqual(state['base']['wash_time'], 1)
        stacks = [(key, stack) for key, stack in item_entries(state[NORMAL_BAG])
                  if stack['No'] == 306001]
        self.assertEqual([stack['wrap_count'] for _, stack in stacks], [2])
        self.assertEqual(potential.allocate(state, self.tw, 0, {'CON': 5}), potential.ERR_OK)
        self.assertEqual(potential.wash_plan(state, self.tw, 0), potential.ERR_OK)
        self.assertEqual(state['base']['wash_time'], 2)
        self.assertEqual((state['base']['free_diamond'] if 'free_diamond' in state['base'] else 0,
                          state['base'].get('diamond', 0)), (0, 0))
        stacks = [(key, stack) for key, stack in item_entries(state[NORMAL_BAG])
                  if stack['No'] == 306001]
        self.assertEqual([stack['wrap_count'] for _, stack in stacks], [1])
        state['base'].update(free_diamond=30, diamond=100)
        self.assertEqual(potential.allocate(state, self.tw, 0, {'CON': 5}), potential.ERR_OK)
        self.assertEqual(potential.wash_plan(state, self.tw, 0), potential.ERR_OK)
        self.assertEqual(state['base']['wash_time'], 3)
        self.assertEqual((state['base']['free_diamond'], state['base']['diamond']), (0, 80))
        self.assertFalse([stack for _, stack in item_entries(state[NORMAL_BAG])
                          if stack['No'] == 306001])
        self.assertEqual(state['base']['potential_plan'][0], {})
        self.assertEqual(state['base']['potential_point'][0], 196)

    def test_wash_uses_slot_order_deletes_exhausted_stacks_and_is_atomic(self):
        state = self.character(68)
        items = self.bag(state)
        # Two valid 306001 stacks, created by the real inventory helper, then adjusted.
        items.grant(state, 306001, 10000)
        bag = state[NORMAL_BAG]
        keys = sorted(item_entries(bag), key=lambda pair: pair[1]['index'])
        self.assertEqual([stack['wrap_count'] for _, stack in keys], [9999, 1])
        # Make slot order meaningful for need_num=2.
        bag[keys[0][0]]['wrap_count'] = 1
        bag[keys[1][0]]['wrap_count'] = 2
        state['base']['wash_time'] = 2
        self.assertEqual(potential.allocate(state, self.tw, 0, {'CON': 10}), potential.ERR_OK)
        self.assertEqual(potential.wash_plan(state, self.tw, 0), potential.ERR_OK)
        self.assertNotIn(keys[0][0], bag)
        self.assertEqual(bag[keys[1][0]]['wrap_count'], 1)
        self.assertEqual(state['base']['wash_time'], 3)
        # Third wash would cost 3, only one stack item remains -> shortfall 2 -> 100 diamonds.
        state['base']['wash_time'] = 2
        state['base'].update(free_diamond=20, diamond=29)
        state['base']['potential_plan'][0] = {'CON': 5}
        state['base']['potential_point'][0] = 191
        state['base']['wash_time'] = 2
        before = deepcopy(state)
        self.assert_unchanged(state, before, potential.wash_plan(state, self.tw, 0),
                              potential.ERR_LACK_DIAMOND)
        self.assertEqual(state[NORMAL_BAG], before[NORMAL_BAG])
        self.assertEqual(state['base']['free_diamond'], 20)
        self.assertEqual(state['base']['diamond'], 29)

    def test_exchange_exp_errors_gates_and_incremental_cost(self):
        state = self.rebirth_character(400000)
        before = deepcopy(state)
        for num in (0, -1, True, False, 1.0, '1', None, [1]):
            trial = deepcopy(state)
            self.assert_unchanged(trial, before, potential.exchange_exp(trial, self.tw, num),
                                  potential.ERR_OTHER)
        normal = self.character(68)
        before = deepcopy(normal)
        self.assert_unchanged(normal, before, potential.exchange_exp(normal, self.tw, 1),
                              potential.ERR_ERROR_LEVEL)
        top = self.character(160)
        before = deepcopy(top)
        self.assert_unchanged(top, before, potential.exchange_exp(top, self.tw, 1),
                              potential.ERR_ERROR_LEVEL)
        wrong_level = deepcopy(normal)
        wrong_level['base']['rebirth_level'] = 1
        before = deepcopy(wrong_level)
        self.assert_unchanged(wrong_level, before, potential.exchange_exp(wrong_level, self.tw, 1),
                              potential.ERR_ERROR_LEVEL)
        short = self.rebirth_character(99999)
        before = deepcopy(short)
        self.assert_unchanged(short, before, potential.exchange_exp(short, self.tw, 1),
                              potential.ERR_LACK_EXP)
        floor = potential.floor_exp(self.tw, dict(level=160, rebirth_level=1))
        state = self.character(160, 1, 0, 1, exp=floor + 360000)
        state['base']['gold'] = 100000
        self.assertEqual(potential.open_plan(state, self.tw, 1), potential.ERR_OK)
        self.assertEqual(potential.allocate(state, self.tw, 0, {'CON': 10}), potential.ERR_OK)
        self.assertEqual(state['base']['potential_point'][0], 557)
        self.assertEqual(state['base']['potential_point'][1], 567)
        self.assertEqual(potential.exchange_exp(state, self.tw, 2), potential.ERR_OK)
        self.assertEqual(state['base']['level'], 160)
        self.assertEqual(state['base']['exp'], floor + 140000)
        self.assertEqual(state['base']['exp_potential'], 2)
        self.assertEqual(state['base']['total_potential_point'], 569)
        self.assertEqual(state['base']['potential_plan'][0], {'CON': 10})
        self.assertEqual(state['base']['potential_point'], {0: 559, 1: 569})
        self.assertEqual(potential.exchange_exp(state, self.tw, 1), potential.ERR_OK)
        self.assertEqual((state['base']['exp'], state['base']['exp_potential']), (floor, 3))
        self.assertEqual(state['base']['total_potential_point'], 570)
        self.assertEqual(state['base']['potential_point'], {0: 560, 1: 570})
        growth.recalculate(state, self.tw)
        self.assertEqual(state['base']['level'], 160)
        self.assertEqual(state['attr']['CON'], 170)
        self.assertEqual(state['base']['max_xiuwei'], state['attr']['XIUWEI'])

    def test_exchange_exp_limit_and_rebirth_overflow_validation(self):
        state = self._character_with_exp_potential(425290001, 100)
        before = deepcopy(state)
        self.assert_unchanged(state, before, potential.exchange_exp(state, self.tw, 1),
                              potential.ERR_EXP_TO_POTENTIAL_LIMIT)
        trial = self.rebirth_character(400000)
        before = deepcopy(trial)
        self.assert_unchanged(trial, before, potential.exchange_exp(trial, self.tw, 2001),
                              potential.ERR_EXP_TO_POTENTIAL_LIMIT)
        trial = self._character_with_exp_potential(425290001, 2000)
        before = deepcopy(trial)
        self.assert_unchanged(trial, before, potential.exchange_exp(trial, self.tw, 1),
                              potential.ERR_EXP_TO_POTENTIAL_LIMIT)
        floor = potential.floor_exp(self.tw, dict(level=160, rebirth_level=1))
        bad = self.rebirth_character(400000)
        bad['base']['exp'] = floor - 1
        with self.assertRaises(TableError):
            growth.recalculate(bad, self.tw)
        bad = self.rebirth_character(400000)
        bad['base']['level'] = 159
        with self.assertRaises(TableError):
            growth.recalculate(bad, self.tw)

    def test_validate_potential_invariants(self):
        valid = dict(total_potential_point=10, potential_point={0: 5},
                     potential_plan={0: {'CON': 5}}, open_potential_plan={},
                     used_potential_plan=0, last_potential_plan=-1,
                     wash_time=0, exp_potential=0)
        _validate_potential(valid)
        bad_cases = (
            dict(used_potential_plan=1), dict(used_potential_plan=3),
            dict(last_potential_plan=3), dict(wash_time=-1), dict(exp_potential=-1),
            dict(total_potential_point=-1), dict(open_potential_plan={3: True}),
            dict(potential_plan={0: {'BAD': 5}}),
            dict(potential_plan={0: {'CON': -1}}),
            dict(potential_point={0: -1}), dict(potential_point={0: 4}),
            dict(potential_point={0: 5, 1: 0}),
            dict(open_potential_plan={1: True}),
        )
        for fields in bad_cases:
            with self.subTest(fields=fields), self.assertRaises(FieldError):
                _validate_potential(valid | fields)
        closed = valid | dict(used_potential_plan=1, potential_point={0: 5, 1: 10},
                              potential_plan={0: {'CON': 5}, 1: {}})
        with self.assertRaises(FieldError):
            _validate_potential(closed)
