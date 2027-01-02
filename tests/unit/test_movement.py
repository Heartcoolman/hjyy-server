"""Movement limits keep finite bounds while travel distance/wall checks and pullbacks are gone."""
import asyncio
from collections import Counter
from dataclasses import replace
import math
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.entities.avatar_members import imp_local_queries, imp_movement, imp_story_navigation
from hjyy.services import movement, world_traps
from hjyy.services.tw_contracts import sync_event
from hjyy.services.airborne import Airborne
from hjyy.services.movement import Limits, MoveError, Playback, Travel
from hjyy.storage.models import Character


LIMITS = Limits((-500.0, -100.0, -500.0), (500.0, 200.0, 500.0), 14.0, 4.0)


def frame(entityid, xyz=(0.0, 0.0, 0.0), yaw=0.5, *, speed=None, direction_only=False):
    info = pb.PositionInfo()
    if not direction_only:
        info.pos.x, info.pos.y, info.pos.z = xyz
    info.dir.yaw = yaw
    if speed is not None:
        info.speed = speed
    return pb.ForwardPosInfo(entityid=entityid, pos=info)


class MovementCore(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entity = SimpleNamespace(wire_id=b'entity-1', guid=123, id=b'entity-1')
        self.body = Character(b'body-1234', '轻功', 40, 4, 1, {}, 74, (0.0, 0.0, 0.0), 0.0, 1)
        self.space = SimpleNamespace(occupants={self.body.id: self.body})
        self.config = SimpleNamespace(catalog_items=False, auto_chapter=False)
        self.session = SimpleNamespace(
            app=SimpleNamespace(space=self.space, config=self.config, counters=Counter(),
                                gaps=Mock()),
            entity=self.entity, char=self.body, state='IN_GAME',
            reply=AsyncMock(), log=Mock(), move_count=0, last_move_stamp=None,
            frame_received_at=None,
        )
        self.session.app.gaps.record = Mock()
        self.player = SimpleNamespace(
            session=self.session, actor=SimpleNamespace(
                body=self.body, guid=self.entity.guid,
                set_speed=Mock(), moved_without_speed=Mock(), stop_run=Mock(),
                activity=SimpleNamespace(finish=Mock()),
            ),
            lock=asyncio.Lock(), pending=False, arrival_deadline=0.0,
            retained_transfer=False, transfer_started=0.0,
            air=Airborne(), travel=Travel.start(LIMITS, time.monotonic()),
            view=SimpleNamespace(collection=SimpleNamespace(observe=Mock()), epoch=1),
            combat=SimpleNamespace(forbid_move=False),
        )
        self.visits = SimpleNamespace(
            expire_locked=AsyncMock(return_value=False),
            confirm_arrival_locked=AsyncMock(return_value=True),
            position_triggers_locked=AsyncMock(),
        )
        self.world = SimpleNamespace(players={self.entity.guid: self.player}, visits=self.visits)
        self.session.app.world = self.world

    async def send(self, xyz, yaw=0.5, **kwargs):
        msg = frame(self.entity.wire_id, xyz, yaw, **kwargs)
        await player_avatar.move(self.session, msg)

    async def test_large_span_height_qinggong_riding_and_combat_control_accepted(self):
        for target in ((80.0, 45.0, -60.0), (-220.0, -30.0, 190.0), (490.0, 150.0, -490.0)):
            await self.send(target, speed=999.0)
            self.assertEqual(self.body.position, target)
        # combat_control / fixed-point flags no longer reject or pull the client back.
        self.player.combat.forbid_move = True
        await self.send((100.0, 120.0, 100.0), speed=80.0)
        self.assertEqual(self.body.position, (100.0, 120.0, 100.0))
        self.session.reply.assert_not_awaited()
        self.assertEqual(self.session.app.counters['position_corrections'], 0)
        self.assertEqual(self.session.app.counters['rejected_moves'], 0)
        self.assertFalse(hasattr(movement, 'blocked_segment'))
        self.assertFalse(hasattr(Travel, 'record_rejection'))

    async def test_nonfinite_yaw_and_world_bounds_rejected_without_pullback(self):
        for bad in ((math.nan, 0.0, 0.0), (0.0, math.inf, 0.0), (-math.inf, 0.0, 0.0),
                    (600.0, 0.0, 0.0), (0.0, -500.0, 0.0)):
            await self.send(bad)
            self.assertEqual(self.body.position, (0.0, 0.0, 0.0))
        for yaw in (math.nan, math.inf, 7.0):
            await self.send((10.0, 0.0, 10.0), yaw=yaw)
            self.assertEqual(self.body.position, (0.0, 0.0, 0.0))
            self.assertEqual(self.body.yaw, 0.0)
        for bad in ((True, 0.0, 0.0), ('1', 0.0, 0.0), (float('nan'), 0.0, 0.0)):
            with self.assertRaises(MoveError):
                self.player.travel.check(self.body.position, bad, 0.0)
        self.session.reply.assert_not_awaited()
        self.assertEqual(self.session.app.counters['position_corrections'], 0)

    async def test_previous_scene_and_wrong_session_safely_ignored(self):
        now = time.monotonic()
        self.player.transfer_started = now
        self.session.frame_received_at = now - 1.0
        await self.send((50.0, 10.0, 50.0))
        self.assertEqual(self.body.position, (0.0, 0.0, 0.0))
        self.session.frame_received_at = None
        self.session.state = 'CLOSING'
        await self.send((50.0, 10.0, 50.0))
        self.assertEqual(self.body.position, (0.0, 0.0, 0.0))
        self.session.state = 'IN_GAME'
        wrong = frame(b'other-wire', (50.0, 10.0, 50.0))
        await player_avatar.move(self.session, wrong)
        self.assertEqual(self.body.position, (0.0, 0.0, 0.0))
        self.session.reply.assert_not_awaited()

    async def test_cutscene_pose_kept_finite_but_never_moves_actor_or_fires_traps(self):
        now = time.monotonic()
        playback = Playback(7, b'cb', 1, now + 60.0, flow=None)
        self.player.air.playback = playback
        self.player.story_movie = SimpleNamespace(number=7, client_id=b'cb')
        self.config.catalog_items = True
        self.assertEqual(self.player.air.mode(self.player, now), movement.Motion.CUTSCENE)
        await self.send((100.0, 50.0, 100.0))
        self.assertEqual(self.body.position, (0.0, 0.0, 0.0))
        self.visits.position_triggers_locked.assert_not_awaited()
        playback.close(self.player)
        self.assertIsNone(self.player.air.playback)
        self.assertEqual(self.player.air.mode(self.player, now), movement.Motion.GROUND)

    async def test_pending_arrival_confirm_expire_and_direction_only_frame(self):
        self.player.pending = True
        self.player.arrival_deadline = time.monotonic() + 30.0

        async def confirm(player, now):
            player.pending = False
            return True

        self.visits.confirm_arrival_locked.side_effect = confirm
        await self.send((0.0, 0.0, 0.0), direction_only=True)
        self.visits.confirm_arrival_locked.assert_not_awaited()
        await self.send((25.0, 3.0, -15.0), speed=120.0)
        self.assertEqual(self.body.position, (25.0, 3.0, -15.0))
        self.assertFalse(self.player.pending)

        self.player.pending = True
        self.player.arrival_deadline = time.monotonic() + 30.0
        self.visits.expire_locked.return_value = True
        await self.send((40.0, 0.0, 40.0))
        self.assertEqual(self.body.position, (25.0, 3.0, -15.0))
        self.session.reply.assert_not_awaited()

    async def test_position_triggers_and_aoi_speed_still_run_on_ground(self):
        self.config.catalog_items = True
        with patch.object(player_avatar.p10_scene, 'observe') as observe:
            await self.send((3.0, 4.0, 5.0), speed=0.0)
        observe.assert_called_once()
        self.visits.position_triggers_locked.assert_awaited_once()
        self.player.actor.set_speed.assert_called_once()

    async def test_apply_local_pose_still_notifies_owner_and_airborne_never_rolls_back(self):
        body_before = (10.0, 20.0, 30.0)
        self.body.position = body_before
        self.player.air.begin(self.player, time.monotonic())
        with patch('hjyy.services.qinggong.cancel_flight_locked', AsyncMock()):
            async with self.player.lock:
                await player_avatar.apply_local_pose_locked(
                    self.world, self.player, (40.0, 50.0, 60.0), 1.0, time.monotonic(),
                    notify_self=True, source='test_teleport')
        self.assertEqual(self.body.position, (40.0, 50.0, 60.0))
        self.session.reply.assert_awaited_once_with('on_transform_updated', [40.0, 50.0, 60.0], 1.0)

    async def test_loading_completed_sends_one_light_spawn_hint_without_correction_counter(self):
        self.player.pending = True
        self.player.retained_transfer = False
        self.player.arrival_deadline = time.monotonic() + 30.0
        self.body.position = (12.0, 3.0, 34.0)
        for _ in range(2):
            await imp_movement.loading(self.session, 'loading_completed', [{}])
        self.session.reply.assert_awaited_once_with(
            'on_transform_updated', [12.0, 3.0, 34.0], self.body.yaw)
        self.assertTrue(self.player.travel.loading_hint_seen)
        self.assertTrue(self.player.pending)
        self.assertEqual(self.session.app.counters['position_corrections'], 0)


    async def test_same_map_relocation_handoff_drops_stale_packets_without_pullback(self):
        source = (10.0, 0.0, 0.0)
        anchor = (60.0, 0.0, 0.0)
        self.body.position = source
        self.player.travel.relocate(time.monotonic(), source=source, anchor=anchor)
        self.body.position = anchor

        # Boundary frame_time == relocation_sent_at must be discarded silently.
        self.session.frame_received_at = self.player.travel.relocation_sent_at
        await self.send(source)
        self.assertEqual(self.body.position, anchor)
        # Late source echo near source (also read after relocation_sent_at).
        self.session.frame_received_at = None
        await self.send((10.05, 0.0, -0.05))
        self.assertEqual(self.body.position, anchor)
        self.assertEqual(self.session.app.counters['rejected_moves'], 0)
        self.assertEqual(self.session.app.counters['position_corrections'], 0)
        self.session.reply.assert_not_awaited()
        events = [c.kwargs.get('event') for c in self.session.log.call_args_list]
        self.assertIn('relocation_discarded', events)

        # Non-source fresh position releases handoff and subsequent moves are free.
        await self.send((65.0, 0.0, 1.0))
        self.assertEqual(self.body.position, (65.0, 0.0, 1.0))
        self.assertIsNone(self.player.travel.relocation_source)
        await self.send(source)
        self.assertEqual(self.body.position, source)

        # await_confirmation=False passenger follow keeps original semantics.
        self.player.travel.relocate(time.monotonic(), source=source, anchor=anchor,
                                    await_confirmation=False)
        self.assertEqual(self.player.travel.relocation_sent_at, 0.0)
        self.body.position = anchor
        await self.send(source)
        self.assertEqual(self.body.position, source)
        self.assertEqual(self.session.app.counters['rejected_moves'], 0)

    async def test_cross_map_transfer_drops_old_frames_and_source_echo_silently(self):
        now = time.monotonic()
        anchor = (100.0, 2.0, 100.0)
        self.body.position = anchor
        self.player.transfer_started = now
        self.player.pending = True
        self.player.retained_transfer = False
        self.player.travel.transfer_source = (0.0, 0.0, 0.0)

        self.session.frame_received_at = now  # == transfer_started boundary
        await self.send((2.0, 0.0, 2.0))
        self.assertEqual(self.body.position, anchor)

        self.session.frame_received_at = now + 1.0  # late old-source echo after send
        await self.send((0.2, 0.0, 0.3))
        self.assertEqual(self.body.position, anchor)
        self.assertEqual(self.session.app.counters['rejected_moves'], 0)
        self.assertEqual(self.session.app.counters['position_corrections'], 0)
        self.session.reply.assert_not_awaited()
        events = [c.kwargs.get('event') for c in self.session.log.call_args_list]
        self.assertIn('previous_scene_discarded', events)

        # retained_transfer keeps its own arrival flow (not filtered as old source).
        self.player.retained_transfer = True
        await self.send((0.2, 0.0, 0.3))
        for got, want in zip(self.body.position, (0.2, 0.0, 0.3)):
            self.assertAlmostEqual(got, want, places=5)

        self.player.retained_transfer = False
        self.player.pending = False
        await self.send((102.0, 2.0, 101.0))
        self.assertEqual(self.body.position, (102.0, 2.0, 101.0))

    async def test_wrong_session_body_id_mismatch_and_guest_body_instance(self):
        # Different actor.body instance is fine for visits only if body.id == char.id.
        self.player.actor.body = replace(self.body, id=b'other-character')
        await self.send((5.0, 1.0, 5.0))
        self.assertEqual(self.body.position, (0.0, 0.0, 0.0))
        self.assertEqual(self.session.app.counters['rejected_moves'], 1)
        self.assertEqual(self.session.app.counters['position_corrections'], 0)

        guest_body = replace(self.body, position=(3.0, 0.0, 3.0))
        self.player.actor.body = guest_body
        await self.send((8.0, 0.0, 8.0))
        self.assertEqual(guest_body.position, (8.0, 0.0, 8.0))
        self.assertEqual(self.session.app.counters['rejected_moves'], 1)

    async def test_jump_des_nav_airborne_lifecycle_traps_and_field_constraints(self):
        event = sync_event('JumpDes')
        self.player.combat.dead = False
        self.player.actor.sync = Mock()
        self.player.travel.local_move(self.player, True, None, time.monotonic())
        good = {'graph': b'g', 'flag': 7, 'anim_name': b'anim', 'dest': [999.5, 123.25, -450.75]}

        # Invalid payloads never broadcast and never set nav_airborne.
        bad_payloads = [
            dict(good, flag=True),                    # bool must not pass int check
            dict(good, flag='1'),
            dict(good, graph=b'x' * 257),             # overlong graph
            dict(good, anim_name='y' * 257),          # overlong anim_name
            dict(good, extra=1),                      # extra key
            {'graph': b'g', 'flag': 1, 'anim_name': b'a'},  # missing dest
        ]
        for bad in bad_payloads:
            await imp_local_queries._publish(self.session, event, bad)
        self.player.actor.sync.assert_not_called()
        self.assertFalse(self.player.air.nav_airborne)

        # Valid JumpDes during local_moving marks nav_airborne and skips ground traps.
        await imp_local_queries._publish(self.session, event, good)
        self.assertTrue(self.player.air.nav_airborne)
        self.player.actor.sync.assert_called_once_with(event, good, owner=False)
        self.assertTrue(world_traps.in_flight(self.player))
        with patch.object(world_traps, '_ready', return_value=True), \
             patch.object(world_traps, 'evaluate_traps') as evaluate:
            self.assertEqual(await world_traps.step_traps_locked(self.world, self.player), ())
            evaluate.assert_not_called()
        # Traps evaluate normally once not in flight (and not nav_airborne).
        self.world.tw = object()
        self.player.air.nav_airborne = False
        self.player.travel.local_moving = False
        with patch.object(world_traps, '_ready', return_value=True), \
             patch.object(world_traps, '_scope', return_value=(74,)), \
             patch.object(world_traps, 'memory_for', return_value=SimpleNamespace(
                 scope=None, reset=lambda s: None, active=set(), prompts={}, cooldowns={})), \
             patch.object(world_traps, 'evaluate_traps') as evaluate:
            evaluate.return_value = SimpleNamespace(inside=set(), left=set(), entered=set())
            await world_traps.step_traps_locked(self.world, self.player)
            evaluate.assert_called_once()
        self.player.travel.local_move(self.player, True, None, time.monotonic())

        # Clear on contact(True).
        await imp_local_queries._publish(self.session, event, good)
        self.assertTrue(self.player.air.nav_airborne)
        self.player.air.contact(self.player, True, time.monotonic())
        self.assertFalse(self.player.air.nav_airborne)

        # Clear on stop_local_move (both Travel.local_move and RPC entry).
        self.player.travel.local_move(self.player, True, None, time.monotonic())
        await imp_local_queries._publish(self.session, event, good)
        self.assertTrue(self.player.air.nav_airborne)
        await imp_story_navigation.local_move(self.session, imp_story_navigation.STOP,
                                              ([0.0, 0.0, 0.0], True))
        self.assertFalse(self.player.air.nav_airborne)
        self.assertFalse(self.player.travel.local_moving)

        # Clear on teleport/cancel and on airborne timeout.
        self.player.air.nav_airborne = True
        self.player.air.cancel(self.player, time.monotonic(), relocating=True)
        self.assertFalse(self.player.air.nav_airborne)
        now = time.monotonic()
        self.player.air.begin(self.player, now)
        self.player.air.nav_airborne = True
        self.player.air.deadline = now - 1
        self.assertTrue(await self.player.air.tick(self.player, now))
        self.assertFalse(self.player.air.nav_airborne)
        self.assertEqual(self.session.app.counters['rejected_moves'], 0)

    async def test_tutorial_recovery_dedup_and_clear_on_ground_move_or_teleport(self):
        ground = (0.0, 0.0, 0.0)
        self.body.position = ground
        self.player.travel.tutorial_recovery = (self.player.view.epoch, ground)
        # Small ground move inside the same recovery spot keeps dedup.
        await self.send((0.4, 0.0, 0.3))
        self.assertIsNotNone(self.player.travel.tutorial_recovery)
        # Real ground movement away from recovery point clears it so drop can re-fire.
        await self.send((5.0, 0.0, 5.0))
        self.assertIsNone(self.player.travel.tutorial_recovery)

        self.player.travel.tutorial_recovery = (self.player.view.epoch, ground)
        self.player.travel.relocate(time.monotonic(), source=(5.0, 0.0, 5.0), anchor=(20.0, 0.0, 20.0))
        self.assertIsNone(self.player.travel.tutorial_recovery)

        self.player.travel.tutorial_recovery = (self.player.view.epoch, ground)
        async with self.player.lock:
            await player_avatar.apply_local_pose_locked(
                self.world, self.player, (30.0, 0.0, 30.0), 0.0, time.monotonic(), source='tp')
        self.assertIsNone(self.player.travel.tutorial_recovery)

if __name__ == '__main__':
    unittest.main()
