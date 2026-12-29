"""TW 63.1.1.79, server-only draft. Loopback TCP and disposable SQLite only."""
import asyncio
import json
import os
from statistics import median
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (battle_effects, battle_fields, battle_hits, battle_math, combat,
                           dungeon, equipment, kill_rewards, qinggong)
from hjyy.sync.store import _unpack
from tests.integration import test_dungeon_coop as coop, test_wave2a_combat as wire
from tests.integration.lv129_support import Loopback


class Realtime(Loopback):
    encounter = wire.CombatWire.encounter
    cast = wire.CombatWire.cast
    cue = wire.CombatWire.cue
    packet = wire.CombatWire.packet

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'rpc_sync', 'rpc_client_jump_on_syn_info'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5

    def records(self, name):
        path = self.config.runtime / 'logs' / (name + '.jsonl')
        return [json.loads(row) for row in path.read_text().splitlines()] if path.exists() else []

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.assertFalse((self.config.runtime / 'logs/errors.log').read_text())

    async def pause_ticks(self, player):
        # Drive ticks explicitly. Keep the real gateway, visibility and SQLite
        # worker, without clock sleeps or unrelated scheduled saves.
        async with player.lock:
            player.task.cancel()
        await asyncio.gather(player.task, return_exceptions=True)

    async def stored(self, player):
        raw = await self.scalar('SELECT document FROM sync_state WHERE entity=?', player.session.char.id)
        return _unpack(json.loads(raw))

    async def end(self, peer, p, skill, next_skill=0):
        await peer.call('rpc_combat_skill_end', [skill, next_skill, p.combat.last_tid + 1])
        await peer.wait_for(lambda: p.combat.cast is None)

    async def damage(self, peer, p, mob, skill, point):
        uid = mob.entity.wire_id
        before = mob.body.attrs['HP']
        await self.cast(peer, p, skill, uid)
        await self.cue(peer, p, skill, point, uid)
        hit = await self.packet(peer, skill, point, uid)
        after = max(0, before - hit[4])
        self.assertGreater(hit[4], 0)
        self.assertEqual(mob.body.attrs['HP'], after)
        self.assertEqual(peer.scene_objects[mob.guid][2]['attr']['HP'], after)

    async def test_rwz_graph_requires_a_charged_learned_attack_and_shields_actual_damage(self):
        # SkillHelper.report_to_server:283 and _sync_hit:687 carry the skill
        # and cue. Only the server's passive supplies their damage/shield tier.
        point = self.tw.get('hit_points', '901503_1_90150301')
        skill = point['skill_id']
        row = self.tw.get('skill', f'{skill}_1')
        self.assertEqual(row['graph'], 'rwz_graph')
        passive = self.tw.get('passive_skills', '90103_11')
        level = passive['buff_level']
        charge, cooldown = passive['buff_id']
        original, replacement = self.tw.get('buffs', f'{charge}_{level}')['other_skill_replace'][0][:2]
        self.assertEqual(replacement, skill)
        shield, = (b['no'] for b in point['buffs'] if b.get('damage_all'))
        rate = self.tw.get('buffs', f'{shield}_{level}')['shield_type_param5']
        peer, player, mob = await self.encounter(0, row['school'])
        await self.pause_ticks(player)
        state, target = player.combat, mob.entity.wire_id
        before = mob.body.attrs['HP']
        await self.cast(peer, player, skill, target, error=True)
        async with player.lock:
            battle_effects.apply(state.effects, self.tw, charge, time.time(),
                                 player.actor.body.spaceno, level=level, battle=True)
        # A saved panel requires all native skills. Remove only the learned
        # entry in the owner's detached snapshot for this one request.
        snapshot = player.actor.properties.snapshot_root

        def unlearned(name, view):
            root = snapshot(name, view)
            if name == 'skills':
                del root[original]
            return root

        with patch.object(player.actor.properties, 'snapshot_root', unlearned):
            await self.cast(peer, player, skill, target, error=True)
        self.assertIsNone(state.cast)
        self.assertIn(charge, state.effects)
        self.assertNotIn(cooldown, state.effects)
        self.assertNotIn(shield, state.shields)
        self.assertEqual(mob.body.attrs['HP'], before)
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            await self.damage(peer, player, mob, skill, point['hit_point'])
        self.assertEqual(state.cast.growth['level'], level)
        self.assertNotIn(skill, self.snapshot(player)['skills'])
        self.assertNotIn(charge, state.effects)
        self.assertIn(cooldown, state.effects)
        self.assertEqual(state.shields[shield], (before - mob.body.attrs['HP']) * rate)
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing']
        self.assertEqual([r['rpc_name'] for r in rows], ['combat_skill_begin'] * 3 + ['combat_hit'])
        self.assertTrue(all(r['commit_ms'] == 0 for r in rows))

    async def test_combo_and_hit_packets_without_any_sqlite_commit(self):
        peer, p, mob = await self.encounter(0, 4)
        await self.pause_ticks(p)
        props = p.actor.properties
        revision = props.revision
        initial = await self.stored(p)
        initial_hp = mob.body.attrs['HP']
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')) as write:
            for _ in range(4):
                if 401 in p.combat.deadlines:
                    await asyncio.sleep(max(0., p.combat.deadlines[401] - time.time()))
                for skill, point in ((401, 40101), (402, 40201), (403, 40301)):
                    await self.damage(peer, p, mob, skill, point)
                    await self.end(peer, p, skill, self.tw.get('skill', f'{skill}_1').get('combo', 0))
                    async with p.lock:
                        await self.world.p11_team.stats.tick_locked(p)
            await self.cast(peer, p, 405, mob.entity.wire_id)
            await self.end(peer, p, 405)
            write.assert_not_awaited()
        # Standalone status packets and mixed owner updates share one baseline.
        stats = peer.props['damage_stat_data']
        self.assertEqual(stats['xps']['sum_damage'], initial_hp - mob.body.attrs['HP'])
        for skill in (401, 402, 403):
            self.assertEqual(stats['initiate_skill_data'][f'0_{skill}']['h_times'], 4)
        protocol = self.records('protocol')
        rows = [row for row in protocol if row['event'] == 'combat_timing']
        self.assertEqual(sum(r['rpc_name'] == 'combat_hit' for r in rows), 12)
        self.assertEqual(sum(r['rpc_name'] == 'combat_skill_begin' for r in rows), 13)
        self.assertTrue(all(r['commit_ms'] == 0 and r['compute_ms'] >= 0
                            and r['lock_ms'] >= 0 and r['push_ms'] > 0 for r in rows))
        received = [r['timestamp'] for r in protocol
                    if r['event'] == 'receive' and r.get('rpc_name') == 'combat_hit']
        updates = [r['timestamp'] for r in self.records('world')
                   if r['event'] == 'update' and r['target'] == mob.guid and 'attr.HP' in r['fields']]
        delays = [(end - start) * 1000 for start, end in zip(received, updates, strict=True)]
        self.assertEqual(len(delays), 12)
        self.assertTrue(all(t >= 0 for t in delays))
        if os.environ.get('HJYY_COMBAT_TIMING'):
            print('receive to HP (ms)', len(delays), median(delays), max(delays))
            for name in ('combat_skill_begin', 'combat_hit'):
                samples = [r['lock_ms'] + r['compute_ms'] + r['push_ms'] for r in rows if r['rpc_name'] == name]
                print(name, '(ms)', len(samples), median(samples), max(samples))
        self.assertEqual(revision, props.revision)
        self.assertEqual(initial, await self.stored(p))
        live = self.snapshot(p)
        self.assertLess(live['attr']['MP'], initial['attr']['MP'])
        self.assertIn('405', json.loads(live['base'][combat.TIMERS])['cooldowns'])
        self.assertIsNotNone(props.dirty_since)
        await self.restart()
        _, resumed = await self.resume(0)
        saved = self.snapshot(resumed)
        for key in ('MP', 'GP', 'SCHOOL_RES', 'HP'):
            self.assertEqual(live['attr'][key], saved['attr'][key])
        self.assertIn(405, resumed.combat.deadlines)
        self.assertIsNone(resumed.combat.cast)

    async def test_battle_jump_rate_pushes_live_and_survives_checkpoints(self):
        peer, p, mob = await self.encounter(0, 6)
        await self.pause_ticks(p)
        self.assertFalse(p.combat.in_battle)
        initial = await self.stored(p)
        normal = initial['jump']['JP_resume_speed']
        row = self.tw.get('jump_resume', p.actor.body.school)
        fighting = row['QP_pve_recovery'] * (1 + initial['attr'].get('QP_RECOVERY_RATE', 0))
        self.assertNotEqual(normal, fighting)
        refresh = 'rpc_client_jump_on_syn_info'
        peer.take(refresh)

        async def rate_tick(expected):
            db = self.server.db
            async with p.lock:
                revision = p.actor.properties.revision
                with (patch.object(db, 'commit_properties', side_effect=AssertionError('jump write')),
                      patch.object(db, 'delivered', side_effect=AssertionError('jump receipt')),
                      combat.observe(p.session, 'qinggong.tick_locked', time.perf_counter())):
                    await qinggong.tick_locked(self.world, p, time.monotonic())
                self.assertEqual(p.actor.properties.revision, revision)
                self.assertIsNotNone(p.actor.properties.dirty_since)
            self.assertEqual(await peer.wait_rpc(refresh), [])
            self.assertAlmostEqual(peer.props['jump']['JP_resume_speed'], expected)
            return self.snapshot(p)['jump']

        await self.damage(peer, p, mob, 606, 60603)
        await self.end(peer, p, 606)
        self.assertTrue(p.combat.in_battle)
        entered = await rate_tick(fighting)
        self.assertEqual(await self.stored(p), initial)
        async with p.lock:
            receipt = await p.combat.commit(self.world, p, realtime=True, battle=False, target=b'')
            self.assertIsNotNone(receipt)
            await combat.finish(self.world, p, receipt)
        self.assertEqual((await self.stored(p))['jump'], entered)
        exited = await rate_tick(normal)
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing'
                and r['rpc_name'] == 'qinggong.tick_locked']
        self.assertEqual([r['commit_ms'] for r in rows], [0, 0])
        self.assertTrue(all(r['push_ms'] > 0 for r in rows))
        await peer.close()
        await self.wait_empty()
        self.assertEqual((await self.stored(p))['jump'], exited)

    async def test_periodic_exit_battle_and_map_checkpoints(self):
        peer, p, mob = await self.encounter(0, 6)
        await self.pause_ticks(p)
        props = p.actor.properties
        await self.damage(peer, p, mob, 606, 60603)
        await self.end(peer, p, 606)
        async with p.lock:
            await p.combat.save_dirty(self.world, p, periodic=True)
            self.assertIsNotNone(props.dirty_since)
            with patch.object(combat, 'time', wraps=time) as clock:
                clock.monotonic.return_value = props.dirty_since + self.config.save_interval
                await p.combat.save_dirty(self.world, p, periodic=True)
            self.assertIsNone(props.dirty_since)
            self.assertEqual(self.snapshot(p)['attr'], (await self.stored(p))['attr'])
            self.assertTrue(p.combat.in_battle)
            await battle_hits.monster_strike(self.world, p, mob, time.time())
            self.assertIsNotNone(props.dirty_since)
            receipt = await p.combat.commit(self.world, p, realtime=True, battle=False, target=b'')
            self.assertIsNotNone(receipt)
            await combat.finish(self.world, p, receipt)
        self.assertEqual(self.snapshot(p)['attr'], (await self.stored(p))['attr'])
        await self.cast(peer, p, 605, mob.entity.wire_id)
        self.assertIsNotNone(props.dirty_since)
        async with p.lock:
            await self.world.visits.change(p, self.world.visits.home)
        self.assertIsNone(props.dirty_since)
        self.assertEqual(self.snapshot(p)['base'][combat.TIMERS], (await self.stored(p))['base'][combat.TIMERS])

    async def test_real_drop_commits_with_pending_mana_and_restarts_once(self):
        peer, p, mob = await self.encounter(0, 6)
        await self.pause_ticks(p)
        before = await self.stored(p)
        # Fast-forward repeated equal rolls up to the finishing blow.
        hit = battle_math.calculate(self.tw, 'player', battle_math.player_attrs(p.actor), mob.body.attrs,
                                    self.tw.get('skill', '606_1'), self.tw.get('skill_dmg', '606_1'),
                                    self.tw.get('hit_points', '606_1_60603'), config=self.config)
        self.assertGreater(hit.amount, 0)
        mob.body.attrs['HP'] = (mob.body.attrs['HP'] - 1) % hit.amount + 1
        mob.body.publish(mob)
        await self.damage(peer, p, mob, 606, 60603)
        self.assertIsNotNone(mob.body.died)
        key = 'kill:' + mob.entity.wire_id.hex()
        count = 'SELECT count(*) FROM sync_results WHERE entity=? AND operation=?'
        # Owner delivery now precedes an ordered, independent checkpoint.
        async with p.lock:
            await kill_rewards.flush_checkpoints(self.world, p)
            self.assertEqual(await self.scalar(count, p.session.char.id, key), 1)
            self.assertEqual(await self.scalar(count + ' AND delivered=1', p.session.char.id, key), 1)
        after = await self.stored(p)
        self.assertLess(after['attr']['MP'], before['attr']['MP'])
        self.assertGreater(after['base']['gold'], before['base'].get('gold', 0))
        records = self.records('protocol')
        self.assertEqual([r['commit_ms'] for r in records if r['event'] == 'combat_timing'
                          and r['rpc_name'] == 'combat_hit'], [0])
        self.assertTrue(any(r['event'] == 'kill_checkpoint' and r['persist_ms'] > 0 for r in records))
        await self.restart()
        _, loaded = await self.resume(0)
        self.assertEqual(self.snapshot(loaded)['base']['gold'], after['base']['gold'])
        self.assertEqual(self.snapshot(loaded)['attr']['MP'], after['attr']['MP'])
        self.assertEqual(await self.scalar(count, loaded.session.char.id, key), 1)

    async def test_fatal_monster_attack_and_revive_survive_cold_restarts(self):
        peer, p = await self.new_peer(0, school=1, level=1)
        mob = await self.world.spawn_monster(2104, 1)
        await self.arrive(peer, p, 2104, mob.body.position)
        await self.approach(peer, p, mob)
        await self.pause_ticks(p)
        async with p.lock:
            await battle_hits.monster_strike(self.world, p, mob, time.time())
        await peer.wait_for(lambda: peer.props['attr']['HP'] == 0)
        state = await self.stored(p)
        self.assertEqual(state['base']['dead_client_info']['killer'], mob.template)
        self.assertEqual(state['attr']['HP'], 0)
        await self.restart()
        peer, p = await self.resume(0)
        self.assertTrue(p.combat.dead)
        await peer.call('revive_nearest_place')
        await peer.wait_for(lambda: not p.combat.dead)
        state = await self.stored(p)
        self.assertGreater(state['attr']['HP'], 0)
        self.assertFalse(state['base']['dead_client_info'])
        await self.restart()
        _, p = await self.resume(0)
        self.assertFalse(p.combat.dead)
        self.assertEqual(self.snapshot(p)['attr']['HP'], state['attr']['HP'])

    async def test_wudang_dummy_normalized_entry_and_authoritative_stat(self):
        row = self.tw.get('dummy_npcs', 8052)
        self.assertEqual(row['instance'], 811)
        position = self.tw.get(f"spaces.s{row['scene']}.npc", row['NPC_no'])['position']
        for index, flags in enumerate((dict(call_from_client=True, not_has_map_change=True), {})):
            peer, p = await self.new_peer(index, school=row['school'], level=89)
            await self.arrive(peer, p, row['scene'], position)
            peer.inbox.clear()
            for invalid in (dict(flags, position=list(position)), dict(flags, call_from_client=2),
                            dict(flags, unknown=True)):
                error = await self.rpc(peer, 'apply_enter_space', row['instance'], b'', invalid,
                                       back='rpc_enter_space_back')
                self.assertEqual(error[1], dungeon.ERR_ENTER_SPACE_OF_INVALID_SPACENO)
                self.assertEqual(p.actor.body.spaceno, row['scene'])
            await peer.call('apply_enter_space', row['instance'], b'', flags)
            await self.acknowledge_transfer([peer], [p])
            self.assertEqual(p.actor.body.spaceno, row['instance'])
            room = self.world.p11_team.dummy.instance_for_player(p)
            mob, = room.monsters.values()
            await self.approach(peer, p, mob)
            self.assertEqual(await self.rpc(peer, 'rpc_dummy_stat_start', 30, 1,
                                            back='rpc_dummy_stat_start'), [0, 30])
            before = mob.body.attrs['HP']
            await self.damage(peer, p, mob, 401, 40101)
            await peer.wait_for(lambda: peer.props['dummy_stat_data']['sum_damage'] > 0)
            self.assertEqual(peer.props['dummy_stat_data']['sum_damage'], before - mob.body.attrs['HP'])

    async def test_acquisition_range_does_not_allow_remote_damage(self):
        # Only current skill_panel slots are legal on the wire. Flash
        # variants absent from the panel are checked in the table tests.
        for index, (school, skill) in enumerate(((4, 405), (5, 511), (2, 211))):
            peer, p, mob = await self.encounter(index, school)
            await self.pause_ticks(p)
            row = self.tw.get('skill', f'{skill}_1')
            x, y, z = mob.body.position
            radius = row['find_distance_horizontal']
            await self.move_to(p, (x + 2 * radius, y, z))
            await self.cast(peer, p, skill, mob.entity.wire_id, error=True)
            reach = row['attack_distance_horizontal']
            offset = row['chase_distance_horizontal'] if row['chase'] else (radius + reach) / 2
            await self.move_to(p, (x + offset, y, z))
            hp = mob.body.attrs['HP']
            await self.cast(peer, p, skill, mob.entity.wire_id)
            if not row['chase']:
                self.assertFalse(p.combat.cast.target)
                self.assertTrue(set(row['skill_begin_buff']).intersection(p.combat.effects))
            else:
                await self.move_to(p, (x + 2 * radius, y, z))
                await self.cue(peer, p, skill, 21101, mob.entity.wire_id)
                await peer.wait_for(lambda: self.server.gaps.counts['combat', 'combat_hit', 'hit_anchor_unavailable'])
            self.assertEqual(mob.body.attrs['HP'], hp)

    async def test_field_wire_late_damage_empty_and_invalid_ack(self):
        peer, p, mob = await self.encounter(0, 3)
        await self.pause_ticks(p)
        target = mob.entity.wire_id
        await self.cast(peer, p, 320, target)
        await peer.call('combat_magic_field', [b'', 320001, 1, b'', b'', b'', b'', b'', target, b'',
                                                b'create_1', 0., list(p.actor.body.position), 320, b''])
        await peer.wait_for(lambda: any(entry[0] == b'MagicFieldEntity' for entry in peer.scene_objects.values()))
        uid, = (entry[1] for entry in peer.scene_objects.values() if entry[0] == b'MagicFieldEntity')
        zone, = p.combat.fields
        group = self.world.p11_team.fields.by_owner[p.actor.entity.wire_id]
        self.assertIs(group[uid].zone, zone)
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[target]], {}]
        self.world.p11_team.clock = lambda: self.now
        self.now = zone.start + zone.timers[0] + .001
        before = mob.body.attrs['HP']
        async with p.lock:
            await battle_fields.tick(self.world, p, self.now)
        after = mob.body.attrs['HP']
        self.assertLess(after, before)
        await self.keyword_call(peer, 'mf_hit', a=b'hit_0', d=data)
        await peer.wait_for(lambda: group[uid].acknowledged == 1)
        self.assertEqual(mob.body.attrs['HP'], after)
        await self.keyword_call(peer, 'mf_hit', a=b'hit_1', d=data)
        await peer.call('mf_hit_none', target, [])
        await peer.wait_for(lambda: sum(r['event'] == 'p12_combat_dungeon_rejected'
                                        for r in self.records('protocol')) == 2)
        mob.body.position = self.tw.get('scene_info', 5)['entrance']
        self.now = zone.start + zone.timers[1] + .001
        await peer.call('mf_hit_none', uid, [])
        await peer.wait_for(lambda: group[uid].acknowledged == 2)
        self.assertEqual(mob.body.attrs['HP'], after)
        self.assertFalse(p.combat.fields)

    async def test_wear_crossing_zero_recalculates_before_next_hit(self):
        peer, p, mob = await self.encounter(0, 1)
        await self.pause_ticks(p)
        baseline = self.snapshot(p)['attr']['P_ATK_MAX']
        wear = self.tw.get('equip_repair', 1)['durability_decrease_num']

        def equip(state):
            key = equipment.grant(state, self.tw, 101101)
            equipment.move(state, self.tw, key, remove=False)
            state[equipment.WORN][key]['durability'] = wear

        await self.edit(p, equip)
        self.assertGreater(self.snapshot(p)['attr']['P_ATK_MAX'], baseline)
        with patch('hjyy.services.equip_repair.random') as rolls, \
                patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            rolls.random.return_value = 0.
            await self.damage(peer, p, mob, 101, 10101)
        self.assertEqual(self.snapshot(p)['attr']['P_ATK_MAX'], baseline)
        item, = equipment.iter_items(self.snapshot(p)[equipment.WORN])
        self.assertEqual(item[1]['durability'], 0)
        await self.restart()
        _, restored = await self.resume(0)
        self.assertEqual(self.snapshot(restored)[equipment.WORN][item[0]]['durability'], 0)

    async def test_transferable_shields_checkpoint_actual_balances(self):
        _, p, mob = await self.encounter(0, 4, 10006)
        await self.pause_ticks(p)
        state = p.combat
        now = time.time()
        effects = state.effects.copy()
        hp = self.tw.get('buffs', '17008_1')
        gp = self.tw.get('buffs', '7865_1')
        for row in (hp, gp):
            self.assertTrue(battle_effects.transferable(row))
            battle_effects.apply(effects, self.tw, row['No'], now, p.actor.body.spaceno)
        async with p.lock:
            await state.commit(self.world, p, realtime=True, effects=effects, now=now)
            await battle_hits.monster_strike(self.world, p, mob, now)
            remaining = state.shields[hp['No']]
            self.assertLess(remaining, hp['hp_shield'])
            gp_remaining = state.gp_shields[gp['No']]
        self.assertNotIn(combat.TIMERS, (await self.stored(p))['base'])
        await self.restart()
        _, p = await self.resume(0)
        self.assertEqual(p.combat.shields[hp['No']], remaining)
        self.assertEqual(p.combat.gp_shields[gp['No']], gp_remaining)
