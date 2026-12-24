"""Movement rules checked against the pinned client tables and declarations."""
from copy import deepcopy
import unittest

from hjyy.services import mounts, qinggong as q
from hjyy.services.movement import Limits, MoveError, Travel
from hjyy.services.tw_contracts import property_schema, sync_event
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, FieldError, LIVE
from hjyy.sync.mobility import ROOTS, SPEEDS
from hjyy.sync.schema import View


class Mobility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def character(self, school=1):
        state = {'base': {'school': school}, 'attr': {}}
        q.initialize(state, self.tw, 100)
        mounts.initialize(state, self.tw, 2104, 100)
        return state

    def test_reviewed_masks_and_no_stamina_leak_in_any_audience(self):
        modules = property_schema()['modules']
        actual = {}
        for path, mod in modules.items():
            if path.endswith(tuple(f'/{owner}/{file}.py' for owner in ('avatar', 'other_avatar')
                                   for file in ('attr', 'jump', 'mount', 'equip_views', 'move'))):
                for c in mod['classes']:
                    if c['name'] in ('PlayerAttr', 'JumpAttr', 'MountProperty', 'Mounts', 'MoveProp'):
                        actual.update({p['name']: p['flag_mask'] for p in c['properties']})
        for rule in [SPEEDS, *(r.children for r in ROOTS.values())]:
            for name, child in rule.items():
                self.assertEqual(int(child.flags), actual[name], name)
        state = self.character()
        observer = CATALOG.project(state, View.OBSERVER)
        self.assertEqual(observer['jump'], {'InWater': 0, 'InDeepWater': 0})
        self.assertEqual(observer['attr']['QINGGONG_VALUE'], 300)
        self.assertNotIn('FLY_SPD', observer['attr'])
        self.assertEqual(CATALOG.project(state, View.OWNER)['jump']['JP'], 300)
        persisted = CATALOG.project(state, View.STORE)
        self.assertEqual(persisted['jump']['JP'], 300)
        self.assertFalse({'InWater', 'InDeepWater'} & persisted['jump'].keys())
        self.assertNotIn('is_flying', persisted['mount'])
        self.assertIsNot(LIVE, CATALOG)
        self.assertEqual([sync_event(n) for n in ('Jump', 'JumpContinue', 'JumpEnd', 'Ride',
                                                   'RideDown', 'RideModeChange')],
                         [18, 19, 21, 41, 43, 44])

    def test_all_normal_jump_masks_and_exact_phase_successors(self):
        self.assertEqual(q.STATES, {
            0, 4352, 5120, 6144, 305, 306, 307, 1073, 1074, 1075, 2081, 2082, 2083,
            337, 338, 339, 1105, 1106, 1107, 2113, 2114, 2115,
            401, 402, 403, 404, 660, 1169, 1170, 1171, 1172, 2177, 2178, 2179, 2180})
        for seq in ((0, 305, 1073, 338, 307, 1075, 2083),
                    (0, 337, 1105, 338, 339, 2115),
                    (0, 401, 402, 403, 404, 660, 1172, 2180),
                    (0, 4352, 5120, 6144), (0, 1169, 402, 1170, 2178),
                    (1171, 401, 402, 403, 404, 1172, 401, 0)):
            for prev, new in zip(seq, seq[1:]):
                self.assertTrue(q.allowed(prev, new), (prev, new))
        for prev, code in ((0, 338), (0, 660), (0, 404), (0, -1), (0, True),
                           (401, 401), (401, 338), (337, 402), (337, 339),
                           (402, 1169), (403, 660), (1171, 404), (660, 401),
                           (401, 2180), (305, 4352), (4352, 1073), (307, 308)):
            self.assertFalse(q.allowed(prev, code), (prev, code))

    def test_every_school_and_ground_combat_rolling_and_gliding_rates(self):
        for school, row in self.tw.rows['jump_resume'].items():
            with self.subTest(school=school):
                state = self.character(school)
                attrs = state['attr']
                self.assertEqual(state['jump']['JP'], row['QP_total'])
                self.assertEqual(state['jump']['JP_resume_speed'], row['QP_normal_recovery'])
                for stage in range(1, 5):
                    sid = f'{school}_fast_{stage}'
                    fast = self.tw.get('jump_cost', sid)
                    self.assertEqual(q.cost(self.tw, school, attrs, 400 + stage),
                                     fast['QP_crash_consume'])
                    if stage <= 3:
                        slow = self.tw.get('jump_cost', f'{school}_slow_{stage}')
                        for start in (304, 336):
                            self.assertEqual(q.cost(self.tw, school, attrs, start + stage),
                                             slow['QP_normal_consume'])
                roll = self.tw.get('jump_cost', f'{school}_roll_1')
                self.assertEqual(q.cost(self.tw, school, attrs, 0, roll=True),
                                 roll['QP_normal_consume'])
                self.assertEqual(q.cost(self.tw, school, attrs, 0, roll=True, battle=True),
                                 roll['QP_pve_consume'])
                self.assertEqual(q.resume_speed(self.tw, school, attrs, 660, False),
                                 -fast['fly_cost_base'])
                self.assertEqual(q.resume_speed(self.tw, school, attrs, 0, True),
                                 row['QP_pve_recovery'])
                self.assertEqual(q.resume_speed(self.tw, school, attrs, 1172, True),
                                 row['fall_qg_recovery'])

    def test_quadratic_interpolation_clock_regression_caps_and_no_offline_gain(self):
        state = self.character()
        jump = state['jump']
        jump.update(JP=100., JP_resume_speed=2., JP_resume_accelerated_speed=3.)
        self.assertEqual(q.current_jp(jump, 300, 99), 100)
        self.assertEqual(q.current_jp(jump, 300, 103), 124)
        self.assertEqual(q.current_jp(jump, 300, 1000), 300)
        jump.update(JP_resume_speed=-50., JP_resume_accelerated_speed=0.)
        self.assertEqual(q.current_jp(jump, 300, 104), 0)
        saved = CATALOG.project(state, View.STORE)
        saved['base']['school'] = state['base']['school']  # loaded from the character row
        q.initialize(saved, self.tw, 9999)
        self.assertEqual(saved['jump']['JP'], 100)
        self.assertEqual(saved['jump']['JP_resume_ts'], 9999)
        attrs = dict(state['attr'], F_NAILI=0.5, QP_RECOVERY_RATE=0.5)
        self.assertEqual(q.cost(self.tw, 1, attrs, 337), 5)
        self.assertEqual(q.resume_speed(self.tw, 1, attrs, 660, False), -25)
        self.assertEqual(q.resume_speed(self.tw, 1, attrs, 0, False), 60)

    def test_expiry_home_scene_and_selection_validation(self):
        state = self.character()
        data, mount = state['mounts_data'], state['mount']
        data.update(has_mounts={1: -1, 39: 200}, dress_mount=39, dress_mounts={1: 39})
        mount.update(is_riding=True, used_mount='39', riding_mode=2)
        saved = CATALOG.project(state, View.STORE)
        mounts.initialize(saved, self.tw, 2104, 199)
        self.assertTrue(saved['mount']['is_riding'])
        self.assertLess(saved['attr']['SPD_RIDE_FAST'], state['attr']['SPD_RIDE_FAST'])
        home = deepcopy(saved)
        mounts.initialize(home, self.tw, 74, 199)
        self.assertFalse(home['mount']['is_riding'])
        self.assertEqual(home['mounts_data'], data)
        mounts.initialize(saved, self.tw, 2104, 200)
        self.assertFalse(saved['mount']['is_riding'])
        self.assertEqual(saved['mounts_data'], dict(has_mounts={1: -1}, dress_mount=-1, dress_mounts={}))
        for invalid in (dict(dress_mount=1), dict(has_mounts={}), dict(dress_mounts={2: 39})):
            invalid_state = deepcopy(state)
            invalid_state['mounts_data'].update(invalid)
            with self.assertRaises(FieldError):
                mounts.validate(invalid_state, self.tw)
        mount['riding_mode'] = 5
        with self.assertRaises(FieldError):
            mounts.validate(state, self.tw)

    def test_fast_flight_window_never_changes_ground_budget(self):
        attrs = self.character()['attr']
        limit = q._flight_limit(self.tw, attrs, 660)
        self.assertGreaterEqual(limit, attrs['FLY_SPD'])
        self.assertIsNone(q._flight_limit(self.tw, attrs, 305))
        speeds = self.tw.get('move_speed', 1)
        bounds = Limits((-10.,) * 3, (10.,) * 3, speeds['water_crash'], 4.)
        travel = Travel.start(bounds, 0.)
        pos = (0., 0., 0.)
        travel.check(pos, pos, 0., attrs['FLY_SPD'], 1., speed_limit=limit)
        with self.assertRaises(MoveError):
            travel.check(pos, pos, 0., attrs['FLY_SPD'], 1.)
        with self.assertRaises(MoveError):
            travel.check(pos, bounds.maximum, 0., 0., 2., speed_limit=limit)
