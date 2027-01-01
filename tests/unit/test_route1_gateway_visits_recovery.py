"""TW 63.1.1.79, server-only draft. Isolated queues and temporary characters."""
import asyncio
from collections import Counter
from types import SimpleNamespace
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.entities.avatar_members import imp_movement
from hjyy.gateway import session as gateway
from hjyy.protocol.entity_id import new_id
from hjyy.services import airwalls, lunjian_battle, movement, xianyu_roof
from hjyy.services.dungeon_flow import DungeonFlow
from hjyy.services.visits import ARRIVAL_TIMEOUT, Visits
from tests.unit import test_p5_combat as combat


class Frames(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(gateway, 'handshake', AsyncMock()))
        self.enterContext(patch.object(gateway.account, 'activate', AsyncMock()))
        self.app = SimpleNamespace(config=SimpleNamespace(handshake_timeout=1, idle_timeout=2,
                                                           max_buffer=gateway.FRAME_BYTE_LIMIT),
                                   counters=Counter(), logs=Mock(), world=None)

    async def test_read_time_survives_slow_dispatch_and_eof_drains_fifo(self):
        for delay in (.218, .476):
            with self.subTest(delay=delay):
                started = asyncio.Event()
                times = iter((10., 10.02, 10.04))
                clock = SimpleNamespace(monotonic=Mock())
                seen, active = [], set()

                async def read():
                    if clock.monotonic.call_count:
                        await started.wait()
                    stamp = next(times, None)
                    if stamp is None:
                        raise EOFError
                    clock.monotonic.return_value = stamp
                    return len(active), str(stamp).encode()

                async def dispatch(session, method, payload):
                    payload = float(payload)
                    self.assertFalse(active)
                    active.add(payload)
                    seen.append((session.frame_seq, session.frame_received_at, session.frame_backlog))
                    self.assertEqual(session.frame_number, session.frame_seq)
                    self.assertEqual(session.last_activity, payload)
                    if session.frame_seq == 1:
                        started.set()
                        await asyncio.sleep(delay)
                        # Both later frames were read while this handler was suspended.
                        self.assertEqual(clock.monotonic.call_count, 3)
                        self.assertEqual(session.frame_received_at, 10.)
                    active.remove(payload)

                session = gateway.Session(self.app, SimpleNamespace(read_frame=read))
                self.assertIsNone(session.frame_received_at)
                with patch.object(gateway, 'time', clock), patch.object(gateway, 'dispatch', dispatch):
                    with self.assertRaises(EOFError):
                        await session.run()
                self.assertEqual(seen, [(1, 10., 0), (2, 10.02, 1), (3, 10.04, 0)])
                self.assertEqual((session.frame_received_at, session.frame_backlog), (None, 0))

    async def test_backpressure_and_handler_failure_cancel_reader_before_cleanup(self):
        reads = 0
        reader = None

        async def read():
            nonlocal reads, reader
            reader = asyncio.current_task()
            reads += 1
            return reads, b''

        async def fail(session, method, payload):
            await asyncio.sleep(0)
            # One dispatch, a bounded queue and at most one read waiting to enqueue.
            self.assertEqual(reads, gateway.FRAME_QUEUE_LIMIT + 2)
            self.assertEqual(session.frame_backlog, gateway.FRAME_QUEUE_LIMIT - 1)
            session.heartbeat('account')
            raise ValueError('invalid frame')

        conn = SimpleNamespace(read_frame=read, close=AsyncMock())
        session = gateway.Session(self.app, conn)
        with patch.object(gateway, 'dispatch', fail), self.assertRaisesRegex(ValueError, 'invalid frame'):
            await session.run()
        self.assertTrue(reader.done())
        self.assertEqual(self.app.counters['account_heartbeats'], 1)
        self.assertEqual((session.frame_number, session.frame_received_at, session.frame_backlog), (1, None, 0))
        await session.cleanup()
        conn.close.assert_awaited_once()

    async def test_idle_timeout_cancels_a_blocked_read(self):
        self.app.config.idle_timeout = .05
        stopped = asyncio.Event()

        async def read():
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with self.assertRaises(TimeoutError):
            await gateway.Session(self.app, SimpleNamespace(read_frame=read)).run()
        self.assertTrue(stopped.is_set())


class Transfers(combat.Arena):
    async def retained(self):
        visits, p = self.world.visits, self.a
        row = self.world.tw.get('dummy_npcs', 8052)
        door = self.world.tw.get('spaces.s17.npc', row['NPC_no'])
        pose = door['position'], door['orientation']
        async with p.lock:
            await visits.story_transfer(p, row['scene'], *pose, 'visit')
            self.assertFalse(p.retained_transfer)
            visits.landed(p)
            await visits.story_transfer(p, row['instance'], *pose, 'training')
        self.assertTrue(p.retained_transfer)
        self.assertEqual(p.arrival_deadline, p.travel.updated + ARRIVAL_TIMEOUT)
        return p

    def test_table_flags_in_both_directions_require_shared_map(self):
        tw = self.world.tw
        for flag in (1, 2):
            source, dest = next((src, dest) for dest, row in tw.rows['scene_info'].items()
                                if row.get('no_move_transfer') == flag
                                for src, old in tw.rows['scene_info'].items()
                                if old.get('map_no') == row['map_no'] and not old.get('no_move_transfer'))
            self.assertTrue(Visits.shares_position(tw, source, dest))
            self.assertTrue(Visits.shares_position(tw, dest, source))
        self.assertFalse(Visits.shares_position(tw, 17, 17))
        self.assertFalse(Visits.shares_position(tw, 7, 811))

    async def test_session_instance_epoch_deadline_and_queued_old_frames(self):
        p, visits = await self.retained(), self.world.visits
        stale = AsyncMock()
        async with p.lock:
            self.assertTrue(visits.defer_until_landed(p, 'timer', stale))
            for owner, field, value in ((p.session, 'session_id', new_id().hex()),
                                        (p, 'space_id', new_id()), (p.view, 'epoch', next(self.world.epochs))):
                with patch.object(owner, field, value):
                    self.assertFalse(await visits.confirm_loading_locked(p, time.monotonic()))
            self.assertFalse(await visits.confirm_loading_locked(p, p.arrival_deadline))
        p.session.frame_received_at = p.transfer_started - .01
        await imp_movement.loading(p.session, 'loading_completed', ({},))
        await imp_movement.failure(p.session, 'space_force_enter_space', ())
        await player_avatar.move(p.session, pb.ForwardPosInfo(
            entityid=p.session.entity.wire_id, pos=p.actor.transform()))
        self.assertTrue(p.pending and p.retained_transfer)
        self.assertFalse(p.travel.loading_hint_seen)
        self.assertEqual(self.app.counters['position_corrections'], 0)
        async with p.lock:
            await visits.failed(p, 'arrival_timeout')
        self.assertFalse(p.retained_transfer)
        self.assertFalse(p.arrival_actions)
        self.assertEqual(p.actor.body.spaceno, visits.home)
        stale.assert_not_awaited()

    async def test_movement_uses_receipt_clock_for_sampling_and_fallback_without_frame(self):
        p = self.a
        p.session.move_count = 0
        msg = pb.ForwardPosInfo(entityid=p.session.entity.wire_id, pos=p.actor.transform())
        received = p.session.frame_received_at = time.monotonic()
        clock = SimpleNamespace(monotonic=lambda: received + .476)
        self.enterContext(patch.object(player_avatar, 'time', clock))
        self.enterContext(patch.object(self.world.visits, 'position_triggers_locked'))
        observe = self.enterContext(patch.object(type(p.air), 'observe', return_value=False))
        mode = self.enterContext(patch.object(type(p.air), 'mode', return_value=movement.Motion.GROUND))
        with patch.object(gateway, 'time', clock):
            await player_avatar.move(p.session, msg)
            self.assertEqual(p.travel.received_at, received)
            mode.assert_called_with(p, received)
            observe.assert_called_with(p, received)
        p.session.frame_received_at = None
        await player_avatar.move(p.session, msg)
        self.assertEqual(p.travel.received_at, clock.monotonic())
        observe.assert_called_with(p, clock.monotonic())
        self.assertEqual(p.session.move_count, 2)

    async def test_unified_tail_hook_preserves_events_and_skips_position_credit(self):
        p = self.a
        msg = pb.ForwardPosInfo(entityid=p.session.entity.wire_id, pos=p.actor.transform())
        before = p.travel.updated, p.travel.remaining
        kinds = ('movie_tail', 'air_skill_tail', 'relocation')
        self.enterContext(patch.object(type(p.travel), 'discard_late_packet', create=True, side_effect=kinds))
        remind = self.enterContext(patch.object(type(p.travel), 'remind_relocation'))
        for kind in kinds:
            await player_avatar.move(p.session, msg)
            self.assertEqual(p.session.log.call_args.kwargs['event'], kind + '_discarded')
        remind.assert_awaited_once()
        self.assertEqual((p.travel.updated, p.travel.remaining), before)
        self.assertFalse(self.app.counters['rejected_moves'])

    async def test_callback_retransfer_skips_later_actions_and_old_scene_triggers(self):
        p, visits = await self.retained(), self.world.visits
        stale = AsyncMock()

        async def transfer():
            self.assertFalse(p.pending)
            await visits.change(p, visits.home, reason='dungeon_exit')

        triggered = self.enterContext(patch.object(visits, 'position_triggers_locked'))
        async with p.lock:
            self.assertTrue(visits.defer_until_landed(p, 'transfer', transfer))
            self.assertFalse(visits.defer_until_landed(p, 'transfer', stale))
            self.assertTrue(visits.defer_until_landed(p, 'stale', stale))
            self.assertFalse(await visits.confirm_loading_locked(p, time.monotonic()))
            self.assertTrue(p.pending)
            self.assertFalse(p.retained_transfer)
            triggered.assert_not_awaited()
        stale.assert_not_awaited()

    async def test_authoritative_correction_waits_for_stop_and_sends_once(self):
        p, body = self.a, self.a.actor.body
        travel = type(p.travel)
        record = self.enterContext(patch.object(travel, 'record_rejection', create=True,
                                               side_effect=['defer', 'suppress', 'correct']))
        take = self.enterContext(patch.object(travel, 'take_pending_correction', create=True,
                                             side_effect=[None, 'distance_limit', None]))
        mark = self.enterContext(patch.object(travel, 'mark_correction_sent', create=True))
        p.session.reply.reset_mock()
        now = time.monotonic()
        rejected = self.world.tw.get('scene_info', 17)['entrance']
        for i in range(2):
            self.assertFalse(await player_avatar.correct(p, 'distance_limit', now+i, xyz=rejected))
            record.assert_called_with(p, 'distance_limit', rejected, now+i)
        self.assertFalse(await player_avatar.flush_pending_correction(p, now+1))
        p.session.reply.assert_not_awaited()
        mark.assert_not_called()
        self.assertTrue(await player_avatar.flush_pending_correction(p, now+2))
        self.assertFalse(await player_avatar.flush_pending_correction(p, now+3))
        take.assert_called_with(p, now+3)
        p.session.reply.assert_awaited_once_with('on_transform_updated', list(body.position), body.yaw)
        mark.assert_called_once_with(now+2)
        self.assertEqual(record.call_count, 2)
        self.assertTrue(await player_avatar.correct(p, 'distance_limit', now+4, xyz=rejected))
        self.assertEqual(self.app.counters['position_corrections'], 2)
        mark.assert_called_with(now+4)

    def instance(self, scene):
        world, p = self.world, self.a
        p.actor.body.spaceno = scene
        inst = SimpleNamespace(spaceno=scene, avg_level=p.actor.body.level,
                               monsters={}, by_serial={}, boss_actors={},
                               boss_numbers=world.tw.get('fuben_rewards', scene)['boss_no'],
                               space_id=world.app.codec.wire(p.space_id),
                               members_in_space={p.session.entity.wire_id})
        inst.flow = DungeonFlow.for_instance(world, inst)
        self.enterContext(patch.object(world.dungeons, 'instance_for_player', return_value=inst))
        return inst

    async def test_event_and_boss_gates_use_one_frozen_scene_without_sharing_switches(self):
        w, p = self.world, self.a
        inst = self.instance(2085)
        flow = inst.flow
        other = DungeonFlow.for_instance(w, inst)
        self.assertIs(flow.dynamic_airwalls, airwalls.scene(inst.spaceno))
        self.assertIs(other.dynamic_airwalls, flow.dynamic_airwalls)
        self.assertEqual(flow.dynamic_airwalls, w.tw.rows['spaces.s2085.dynamic_airwall'])

        def active():
            return {wall['serial_id'] for wall in movement._active_walls(p)}

        self.assertFalse(active())
        self.assertTrue(flow._fire_event(w, inst, 7, 0.))
        gate, = flow.events[7]['model_put']
        self.assertEqual(active(), {gate})
        self.assertFalse(other.active_walls)
        boss = inst.boss_numbers[0]
        flow.boss_battle_keys[boss] = f'boss_in_battle_{boss}'
        flow._refresh_boss_walls()
        expected = {n for n, wall in airwalls.scene(inst.spaceno).items()
                    if boss in wall.get('related_boss_no', ())}
        self.assertTrue(expected)
        self.assertEqual(active(), expected | {gate})
        self.assertTrue(flow._fire_event(w, inst, 8, 1.))
        self.assertEqual(active(), expected)
        flow.quit_boss_battle(boss)
        self.assertFalse(active())

    async def test_arena_removes_only_inner_gates_in_the_started_instance(self):
        w, p = self.world, self.a
        p.actor.body.spaceno = 1066
        arena = SimpleNamespace(arena=1066, space_id=w.app.codec.wire(p.space_id), started=False)
        with patch.object(lunjian_battle, 'battle_for', return_value=arena):
            before = {r['serial_id'] for r in movement._active_walls(p)}
            arena.started = True
            after = {r['serial_id'] for r in movement._active_walls(p)}
            self.assertTrue(after)
            self.assertEqual(before - after, set(lunjian_battle._barriers(w.tw, arena.arena)))
            arena.space_id = w.app.codec.wire(new_id())
            self.assertEqual({r['serial_id'] for r in movement._active_walls(p)}, before)

    async def test_portal_waits_for_navigation_then_consumes_only_its_owner(self):
        w, p = self.world, self.a
        inst = self.instance(2042)
        flow = inst.flow
        self.assertNotIn(51, flow.created_traps)
        self.assertTrue(flow._fire_event(w, inst, 17, 0.))
        trap = flow.traps[51]
        p.actor.body.position = trap['position']
        async with p.lock:
            with patch.object(xianyu_roof, 'navigation', create=True, return_value=object()):
                await flow.check_position_locked(w, inst, p, 1.)
            self.assertFalse(flow.used_portals)
            p.roof = object()
            await flow.check_position_locked(w, inst, p, 2.)
            self.assertFalse(flow.used_portals)
            p.roof = None
            await flow.check_position_locked(w, inst, p, 3.)
            self.assertEqual(p.actor.body.position, trap['chuansong_zuobiao'])
            self.assertEqual(flow.used_portals, {(p.session.entity.wire_id, 51)})
            self.assertIn(51, flow.created_traps)
