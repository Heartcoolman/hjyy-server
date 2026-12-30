"""EW5 63.1.1.79, server-only draft. TCP loopback, disposable database.

Times in ms are relative to each recorded skill_begin. Rejected XZ and
stop_local_move arguments were absent. Project those along the checked yaw.
"""
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.gateway import session as gateway_session
from hjyy.services import actions, combat, cutscene_motion, movement, story_navigation
from tests.integration import test_ew5b_airwalls_mobility as previous
from tests.integration.lv129_support import Loopback
from tests.unit.test_ew6d2_mobility_state_machine import forward


# Pure P1687–1844 and P4241–4406. The first time is the original local
# START, followed by successive attacks under the same local movement.
CAMP = (
    ((361.618622,67.438469,397.905762), -1.55743, -10450.146,
     (-10446,-10046,-9442, -8565,-8162,-7518, -6672,-6271,-4552,
      -3702,-3302,-2696, -1735,-1328,-687),
     (2014.409,2015.143,2417.690,3059.059,3985.276,5384.501,5385.335),
     ((5397.149,7.419061,1.5906), (5430.791,7.419061,1.5906),
      (5506.957,7.619035,1.6260), (5625.613,8.218956,1.7550),
      (5748.859,8.618904,1.8410))),
    ((361.022034,67.557022,397.913361), -1.557402, -10052.496,
     (-10049,-9652,-9016, -8330,-7927,-7289, -6606,-6200,-4557,
      -3707,-3305,-2697, -2013,-1610,-1005),
     (2032.415,2032.969,2433.648,3071.396,4034.797,5444.677,5446.356),
     ((5464.393,7.571419,1.6344), (5489.083,7.571419,1.6344),
      (5564.114,7.771391,1.6688), (5691.741,8.371308,1.7986),
      (5723.026,8.371308,1.7986))),
)


class Wire(Loopback):
    pose = previous.Wire.pose
    harbor = previous.Wire.harbor
    barrier = previous.Wire.barrier
    cast = previous.Wire.cast
    records = previous.Wire.records
    pause_ticks = previous.Wire.pause_ticks
    gameplay_time = previous.Wire.gameplay_time

    def clock(self):
        previous.Wire.clock(self)
        base = self.now()
        self.now = lambda: base + self.exact / 1000
        self.at(0)
        clock = SimpleNamespace(monotonic=self.now, time=time.time)
        for mod in (gateway_session, actions, player_avatar, story_navigation):
            self.enterContext(patch.object(mod, 'time', clock))
        for rpc in ('rpc_start_cutscene', 'start_local_move'):
            self.enterContext(patch.dict(self.routes.by_name[rpc].handler.__globals__, time=clock))

    def at(self, ms):
        self.exact, self.ms = ms, int(ms)

    async def test_movie_archived_tail_two_releases_and_normal_pose(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        flow = inst.flow
        origin = (162.926529,-220.284866,412.463226)
        await self.move_to(self.role, origin)
        row = flow.events[22]
        flow._emit_event(row['serial_id'], row)
        await flow.flush(self.world, inst, self.mgr)
        info = dict(cutscene_no=row['anim_id'], cutscene_id=flow.emitted_events[-1][1]['id'])
        await self.keyword_call(self.peer, 'rpc_start_cutscene', **info, skill_id_interrupted=0)
        await self.barrier()
        self.at(26962)
        await self.keyword_call(self.peer, 'rpc_stop_cutscene', **info, skip=0, save=1)
        await self.barrier()
        travel = self.role.travel
        before = travel.updated, travel.remaining, travel.correct_after, self.server.counters['moves']
        actor = cutscene_motion.branches(row['anim_id'], self.role.actor.body.body_type)[0][1]
        x, _, z = actor['position']
        point = (x, origin[1]+.0203, z)
        self.assertAlmostEqual(math.dist(point[::2], origin[::2]), 8.202524, places=5)
        for delay in (19.636, 50.840):
            self.at(26962+delay)
            await self.pose(point)
            self.assertEqual(self.role.actor.body.position, origin)
            self.assertEqual(before, (travel.updated, travel.remaining, travel.correct_after,
                                      self.server.counters['moves']))
        drops = [r for r in self.records('protocol') if r['event'] == 'movie_tail_discarded']
        self.assertEqual([r['repeated'] for r in drops], [False, True])
        self.assertTrue(all(r['match'].endswith('.graph') for r in drops))
        self.at(26962+82.694)
        await self.pose(origin)
        self.assertIsNone(travel.movie_stop)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        await self.keyword_call(self.peer, 'rpc_stop_cutscene', **info, skip=0, save=1)
        await self.pose(point)
        self.assertEqual(self.server.counters['rejected_moves'], 1)

    async def test_return_uses_prelock_receipt_and_live_combat_has_zero_commits(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        origin = (156.164047,-220.264526,407.212036)
        dest = (156.007187,-220.264679,401.64209)
        async with self.role.lock:
            target = inst.flow._station(self.world, inst, 70)
            target.body.position = dest
            await self.world.transform_locked(self.role, origin, -3.1147654, source='integration')
            await self.world.flush_owner(self.role)
        self.at(500)
        await self.pose(origin)
        begin = combat.Combat.begin
        received = self.now()

        async def delayed(state, *args, **kwargs):
            self.at(561.987)
            return await begin(state, *args, **kwargs)

        with patch.object(combat.Combat, 'begin', delayed):
            await self.cast(self.peer, self.role, 420, target.entity.wire_id)
        self.assertEqual(self.role.travel.skill.start, received)
        for ms, xyz in ((718.517, dest), (758.34, (dest[0],-220.265244,dest[2])),
                        (2849.886, origin), (2887.752, origin)):
            self.at(500+ms)
            await self.pose(xyz)
            self.assertLess(math.dist(self.role.actor.body.position, xyz), .001)
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing'
                and r['rpc_name'] == 'combat_skill_begin']
        self.assertEqual([r['commit_ms'] for r in rows], [0])
        self.assertGreater(rows[0]['push_ms'], 0)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_camp_a_and_b_without_early_contact_or_repeated_root(self):
        self.clock()
        self.gameplay_time()
        for index, (origin, yaw, start, prior, times, frames) in enumerate(CAMP):
            self.peer, self.role = await self.new_peer(index, school=6)
            peer, role = self.peer, self.role
            await self.arrive(peer, role, 74)
            await self.pause_ticks(role)
            await self.move_to(role, origin)
            base = self.ms + 12000
            self.at(base+start-82)
            await self.pose(origin, yaw)
            self.at(base+start)
            await self.keyword_call(peer, 'start_local_move', space_id=peer.raw.space_id)

            async def attack(no, when):
                self.at(base+when)
                await self.cast(peer, role, no)
                if no in (603, 607):
                    await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[role.combat.cast.main])
                    await self.barrier()

            async def end(no, when):
                self.at(base+when)
                await peer.call('rpc_combat_skill_end', [no, 0, role.combat.last_tid+1])
                await self.barrier()

            for no, ms in zip((601,602,603)*5, prior, strict=True):
                await attack(no, ms)
            await end(603, -4.178 if not index else -3.608)
            await attack(607, -3.459 if not index else -3.085)
            queue = role.travel.queued
            self.assertIsNotNone(queue)
            deadline = queue.deadline
            await end(607, times[0])
            for no, ms in zip((601,602,603,601), times[1:5], strict=True):
                await attack(no, ms)
                self.assertIs(role.travel.queued, queue)
                self.assertEqual(queue.deadline, deadline)
                self.assertLessEqual(queue.until, deadline)
                self.assertFalse(queue.landed)
            await end(601, times[5])
            self.at(base+times[6])
            point = forward(origin, yaw, frames[0][1], origin[1]+frames[0][2])
            await self.keyword_call(peer, 'stop_local_move', pos=list(point), b=True)
            await self.barrier()
            self.assertIsNotNone(queue.stop)
            self.assertLess(math.dist(role.actor.body.position, origin), .001)
            for ms, dist, rise in frames:
                self.at(base+ms)
                dest = forward(origin, yaw, dist, origin[1]+rise)
                await self.pose(dest, yaw)
                self.assertLess(math.dist(role.actor.body.position, dest), .001)
                self.assertIsNone(role.travel.queued)
            if index:
                for at, value in ((5763.259, 0), (5803.866, 1)):
                    self.at(base+at)
                    await peer.call('jump_change_land_state', value)
                    await self.barrier()
                    self.assertIsNone(role.travel.queued)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_two_jiangnan_mounted_coach_transitions_at_recorded_origins(self):
        # P5404–5414 and P6997–7006 lack the STOP payload. The first map
        # row matches the recorded vertical delta. Use a second active uphill
        # coach to exercise the same routing, not as a claim about its identity.
        from hjyy.services import coach

        self.peer, self.role = await self.new_peer(0, level=129, school=4)
        await self.edit(self.role, lambda s: s['mounts_data']['has_mounts'].update({87:-1}))
        await self.arrive(self.peer, self.role, 5, (809.718628,-209.393555,1255.990234))
        await self.pause_ticks(self.role)
        await self.peer.call('rpc_dress_mount_by_No', 87, 1)
        await self.peer.call('rpc_mount_ride')
        await self.peer.wait_for(lambda: self.peer.props['mount']['is_riding'], desc='coach rider')
        self.clock()
        for no, delay, origin, gap in ((8, 1202.327, (809.718628,-209.393555,1255.990234), 13.223),
                                       (7, 1540.401, (809.567444,-209.393555,1256.018921), .111)):
            await self.move_to(self.role, origin)
            row = self.tw.get('spaces.s5.transportation_npc', no)
            dest, _ = coach.coach_stand_point(row)
            self.at(self.ms+delay)
            await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
            await self.barrier()
            self.at(self.exact+gap)
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(dest), b=True)
            await self.barrier()
            self.assertLess(math.dist(self.role.actor.body.position, dest), .001)
            self.at(self.exact+(36.184 if no == 8 else .099))
            await self.pose(dest)
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(dest), b=True)
            await self.barrier()
            self.assertTrue(self.peer.props['mount']['is_riding'])
            self.assertIsNone(self.role.travel.queued)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
