"""TW 63.1.1.79, server-only draft. Loopback, isolated characters and SQLite."""
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import battle_fields, lunjian_battle
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as live
from tests.integration import test_wave3b_pvp as matches
from tests.integration.lv129_support import Loopback


class ArenaFields(Loopback):
    cast = live.Realtime.cast
    pause_ticks = live.Realtime.pause_ticks
    records = live.Realtime.records
    open_duel = matches.Battles.open_duel

    async def new_peer(self, index, *, level):
        return await super().new_peer(index, level=level, school=3 if index == 0 else 4)

    async def exchange(self, peer, player, other, target):
        await self.approach(peer, player, target.actor)
        await self.pause_ticks(player)
        battle = lunjian_battle.battle_for(self.world, player)
        eid = target.actor.entity.wire_id
        scene = player.actor.body.spaceno
        self.assertEqual(scene, battle.arena)
        hp = battle.vitals(target)[0]
        original = self.snapshot(target)['attr']['HP']
        await self.cast(peer, player, 323, eid)
        group = self.world.p11_team.fields.by_owner[player.actor.entity.wire_id]
        for seq, number in enumerate((323001, 323003, 323007), 1):
            body = player.actor.body
            await peer.call('combat_magic_field', [b'', number, 1, b'', b'', b'', b'', b'', eid, b'',
                                                  b'create_%d' % seq, body.yaw, list(body.position), 323, b''])
        await peer.wait_for(lambda: len(group) == 3, desc='three owned fields')
        now = max(link.zone.start for link in group.values())
        self.world.p11_team.clock = lambda: now
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            async with player.lock:
                await battle_fields.tick(self.world, player, now)
            await player.combat.tick_unlocked(player)
            after = battle.vitals(target)[0]
            self.assertLess(after, hp)
            await other.wait_for(lambda: other.props['attr']['HP'] == after)
            self.assertEqual(self.snapshot(target)['attr']['HP'], original)
            for uid, link in group.items():
                field = link.zone
                victim = eid if field.row['damage_calc_type'] == 2 else player.actor.entity.wire_id
                data = [uid, field.row['no'], list(field.center), field.yaw, [[victim]], {}]
                await self.keyword_call(peer, 'mf_hit', a=b'hit_0', d=data)
                await peer.wait_for(lambda: link.acknowledged == 1)
                self.assertFalse(field.receipts)
            self.assertEqual(battle.vitals(target)[0], after)
            self.assertIn(3046, player.combat.effects)
            self.assertIn(540231, player.combat.effects)
            # Now let an on-time report lead the watcher, then replay it.
            uid, link = next((key, item) for key, item in group.items()
                             if item.zone.row['damage_calc_type'] == 2)
            zone = link.zone
            now = zone.start + zone.timers[1]
            data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[eid]], {}]
            await self.keyword_call(peer, 'mf_hit', a=b'hit_1', d=data)
            await peer.wait_for(lambda: link.acknowledged == 2)
            second = battle.vitals(target)[0]
            self.assertLess(second, after)
            await other.wait_for(lambda: other.props['attr']['HP'] == second)
            await self.keyword_call(peer, 'mf_hit', a=b'hit_1', d=data)
            await peer.wait_for(lambda: any(r['event'] == 'p12_combat_dungeon_rejected'
                                            for r in self.records('protocol')))
            self.assertEqual(battle.vitals(target)[0], second)
        log = self.records('protocol')
        self.assertEqual([r['reason'] for r in log if r['event'] == 'p12_combat_dungeon_rejected'],
                         ['replayed_hit_sequence'])
        rows = [r for r in log if r['event'] == 'combat_timing' and r['rpc_name'] == 'mf_hit']
        self.assertEqual([r['commit_ms'] for r in rows], [0] * 5)
        self.assertGreater(rows[3]['push_ms'], 0)

    async def test_lunjian_damage_and_owner_buffs_share_one_cast(self):
        for name in ('sync_by_id', 'arena_do_event'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        peer, source, other, target, battle = await self.open_duel(129)
        await peer.call('arena_battle_end')
        await other.wait_for(lambda: battle.state == lunjian_battle.SETTLED)


class LinkedAttack(Loopback):
    """Exercise the post-authorization stage with real room and duel owners."""
    records = live.Realtime.records
    pause_ticks = live.Realtime.pause_ticks
    open_spar = matches.Battles.open_spar
    open_duel = matches.Battles.open_duel

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'arena_do_event'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name

    def charged(self, player, target, level, now):
        from hjyy.services import battle_effects, combat
        row = self.tw.get('skill', '901503_1')
        passive = self.tw.get('passive_skills', f'90103_{level}')
        charge, _ = passive['buff_id']
        effects = {}
        battle_effects.apply(effects, self.tw, charge, now, player.actor.body.spaceno,
                             level=passive['buff_level'], battle=True)
        special, skills = battle_effects.linked_attack(
            self.tw, player.actor, row, effects, self.snapshot(player)['skills'], now)
        self.assertEqual(special.panel['skill_slot'], 'attack')
        tier = skills[row['id']]['_level']
        growth = self.tw.get('skill_dmg', f"{row['id']}_{tier}")
        cast = combat.Cast(row, growth, row['id'], player.combat.last_tid + 1,
                           player.view.epoch, target.actor.entity.wire_id, now + row['common_cd'])
        return cast, self.tw.get('hit_points', '901503_1_90150301')

    async def exchange(self, peer, player, other, target):
        import time
        from hjyy.services import battle_hits, combat
        battle = lunjian_battle.duel_for(self.world, player)
        await self.approach(peer, player, target.actor)
        hp = battle.vitals(target)[0]
        now = time.time()
        cast, point = self.charged(player, target, 11, now)
        async with player.lock, target.lock:
            with (combat.observe(player.session, 'combat_hit', time.perf_counter()),
                  patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write'))):
                self.assertIsNone(await battle_hits.duel_hit(self.world, player, [target.actor], cast, point, now))
        loss = hp - battle.vitals(target)[0]
        self.assertGreater(loss, 0)
        shield = self.tw.get('buffs', '9010302_11')
        self.assertEqual(player.combat.shields[shield['No']], loss * shield['shield_type_param5'])
        self.assertEqual([r['commit_ms'] for r in self.records('protocol')
                          if r['event'] == 'combat_timing' and r['rpc_name'] == 'combat_hit'], [0])

    async def test_duel_damage_mints_one_shield(self):
        peer, _, other, _, battle = await self.open_duel(129)
        await peer.call('arena_battle_end')
        await other.wait_for(lambda: battle.state == lunjian_battle.SETTLED)

    async def test_spar_damage_uses_actual_hp_loss(self):
        (peer, _), (other, _), _ = await self.open_spar()
        await peer.call('arena_battle_end')
        await other.wait_for(lambda: not other.props['qiecuo']['is_in_qiecuo'])

    async def test_battlefield_uses_normalized_tier_inside_room_only(self):
        from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair
        room = await self.arena_entry(fair.SINGLE)
        await self.pvp_tick(room.starts - self.now)
        player, target = self.players
        member, victim = self.members
        for role in self.players:
            await self.pause_ticks(role)
        await self.approach(self.peers[0], player, target.actor)
        before = victim.hp
        cast, point = self.charged(player, target, 11, self.now)
        async with player.lock, target.lock:
            with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
                self.assertIsNone(pvp.resolve_hit(self.world, player, [target.actor], cast, point, self.now))
        self.assertGreater(before, victim.hp)
        row = self.tw.get('buffs', '9010302_1')
        self.assertEqual(member.suit_shields[row['No']], (before - victim.hp) * row['shield_type_param5'])
        self.assertNotIn(row['No'], player.combat.shields)
