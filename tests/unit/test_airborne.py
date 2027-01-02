"""Airborne is a lightweight state container without parabola checks or ground rollback."""
import asyncio
from collections import Counter
from copy import deepcopy
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.services import actions, mounts, qinggong, world_traps
from hjyy.services.airborne import Airborne, save_position
from hjyy.services.movement import Limits, Motion, Travel
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.services.world import Space
from hjyy.storage.models import Character
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View
from tests.unit.test_school_skills_p1a import _World, _character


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


    async def test_ground_snapshot_save_position_periodic_and_guest_protection(self):
        body = Character(b'c' * 12, '轻功', 40, 4, 1, {}, 74, (10.0, 20.0, 30.0), 0.5, 1)
        self.player.actor.body = body
        self.player.session = SimpleNamespace(char=body)
        self.player.space_id = b'space-1'

        self.assertTrue(self.air.begin(self.player, 100.0))
        self.assertIsNotNone(self.air.last_ground_pose)
        # Multi-stage jump does not overwrite first pre-takeoff snapshot and returns False.
        body.position = (12.0, 25.0, 32.0)
        self.assertFalse(self.air.begin(self.player, 100.5))
        body.position = (40.0, 90.0, 50.0)
        body.yaw = -0.75
        self.air.contact(self.player, False, 100.6)  # airborne off ground

        gp = self.air.ground_pose(self.player)
        self.assertIsNot(gp, body)
        self.assertIsInstance(gp, Character)
        self.assertEqual(tuple(gp.position), (10.0, 20.0, 30.0))
        self.assertEqual(gp.yaw, 0.5)
        self.assertEqual(gp.spaceno, 74)
        gp.position = (0.0, 0.0, 0.0)  # mutating copy never touches snapshot
        self.assertEqual(self.air.last_ground_pose.position, (10.0, 20.0, 30.0))

        # Save position reads snapshot and never mutates live airborne XYZ.
        self.assertEqual(save_position(self.player), ((10.0, 20.0, 30.0), 0.5))
        self.assertEqual(body.position, (40.0, 90.0, 50.0))
        space = Space(number=74, id=b'space-1', occupants={body.id: body},
                      players={123: self.player})
        self.assertEqual(space.updates(), [(10.0, 20.0, 30.0, 0.5, body.id)])

        # nav_airborne also protects ground save snapshot even when not active.
        self.air.active = False
        self.air.on_land = True
        self.air.nav_airborne = True
        self.assertEqual(save_position(self.player), ((10.0, 20.0, 30.0), 0.5))
        self.assertFalse(world_traps.in_flight(self.player) and self.air.active)
        self.air.nav_airborne = False

        # Guest scene must never overwrite home scene char coordinates.
        home = Character(b'h' * 12, '轻功', 40, 4, 1, {}, 74, (11.0, 22.0, 33.0), 1.0, 1)
        guest = Character(b'g' * 12, '轻功', 40, 4, 1, {}, 2104, (500.0, 3.0, 500.0), 2.0, 1)
        self.player.actor.body = guest
        self.player.session.char = home
        self.air.active = True
        self.assertEqual(save_position(self.player), ((11.0, 22.0, 33.0), 1.0))
        self.assertEqual(home.position, (11.0, 22.0, 33.0))
        space_guest = Space(number=74, id=b'space-1', occupants={home.id: home},
                            players={123: self.player})
        self.assertEqual(space_guest.updates(), [(11.0, 22.0, 33.0, 1.0, home.id)])
        # Guest body remains excluded from home char overwrite even after landing.
        self.air.land(self.player, 200.0)
        self.assertIsNone(self.air.last_ground_pose)
        self.assertEqual(save_position(self.player), ((11.0, 22.0, 33.0), 1.0))
        # Same-scene non-airborne body saves its live position directly.
        self.player.actor.body = home
        home.position = (15.0, 22.0, 35.0)
        self.assertEqual(save_position(self.player), ((15.0, 22.0, 35.0), 1.0))

    async def test_pending_landing_receipt_out_of_order_and_stale_cleared(self):
        now = time.monotonic()
        self.body.position = (0.0, 10.0, 0.0)
        self.air.begin(self.player, now)
        self.body.position = (0.0, 30.0, 0.0)
        self.air.observe(self.player, now + 0.1)  # peak = 30
        # Ground contact RPC arrives before explicit Y descent frame: no drop yet.
        self.assertTrue(self.air.contact(self.player, True, now + 0.2))
        self.assertIsNone(self.travel.landing)
        # Late explicit Y frame supplies real landing height (30 -> 14 = 16m drop).
        self.body.position = (0.0, 14.0, 0.0)
        self.air.observe(self.player, now + 0.25)
        self.assertIsNotNone(self.travel.landing)
        self.assertAlmostEqual(self.travel.landing.height, 16.0, places=4)
        self.assertEqual(self.travel.landing.epoch, self.player.view.epoch)
        self.assertEqual(self.travel.landing.scene, 74)
        # Pending window settles only once: later lower Y does not rewrite receipt.
        self.body.position = (0.0, 5.0, 0.0)
        self.air.observe(self.player, now + 0.3)
        self.assertAlmostEqual(self.travel.landing.height, 16.0, places=4)

        # New takeoff and active teleport clear stale landing receipt.
        self.air.begin(self.player, now + 1.0)
        self.assertIsNone(self.travel.landing)
        self.travel.landing = None
        self.body.position = (0.0, 40.0, 0.0)
        self.air.begin(self.player, now + 1.0)
        self.air.observe(self.player, now + 1.1)
        self.body.position = (0.0, 12.0, 0.0)
        self.air.land(self.player, now + 1.2)
        self.assertIsNotNone(self.travel.landing)
        self.travel.relocate(now + 1.3, source=(0.0, 10.0, 0.0), anchor=(50.0, 0.0, 50.0))
        self.assertIsNone(self.travel.landing)
        # Zero-height normal landing also clears any previous landing.
        self.body.position = (0.0, 0.0, 0.0)
        self.air.begin(self.player, now + 2.0)
        self.air.observe(self.player, now + 2.05)
        self.assertTrue(self.air.land(self.player, now + 2.1))
        self.assertIsNone(self.travel.landing)

    async def test_begin_return_and_actions_notice_non_catalog_jump(self):
        now = time.monotonic()
        self.assertTrue(self.air.begin(self.player, now))
        self.assertFalse(self.air.begin(self.player, now + 0.1))
        self.air.land(self.player, now + 0.2)
        self.assertTrue(self.air.begin(self.player, now + 0.3))
        self.air.cancel(self.player, now + 0.4)

        body = Character(b'n' * 12, '轻功', 40, 4, 1, {}, 74, (0.0, 5.0, 0.0), 0.0, 1)
        session = SimpleNamespace(
            app=SimpleNamespace(config=SimpleNamespace(travel_checks=True, catalog_items=False)),
            entity=SimpleNamespace(guid=77), state='IN_GAME', frame_received_at=now + 1.0,
            log=Mock(),
        )
        activity = actions.Activity()
        player = SimpleNamespace(
            session=session, actor=SimpleNamespace(body=body, activity=activity),
            lock=asyncio.Lock(), pending=False, air=self.air, travel=self.travel,
            view=SimpleNamespace(epoch=1), combat=SimpleNamespace(),
        )
        self.air = Airborne()
        player.air = self.air
        session.app.world = SimpleNamespace(players={77: player})
        await actions.notice(session, actions.JUMP, [actions.TAKEOFF, [], 0.0])
        self.assertTrue(player.air.active)
        self.assertEqual(activity.kind, 'jump')
        self.assertEqual(body.position, (0.0, 5.0, 0.0))  # notice never moves or pulls back
        # Repeat takeoff while already active must not restart action sequence.
        seq = activity.seq
        await actions.notice(session, actions.JUMP, [actions.TAKEOFF, [], 0.0])
        self.assertEqual(activity.seq, seq)
        await actions.notice(session, actions.GROUND, [1])
        self.assertFalse(player.air.active)
        self.assertIsNone(activity.kind)

    def _real_props_player(self):
        tw = TwData.load()
        world = _World(tw)
        p = _character(tw, school=4, scene=7, level=40)
        qinggong.initialize(p.state, tw, time.time(), schema=CATALOG)
        mounts.initialize(p.state, tw, 7, time.time())
        body = Character(b'r' * 12, '轻功', 40, 4, 1, {}, 7, (3.0, 4.0, 5.0), 0.0, 1)
        p.actor.body = body
        p.session.char = body
        p.session.app.world = world
        p.session.app.counters = Counter()
        p.session.reply = AsyncMock()
        p.actor.activity = actions.Activity()
        p.air = Airborne()
        p.travel = Travel.start(Limits((-500,) * 3, (500,) * 3, 14, 4), 0.0)
        roots = {k: deepcopy(p.state[k]) for k in ('attr', 'jump', 'mount')}
        p.actor.properties = Properties(p.guid, CATALOG, LIVE_VERSION, roots, entity_id=body.id)
        world.players[p.guid] = p
        world.change_locked = AsyncMock(side_effect=AssertionError('hot SQL write forbidden'))
        return tw, world, p

    async def test_timeout_recover_cancel_jumpend_once_and_jp_rate_no_sql(self):
        tw, world, p = self._real_props_player()
        jend = sync_event('JumpEnd')
        count = lambda: sum(1 for ev, _ in p.synced if ev == jend)
        attrs = p.actor.properties.snapshot_root('attr', View.OWNER)
        normal_rate = qinggong.resume_speed(tw, 4, attrs, 0, p.combat.in_battle)

        # 1) Pure airborne timeout keeps long glide and settles once without touching XYZ.
        now = time.monotonic()
        self.assertTrue(p.air.begin(p, now))
        p.air.jump_state = 401
        p.air.glide_until = now + 60.0
        p.air.deadline = now - 1
        p.air.nav_airborne = True
        self.assertFalse(await p.air.tick(p, now))  # glide_until still active
        p.air.glide_until = 0.0
        async with p.lock:
            self.assertTrue(await p.air.tick(p, now))
            self.assertFalse(p.air.active)
            self.assertTrue(p.air.on_land)
            self.assertEqual(p.air.jump_state, 0)
            self.assertFalse(p.air.nav_airborne)
            self.assertEqual(tuple(p.actor.body.position), (3.0, 4.0, 5.0))
            self.assertEqual(count(), 1)
            rate = p.actor.properties.snapshot_root('jump', View.OWNER)['JP_resume_speed']
            self.assertEqual(rate, normal_rate)
            # Repeated tick / explicit cancel after timeout never re-broadcasts JumpEnd.
            await qinggong.tick_locked(world, p, now + 1.0, interrupted=True, realtime=True)
            self.assertFalse(await p.air.tick(p, now + 1.0))
            self.assertEqual(count(), 1)
        world.change_locked.assert_not_awaited()

        # 2) Sync cancel remembers ended jump; qinggong settlement emits exactly one JumpEnd.
        self.assertTrue(p.air.begin(p, now + 2.0))
        p.air.jump_state = 337
        self.assertTrue(p.air.cancel(p, now + 2.1))
        self.assertFalse(p.air.cancel(p, now + 2.2))
        async with p.lock:
            await qinggong.tick_locked(world, p, now + 2.1, interrupted=True, realtime=True)
            self.assertEqual(count(), 2)
            await qinggong.tick_locked(world, p, now + 2.2, interrupted=True, realtime=True)
            self.assertEqual(count(), 2)

        # 3) recover settles JumpEnd + JP rate in memory and never SQL-writes position.
        self.assertTrue(p.air.begin(p, now + 3.0))
        p.air.jump_state = 305
        async with p.lock:
            self.assertTrue(await p.air.recover(p, now + 3.1, 'test_cancel'))
            self.assertFalse(await p.air.recover(p, now + 3.2, 'test_cancel'))
        self.assertEqual(count(), 3)
        self.assertEqual(tuple(p.actor.body.position), (3.0, 4.0, 5.0))
        world.change_locked.assert_not_awaited()

if __name__ == '__main__':
    unittest.main()
