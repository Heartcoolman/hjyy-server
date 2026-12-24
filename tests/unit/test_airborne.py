"""Ground confirmation never consumes a client-proposed landing point."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from hjyy.services.airborne import Airborne, FLIGHT_TIMEOUT
from hjyy.services.movement import Limits, MoveError, Travel
from hjyy.services.visibility import Actor
from hjyy.storage.models import Character


class AirborneTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Character(b'1' * 12, '地面', 1, 1, 1, {}, 74, (3., 2., 1.), 0.7, 1)
        self.actor = Actor(None, None, self.home)
        self.air = Airborne()
        travel = Travel.start(Limits((-50, -50, -50), (50, 50, 50), 10, 4), 1)
        self.player = SimpleNamespace(actor=self.actor, travel=travel, pending=False,
                                      session=SimpleNamespace(char=self.home, log=Mock(), conn=Mock(),
                                                              reply=AsyncMock()))

    def sample(self, when, x, y):
        self.actor.body.position, self.actor.body.yaw = (x, y, 1.), 1.75
        return self.air.observe(self.player, when)

    def test_drop_final_sample_after_ground_notice_is_vertical_and_single_use(self):
        # Reproduce the observed 67.525 -> 62.647 m descent relative to takeoff.
        air, p = self.air, self.player
        air.begin(p, 1)
        air.on_land = False
        self.sample(1.3, 3., 2. + 4.878)
        air.land(p, 1.4)
        ground = self.home.position
        self.assertEqual(air.check(p, ground, 1.5), 0.)
        air.confirm_drop()
        self.assertEqual(air.check(p, ground, 1.5), 0.)
        air.on_land = True
        for pos in ((3.1, 2., 1.), (3., 1.7, 1.), (3., 3., 1.)):
            self.assertEqual(air.check(p, pos, 1.5), 0.)
        self.assertEqual(air.check(p, ground, air.deadline), 0.)
        extra = air.check(p, ground, 1.5)
        old = self.actor.body.position
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            p.travel.check(old, ground, 0., 0., 1.5)
        p.travel.check(old, ground, 0., 0., 1.5, vertical_return=extra)
        self.assertEqual(p.travel.remaining, 0.)
        self.assertFalse(self.sample(1.5, 3., 2.))
        self.assertEqual(air.check(p, (3., 1.99, 1.), 1.55), 0.)
        self.assertTrue(self.sample(1.6, 3., 2.))
        self.assertIs(self.actor.body, self.home)

    def test_vertical_return_stays_ground_bound_and_cannot_fund_horizontal_motion(self):
        travel = self.player.travel

        def check(when, y, *, x=3., speed=0.):
            old, pos = self.actor.body.position, (x, y, 1.)
            extra = self.air.check(self.player, pos, when)
            travel.check(old, pos, 0., speed, when, vertical_return=extra)
            return self.sample(when, x, y)

        self.air.begin(self.player, 1.)
        check(1.4, 6.)
        self.air.start_standing_return(1.4)
        for when, y in ((1.8, 10.), (2.2, 14.), (2.51, 17.), (2.66, 15.5),
                        (2.8, 13.5), (2.95, 11.)):
            self.assertFalse(check(when, y))
        before = travel.updated, travel.remaining
        for when, y, kw, reason in (
                (3.1, 7.25, {'speed': 11}, 'speed_range'),
                (3.1, -51., {}, 'outside_test_area'),
                (3.1, 7.25, {'x': 3.01}, 'distance_limit'),
                (3.1, 14., {}, 'distance_limit'),
                (2.95, 7.25, {}, 'distance_limit'),
                (3.1, 2., {}, 'distance_limit'),
                (3.5, 2., {}, 'distance_limit')):
            with self.assertRaisesRegex(MoveError, reason):
                check(when, y, **kw)
            self.assertEqual((travel.updated, travel.remaining), before)
        self.assertFalse(check(3.11, 7.25))
        self.assertEqual(travel.remaining, 0.)
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            check(3.11, 7.25, x=3.01)
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            check(3.4, 1.75)  # No credit below the original ground.
        self.assertFalse(self.air.land(self.player, 3.35))
        self.assertFalse(check(3.4, 2.))
        self.assertTrue(check(3.45, 2.))
        self.assertIs(self.actor.body, self.home)

    def test_early_end_waits_for_two_near_ground_samples(self):
        self.assertTrue(self.air.begin(self.player, 1))
        self.assertIsNot(self.actor.body, self.home)
        self.assertFalse(self.sample(1.25, 3, 4.6))
        self.assertFalse(self.air.land(self.player, 1.45))
        # The apex can look stable. Repeated high samples must stay transient.
        self.assertFalse(self.sample(1.47, 3, 4.6))
        self.assertFalse(self.sample(1.48, 3, 4.6))
        self.assertFalse(self.sample(1.55, 3, 2.01))
        self.assertEqual((self.home.position, self.home.yaw), ((3., 2., 1.), 0.7))
        self.assertTrue(self.sample(1.58, 3, 2.003))
        self.assertIs(self.actor.body, self.home)
        self.assertEqual((self.home.position, self.home.yaw), ((3., 2.003, 1.), 1.75))
        self.assertFalse(self.air.land(self.player, 1.59))

    def test_ground_samples_may_arrive_first_and_must_be_consecutive(self):
        self.air.begin(self.player, 1)
        self.sample(1.25, 3, 4.3)
        self.sample(1.50, 4, 2.09)
        self.sample(1.52, 4, 2.03)
        self.sample(1.55, 4, 2.95)
        self.sample(1.61, 4, 2.30)
        self.assertFalse(self.air.land(self.player, 1.63))
        self.assertFalse(self.sample(1.66, 4, 2.10))
        self.assertTrue(self.sample(1.70, 4, 2.11))
        self.air.begin(self.player, 3)
        self.sample(3.25, 4, 4.71)
        self.sample(3.64, 4, 2.11)
        self.sample(3.68, 4, 2.11)
        self.assertTrue(self.air.active)
        self.assertTrue(self.air.land(self.player, 3.7))
        self.assertIs(self.actor.body, self.home)

    def test_duplicate_start_and_idle_ground_do_not_replace_anchor_or_restart_timer(self):
        self.assertFalse(self.air.land(self.player, 0))
        self.player.pending = True
        self.assertFalse(self.air.begin(self.player, 0))
        self.player.pending = False
        self.player.travel, original = None, self.player.travel
        self.assertFalse(self.air.begin(self.player, 0))
        self.player.travel = original
        self.air.begin(self.player, 1)
        self.sample(1.01, 3, 2)
        self.sample(1.02, 3, 2)
        self.assertFalse(self.air.land(self.player, 1.03))
        self.sample(1.5, 3, 4.65)
        self.assertFalse(self.air.begin(self.player, 2))
        self.assertEqual(self.air.deadline, 1 + FLIGHT_TIMEOUT)
        self.assertTrue(self.air.cancel(self.player, 2.5))
        self.assertIs(self.actor.body, self.home)
        self.assertEqual(self.actor.pose, (3., 2., 1., 0.7))
        self.assertFalse(self.air.cancel(self.player, 2.6))

    def test_guest_landing_and_cancel_do_not_replace_home(self):
        guest = replace(self.home, spaceno=2104, position=(9., 11., 3.))
        self.actor.body = guest
        self.air.begin(self.player, 1)
        self.sample(1.24, 9, 13.6)
        self.air.land(self.player, 1.61)
        self.sample(1.62, 9, 11)
        self.assertTrue(self.sample(1.65, 9, 11))
        self.assertIs(self.actor.body, guest)
        self.assertEqual(guest.position, (9, 11, 1.))
        self.air.begin(self.player, 2)
        self.actor.body.level = 3
        self.sample(2.2, 9, 13)
        self.assertTrue(self.air.cancel(self.player, 2.3))
        self.assertIs(self.actor.body, guest)
        self.assertEqual((guest.position, guest.level), ((9, 11, 1.), 3))
        self.assertEqual((self.home.spaceno, self.home.position), (74, (3., 2., 1.)))

    async def test_timeout_restores_ground_once_and_blocks_late_height(self):
        self.air.begin(self.player, 1)
        deadline = self.air.deadline
        self.assertGreaterEqual(deadline - 1, 3)
        self.sample(1.25, 3, 4.65)
        self.actor.set_speed(8, deadline - 0.1)
        self.assertFalse(await self.air.tick(self.player, deadline - 0.001))
        self.assertTrue(await self.air.tick(self.player, deadline))
        self.assertFalse(await self.air.tick(self.player, deadline + 0.5))
        self.assertIs(self.actor.body, self.home)
        self.assertEqual(self.actor.motion(deadline), (3., 2., 1., 0.7, 0.0))
        self.player.session.reply.assert_awaited_once_with('on_transform_updated', [3., 2., 1.], 0.7)
        with self.assertRaisesRegex(MoveError, 'stale_airborne_position'):
            self.air.check(self.player, (3, 4.65, 1), deadline + 0.5)
        self.air.check(self.player, (3.3, 2, 1), deadline + 0.5)
        self.air.begin(self.player, deadline + 0.6)
        self.air.check(self.player, (3, 4.65, 1), deadline + 0.7)

    async def test_cancel_is_durable_if_owner_correction_fails(self):
        self.air.begin(self.player, 1)
        self.sample(1.25, 3, 4.65)
        self.player.session.reply.side_effect = ConnectionError
        with self.assertRaises(ConnectionError):
            await self.air.recover(self.player, 1.3, 'interrupted')
        self.player.session.conn.abort.assert_called_once_with()
        self.assertFalse(self.air.active)
        self.assertIs(self.actor.body, self.home)
        self.assertEqual(self.actor.pose, (3., 2., 1., 0.7))
