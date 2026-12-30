"""Route 1.1 first duel and first PvE hit, TW 63.1.1.79, server-only draft."""
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import battle_hits, combat, tw_export
from tests.integration import test_dungeon_coop as coop
from tests.integration import test_engine_e2_combat as live, test_wave3b_pvp as pvp
from tests.integration.lv129_support import Loopback


class FirstCombat(Loopback):
    cast = live.Realtime.cast
    cue = live.Realtime.cue
    packet = live.Realtime.packet
    records = live.Realtime.records
    pause_ticks = live.Realtime.pause_ticks
    encounter = live.Realtime.encounter

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'rpc_sync'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5

    async def start(self):
        self.config = replace(self.config, draft_kill_rewards=self._testMethodName == 'test_duel')
        server = await super().start()
        tw = server.world.tw
        self.assertTrue({'skill_dmg', 'hit_points', 'battle_params'} <= tw.rows._loaded.keys())
        self.assertTrue({'battle.hit_points', 'battle.timed_only'} <= tw._derived.keys())
        return server

    @contextmanager
    def first_hit(self):
        # Detect even a process-wide cache hit. A new catalog must already
        # own these projections, without a previous test warming them for it.
        loads = []
        fetch = tw_export._cached

        def track(entry):
            if combat._timing.get() is not None:
                loads.append(entry.name)
            return fetch(entry)

        with (patch.object(tw_export, '_cached', track),
              patch.object(battle_hits, '_index_hits', side_effect=AssertionError('cold index')),
              patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write'))):
            yield
        self.assertEqual(loads, [])
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing']
        self.assertEqual([r['rpc_name'] for r in rows], ['combat_skill_begin', 'combat_hit'])
        self.assertTrue(all(r['commit_ms'] == 0 for r in rows))
        print(self._testMethodName, 'first cast/hit compute_ms', [r['compute_ms'] for r in rows],
              'cold tables', loads, 'commit_ms', [r['commit_ms'] for r in rows])

    async def test_pure(self):
        peer, player, mob = await self.encounter(0, 6)
        await self.pause_ticks(player)
        with self.first_hit():
            await live.Realtime.damage(self, peer, player, mob, 601, 60101)

    async def new_peer(self, index, *, level=50, school=None):
        return await super().new_peer(index, level=level, school=school or (4, 3)[index])

    async def test_duel(self):
        await pvp.Battles.open_duel(self, 129)

    async def exchange(self, a, left, b, right):
        await self.approach(a, left, right.actor)
        target = right.actor.entity.wire_id
        before = b.props['attr']['HP']
        with self.first_hit():
            await self.cast(a, left, 401, target)
            await self.cue(a, left, 401, 40101, target)
            await b.wait_for(lambda: b.props['attr']['HP'] < before)
