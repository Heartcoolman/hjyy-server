"""Qinggong keeps JP stamina, water and mount rules while dropping movement rejection."""
import json
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.services import actions, mounts, qinggong
from hjyy.services.airborne import Airborne
from hjyy.services.movement import Limits, Travel
from hjyy.services.tw_data import TwData
from hjyy.storage.models import Character
from hjyy.sync.schema import View
from tests.unit.test_school_skills_p1a import _World, _character


class MobilityStamina(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)
        self.p = _character(self.tw, school=4, scene=7, level=40)
        self.world.add(self.p)
        self.p.actor.body = Character(b'1' * 12, '轻功', 40, 4, 1, {}, 7,
                                      (-981.0, -3.7, 329.4), 3.14, 1)
        self.p.session.reply = AsyncMock()
        self.p.session.app.gaps = Mock()
        self.p.air = Airborne()
        self.p.travel = Travel.start(Limits((-2000,) * 3, (2000,) * 3, 14, 4), 0.0)
        qinggong.initialize(self.p.state, self.tw, time.time())
        mounts.initialize(self.p.state, self.tw, 7, time.time())

    async def jump(self, code):
        await qinggong.handle_locked(self.world, self.p, actions.JUMP, [code])

    def jump_root(self):
        return self.p.actor.properties.snapshot_root('jump', View.OWNER)

    async def test_jump_cost_deducts_jp_and_non_adjacent_transitions_are_accepted(self):
        first = sorted(c for c in qinggong.STATES if c & qinggong.START and not c & qinggong.RUN
                       and c & qinggong.STAGE == 1 and not c & qinggong.FAST)
        third = sorted(c for c in qinggong.STATES if c & qinggong.START and not c & qinggong.RUN
                       and c & qinggong.STAGE == 3 and not c & qinggong.FAST)
        code1, code3 = first[0], third[0]
        before = self.jump_root()['JP']
        await self.jump(code1)
        self.assertEqual(self.p.air.jump_state, code1)
        after_one = self.jump_root()['JP']
        self.assertLess(after_one, before)
        await self.jump(code3)
        self.assertEqual(self.p.air.jump_state, code3)
        self.assertLess(self.jump_root()['JP'], after_one)
        self.assertTrue(self.p.air.active)
        reasons = [call.args[2] for call in self.p.session.app.gaps.record.call_args_list]
        self.assertNotIn('invalid_transition', reasons)

    async def test_invalid_code_and_insufficient_jp_only_apply_gameplay_rules(self):
        before = self.jump_root()['JP']
        for bad in ('bad', 99999999, -123456):
            await self.jump(bad)
            self.assertEqual(self.jump_root()['JP'], before)
            self.assertEqual(self.p.air.jump_state, 0)
        code = next(c for c in sorted(qinggong.STATES) if c & qinggong.START and not c & qinggong.RUN
                    and qinggong.cost(self.tw, 4, self.p.state['attr'], c) > 0)
        self.p.state['jump']['JP'] = 0.0
        with patch.object(qinggong, 'current_jp', return_value=0.0):
            await self.jump(code)
        self.p.session.reply.assert_awaited_with('rpc_client_jump_fall')
        self.assertEqual(self.p.air.jump_state, 0)

    async def test_school_jp_rates_offline_no_gain_and_store_persistence(self):
        rates = set()
        for school, row in self.tw.rows['jump_resume'].items():
            with self.subTest(school=school):
                attrs = {'QINGGONG_VALUE': row['QP_total'], 'QP_RECOVERY_RATE': 0.0}
                rate = qinggong.resume_speed(self.tw, school, attrs, 0, False)
                self.assertEqual(rate, row['QP_normal_recovery'])
                self.assertEqual(qinggong.resume_speed(self.tw, school, attrs, 0, True),
                                 abs(row['QP_pve_recovery']))
                self.assertLess(qinggong.resume_speed(self.tw, school, attrs, qinggong.GLIDE, False), 0)
                rates.add(rate)
        state = self.p.state
        qinggong.initialize(state, self.tw, 100.0)
        jump = state['jump']
        jump.update(JP=100, JP_resume_speed=2, JP_resume_accelerated_speed=3)
        self.assertEqual(qinggong.current_jp(jump, 300, 99), 100)  # offline clock never gains JP
        self.assertEqual(qinggong.current_jp(jump, 300, 103), 124)
        from copy import deepcopy
        persisted = deepcopy(state)
        stored = {k: v for k, v in persisted['jump'].items()
                  if k not in ('InWater', 'InDeepWater')}
        stored = json.loads(json.dumps(stored))
        self.assertTrue(all(isinstance(v, (int, float)) and not isinstance(v, bool)
                            for k, v in stored.items()
                            if k in ('JP', 'JP_resume_ts', 'JP_resume_speed', 'JP_resume_accelerated_speed')))
        self.assertEqual(stored['JP'], 100)
        qinggong.initialize(persisted, self.tw, 9999.)
        self.assertEqual(persisted['jump']['JP'], stored['JP'])  # reload resets clock only
        self.assertEqual(persisted['attr']['QINGGONG_VALUE'], state['attr']['QINGGONG_VALUE'])

    async def test_water_state_and_cancel_flight_preserve_jp_state_machine(self):
        await qinggong.handle_locked(self.world, self.p, qinggong.WATER, [0, 7])
        self.assertEqual(self.jump_root()['InWater'], 1)
        await qinggong.handle_locked(self.world, self.p, qinggong.WATER, [999999, 7])
        self.assertEqual(self.jump_root()['InWater'], 1)
        await qinggong.handle_locked(self.world, self.p, qinggong.WATER, [1])
        self.assertEqual(self.jump_root()['InWater'], 1)

        code = next(c for c in sorted(qinggong.STATES) if c & qinggong.START and c & qinggong.STAGE == 1)
        await self.jump(code)
        self.assertTrue(self.p.air.active)
        await qinggong.cancel_flight_locked(self.world, self.p, now=time.monotonic(), relocating=True)
        self.assertFalse(self.p.air.active)
        self.assertEqual(self.p.air.jump_state, 0)


if __name__ == '__main__':
    unittest.main()
