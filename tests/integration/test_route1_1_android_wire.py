"""Android paid roll and dash positions on real loopback frames (no pullbacks)."""
import asyncio
import json
import math
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.services import combat, mounts, movement, qinggong, runtime
from hjyy.protocol.rpc_index import calculate_rpc_index
from tests.movement_clock import movement_clock
from tests.integration import test_dungeon_coop as coop
from tests.integration import test_engine_e2_combat as live
from tests.integration import test_wave1c_story as story
from tests.integration.lv129_support import Loopback
from tests.unit.test_ew9a_mobility_walls import crossing


def _ledger(name, key):
    fixture = Path(__file__).parents[1] / 'fixtures' / name
    return {int(n): (t, tuple(value) if type(value) is list else value, yaw)
            for n, (t, value, yaw) in json.loads(fixture.read_text())[key].items()}


MAIN = _ledger('route1_android_20261231.json', 'main')


class LoopbackWire(Loopback):
    """Shared non-anti-cheat wire helpers for Batch A integration modules."""

    cast = live.Realtime.cast
    end = live.Realtime.end
    encounter = live.Realtime.encounter
    pause_ticks = live.Realtime.pause_ticks
    checkpoint = story.Story.checkpoint

    def now(self):
        return self._mono_base + self.ms / 1000.

    def clock(self):
        self.ms = 0.
        self._mono_base = time.monotonic() + 30.
        self._wall_base = time.time() + 30.
        clock = SimpleNamespace(monotonic=self.now,
                                time=lambda: self._wall_base + self.ms / 1000.)
        self.enterContext(movement_clock(clock, *(m for m in (combat, movement, runtime, qinggong, mounts) if hasattr(m, "time"))))
        handler = self.routes.by_name['combat_skill_begin'].handler
        self.enterContext(patch.dict(handler.__globals__, time=clock))
        names = ('client_sync', 'on_transform_updated', 'on_teleport_in',
                 'sync_by_id', 'rpc_sync', 'rpc_client_jump_on_syn_info', 'rpc_dummy_stat_start')
        self.enterContext(patch.dict(coop.IDX_MAP, {calculate_rpc_index(n): n for n in names}))

    def at(self, ms):
        self.ms = float(ms)

    def records(self, name):
        path = self.config.runtime / 'logs' / f'{name}.jsonl'
        return ([json.loads(row) for row in path.read_text().splitlines()]
                if path.exists() else [])

    async def barrier(self):
        self._seq = getattr(self, '_seq', 0) + 1
        await self.peer.call('time_sync', self._seq)
        await self.peer.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == self._seq)

    async def pose(self, xyz, yaw=0.):
        await self.peer.raw.send(self.peer.raw.movement(*xyz, yaw=yaw, speed=0))
        await self.barrier()

    async def local(self, pos=None):
        if pos is None:
            await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        else:
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(pos), b=True)
        await self.barrier()

    def clean(self):
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertFalse([r for r in self.records('protocol')
                          if r.get('event') == 'position_correction'])

    def jp(self, role):
        from hjyy.sync.schema import View
        return role.actor.properties.snapshot_root('jump', View.OWNER)['JP']

    async def harbor(self):
        self.peer, self.role = await self.new_peer(0, level=129, school=4)
        await self.peer.call('team_create', 5)
        await self.peer.call('apply_enter_space', 2040, b'', {})
        await self.peer.wait_for(lambda: self.peer.teleports, desc='harbor')
        await self.peer.confirm_arrival()
        await self.stop_loop()
        self.clock()
        return self.mgr.instance_for_player(self.role)

    async def harbor_cast(self, number, serial, start, yaw):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        async with self.role.lock:
            target = inst.flow._station(self.world, inst, serial)
            await self.world.transform_locked(self.role, start, yaw, source='integration')
            await self.world.flush_owner(self.role)
        self.ms = 500
        await self.pose(start, yaw)
        await self.cast(self.peer, self.role, number, target.entity.wire_id)
        return target

    async def hero(self, scene, line, log=MAIN, *, school=4):
        peer, p = self.peer, self.p = await self.new_peer(0, school=school, level=89)
        self.role = p
        await self.arrive(peer, p, scene, log[line][1] if line in log and type(log[line][1]) is tuple else None)
        peer.take('on_teleport_in')
        await peer.call('rpc_run_set_mode', 1)
        await peer.wait_for(lambda: peer.props['move_data']['run_mode'] == 1)
        return peer, p

    async def enter_room(self):
        peer, p = self.peer, self.p
        row = next(r for r in self.tw.rows['dummy_npcs'].values() if r['instance'] == 811)
        npc_point = self.tw.get(f"spaces.s{row['scene']}.npc", row['NPC_no'])
        await self.arrive(peer, p, row['scene'], tuple(npc_point['position']))
        peer.inbox.clear()
        prior_count = len(peer.teleports)
        await peer.call('apply_enter_space', 811, b'', dict(call_from_client=True, not_has_map_change=True))
        await peer.wait_for(lambda: len(peer.teleports) > prior_count, desc='dummy teleport')
        await peer.wait_for(lambda: p.pending and p.retained_transfer, desc='dummy pending')
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: not p.pending, desc='dummy arrived')
        self.assertEqual(p.actor.body.spaceno, 811)
        peer.inbox.clear()
        return self.world.p11_team.dummy.instance_for_player(p)

class Wire(LoopbackWire):
    async def anchor(self, n):
        self.clock()
        self.origin = MAIN[n][0]
        await self.move_to(self.p, MAIN[n][1])
        await self.barrier()
        await self.peer.drain(0.05)
        self.peer.transforms.clear()
        await self.pose(MAIN[n][1], MAIN[n][2] or self.p.actor.body.yaw)

    async def pose_at(self, n):
        _, xyz, yaw = MAIN[n]
        self.at(1000 + (MAIN[n][0] - self.origin) * 1000)
        await self.pose(xyz, self.p.actor.body.yaw if yaw is None else yaw)

    async def test_paid_roll_every_pose_commits_without_rollback(self):
        from hjyy.services import actions
        peer, p = await self.hero(7, 6861)
        await self.pause_ticks(p)
        await self.anchor(6514)
        await self.local()
        self.assertTrue(p.travel.local_moving)
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            jp_before = self.jp(p)
            await self.cast(peer, p, 400)
            await peer.call(actions.ROLL_COST)
            await self.barrier()
            self.assertIsNone(p.travel.unpaid_roll(p, self.now()))
            self.assertLess(self.jp(p), jp_before)
            for n in range(6525, 6531):
                await self.pose_at(n)
            self.assertLess(math.dist(p.actor.body.position, MAIN[6530][1]), .001)
            await self.end(peer, p, 400)
        await self.local(MAIN[6531][1] if 6531 in MAIN else MAIN[6530][1])
        self.assertFalse(p.travel.local_moving)
        self.assertFalse(peer.transforms)
        self.clean()

    async def test_dummy_roll_slide_and_target_dash_positions_commit(self):
        from hjyy.services import actions
        peer, p = await self.hero(17, 7849)
        room = await self.enter_room()
        await self.pause_ticks(p)
        self.clock()
        mob, = room.monsters.values()
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        mx, my, mz = mob.body.position
        start = (mx + 3., my, mz + 3.)
        await self.move_to(p, start)
        await self.barrier()
        await peer.drain(0.05)
        peer.transforms.clear()

        jp_before = self.jp(p)
        await self.cast(peer, p, 400)
        await peer.call(actions.ROLL_COST)
        await self.barrier()
        self.assertIsNone(p.travel.unpaid_roll(p, self.now()))
        self.assertLess(self.jp(p), jp_before)
        for k in (1, 2, 3, 4):
            point = (mx + 3. + k * .5, my, mz + 3.)
            await self.pose(point, p.actor.body.yaw)
            self.assertLess(math.dist(p.actor.body.position, point), .001, k)
        await self.end(peer, p, 400)

        for k in (3, 2, 1, 0):
            point = (mx + 3. - k * .5, my, mz + 3.)
            await self.pose(point, p.actor.body.yaw)
            self.assertLess(math.dist(p.actor.body.position, point), .001, k)
        await self.cast(peer, p, 420, mob.entity.wire_id)
        dash = (mx + 1.5, my, mz + 1.5)
        await self.pose(dash, p.actor.body.yaw)
        self.assertLess(math.dist(p.actor.body.position, dash), .001)
        self.assertFalse(peer.transforms)
        self.clean()
