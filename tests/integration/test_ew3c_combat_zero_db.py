"""TW 63.1.1.79, server-only draft. Local TCP clients and disposable SQLite."""
from contextlib import contextmanager
import time
from unittest.mock import patch

from hjyy.entities.avatar_members.imp_session import LOCAL_TIME_EVENT
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (battle_fields, battle_hits, battle_math, boss_ai,
                           combat, dungeon, dungeon_cues, dungeon_interactions, dungeon_mechanics,
                           p11_battlefield as pvp, p11_fair_lunjian as fair, p11_spar,
                           p12_pvp_guild_gaps as gaps, recovery)
from hjyy.sync.recovery import TIMERS
from tests.integration import (lv129_pvp, test_dungeon_coop as coop, test_engine_e2_combat as live,
                               test_wave3d2_bounty_jail as hunts)
from tests.integration.lv129_support import Loopback
from tests.unit import test_p10b_dungeons_129 as raids


class Realtime(Loopback):
    records = live.Realtime.records
    stored = live.Realtime.stored
    pause_ticks = live.Realtime.pause_ticks
    cast = live.Realtime.cast
    cue = live.Realtime.cue
    end = live.Realtime.end
    group = raids.RaidSockets.group
    enter = raids.RaidSockets.enter
    bounty = hunts.Encounters.bounty
    create_order = hunts.Encounters.create_order
    swing = hunts.Encounters.swing
    guild_rpc = lv129_pvp.Battles.guild_rpc

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'rpc_sync', 'rpc_client_jump_on_syn_info'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.assertFalse((self.config.runtime / 'logs/errors.log').read_text())

    def timings(self, name):
        return [r for r in self.records('protocol') if r['event'] == 'combat_timing'
                and r['rpc_name'] == name]

    @contextmanager
    def hot(self, player, name):
        db = self.server.db
        before = len(self.timings(name))
        with (patch.object(db, 'commit_properties', side_effect=AssertionError('hot write')) as write,
              patch.object(db, 'delivered', side_effect=AssertionError('hot receipt')) as delivered,
              combat.observe(player.session, name, time.perf_counter())):
            yield
        write.assert_not_awaited()
        delivered.assert_not_awaited()
        rows = self.timings(name)[before:]
        self.assertEqual([r['commit_ms'] for r in rows], [0])
        if name in ('dungeon.ice', 'dungeon.web', 'dungeon.poison', 'battlefield.poll',
                    'recovery.course', 'recovery.natural'):
            self.assertGreater(rows[0]['push_ms'], 0)

    async def test_atomic_medicine_live_healing_and_checkpoint_restart(self):
        peer, player = await self.new_peer(0, level=89)
        await self.pause_ticks(player)
        no = 315000
        row = self.tw.get('stuff_items', no)
        key = await self.grant(player, no, 2)
        await self.edit(player, lambda d: d['attr'].update(HP=1, MP=1))
        start = recovery.wall_ms()
        with patch.object(recovery, 'wall_ms', return_value=start):
            use = await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
            self.assertEqual(use[:2], [1, 0])
            used = await self.stored(player)
            self.assertEqual(used[recovery.NORMAL_BAG][key]['wrap_count'], 1)
            self.assertEqual(used[TIMERS][row['subtype']]['ticks'], 0)
            self.assertEqual(used['attr']['HP'], 1 + row['hp_recover_amount'])
            self.assertNotEqual((await self.rpc(peer, 'rpc_use_stuff', key,
                                               back='rpc_stuff_operation_back'))[1], 0)
        async with player.lock:
            with self.hot(player, 'recovery.course'):
                for seconds in (1, 1, 2, 3):
                    with patch.object(recovery, 'wall_ms', return_value=start + seconds * 1000):
                        await recovery._settle_timers(self.world, player)
            hp = used['attr']['HP'] + int(3 * row['med_hp_recovery_per_sec_amount'])
            await peer.wait_for(lambda: peer.props['attr']['HP'] == hp)
            self.assertEqual(await self.stored(player), used)
            with self.hot(player, 'recovery.natural'):
                for delta in (0, recovery.REGEN_INTERVAL_MS):
                    with patch.object(recovery, 'wall_ms', return_value=start + delta):
                        await recovery._regen(self.world, player)
            await peer.wait_for(lambda: peer.props['attr']['HP'] > hp and peer.props['attr']['MP'] > 1)
            self.assertEqual(await self.stored(player), used)
            with patch.object(combat, 'time', wraps=time) as clock:
                clock.monotonic.return_value = player.actor.properties.dirty_since + self.config.save_interval
                await player.combat.save_dirty(self.world, player, periodic=True)
            saved = await self.stored(player)
            self.assertEqual(saved[TIMERS][row['subtype']]['ticks'], 3)
            self.assertEqual(saved['attr']['HP'], peer.props['attr']['HP'])
        with patch.object(recovery, 'wall_ms', return_value=start + 3000):
            await self.restart()
            _, role = await self.resume(0)
            self.assertEqual(self.item_count(role, no), 1)
            self.assertEqual(self.snapshot(role)['attr']['HP'], saved['attr']['HP'])
            self.assertEqual(self.snapshot(role)[TIMERS], saved[TIMERS])

    async def airborne_target(self, scene, capacity, number, skill_key):
        peer = await self.group(2, capacity)
        inst = await self.enter(scene)
        player = self.players[0]
        for p in self.players:
            await self.pause_ticks(p)
        # Use the archived boss placement and cue, isolated from other fights.
        serial = next(r['serial_id'] for r in inst.flow.monsters.values() if r['monster_no'] == number)
        mob = dungeon.dungeon_point(self.tw, inst.spaceno, serial, number,
                                    inst.flow.monster_level).create(self.world.app)
        mob.body.boss_state = state = boss_ai.BossState()
        player.actor.body.position = mob.body.position
        await self.rpc(peer, 'rpc_jump_state_change', 401, list(mob.body.position), mob.body.position[1],
                       back='rpc_client_jump_on_syn_info')
        self.assertTrue(player.air.active)
        self.assertEqual(player.air.jump_state, 401)
        skill = self.tw.get('skill', skill_key)
        (_, _, field), = dungeon_cues.monster_clip(self.tw, number, skill['id'])['events']
        boss_ai._spawn_fields(self.tw, state, skill, mob, time.time(), player, [player], trigger=int(field))
        return peer, inst, player, mob, state

    async def test_web_knocks_down_airborne_target_without_commit(self):
        _, inst, player, mob, state = await self.airborne_target(2090, 5, 19337, '307302_1')
        zone, = state.active_fields
        now = zone.start + 1.
        boss_ai._advance_launcher(self.tw, state, mob, zone, player, now)
        hit, = state.pending_hits
        saved = await self.stored(player)
        async with player.lock:
            with self.hot(player, 'dungeon.web'):
                skill = self.tw.get('skill', f'{hit.skill_id}_1')
                await battle_hits.monster_hit(self.world, player, mob, skill, hit.point, now)
                dungeon_mechanics.linked_effect(state, mob, player, hit.point, now)
                item, = state.mechanics.values()
                self.assertTrue(player.air.active)
                await dungeon_mechanics._advance_locked(self.world, inst, mob, state, player, item, now)
                self.assertTrue(item.frozen)
                self.assertFalse(player.air.active)
                self.assertEqual(player.air.jump_state, 0)
        self.assertEqual(await self.stored(player), saved)

    async def test_ice_warning_freeze_pulses_and_release(self):
        peer, inst, player, mob, state = await self.airborne_target(2126, 10, 22125, '190407_1')
        item, = state.mechanics.values()
        saved = await self.stored(player)
        async with player.lock:
            with self.hot(player, 'dungeon.ice'):
                await dungeon_mechanics._advance_locked(self.world, inst, mob, state, player, item, item.start)
                self.assertFalse(player.air.active)
                self.assertEqual(player.air.jump_state, 0)
                for at in (item.start + .21, item.freeze, item.freeze + 1, item.freeze + 2):
                    await dungeon_mechanics._advance_locked(self.world, inst, mob, state, player, item, at)
                self.assertTrue(player.combat.forbid_move)
                self.assertEqual(item.hp_steps, 2)
                self.assertIsNotNone(item.prison)
                await dungeon_mechanics._release_locked(self.world, inst, mob, state, player, item)
        hp = saved['attr']['HP'] - 2 * round(saved['attr']['HP_MAX'] * -item.control['change_HPMPJP_PCT'][2])
        await peer.wait_for(lambda: peer.props['attr']['HP'] == hp)
        self.assertEqual(peer.props['jump']['JP'], 0.)
        self.assertFalse(player.combat.forbid_move or state.mechanics)
        self.assertEqual(await self.stored(player), saved)
        async with player.lock:
            receipt = await player.combat.commit(self.world, player, battle=False, realtime=True)
            await combat.finish(self.world, player, receipt)
        self.assertEqual((await self.stored(player))['attr']['HP'], hp)

    async def test_spider_poison_live_pulses_and_durable_death(self):
        peer = await self.group(2, 5)
        inst = await self.enter(2085)
        player, flow = self.players[0], inst.flow
        for p in self.players:
            await self.pause_ticks(p)
        row = flow.interact_points[3]
        key = f"{row['No']}_{row['state']}"
        self.assertTrue(flow._fire_event(self.world, inst, 41, self.clock))
        player.actor.body.position = row['position']
        dungeon_interactions.candidates(self.world, inst, player)
        no, = self.tw.get('components', key)['buff']
        seconds, delta = self.tw.get('buffs', f'{no}_1')['timer_add_HP']
        medicine = self.tw.get('stuff_items', 315000)
        await self.edit(player, lambda data: data['attr'].update(HP=-3 * delta - medicine['hp_recover_amount']))
        stack = await self.grant(player, medicine['no'])
        reply = await self.rpc(peer, 'rpc_use_stuff', stack, back='rpc_stuff_operation_back')
        self.assertEqual(reply[:2], [1, 0])
        before = await self.stored(player)
        async with player.lock:
            with self.hot(player, 'dungeon.poison'):
                for pulse in range(3):
                    await dungeon_interactions.tick_locked(self.world, inst, player, self.clock + pulse * seconds)
            self.assertIn(no, player.combat.effects)
            await peer.wait_for(lambda: peer.props['attr']['HP'] == -delta)
            self.assertEqual(await self.stored(player), before)
            player.combat.replaced_skills[101] = (102, time.time() + 1)
            player.combat.common_id = 101
            await dungeon_interactions.tick_locked(self.world, inst, player, self.clock + 3 * seconds)
        await peer.wait_for(lambda: peer.props['attr']['HP'] == 0)
        self.assertTrue(player.combat.dead)
        self.assertFalse(player.combat.replaced_skills or player.combat.common_id)
        self.assertNotIn(peer.raw.entity.id, flow.point_pulses)
        dead = await self.stored(player)
        self.assertEqual(dead['attr']['HP'], 0)
        self.assertEqual(dead[TIMERS][medicine['subtype']]['ticks'], medicine['med_recovery_time'])
        self.assertEqual(dead['base']['dead_client_info']['player_name'],
                         self.tw.get('components', key)['state_name'])
        await self.restart()
        _, loaded = await self.resume(0)
        self.assertTrue(loaded.combat.dead)

    async def test_battlefield_projection_no_poll_commits_then_settle_once(self):
        room = await self.arena_entry(fair.SINGLE)
        await self.pvp_tick(room.starts - self.now)
        peer, other = self.peers
        player, target = self.players
        member, victim = self.members
        for p in self.players:
            await self.pause_ticks(p)
        self.assertFalse(await pvp.intercept(player.session, 'rpc_abandon_collect', ()))
        await self.approach(peer, player, target.actor)
        saved = await self.stored(target)
        with self.hot(player, 'battlefield.poll'):
            await self.cast(peer, player, 101, target.actor.entity.wire_id)
            await self.cue(peer, player, 101, 10101, target.actor.entity.wire_id)
            await other.wait_for(lambda: 0 < other.props['attr']['HP'] < victim.maximum)
            await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[101])
            await self.end(peer, player, 101)
            self.assertEqual(other.props['attr']['HP'], victim.hp)
            for _ in range(3):
                room.touch()
                await self.pvp_tick(pvp.POLL)
            self.assertEqual(member.damage, victim.maximum - victim.hp)
            self.assertTrue(all(m.revision == room.revision for m in self.members))
        self.assertEqual(saved, await self.stored(target))
        victim.hp = 1
        await self.swing(peer, player, target)
        await self.pvp_tick()
        self.assertEqual(room.phase, pvp.DONE)
        score = self.snapshot(player)[fair.ROOT]['score']
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_results WHERE settled=1'), 2)
        await self.restart()
        _, loaded = await self.resume(0)
        self.assertEqual(self.snapshot(loaded)[fair.ROOT]['score'], score)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_results WHERE settled=1'), 2)

    async def test_field_buff_immediate_projection_and_cancel_only_an_active_channel(self):
        room = await self.arena_entry(pvp.OLD)
        await self.pvp_tick(room.starts - self.now)
        player, peer, member = self.players[0], self.peers[0], self.members[0]
        cfg = self.tw.get(room.key + '_buffs', 1)
        index = next(i for i in cfg['buff_id_' + str(member.camp)] if i in room.buffs)
        no = room.buffs[index]
        pos = self.tw.get(f'spaces.s{room.scene}.navipoint', index)['position']
        await self.move_to(player, pos)
        point = room.points[next(iter(room.fires))]
        with self.hot(player, 'battlefield.buff'):
            await peer.call('battlefield_collect_buff', index, list(pos))
            await peer.wait_for(lambda: no in peer.props[room.key]['effective_buffs'])
            self.assertIn(no, member.effects)
            self.assertNotIn(no, player.combat.effects)
            await self.pvp_tick(pvp.POLL)
        await self.approach(peer, player, point)
        with self.hot(player, 'battlefield.cancel'):
            await peer.call('battlefield_collect_start', point.entity.wire_id)
            await peer.wait_for(lambda: member.channel)
            self.assertTrue(await pvp.intercept(player.session, 'rpc_abandon_collect', [1]))
            self.assertFalse(await pvp.intercept(player.session, 'rpc_abandon_collect', [1]))
            self.assertFalse(await pvp.intercept(player.session, 'rpc_ahead_finish_collect',
                                                 [point.entity.wire_id]))

    async def test_hunt_nonfatal_then_escrow_and_death_restart(self):
        (_, issuer), (peer, hunter), (client, target) = await self.create_order()
        await self.bounty(peer, 'pickup_task', 20, self.tid, 0)
        await self.approach(peer, hunter, target.actor)
        await self.bounty(peer, 'enter_pvp', self.victim)
        for p in (hunter, target, issuer):
            await self.pause_ticks(p)
        await self.level(target, hunter.actor.body.level)
        await self.edit(target, lambda data: data['attr'].update(HP=data['attr']['HP_MAX']))
        before = await self.stored(target)
        with self.hot(hunter, 'assassination.hit'):
            await self.swing(peer, hunter, target)
            hp = self.snapshot(target)['attr']['HP']
            self.assertTrue(0 < hp < before['attr']['HP'])
            await client.wait_for(lambda: client.props['attr']['HP'] == hp)
        self.assertEqual(self.timings('combat_hit')[-1]['commit_ms'], 0)
        self.assertEqual(await self.stored(target), before)
        await self.edit(target, lambda data: data['attr'].update(HP=1))
        await self.swing(peer, hunter, target)
        self.assertTrue(target.combat.dead)
        self.assertGreater(self.timings('combat_hit')[-1]['commit_ms'], 0)
        self.assertEqual((await self.stored(target))['attr']['HP'], 0)
        self.assertFalse(self.snapshot(issuer)['assassination']['published'])
        await self.restart()
        _, loaded = await self.resume(1)
        self.assertEqual(self.base(loaded)['silver'], self.price)
        self.assertEqual(self.item_count(loaded, self.tw.get('assassination_pvp', 1)['shengsi_type']), 0)

    async def test_guild_group_cast_and_two_victims_do_not_query_sqlite(self):
        wars = await self.war_clock()
        pairs = [await self.new_peer(i, level=129) for i in range(3)]
        (peer, source), (host, first), (ally, second) = pairs
        rules = self.tw.get('guild_declare_war', 1)
        money = 2 * rules['war_fee_normal']
        self.enterContext(patch.object(gaps, 'time', wars.time))
        guilds = [await self.found_guild([role], seq=i + 1, level=4, funds=money, force=force)
                  for i, ((_, role), force) in enumerate(zip(pairs, (4, 5, 6)))]
        attacker, defender, helper = map(self.server.codec.wire, guilds)
        prefix = gaps.WAR_PREFIX
        await self.guild_rpc(host, prefix + 'apply_alliance', helper)
        await self.guild_rpc(ally, prefix + 'reply_alliance_application', defender, True)
        await self.guild_rpc(peer, prefix + 'to_other_guild', defender, 0, 0)
        await self.guild_rpc(host, prefix + 'invite_alliance_to_war', attacker)
        scene = rules['war_map'][0]
        pos = next(p['position'] for p in self.tw.rows[f'spaces.s{scene}.navipoint'].values()
                   if p.get('position') and not p11_spar.locate(self.tw, scene, p['position']).safe)
        for client, role in pairs:
            await self.arrive(client, role, scene, pos)
        self.now += max(self.tw.get('safe_area_config', 1)[k] for k in ('protect_time', 'protect_time_scene')) + 1
        self.assertTrue(wars.war_pair(self.world, source, first))
        self.assertFalse(wars.war_pair(self.world, source, second))
        reply = await self.rpc(ally, gaps.ENTER, defender, attacker, back=prefix + 'enter_alliance_battle_back')
        self.assertEqual(reply[0], 0)
        # The entry reply precedes guild notifications. Wait for the next
        # frame on this session before forbidding SQL during the attack.
        await ally.call('time_sync', self.now)
        await ally.wait_rpc('client_sync', lambda a: a[0] == LOCAL_TIME_EVENT and a[1]['s'] == self.now)
        self.assertTrue(wars.war_pair(self.world, source, second))
        await peer.wait_for(lambda: all(p.actor.guid in source.view.members for p in (first, second)))
        for _, p in pairs:
            await self.pause_ticks(p)
        saved = [await self.stored(p) for p in (first, second)]
        with (self.hot(source, 'guild.group'),
              patch.object(self.server.db, 'chat', side_effect=AssertionError('hot SQL')) as sql):
            self.assertTrue(wars.war_pair(self.world, source, first))
            self.assertFalse(wars.war_pair(self.world, first, second))
            target = first.actor.entity.wire_id
            tid = await self.cast(peer, source, 101, target)
            args = [101, 10101, list(pos), source.actor.body.yaw,
                    [[target], [second.actor.entity.wire_id]], target]
            await peer.call('combat_hit', tid + 1, args, {})
            await self.end(peer, source, 101)
            self.assertEqual(self.timings('combat_hit')[-1]['commit_ms'], 0)
            for (client, p), before in zip(pairs[1:], saved):
                await client.wait_for(lambda: 0 < client.props['attr']['HP'] < before['attr']['HP'])
            sql.assert_not_awaited()
        self.assertEqual([await self.stored(p) for p in (first, second)], saved)
        self.now = await self.scalar('SELECT ends FROM guild_conflicts')
        self.assertFalse(wars.war_pair(self.world, source, first))
        await wars.tick(self.world, self.now)
        self.assertFalse(wars._hub(self.world).opponents)

    async def test_record_hp_through_wire_cue_then_lethal_guard_and_delayed_heal(self):
        peer, player = await self.new_peer(0, school=8, level=89)
        mob = await self.world.spawn_monster(2104, 1)
        await self.arrive(peer, player, 2104, mob.body.position)
        await self.pause_ticks(player)
        uid = player.actor.entity.wire_id
        recorded = self.snapshot(player)['attr']['HP_MAX'] // 2
        await self.edit(player, lambda data: data['attr'].update(HP=recorded))
        with self.hot(player, 'record_hp'):
            await self.cast(peer, player, 804, uid)
            await self.cue(peer, player, 804, 80401, uid)
            await peer.wait_for(lambda: player.combat.recorded_life)
            await self.end(peer, player, 804)
            async with player.lock:
                now = time.time()
                row = self.tw.get('buffs', '80001_1')
                combat.live_edit(self.world, player, ('attr',), lambda data: data['attr'].update(HP=1))
                await battle_hits.monster_strike(self.world, player, mob, now)
                await peer.wait_for(lambda: peer.props['attr']['HP'] == 1)
                self.assertFalse(player.combat.dead)
                self.assertIn(row['dead_buff'], player.combat.effects)
                due = now + row['revive_delay']
                await player.combat.restore_life(self.world, player, due - .001)
                self.assertEqual(self.snapshot(player)['attr']['HP'], 1)
                await player.combat.restore_life(self.world, player, due)
                await peer.wait_for(lambda: peer.props['attr']['HP'] == recorded)
                child = self.tw.get('buffs', f"{row['dead_buff']}_1")
                self.assertIn(child['add_new_buff'][0], player.combat.effects)
        await self.restart()
        _, loaded = await self.resume(0)
        self.assertFalse(loaded.combat.dead or loaded.combat.recorded_life)
        self.assertEqual(self.snapshot(loaded)['attr']['HP'], recorded)

    async def test_specialization_resolves_placeholder_from_a_real_cast(self):
        peer, player = await self.new_peer(0, school=3, level=129)
        await self.pause_ticks(player)
        row = self.tw.get('zongpai_base', 302)

        def select(data):
            data['zongpai'] = {'ID': row['zongpai_id'], 'No': row['zongpai_no']}
            data['skills'][324]['zongpai_no'] = row['zongpai_no']
            data['attr']['HP'] = 1

        await self.edit(player, select)
        uid = player.actor.entity.wire_id
        with self.hot(player, 'specialization'):
            await self.cast(peer, player, 324, uid)
            self.assertEqual(player.combat.cast.zongpai_no, row['zongpai_no'])
            args = [b'', 324001, 1, b'', b'', b'', b'', b'', uid, b'', b'create_1',
                    player.actor.body.yaw, list(player.actor.body.position), 324, []]
            await peer.call('combat_magic_field', args)
            await peer.wait_for(lambda: player.combat.fields)
            zone, = player.combat.fields
            self.assertEqual(zone.row['no'], self.tw.get(
                'zongpai_replace_mf', (324001, row['zongpai_no']))['replace'])
            async with player.lock:
                await battle_fields.tick(self.world, player, zone.start)
            await peer.wait_for(lambda: peer.props['attr']['HP'] > 1)
            self.assertFalse(player.combat.fields)

    async def test_high_ratio_field_pulses_reach_wire_monster_health(self):
        peer, player, mob = await live.Realtime.encounter(self, 0, 7)
        await self.pause_ticks(player)
        # Neither form is a default skill_panel button. Stage the server's
        # derived cast only; retain the live area, formula, monster and AOI.
        start = time.time()
        for number in (723001, 734001):
            row = self.tw.get('magic_fields', f'{number}_1')
            no = row['use_skill_num']
            skill = self.tw.get('skill', f'{no}_1')
            cast = combat.Cast(skill, self.tw.get('skill_dmg', f'{no}_1'), no, player.combat.last_tid + 1,
                               player.view.epoch, b'', start + row['lifetime'])
            zone = battle_fields.Field(cast, row, player.actor.body.position, start,
                                       battle_fields._build_timers(row))
            before = mob.body.attrs['HP']
            async with player.lock:
                with (self.hot(player, 'field.ratio'),
                      patch.object(battle_hits, 'calculate', wraps=battle_hits.calculate) as formula):
                    await battle_fields._fire(self.world, player, zone, start)
                point = formula.call_args.args[6]
                self.assertEqual(point['damage_pct'], row['use_skill_num_per'])
                self.assertGreater(point['damage_pct'], 1.)
            after = mob.body.attrs['HP']
            self.assertTrue(0 < after < before)
            await peer.wait_for(lambda: peer.scene_objects[mob.guid][2]['attr']['HP'] == after)
