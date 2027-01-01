"""Loopback replay of R6 protocol.jsonl 16392–16742 and 17674–17845.

Only the anonymous movement timeline is retained: ms within 00:49/00:53,
accepted XYZ/yaw (speed absent), action codes, local moves and trap press.
There are no payloads in rejected_move. Interpolate only those samples up
to the archived endpoint, then hold it instead of following a correction.
The two failed manual jumps start at the same pose, so replay independently.
"""
from dataclasses import replace
import json
import math
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.gateway import session as gateway_session
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import actions, dungeon, qinggong, runtime, story_navigation, world_traps, xianyu_roof
from hjyy.services.tw_contracts import sync_event
from tests.e2e.support import OfflineTest
from tests.integration import lv129_support, test_dungeon_coop as coop
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import game_frame
from tests.unit import test_p8e_dungeon_flow as base

TRACES = json.loads((Path(__file__).parents[1] / 'fixtures/r6_dungeon_movement.json').read_text())


class RoofCrossings(OfflineTest):
    fixture = base.P8EDungeonFlowTest
    asyncSetUp, asyncTearDown = fixture.asyncSetUp, fixture.asyncTearDown
    make_team, open_peers = fixture.make_team, fixture.open_peers
    _cancel_loop = fixture._cancel_loop
    keyword_call = lv129_support.Loopback.keyword_call

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, framework=True, travel_checks=True, id_format='base64')

    async def new_peer(self, index, *, level, school):
        # Use the R6 Wudang body at creation, before any movement or JP initialization.
        with patch.dict(CHARACTER, school=4, body_type=1):
            return await self.fixture.new_peer(self, index, level=level, school=4)

    async def begin(self, scene, section, *, observer=False):
        self.routes = self.server.avatar_members.current
        self.enterContext(patch.dict(coop.IDX_MAP, {calculate_rpc_index('sync_by_id'): 'sync_by_id'}))
        (self.peer, self.player, _), group = await self.make_team(0, [1] if observer else [], level=129)
        await self.peer.call('apply_enter_space', scene, b'', {})
        self.observer = None
        if observer:
            self.observer, _ = group[0]
            vote, = await self.observer.wait_rpc('rpc_start_fuben_vote')
            await self.observer.call('rpc_fuben_vote_result', vote, 'a')
            await self.observer.wait_rpc('on_teleport_in')
            await self.observer.confirm_arrival()
        await self.peer.wait_for(lambda: bool(self.peer.teleports), desc='dungeon arrival')
        self.assertEqual(self.peer.raw.map_no, scene)
        await self._cancel_loop()
        self.scene = scene
        self.xyz, self.yaw = self.peer.raw.xyz, self.peer.raw.yaw
        self.ms = TRACES[section][0][0]
        mono, wall = time.monotonic() - self.ms / 1000, time.time() - self.ms / 1000
        self.clock = SimpleNamespace(monotonic=lambda: mono + self.ms / 1000,
                                     time=lambda: wall + self.ms / 1000)
        # Advance only the server's gameplay clocks. Every client input crosses
        # TCP, including the arrival pose. Never assign a position or trap.
        for module in (gateway_session, actions, runtime, dungeon, qinggong, story_navigation, xianyu_roof,
                       player_avatar, world_traps):
            if hasattr(module, 'time'):
                self.enterContext(patch.object(module, 'time', self.clock))
        await self.replay(TRACES[section])
        self.assertTrue(self.peer.seen('bot_leader_operation'))
        self.assertFalse(self.player.pending)

    async def check(self):
        # The simulator echo is a barrier for all preceding TCP frames.
        await self.peer.call('time_sync', self.ms)
        await self.peer.wait_rpc('client_sync',
                                 lambda a: a[0] == 900001 and a[1]['s'] == self.ms)
        await self.mgr.tick(self.clock.monotonic(), self.clock.time())
        self.assertEqual(self.server.counters['rejected_moves'], 0, self.ms)
        self.assertEqual(self.server.counters['position_corrections'], 0, self.ms)

    def verify_log(self, *, manual=False):
        log = (self.root / 'logs/protocol.jsonl').read_text()
        events = [json.loads(line)['event'] for line in log.splitlines()]
        self.assertNotIn('jump_recovery', events)
        self.assertNotIn('action_rejected', events)
        self.assertNotIn('observer_sync_rejected', events)
        self.assertNotIn('rejected_move', events)
        self.assertNotIn('position_correction', events)
        self.assertEqual(events.count('jump_settled'), int(manual))

    async def move(self, xyz, yaw):
        self.xyz, self.yaw = tuple(xyz), yaw
        info = pb.PositionInfo(pos=pb.Position(x=xyz[0], y=xyz[1], z=xyz[2]),
                               dir=pb.Direction(yaw=yaw), stamp=self.ms)
        msg = pb.ForwardPosInfo(entityid=self.peer.raw.entity.id, pos=info)
        await self.peer.raw.send(game_frame(7, msg))

    async def press(self, serial):
        def pred(a):
            return a[1] == str(serial)
        token, _ = await self.peer.wait_rpc('rpc_trigger_interactive_trap', pred)
        self.assertFalse(self.peer.has_rpc('rpc_leave_interactive_trap', pred))
        await self.peer.call('rpc_instance_press_interactive_trap', token)
        result = await self.peer.wait_rpc('rpc_leave_interactive_trap', pred)
        self.assertEqual(result[0], token)

    async def replay(self, rows, nav=None):
        if nav is not None:
            point = self.world.tw.get(f'spaces.s{self.scene}.navipoint', nav)
            dest = point['qinggong_coordinate']
            stop = next(ms for ms, name, *_ in rows if name == 'stop_local_move')
            missing = [ms for ms, name, *_ in rows if name == 'missing_position' and ms < stop]
        for ms, op, *args in rows:
            self.assertGreaterEqual(ms, self.ms)
            self.ms = ms
            if isinstance(op, float):
                await self.move((op, *args[:2]), args[2])
            elif op == 'missing_position':
                if ms < stop:
                    # The true coordinates were omitted by the R6 logger.
                    steps = len(missing) - missing.index(ms)
                    pos = tuple(a + (b - a) / steps for a, b in zip(self.xyz, dest))
                else:
                    pos = dest
                await self.move(pos, self.yaw)
            elif op == 'start_local_move':
                await self.keyword_call(self.peer, op, space_id=self.peer.raw.space_id)
            elif op == 'JumpDes':
                previous = self.player.actor.stream.cursor
                graph = self.world.tw.get('model', 1003)['navigation_fly_graph']
                data = dict(graph=graph, flag=point['qinggong_choice'], anim_name='qfly', dest=list(dest))
                await self.keyword_call(self.peer, 'call_other_clients', rpc_name='client_sync',
                                        args=[], kwargs=dict(event=sync_event(op), data=[data]))
            elif op == 'stop_local_move':
                await self.keyword_call(self.peer, op, pos=dest if nav is not None else self.xyz, b=True)
            elif op == 'rpc_jump_state_change':
                # State and shape survived. Use the last accepted pose in the
                # two omitted arguments, neither of which can advance motion.
                await self.peer.call(op, args[0], self.xyz, self.xyz[1])
            elif op == 'rpc_instance_press_interactive_trap':
                await self.press(50)
            else:
                await self.peer.call(op, *args)
            await self.check()
            if op == 'JumpDes':
                events = [event for event in self.player.actor.stream.since(previous, own=False)
                          if event.number == sync_event(op)]
                self.assertEqual(len(events), 1)
                self.assertEqual((events[0].data, events[0].owner, events[0].observers),
                                 (data, False, True))
                if self.observer:
                    source, _, params = await self.observer.wait_rpc(
                        'sync_by_id', lambda a: a[1] == sync_event(op))
                    self.assertEqual(source, self.peer.raw.entity.id.decode())
                    self.assertEqual(params, [data])
        if nav is not None:
            self.assertIsNone(self.player.air.scripted)
            self.assertLess(math.dist(self.player.actor.body.position, dest), .001)
            self.assertLess(math.dist(self.peer.transforms[-1][0], dest), .001)

    async def harbor(self, scene, *, observer=False):
        await self.begin(scene, 'harbor', observer=observer)
        self.assertEqual(self.peer.space_data['quest_no'], 32)
        await self.replay(TRACES['roof'], 50)
        self.assertEqual(self.peer.space_data['quest_no'], 34)

    async def finish_roof(self):
        self.assertFalse(self.player.air.active)
        self.ms = 48372  # R6 press after the second timeout, originally 58 ms too late.
        await self.check()
        await self.press(20)
        await self.check()
        await self.peer.wait_for(lambda: self.peer.space_data['quest_no'] == 33, desc='peek complete')

    async def second_flight(self, scene, *, observer=False):
        await self.harbor(scene, observer=observer)
        end = self.world.tw.get(f'spaces.s{scene}.navipoint', 51)['qinggong_coordinate']
        mid = [(a + b) / 2 for a, b in zip(self.xyz, end)]
        await self.replay([(30000, 'start_local_move'), (30000, 'JumpDes'),
                           (30100, 'jump_change_land_state', 0), (30750, *mid, self.yaw),
                           (31400, *end, self.yaw), (31500, 'stop_local_move'),
                           (31500, 'jump_change_land_state', 1)], 51)
        await self.finish_roof()
        self.assertEqual(len(self.peer.transforms), 2)
        self.verify_log()

    async def test_rookie(self):
        await self.second_flight(2040)

    async def test_adept(self):
        await self.second_flight(2041, observer=True)

    async def manual(self, section):
        await self.harbor(2040)
        await self.replay(TRACES['ridge'])
        await self.replay(TRACES[section])
        await self.finish_roof()
        self.assertEqual(len(self.peer.transforms), 1)  # Only the verified first qfly.
        self.assertLess(math.dist(self.player.actor.body.position, self.xyz), .001)
        self.verify_log(manual=True)

    async def test_r6_fast_jump_landing_then_uphill_steps(self):
        await self.manual('fast')

    async def test_r6_standing_jump_landing_then_press(self):
        await self.manual('standing')

    async def test_wanjie_r6_navigation_over_wall(self):
        await self.begin(2050, 'manor')
        self.assertEqual(self.peer.space_data['quest_no'], 1)
        await self.replay(TRACES['wall'], 223)
        self.assertEqual(len(self.peer.transforms), 1)
        self.assertIn(1, self.mgr.instance_for_player(self.player).flow.triggered_traps)
        self.verify_log()

    async def test_inferred_descent_after_r6_wall_flight(self):
        # Separate counterfactual, not the missing phone positions. Follow the
        # nearest ordinary waypoint at move_speed.run using Physics:260 gravity,
        # at the *recorded* post-flight cadence including a 1.017 s gap.
        await self.begin(2050, 'manor')
        rows = TRACES['wall']
        split = max(i for i, row in enumerate(rows) if row[1:] == ['jump_change_land_state', 0])
        await self.replay(rows[:split], 223)
        start = self.world.tw.get('spaces.s2050.navipoint', 223)['qinggong_coordinate']
        floor = self.world.tw.get('spaces.s2050.navipoint', 205)['position']
        run = self.world.tw.get('move_speed', 1)['run']
        distance = math.dist(start[::2], floor[::2])
        continued = [rows[split]]
        landed = False
        for ms, _ in rows[split + 1:]:
            dt = (ms - rows[split][0]) / 1000
            t = min(1., run * dt / distance)
            x, z = (a + t * (b - a) for a, b in zip(start[::2], floor[::2]))
            y = max(floor[1], start[1] - .5 * 10 * dt**2)
            continued.append([ms, x, y, z, self.yaw])
            if y == floor[1] and not landed:
                continued.append([ms, 'jump_change_land_state', 1])
                landed = True
        await self.replay(continued)
        self.assertLess(math.dist(self.player.actor.body.position, floor), .001)
        self.assertFalse(self.player.air.descent)
        self.assertEqual(len(self.peer.transforms), 1)
        self.verify_log()
