"""Qinggong keeps JP stamina, water and mount rules while dropping movement rejection."""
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
