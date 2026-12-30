"""The fake client sees action cues. No Android-specific animation is assumed."""
import asyncio
import time
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.actions import Activity
from hjyy.services.console import Console
from scripts.emulator_report import travel_report
from tests.simulator.protocol import rpc_frame
from .world_case import WorldCase


def signal(client, code, landing=None):
    target = [800., 900., 700.] if landing is None else landing
    return rpc_frame(client.entity, 'rpc_jump_state_change', code, target, 99.)


class ActionSequence(unittest.TestCase):
    def test_slow_subscriber_receives_current_state_instead_of_expired_actions(self):
        state = Activity()
        for t in range(12):
            state.start('roll', t)
            state.tick(t + 1)
        self.assertEqual(state.since(0), (dict(action='idle', phase='snapshot', seq=24),))
        self.assertEqual(state.since(None), ())
        state.start('jump', 15)
        state.falling()
        self.assertEqual(state.since(2), (dict(action='jump', phase='snapshot', seq=26),))
        self.assertEqual(state.since(None), (dict(action='jump', phase='fall', seq=26),))
        self.assertEqual(state.since(26), ())


class ActionFlow(WorldCase):
    async def both(self, a, b, action, phase, seq):
        await self.cue(a, a, action, phase, seq)
        await self.cue(b, a, action, phase, seq)

    async def test_jump_uses_accepted_positions_no_repeated_fall_or_trusted_destination(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            x, y, z = a.xyz
            await a.send(signal(a, 305) * 2)
            await a.call('jump_change_land_state', 0)
            await self.both(a, b, 'jump', 'start', 1)
            await a.send(a.movement(x, y + 1, z, speed=0))
            high, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertAlmostEqual(high.pos.y, y + 1, places=4)
            self.assertEqual(player.session.char.position, a.xyz)
            await a.send(signal(a, 1073) * 2)
            await self.both(a, b, 'jump', 'fall', 2)
            move = a.movement(x + .25, y, z, speed=0)
            await a.call('jump_change_land_state', 1)
            await a.send(signal(a, 2081) + move + a.movement(x + .25, y, z, speed=0))
            landed, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertAlmostEqual(landed.pos.y, y, places=4)
            await self.both(a, b, 'jump', 'end', 3)
            self.assertIs(player.actor.body, player.session.char)
            self.assertAlmostEqual(player.session.char.position[0], x + .25, places=4)
            await a.send(signal(a, 2081) + signal(a, 0))
            await a.time_sync()
            await b.time_sync()
        await self.wait_empty()
        info = travel_report(self.root / 'logs', player.session.session_id)['travel']
        self.assertEqual(info['events']['jump_settled'], 1)
        self.assertFalse(info['rejected'])

    async def test_cancel_reverts_both_views_then_walking_and_local_roll(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            guid = a.entity.guid
            x, y, z = a.xyz
            with self.assertRaises(ValueError):
                await Console(self.world).execute('@action roll', guid=guid)
            await a.send(signal(a, 305))
            await self.both(a, b, 'jump', 'start', 1)
            await a.send(a.movement(x, y + 1, z))
            await b.expect(8, pb.AoiInfo)
            with self.assertRaises(ValueError):
                await self.admin.execute('@action roll', guid=guid)
            await self.admin.execute('@action cancel', guid=guid)
            self.assertEqual((await a.correction())[0], (x, y, z))
            restored, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertAlmostEqual(restored.pos.y, y, places=4)
            await self.both(a, b, 'jump', 'cancel', 2)
            await a.send(a.movement(x + .25, y, z, speed=0))
            walked, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertAlmostEqual(walked.pos.x, x + .25, places=4)
            await self.admin.execute('@action roll', guid=guid)
            await self.both(a, b, 'roll', 'start', 3)
            await self.both(a, b, 'roll', 'end', 4)
            await self.admin.execute('@action roll', guid=guid)
            await self.admin.execute('@action cancel', guid=guid)
            await self.both(a, b, 'roll', 'start', 5)
            await self.both(a, b, 'roll', 'cancel', 6)
            self.assertFalse(player.air.active)
            self.assertEqual(player.actor.properties.revision, 0)
        await self.wait_empty()

    async def test_late_viewer_sees_only_current_phase_then_timeout_cancellation(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            await a.send(signal(a, 305) + signal(a, 1073))
            await self.cue(a, a, 'jump', 'start', 1)
            await self.cue(a, a, 'jump', 'fall', 2)
            async with self.client() as b:
                await self.enter(b, 2)
                await self.appears(a, b)
                await self.appears(b, a)
                await self.cue(b, a, 'jump', 'fall', 2)
                async with player.lock:
                    player.air.deadline = time.monotonic() - 1
                self.assertEqual((await a.correction())[0], a.xyz)
                await self.both(a, b, 'jump', 'cancel', 3)
                await b.time_sync()
        await self.wait_empty()

    async def test_cost_alone_bad_signals_and_unknown_jump_do_not_move_or_bill(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            await a.call('rpc_server_jump_cost_by_roll')
            await a.send(signal(a, 305, [1]) + signal(a, 9999) + signal(a, 'bad'))
            await a.time_sync()
            await asyncio.sleep(.05)
            await a.time_sync()
            self.assertEqual(self.server.counters['unmapped_jump_states'], 1)
            self.assertEqual(player.actor.body.position, a.xyz)
            self.assertEqual(player.actor.activity.seq, 0)
            self.assertEqual(player.actor.properties.revision, 0)
        await self.wait_empty()
        info = travel_report(self.root / 'logs', player.session.session_id)['travel']
        self.assertEqual(info['events']['action_rejected'], 2)

    async def test_map_change_drops_old_action_and_resets_the_sequence(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            guid = player.actor.guid
            await a.send(signal(a, 305))
            await self.both(a, b, 'jump', 'start', 1)
            await self.admin.execute('@map 2104', guid=guid)
            await self.removed(a, b)
            await self.removed(b, a)
            await a.transferred()
            self.assertFalse(player.air.active)
            with self.assertRaises(ValueError):
                await self.admin.execute('@action roll', guid=guid)
            await self.arrived(a)
            x, y, z = a.xyz
            await a.send(a.movement(x, y + .25, z, speed=0))
            await a.time_sync()
            self.assertAlmostEqual(player.actor.body.position[1], y + .25, places=4)
            await self.admin.execute('@action roll', guid=guid)
            await self.cue(a, a, 'roll', 'start', 1)
            await self.admin.execute('@action cancel', guid=guid)
            await self.cue(a, a, 'roll', 'cancel', 2)
            await b.time_sync()
        await self.wait_empty()

    async def test_recovery_cancels_for_peer_before_slow_owner_gets_the_correction(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            await a.send(signal(a, 305))
            await self.both(a, b, 'jump', 'start', 1)
            x, y, z = a.xyz
            await a.send(a.movement(x, y + 1, z))
            await b.expect(8, pb.AoiInfo)
            reply = player.session.reply
            paused, resume = asyncio.Event(), asyncio.Event()

            async def block(*args):
                paused.set()
                await resume.wait()
                await reply(*args)

            with patch.object(player.session, 'reply', block):
                async with player.lock:
                    player.air.deadline = time.monotonic() - 1
                try:
                    await asyncio.wait_for(paused.wait(), 1)
                    self.assertIsNone(player.actor.activity.kind)
                    pos, = (await b.expect(8, pb.AoiInfo)).pos
                    self.assertAlmostEqual(pos.pos.y, y, places=4)
                    await self.cue(b, a, 'jump', 'cancel', 2)
                finally:
                    resume.set()
                await a.correction()
                await self.cue(a, a, 'jump', 'cancel', 2)
        await self.wait_empty()

    async def test_console_timeout_releases_player_and_allows_login_at_last_ground_pose(self):
        await self.start()
        for cmd in ('@action cancel', '@tp side', '@map 2104'):
            with self.subTest(command=cmd):
                async with self.client() as a:
                    player = await self.enter(a)
                    saved = a.xyz
                    await a.send(signal(a, 305))
                    await self.cue(a, a, 'jump', 'start', 1)
                    never = asyncio.Event()

                    async def blocked(*args):
                        await never.wait()

                    async with asyncio.timeout(1):
                        with patch('hjyy.services.movement.DELIVERY_TIMEOUT', .035), \
                             patch.object(player.session.conn, 'send_batch', blocked):
                            with self.assertRaises(TimeoutError):
                                await self.admin.execute(cmd)
                        await self.expect_closed(a)
                        await self.wait_empty()
                    self.assertFalse(player.lock.locked())
                async with self.client() as again:
                    await self.enter(again)
                    self.assertEqual((again.map_no, again.xyz), (74, saved))
                await self.wait_empty()
