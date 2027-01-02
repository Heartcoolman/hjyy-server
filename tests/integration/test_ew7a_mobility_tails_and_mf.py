"""EW7A combat magic-field receipt idempotency and mount portal transfer on loopback."""
import math
from unittest.mock import patch

from hjyy.services import battle_fields, world_traps
from tests.integration.test_route1_1_android_wire import LoopbackWire

APPROACH = (1798573530.0548549, (151.56649780273438, -220.26773071289062, 439.2554931640625))
YAW = -2.196338653564453


class Wire(LoopbackWire):
    async def test_mounted_portal_trap_transfers_once_and_new_pose_commits(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.clock()
        trap = inst.flow.traps[51]
        await self.move_to(self.role, APPROACH[1])
        await self.edit(self.role, lambda data: data['mounts_data']['has_mounts'].update({3: -1}))
        await self.peer.call('rpc_dress_mount_by_No', 3, 1)
        await self.peer.call('rpc_mount_ride')
        await self.barrier()
        self.assertTrue(self.peer.props['mount']['is_riding'])
        self.assertAlmostEqual(self.peer.props['move_data']['speed'], 10.8, places=5)
        await self.peer.drain(0.05)
        self.peer.transforms.clear()

        x, y, z = APPROACH[1]
        source = x + 2.16*math.sin(YAW), y, z + 2.16*math.cos(YAW)
        self.assertTrue(world_traps.inside(trap, source))
        await self.pose(source, YAW)
        # World trap transfer places the server body at the trap destination and
        # notifies the owner once (no relocation hold, no repeated pullbacks).
        after_trap = self.role.actor.body.position
        transfers = list(self.peer.transforms)
        self.assertTrue(transfers or after_trap != source)
        # Late echo of pre-trap `source` is silently discarded without pullback;
        # the next non-source pose commits directly.
        await self.pose(source, YAW)
        self.assertLess(math.dist(self.role.actor.body.position, after_trap), .001)
        fresh = (source[0]+2., source[1], source[2]+2.)
        await self.pose(fresh, YAW)
        self.assertLess(math.dist(self.role.actor.body.position, fresh), .001)
        self.assertEqual(self.peer.transforms, transfers)
        self.clean()

    async def test_all_killed_miss_is_a_receipt_never_a_second_strike(self):
        peer, p, mob = await self.encounter(0, 4)
        await self.pause_ticks(p)
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5
        eid = mob.entity.wire_id
        await self.cast(peer, p, 424, eid)
        await peer.call('combat_magic_field', [b'', 424001, 1, b'', b'', b'', b'', b'', eid, b'',
                                              b'create_1', p.actor.body.yaw, list(p.actor.body.position),
                                              424, b''])
        await peer.wait_for(lambda: p.combat.fields)
        zone, = p.combat.fields
        group = self.world.p11_team.fields.by_owner[p.actor.entity.wire_id]
        (uid, link), = group.items()
        self.world.p11_team.clock = lambda: now
        start = 1798573013.269225
        async with p.lock:
            now = zone.start + (1798573013.9107862-start)
            mob.body.attrs['HP'] = 1
            await battle_fields.tick(self.world, p, now)
        self.assertEqual(mob.body.died, now)
        self.assertEqual(zone.receipts[1], (424001, frozenset([eid])))
        self.assertIn(eid, zone.miss_candidates[1])
        self.peer, self.ms = peer, 1
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            now = zone.start + (1798573013.992469-start)
            for invalid in ([], [uid], [eid, uid], [p.actor.entity.wire_id]):
                await peer.call('mf_hit_none', uid, invalid)
            await self.barrier()
            self.assertEqual(link.acknowledged, 0)
            await peer.call('mf_hit_none', uid, [eid])
            await peer.wait_for(lambda: link.acknowledged == 1)
            self.assertFalse(zone.receipts)
            self.assertFalse(zone.miss_candidates)
            await peer.call('mf_hit_none', uid, [eid])
            hit = [uid, 424001, list(zone.center), zone.yaw, [[eid]], {}]
            await self.keyword_call(peer, 'mf_hit', a=b'hit_0', d=hit)
            self.ms += 1
            await self.barrier()
            self.assertEqual((zone.index, link.acknowledged), (1, 1))
            now = zone.start + (1798573015.478692-start)
            async with p.lock:
                await battle_fields.tick(self.world, p, now)
            self.assertEqual(zone.receipts[2], (424002, frozenset()))
            await peer.call('mf_hit_none', uid, [uid])
            self.ms += 1
            await self.barrier()
            self.assertEqual(link.acknowledged, 1)
            await peer.call('mf_hit_none', uid, [p.actor.entity.wire_id])
            await peer.wait_for(lambda: link.acknowledged == 2)
        logs = self.records('protocol')
        self.assertEqual(sum(r['event'] == 'monster_killed' for r in logs), 1)
        self.assertEqual(mob.body.attrs['HP'], 0)
        timings = [r['commit_ms'] for r in logs if r['event'] == 'combat_timing'
                   and r['rpc_name'] in ('mf_hit', 'mf_hit_none')]
        self.assertEqual(timings, [0]*9)
