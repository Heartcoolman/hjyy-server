"""TW 63.1.1.79. Loopback combatants, real PvP overlays and an isolated database."""
import asyncio
import time
from unittest.mock import Mock, patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import airwalls, battle_fields, combat, lunjian_battle
from hjyy.services import p12_combat_dungeon_gaps as service
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as live
from tests.integration import test_wave3b_pvp as matches
from tests.integration.lv129_support import Loopback


class Duel(Loopback):
    pause_ticks = live.Realtime.pause_ticks
    open_duel = matches.Battles.open_duel
    records = live.Realtime.records

    async def new_peer(self, index, *, level):
        return await super().new_peer(index, level=level, school=(1, 3)[index])

    def cast(self, p, no, target, now):
        p.combat.last_tid += 1
        p.combat.cast = combat.Cast(self.tw.get('skill', f'{no}_1'), self.tw.get('skill_dmg', f'{no}_1'),
                                    no, p.combat.last_tid, p.view.epoch, target.actor.entity.wire_id,
                                    now + self.tw.get('magic_fields', '323001_1')['lifetime'],
                                    yaw=p.actor.body.yaw)
        return p.combat.cast

    async def exchange(self, peer, low, other, high):
        self.assertLess(low.actor.guid, high.actor.guid)
        await self.approach(peer, low, high.actor)
        for p in (low, high):
            await self.pause_ticks(p)
        battle = lunjian_battle.battle_for(self.world, low)
        hit = self.routes.by_name['combat_hit'].handler
        row = self.tw.get('magic_fields', '323001_1')
        low_id, high_id = low.actor.entity.wire_id, high.actor.entity.wire_id
        registry = self.world.p11_team.fields
        with (patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('write')),
              patch.object(self.server.db, 'delivered', side_effect=AssertionError('receipt')),
              patch('hjyy.services.formula.random.random', return_value=.5)):
            for i in range(64):
                for side in battle.sides.values():
                    side.hp = side.hp_max
                now = time.time()
                basic = self.cast(low, 101, high, now)
                cast = self.cast(high, 323, low, now)
                cast.points.add(row['id'])
                zone = battle_fields.Field(cast, row, low.actor.body.position, now,
                                           battle_fields._build_timers(row), duel=battle)
                high.combat.fields[:] = [zone]
                uid = registry.bind(high, zone).entity.wire_id
                args = [basic.tid + 1, [101, 10101, list(low.actor.body.position), basic.yaw,
                                         [[high_id]], high_id], {}]
                payload = [uid, row['no'], list(zone.center), zone.yaw, [[low_id]], {}]
                # Hand off a free lock with a queued waiter. Lock.locked() is
                # false here even though acquire() must yield to the attack.
                async with low.lock:
                    attack = asyncio.create_task(hit(low.session, 'combat_hit', args))
                    await asyncio.sleep(0)
                    self.assertFalse(attack.done())
                    if i % 2:
                        async with high.lock:
                            await battle_fields.tick(self.world, high, now, cross_player=False)
                            self.assertTrue(zone.pending)
                try:
                    if i % 2:
                        await high.combat.tick_unlocked(high)
                    self.assertTrue(await service.request(high.session, 'mf_hit', (b'hit_0', payload)))
                    await attack
                finally:
                    if not attack.done():
                        attack.cancel()
                        await asyncio.gather(attack, return_exceptions=True)
                self.assertIn(10101, basic.points)
                self.assertEqual(zone.last_targets, {low_id})
                self.assertFalse(zone.pending)
                for side in battle.sides.values():
                    self.assertTrue(0 < side.hp < side.hp_max)

    async def test_opposing_attack_and_field_with_queued_waiter(self):
        for name in ('sync_by_id', 'arena_do_event'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        ledger = Mock()
        async with asyncio.timeout(30):
            with patch.object(airwalls, 'ledger', return_value=ledger, create=True):
                peer, player, other, _, battle = await self.open_duel(129)
                ledger.remove.assert_called_once_with((battle.arena, player.space_id),
                                                      lunjian_battle._barriers(self.tw, battle.arena))
                await peer.call('arena_battle_end')
                await other.wait_for(lambda: battle.state == lunjian_battle.SETTLED)
        timings = [r for r in self.records('protocol') if r['event'] == 'combat_timing'
                   and r['rpc_name'] in ('combat_hit', 'mf_hit')]
        self.assertEqual([r['commit_ms'] for r in timings], [0] * 128)
