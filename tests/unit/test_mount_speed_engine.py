"""TW 63.1.1.79 movement projections. Static data only, server-only draft."""
import unittest

from hjyy.services import battle_effects as buffs, mounts
from hjyy.services.formula import evaluate
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, LIVE
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import _members, verify_permissions


class SpeedEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_transient_owner_speed_on_missing_legacy_and_saved_modes(self):
        verify_permissions(CATALOG)
        declared = _members('move_data')['speed']
        rule = CATALOG.children['move_data'].children['speed']
        self.assertEqual((rule.kind, int(rule.flags), declared['delay']), (float, declared['flag_mask'], 500))
        self.assertNotIn('move_data', LIVE.children)
        for mode, expected in ((None, 5.), (0, 5.), (1, 7.5)):
            state = {'attr': {}}
            if mode is not None:
                state['move_data'] = {'run_mode': mode}
            mounts.initialize(state, self.tw, 5, 0)
            self.assertEqual(state['move_data'], dict(run_mode=mode or 0, speed=expected))
            self.assertNotIn('move_data', CATALOG.project(state, View.OBSERVER))
            saved = CATALOG.project(state, View.STORE)
            self.assertEqual(saved['move_data'], {'run_mode': mode or 0})
            self.assertFalse(mounts.initialize(saved, self.tw, 5, 0))
            self.assertEqual(saved['move_data'], state['move_data'])
            self.assertEqual(saved['attr'], dict(SPD_SLOW=300., SPD_FAST=450., SPD_RIDE_FAST=540.))

    def test_multi_rob_forces_slow_without_changing_saved_preference(self):
        state = dict(attr={}, move_data=dict(run_mode=1))
        mounts.initialize(state, self.tw, 30060, 0)
        self.assertEqual(state['move_data'], dict(run_mode=1, speed=5.))
        mounts.initialize(state, self.tw, 5, 0)
        self.assertEqual(state['move_data'], dict(run_mode=1, speed=7.5))

    def effect(self, *numbers):
        effects = {}
        for number in numbers:
            buffs.apply(effects, self.tw, number, 0., 5)
        return effects

    def test_charge_coefficients_and_talent_share_the_formula_rate(self):
        effects = self.effect(3168219, 3168219, 112283)
        state = dict(mount=dict(is_riding=True, riding_mode=1), mounts_data=dict(dress_mount=3),
                     character={'talent': {1: 119}})
        actual = mounts.speed_patch(self.tw, state, rates=mounts.speed_rates(effects))
        # 移速精进 x2 adds 10 points. 火冒三丈 gives 30% slow, 6% fast and
        # 6% riding. Its change_move_speed must not stack again.
        expected = evaluate(self.tw, 'player', ('SPD_SLOW', 'SPD_FAST', 'SPD_RIDE_FAST'),
                            dict(spd_mode=1, GAMEPLAY_SPD_RATE=1., MOUNT_SPD_RIDE=540 * .2,
                                 BUFF_SPD_SLOW_RATE=.40, BUFF_SPD_FAST_RATE=.16,
                                 BUFF_SPD_RIDE_FAST_RATE=.26))
        for key, value in expected.items():
            self.assertAlmostEqual(actual['attr'][key], value)
        self.assertAlmostEqual(actual['move_data']['speed'], expected['SPD_RIDE_FAST'] / 60.)

    def test_standalone_percentage_floor_and_split_rates(self):
        for number, slow, fast in ((400026, 4.5, 6.75), (112899, 8., 12.), (120351, 5., 7.875)):
            rates = mounts.speed_rates(self.effect(number))
            for mode, expected in enumerate((slow, fast)):
                state = dict(move_data={'run_mode': mode})
                patch = mounts.speed_patch(self.tw, state, rates=rates)
                self.assertAlmostEqual(patch['move_data']['speed'], expected, places=5)
                if number != 400026:
                    self.assertEqual(patch['attr']['SPD_RIDE_FAST'], 540.)
        stopped = mounts.speed_patch(self.tw, {}, rates=mounts.speed_rates(self.effect(9699)))
        self.assertGreater(stopped['move_data']['speed'], 0)
        self.assertLess(stopped['move_data']['speed'], 1)

    def test_terrain_modes_and_all_acceleration_caps(self):
        mount = dict(is_riding=True, riding_mode=1)
        for deep, field in ((True, 'water_speedup'), (False, 'land_speedup')):
            rate = self.tw.get('ride_data', 82)[field]
            _, speed = mounts.riding_speed(self.tw, mount, dict(dress_mount=82), deep=deep)
            self.assertAlmostEqual(speed, 9. * (1 + rate))
        for no, row in self.tw.rows['ride_data'].items():
            if row.get('acc_cd'):
                data = dict(dress_mount=no)
                _, base = mounts.riding_speed(self.tw, mount, data)
                _, boosted = mounts.riding_speed(self.tw, mount, data, boost=True)
                peak = base + row['accelerate_add'] * row['max_acc_time']
                self.assertAlmostEqual(boosted, min(peak, row.get('speed_node', (peak,))[-1]))

    def test_restored_buff_keeps_its_rate_through_mount_expiry(self):
        state = dict(attr={}, buffs_data=buffs.fields(self.effect(110014)),
                     mount=dict(is_riding=True, used_mount='2', riding_mode=1),
                     mounts_data=dict(has_mounts={2: 100}, dress_mount=2, dress_mounts={1: 2}))
        mounts.initialize(state, self.tw, 5, 99)
        self.assertAlmostEqual(state['move_data']['speed'], 9.9 * 1.5)
        mounts.initialize(state, self.tw, 5, 100)
        self.assertFalse(state['mount']['is_riding'])
        self.assertAlmostEqual(state['move_data']['speed'], 5. * 1.5)
