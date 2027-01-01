"""EW7 63.1.1.79. Disposable loopback replay, server-only draft."""
from dataclasses import replace
import math
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.services import battle_range, ground_motion, movement, world_traps, xianyu_roof
from tests.integration import test_ew7a_mobility_tails_and_mf as prior
from tests.integration.lv129_support import Loopback
from tests.unit.test_ew8b_portal51_deck_nav48 import CAMP, COACH, DECK, GUIDE, PORTAL


class Replay(Loopback):
    clock = prior.Wire.clock
    at = prior.Wire.at
    pose = prior.Wire.pose
    harbor = prior.Wire.harbor
    barrier = prior.Wire.barrier
    records = prior.Wire.records
    pause_ticks = prior.Wire.pause_ticks
    gameplay_time = prior.Wire.gameplay_time
    cast = prior.Wire.cast
    checkpoint = prior.Ship.checkpoint

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    def stamp(self, n):
        self.at(1000 + 1000 * (self.trace[n][0]-self.base))

    def clean(self, *, combat=False):
        records = self.records('protocol')
        errors = [r for r in records if r['event'] in
                  ('rejected_move', 'position_correction', 'observer_sync_rejected')]
        self.assertFalse(errors, errors[:1])
        commits = [r['commit_ms'] for r in records if r['event'] == 'combat_timing']
        if combat:
            self.assertTrue(commits)
        self.assertEqual(commits, [0.]*len(commits))

    async def test_portal_all_21_rows_after_turn(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        self.trace, self.base = PORTAL, PORTAL[12775][0]
        origin = PORTAL[12775][1][1]
        await self.move_to(self.role, origin)
        await self.edit(self.role, lambda data: data['mounts_data']['has_mounts'].update({3: -1}))
        await self.peer.call('rpc_dress_mount_by_No', 3, 1)
        await self.peer.call('rpc_mount_ride')
        await self.barrier()
        self.stamp(12775)
        await self.pose(origin, -1.862669587135315)
        # P12778 logs the transformed body. Infer the hidden trigger from
        # P12779, twelve 40ms ticks back on the P12777 exit heading.
        yaw = -2.153106689453125
        step = self.peer.props['move_data']['speed'] * 12 * movement.POSE_INTERVAL
        x, _, z = PORTAL[12779][1][1]
        source = x-step*math.sin(yaw), origin[1], z-step*math.cos(yaw)
        self.assertTrue(world_traps.inside(inst.flow.traps[51], source))
        travel = self.role.travel
        refused = corrections = 0
        for line in range(12777, 12798):
            self.stamp(line)
            _, (event, arg) = PORTAL[line]
            if event == 'local_relocation':
                await self.pose(source, yaw)
                anchor = travel.relocation.anchor
                self.assertEqual(arg, anchor)
                saved = travel.updated, travel.remaining, self.server.counters['moves']
            elif event == 'rejected_move':
                refused += 1
                await self.pose(arg, yaw)
                self.assertEqual(self.role.actor.body.position, anchor, line)
                self.assertEqual(saved, (travel.updated, travel.remaining, self.server.counters['moves']))
            elif event == 'position_correction':
                corrections += 1
            elif event == 'checked_position' and line != 12778:
                await self.pose(arg, yaw)
                self.assertEqual(self.role.actor.body.position, arg)
            elif event == 'receive':
                self.assertEqual(arg, 'rpc_check_change_move_speed')
        self.assertEqual((refused, corrections), (7, 4))
        self.assertIsNone(travel.relocation)
        self.clean()
        await self.pose(PORTAL[12792][1][1], yaw)
        self.assertEqual(self.server.counters['rejected_moves'], 1)

    async def prepare(self, school, number, trace, first, scene=74, yaw=0.):
        peer, role = self.peer, self.role = await self.checkpoint(school, number, 1)
        if role.actor.body.spaceno != scene:
            await self.arrive(peer, role, scene)
        await self.pause_ticks(role)
        self.clock()
        self.gameplay_time()
        self.enterContext(patch.object(xianyu_roof, 'time', SimpleNamespace(monotonic=self.now)))
        self.trace, self.base = trace, trace[first][0]
        self.stamp(first)
        await self.move_to(role, trace[first][1])
        await self.pose(trace[first][1], yaw)

    async def local(self, n, point=None):
        self.stamp(n)
        if point is None:
            await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        else:
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(point), b=1)
        await self.barrier()

    async def jump(self, n, dest, *, takeoff=True):
        self.stamp(n)
        model = movement._model(self.tw, self.role.actor.body)
        data = dict(graph=self.tw.get('model', model)['navigation_fly_graph'], flag=0,
                    anim_name='qfly', dest=list(dest))
        await self.keyword_call(self.peer, 'call_other_clients', rpc_name='client_sync',
                                args=[], kwargs=dict(event=20, data=[data]))
        if takeoff:
            await self.peer.call('jump_change_land_state', 0)
        await self.barrier()
        flight = self.role.roof or self.role.air.scripted
        self.assertIsNotNone(flight)
        self.assertTrue(flight.announced)
        return flight

    async def test_guide_jump_reenters_the_same_edge_only(self):
        await self.prepare(3, 50606, GUIDE, 5290, yaw=2.613929510116577)
        goal = self.tw.get('tasks', 50606)['target_position']
        await self.local(5291)
        flight = await self.jump(5293, goal)
        self.stamp(5296)
        # Private XYZ is absent. The observed takeoff must precede guide_start.
        await self.pose(GUIDE[5290][1])
        self.assertIsNotNone(flight.anchor)
        start = flight.started
        await self.peer.call('guide_start', 12)
        active = 17
        count = 0
        for n, (_, value) in GUIDE.items():
            if n < 5300:
                continue
            self.stamp(n)
            if value == 'guide_process_step':
                begin = n in (5300, 5309, 5332, 5359, 5388, 5415, 5434)
                await self.peer.call(value, 12, active, int(begin))
                active += int(not begin)
                await self.barrier()
            elif n == 5443:
                await self.peer.call('guide_finish', 12)
            elif n == 5337:
                await self.local(n)
            elif n == 5339:
                self.assertIs(flight, await self.jump(n, goal, takeoff=False))
                self.assertEqual(flight.started, start)
            elif n == 5486:
                await self.local(n, GUIDE[5485][1])
                self.assertEqual(self.role.actor.body.position, goal)
                self.assertIsNone(self.role.roof)
            elif isinstance(value, tuple):
                await self.pose(value, -2.6525354385375977)
                count += 1
                if n < 5486:
                    self.assertEqual(flight.last, value, n)
                    self.assertEqual(self.role.actor.body.position, GUIDE[5290][1])
        self.assertEqual(count, 62)
        self.assertEqual(self.role.actor.body.position, GUIDE[5491][1])
        self.clean()

    async def test_coach_uses_the_actual_parallel_universe_and_only_its_own_nodes(self):
        await self.prepare(3, 2340, COACH, 12399, 19286, -1.4595595598220825)
        self.stamp(12400)
        await self.pose(COACH[12400][1])
        await self.local(12401)
        self.assertIsNotNone(self.role.air.scripted)
        point = COACH[12403][1]
        await self.local(12402, point)
        self.assertLess(math.dist(self.role.actor.body.position, point), .0001)
        self.stamp(12403)
        await self.pose(point)
        await self.local(12406, point)
        self.assertEqual(self.role.actor.body.position, point)
        self.clean()
        # P14041 is NOT next to the source coach. Same reported target.
        await self.move_to(self.role, COACH[14041][1])
        self.stamp(14041)
        await self.pose(COACH[14041][1])
        await self.local(14044)
        await self.local(14045, point)
        self.stamp(14046)
        await self.pose(point)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertEqual(self.role.actor.body.position, COACH[14041][1])

    async def lesson(self, section, first, last):
        await self.peer.call('guide_start', section)
        for step in range(first, last+1):
            await self.peer.call('guide_process_step', section, step, 1)
            if step == last:
                await self.peer.call('guide_finish', section)
            await self.peer.call('guide_process_step', section, step, 0)
        await self.barrier()

    async def frames(self, first, last):
        for n, (_, value) in self.trace.items():
            if first <= n <= last and isinstance(value, tuple):
                self.stamp(n)
                await self.pose(value, self.yaw)
                self.assertEqual(self.role.actor.body.position, value, (n, self.records('protocol')[-4:]))

    async def deck(self, school, start, launch, poses, lesson, stop, skill):
        self.yaw = 1.5570441484451294 if school == 1 else 1.5566941499710083
        await self.prepare(school, 15248, DECK, start, yaw=self.yaw)
        await self.lesson(91, 199, 200)
        await self.local(launch)
        jump = await self.jump(launch+1, self.tw.get('guider_task', 200)['special_list'][:3])
        for n in poses:
            await self.frames(n, n)
        self.assertTrue(jump.passed)
        await self.lesson(lesson[0], lesson[1], lesson[1])
        await self.local(stop, jump.last)
        await self.local(stop+1)
        self.stamp(stop+2)
        await self.cast(self.peer, self.role, skill)
        self.assertIsNotNone(self.role.travel.guide_landing)

    async def contact(self, n, on_land):
        self.stamp(n)
        await self.peer.call('jump_change_land_state', int(on_land))
        await self.barrier()

    async def ended(self, n, skill, *, unmatched=False):
        self.stamp(n)
        tid = self.role.combat.last_tid + (2 if unmatched else 1)
        await self.peer.call('rpc_combat_skill_end', [skill, 0, tid])
        await self.barrier()

    async def test_canghai_double_flush_then_physics_fall(self):
        await self.deck(6, 6968, 6983, (6987, 6988, 6999, 7001, 7003), (133, 317), 7020, 6201)
        self.stamp(7043)
        await self.cast(self.peer, self.role, 6202, error=True)
        await self.ended(7047, 6201, unmatched=True)
        await self.local(7052, DECK[7054][1])
        before = self.role.travel.remaining, self.role.travel.updated
        for n in (7053, 7054):
            self.stamp(n)
            await self.pose(DECK[7054][1], self.yaw)
            self.assertEqual(self.role.actor.body.position, DECK[7003][1])
            self.assertEqual(before, (self.role.travel.remaining, self.role.travel.updated))
        self.assertEqual(sum(r['event'] == 'air_skill_tail_discarded'
                             for r in self.records('protocol')), 2)
        await self.frames(7057, 7086)
        await self.contact(7087, True)
        await self.frames(7089, 7090)
        self.clean(combat=True)

    async def test_yunmeng_terminal_combo_pays_horizontal_and_lands_at_stop(self):
        await self.deck(3, 6973, 6994, (6998, 7000, 7002, 7004, 7009, 7010), (81, 184), 7034, 3201)
        await self.frames(7040, 7040)
        for n, skill in ((7070, 3202), (7107, 3203)):
            self.stamp(n)
            await self.cast(self.peer, self.role, skill)
            self.assertEqual(self.role.travel.guide_landing.cast.row['id'], skill)
        await self.contact(7118, True)
        await self.ended(7120, 3203)
        await self.local(7122, DECK[7123][1])
        await self.frames(7123, 7123)
        distance = math.dist(DECK[7040][1][::2], DECK[7123][1][::2])
        self.assertAlmostEqual(self.role.travel.remaining, self.role.travel.limits.burst - distance)
        self.assertIsNone(self.role.travel.guide_landing)
        self.clean(combat=True)

    async def test_huashan_paused_combo_and_ground_pursuit(self):
        await self.deck(1, 18394, 18404, range(18408, 18415), (79, 182), 18424, 1201)
        await self.frames(18431, 18450)
        p = self.role
        mob, = (m for m in p.view.private_monsters.values() if m.template == 81023)
        body = mob.body
        floor = body.position[1]
        ground_motion.shared().prepare(74, body.position, DECK[18474][1])
        await self.frames(18451, 18460)
        # W7706–7738. Unpatched pursuit rose by >13 m during the guide
        # pause. Replay watcher ticks while the client's clip is paused.
        async with p.lock:
            body.provoke(p.actor, {}, 1, self.now(), self.world)
            for tick in range(1, 120):
                body.advance(self.world, p, mob, self.now()+tick/10)
                self.assertAlmostEqual(body.position[1], floor, delta=movement._support_delta())
        self.stamp(18465)
        await self.lesson(84, 187, 187)
        self.stamp(18466)
        await self.cast(self.peer, p, 1202, error=True)
        await self.frames(18474, 18474)
        await self.ended(18475, 1202, unmatched=True)
        await self.local(18480, DECK[18474][1])
        await self.frames(18481, 18486)
        await self.local(18491)
        await self.contact(18496, True)
        await self.frames(18498, 18501)
        await self.local(18502, DECK[18501][1])
        # During the idle interval the grounded monster can close distance
        # even in an isolated test with collision resource access disabled.
        async with p.lock:
            for tick in range(1, 80):
                body.advance(self.world, p, mob, self.now()+tick/10)
        await self.frames(18534, 18538)
        # P18544–54 were the response to EW7's 11m upward correction.
        # With no correction replay the actual deck poses, including all
        # nine originally rejected packets. Never authorize the echoed rise.
        await self.contact(18541, False)
        await self.local(18543)
        await self.frames(18555, 18555)
        await self.contact(18569, True)
        await self.frames(18571, 18573)
        self.assertLess(abs(body.position[1]-p.actor.body.position[1]), movement._support_delta())
        self.check_huashan_distances(mob)
        await self.cast(self.peer, p, 101, mob.entity.wire_id)
        self.clean(combat=True)

    def check_huashan_distances(self, mob):
        # P18560–19711 joined by receipt time with W7706–7954. Group
        # identical XYZ/skill pairs. Recheck acquisition only, do not
        # bypass cooldown or invent the 75 omitted SkillBegin payloads.
        held = (-32.0452, -7.4654, 49.2741)
        cases = (
            (DECK[18555][1], (-34.629, 2.4584, 49.0018), {101: 1}),
            ((-31.43141746520996, -11.418972969055176, 49.40705108642578),
             (-32.2017, -6.4577, 49.2403), {101: 1}),
            ((-32.03236389160156, -11.418932914733887, 49.27692794799805), held,
             {101: 61, 136: 3, 133: 1, 115: 1, 130: 1}),
            ((-32.03289031982422, -11.418932914733887, 49.27745819091797), held, {101: 3}),
            ((-33.48008728027344, -11.367769241333008, 48.373374938964844), held, {101: 3}),
        )
        checked = 0
        for point, suspended, requests in cases:
            source = SimpleNamespace(body=SimpleNamespace(position=point))
            old = SimpleNamespace(entity=mob.entity, template=mob.template,
                                  body=SimpleNamespace(position=suspended))
            for skill, count in requests.items():
                row = self.tw.get('skill', f'{skill}_1')
                self.assertFalse(battle_range.can_begin(self.tw, source, old, row))
                self.assertTrue(battle_range.can_begin(self.tw, source, mob, row))
                checked += count
        self.assertEqual(checked, 75)

    async def test_camp_one_local_mode_through_turns_combo_and_15257(self):
        # The last 607 is inside the local mode that began BEFORE the
        # kills. Replaying only from P3159 would drop the START witness.
        first, yaw = CAMP[2649][1]
        trace = dict(CAMP)
        trace[2649] = CAMP[2649][0], first
        await self.prepare(6, 15257, trace, 2649, yaw=yaw)
        # The recorded run after the cast covers 0.9 m per 120 ms.
        await self.peer.call('rpc_run_set_mode', 1)
        await self.peer.wait_for(lambda: self.peer.props['move_data']['run_mode'] == 1)
        count = 0
        for n, (_, (event, value)) in CAMP.items():
            self.stamp(n)
            if n == 2649:
                continue
            if isinstance(event, tuple):
                yaw = value if value is not None else yaw
                await self.pose(event, yaw)
                self.assertEqual(self.role.actor.body.position, event, (n, self.role.travel.queue_reason))
                count += n >= 3228
            elif event == 'cast':
                await self.cast(self.peer, self.role, value)
            elif event == 'combat_skill_start_cd':
                await self.keyword_call(self.peer, event, skill_id=[self.role.combat.cast.main])
                await self.barrier()
            elif event == 'land':
                await self.contact(n, value)
            elif event == 'rpc_combat_skill_end':
                await self.ended(n, self.role.combat.cast.row['id'])
            elif event == 'start_local_move':
                await self.local(n)
            elif event == 'stop_local_move':
                await self.local(n, CAMP[3228][1][0])
                self.assertIsNotNone(self.role.travel.queued, self.role.travel.queue_reason)
        self.assertEqual(count, 94)
        self.assertLess(math.dist(self.role.actor.body.position,
                                  self.tw.get('tasks', 15257)['target_position']), .5)
        self.clean(combat=True)
