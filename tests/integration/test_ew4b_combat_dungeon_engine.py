"""TW 63.1.1.79, server-only draft. TCP peers and disposable SQLite only."""
import time

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import battle_effects, lunjian_battle, p11_spar
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as live
from tests.integration import test_wave3b_pvp as pvp
from tests.integration.lv129_support import Loopback


class DuelHealth(Loopback):
    open_duel = pvp.Battles.open_duel
    open_spar = pvp.Battles.open_spar
    swing = pvp.Battles.swing
    packet = live.Realtime.packet
    records = live.Realtime.records
    stored = live.Realtime.stored

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'arena_do_event'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name

    async def exchange(self, a, source, b, target):
        # Both fixtures arrive through their real invitation/matching RPCs.
        # Use TW condition-78 shield and revive immunity for the same attack.
        battle = lunjian_battle.duel_for(self.world, target)
        state = target.combat
        uid = target.session.entity.wire_id
        hp, maximum = battle.vitals(target)
        self.original = self.snapshot(target)['attr']['HP']
        self.assertEqual(self.original, (await self.stored(target))['attr']['HP'])

        async def apply(*numbers):
            async with target.lock:
                now, effects = time.time(), {}
                for no in numbers:
                    battle_effects.apply(effects, self.tw, no, now, target.actor.body.spaceno, battle=True)
                await state.commit(self.world, target, effects=effects, realtime=True, now=now)

        await apply(520131, 11)
        pool = state.shields[520131]
        self.assertEqual(pool, maximum * self.tw.get('buffs', '520131_1')['hp_per_shield'])
        await self.swing(a, source, target)
        self.assertEqual((await self.packet(a, 101, 10101, uid))[4], 0)
        self.assertEqual((battle.vitals(target)[0], state.shields[520131]), (hp, pool))

        await apply(520131)
        await self.swing(a, source, target)
        self.assertEqual((await self.packet(a, 101, 10101, uid))[4], 0)
        self.assertTrue(0 < state.shields[520131] < pool)
        self.assertEqual(battle.vitals(target)[0], hp)

        await apply()
        await self.swing(a, source, target)
        damage = (await self.packet(a, 101, 10101, uid))[4]
        self.assertGreater(damage, 0)
        await b.wait_for(lambda: b.props['attr']['HP'] == hp - damage)
        await a.wait_for(lambda: a.nearby[target.actor.guid]['attr']['HP'] == hp - damage)
        self.assertEqual(self.snapshot(target)['attr']['HP'], self.original)
        rows = [r for r in self.records('protocol')
                if r['event'] == 'combat_timing' and r['rpc_name'] == 'combat_hit']
        self.assertEqual([r['commit_ms'] for r in rows], [0, 0, 0])
        self.assertTrue(all(r['push_ms'] > 0 for r in rows))

        # Record a *wounded* overlay, never the full saved character HP.
        await apply(80001)
        mode = lunjian_battle if lunjian_battle.battle_for(self.world, target) else p11_spar
        async with target.lock, source.lock:
            now = time.time()
            result = mode.apply_damage(self.world, source, target, maximum, now=now)
            self.assertEqual((result['hp'], result['dead']), (1, False))
            self.assertEqual(mode.apply_damage(self.world, source, target, maximum, now=now)['hp'], 1)
            due = now + self.tw.get('buffs', '80001_1')['revive_delay']
            await state.restore_life(self.world, target, due)
            self.assertEqual(battle.vitals(target)[0], hp - damage)
            self.assertFalse(state.recorded_life)
        self.assertEqual((await self.stored(target))['attr']['HP'], self.original)

    async def verify_restart(self):
        await self.restart()
        _, role = await self.resume(1)
        self.assertEqual(self.snapshot(role)['attr']['HP'], self.original)
        self.assertFalse(role.combat.dead or role.combat.recorded_life)
        self.assertIsNone(lunjian_battle.duel_for(self.world, role))

    async def test_lunjian_protected_hits_and_restart(self):
        a, left, b, right, battle = await self.open_duel(129)
        await a.call('arena_battle_end')
        await b.wait_for(lambda: battle.state == lunjian_battle.SETTLED)
        self.assertEqual(battle.winner, right.actor.guid)
        await self.verify_restart()

    async def test_spar_protected_hits_and_restart(self):
        (a, left), (b, right), _ = await self.open_spar()
        await a.call('arena_battle_end')
        await b.wait_for(lambda: not b.props['qiecuo']['is_in_qiecuo'])
        await self.verify_restart()
