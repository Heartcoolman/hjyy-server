"""TW 63.1.1.79, server-only draft. TCP loopback with a disposable database."""
import math
import time
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services.movement import Travel
from hjyy.services.visits import ARRIVAL_TIMEOUT
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as engine
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import game_frame


class Movement(Loopback):
    records = engine.Realtime.records
    cast = engine.Realtime.cast
    cue = engine.Realtime.cue
    packet = engine.Realtime.packet
    damage = engine.Realtime.damage
    end = engine.Realtime.end

    async def test_retained_load_turn_walk_cast_timer_and_changed_return(self):
        for name in ('sync_by_id', 'rpc_sync', 'rpc_dummy_stat_start'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5
        row = self.tw.get('dummy_npcs', 8052)
        peer, p = await self.new_peer(0, school=row['school'], level=89)
        # Wave 1 P5500, last confirmed door pose before entering.
        await self.arrive(peer, p, row['scene'], (130.02418518066406, 33.93117141723633, 64.9254150390625))
        home, yaw = p.actor.body.position, p.actor.body.yaw
        peer.take('on_teleport_in')
        await peer.call('apply_enter_space', row['instance'], b'',
                        dict(call_from_client=True, not_has_map_change=True))
        await self.read_event(peer, 'on_teleport_in')
        self.assertEqual(p.actor.body.spaceno, 811)
        self.assertTrue(p.pending and p.retained_transfer)
        room = self.world.p11_team.dummy.instance_for_player(p)
        mob, = room.monsters.values()
        for _ in range(2):
            await peer.call('rpc_dummy_stat_start', 60, 1)
        await peer.wait_for(lambda: p.arrival_actions)
        self.assertIsNone(room.stat)
        other = list(self.tw.get('scene_info', 7)['entrance'])
        await peer.call('loading_completed', dict(main_pos=other, main_spos=other))
        self.assertEqual(await self.read_event(peer, 'rpc_dummy_stat_start'), [0, 60])
        self.assertFalse(p.pending or p.retained_transfer or p.arrival_actions)
        self.assertEqual((p.actor.body.position, p.actor.body.yaw), (home, yaw))
        self.assertEqual(room.stat['time_limit'], 60)
        self.assertEqual(p.actor.speed, 0.)

        # The first inbound movement contains a large turn and no position at all.
        turn = math.remainder(yaw + math.pi, math.tau)
        facing = pb.ForwardPosInfo(entityid=peer.raw.entity.id, pos=pb.PositionInfo(
            guid=peer.raw.entity.guid, dir=pb.Direction(yaw=turn)))
        await peer.raw.send(game_frame(7, facing))
        await peer.wait_for(lambda: abs(p.actor.body.yaw - turn) < 1e-5, desc='first turn')
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        await self.damage(peer, p, mob, 401, 40101)
        await self.end(peer, p, 401)
        self.assertGreater(room.stat['sum_damage'], 0)
        # Walk along the door-to-target line, finishing 2 m from the return pose.
        offset = tuple(b-a for a, b in zip(home, mob.body.position))
        for distance in (1., 2.):
            point = tuple(a + distance*d/math.hypot(*offset) for a, d in zip(home, offset))
            await peer.raw.send(peer.raw.movement(*point, yaw=turn))
            await peer.wait_for(lambda: math.dist(p.actor.body.position, point) < .001, desc='walk')
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertFalse(peer.seen('rpc_dummy_stat_start'))

        await peer.call('apply_quit_space')
        await self.read_event(peer, 'on_teleport_in')
        self.assertEqual(p.actor.body.spaceno, 17)
        self.assertTrue(p.pending)
        self.assertFalse(p.retained_transfer)
        deadline = p.arrival_deadline
        await peer.call('loading_completed', dict(main_pos=list(point), main_spos=other))
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: peer.transforms)
        self.assertEqual((p.actor.body.position, p.actor.body.yaw), (home, yaw))
        self.assertEqual(peer.transforms, [(home, yaw)])
        self.assertEqual(p.arrival_deadline, deadline)
        await peer.raw.send(peer.raw.movement(*point, yaw=yaw, speed=0))
        await peer.raw.send(peer.raw.movement(*home, yaw=turn, speed=0))
        await peer.wait_for(lambda: self.server.counters['rejected_moves'] == 2)
        self.assertTrue(p.pending)
        self.assertEqual([r['reason'] for r in self.records('protocol') if r['event'] == 'rejected_move'],
                         ['arrival_position', 'arrival_direction'])
        await peer.confirm_arrival()
        self.assertFalse(p.pending)
        self.assertFalse(self.world.p11_team.dummy.rooms)

    async def test_normal_transfer_one_hint_and_timeout_return(self):
        peer, p = await self.new_peer(0)
        visits = self.world.visits
        async with p.lock:
            await visits.change(p, 7)
        await self.read_event(peer, 'on_teleport_in')
        self.assertFalse(p.retained_transfer)
        self.assertEqual(p.arrival_deadline - p.travel.updated, ARRIVAL_TIMEOUT)
        self.assertEqual(ARRIVAL_TIMEOUT, 25.)
        await peer.call('loading_completed', {})
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: peer.transforms)
        self.assertTrue(p.pending)
        async with p.lock:
            p.arrival_deadline = time.monotonic() - .01
        await self.read_event(peer, 'on_teleport_in')
        self.assertTrue(p.pending)
        self.assertEqual(p.actor.body.spaceno, visits.home)
        self.assertEqual(len(peer.transforms), 1)
        await peer.confirm_arrival()
        self.assertFalse(p.pending)

    async def test_deferred_rejection_watchdog_and_stop_share_one_send(self):
        peer, p = await self.new_peer(0)
        held = True
        pending = []
        mark = self.enterContext(patch.object(Travel, 'mark_correction_sent', create=True))

        def record(travel, player, reason, xyz, now):
            self.assertIs(player, p)
            self.assertTrue(p.lock.locked())
            self.assertEqual(reason, 'speed_range')
            self.assertLess(math.dist(xyz, p.actor.body.position), .001)
            if pending:
                return 'suppress'
            pending.append(reason)
            return 'defer'

        def take(travel, player, now):
            self.assertTrue(player.lock.locked())
            if not held and pending:
                return pending.pop()

        self.enterContext(patch.object(Travel, 'record_rejection', record, create=True))
        self.enterContext(patch.object(Travel, 'take_pending_correction', take, create=True))
        body = p.actor.body
        for _ in range(2):
            await peer.raw.send(peer.raw.movement(*body.position, speed=p.travel.limits.max_speed * 2))
        await peer.wait_for(lambda: self.server.counters['rejected_moves'] == 2)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertEqual(pending, ['speed_range'])
        mark.assert_not_called()
        held = False
        await peer.wait_for(lambda: peer.transforms, desc='watchdog correction')
        async with p.lock:
            self.assertFalse(await player_avatar.flush_pending_correction(p, time.monotonic()))
        self.assertEqual(self.server.counters['position_corrections'], 1)
        self.assertEqual(peer.transforms, [(body.position, body.yaw)])
        mark.assert_called_once()
