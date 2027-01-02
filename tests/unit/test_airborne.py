"""Airborne is a lightweight state container without parabola checks or ground rollback."""
import time
from types import SimpleNamespace
import unittest

from hjyy.services.airborne import Airborne
from hjyy.services.movement import Limits, Motion, Travel


class AirborneState(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.body = SimpleNamespace(position=(0.0, 10.0, 0.0), yaw=0.0, spaceno=74, school=4, body_type=1)
        self.travel = Travel.start(Limits((-1000,) * 3, (1000,) * 3, 14, 4), 0.0)
        self.player = SimpleNamespace(
            actor=SimpleNamespace(body=self.body, stop_run=lambda *a, **k: None),
            travel=self.travel, view=SimpleNamespace(epoch=1), pending=False,
            session=SimpleNamespace(), story_movie=None,
        )
        self.air = Airborne()
        self.player.air = self.air

    async def test_jump_observe_and_land_never_reject_or_restore_ground_position(self):
        now = time.monotonic()
        self.air.begin(self.player, now)
        self.air.jump_state = 403
        self.assertTrue(self.air.active)
        self.assertEqual(self.air.mode(self.player, now), Motion.FREE_JUMP)
        for pos in ((500.0, 900.0, -500.0), (0.0, -400.0, 0.0), (50.0, 25.0, 60.0)):
            self.body.position = pos
            self.assertFalse(self.air.observe(self.player, now + 0.01))
            self.assertEqual(self.body.position, pos)
        self.body.position = (50.0, 12.0, 60.0)
        self.assertTrue(self.air.land(self.player, now + 1.0))
        self.assertFalse(self.air.active)
        self.assertEqual(self.air.jump_state, 0)
        self.assertTrue(self.air.on_land)
        self.assertEqual(self.air.mode(self.player, now + 1.1), Motion.GROUND)
        self.assertEqual(self.body.position, (50.0, 12.0, 60.0))
        self.assertIsNotNone(self.travel.landing)
        self.assertEqual(self.travel.landing.scene, 74)
        self.assertAlmostEqual(self.travel.landing.height, 900.0 - 12.0, places=1)

    async def test_recover_cancel_and_contact_keep_current_client_position(self):
        now = time.monotonic()
        self.air.begin(self.player, now)
        self.air.jump_state = 401
        self.body.position = (30.0, 40.0, 50.0)
        self.assertTrue(await self.air.recover(self.player, now + 0.1, 'mount_forbidden'))
        self.assertFalse(self.air.active)
        self.assertEqual(self.air.jump_state, 0)
        self.assertEqual(self.body.position, (30.0, 40.0, 50.0))
        self.air.begin(self.player, now)
        self.air.jump_state = 402
        self.assertTrue(self.air.cancel(self.player, now + 0.2))
        self.assertFalse(self.air.active)
        self.assertEqual(self.air.jump_state, 0)
        self.assertEqual(self.body.position, (30.0, 40.0, 50.0))
        self.air.on_land = False
        self.air.contact(self.player, 1, now + 0.3)
        self.assertTrue(self.air.on_land)

    async def test_cutscene_playback_controls_mode_and_expires(self):
        now = time.monotonic()
        self.air.play(self.player, 9, b'cb', now, flow=None)
        self.player.story_movie = SimpleNamespace(number=9, client_id=b'cb', epoch=1)
        self.assertEqual(self.air.mode(self.player, now), Motion.CUTSCENE)
        expired = self.air.expire_playback(self.player, now + 1000.0)
        self.assertIsNone(self.player.air.playback)
        self.assertEqual(self.air.mode(self.player, now + 1000.1), Motion.GROUND)
        self.assertEqual(expired.number, 9)


if __name__ == '__main__':
    unittest.main()
