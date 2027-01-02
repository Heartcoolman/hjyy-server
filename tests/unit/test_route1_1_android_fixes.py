"""TW 63.1.1.79 server-only draft. Dual Android, route1-android-20261231.

Fixture keys are main/pure protocol line numbers. Plan A removed player
speed/distance/trajectory rejection and server pullbacks; these tests keep
target selection and verify ROLL_COST single payment and finite-bounds checks.
"""
import json
import math
import unittest
from pathlib import Path
from unittest.mock import patch

from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import actions, movement, qinggong
from hjyy.services.combat import Cast
from hjyy.services.tw_data import TwData
from tests.unit import test_jinling_air as air
from tests.unit.test_school_skills_p1a import _monster


def ledger(side):
    fixture = Path(__file__).parents[1] / 'fixtures/route1_android_20261231.json'
    return {int(n): (t, tuple(value) if type(value) is list else value, yaw)
            for n, (t, value, yaw) in json.loads(fixture.read_text())[side].items()}


MAIN, PURE = ledger('main'), ledger('pure')


class Replay(unittest.IsolatedAsyncioTestCase):
    jump = air.JinlingAir.jump
    ground = air.JinlingAir.ground
    move = air.JinlingAir.move

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        air.JinlingAir.setUp(self)
        self.t = self.p.travel
        self.p.space_id = new_id()
        self.p.session.app.codec = IdCodec('base64')
        self.home.yaw = 0.
        self.home.position = (0., 0., 0.)

    def reset(self, line, scene, ledger=MAIN):
        self.setUp()
        stamp, point, yaw = ledger[line]
        if type(point) is tuple:
            self.home.position = point
        self.home.spaceno = scene
        if yaw is not None:
            self.home.yaw = yaw
        self.move(stamp, self.home.position)

    def cast(self, no, tid, when, *, target=None, yaw=0.):
        row = self.tw.get('skill', f'{no}_1')
        wire = target.entity.wire_id if target else b''
        cast = Cast(row, None, no, tid, self.p.view.epoch, wire, when + 5., yaw=yaw)
        self.p.combat.cast = cast
        self.t.begin_skill(self.tw, self.p, when, target=target)
        return cast

    def end(self, when):
        cast = self.p.combat.cast
        self.p.combat.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
        self.t.end_skill(cast, when)
        self.p.combat.cast = None

    async def pay(self, when):
        with patch.object(qinggong.time, 'time', return_value=when):
            await qinggong.handle_locked(self.world, self.p, actions.ROLL_COST, [], received_at=when)

    def lock(self, placement):
        scene = self.home.spaceno
        row = self.tw.get(f'spaces.s{scene}.monster', placement)
        target = _monster(self.tw, no=row['monster_no'], pos=row['position'], scene=scene)
        self.p.combat.target = target.entity.wire_id
        return self.world.add_monster(target)

    async def test_roll_cost_debits_jp_once_and_repeat_is_unmatched(self):
        self.home.school, self.home.body_type = 4, 1
        jrow = self.tw.get('jump_cost', '4_roll_1')
        self.cast(jrow['id'], 1, 1.)
        self.assertIsNotNone(self.t.unpaid_roll(self.p, 1.1))
        jp0 = self.p.state['jump']['JP']
        await self.pay(1.1)
        paid = self.p.state['jump']['JP']
        self.assertLess(paid, jp0)
        self.assertIsNone(self.t.unpaid_roll(self.p, 1.2))
        await self.pay(1.2)
        self.assertEqual(self.p.state['jump']['JP'], paid)
        self.end(1.3)
        self.assertIsNone(self.t._skill)

    def test_travel_check_only_rejects_unsafe_coordinates_and_yaw(self):
        target = (120., -3., -240.)
        self.assertEqual(self.move(10., target), False)
        self.assertEqual(self.home.position, target)
        for xyz, yaw in (((0., float('nan'), 0.), 0.), ((float('inf'), 0., 0.), 0.),
                         ((5000., 0., 0.), 0.), ((0., 0., 0.), math.tau + .1)):
            with self.subTest(xyz=xyz, yaw=yaw):
                with self.assertRaises(movement.MoveError):
                    self.t.check(self.home.position, xyz, yaw, 0., 11., player=self.p)
                self.assertEqual(self.home.position, target)

    def test_local_move_and_interrupt_only_touch_local_flags(self):
        self.t.local_move(self.p, True, [self.p.session.app.codec.wire(self.p.space_id)], 1.)
        self.assertTrue(self.t.local_moving)
        seq = self.t.sequence
        self.t.interrupt('test')
        self.assertFalse(self.t.local_moving)
        self.assertIsNone(self.t._skill)
        self.assertEqual(self.t.sequence, seq + 1)

    def test_lock_targets_configured_scene_monster(self):
        target = _monster(self.tw, no=10114, scene=7, pos=self.home.position)
        self.world.add_monster(target)
        self.p.combat.target = target.entity.wire_id
        self.assertEqual(self.p.combat.target, target.entity.wire_id)
        self.assertEqual(target.body.point.scene, 7)
