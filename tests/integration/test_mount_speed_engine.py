"""TW 63.1.1.79 server-only draft. TCP loopback peers and disposable SQLite."""
from dataclasses import replace
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.gateway import session
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b3_scene_interact, battle_effects as buffs, coach, combat, mounts, p10_scene
from tests.integration import test_dungeon_coop as coop
from tests.integration import test_engine_e2_combat as live, test_wave6a_mounts_safety as safety
from tests.integration.lv129_support import Loopback


class SpeedWire(Loopback):
    ride = safety.MountSafety.ride
    event = safety.MountSafety.event
    records = live.Realtime.records
    stored = live.Realtime.stored
    pause_ticks = live.Realtime.pause_ticks
    cast = live.Realtime.cast
    cue = live.Realtime.cue

    async def start(self):
        self.config = replace(self.config, spaceno=2001)
        return await super().start()

    async def hero(self, *horses):
        coop.IDX_MAP[calculate_rpc_index('sync_by_id')] = 'sync_by_id'
        peer, player = await self.new_peer(0, level=129, school=1)
        self.assertEqual(peer.props['move_data'], dict(run_mode=0, speed=5.))
        if horses:
            await self.edit(player, lambda s: s['mounts_data']['has_mounts'].update(
                dict.fromkeys(horses, -1)))
        return peer, player

    async def speed(self, peer, expected, key='SPD_RIDE_FAST'):
        await peer.wait_for(lambda: math.isclose(peer.props['move_data']['speed'], expected,
                                                rel_tol=1e-6), desc=f'{key} at {expected} m/s')
        self.assertAlmostEqual(peer.props['attr'][key] / 60., expected, places=5)

    async def stride(self, peer, player, count=6):
        # Drive only the packet admission clock. Each TCP position advances
        # by exactly the speed received on the wire times server elapsed time.
        start = player.actor.body.position
        rate = peer.props['move_data']['speed']
        before = self.server.counters['moves']
        when = max(player.travel.updated, time.monotonic())
        clock = SimpleNamespace(monotonic=lambda: when, time=time.time)
        with patch.object(player_avatar, 'time', clock), patch.object(session, 'time', clock):
            for step in range(1, count + 1):
                when += .1
                # Turn back before the entrance's loaded walls and AOI edge.
                offset = min(step, count - step) * .1 * rate
                xyz = (start[0] + offset, *start[1:])
                await peer.raw.send(peer.raw.movement(*xyz, speed=rate))
                await peer.wait_for(lambda: self.server.counters['moves'] == before + step
                                    or self.server.counters['rejected_moves'])
                if self.server.counters['rejected_moves']:
                    self.fail([r for r in self.records('protocol') if r['event'] == 'rejected_move'])
                self.assertLess(math.dist(player.actor.body.position, xyz), .001)
        self.assertFalse(peer.transforms)

    async def too_fast(self, peer, player, limit):
        start = player.actor.body.position
        await peer.raw.send(peer.raw.movement(*start, speed=limit + .1))
        await peer.wait_for(lambda: peer.transforms)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertEqual(player.actor.body.position, start)
        rejection, = [r for r in self.records('protocol') if r['event'] == 'rejected_move']
        self.assertEqual(rejection['reason'], 'speed_range')

    async def test_horses_leading_run_modes_and_cold_login(self):
        peer, player = await self.hero(1, 2, 3, 39)
        other, _ = await self.new_peer(1)
        await other.wait_for(lambda: player.actor.guid in other.nearby)
        public = other.nearby[player.actor.guid]
        self.assertNotIn('move_data', public)
        await peer.call('rpc_run_set_mode_manually', 1)
        await self.speed(peer, 7.5, 'SPD_FAST')
        for no, expected in ((1, 9.), (2, 9.9), (3, 10.8), (39, 9.)):
            await self.ride(peer, no)
            await self.speed(peer, expected)
            await other.wait_for(lambda: abs(public['attr']['SPD_RIDE_FAST'] - expected * 60) < .001)
            await self.stride(peer, player)
            if no == 39:
                await peer.call('rpc_change_riding_mode', 2)
                await self.speed(peer, 9 * (1 + self.tw.get('riding_mode_data', 2)['speedup']))
                await peer.call('rpc_change_riding_mode', 1)
                await self.speed(peer, expected)
            await peer.call('rpc_mount_down', '')
            await self.speed(peer, 7.5, 'SPD_FAST')
        await peer.call('rpc_run_set_mode', 0)
        await self.speed(peer, 5., 'SPD_SLOW')
        await peer.call('rpc_run_set_mode', 1)
        await self.speed(peer, 7.5, 'SPD_FAST')
        self.assertEqual((await self.stored(player))['move_data'], {'run_mode': 1})
        await self.restart()
        peer, player = await self.resume(0)
        await self.speed(peer, 7.5, 'SPD_FAST')
        self.assertEqual(peer.props['move_data']['run_mode'], 1)

    async def test_talent_navigation_and_expiration(self):
        peer, player = await self.hero(87)
        await self.ride(peer, 87)
        await self.edit(player, lambda s: s['character']['character_values'].update(
            self.tw.get('character_talent', 119)['equip_param']))
        for name, args in (('character_unlock_talent', (119,)), ('character_equip_talent', (1, 119))):
            reply, = await self.rpc(peer, name, *args, back='rpc_character_event')
            self.assertEqual(reply['error_code'], 0)
        await self.speed(peer, 10.8 * 1.1)
        nav = self.tw.get('ride_data', 87)['navigate_speed_key']
        await peer.call('rpc_check_change_move_speed', True)
        await self.speed(peer, 10.8 * 1.1 * nav)
        await self.stride(peer, player)
        await peer.call('character_equip_talent', 1, -1)
        await self.speed(peer, 10.8 * nav)
        await peer.call('rpc_check_change_move_speed', False)
        await self.speed(peer, 10.8)
        await self.too_fast(peer, player, 10.8)
        await self.edit(player, lambda s: s['mounts_data']['has_mounts'].update({87: int(time.time())}))
        await self.speed(peer, 5., 'SPD_SLOW')
        self.assertFalse(peer.props['mount']['is_riding'])

    async def test_local_coach_preserves_navigation_and_buff_at_wire_speed(self):
        peer, player = await self.hero(87)
        first, second = coach.coaches(self.tw, 5)[:2]
        await self.arrive(peer, player, 5, coach.coach_stand_point(first)[0])
        await self.ride(peer, 87)
        await peer.call('rpc_check_change_move_speed', True)
        row = self.tw.get('ride_data', 87)
        base = self.tw.get('move_speed', 1)['riding_run'] * (1 + row['speedup'])
        expected = base * row['navigate_speed_key']
        for station, effect in ((second, None), (first, self.tw.get('buffs', '110014_1'))):
            if effect:
                async with player.lock:
                    effects = player.combat.effects.copy()
                    buffs.apply(effects, self.tw, effect['No'], time.time(), 5)
                    await player.combat.commit(self.world, player, effects=effects, realtime=True)
                    await combat.finish(self.world, player)
                expected *= 1 + effect['SPD_RIDE_FAST_RATE']
            await self.speed(peer, expected)
            target, _ = coach.coach_stand_point(station)
            await self.keyword_call(peer, 'start_local_move', space_id=peer.raw.space_id)
            await self.keyword_call(peer, 'stop_local_move', pos=list(target), b=True)
            await peer.wait_for(lambda: peer.transforms, desc='mounted coach arrival')
            self.assertLess(math.dist(peer.transforms.pop()[0], target), .001)
            async with player.lock:
                self.assertLess(math.dist(player.actor.body.position, target), .001)
                limit = mounts.motion_limit(player, time.monotonic(), target)
                self.assertAlmostEqual(limit, expected)
                self.assertAlmostEqual(peer.props['move_data']['speed'], limit, places=5)
            self.assertTrue(peer.props['mount']['is_riding'])
            await self.stride(peer, player)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_coach_dismounts_at_foot_speed_before_arrival_without_ticks(self):
        peer, player = await self.hero(87)
        origin = coach.coach_stand_point(coach.coaches(self.tw, 5)[0])[0]
        destinations = [n for n, row in self.tw.rows['scene_info'].items()
                        if row.get('fb_riding') and coach.supported(self.tw, n)]
        self.assertTrue(destinations)
        await self.pause_ticks(player)
        for scene in destinations:
            with self.subTest(scene=scene):
                await self.arrive(peer, player, 5, origin)
                run = not self.tw.get('scene_info', scene).get('fb_run')
                await peer.call('rpc_run_set_mode', int(run))
                await self.ride(peer, 87)
                await peer.call('rpc_check_change_move_speed', True)
                await self.speed(peer, 10.8 * self.tw.get('ride_data', 87)['navigate_speed_key'])
                target, _ = coach.coach_stand_point(coach.coaches(self.tw, scene)[0])
                await peer.call('apply_enter_space', scene, b'', dict(position=list(target)))
                await peer.wait_for(lambda: peer.raw.map_no == scene, desc=f'coach to {scene}')
                self.assertLess(math.dist(peer.raw.xyz, target), .001)
                self.assertFalse(peer.props['mount']['is_riding'])
                expected = self.tw.get('move_speed', 1)['crash' if run else 'run']
                self.assertEqual(peer.props['move_data']['speed'], expected)
                async with player.lock:
                    self.assertTrue(player.pending)
                    self.assertEqual(mounts.motion_limit(player, time.monotonic(), target), expected)
                await peer.confirm_arrival()
                self.assertFalse(player.pending)
                self.assertFalse(p10_scene.local(self.world, player).navigating)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_water_and_acceleration_window(self):
        peer, player = await self.hero(82, 16)
        await peer.call('rpc_jump_chg_water', 2, player.actor.body.spaceno)
        await peer.wait_for(lambda: peer.props['jump']['InDeepWater'])
        await self.ride(peer, 82, 2)
        await self.speed(peer, 9 * (1 + self.tw.get('ride_data', 82)['water_speedup']))
        await peer.call('rpc_mount_down', '')
        await self.ride(peer, 16, 2)
        row = self.tw.get('ride_data', 16)
        cruise = 9 * (1 + row['speedup'])
        await self.speed(peer, cruise)
        self.assertEqual(await self.rpc(peer, 'mount_speed_up', back='rpc_mount_speed_up'), [0, {}])
        await self.speed(peer, row['speed_node'][-1])
        await self.stride(peer, player)
        async with player.lock:
            end = player.b3_scene_runtime['boost_until']
            await b3_scene_interact.tick_locked(self.world, player, end)
            await self.world.flush_owner(player)
        await self.speed(peer, cruise)
        await self.too_fast(peer, player, cruise)

    async def test_live_buff_apply_refresh_expire_and_overspeed(self):
        peer, player = await self.hero(3)
        await self.pause_ticks(player)

        async def transition(number, now):
            async with player.lock:
                effects = buffs.active(player.combat.effects, now, 2001, battle=False)
                if number:
                    buffs.apply(effects, self.tw, number, now, 2001)
                with combat.observe(player.session, 'effect_transition', time.perf_counter()):
                    receipt = await player.combat.commit(self.world, player, effects=effects,
                                                         now=now, realtime=True)
                    self.assertIsNone(receipt)
                    await combat.finish(self.world, player)

        for riding in (False, True):
            if riding:
                await self.ride(peer, 3)
            base = 10.8 if riding else 5.
            key = 'SPD_RIDE_FAST' if riding else 'SPD_SLOW'
            row = self.tw.get('buffs', '9736_1')
            initial = await self.stored(player)
            now = time.time()
            with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError) as write:
                await transition(row['No'], now)
                await self.speed(peer, base * 3, key)
                await self.stride(peer, player)
                await transition(row['No'], now + 1)
                await self.speed(peer, base * 3, key)
                await transition(None, now + 1 + row['rm_param'])
                await self.speed(peer, base, key)
                write.assert_not_awaited()
            self.assertEqual(await self.stored(player), initial)
        samples = [r for r in self.records('protocol') if r['event'] == 'combat_timing']
        self.assertEqual([r['commit_ms'] for r in samples], [0.] * 6)
        await self.too_fast(peer, player, 10.8)

    async def test_fast_run_buff_raises_the_map_ceiling_but_still_rejects_excess(self):
        peer, player = await self.hero()
        await peer.call('rpc_run_set_mode_manually', 1)
        await self.speed(peer, 7.5, 'SPD_FAST')
        effects = {}
        buffs.apply(effects, self.tw, 9736, time.time(), player.actor.body.spaceno)
        async with player.lock:
            await player.combat.commit(self.world, player, effects=effects, realtime=True)
            await combat.finish(self.world, player)
        expected = 7.5 * (1 + self.tw.get('buffs', '9736_1')['SPD_FAST_RATE'])
        self.assertGreater(expected, player.travel.limits.max_speed)
        await self.speed(peer, expected, 'SPD_FAST')
        await self.stride(peer, player)
        await self.too_fast(peer, player, expected)

    async def test_restart_clears_navigation_keeps_timed_effect_and_tick_expires_it(self):
        peer, player = await self.hero(87)
        await self.ride(peer, 87)
        await peer.call('rpc_check_change_move_speed', True)
        nav = self.tw.get('ride_data', 87)['navigate_speed_key']
        await self.speed(peer, 10.8 * nav)
        effects = {}
        buffs.apply(effects, self.tw, 110014, time.time(), player.actor.body.spaceno)
        async with player.lock:
            await player.combat.commit(self.world, player, effects=effects, realtime=True)
            await combat.finish(self.world, player)
        await self.speed(peer, 10.8 * nav * 1.5)
        await self.restart()
        peer, player = await self.resume(0)
        await self.speed(peer, 10.8 * 1.5)
        self.assertAlmostEqual((await self.stored(player))['attr']['SPD_RIDE_FAST'], 10.8 * 1.5 * 60)
        fx = player.combat.effects[110014]
        clock = SimpleNamespace(time=lambda: fx.start + fx.duration, monotonic=time.monotonic)
        async with player.lock:
            with patch.object(combat, 'time', clock), patch.object(
                    self.server.db, 'commit_properties', side_effect=AssertionError):
                await player.combat.tick(player)
                await self.world.flush_owner(player)
        await self.speed(peer, 10.8)
        self.assertNotIn(110014, player.combat.effects)

    async def test_combat_control_cancels_navigation_without_saving(self):
        peer, player = await self.hero(87)
        await self.ride(peer, 87)
        await peer.call('rpc_check_change_move_speed', True)
        await self.speed(peer, 10.8 * self.tw.get('ride_data', 87)['navigate_speed_key'])
        effects = {}
        buffs.apply(effects, self.tw, 10034, time.time(), player.actor.body.spaceno)
        async with player.lock:
            with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError):
                await player.combat.commit(self.world, player, effects=effects, realtime=True)
                await p10_scene.tick_locked(self.world, player, time.monotonic())
                await self.world.flush_owner(player)
        await self.speed(peer, 10.8)
        self.assertFalse(p10_scene.local(self.world, player).navigating)

    async def test_huashan_combo_hit_projects_self_speed_without_commit(self):
        peer, player = await self.hero()
        mob = await self.world.spawn_monster(5, 10032, reservation=True)
        await self.arrive(peer, player, 5, mob.body.position)
        await self.approach(peer, player, mob)
        await self.pause_ticks(player)
        before = await self.stored(player)
        # hit_points[1203_1_120301] adds 剑啸 to the caster on the third hit.
        point = self.tw.get('hit_points', '1203_1_120301')
        effect, = point['buffs']
        rate = self.tw.get('buffs', f"{effect['no']}_1")['SPD_SLOW_RATE']
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError) as write:
            for skill in (1201, 1202, 1203):
                await self.cast(peer, player, skill)
            await self.cue(peer, player, point['skill_id'], point['hit_point'], mob.entity.wire_id)
            await self.speed(peer, 5 * (1 + rate), 'SPD_SLOW')
            self.assertIn(effect['no'], player.combat.effects)
            self.assertGreater(mob.body.attrs['HP'], 0)
            write.assert_not_awaited()
        self.assertEqual(await self.stored(player), before)
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing'
                and r['rpc_name'] in ('combat_skill_begin', 'combat_hit')]
        self.assertEqual([r['commit_ms'] for r in rows], [0.] * 4)
        self.assertTrue(all(r['push_ms'] > 0 for r in rows))
