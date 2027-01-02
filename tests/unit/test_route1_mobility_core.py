"""Motion state container, JP cost and local-move rules without anti-cheat pullbacks."""
import math
import unittest
from unittest.mock import patch

from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import actions, movement, mounts, qinggong
from hjyy.services.combat import Cast
from hjyy.services.tw_data import TwData
from hjyy.sync.schema import View
from tests.unit import test_jinling_air as jinling
from tests.unit.test_school_skills_p1a import _character


class MobilityCore(unittest.IsolatedAsyncioTestCase):
    jump = jinling.JinlingAir.jump

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        jinling.JinlingAir.setUp(self)
        self.t = self.p.travel
        self.p.space_id = new_id()
        self.p.session.app.codec = IdCodec('base64')
        self.home.yaw = 0.
        self.home.position = (0., 0., 0.)

    def jump_root(self):
        return self.p.actor.properties.snapshot_root('jump', View.OWNER)

    def move(self, now, z, *, x=0., y=0., yaw=0., speed=0., **kwargs):
        body = self.p.actor.body
        body.position = self.t.check(body.position, (x, y, z), yaw, speed, now, player=self.p, **kwargs)
        body.yaw = yaw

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

    def test_destination_check_only_enforces_finite_bounds_and_yaw(self):
        xyz = (0., 0., 50.)
        self.assertEqual(self.t.check(self.home.position, xyz, 1.2, 99., 1.), xyz)
        self.assertEqual(self.t.remaining, self.t.limits.burst)
        for bad_xyz, bad_yaw in ((None, 0.), (math.nan, 0.), (math.inf, 0.), (0., math.nan)):
            if bad_xyz is None:
                continue
            with self.subTest(bad_xyz=bad_xyz, bad_yaw=bad_yaw):
                with self.assertRaises(movement.MoveError):
                    self.t.check(xyz, (bad_xyz, 0., 0.), bad_yaw, 0., 2., player=self.p)
        with self.assertRaises(movement.MoveError):
            self.t.check(xyz, (self.t.limits.maximum[0] + 1., 0., 0.), 0., 0., 2., player=self.p)
        with self.assertRaises(movement.MoveError):
            self.t.check(xyz, xyz, math.tau + .01, 0., 2., player=self.p)

    async def test_roll_cost_debits_once_for_matching_unpaid_roll_cast(self):
        self.cast(400, 1, 1.)
        self.assertIsNotNone(self.t.unpaid_roll(self.p, 1.))
        before = self.jump_root()['JP']
        await self.pay(1.01)
        after = self.jump_root()['JP']
        self.assertLess(after, before)
        self.assertIsNone(self.t.unpaid_roll(self.p, 1.02))
        await self.pay(1.02)
        self.assertEqual(self.jump_root()['JP'], after)

        # Clearing or replacing the active cast makes a later roll cost unmatched.
        self.cast(400, 2, 2.)
        self.p.combat.cast = None
        before = self.jump_root()['JP']
        await self.pay(2.01)
        self.assertEqual(self.jump_root()['JP'], before)

        # Another school roll id does not match school 4's 400 roll row.
        self.cast(400, 3, 3.)
        self.home.school = 1
        self.assertIsNone(self.t.unpaid_roll(self.p, 3.))
        await self.pay(3.01)
        self.assertEqual(self.jump_root()['JP'], before)

    async def test_roll_cost_rejects_zero_jp_without_marking_paid(self):
        self.cast(400, 1, 1.)
        before = self.jump_root()['JP']
        with patch.object(qinggong, 'current_jp', return_value=0.0):
            await self.pay(1.01)
        self.assertEqual(self.jump_root()['JP'], before)
        self.assertIsNotNone(self.t.unpaid_roll(self.p, 1.02))

    def test_skill_state_tracks_current_cast_and_clears_on_end_or_relocate(self):
        self.t.begin_skill(self.tw, self.p, 1.)
        self.assertIsNone(self.t._skill)
        cast = self.cast(407, 1, 1.)
        self.assertIsNotNone(self.t._skill)
        self.move(1.2, 200.)
        self.assertIs(self.t._skill.cast, cast)
        self.end(1.3)
        self.assertIsNone(self.t._skill)
        self.cast(400, 2, 2.)
        self.t.interrupt('navigation')
        self.assertIsNone(self.t._skill)
        self.assertFalse(self.t.local_moving)
        self.cast(400, 3, 3.)
        self.t.relocate(3.5, source=self.home.position, anchor=self.home.position)
        self.assertIsNone(self.t._skill)
        self.assertEqual(self.t.remaining, self.t.limits.burst)

    async def test_local_move_handler_toggles_flag_and_stops_run(self):
        from hjyy.entities.avatar_members import imp_story_navigation as nav
        self.assertEqual((nav.START, nav.STOP), ('start_local_move', 'stop_local_move'))
        session = self.p.session
        session.entity = self.p.actor.entity
        args = [session.app.codec.wire(self.p.space_id)]
        await nav.local_move(session, nav.START, args)
        self.assertTrue(self.t.local_moving)
        point = (10., 0., 20.)
        self.move(2., point[2], x=point[0])
        await nav.local_move(session, nav.STOP, [list(point), 1])
        self.assertFalse(self.t.local_moving)
        self.assertEqual(self.home.position, point)

    def test_swim_and_water_sprint_follow_the_published_rate(self):
        state = self.p.state
        state['jump']['InDeepWater'] = 1
        for mode, key in ((0, 'swim'), (1, 'water_crash')):
            state['move_data']['run_mode'] = mode
            mounts.apply_speed(state, mounts.speed_patch(self.tw, state))
            self.assertEqual(mounts.motion_limit(self.p, 1., self.home.position),
                             self.tw.get('move_speed', 1)[key])
        state['jump']['JP'] = 0.
        self.assertEqual(mounts.speed_patch(self.tw, state)['move_data']['speed'],
                         self.tw.get('move_speed', 1)['swim'])
