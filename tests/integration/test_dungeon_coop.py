"""Integration tests for Wave 3 5-person dungeon co-op over real loopback sockets."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import time
from unittest import mock

from generated import common_pb2 as pb

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import dungeon as dmod, growth, mail, p11_fair_lunjian, piaomiaolu
from hjyy.services.combat import Combat
from hjyy.services.equipment import BAG as EQUIP_BAG
from hjyy.storage import emails as email_store
from hjyy.sync.schema import View
from hjyy.services.task_items import NORMAL_BAG
from hjyy.services.item_routing import destination
from tests.integration.dungeon_character import clear_box
from tests.simulator.protocol import apply_area_updates, read_area_fields, read_prop
from tests.e2e.support import OfflineTest

RPC_NAMES = [
    'on_teleport_in', 'on_teleport_out', 'on_transform_updated', 'client_sync',
    'rpc_enter_space_back', 'rpc_start_fuben_vote', 'rpc_end_fuben_vote',
    'rpc_notify_fuben_vote', 'rpc_one_team_dungeon_destroy', 'rpc_start_roll_stuff',
    'rpc_roll_stuff_point', 'rpc_notify_vote_result', 'rpc_roll_stuff_timeout',
    'rpc_fuben_roll_empty', 'rpc_instance_boss_reward_full',
    'rpc_instance_get_email_reward', 'rpc_instance_team_reward_mode_notify',
    'rpc_email_receive_email', 'rpc_email_unread_num_changed', 'team_event',
    'team_positions_event', 'client_sync_with_errcode',
    'rpc_trigger_interactive_trap', 'rpc_leave_interactive_trap', 'rpc_stuff_operation_back',
    'rpc_interactcom_change_state_back',
]
IDX_MAP = {calculate_rpc_index(n): n for n in RPC_NAMES}


class Peer:
    """Socket client wrapper with a background reader feeding `inbox` continuously."""

    def __init__(self, raw, properties):
        self.raw = raw
        # SimulatedClient applies status-only packets to the login snapshot.
        # Mixed packets can update children of those same rows and vice versa.
        self.props = properties
        self.nearby = {}
        self.inbox = []
        self.teleports = []
        self.transforms = []
        self.mob_creates = []
        self.scene_objects = {}
        self.destroyed = []
        self._closed = False
        self._read_error = None
        self._task = asyncio.create_task(self._reader())

    async def _reader(self):
        allowed = {
            4: pb.EntityInfo, 8: pb.AoiInfo, 9: pb.AoiGuid, 10: pb.AoiProp,
            11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg, 13: pb.AreaMessage,
            14: pb.SpaceData, 15: pb.TraceRoute, 16: pb.Ping,
        }
        try:
            while not self._closed:
                try:
                    method, msg = await self.raw.receive(allowed)
                except (TimeoutError, asyncio.TimeoutError):
                    continue
                self._handle(method, msg)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self._read_error = exc

    def _handle(self, method, msg):
        if method == 4:
            self.destroyed.append(msg.id)
        elif method in (11, 13):
            name = IDX_MAP.get(msg.method.index, f'idx_{msg.method.index}')
            args = read_prop(msg.param) or []
            self.inbox.append((name, args))
            if name == 'on_teleport_in':
                self.teleports.append((args[0], args[1], tuple(args[2]), float(args[3])))
                self.raw.map_no, self.raw.space_id = args[0], args[1]
                self.raw.xyz, self.raw.yaw = tuple(args[2]), float(args[3])
            elif name == 'on_transform_updated':
                self.transforms.append((tuple(args[0]), float(args[1])))
                self.raw.xyz, self.raw.yaw = tuple(args[0]), float(args[1])
        elif method == 9:
            for guid in (*msg.leave, *msg.remove):
                self.nearby.pop(guid, None)
                self.scene_objects.pop(guid, None)
        elif method == 10 and msg.guid == self.raw.entity.guid:
            apply_area_updates(self.props, msg.props)
        elif method == 10 and msg.guid in self.nearby:
            apply_area_updates(self.nearby[msg.guid], msg.props)
        elif method == 10 and msg.guid in self.scene_objects:
            apply_area_updates(self.scene_objects[msg.guid][2], msg.props)
        elif method == 12 and msg.name == b'Avatar':
            self.nearby[msg.guid] = read_area_fields(msg.props.props)
        elif method == 12:
            fields = read_area_fields(msg.props.props)
            self.scene_objects[msg.guid] = (msg.name, msg.id, fields)
            if msg.name == b'Monster':
                self.mob_creates.append((msg.guid, deepcopy(fields)))

    async def pump_once(self, timeout=0.03):
        await asyncio.sleep(min(timeout, 0.02))
        return True

    async def drain(self, seconds=0.25):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(min(0.03, max(0.0, deadline - time.monotonic())))

    async def wait_for(self, predicate, timeout=3.0, desc='condition'):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if predicate():
                return True
            if self._read_error is not None:
                raise AssertionError(f'Reader stopped while waiting for {desc}') from self._read_error
            await asyncio.sleep(0.02)
        if predicate():
            return True
        raise AssertionError(f'Timeout waiting for {desc}')

    async def close(self):
        self._closed = True
        self._task.cancel()
        try:
            await self._task
        except (asyncio.CancelledError, Exception):
            pass
        await self.raw.__aexit__(None, None, None)

    def take(self, name):
        out = [args for nm, args in self.inbox if nm == name]
        self.inbox = [(nm, a) for nm, a in self.inbox if nm != name]
        return out

    def seen(self, name):
        return [args for nm, args in self.inbox if nm == name]

    def has_rpc(self, name, pred=None):
        for nm, args in self.inbox:
            if nm == name and (pred is None or pred(args)):
                return True
        return False

    def expect_rpc(self, name, pred=None):
        for i, (nm, args) in enumerate(self.inbox):
            if nm == name and (pred is None or pred(args)):
                return self.inbox.pop(i)[1]
        raise AssertionError(f'{name} not found in inbox: {[n for n, _ in self.inbox]}')

    async def wait_rpc(self, name, pred=None, timeout=3.0):
        await self.wait_for(lambda: self.has_rpc(name, pred), timeout=timeout, desc=name)
        return self.expect_rpc(name, pred)

    async def call(self, name, *args):
        await self.raw.call(calculate_rpc_index(name), *args)

    async def confirm_arrival(self):
        if self.raw.xyz is not None:
            await self.raw.send(self.raw.movement(*self.raw.xyz, yaw=self.raw.yaw, speed=0))
        await self.drain(0.15)


class DungeonCoop(OfflineTest):
    async def asyncSetUp(self):
        self.config = replace(
            self.config, framework=True, catalog_items=True, spaceno=74,
            share_avatars=True, tick_seconds=0.02, level_cap=None,
            users=tuple(f'test_user_{i:03d}' for i in range(1, 8)),
        )
        await self.start()
        self.world = self.server.world
        self.mgr = self.world.dungeons

    async def asyncTearDown(self):
        # Close client sockets before Server.__aexit__ so disconnect cleanup runs.
        for p in list(self.open_peers):
            try:
                await p.close()
            except Exception:
                pass
        self._open_peers.clear()
        await asyncio.sleep(0.15)

    @property
    def open_peers(self):
        if not hasattr(self, '_open_peers'):
            self._open_peers = []
        return self._open_peers

    async def new_peer(self, index, *, level=50, school=None):
        raw = await self.client().__aenter__()
        await raw.login(self.config.users[index])
        pid = await raw.create(f'少侠{index + 1}号')
        await raw.enter(pid)
        player = self.world.players[raw.entity.guid]
        # Include transient owner-only maps delivered with the login snapshot.
        self.assertIn('reverse_aggro_table', raw.properties)
        peer = Peer(raw, raw.properties)
        self.open_peers.append(peer)
        async with player.lock:
            def setup(state):
                lv = level
                state['base']['level'] = lv
                state['base']['exp'] = self.world.tw.level_start(lv)
                if school is not None and school != state['base']['school']:
                    state['base']['school'] = school
                    state['base']['old_school'] = school
                    state['skills'] = Combat.skills(self.world.tw, state['base'])
                # Like World.prepare, project the new character's solo roster
                # in the same edit. A late login tick must not have to repair
                # the old level or school during a read-only request.
                p11_fair_lunjian.projection(self.world, state, player.session.char.id, None)
                # Spawn in the same fully healed state as an ordinary fresh
                # character. Keeping level-one HP makes the first guard lethal.
                growth.recalculate(state, self.world.tw, initial=True)
                # Level seeding leaves MP at its level-one value. Start full
                # so a natural tick cannot change a rejected request's snapshot.
                state['attr']['MP'] = state['attr']['MP_MAX']
                return b'peer_setup'
            await self.world.change_locked(player, f'peer_setup_{index}', setup)
            # Publish level, profile and reward notices together, before a
            # delayed login watcher can overlap the test's first request.
            await self.world.flush_owner(player)
        await peer.drain(0.15)
        peer.inbox.clear()
        peer.teleports.clear()
        return peer, player

    async def make_team(self, leader_idx, member_indices, level=50):
        leader, lp = await self.new_peer(leader_idx, level=level, school=1)
        members = []
        for i in member_indices:
            m, mp = await self.new_peer(i, level=level, school=(2 if i % 2 else 1))
            members.append((m, mp))
        await leader.call('team_create', 5)
        await leader.drain(0.2)
        tid = lp.actor.properties.snapshot_root('team', View.OWNER)['team_id']
        for m, mp in members:
            await leader.call('team_invite', mp.session.entity.wire_id, self.config.server_id)
            await m.drain(0.2)
            await m.call('team_deal_invite', leader.raw.entity.id, '0', {})
            await leader.drain(0.25)
            await m.drain(0.15)
        for peer, _ in [(leader, lp)] + members:
            await peer.drain(0.2)
            peer.inbox.clear()
            peer.teleports.clear()
        return (leader, lp, tid), [(m, mp) for m, mp in members]

    def _count_item(self, player, no):
        props = player.actor.properties
        total = 0
        tw = self.world.tw
        root = destination(tw, no) if no in tw.rows['stuff_items'] else NORMAL_BAG
        normal = props._state.get(root, {})
        for item in normal.values():
            if isinstance(item, dict) and item.get('No') == no:
                total += item.get('wrap_count', 0)
        eqs = props._state.get(EQUIP_BAG, {})
        for key, item in eqs.items():
            if key != 'capacity' and isinstance(item, dict):
                row = self.world.tw.rows.get('equips', {}).get(item.get('No') or item.get('id'))
                if item.get('No') == no or item.get('id') == no:
                    total += item.get('wrap_count', 1)
        return total

    def _equip_bag_free(self, player):
        bag = player.actor.properties._state.get(EQUIP_BAG, {})
        used = {v['index'] for k, v in bag.items() if k != 'capacity' and isinstance(v, dict)}
        return bag.get('capacity', 0) - len(used)

    async def _fill_equip_bag(self, player):
        from hjyy.services import equipment as eq_mod
        async with player.lock:
            def fill(state):
                eq_mod.initialize(state, self.world.tw)
                bag = state[EQUIP_BAG]
                bag['capacity'] = 30
                free = self._equip_bag_free(player)
                for _ in range(max(0, free)):
                    eq_mod.grant(state, self.world.tw, 101170)
                return b'fill_bag'
            await self.world.change_locked(player, f'fillbag:{time.time()}', fill)

    async def _stop_dungeon_loop(self):
        task = self.mgr._loop_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.mgr._loop_task = None

    async def _flow_step(self, inst, delay=0):
        # world_traps.press_interactive schedules the trigger against the
        # later of real and simulated time. The second team can be idle
        # while the first advances, so use the same origin for its next tick.
        now = max(time.monotonic(), inst.flow.last_now)
        await self.mgr._advance_flow(inst, now + delay, time.time())

    async def _flow_trap(self, inst, serial):
        player = next(self.mgr._online_player(inst, pid) for pid in inst.members_in_space
                      if self.mgr._online_player(inst, pid) is not None)
        peer = next(p for p in self.open_peers if p.raw.entity.guid == player.actor.guid)
        row = inst.flow.traps[serial]
        self.assertIn(serial, inst.flow.created_traps)
        player.actor.body.position = tuple(float(v) for v in row['position'])
        await self._flow_step(inst)
        if row.get('type') == 1:
            trap_id, _ = await peer.wait_rpc(
                'rpc_trigger_interactive_trap',
                lambda args: args[1] in (str(serial), str(serial).encode()))
            await self._flow_step(inst, row.get('jiaohu_shijian', 0))
            await peer.call('rpc_instance_press_interactive_trap', trap_id)
            await peer.wait_rpc('rpc_leave_interactive_trap',
                                lambda args: args[0] == trap_id)
            await self._flow_step(inst)
        self.assertIn(serial, inst.flow.triggered_traps)

    async def _flow_kill_wait(self, inst, event_id):
        row = inst.flow.events[event_id]
        self.assertIn(event_id, inst.flow.armed)
        # Only kill the table's required count, leaving other live actors for
        # the isolation/combat tests. Never create or revive an actor here.
        serials = row['monsters_id_detected'][:row['number_killed']]
        for serial in serials:
            actor = inst.by_serial[serial]
            self.assertNotIn(actor.template, inst.boss_numbers)
            actor.body.attrs['HP'] = 0
            actor.body.died = time.time()
        await self._flow_step(inst)

    async def _reach_first_xianyu_wave(self, inst):
        """Start with real entry actors and let RELEASE 3 create the first wave."""
        self.assertIn(inst.spaceno, (2040, 2041))
        await self._stop_dungeon_loop()
        flow = inst.flow
        self.assertFalse(inst.boss_actors)
        self.assertFalse(inst.by_serial)
        if 50 not in flow.created_traps:
            start = flow.events[1]
            await self._flow_step(inst, start['next_event_delay'][start['next_event'].index(133)])
        await self._flow_trap(inst, 50)
        await self._flow_step(inst, flow.events[132]['next_event_delay'][0])
        await self._flow_trap(inst, 1)
        await self._flow_trap(inst, 20)
        for serial in flow.events[62]['check_trap_id']:
            await self._flow_trap(inst, serial)
        await self._flow_step(inst, flow.events[62]['next_event_delay'][0])
        self.assertEqual(set(inst.by_serial), set(flow.events[3]['monster_id_released']))

    async def _reach_first_xianyu_boss(self, inst):
        """Use the focused fixture for deaths and delays up to RELEASE 17."""
        await self._reach_first_xianyu_wave(inst)
        flow = inst.flow
        await self._flow_kill_wait(inst, 4)
        # spaces.s2040/2041.monster[30].jinzhan_chufa_event=10 arms
        # WAIT_KILL 11 on engagement, not on completing the preceding wave.
        guard = inst.by_serial[30]
        player = self.mgr._online_player(inst, inst.leader_pid)
        peer = next(p for p in self.open_peers if p.raw.entity.guid == player.actor.guid)
        await peer.wait_for(lambda: guard.guid in peer.scene_objects, desc='second wave delivered')
        async with player.lock:
            player.actor.body.position = guard.body.point.location.position
        await peer.wait_for(lambda: player.actor.guid in guard.body.hate, desc='guard noticed player')
        await self._flow_step(inst)
        self.assertIn(guard.body.point.serial, flow.released)
        await self._flow_kill_wait(inst, 11)
        await self._flow_trap(inst, 4)
        await self._flow_kill_wait(inst, 14)
        for serial in flow.events[50]['check_trap_id']:
            await self._flow_trap(inst, serial)
        await self._flow_step(inst, flow.events[50]['next_event_delay'][0])
        self.assertIn(17, flow.fired)
        self.assertEqual(flow.quest, 8)
        self.assertEqual(set(inst.boss_actors), {inst.boss_numbers[0]})

    async def _force_kill_boss(self, inst, boss_no):
        if boss_no not in inst.boss_actors:
            await self._reach_first_xianyu_boss(inst)
        boss = inst.boss_actors[boss_no]
        boss.body.attrs['HP'] = 0
        boss.body.died = time.time()
        await self.mgr.on_monster_killed(inst, boss)

    async def test_entry_gates_level_cap_and_level_requirements(self):
        cfg_cap = replace(self.config, level_cap=59)
        # Also test ungrouped 10403 first.
        solo, sp = await self.new_peer(0, level=60)
        await solo.call('apply_enter_space', 2040, b'', {})
        msg = await solo.wait_rpc('rpc_enter_space_back')
        self.assertEqual(msg[:2], [2040, 10403])

        # Level below level_min (level 30 for 2040 requires 40).
        low_peer, lp = await self.new_peer(1, level=30)
        await low_peer.call('team_create', 5)
        await low_peer.drain(0.2)
        await low_peer.call('apply_enter_space', 2040, b'', {})
        msg = await low_peer.wait_rpc('rpc_enter_space_back')
        self.assertEqual(msg[:2], [2040, 10405])

        # level_cap=59 blocks 2050 (minimum 60) with 10405, allows 2040/2041.
        try:
            # Reach 60 before tightening the seal. A sealed realm cannot grant
            # another level, and must still handle an existing Lv60 character.
            async with lp.lock:
                def to60(state):
                    state['base']['level'] = 60
                    state['base']['exp'] = self.world.tw.level_start(60)
                    return b'lv60'
                await self.world.change_locked(lp, 'to60_cap', to60)
            await low_peer.drain(0.2)
            self.assertEqual(lp.actor.body.level, 60)
            self.world.app.config = cfg_cap
            await low_peer.call('apply_enter_space', 2050, b'', {})
            msg = await low_peer.wait_rpc('rpc_enter_space_back')
            self.assertEqual(msg[:2], [2050, 10405])
            await low_peer.call('apply_enter_space', 2041, b'', {})
            await low_peer.wait_for(lambda: bool(low_peer.teleports), desc='2041 allowed under level_cap=59')
            self.assertEqual(low_peer.teleports[-1][0], 2041)
        finally:
            self.world.app.config = replace(cfg_cap, level_cap=None)
        # Restore config for teardown consistency.
        self.world.app.config = self.config

    async def test_bonus_item_sorting_before_the_box_cannot_consume_the_batch(self):
        # Deterministically replay the observed rewards[3013] + [53240]
        # inventory. This checks bag transactions only, without an encounter.
        tw = self.world.tw
        peer, player = await self.new_peer(0, level=129)
        parent = tw.get('rewards', tw.get('fuben_rewards', 2042)['one_time_bonus'])
        group, = parent['extra_reward_list']
        pool, = tw.get('rewards', group[0])['random_stuff_list']
        extra, amount, _ = next(x for x in pool if x[0] == 395027)
        box = clear_box(tw, 2042)
        grant = dmod.as_reward_pairs({box: 1, extra: amount})
        self.assertEqual([n for n, _ in grant], [extra, box])

        def delivered(state):
            mail.apply_reward(self.world, state, {'stuffs': grant})
            return b'bonus_with_extra'

        async with player.lock:
            await self.world.change_locked(player, 'box-with-extra', delivered)
            await self.world.flush_owner(player)
        props = player.actor.properties
        ids = [next(key for key, item in props.snapshot_root(destination(tw, n), View.STORE).items()
                    if isinstance(item, dict) and item.get('No') == n) for n in (box, extra)]
        before = self._count_item(player, extra)
        await peer.call('rpc_use_multi_stuffs', ids, [1, 1])
        self.assertEqual((await peer.wait_rpc('rpc_stuff_operation_back'))[:2], [1, 105097])
        self.assertEqual(self._count_item(player, box), 1)
        self.assertEqual(self._count_item(player, extra), before)
        await peer.call('rpc_use_multi_stuffs', ids[:1], [1])
        self.assertEqual((await peer.wait_rpc('rpc_stuff_operation_back'))[:2], [1, 0])
        self.assertEqual(self._count_item(player, box), 0)
        self.assertGreaterEqual(self._count_item(player, extra), before)

    async def test_open_all_formal_first_clear_boxes_over_single_and_batch_rpc(self):
        # Isolate the inventory side after delivery. This fixture uses the
        # original first-clear rows and neither enters nor advances a scene.
        tw = self.world.tw
        scenes = sorted(dmod.SUPPORTED_SPACENOS)
        for start in range(0, len(scenes), 5):
            peer, player = await self.new_peer(start // 5, level=129)
            grants = [self.mgr._reward_payload(tw.get('fuben_rewards', scene)['one_time_bonus'], 129)
                      for scene in scenes[start:start + 5]]
            # Rewards 3013/3033 can also give a lower-numbered item
            # through pool 53240. It is not a box in either wire request.
            boxes = [clear_box(tw, scene) for scene in scenes[start:start + 5]]
            extras = set()
            for no, reward in zip(boxes, grants, strict=True):
                self.assertIn([no, 1], reward['stuffs'])
                extras.update(k for k, _ in reward['stuffs'] if k != no)

            def delivered(state):
                for reward in grants:
                    mail.apply_reward(self.world, state, reward)
                return b'clear_box_inventory'

            async with player.lock:
                await self.world.change_locked(player, f'first-boxes:{start}', delivered)
                await self.world.flush_owner(player)
            props = player.actor.properties
            reserved = {n: self._count_item(player, n) for n in extras}
            ids = [next(key for key, stack in props.snapshot_root(destination(tw, no), View.STORE).items()
                        if isinstance(stack, dict) and stack.get('No') == no) for no in boxes]
            before = props.snapshot_root('character', View.STORE)['character_values'].get(1, 0)
            for rpc, args in (('rpc_use_stuff_multi', [ids[0], 1]),
                              ('rpc_use_multi_stuffs', [ids[1:], [1] * (len(ids) - 1)])):
                await peer.call(rpc, *args)
                reply = await peer.wait_rpc('rpc_stuff_operation_back')
                self.assertEqual(reply[:2], [1, 0], (boxes, rpc, reply))
            after = props.snapshot_root('character', View.STORE)['character_values'].get(1, 0)
            minimum = 0
            for no in boxes:
                self.assertEqual(self._count_item(player, no), 0)
                row = tw.get('rewards', tw.get('stuff_items', no)['item_box'])
                for item, low, _ in row.get('fixed_stuff', ()):
                    self.assertGreaterEqual(self._count_item(player, item), low)
                minimum += sum(v for key, v in row.get('zhijie_zengjia_guding_xingge', ()) if key == 1)
            self.assertGreaterEqual(after - before, minimum)
            self.assertLessEqual(after - before, len(boxes))
            for n, count in reserved.items():
                self.assertGreater(count, 0)
                self.assertGreaterEqual(self._count_item(player, n), count)

    async def test_solo_entry_all_three_dungeons_and_dynamic_clamp(self):
        levels_expect = {2040: (40, 70), 2041: (50, 75), 2050: (60, 90)}
        for idx, spaceno in enumerate((2040, 2041, 2050)):
            peer, player = await self.new_peer(2 + idx, level=45 if spaceno == 2040 else (58 if spaceno == 2041 else 80))
            await peer.call('team_create', 5)
            await peer.drain(0.2)
            await peer.call('apply_enter_space', spaceno, b'', {'call_from_client': True})
            await peer.wait_for(lambda: bool(peer.teleports), desc=f'teleport {spaceno}')
            await peer.confirm_arrival()
            self.assertFalse(player.pending)
            inst = self.mgr.instance_for_player(player)
            self.assertIsNotNone(inst)
            await self._stop_dungeon_loop()
            self.assertFalse(inst.monsters or peer.mob_creates)
            expected_npcs = {sid: row['npc_no'] for sid, row in inst.flow.npcs.items()
                             if row.get('is_loaded')
                             and row['npc_no'] not in self.world.tw.rows['local_npc_with_task']}
            expected_traps = {sid for sid in inst.flow._active_trap_serials()
                              if inst.flow.traps[sid].get('effect_id')}
            await peer.wait_for(lambda: len(peer.scene_objects) >= len(expected_npcs) + len(expected_traps),
                                desc='initial NPC and trap creation')
            npcs = {fields['serial_id']: fields['No']
                    for kind, _, fields in peer.scene_objects.values() if kind in (b'Npc', b'BattleNpc')}
            self.assertEqual(npcs, expected_npcs)
            traps = {fields['No'] for kind, _, fields in peer.scene_objects.values()
                     if kind == b'HeightTrapEntity'}
            self.assertEqual(traps, expected_traps)
            if spaceno == 2050:
                self.assertEqual(inst.monsters, {})
                self.assertEqual(inst.boss_actors, {})
                await self._flow_trap(inst, 1)
                event = inst.flow.events[inst.flow.traps[1]['trigger_event']]
                await self._flow_step(inst, event['next_event_delay'][0])
                self.assertEqual(set(inst.by_serial), {1})
                self.assertEqual(set(inst.boss_actors), {18027})
            else:
                await self._reach_first_xianyu_wave(inst)
                self.assertEqual(inst.boss_actors, {})
            await peer.wait_for(lambda: set(inst.monsters) <= peer.scene_objects.keys(),
                                desc='event-released actors delivered over TCP')
            lo, hi = levels_expect[spaceno]
            for actor in inst.monsters.values():
                self.assertTrue(lo <= actor.body.attrs['level'] <= hi)
            await peer.call('apply_exit_from_team_dungeon')
            await peer.wait_for(lambda: player.actor.body.spaceno != spaceno, desc=f'exit {spaceno}')

    async def _start_entry_vote(self, leader, member, spaceno):
        await leader.call('apply_enter_space', spaceno, b'', {})
        vid, = await leader.wait_rpc('rpc_start_fuben_vote')
        self.assertEqual(await member.wait_rpc('rpc_start_fuben_vote'), [vid])
        return vid

    async def test_vote_rechecks_cap_and_rejects_shrunken_team(self):
        (leader, lp, _), [(member, mp)] = await self.make_team(0, [1], level=60)
        vid = await self._start_entry_vote(leader, member, 2050)
        with mock.patch.object(self.server, 'config', replace(self.config, level_cap=59)):
            await member.call('rpc_fuben_vote_result', vid, 'a')
            self.assertEqual((await leader.wait_rpc('rpc_enter_space_back'))[:2], [2050, 10405])
        self.assertFalse(self.mgr.instances)
        vid = await self._start_entry_vote(leader, member, 2040)
        await member.call('team_leave')
        await leader.wait_for(lambda: mp.session.entity.wire_id not in self.world.teams.by_member)
        await member.call('rpc_fuben_vote_result', vid, 'a')
        self.assertEqual((await leader.wait_rpc('rpc_enter_space_back'))[:2], [2040, 10403])
        self.assertFalse(self.mgr.instances)
        for peer, player in ((leader, lp), (member, mp)):
            self.assertFalse(peer.teleports)
            self.assertFalse(player.actor.properties.snapshot_root('votes', View.OWNER))

    async def test_disconnect_cancels_vote_without_reducing_the_team(self):
        (leader, _, _), [(member, _), (other, _)] = await self.make_team(0, [1, 2])
        vid = await self._start_entry_vote(leader, member, 2040)
        await other.wait_rpc('rpc_start_fuben_vote')
        await other.close()
        self.open_peers.remove(other)
        self.assertEqual((await leader.wait_rpc('rpc_enter_space_back'))[:2], [2040, 10446])
        self.assertEqual(await member.wait_rpc('rpc_end_fuben_vote'), [vid])
        self.assertNotIn(vid, self.mgr.pending_votes)
        self.assertFalse(self.mgr.instances)

    async def test_old_vote_cannot_move_member_out_of_another_dungeon(self):
        (leader, lp, _), [(member, mp)] = await self.make_team(0, [1])
        old = await self._start_entry_vote(leader, member, 2040)
        new = await self._start_entry_vote(leader, member, 2041)
        await member.call('rpc_fuben_vote_result', new, 'a')
        for peer in (leader, member):
            await peer.wait_rpc('on_teleport_in')
            await peer.confirm_arrival()
        await leader.call('apply_quit_space')
        await leader.wait_rpc('on_teleport_in')
        await leader.confirm_arrival()
        await member.call('rpc_fuben_vote_result', old, 'a')
        self.assertEqual((await leader.wait_rpc('rpc_enter_space_back'))[:2], [2040, 10426])
        self.assertEqual(len(self.mgr.instances), 1)
        self.assertIsNone(self.mgr.instance_for_player(lp))
        self.assertEqual(self.mgr.instance_for_player(mp).spaceno, 2041)

    async def test_vote_notifies_only_current_voter_and_preserves_prior_choices(self):
        (leader, lp, _), [(first, fp), (last, last_player)] = await self.make_team(0, [1, 2])
        vid = await self._start_entry_vote(leader, first, 2040)
        await last.wait_rpc('rpc_start_fuben_vote')
        await first.call('rpc_fuben_vote_result', vid, 'a')
        await last.wait_rpc('rpc_notify_fuben_vote', lambda a: a[1] == fp.session.entity.wire_id)
        choices = lp.actor.properties.snapshot_root('votes', View.OWNER)[vid]['votes']
        self.assertEqual(choices, {lp.session.entity.wire_id: 'a', fp.session.entity.wire_id: 'a'})
        await last.call('rpc_fuben_vote_result', vid, 'a')
        await leader.wait_rpc('rpc_end_fuben_vote')
        self.assertEqual(leader.seen('rpc_notify_fuben_vote'),
                         [[vid, fp.session.entity.wire_id], [vid, last_player.session.entity.wire_id]])
        await last.wait_rpc('on_teleport_in')

    async def test_boss_fight_blocks_resync_team_reentry_and_back(self):
        (leader, lp, _), _ = await self.make_team(0, [])
        # The first instance is still in its empty grace period when we return to 2040.
        await leader.call('apply_enter_space', 2041, b'', {})
        await leader.wait_rpc('on_teleport_in')
        await leader.confirm_arrival()
        await leader.call('apply_quit_space')
        await leader.wait_rpc('on_teleport_in')
        await leader.confirm_arrival()
        await leader.call('apply_enter_space', 2040, b'', {})
        await leader.wait_rpc('on_teleport_in')
        await leader.confirm_arrival()
        inst = self.mgr.instance_for_player(lp)
        self.assertEqual(len(self.mgr.instances), 2)
        await self._reach_first_xianyu_boss(inst)
        boss = inst.boss_actors[18017]
        boss.body.target = lp.session.entity.wire_id
        await self.mgr.tick()
        self.assertTrue(inst.boss_in_combat)
        await leader.call('apply_enter_space', 2040, b'', {})
        self.assertEqual((await leader.wait_rpc('rpc_enter_space_back'))[:2], [2040, 10413])
        await leader.call('apply_quit_space')
        await leader.wait_rpc('on_teleport_in')
        await leader.confirm_arrival()
        for name, args in [('apply_enter_space', (2040, b'', {})),
                           ('apply_back_to_fuben_space', (inst.space_id,))]:
            await leader.call(name, *args)
            self.assertEqual((await leader.wait_rpc('rpc_enter_space_back'))[:2], [2040, 10413])
            self.assertIn(lp.session.entity.wire_id, inst.departed)
            self.assertFalse(leader.seen('on_teleport_in'))
        boss.body.target = b''
        await self.mgr.tick()
        await leader.call('apply_back_to_fuben_space', inst.space_id)
        await leader.wait_rpc('on_teleport_in')
        self.assertIs(self.mgr.instance_for_player(lp), inst)

    async def test_two_player_vote_agree_reject_and_timeout(self):
        # Agree path
        (leader, lp, _), members = await self.make_team(0, [1])
        m, mp = members[0]
        await leader.call('apply_enter_space', 2040, b'', {})
        start_l = await leader.wait_rpc('rpc_start_fuben_vote')
        start_m = await m.wait_rpc('rpc_start_fuben_vote')
        vote_id = start_l[0]
        self.assertEqual(start_m[0], vote_id)
        # Member votes reject? First test notify on non-final vote: leader explicitly votes 'a' (already pre-agreed).
        await leader.call('rpc_fuben_vote_result', vote_id, 'a')
        await m.wait_rpc('rpc_notify_fuben_vote')
        await m.call('rpc_fuben_vote_result', vote_id, 'a')
        await leader.wait_for(lambda: bool(leader.teleports), desc='leader teleported after agree')
        await m.wait_for(lambda: bool(m.teleports), desc='member teleported after agree')
        self.assertEqual(leader.expect_rpc('rpc_end_fuben_vote')[0], vote_id)
        self.assertEqual(m.expect_rpc('rpc_end_fuben_vote')[0], vote_id)
        await leader.confirm_arrival()
        await m.confirm_arrival()
        self.assertEqual(lp.actor.body.spaceno, 2040)
        self.assertEqual(mp.actor.body.spaceno, 2040)

        # Exit both to prepare fresh teams for reject & timeout.
        for p in (leader, m):
            await p.call('apply_exit_from_team_dungeon')
        await leader.drain(0.3)
        await m.drain(0.3)

        # Reject path on new dungeon 2050 (fresh pair of indices to avoid level leftovers)
        (l2, l2p, _), ms2 = await self.make_team(2, [3], level=60)
        m2, m2p = ms2[0]
        await l2.call('apply_enter_space', 2050, b'', {})
        vid2 = (await l2.wait_rpc('rpc_start_fuben_vote'))[0]
        await m2.wait_rpc('rpc_start_fuben_vote')
        await m2.call('rpc_fuben_vote_result', vid2, 'r')
        msg = await l2.wait_rpc('rpc_enter_space_back')
        self.assertEqual(msg[:2], [2050, 10415])
        self.assertIsNone(self.mgr.instance_for_player(l2p))
        self.assertEqual(l2.expect_rpc('rpc_end_fuben_vote')[0], vid2)
        self.assertEqual((await m2.wait_rpc('rpc_end_fuben_vote'))[0], vid2)

        # Timeout path (shorten deadline via tick).
        (l3, l3p, _), ms3 = await self.make_team(4, [5])
        m3, m3p = ms3[0]
        await l3.call('apply_enter_space', 2041, b'', {})
        vid3 = (await l3.wait_rpc('rpc_start_fuben_vote'))[0]
        await m3.wait_rpc('rpc_start_fuben_vote')
        vote_obj = self.mgr.pending_votes[vid3]
        vote_obj.deadline = time.monotonic() - 1
        await self.mgr.tick()
        msg = await l3.wait_rpc('rpc_enter_space_back')
        self.assertEqual(msg[:2], [2041, 10416])
        self.assertEqual(l3.expect_rpc('rpc_end_fuben_vote')[0], vid3)
        self.assertIsNone(self.mgr.instance_for_player(l3p))

    async def test_two_teams_physical_isolation_and_combat_routing(self):
        (la, lpa, _), ma_list = await self.make_team(0, [1])
        ma, mpa = ma_list[0]
        (lb, lpb, _), mb_list = await self.make_team(2, [3])
        mb, mpb = mb_list[0]
        await la.call('apply_enter_space', 2040, b'', {})
        await lb.call('apply_enter_space', 2040, b'', {})
        for p_leader, p_member in ((la, ma), (lb, mb)):
            vid = (await p_leader.wait_rpc('rpc_start_fuben_vote'))[0]
            await p_member.wait_rpc('rpc_start_fuben_vote')
            await p_member.call('rpc_fuben_vote_result', vid, 'a')
        await la.wait_for(lambda: len(self.mgr.instances) >= 2, desc='two instances created')
        await la.drain(0.3)
        await ma.drain(0.3)
        await lb.drain(0.3)
        await mb.drain(0.3)
        for p in (la, ma, lb, mb):
            await p.confirm_arrival()
        inst_a = self.mgr.instance_for_player(lpa)
        inst_b = self.mgr.instance_for_player(lpb)
        self.assertIsNotNone(inst_a)
        self.assertIsNotNone(inst_b)
        self.assertIsNot(inst_a, inst_b)
        self.assertNotEqual(inst_a.space_id, inst_b.space_id)

        await self._reach_first_xianyu_boss(inst_a)
        await self._reach_first_xianyu_boss(inst_b)
        for peer, inst in ((la, inst_a), (ma, inst_a), (lb, inst_b), (mb, inst_b)):
            await peer.wait_for(lambda: inst.boss_actors[18017].guid in peer.scene_objects,
                                desc='both copies received their own boss')
            npcs = {v['serial_id']: v['No'] for kind, _, v in peer.scene_objects.values()
                    if kind in (b'Npc', b'BattleNpc')}
            self.assertNotIn(33, npcs)
            self.assertEqual(npcs[34], inst.flow.npcs[34]['npc_no'])
            self.assertTrue(set(inst.monsters).intersection(peer.scene_objects))
        # Retire progression corpses before recording the unrelated instance;
        # subsequent A combat must preserve every B actor's complete state.
        corpse_deadline = max(a.body.died + a.body.point.corpse_time
                              for a in inst_b.monsters.values() if a.body.died is not None)
        await self.mgr.tick(now_wall=corpse_deadline)
        b_before = {guid: (dict(a.body.attrs), a.body.died, a.body.retired)
                    for guid, a in inst_b.monsters.items()}
        # Monster pools are physically distinct Actor objects and HP dicts.
        self.assertFalse(set(inst_a.monsters.keys()) & set(inst_b.monsters.keys()))
        boss_a = inst_a.boss_actors[18017]
        boss_b = inst_b.boss_actors[18017]
        self.assertIsNot(boss_a, boss_b)
        hp_b_before = boss_b.body.attrs['HP']
        # Use the actual multi-target kill transaction. Only the damage roll is fixed.
        from hjyy.services import battle_hits
        from hjyy.services.battle_math import Hit
        from hjyy.services.combat import Cast

        tw = self.world.tw
        mob = next(a for a in inst_a.monsters.values()
                   if a.template not in inst_a.boss_numbers and a.body.died is None)
        targets = [boss_a, mob]
        cast = Cast(tw.get('skill', '101_1'), tw.get('skill_dmg', '101_1'),
                    101, 1, lpa.view.epoch, boss_a.entity.wire_id, 0)
        point = tw.get('hit_points', '101_1_10101')
        hits = [Hit(a.body.attrs['HP'], False, False, False) for a in targets]
        async with lpa.lock:
            with mock.patch.object(battle_hits, 'calculate', side_effect=hits), \
                    mock.patch.object(self.mgr, 'notify_monster_dead',
                                      wraps=self.mgr.notify_monster_dead) as notify:
                await battle_hits.strike(self.world, lpa, targets, cast, point, time.time())
                self.assertEqual(notify.call_count, len(targets))
                self.assertEqual(notify.call_args_list, [mock.call(inst_a, a) for a in targets])

        # Keep the living trash actor's archive corpse-time boundary.
        deadline = mob.body.died + mob.body.point.corpse_time
        await self.mgr.tick(now_wall=deadline - 0.01)
        self.assertIn(mob.guid, self.mgr.candidates_for(lpa))
        await self.mgr.tick(now_wall=deadline)
        self.assertTrue(mob.body.retired)
        self.assertNotIn(mob.guid, self.mgr.candidates_for(lpa))
        await self.mgr.tick(now_wall=boss_a.body.died + boss_a.body.point.corpse_time)
        self.assertTrue(boss_a.body.retired)
        self.assertIs(inst_a.boss_actors[18017], boss_a)
        self.assertEqual(
            {guid: (dict(a.body.attrs), a.body.died, a.body.retired)
             for guid, a in inst_b.monsters.items()}, b_before)
        self.assertIsNone(boss_b.body.died)
        self.assertEqual(boss_b.body.attrs['HP'], hp_b_before)
        self.assertEqual(inst_a.killed_bosses, [18017])
        self.assertEqual(inst_b.killed_bosses, [])

        # AOI candidates: A players never see B monsters or B avatars.
        async with lpa.lock:
            cands_a = self.world.candidates(2040, viewer=lpa)
        self.assertNotIn(boss_a.guid, cands_a)
        self.assertNotIn(boss_b.guid, cands_a)
        self.assertIn(mpa.actor.guid, cands_a)
        for guid in cands_a:
            self.assertNotEqual(self.world.players.get(guid) and self.world.players[guid].session.entity.wire_id, mpb.session.entity.wire_id)
        # View flush for A contains no B monster guids.
        async with lpa.lock:
            self.world.players.get(lpa.actor.guid)
            from hjyy.services.movement import movement_delivery
            async with movement_delivery(lpa.session):
                await self.world.flush_owner(lpa)
        self.assertNotIn(boss_a.guid, lpa.view.members)
        self.assertNotIn(boss_b.guid, lpa.view.members)
        for peer in (la, ma):
            await peer.wait_for(lambda: boss_a.entity.wire_id in peer.destroyed
                                and boss_a.guid not in peer.scene_objects, desc='retired boss removed')
            self.assertEqual(peer.destroyed.count(boss_a.entity.wire_id), 1)
        for peer in (lb, mb):
            self.assertIn(boss_b.guid, peer.scene_objects)
            self.assertNotIn(boss_b.entity.wire_id, peer.destroyed)

    async def test_mail_retry_keeps_distinct_rewards_from_the_same_boss(self):
        (leader, lp, _), _ = await self.make_team(0, [])
        await leader.call('apply_enter_space', 2040, b'', {})
        await leader.wait_rpc('on_teleport_in')
        await leader.confirm_arrival()
        inst = self.mgr.instance_for_player(lp)
        await self._fill_equip_bag(lp)
        drops = [(101170, 1), (101170, 1)]
        personal = {'stuffs': [[101170, 1]]}
        with mock.patch.object(self.mgr, '_reward_payload', return_value=personal), \
                mock.patch.object(dmod, 'draw_team_items', return_value=drops):
            await self._force_kill_boss(inst, 18017)
        await self.mgr._send_dungeon_mail(lp, inst, reward=personal, tag='drop_18017')
        char_hex = lp.session.char.id.hex()
        rows = await self.server.db._run(
            lambda: email_store.list_emails(self.server.db.db, char_hex, mail.SYS_EMAIL, int(time.time())))
        prefix = f'dungeon:{inst.space_id.hex()}:{char_hex}:'
        self.assertCountEqual([row['idempotency_key'] for row in rows if row['source'] == 'dungeon'],
                              [prefix + tag for tag in ('drop_18017', 'team_18017_0', 'team_18017_1')])

    async def test_boss_rewards_weekly_limit_first_clear_mail_and_full_bag_fallback(self):
        (leader, lp, _), _ = await self.make_team(0, [])
        # make_team with no members creates 1-person team via team_create.
        await leader.call('apply_enter_space', 2040, b'', {})
        await leader.wait_for(lambda: bool(leader.teleports), desc='solo enter 2040')
        await leader.confirm_arrival()
        inst = self.mgr.instance_for_player(lp)

        # Full-bag fallback for personal reward on Boss 1:
        # Real bag full: fill equipment bag to capacity, verify direct equip grant fails and falls back to mail.
        await self._fill_equip_bag(lp)
        self.assertEqual(self._equip_bag_free(lp), 0)
        before_full = lp.actor.properties._state['drop_ascrip_data']['num_map'].get(18017, 0)
        with mock.patch.object(piaomiaolu, 'post_mail', wraps=piaomiaolu.post_mail) as send_spy:
            ok = await self.mgr._grant_with_mail(
                lp, inst, 18017, {'stuffs': [[101170, 1]]}, increment=True, tag='drop_18017')
            self.assertFalse(ok)
            send_spy.assert_called_once()
        self.assertEqual(lp.actor.properties._state['drop_ascrip_data']['num_map'].get(18017, 0), before_full + 1)
        char_hex = lp.session.char.id.hex()
        rows_full = await self.server.db._run(
            lambda: email_store.list_emails(self.server.db.db, char_hex, mail.SYS_EMAIL, int(time.time()), limit=50))
        self.assertGreaterEqual(len(rows_full), 1)
        self.assertTrue(any((email_store.reward_of(m) or {}).get('stuffs') for m in rows_full))

        # Kill Boss 1 normally -> num_map[18017] increments and personal reward enters bag (302003 x14+).
        before_num = lp.actor.properties._state['drop_ascrip_data']['num_map'].get(18017, 0)
        await self._force_kill_boss(inst, 18017)
        self.assertEqual(inst.killed_bosses, [18017])
        self.assertEqual(lp.actor.properties._state['drop_ascrip_data']['num_map'].get(18017, 0), before_num + 1)
        self.assertGreaterEqual(self._count_item(lp, 302003), 14)

        # Kill Boss 2 -> clear: one_time_bonus 3003 item 505100 granted once, finished_inst_no[2040] stores the clear time,
        # clear mail persisted in DB and rpc_instance_get_email_reward pushed.
        await self._force_kill_boss(inst, 22007)
        await leader.wait_rpc('rpc_instance_get_email_reward', lambda a: a[0] == 2040, timeout=3.0)
        self.assertEqual(lp.actor.properties._state['instance_data']['finished_inst_no'].get(2040), inst.clear_time)
        self.assertGreater(inst.clear_time, 1)
        self.assertGreaterEqual(self._count_item(lp, 505100), 1)
        char_hex = lp.session.char.id.hex()
        mail_db_rows = await self.server.db._run(
            lambda: email_store.list_emails(self.server.db.db, char_hex, mail.SYS_EMAIL, int(time.time()), limit=50))
        self.assertGreaterEqual(len(mail_db_rows), 1)
        count_505100_first = self._count_item(lp, 505100)
        # The first two equipment pools always contain gear. A full bag
        # must leave both the earned box and its character bonuses intact.
        key = next(k for k, v in lp.actor.properties.snapshot_root(NORMAL_BAG, View.STORE).items()
                   if isinstance(v, dict) and v.get('No') == 505100)
        points = lp.actor.properties.snapshot_root('character', View.STORE)['character_values']
        await leader.call('rpc_use_stuff_multi', key, 1)
        reply = await leader.wait_rpc('rpc_stuff_operation_back')
        self.assertEqual(reply[:2], [1, 30])
        self.assertEqual(self._count_item(lp, 505100), count_505100_first)
        self.assertEqual(lp.actor.properties.snapshot_root('character', View.STORE)['character_values'], points)
        # Re-settle finish must not give one_time_bonus again.
        inst.rewarded_once.clear()
        await self.mgr._finish_dungeon(inst)
        self.assertEqual(self._count_item(lp, 505100), count_505100_first)
        mail_after_retry = await self.server.db._run(
            lambda: email_store.list_emails(self.server.db.db, char_hex, mail.SYS_EMAIL, int(time.time()), limit=50))
        self.assertEqual(len(mail_after_retry), len(mail_db_rows))
        keys = [row['idempotency_key'] for row in mail_after_retry]
        self.assertEqual(keys.count(f'dungeon:{inst.space_id.hex()}:{char_hex}:clear'), 1)

        # Wait for this client's actual teleport before acknowledging the new
        # position. The server changes spaceno before the client sees the move.
        tp_before = len(leader.teleports)
        await leader.call('apply_quit_space')
        await leader.wait_for(lambda: len(leader.teleports) > tp_before and leader.teleports[-1][0] != 2040,
                              desc='exit 2040')
        await leader.confirm_arrival()
        tp_before = len(leader.teleports)
        await leader.call('apply_enter_space', 2041, b'', {})
        await leader.wait_for(lambda: len(leader.teleports) > tp_before and leader.teleports[-1][0] == 2041,
                              desc='enter 2041')
        await leader.confirm_arrival()
        inst2 = self.mgr.instance_for_player(lp)
        self.assertIsNotNone(inst2)
        self.assertEqual(inst2.spaceno, 2041)
        # Pre-set Boss 1 of 2041 (18200) weekly count to limit (1).
        async with lp.lock:
            def preset(state):
                self.mgr._bump_num_map(state, 18200, 1, time.time())
                return b'preset'
            await self.world.change_locked(lp, 'preset_weekly_18200', preset)
        before_num = lp.actor.properties._state['drop_ascrip_data']['num_map'].get(18200, 0)
        leader.inbox.clear()
        await self._force_kill_boss(inst2, 18200)
        full_msg = await leader.wait_rpc('rpc_instance_boss_reward_full')
        self.assertEqual(full_msg[0], 18200)
        # num_map must not increment past limit when count >= limit.
        self.assertEqual(lp.actor.properties._state['drop_ascrip_data']['num_map'].get(18200, 0), before_num)

    async def test_wipe_reset_boss_hp_and_deaths_counter(self):
        (leader, lp, _), members = await self.make_team(0, [1])
        m, mp = members[0]
        await leader.call('apply_enter_space', 2040, b'', {})
        vid = (await leader.wait_rpc('rpc_start_fuben_vote'))[0]
        await m.wait_rpc('rpc_start_fuben_vote')
        await m.call('rpc_fuben_vote_result', vid, 'a')
        await leader.wait_for(lambda: lp.actor.body.spaceno == 2040 and mp.actor.body.spaceno == 2040,
                              desc='both in 2040')
        await leader.confirm_arrival()
        await m.confirm_arrival()
        inst = self.mgr.instance_for_player(lp)
        await self._reach_first_xianyu_boss(inst)
        boss = inst.boss_actors[18017]
        boss.body.attrs['HP'] = boss.body.attrs['HP_MAX'] // 2
        boss.body.hate[lp.actor.guid] = 100
        boss.body.target = lp.session.entity.wire_id

        # Simulate both players dying (combat.dead and HP=0 in committed state).
        deaths_before = {}
        for p in (lp, mp):
            async with p.lock:
                def die(state):
                    state['attr']['HP'] = 0
                    state['base']['dead_client_info'] = dict(is_monster=1, killer=18017, killer_id=boss.entity.wire_id)
                    return b'die'
                await self.world.change_locked(p, f'die:{p.actor.guid}', die)
                p.combat.dead = True
            deaths_before[p.actor.guid] = p.actor.properties._state['instance_data'].get('deaths', 0)
        inst.members_in_space.update({lp.session.entity.wire_id, mp.session.entity.wire_id})
        # Mark member_online True (they are in world.players).
        inst.member_online[lp.session.entity.wire_id] = True
        inst.member_online[mp.session.entity.wire_id] = True
        inst.member_guids[lp.session.entity.wire_id] = lp.actor.guid
        inst.member_guids[mp.session.entity.wire_id] = mp.actor.guid
        await self.mgr._reset_wipe(inst)
        self.assertFalse(lp.combat.dead)
        self.assertFalse(mp.combat.dead)
        self.assertFalse(inst.boss_in_combat)
        self.assertEqual(boss.body.attrs['HP'], boss.body.attrs['HP_MAX'])
        self.assertEqual(boss.body.hate, {})
        point = self.world.tw.get('spaces.s2040.navipoint', 52)['position']
        self.assertEqual(tuple(lp.actor.body.position), tuple(point))
        self.assertEqual(tuple(mp.actor.body.position), tuple(point))
        self.assertEqual(lp.actor.properties._state['instance_data']['deaths'], deaths_before[lp.actor.guid] + 1)
        self.assertEqual(mp.actor.properties._state['instance_data']['deaths'], deaths_before[mp.actor.guid] + 1)

    async def test_multiplayer_roll_priority_cross_school_block_and_timeout(self):
        # Leader school=1, member school=2. Item 101170 is school_require=1:
        # member (school 2) cannot Need ('n'), leader can.
        (leader, lp, _), members = await self.make_team(0, [1])
        m, mp = members[0]
        # Explicitly set leader school=1 and member school=2 via skill-consistent update.
        for p, sch in ((lp, 1), (mp, 2)):
            async with p.lock:
                def setschool(state, s_=sch):
                    state['base']['school'] = s_
                    state['base']['old_school'] = s_
                    state['skills'] = Combat.skills(self.world.tw, state['base'])
                    return b'school'
                await self.world.change_locked(p, f'school:{sch}', setschool)
            p.actor.body.school = sch
        await leader.call('apply_enter_space', 2040, b'', {})
        vid = (await leader.wait_rpc('rpc_start_fuben_vote'))[0]
        await m.wait_rpc('rpc_start_fuben_vote')
        await m.call('rpc_fuben_vote_result', vid, 'a')
        await leader.wait_for(lambda: self.mgr.instance_for_player(lp) is not None, desc='inst created')
        inst = self.mgr.instance_for_player(lp)
        pids = [lp.session.entity.wire_id, mp.session.entity.wire_id]
        # Force RNG so leader rolls 40, member rolls 20 on greed.
        with mock.patch('random.randint', side_effect=[40]):
            rs = await self.mgr.start_roll(inst, 18017, 101170, 1, pids)
        # Cross-school Need from member (school 2) -> rejected (point 0, no vote recorded).
        # Both players still need to be online in instance: ensure m.member_guids registered.
        inst.member_guids[mp.session.entity.wire_id] = mp.actor.guid
        inst.member_online[mp.session.entity.wire_id] = True
        inst.members_in_space.add(mp.session.entity.wire_id)
        inst.member_guids[lp.session.entity.wire_id] = lp.actor.guid
        inst.member_online[lp.session.entity.wire_id] = True
        await m.call('rpc_roll_vote_result', rs.vote_id, 'n')
        await m.wait_rpc('rpc_roll_stuff_point', lambda a: a[0] == rs.vote_id and a[1] in ('n', b'n') and a[2] == 0)
        self.assertNotIn(mp.session.entity.wire_id, rs.choices)
        # Member greed ('g') -> point 20; leader need ('n') point 40.
        with mock.patch('random.randint', side_effect=[20]):
            await m.call('rpc_roll_vote_result', rs.vote_id, 'g')
            await m.drain(0.2)
        with mock.patch('random.randint', side_effect=[40]):
            await leader.call('rpc_roll_vote_result', rs.vote_id, 'n')
        res = await leader.wait_rpc('rpc_notify_vote_result', lambda a: a[0] and a[0][1] == rs.vote_id)
        self.assertEqual(self._equip_count(lp, 101170), 1)
        self.assertEqual(res[0][0], lp.session.entity.wire_id)
        self.assertEqual(res[0][1], rs.vote_id)

        # Timeout auto-settle: member does not vote, timeout tick settles with member abstain -> winner is the voter.
        before_leader_rolls = self._equip_count(lp, 101270)
        rs2 = await self.mgr.start_roll(inst, 18017, 101270, 1, pids, timeout=30.0)
        with mock.patch('random.randint', return_value=77):
            await leader.call('rpc_roll_vote_result', rs2.vote_id, 'g')
            await leader.drain(0.15)
        rs2.timeout_at = time.monotonic() - 1
        await self.mgr.tick()
        await asyncio.sleep(0.1)
        await leader.drain(0.3)
        self.assertTrue(leader.has_rpc('rpc_roll_stuff_timeout') and m.has_rpc('rpc_roll_stuff_timeout'))
        self.assertEqual(self._equip_count(lp, 101270), before_leader_rolls + 1)
        self.assertNotIn(rs2.vote_id, inst.active_rolls)

    def _equip_count(self, player, no):
        bag = player.actor.properties._state.get(EQUIP_BAG, {})
        total = 0
        for k, v in bag.items():
            if k == 'capacity' or not isinstance(v, dict):
                continue
            item_no = v.get('No')
            if item_no is None:
                # equipment._entry stores id under No? Inspect fields.
                item_no = v.get('id')
            if item_no == no:
                total += 1
        return total


def mp_guid(mp, world):
    return mp.actor.guid if mp is not None else -1
