"""P8-E end-to-end tests: generic table-driven dungeon flow and bot_leader.

Real TW 63.1.1.79 tables are loaded for 2040/2041 (新秀/侠士·羡鱼港) and
2050 (新秀·万劫山庄). The tests use the real socket gateway, real property
state and real RPC encoding; only movement/combat are driven by the test
(positions and HP are set directly and the manager tick is advanced with a
controlled monotonic clock).
"""
import asyncio
import json
import time
import unittest
from types import SimpleNamespace

from hjyy.protocol.prop_codec import decode
from hjyy.protocol.entity_id import new_id, validate_client_id
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import chapter, dungeon as dmod, growth
from hjyy.services.combat import Combat
from hjyy.services.dungeon_flow import DungeonFlow
from hjyy.sync.schema import View
from tests.e2e.support import OfflineTest
from tests.integration import test_dungeon_coop as coop

EXTRA_RPCS = [
    'bot_leader_enter', 'bot_leader_operation', 'bot_fellow_enter',
    'rpc_space_popo_event', 'rpc_instance_create_effect',
    'rpc_trigger_interactive_trap', 'rpc_leave_interactive_trap',
    'rpc_boss_stage_changed',
    'rpc_instance_yesu_wanfa_init', 'rpc_space_wanfa_yesu_get_house_status_back',
    'rpc_space_wanfa_yesu_enter_house_back',
]
coop.IDX_MAP.update({calculate_rpc_index(name): name for name in EXTRA_RPCS})


def _textify(value):
    """RPC Str values arrive as raw bytes; decode them for readable assertions."""
    if isinstance(value, bytes):
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError:
            return value
    if isinstance(value, list):
        return [_textify(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_textify(item) for item in value)
    if isinstance(value, dict):
        return {key: _textify(item) for key, item in value.items()}
    return value


class FlowPeer(coop.Peer):
    """Coop peer that also records every gate set_space_data frame."""

    def __init__(self, raw, properties):
        # Otherwise SimulatedClient consumes weather-only deltas into its
        # own dictionary before this peer can apply the wire update.
        raw.filter_notices = False
        self.space_data = {}
        self.space_history = []
        super().__init__(raw, properties)

    def _handle(self, method, msg):
        if method == 14:  # GATE_CLIENT['set_space_data']
            key = decode(msg.key)
            if type(key) is bytes:
                key = key.decode('utf-8', 'replace')
            if msg.HasField('value'):
                value = decode(msg.value)
                self.space_data[key] = value
            else:
                value = None
                self.space_data.pop(key, None)
            self.space_history.append((key, value))
            return
        if method == 10 and any(item.name.svalue == b'space_data' and not item.path
                                for item in msg.props):
            raise AssertionError('Root replacement calls _on_set_space_data(old)')
        before = len(self.inbox)
        super()._handle(method, msg)
        if len(self.inbox) > before:
            name, args = self.inbox[-1]
            self.inbox[-1] = (name, _textify(args))


class P8EDungeonFlowTest(OfflineTest):
    # Borrow the real-server loopback fixture without rerunning coop tests.
    asyncSetUp = coop.DungeonCoop.asyncSetUp
    asyncTearDown = coop.DungeonCoop.asyncTearDown
    open_peers = coop.DungeonCoop.open_peers
    make_team = coop.DungeonCoop.make_team

    async def new_peer(self, index, *, level=50, school=None):
        raw = await self.client().__aenter__()
        await raw.login(self.config.users[index])
        pid = await raw.create(f'少侠{index + 1}号')
        await raw.enter(pid)
        player = self.world.players[raw.entity.guid]
        self.assertIn('reverse_aggro_table', raw.properties)
        self.assertEqual(raw.properties['space_data'], {})
        peer = FlowPeer(raw, raw.properties)
        self.open_peers.append(peer)
        async with player.lock:
            def setup(state):
                state['base']['level'] = level
                state['base']['exp'] = self.world.tw.level_start(level)
                if school is not None and school != state['base']['school']:
                    state['base']['school'] = school
                    state['base']['old_school'] = school
                    state['skills'] = Combat.skills(self.world.tw, state['base'])
                growth.recalculate(state, self.world.tw, initial=True)
                return b'peer_setup'
            await self.world.change_locked(player, f'peer_setup_{index}', setup)
        await peer.drain(0.15)
        peer.inbox.clear()
        peer.teleports.clear()
        return peer, player

    # ------------------------------------------------------------- helpers
    async def _cancel_loop(self):
        task = self.mgr._loop_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.mgr._loop_task = None

    async def enter(self, spaceno, level=50):
        (peer, player, _), _ = await self.make_team(0, [], level=level)
        await peer.call('apply_enter_space', spaceno, b'', {})
        await peer.wait_for(lambda: bool(peer.teleports), desc=f'teleport {spaceno}')
        await peer.confirm_arrival()
        await peer.wait_for(
            lambda: player.actor.body.spaceno == spaceno and not player.pending,
            desc='confirmed arrival')
        inst = self.mgr.instance_for_player(player)
        self.assertIsNotNone(inst)
        # A tick during transfer excludes pending players. The snapshot
        # precedes confirmation, so it alone cannot establish a recipient
        # for Flow.flush once we stop the dungeon clock.
        await peer.wait_for(
            lambda: player.session.entity.wire_id in inst.members_in_space
            and 'fuben_info' in peer.space_data and 'quest_no' in peer.space_data,
            desc='confirmed dungeon membership and initial space data snapshot')
        await self._cancel_loop()
        self.clock = time.monotonic()
        self.wall = time.time()
        peer.inbox.clear()
        peer.teleports.clear()
        return peer, player, inst

    async def step(self, seconds=0.0, wall=0.0):
        self.clock += float(seconds)
        self.wall += float(wall)
        await self.mgr.tick(now_mono=self.clock, now_wall=self.wall)
        await asyncio.sleep(0.01)

    def move(self, player, pos):
        player.actor.body.position = tuple(float(v) for v in pos)

    def kill_mark(self, actor):
        actor.body.attrs['HP'] = 0
        actor.body.died = self.wall

    async def kill(self, actor):
        self.kill_mark(actor)
        await self.step(0)

    async def kill_wave(self, inst, serials):
        for serial in serials:
            actor = inst.by_serial[serial]
            self.kill_mark(actor)
        await self.step(0)

    async def press_trap(self, peer, player, inst, serial):
        row = inst.flow.traps[serial]
        self.move(player, row['position'])
        await self.step(0)
        trap_id, serial_text = await peer.wait_rpc(
            'rpc_trigger_interactive_trap',
            lambda args: str(serial) == args[1])
        self.assertEqual(serial_text, str(serial))
        await self.step(row['jiaohu_shijian'])
        await peer.call('rpc_instance_press_interactive_trap', trap_id)
        await peer.wait_rpc(
            'rpc_leave_interactive_trap',
            lambda args: args[0] == trap_id and args[1] == str(serial))
        await self.step(0)
        self.assertIn(serial, inst.flow.triggered_traps)
        return row

    async def step_trap(self, player, inst, serial):
        row = inst.flow.traps[serial]
        self.move(player, row['position'])
        await self.step(0)
        self.assertIn(serial, inst.flow.triggered_traps)
        return row

    def nav_pos(self, spaceno, nav_id):
        row = self.world.tw.rows[f'spaces.s{spaceno}.navipoint'][nav_id]
        return [float(v) for v in row['position']]

    def has_gap(self, reason):
        counts = getattr(self.world.app.gaps, 'counts', {})
        return any(key[0] == 'dungeon_flow' and key[2] == reason
                   for key in counts)

    def space_keys(self, peer, start=0):
        return [key for key, _ in peer.space_history[start:]]

    def wait_peer(self, peer, predicate, desc):
        return peer.wait_for(predicate, desc=desc)

    # -------------------------------------------------------- bot leader
    async def test_bot_leader_start_stop_and_outside_degradation(self):
        # Outside a dungeon: route answers with a stop receipt, never raises.
        outside, _ = await self.new_peer(1, level=50)
        await outside.call('bot_leader_start')
        stop = await outside.wait_rpc('bot_leader_enter')
        self.assertEqual(stop, ['stop'])
        self.assertFalse(outside.seen('bot_leader_operation'))

        # Inside 2040: navigate to quest 1's corresponding navipoint 29.
        peer, player, inst = await self.enter(2040, level=50)
        await peer.call('bot_leader_start')
        enter = await peer.wait_rpc('bot_leader_enter')
        self.assertEqual(enter, ['navigate'])
        op = await peer.wait_rpc('bot_leader_operation')
        self.assertEqual(op[:2], ['navigate', 'start_navigate'])
        args = op[2]
        self.assertEqual(args['pos'], self.nav_pos(2040, 29))
        self.assertEqual(args['radius'], 2.0)
        self.assertEqual(args['cid'], 0)

        # Stop consumes the active session and sends the stop receipt.
        await peer.call('bot_leader_stop')
        self.assertEqual(await peer.wait_rpc('bot_leader_enter'), ['stop'])
        active = getattr(self.world, '_hjyy_bot_leader_active', {})
        self.assertNotIn(player.session.entity.wire_id, active)

    async def test_dungeon_panel_click_preserves_owned_tracking_and_routes_navigation(self):
        peer, player, inst = await self.enter(2040)

        def track(state):
            chapter._start(state[chapter.TASKS], chapter.START)
            return b'chapter'

        await self.world.change(player.actor.guid, 'start_chapter', track)
        props = player.actor.properties
        before = props.snapshot_root(chapter.TASKS, View.OWNER)
        current = before[chapter.CURRENT].encode()
        rpc = 'rpc_change_current_task'
        invalid = ('task', rpc, 'invalid_id')
        for _ in range(5):
            await peer.call(rpc, [current, b'dungeon'])
        await peer.call('bot_leader_start')
        op = await peer.wait_rpc('bot_leader_operation')
        self.assertEqual(op[2]['pos'], self.nav_pos(2040, 29))
        self.assertEqual(self.server.gaps.counts[invalid], 0)
        self.assertEqual(props.snapshot_root(chapter.TASKS, View.OWNER), before)
        self.assertEqual(inst.flow.quest, 1)
        for pair in ([b'', b'dungeon'], [current, b'dungeon|2040|1']):
            await peer.call(rpc, pair)
        await peer.wait_for(lambda: self.server.gaps.counts[invalid] == 2)
        self.assertEqual(props.snapshot_root(chapter.TASKS, View.OWNER), before)
        other, _ = await self.new_peer(1)
        await other.call(rpc, [b'', b'dungeon'])
        await other.wait_for(lambda: self.server.gaps.counts[invalid] == 3)
        log = (self.root / 'logs/protocol.jsonl').read_bytes()
        self.assertNotIn(current, log)
        events = [json.loads(line) for line in log.splitlines()]
        self.assertEqual(sum(e.get('result') == 'dungeon' for e in events), 5)
        self.assertEqual(sum(e.get('slots') == ['current', 'dungeon_panel'] for e in events), 5)

    async def test_bot_leader_refreshes_on_quest_stage_change(self):
        peer, player, inst = await self.enter(2040, level=50)
        await peer.call('bot_leader_start')
        await peer.wait_rpc('bot_leader_enter')
        await peer.wait_rpc('bot_leader_operation')

        # trap50 -> event132 -> event134 after 5s -> quest 32 -> navipoint 30.
        await self.press_trap(peer, player, inst, 50)
        self.assertEqual(inst.flow.quest, 1)
        await self.step(4.9)
        self.assertEqual(inst.flow.quest, 1)
        await self.step(0.2)
        self.assertEqual(inst.flow.quest, 32)
        self.assertIn(1, inst.flow.created_traps)
        op = await peer.wait_rpc(
            'bot_leader_operation',
            lambda args: args[2].get('pos') == self.nav_pos(2040, 30))
        self.assertEqual(op[:2], ['navigate', 'start_navigate'])
        self.assertEqual(op[2]['cid'], 0)

    async def test_arrived_outside_prompt_gets_final_step_and_one_ui_action(self):
        peer, player, inst = await self.enter(2040)
        await peer.call('bot_leader_start')
        await peer.wait_rpc('bot_leader_operation')
        # R6 checked_position #300. Within the arrow radius, outside trap 50.
        self.move(player, (321.0014953613281, -217.75668334960938, 595.4595947265625))
        await self.step()
        row = inst.flow.traps[50]
        op = await peer.wait_rpc('bot_leader_operation')
        self.assertEqual(op, ['navigate', 'start_navigate',
                              dict(pos=list(row['position']), radius=0., cid=0)])
        self.assertFalse(peer.seen('rpc_trigger_interactive_trap'))
        self.move(player, row['position'])
        await self.step()
        token, serial = await peer.wait_rpc('rpc_trigger_interactive_trap')
        self.assertEqual(serial, '50')
        self.assertEqual(await peer.wait_rpc('bot_leader_operation'),
                         ['navigate', 'try_trigger_trap', {'cid': 0}])
        await peer.call('bot_leader_start')
        await self.step(row['jiaohu_shijian'])
        self.assertNotIn(50, inst.flow.triggered_traps)
        self.assertFalse(peer.seen('bot_leader_operation'))
        await peer.call('rpc_instance_press_interactive_trap', token)
        await peer.wait_rpc('rpc_leave_interactive_trap')
        await self.step()
        self.assertIn(50, inst.flow.triggered_traps)

    async def test_early_or_replayed_press_does_not_advance_a_different_stage(self):
        peer, player, inst = await self.enter(2040)
        point = inst.flow.traps[50]
        self.move(player, point['position'])
        await self.step()
        token, serial = await peer.wait_rpc('rpc_trigger_interactive_trap')
        self.assertEqual(serial, '50')
        await peer.call('rpc_instance_press_interactive_trap', token)
        await peer.call('bot_leader_start')
        await peer.wait_rpc('bot_leader_enter')
        self.assertNotIn(50, inst.flow.triggered_traps)
        self.assertFalse(peer.seen('rpc_leave_interactive_trap'))
        await self.step(point['jiaohu_shijian'])
        await peer.call('rpc_instance_press_interactive_trap', token)
        await peer.wait_rpc('rpc_leave_interactive_trap')
        await peer.call('rpc_instance_press_interactive_trap', token)
        await self.step()
        await self.step(5.1)
        self.assertEqual(inst.flow.quest, 32)
        self.assertEqual(inst.flow.fired_order.count(132), 1)
        self.assertFalse(peer.seen('rpc_leave_interactive_trap'))

    async def test_live_portal_is_per_entry_and_does_not_grant_an_event(self):
        peer, player, inst = await self.enter(2040)
        door = inst.flow.traps[51]
        for count in (1, 2):
            self.move(player, door['position'])
            await self.step()
            await peer.wait_for(lambda: len(peer.transforms) == count)
            self.assertEqual(peer.transforms[-1][0], door['chuansong_zuobiao'])
            self.assertEqual(player.actor.body.position, door['chuansong_zuobiao'])
            await self.step()
            self.assertEqual(len(peer.transforms), count)
            self.assertIn(51, inst.flow._active_trap_serials())
            self.assertEqual(inst.flow.quest, 1)

    async def test_warp_cannot_cross_a_view_or_connection_boundary(self):
        peer, player, inst = await self.enter(2050, level=65)
        flow = inst.flow
        event = next(k for k, r in flow.events.items() if r.get('tele_des'))
        pid = player.session.entity.wire_id
        old = [(player.session.session_id, player.view.epoch - 1), (None, player.view.epoch)]
        for generation in old:
            operations = [('warp', event, {pid: generation})]
            self.assertEqual(list(flow._ops_for(inst, player, operations)), [])
        self.assertFalse(peer.transforms)

    # ------------------------------------------------------- two players
    async def enter_team(self, spaceno, level=50):
        (leader, lp, _), members = await self.make_team(0, [1], level=level)
        await leader.call('apply_enter_space', spaceno, b'', {})
        vid, = await leader.wait_rpc('rpc_start_fuben_vote')
        for peer, _ in members:
            await peer.wait_rpc('rpc_start_fuben_vote')
            await peer.call('rpc_fuben_vote_result', vid, 'a')
        peers = [(leader, lp), *members]
        for peer, player in peers:
            await peer.wait_for(lambda p=peer: bool(p.teleports),
                                desc=f'teleport {spaceno}')
            await peer.confirm_arrival()
            await peer.wait_for(
                lambda p=player, s=spaceno: p.actor.body.spaceno == s and not p.pending,
                desc='confirmed arrival')
            await peer.wait_for(
                lambda p=peer: 'fuben_info' in p.space_data and 'quest_no' in p.space_data,
                desc='entry snapshot')
        inst = self.mgr.instance_for_player(lp)
        self.assertIsNotNone(inst)
        await leader.wait_for(
            lambda: all(player.session.entity.wire_id in inst.members_in_space for _, player in peers),
            desc='confirmed dungeon team membership')
        await self._cancel_loop()
        self.clock = time.monotonic()
        self.wall = time.time()
        for peer, _ in peers:
            peer.inbox.clear()
            peer.teleports.clear()
        return peers, inst

    async def test_event_door_consumption_is_per_player_until_close_or_wipe(self):
        peers, inst = await self.enter_team(2042, level=129)
        flow, row = inst.flow, inst.flow.traps[51]
        self.assertFalse(row.get('always_live'))
        self.assertNotIn(51, flow.created_traps)
        # Isolate the authored release and deletion independently of a run.
        flow._apply_action(self.world, inst, 17, flow.events[17], flow.events[17]['No'], self.clock)
        await self.step()
        door = inst.objects.traps[51]
        for i, (peer, player) in enumerate(peers):
            self.assertIn(door.guid, player.view.members)
            self.move(player, row['position'])
            await self.step()
            await peer.wait_for(lambda: len(peer.transforms) == 1)
            self.assertEqual(peer.transforms[-1][0], row['chuansong_zuobiao'])
            self.assertNotIn(door.guid, player.view.members)
            self.assertNotIn(51, flow.triggered_traps)
            self.assertEqual(len(flow.used_portals), i+1)
            await self.step()
            self.move(player, row['position'])
            await self.step()
            self.assertEqual(len(peer.transforms), 1)
        await self.mgr._reset_wipe(inst)
        self.assertFalse(flow.used_portals)
        flow._apply_action(self.world, inst, 137, flow.events[137], flow.events[137]['No'], self.clock)
        await self.step()
        self.assertNotIn(51, flow._active_trap_serials())
        self.assertNotIn(51, inst.objects.traps)

    async def test_two_players_share_flow_snapshots_and_updates(self):
        peers, inst = await self.enter_team(2040, level=50)
        (leader, lp), (member, mp) = peers
        flow = inst.flow

        for peer in (leader, member):
            self.assertEqual(peer.space_data['quest_no'], 1)
            self.assertEqual(peer.space_data['trap_target'], {})  # No tag/name for the client to resolve.
            self.assertIn(2040, peer.space_data['fuben_info'])
            self.assertEqual(peer.props['space_data']['fuben_info'],
                             peer.space_data['fuben_info'])
        self.assertEqual(flow.quest, 1)

        # BotInstService:35–42 sends a non-following member to the local
        # quest arrow. A forged leader request must not grant hosting.
        await leader.call('bot_leader_start')
        self.assertEqual(await leader.wait_rpc('bot_leader_enter'), ['navigate'])
        op = await leader.wait_rpc('bot_leader_operation')
        self.assertEqual(op[2]['pos'], self.nav_pos(2040, 29))
        await member.call('bot_leader_start')
        self.assertEqual(await member.wait_rpc('bot_leader_enter'), ['stop'])
        self.assertFalse(member.seen('bot_leader_operation'))

        # Standing on the interactive trap prompts both; one press advances the
        # shared DAG and withdraws the other client's stale prompt.
        row = flow.traps[50]
        self.move(lp, row['position'])
        self.move(mp, row['position'])
        await self.step(0)
        leader_trap, leader_serial = await leader.wait_rpc(
            'rpc_trigger_interactive_trap', lambda a: a[1] == '50')
        member_trap, member_serial = await member.wait_rpc(
            'rpc_trigger_interactive_trap', lambda a: a[1] == '50')
        self.assertEqual((leader_serial, member_serial), ('50', '50'))
        self.assertNotEqual(leader_trap, member_trap)
        await self.step(row['jiaohu_shijian'])
        await leader.call('rpc_instance_press_interactive_trap', leader_trap)
        await leader.wait_rpc(
            'rpc_leave_interactive_trap', lambda a: a[0] == leader_trap)
        await self.step(0)
        await self.step(0)
        await member.wait_rpc(
            'rpc_leave_interactive_trap', lambda a: a[1] == '50')
        self.assertIn(50, flow.triggered_traps)

        # The delayed ambush stage reaches both clients.
        await self.step(5.0)
        self.assertEqual(flow.quest, 32)
        for peer in (leader, member):
            self.assertEqual(peer.space_data['quest_no'], 32)

        # A step trap is shared: whoever walks in advances the stage once.
        row = flow.traps[1]
        self.move(lp, row['position'])
        self.move(mp, row['position'])
        await self.step(0)
        self.assertEqual(flow.quest, 34)
        self.assertIn(20, flow.created_traps)
        for peer in (leader, member):
            self.assertEqual(peer.space_data['quest_no'], 34)

        # trap20 prompts both; the member presses and both see quest 33.
        row = flow.traps[20]
        self.move(lp, row['position'])
        self.move(mp, row['position'])
        await self.step(0)
        member_trap, _ = await member.wait_rpc(
            'rpc_trigger_interactive_trap', lambda a: a[1] == '20')
        await leader.wait_rpc('rpc_trigger_interactive_trap', lambda a: a[1] == '20')
        await self.step(row['jiaohu_shijian'])
        await member.call('rpc_instance_press_interactive_trap', member_trap)
        await member.wait_rpc(
            'rpc_leave_interactive_trap', lambda a: a[0] == member_trap)
        await self.step(0)
        self.assertEqual(flow.quest, 33)
        for peer in (leader, member):
            self.assertEqual(peer.space_data['quest_no'], 33)

        # Each of 31..33 needs one press; alternate the pressing player.
        for serial, presser in ((31, leader), (32, member), (33, leader)):
            row = flow.traps[serial]
            self.move(lp, row['position'])
            self.move(mp, row['position'])
            await self.step(0)
            trap_id, text = await presser.wait_rpc(
                'rpc_trigger_interactive_trap',
                lambda a, s=serial: a[1] == str(s))
            self.assertEqual(text, str(serial))
            await self.step(row['jiaohu_shijian'])
            await presser.call('rpc_instance_press_interactive_trap', trap_id)
            await presser.wait_rpc(
                'rpc_leave_interactive_trap', lambda a, t=trap_id: a[0] == t)
            await self.step(0)
            self.assertIn(serial, flow.triggered_traps)
        await self.step(3.9)
        self.assertEqual(flow.quest, 33)
        await self.step(0.2)
        self.assertEqual(flow.quest, 2)
        self.assertEqual(set(flow.armed), {4})

        # Split the first wave between the two players; progress and the next
        # stage are shared even though each client killed different serials.
        await self.kill_wave(inst, range(3, 8))
        self.assertEqual(flow.quest, 2)
        self.assertEqual(set(flow.armed), {4})
        await self.kill_wave(inst, range(8, 12))
        self.assertEqual(flow.quest, 3)
        self.assertNotIn(4, flow.created_traps)
        await self.kill(inst.by_serial[20])
        self.assertEqual(flow.quest, 31)
        await self.kill(inst.by_serial[30])
        self.assertEqual(flow.quest, 4)
        await self.kill_wave(inst, range(31, 41))
        self.assertEqual(flow.quest, 5)
        self.assertIn(10, flow.fired_order)
        for peer in (leader, member):
            self.assertEqual(peer.space_data['quest_no'], 5)
        self.assertFalse(member.seen('bot_leader_operation'))

    async def test_follower_pause_survives_invalid_start_and_leader_change_stops_old_host(self):
        peers, inst = await self.enter_team(2040)
        (leader, lp), (member, mp) = peers
        original, successor = lp.session.entity.wire_id, mp.session.entity.wire_id
        self.mgr.monotonic = lambda: self.clock
        await member.call('team_follow')
        await member.wait_rpc('team_event', lambda a: a[:2] == [19, 1])
        await member.call('bot_fellow_enter_in_pause')
        await member.wait_for(lambda: successor in self.mgr.pauses)
        await member.call('bot_leader_start')
        self.assertEqual(await member.wait_rpc('bot_leader_enter'), ['stop'])
        self.assertIn(successor, self.mgr.pauses)
        await self.step(3)
        await member.call('bot_fellow_leave_from_pause')
        self.assertEqual(await member.wait_rpc('bot_fellow_enter'), ['follow'])
        self.assertFalse(member.seen('bot_leader_operation'))
        await member.call('team_stop_follow')
        await member.wait_rpc('team_event', lambda a: a[:2] == [24, 1])
        for old, new, pid in ((leader, member, successor), (member, leader, original)):
            await old.call('bot_leader_start')
            self.assertEqual(await old.wait_rpc('bot_leader_enter'), ['navigate'])
            op = await old.wait_rpc('bot_leader_operation')
            self.assertEqual(op[2]['pos'], self.nav_pos(2040, 29))
            await old.call('team_change_leader', pid)
            await old.wait_rpc('team_event', lambda a: a[:2] == [5, 1]
                               and a[2]['pid'] == _textify(pid))
            await self.step()
            self.assertEqual(inst.leader_pid, pid)
            self.assertEqual(await old.wait_rpc('bot_leader_enter'), ['stop'])
            self.assertFalse(old.seen('bot_leader_operation'))
            self.assertFalse(new.seen('bot_leader_operation'))
        self.assertFalse(getattr(self.world, '_hjyy_bot_leader_active', {}))

    # ------------------------------------------------------------- 2040/2041
    async def run_xianyu(self, spaceno, boss_a, boss_b):
        peer, player, inst = await self.enter(spaceno, level=50 if spaceno == 2040 else 58)
        flow = inst.flow

        # Entry snapshot and initial state.
        self.assertEqual(flow.quest, 1)
        self.assertFalse(inst.by_serial)
        self.assertEqual(flow.npcs_present, {k for k, r in flow.npcs.items() if r['is_loaded']})
        initial_keys = self.space_keys(peer)
        for key in ('fuben_info', 'quest_no', 'monster_target', 'trap_target'):
            self.assertIn(key, initial_keys)
        fuben = peer.space_data['fuben_info']
        self.assertIn(spaceno, fuben)
        self.assertEqual(fuben[spaceno]['pos'], [float(v) for v in inst.entrance])
        self.assertEqual(fuben[spaceno]['dir'], float(inst.orientation))
        self.assertEqual(fuben[spaceno]['hostnum'], 0)
        self.assertEqual(fuben[spaceno]['is_cs_fuben'], 0)
        self.assertGreater(fuben[spaceno]['timestamp'], 0)
        self.assertEqual(peer.space_data['quest_no'], 1)
        self.assertEqual(peer.space_data['monster_target'], {})
        self.assertEqual(peer.space_data['trap_target'], {})  # No tag/name for the client to resolve.
        # The avatar space_data map itself must expose fuben_info.
        self.assertEqual(peer.props['space_data']['fuben_info'], fuben)

        # Bot leader initial navigate target (quest 1 navipoint 29).
        await peer.call('bot_leader_start')
        self.assertEqual(await peer.wait_rpc('bot_leader_enter'), ['navigate'])
        start_op = await peer.wait_rpc('bot_leader_operation')
        self.assertEqual(start_op[2]['pos'], self.nav_pos(spaceno, 29))

        # A quest target alone cannot activate an explicitly delayed prompt.
        if 50 not in flow.created_traps:
            delay = flow.events[1]['next_event_delay'][flow.events[1]['next_event'].index(133)]
            await self.step(delay)
            self.assertIn(50, flow.created_traps)
        # trap50 -> event132 -> event134 (5s) -> quest 32 + trap1.
        await self.press_trap(peer, player, inst, 50)
        await self.step(5.0)
        self.assertEqual(flow.quest, 32)
        self.assertIn(1, flow.created_traps)
        self.assertIn(32, flow.quests)

        # trap1 (step trap) -> event60 quest 34 + trap20.
        await self.step_trap(player, inst, 1)
        self.assertEqual(flow.quest, 34)
        self.assertIn(20, flow.created_traps)

        # trap20 (interactive) -> event61 cutscene 204000 + quest 33 + traps 31..33.
        await self.press_trap(peer, player, inst, 20)
        self.assertEqual(flow.quest, 33)
        self.assertEqual({31, 32, 33} & flow.created_traps, {31, 32, 33})
        await self.wait_peer(
            peer, lambda: any(k == 'space_events_61' for k in peer.space_data),
            'cutscene 204000')
        self.assert_movie(peer, 61, 204000)

        # traps 31..33 -> TRAP_CHECK 62 (4s delay) -> event63 -> release 3..11 + quest2.
        for serial in (31, 32, 33):
            await self.press_trap(peer, player, inst, serial)
            self.assertEqual(await peer.wait_rpc('rpc_space_popo_event'),
                             [flow.traps[serial]['trigger_event']])
        self.assertEqual(flow.quest, 33)
        await self.step(3.9)
        self.assertEqual(flow.quest, 33)
        await self.step(0.2)
        self.assertEqual(flow.quest, 2)
        self.assertEqual(flow.armed, {4: flow.events[4]})
        self.assertEqual(
            peer.space_data['monster_target'],
            self.expected_targets(inst, (3, 4, 5, 6, 7, 8, 9, 10, 11)))
        await self.step()
        attack = await peer.wait_rpc('bot_leader_operation', lambda a: a[1] == 'start_kill_monsters')
        self.assertEqual(attack[0], 'kill_monsters')
        self.assertEqual(set(attack[2]), {'ID', 'No', 'last_navi_point', 'cid'})
        self.assertEqual(set(attack[2]['ID']),
                         {_textify(inst.by_serial[i].entity.wire_id) for i in range(3, 12)})
        self.assertEqual(set(attack[2]['No']), set(peer.space_data['monster_target']))

        # jinzhan_chufa_event, not a synthetic bridge, creates event 10.
        await self.kill_wave(inst, range(3, 12))
        self.assertEqual(flow.quest, 3)
        self.assertNotIn(10, flow.fired)
        self.assertNotIn(4, flow.created_traps)
        await self.step()
        await peer.wait_rpc('bot_leader_operation', lambda a:
                            _textify(inst.by_serial[20].entity.wire_id) in a[2].get('ID', ()))
        inst.by_serial[20].body.target = player.session.entity.wire_id
        await self.step()
        self.assertEqual(flow.quest, 31)
        inst.by_serial[30].body.target = player.session.entity.wire_id
        await self.step()
        self.assertEqual(flow.quest, 4)
        self.assertIn(10, flow.fired_order)
        self.assertNotIn(4, flow.created_traps)
        self.assertFalse(flow.gaps)
        self.assertEqual(set(flow.armed), {11})
        for serial in range(30, 42):
            self.assertIn(serial, inst.by_serial)

        # DungeonKillRequest:35–50 adds all three template counters
        # with this same name. The goal is 11 kills from 12 placements.
        self.assertEqual(sum(pair[1] for pair in peer.space_data['monster_target'].values()), 11)

        # Kill wave 30..41 -> event11 completes and event13 releases
        # 50..54/81..86 and only then arms trap 4.
        await self.kill_wave(inst, range(30, 42))
        self.assertEqual(flow.quest, 5)
        for serial in (50, 51, 52, 53, 54, 81, 82, 83, 84, 85, 86):
            self.assertIn(serial, inst.by_serial)

        # trap4 (step trap) -> event12 cutscene 204006 + quest6 + wait 9 of wave 2.
        await self.step_trap(player, inst, 4)
        self.assertEqual(flow.quest, 6)
        self.assert_movie(peer, 12, 204006)
        self.assertEqual(set(flow.armed), {14})
        self.assertEqual(sum(pair[1] for pair in peer.space_data['monster_target'].values()), 9)

        # Kill wave 50..54,81..86 -> event14 -> event40 dialog quest7 + traps 5..9.
        await self.kill_wave(inst, (50, 51, 52, 53, 54, 81, 82, 83, 84, 85, 86))
        self.assertEqual(flow.quest, 7)
        self.assertEqual(set(flow.created_traps) & {5, 6, 7, 8, 9}, {5, 6, 7, 8, 9})
        self.assertEqual(flow.trap_target, {2: [0, 5]})
        self.assertEqual(peer.space_data['trap_target'], {2: [0, 5]})
        self.assertEqual(set(flow.trap_checks), {50})

        # traps 5..9 -> TRAP_CHECK 50 (6s) -> event15,16,17,18,... -> quest8 + boss A.
        for serial in (5, 6, 7, 8, 9):
            await self.press_trap(peer, player, inst, serial)
        self.assertEqual(flow.quest, 7)
        await self.step(5.9)
        self.assertEqual(flow.quest, 7)
        await self.step(0.2)
        self.assertEqual(flow.quest, 8)
        self.assertIn(boss_a, inst.boss_actors)
        self.assertEqual(inst.boss_actors[boss_a].placement, 70)
        await self.check_warp(peer, player, flow, 16)
        self.assert_movie(peer, 15, 204002)

        # Boss A combat -> boss_in_battle key, then kill -> event19 + boss B + quest9.
        boss_a_actor = inst.boss_actors[boss_a]
        boss_a_actor.body.target = player.session.entity.wire_id
        await self.step(0)
        key_a = f'boss_in_battle_{boss_a}_70'
        await self.wait_peer(
            peer, lambda: key_a in peer.space_data and key_a in peer.props.get('space_data', {}),
            'boss A battle key')
        self.assertEqual(peer.space_data[key_a], 1)

        await self.kill(boss_a_actor)
        self.assertEqual(flow.quest, 9)
        self.assertIn(boss_b, inst.boss_actors)
        self.assertEqual(inst.boss_actors[boss_b].placement, 80)
        self.assertNotIn(key_a, peer.props.get('space_data', {}))
        self.assertNotIn(key_a, peer.space_data)
        self.assert_movie(peer, 19, 204007)
        self.assertEqual(peer.space_data['space_events_70'], 70)

        # Boss B combat key + kill -> event22 cutscene quest10, clear + boss rewards.
        boss_b_actor = inst.boss_actors[boss_b]
        boss_b_actor.body.target = player.session.entity.wire_id
        await self.step(0)
        key_b = f'boss_in_battle_{boss_b}_80'
        await self.wait_peer(
            peer, lambda: key_b in peer.space_data, 'boss B battle key')
        await self.kill(boss_b_actor)
        self.assertEqual(flow.quest, 10)
        self.assertIsNotNone(inst.finish_at)
        self.assertEqual(set(inst.settled_bosses), {boss_a, boss_b})
        self.assert_movie(peer, 22, 204005)
        self.assertEqual(peer.space_data['space_events_71'], 71)
        self.assertNotIn(key_b, peer.props.get('space_data', {}))
        await peer.wait_rpc('rpc_instance_get_email_reward')

        # OVER is scheduled 300s after event22; before that flow is not ended.
        self.assertFalse(flow.ended)
        self.assertIn(24, [serial for due, seq, serial in flow.scheduled])
        self.assertIn('forsee_space_events_24', peer.space_data)
        await self.step(300.0)
        self.assertTrue(flow.ended)
        self.assertEqual(flow.over_event, 24)
        self.assertNotIn('forsee_space_events_24', peer.space_data)
        # on_flow_over must not duplicate clear mail/rpc when finish_at exists.
        # wait_rpc already consumed the single clear receipt; OVER must not
        # send a second rpc_instance_get_email_reward / clear mail.
        self.assertFalse(peer.seen('rpc_instance_get_email_reward'))
        await peer.call('apply_quit_space')
        await peer.wait_rpc('on_teleport_in')
        await peer.confirm_arrival()
        await self._cancel_loop()
        await peer.drain()
        self.assertFalse(peer.props['space_data'].get('fuben_info'))
        await peer.call('apply_back_to_fuben_space', inst.space_id)
        await peer.drain()
        self.assertFalse(peer.seen('on_teleport_in'))
        self.assertNotEqual(player.actor.body.spaceno, inst.spaceno)

    async def test_abandoned_copy_withdraws_only_its_own_return_panel(self):
        peer, player, inst = await self.enter(2040)
        await peer.call('apply_quit_space')
        await peer.wait_rpc('on_teleport_in')
        await peer.confirm_arrival()
        await self._cancel_loop()
        await peer.wait_for(lambda: not player.pending)
        self.assertIn(inst.spaceno, peer.props['space_data']['fuben_info'])
        await self.step()
        self.assertIsNotNone(inst.empty_since)
        await self.step(inst.empty_since + dmod.EMPTY_GRACE_SECONDS + .1 - self.clock)
        await peer.wait_rpc('rpc_one_team_dungeon_destroy')
        self.assertTrue(inst.destroyed)
        self.assertFalse(peer.props['space_data'].get('fuben_info'))
        self.assertNotIn('quest_no', peer.space_data)

    async def test_destroy_old_copy_does_not_hide_new_instance_return_panel(self):
        peer, player, old = await self.enter(2040, level=80)
        await peer.call('apply_quit_space')
        await peer.wait_rpc('on_teleport_in')
        await peer.confirm_arrival()
        await self._cancel_loop()
        await peer.wait_for(lambda: not player.pending)
        await peer.call('apply_enter_space', 2050, b'', {})
        await peer.wait_rpc('on_teleport_in')
        await peer.confirm_arrival()
        await self._cancel_loop()
        await peer.wait_for(lambda: not player.pending)
        active = self.mgr.instance_for_player(player)
        self.assertEqual(active.spaceno, 2050)
        await self.mgr._destroy_instance(old, notify=True)
        await peer.drain()
        self.assertFalse(peer.seen('rpc_one_team_dungeon_destroy'))
        self.assertIn(active.spaceno, peer.props['space_data']['fuben_info'])
        self.assertIs(self.mgr.panel_for_player(player), active)

    def assert_movie(self, peer, serial, animation):
        info = peer.space_data[f'space_events_{serial}']
        self.assertEqual(set(info), {'No', 'id'})
        self.assertEqual(info['No'], animation)
        callback = info['id']
        validate_client_id(callback.encode() if isinstance(callback, str) else callback)

    async def check_warp(self, peer, player, flow, serial):
        row = flow.events[serial]
        count = len(peer.transforms)
        self.assertNotIn(f'space_events_{serial}', peer.space_data)
        await self.step(row['tele_delay'])
        await peer.wait_for(lambda: len(peer.transforms) > count)
        self.assertEqual(peer.space_data[f'space_events_{serial}'], serial)
        self.assertEqual(player.actor.body.position, row['tele_des'])
        self.assertEqual(player.actor.body.yaw, row['tele_face'])
        self.assertEqual(peer.transforms[-1], (row['tele_des'], row['tele_face']))
        await self.step()
        self.assertEqual(len(peer.transforms), count + 1)

    def expected_targets(self, inst, serials):
        result = {}
        for serial in serials:
            number = inst.flow.monsters[serial]['monster_no']
            result.setdefault(number, [0, 0])[1] += 1
        return result

    async def test_2040_xianyu_rookie_full_flow(self):
        await self.run_xianyu(2040, 18017, 22007)

    async def test_2041_xianyu_adept_full_flow(self):
        await self.run_xianyu(2041, 18200, 18201)

    # ----------------------------------------------------------------- 2050
    async def test_2050_wanjie_villa_full_flow(self):
        peer, player, inst = await self.enter(2050, level=80)
        flow = inst.flow

        self.assertEqual(flow.quest, 1)
        self.assertEqual(inst.by_serial, {})
        self.assertEqual(inst.boss_actors, {})
        self.assertEqual(peer.space_data['quest_no'], 1)
        self.assertEqual(peer.space_data['trap_target'], {})  # No tag/name for the client to resolve.
        self.assertEqual(peer.space_data['space_events_2'], 2)
        self.assertIn(1, flow.created_traps)
        self.assertIn(2050, peer.space_data['fuben_info'])
        self.assertEqual(peer.props['space_data']['fuben_info'], peer.space_data['fuben_info'])

        # Bot leader fallback: no navipoint rows in 2050; guide to trap1.
        await peer.call('bot_leader_start')
        self.assertEqual(await peer.wait_rpc('bot_leader_enter'), ['navigate'])
        op = await peer.wait_rpc('bot_leader_operation')
        self.assertEqual(op[2]['pos'], [float(v) for v in flow.traps[1]['position']])

        # trap1 (step) -> event201 -> 4s -> event3 cutscene 205002, quest2,
        # release boss 18027 serial 1, teleport event6, wait7, revive8.
        await self.step_trap(player, inst, 1)
        self.assertEqual(flow.quest, 1)
        await self.step(3.9)
        self.assertEqual(flow.quest, 1)
        await self.step(0.2)
        self.assertEqual(flow.quest, 2)
        self.assertIn(18027, inst.boss_actors)
        self.assertEqual(inst.boss_actors[18027].placement, 1)
        await self.check_warp(peer, player, flow, 6)
        self.assert_movie(peer, 3, 205002)
        self.assertIn(201, flow.revive_points)

        # Boss 18027 battle + kill -> boss reward 9 + cutscene 205001 (10) ->
        # NPC_PUT quest3. OPEN/DETECT must wait for the room objective.
        boss1 = inst.boss_actors[18027]
        boss1.body.target = player.session.entity.wire_id
        await self.step(0)
        key1 = 'boss_in_battle_18027_1'
        await self.wait_peer(peer, lambda: key1 in peer.space_data, 'boss 18027 battle key')
        await self.kill(boss1)
        await peer.wait_rpc('rpc_instance_yesu_wanfa_init')
        self.assertEqual(flow.quest, 3)
        self.assertNotIn(2, flow.created_traps)
        self.assertTrue(flow.gameplay_checks)
        chooser = flow.npcs[flow.quests[flow.quest]['duiying_npc_id']]
        self.move(player, chooser['position'])
        await self.step()
        op = await peer.wait_rpc('bot_leader_operation', lambda a: a[1] == 'try_interact_npc')
        self.assertEqual(op, ['navigate', 'try_interact_npc',
                              {'npc_sid': chooser['serial_id'], 'spaceno': inst.spaceno, 'cid': 0}])
        npc_id = next(wire for kind, wire, data in peer.scene_objects.values()
                      if kind == b'Npc' and data['No'] == chooser['npc_no'])
        args = dict(npc_id=npc_id, npc_no=chooser['npc_no'])
        await peer.call('chat_with_npc_begin', args)
        await peer.call('space_wanfa_yesu_get_house_status')
        ok, rooms = await peer.wait_rpc('rpc_space_wanfa_yesu_get_house_status_back')
        self.assertTrue(ok)
        self.assertEqual(rooms, {room: [1, []] for room in range(1, 6)})
        await peer.call('chat_with_npc_end', args)
        await peer.call('space_wanfa_yesu_try_enter_house', 1)
        ok, rooms = await peer.wait_rpc('rpc_space_wanfa_yesu_enter_house_back')
        self.assertTrue(ok)
        self.assertEqual(rooms[1], [2, [_textify(player.session.entity.wire_id)]])
        child = flow.room_options['room1_no']
        await peer.wait_rpc('on_teleport_in', lambda a: a[0] == child)
        self.assertEqual(peer.teleports[-1][1], inst.space_id)
        self.assertEqual(peer.teleports[-1][2], self.world.tw.get('scene_info', child)['entrance'])
        await peer.confirm_arrival()
        await self.step()
        self.assertIs(self.mgr.instance_for_player(player), inst)
        self.assertEqual(player.actor.body.spaceno, child)
        self.assertEqual(self.mgr._wipe_spawn_point(inst, player)[0], peer.teleports[-1][2])
        self.assertEqual(peer.space_data['yesu_select_house_key'], {1: player.session.entity.wire_id})
        self.assertEqual(peer.space_data['yesu_select_house_key_ex'][1], [2, [player.session.entity.wire_id]])
        await peer.wait_rpc('bot_leader_operation',
                            lambda a: a[:2] == ['yesu_kill_monsters', 'start_kill_monsters'])
        targets = sorted(flow.room_targets[1])
        self.assertEqual(len(targets), 5)
        await self.kill_wave(inst, targets[:-1])
        self.assertNotIn(2, flow.created_traps)
        await self.kill(inst.by_serial[targets[-1]])
        self.assertTrue(flow.gameplay_done)
        self.assertEqual(flow.quest, 5)
        self.assertIn(2, flow.created_traps)
        self.assert_movie(peer, 10, 205001)
        self.assertEqual(peer.space_data['space_events_9'], 9)
        self.assertFalse(self.has_gap('SERVER_DRAFT_POLICY:open_gameplay_no_server_sim'))
        self.assertFalse(self.has_gap('SERVER_DRAFT_POLICY:auto_advance_gameplay_detect'))
        self.assertEqual(peer.space_data['space_events_15'], 15)
        self.assertEqual(flow.weather, 6)
        self.assertEqual(flow.time_setting, 1)
        self.assertNotIn('space_events_33', peer.space_data)
        self.assertNotIn(key1, peer.props.get('space_data', {}))
        gate = flow.room_exits[1][0]
        self.move(player, gate['position'])
        await self.step()
        await peer.wait_for(lambda: any(kind == b'Npc' and data['No'] == gate['npc_no']
                                        for kind, _, data in peer.scene_objects.values()))
        await self.step()
        op = await peer.wait_rpc('bot_leader_operation', lambda a: a[0] == 'yesu_huihe'
                                 and a[1] == 'try_interact_npc')
        self.assertEqual(op[2], {'npc_sid': gate['serial_id'], 'spaceno': child, 'cid': 0})
        await peer.call('subspace_back_parent_space')
        await peer.wait_rpc('on_teleport_in', lambda a: a[0] == inst.spaceno)
        self.assertEqual(peer.teleports[-1][2], chooser['position'])
        await peer.confirm_arrival()
        await self.step()
        self.assertEqual(player.actor.body.spaceno, inst.spaceno)
        self.assertEqual(peer.props['weather']['current_weather'], flow.events[31]['weather_id'])
        self.assertEqual(peer.props['weather']['fuben_shichen'], flow.events[32]['change_time'])
        self.assertEqual(peer.space_data.get('space_events_33'), 33)
        await flow.send_snapshot(self.world, inst, player, self.mgr)
        await peer.drain()
        self.assertEqual(self.space_keys(peer).count('space_events_33'), 1)

        # trap2 -> event34 wave 30..39 + quest6 -> event35 wait10 quest7 + trap3.
        await self.step_trap(player, inst, 2)
        self.assertEqual(flow.quest, 6)
        for serial in range(30, 40):
            self.assertIn(serial, inst.by_serial)
        self.assertNotIn(3, flow.created_traps)
        self.assertEqual(set(flow.armed), {35})

        await self.kill_wave(inst, range(30, 40))
        self.assertEqual(flow.quest, 7)
        self.assertNotIn(35, flow.armed)
        self.assertIn(3, flow.created_traps)

        # trap3 -> event36 wave 40..49 quest8 -> event37 wait10 quest9 + trap4.
        await self.step_trap(player, inst, 3)
        self.assertEqual(flow.quest, 8)
        for serial in range(40, 50):
            self.assertIn(serial, inst.by_serial)
        self.assertNotIn(4, flow.created_traps)
        await self.kill_wave(inst, range(40, 50))
        self.assertEqual(flow.quest, 9)

        # trap4 -> event38 cutscene 205006 quest10, boss 18016 serial 50,
        # wait40 quest11 + trap9, teleport41, revive42.
        await self.step_trap(player, inst, 4)
        self.assertEqual(flow.quest, 10)
        self.assertIn(18016, inst.boss_actors)
        self.assertEqual(inst.boss_actors[18016].placement, 50)
        self.assertNotIn(9, flow.created_traps)
        self.assert_movie(peer, 38, 205006)
        await self.check_warp(peer, player, flow, 41)
        self.assertIsNotNone(flow.time_setting)

        # Boss 18016 kill -> event43 boss reward 18016.
        boss2 = inst.boss_actors[18016]
        boss2.body.target = player.session.entity.wire_id
        await self.step(0)
        key2 = 'boss_in_battle_18016_50'
        await self.wait_peer(peer, lambda: key2 in peer.space_data, 'boss 18016 battle key')
        await self.kill(boss2)
        self.assertEqual(flow.quest, 11)
        self.assertIn(9, flow.created_traps)
        self.assertEqual(peer.space_data['space_events_43'], 43)
        self.assertNotIn(key2, peer.props.get('space_data', {}))

        # trap9 -> event44 wave 62..66 quest12 -> event45 wait5 quest13 + trap5.
        await self.step_trap(player, inst, 9)
        self.assertEqual(flow.quest, 12)
        for serial in range(62, 67):
            self.assertIn(serial, inst.by_serial)
        self.assertNotIn(5, flow.created_traps)
        await self.kill_wave(inst, range(62, 67))
        self.assertEqual(flow.quest, 13)

        # trap5 -> event46 cutscene 205008 quest14, boss 18028 serial 61,
        # wait49, teleport48, revive53.
        await self.step_trap(player, inst, 5)
        self.assertEqual(flow.quest, 14)
        self.assertIn(18028, inst.boss_actors)
        self.assertEqual(inst.boss_actors[18028].placement, 61)
        self.assert_movie(peer, 46, 205008)
        await self.check_warp(peer, player, flow, 48)

        # Boss 18028 kill -> event50 cutscene 205009 quest15, boss reward 52,
        # clear settlement, OVER 51 scheduled +300s.
        boss3 = inst.boss_actors[18028]
        boss3.body.target = player.session.entity.wire_id
        await self.step(0)
        key3 = 'boss_in_battle_18028_61'
        await self.wait_peer(peer, lambda: key3 in peer.space_data, 'boss 18028 battle key')
        await self.kill(boss3)
        self.assertEqual(flow.quest, 15)
        self.assertIsNotNone(inst.finish_at)
        self.assertEqual(set(inst.settled_bosses), {18027, 18016, 18028})
        self.assert_movie(peer, 50, 205009)
        self.assertEqual(peer.space_data['space_events_52'], 52)
        self.assertNotIn(key3, peer.props.get('space_data', {}))
        await peer.wait_rpc('rpc_instance_get_email_reward')
        self.assertFalse(flow.ended)
        self.assertIn(51, [serial for due, seq, serial in flow.scheduled])
        # subspace_options[1]: 19 starts the plot, only room 1 uses 20 -> 25.
        self.assertEqual(flow.fired.intersection(range(19, 30)), {19, 20, 25})
        await self.step(300.0)
        self.assertTrue(flow.ended)
        self.assertEqual(flow.over_event, 51)
        # wait_rpc already consumed the single clear receipt; OVER must not
        # send a second rpc_instance_get_email_reward / clear mail.
        self.assertFalse(peer.seen('rpc_instance_get_email_reward'))

    async def test_flow_and_bot_operations_wait_for_another_tasks_player_lock(self):
        from hjyy.entities.avatar_members import imp_bot_leader
        peer, player, inst = await self.enter(2040, level=50)
        flow = inst.flow
        # Each entry point is called by a different task while another task
        # owns the role. No operation may treat locked() as lock ownership.
        operations = (
            lambda: flow.tick(inst, self.mgr, self.clock, self.wall,
                              {player.session.entity.wire_id}),
            lambda: flow.flush(self.world, inst, self.mgr),
            lambda: flow.send_snapshot(self.world, inst, player),
            lambda: imp_bot_leader.start(player.session, 'bot_leader_start', ()),
            lambda: self.mgr.on_relogin(player),
        )
        for operation in operations:
            flow.outbox = flow.snapshot_ops(inst, self.wall)
            async with player.lock:
                task = asyncio.create_task(operation())
                await asyncio.sleep(0.02)
                blocked = not task.done()
            await asyncio.wait_for(task, 3)
            self.assertTrue(blocked, operation)
        await self._cancel_loop()

    async def test_login_with_prior_boss_counter_only_updates_owner_child(self):
        peer, player = await self.new_peer(0)
        boss = self.world.tw.get('fuben_rewards', 2040)['boss_no'][0]

        def record(state):
            self.assertTrue(self.mgr.consume_boss(state, 2040, boss, time.time()))
            return b'counter'

        await self.world.change(player.actor.guid, 'boss_counter', record)
        await peer.close()
        self.open_peers.remove(peer)
        await self.wait_empty()
        raw = await self.client().__aenter__()
        avatars = await raw.login(self.config.users[0])
        await raw.enter(avatars[0]['id'])
        rejoined = FlowPeer(raw, raw.properties)
        self.open_peers.append(rejoined)
        await rejoined.wait_for(lambda: 'fuben_times' in rejoined.props['space_data'])
        self.assertEqual(rejoined.props['space_data']['fuben_times'][2040][boss], 1)
        self.assertNotIn('fuben_info', rejoined.props['space_data'])
        self.assertEqual(rejoined.space_history, [])
        other, _ = await self.new_peer(1)
        await other.wait_for(lambda: raw.entity.guid in other.nearby)
        self.assertNotIn('space_data', other.nearby[raw.entity.guid])

    async def test_real_relogin_restores_flow_and_return_to_instance(self):
        peer, player, inst = await self.enter(2040, level=50)
        await self.press_trap(peer, player, inst, 50)
        await self.step(5.0)
        await self.step_trap(player, inst, 1)
        await self.press_trap(peer, player, inst, 20)
        self.assertEqual(inst.flow.quest, 33)
        pid, old_guid = player.session.entity.wire_id, player.actor.guid
        await peer.call('bot_leader_start')
        await peer.wait_rpc('bot_leader_operation')
        await peer.close()
        self.open_peers.remove(peer)
        await peer.wait_for(lambda: not self.world.players, desc='offline role released')
        self.assertNotIn(pid, getattr(self.world, '_hjyy_bot_leader_active', {}))
        # The normal login starts at the saved world location. It must restore
        # the surviving instance's return panel without a direct on_relogin call.
        raw = await self.client().__aenter__()
        avatars = await raw.login(self.config.users[0])
        await raw.enter(avatars[0]['id'])
        rejoined = FlowPeer(raw, raw.properties)
        self.open_peers.append(rejoined)
        await rejoined.wait_for(
            lambda: 2040 in rejoined.props.get('space_data', {}).get('fuben_info', {}),
            desc='real login return panel')
        new_player = self.world.players[raw.entity.guid]
        self.assertNotEqual(new_player.actor.guid, old_guid)
        self.assertEqual(inst.member_guids[pid], new_player.actor.guid)
        self.assertTrue(inst.member_online[pid])
        self.assertEqual(new_player.actor.body.spaceno, self.config.spaceno)
        self.assertNotIn(pid, inst.members_in_space)
        # No dungeon quest/event frame may overwrite the external scene.
        self.assertEqual(rejoined.space_history, [])
        self.assertNotIn('quest_no', rejoined.space_data)
        self.assertNotIn('space_events_61', rejoined.space_data)
        await rejoined.call('rpc_change_current_task', [b'', b'dungeon'])
        await rejoined.call('apply_back_to_fuben_space', inst.space_id)
        await rejoined.wait_rpc('on_teleport_in')
        self.assertEqual(self.server.gaps.counts['task', 'rpc_change_current_task', 'invalid_id'], 0)
        await rejoined.confirm_arrival()
        await rejoined.wait_for(lambda: not new_player.pending, desc='rejoined arrival')
        self.assertIs(self.mgr.instance_for_player(new_player), inst)
        await rejoined.wait_for(lambda: rejoined.space_data.get('quest_no') == 33,
                                desc='returned instance flow snapshot')
        self.assertNotIn('space_events_61', rejoined.space_data)
        self.assertEqual(inst.flow.quest, 33)
        self.assertFalse(rejoined.seen('bot_leader_operation'))
        await rejoined.call('bot_leader_start')
        self.assertEqual((await rejoined.wait_rpc('bot_leader_operation'))[:2],
                         ['navigate', 'start_navigate'])
        await self._cancel_loop()

    # ------------------------------------------------------- reconnect / join
    async def test_reconnect_and_back_resend_full_snapshot(self):
        peer, player, inst = await self.enter(2040, level=50)
        flow = inst.flow
        # Advance to quest 33 with emitted cutscene event61 and trap_target.
        await self.press_trap(peer, player, inst, 50)
        await self.step(5.0)
        await self.step_trap(player, inst, 1)
        await self.press_trap(peer, player, inst, 20)
        self.assertEqual(flow.quest, 33)
        self.assertEqual(peer.space_data['quest_no'], 33)
        self.assertEqual(peer.space_data['trap_target'], {1: [0, 3]})
        self.assertIn('space_events_61', peer.space_data)

        # Reconnect while still a member: restore state without replaying one-shot events.
        mark = len(peer.space_history)
        await self.mgr.on_relogin(player)
        await peer.wait_for(
            lambda: len(peer.space_history) > mark and any(
                k == 'trap_target' for k, _ in peer.space_history[mark:]),
            desc='relogin snapshot')
        resent = dict(peer.space_history[mark:])
        self.assertEqual(resent['quest_no'], 33)
        self.assertEqual(resent['trap_target'], {1: [0, 3]})
        self.assertNotIn('space_events_61', resent)
        self.assertIn(2040, resent['fuben_info'])
        self.assertIn('monster_target', resent)

        # Temporary exit clears tasks but retains the ticket for a full resync.
        mark = len(peer.space_history)
        await peer.call('apply_quit_space')
        await peer.wait_for(
            lambda: ('quest_no', None) in peer.space_history[mark:],
            desc='clear space data on exit')
        self.assertNotIn('quest_no', peer.space_data)
        self.assertNotIn(('quest_no', 0), peer.space_history)
        await peer.wait_rpc('on_teleport_in')
        await peer.confirm_arrival()
        self.assertIn(2040, peer.props['space_data']['fuben_info'])
        await self._cancel_loop()

        mark = len(peer.space_history)
        await peer.call('apply_back_to_fuben_space', inst.space_id)
        await peer.wait_rpc('on_teleport_in')
        await peer.confirm_arrival()
        await peer.wait_for(
            lambda: any(k == 'quest_no' and v == 33 for k, v in peer.space_history[mark:]),
            desc='back snapshot quest 33')
        resent = dict(peer.space_history[mark:])
        self.assertEqual(resent['quest_no'], 33)
        self.assertNotIn('space_events_61', resent)
        self.assertIn(2040, resent['fuben_info'])
        self.assertEqual(peer.props['space_data']['fuben_info'], resent['fuben_info'])
        await self._cancel_loop()


class FlowPolicyTest(unittest.IsolatedAsyncioTestCase):
    """Synthetic table checks for SERVER_DRAFT_POLICY safe advancement."""

    async def test_unsupported_event_and_empty_wait_kill_block_completion(self):
        events = {
            1: {'serial_id': 1, 'No': 1, 'next_event': (2,)},
            2: {'serial_id': 2, 'No': 23, 'monsters_id_detected': (),
                'number_killed': 1, 'next_event': (3,)},
            3: {'serial_id': 3, 'No': 99, 'next_event': (4,)},
            4: {'serial_id': 4, 'No': 2},
        }
        for index, reason in ((2, 'invalid_wait_kill'), (3, 'unsupported_event_type_99')):
            with self.subTest(index=index):
                events[1]['next_event'] = (index,)
                flow = DungeonFlow(
                    9999, events, {1: {'panel_info': 'p', 'details': 'd'}}, {}, {}, {}, {},
                    {}, {}, (), 50, (1, 99))
                gaps = []
                world = SimpleNamespace(tw=None, app=SimpleNamespace(
                    gaps=SimpleNamespace(record=lambda *a: gaps.append(a))))
                inst = SimpleNamespace(space_id=new_id())
                flow.start(world, inst, 10.0)
                flow.pump(world, inst, 1000.0)
                self.assertFalse(flow.ended)
                self.assertFalse(flow.ready_for_clear())
                self.assertNotIn(4, flow.fired_order)
                self.assertIn(index, flow.armed if index == 2 else flow.blocked)
                self.assertIn(reason, [entry[2] for entry in gaps])


if __name__ == '__main__':
    unittest.main()
