"""EW6.1 Android copy, TW 63.1.1.79 server-only draft. Disposable loopback only."""
import math
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.services import battle_fields, world_traps, xianyu_roof
from tests.integration import test_ew6d2_mobility_state_machine as prior
from tests.integration import test_engine_e2_combat as live
from tests.integration import test_wave1c_story as story
from tests.integration.lv129_support import Loopback
from tests.unit.test_ew7a_mobility_tails_and_mf import DECK, GUIDE, ROOF


APPROACH = (1798573530.0548549, (151.56649780273438, -220.26773071289062, 439.2554931640625))
TRANSFORM = 1798573530.256278
YAW = -2.196338653564453
OLD_ROUTE = (
    (7276, 1798573530.659179, (146.31341552734375, -220.30702209472656, 435.4610900878906)),
    (7279, 1798573530.860123, (144.5624237060547, -220.30702209472656, 434.1963195800781)),
    (7280, 1798573531.0985, (142.461181640625, -220.30702209472656, 432.6785583496094)),
    (7283, 1798573531.2990248, (140.7101593017578, -220.30702209472656, 431.4137268066406)),
    (7284, 1798573531.538184, (138.60890197753906, -220.30702209472656, 429.8960266113281)),
    (7290, 1798573531.739671, (136.99684143066406, -220.30702209472656, 428.7316589355469)),
    (7291, 1798573531.939127, (136.92718505859375, -220.30702209472656, 428.6813659667969)),
)
ARRIVAL = (1798573532.142506, (150.7303009033203, -220.2977752685547, 430.8450927734375))


class Wire(Loopback):
    clock = prior.Wire.clock
    at = prior.Wire.at
    pose = prior.Wire.pose
    barrier = prior.Wire.barrier
    harbor = prior.Wire.harbor
    records = prior.Wire.records
    pause_ticks = prior.Wire.pause_ticks
    gameplay_time = prior.Wire.gameplay_time
    encounter = live.Realtime.encounter
    cast = live.Realtime.cast

    async def portal(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        trap = inst.flow.traps[51]
        await self.move_to(self.role, APPROACH[1])
        await self.edit(self.role, lambda data: data['mounts_data']['has_mounts'].update({3: -1}))
        await self.peer.call('rpc_dress_mount_by_No', 3, 1)
        await self.peer.call('rpc_mount_ride')
        await self.barrier()
        self.assertTrue(self.peer.props['mount']['is_riding'])
        self.assertAlmostEqual(self.peer.props['move_data']['speed'], 10.8, places=5)
        self.at(1000)
        await self.pose(APPROACH[1], -2.1963396072387695)
        # P7275 records the already transformed body. Reconstruct the hidden
        # trigger pose from P7272's heading, five 40 ms ticks at 10.8 m/s.
        x, y, z = APPROACH[1]
        source = x + 2.16*math.sin(YAW), y, z + 2.16*math.cos(YAW)
        self.assertTrue(world_traps.inside(trap, source))
        self.at(1000 + 1000*(TRANSFORM-APPROACH[0]))
        await self.pose(source, YAW)
        anchor = trap['chuansong_zuobiao']
        pending = self.role.travel.relocation
        self.assertEqual(pending.anchor, anchor)
        self.assertLess(math.dist(pending.source, source), .0001)
        self.assertIsNotNone(pending.approach)
        return anchor

    async def test_seven_in_flight_reports_no_reject_or_correction(self):
        anchor = await self.portal()
        travel = self.role.travel
        before = travel.updated, travel.remaining, self.server.counters['moves']
        for line, stamp, point in OLD_ROUTE:
            self.at(1000 + 1000*(stamp-APPROACH[0]))
            await self.pose(point, YAW)
            self.assertEqual(self.role.actor.body.position, anchor, line)
            self.assertEqual(before, (travel.updated, travel.remaining, self.server.counters['moves']))
        self.at(1000 + 1000*(ARRIVAL[0]-APPROACH[0]))
        await self.pose(ARRIVAL[1], YAW)
        self.assertIsNone(travel.relocation)
        self.assertEqual(self.role.actor.body.position, ARRIVAL[1])
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        await self.pose(OLD_ROUTE[-1][2], YAW)
        self.assertEqual(self.server.counters['rejected_moves'], 1)

    async def test_unrelated_and_too_fast_then_one_timeout(self):
        anchor = await self.portal()
        before = self.role.travel.updated, self.role.travel.remaining
        self.at(1300)
        for point in (OLD_ROUTE[-1][2], self.tw.get('spaces.s2040.monster', 8)['position']):
            await self.pose(point, YAW)
        self.assertEqual(self.server.counters['rejected_moves'], 2)
        self.assertEqual(self.role.actor.body.position, anchor)
        for stamp in (6300, 7600, 13000):
            self.at(stamp)
            async with self.role.lock:
                await self.role.air.tick(self.role, self.now())
            await self.pose(OLD_ROUTE[-1][2], YAW)
        self.assertEqual(self.server.counters['rejected_moves'], 2)
        events = [r for r in self.records('protocol') if r['event'] == 'position_correction']
        self.assertEqual([r['reason'] for r in events], ['distance_limit', 'relocation_timeout'])
        self.assertEqual(before, (self.role.travel.updated, self.role.travel.remaining))

    async def test_all_killed_miss_is_a_receipt_never_a_second_strike(self):
        # P4605, 4607, 4612, 4616 are in Wudang, before entering 2040.
        # Replay the timing with a visible disposable target. Candidate
        # lists are reconstructed, the protocol log contains no wire IDs.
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


class Ship(Loopback):
    checkpoint = story.Story.checkpoint
    clock = Wire.clock
    at = Wire.at
    pose = Wire.pose
    barrier = Wire.barrier
    records = Wire.records
    pause_ticks = Wire.pause_ticks
    gameplay_time = Wire.gameplay_time
    cast = Wire.cast

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    def stamp(self, when):
        self.at(1000 + (when-self.origin)*1000)

    async def launch(self, number, start, section, first, last, launch, event, dest):
        self.peer, self.role = await self.checkpoint(6, number, 1)
        await self.pause_ticks(self.role)
        self.clock()
        self.gameplay_time()
        # P3491 and P3492 are only 188 microseconds apart.
        self.enterContext(patch.object(xianyu_roof, 'time', SimpleNamespace(monotonic=self.now)))
        self.origin = start[1]
        await self.move_to(self.role, start[2])
        self.stamp(start[1])
        await self.pose(start[2])
        await self.peer.call('guide_start', section)
        for step in range(first, last):
            await self.peer.call('guide_process_step', section, step, 1)
            await self.peer.call('guide_process_step', section, step, 0)
        await self.peer.call('guide_process_step', section, last, 1)
        if self.tw.get('guider_task', last).get('end_mark'):
            await self.peer.call('guide_finish', section)
            await self.peer.call('guide_process_step', section, last, 0)
        self.stamp(launch)
        await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        await self.barrier()
        self.stamp(event)
        data = dict(graph=self.tw.get('model', 1008)['navigation_fly_graph'], flag=0,
                    anim_name='qfly', dest=list(dest))
        await self.keyword_call(self.peer, 'call_other_clients', rpc_name='client_sync',
                                args=[], kwargs=dict(event=20, data=[data]))
        await self.peer.call('jump_change_land_state', 0)
        await self.barrier()
        self.assertIsNotNone(self.role.air.scripted, self.server.gaps.counts)
        self.assertTrue(self.role.air.scripted.announced, self.records('protocol')[-6:])

    async def test_guide_11_uses_zero_observer_flag_and_arrives_on_roof(self):
        await self.launch(50605, ROOF[0], 11, 13, 14, GUIDE[2841], GUIDE[2842], ROOF[-1][2])
        for line, when, point in ROOF[1:]:
            if line in (2854, 2869):
                step = 15 if line == 2854 else 16
                await self.peer.call('guide_process_step', 11, step-1, 0)
                await self.peer.call('guide_process_step', 11, step, 1)
                if step == 16:
                    await self.peer.call('guide_finish', 11)
                    await self.peer.call('guide_process_step', 11, step, 0)
            self.stamp(when)
            await self.pose(point)
            self.assertEqual(self.role.actor.body.position, point, line)
        self.stamp(GUIDE[2885])
        await self.keyword_call(self.peer, 'stop_local_move', pos=list(ROOF[-1][2]), b=1)
        await self.peer.call('jump_change_land_state', 1)
        await self.barrier()
        self.assertFalse(self.role.air.scripted)
        self.assertTrue(self.role.air.on_land)
        self.assertFalse([r for r in self.records('protocol') if r['event'] in
                          ('observer_sync_rejected', 'rejected_move', 'position_correction')])

    async def test_deck_skill_stop_does_not_publish_animation_height(self):
        dest = self.tw.get('guider_task', 200)['special_list'][:3]
        await self.launch(15248, DECK[0], 91, 199, 200, GUIDE[3491], GUIDE[3492], dest)
        for line, when, point in DECK[1:6]:
            self.stamp(when)
            await self.pose(point, 1.5566941499710083)
            self.assertEqual(self.role.actor.body.position, point, line)
        jump = self.role.air.scripted
        await self.peer.call('guide_start', 133)
        await self.peer.call('guide_process_step', 133, 317, 1)
        await self.peer.call('guide_finish', 133)
        await self.peer.call('guide_process_step', 133, 317, 0)
        # The stop point is unlogged. Use a later key from the paused clip.
        stop = next(p for t, p in jump.motion.keys if t >= jump.motion.phase + .08)
        self.stamp(GUIDE[3510])
        await self.keyword_call(self.peer, 'stop_local_move', pos=list(stop), b=1)
        await self.barrier()
        self.stamp(GUIDE[3511])
        await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        await self.barrier()
        self.stamp(GUIDE[3512])
        await self.cast(self.peer, self.role, 6201)
        # P3519–26. The requested next skill and invalid sequence are
        # logged, the target is not. Exercise the targetless branch.
        self.stamp(1798575118.195093)
        await self.cast(self.peer, self.role, 6202, error=True)
        self.stamp(1798575118.23244)
        await self.peer.call('rpc_combat_skill_end', [6201, 0, self.role.combat.last_tid+2])
        await self.keyword_call(self.peer, 'combat_skill_start_cd', skill_id=[6201])
        await self.barrier()
        _, when, point = DECK[6]
        self.stamp(GUIDE[3528])
        await self.keyword_call(self.peer, 'stop_local_move', pos=list(point), b=1)
        await self.barrier()
        self.stamp(when)
        await self.pose(point)
        self.assertEqual(self.role.actor.body.position, DECK[5][2])
        for line, when, point in DECK[7:]:
            self.stamp(when)
            if line == 3549:
                await self.peer.call('jump_change_land_state', 1)
            await self.pose(point)
            self.assertEqual(self.role.actor.body.position, point, line)
        self.assertTrue(self.role.air.on_land)
        log = self.records('protocol')
        self.assertEqual(sum(r['event'] == 'air_skill_tail_discarded' for r in log), 1)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertEqual([r['reason'] for r in log if r['event'] == 'combat_cue_rejected'],
                         ['cast_target_party', 'unmatched_skill_end'])
        self.assertEqual([r['commit_ms'] for r in log if r['event'] == 'combat_timing'
                          and r['rpc_name'] == 'combat_skill_begin'], [0., 0.])
