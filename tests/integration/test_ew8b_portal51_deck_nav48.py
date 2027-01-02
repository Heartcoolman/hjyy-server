"""EW7 63.1.1.79. Disposable loopback replay, server-only draft."""
import ast
from dataclasses import replace
import math
from pathlib import Path
import asyncio
from types import SimpleNamespace
import time
from unittest.mock import patch

from hjyy.gateway import session as gateway_session
from hjyy.entities import player_avatar
from hjyy.services import (actions, battle_range, combat, ground_motion, mounts,
                           movement, qinggong, runtime, world_traps)
from tests.integration import test_engine_e1_mobility as wave1
from tests.integration import test_engine_e2_combat as live
from tests.integration import test_ew2b_hotfix_mobility as ew2b
from tests.integration import test_wave1c_story as story
from tests.integration.lv129_support import Loopback


def _unit_traces():
    path = Path(__file__).resolve().parents[1] / 'unit' / 'test_ew8b_portal51_deck_nav48.py'
    rows = {}
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in ('CAMP', 'COACH', 'DECK', 'GUIDE', 'PORTAL'):
                    rows[target.id] = ast.literal_eval(node.value)
    return rows


_TRACES = _unit_traces()
CAMP, COACH, DECK, GUIDE, PORTAL = (_TRACES[k] for k in ('CAMP', 'COACH', 'DECK', 'GUIDE', 'PORTAL'))


class Replay(Loopback):
    pose = ew2b.Mobility.pose
    harbor = ew2b.Mobility.harbor
    barrier = wave1.Mobility.barrier
    records = live.Realtime.records
    pause_ticks = live.Realtime.pause_ticks
    cast = live.Realtime.cast
    checkpoint = story.Story.checkpoint

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    def clock(self):
        wave1.Mobility.clock(self)
        base = self.now()
        self.now = lambda: base + self.exact / 1000
        self.at(0)
        clock = SimpleNamespace(monotonic=self.now, time=time.time)
        for mod in (gateway_session, actions, player_avatar):
            self.enterContext(patch.object(mod, 'time', clock))
        for rpc in ('rpc_start_cutscene', 'start_local_move'):
            self.enterContext(patch.dict(self.routes.by_name[rpc].handler.__globals__, time=clock))

    def at(self, ms):
        self.exact, self.ms = ms, int(ms)

    def gameplay_time(self):
        start = time.time() - self.ms / 1000
        clock = SimpleNamespace(monotonic=self.now, time=lambda: start + self.ms / 1000)
        for module in (runtime, movement, combat):
            if hasattr(module, 'time'):
                self.enterContext(patch.object(module, 'time', clock))
        fn = self.routes.by_name['combat_skill_begin'].handler
        self.enterContext(patch.dict(fn.__globals__, time=clock))

    def support_delta(self):
        try:
            return ground_motion.index()['controller']['SupportedDelta']
        except Exception:
            return 0.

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
        yaw = -2.153106689453125
        step = self.peer.props['move_data']['speed'] * 12 * movement.POSE_INTERVAL
        x, _, z = PORTAL[12779][1][1]
        source = x-step*math.sin(yaw), origin[1], z-step*math.cos(yaw)
        self.assertTrue(world_traps.inside(inst.flow.traps[51], source))
        anchor = None
        for line in range(12777, 12798):
            self.stamp(line)
            _, (event, arg) = PORTAL[line]
            if event == 'local_relocation':
                await self.pose(source, yaw)
                anchor = tuple(self.role.actor.body.position)
                self.assertLess(math.dist(anchor, arg), .01, line)
            elif event == 'rejected_move':
                await self.pose(arg, yaw)
                self.assertLess(math.dist(self.role.actor.body.position, arg), .001, line)
            elif event == 'position_correction':
                self.assertEqual(self.server.counters['position_corrections'], 0)
            elif event == 'checked_position' and line != 12778:
                await self.pose(arg, yaw)
                self.assertLess(math.dist(self.role.actor.body.position, arg), .001, line)
            elif event == 'receive':
                self.assertEqual(arg, 'rpc_check_change_move_speed')
        self.assertIsNotNone(anchor)
        self.clean()
        await self.pose(PORTAL[12792][1][1], yaw)
        self.assertLess(math.dist(self.role.actor.body.position, PORTAL[12792][1][1]), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def prepare(self, school, number, trace, first, scene=74, yaw=0.):
        peer, role = self.peer, self.role = await self.checkpoint(school, number, 1)
        if role.actor.body.spaceno != scene:
            await self.arrive(peer, role, scene)
        await self.pause_ticks(role)
        self.clock()
        self.gameplay_time()
        self.trace, self.base = trace, trace[first][0]
        self.stamp(first)
        await self.move_to(role, trace[first][1])
        await self.pose(trace[first][1], yaw)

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
        return self.role.air

    async def test_coach_uses_the_actual_parallel_universe_and_its_own_nodes(self):
        await self.prepare(3, 2340, COACH, 12399, 19286, -1.4595595598220825)
        self.assertEqual(self.role.actor.body.spaceno, 19286)
        self.stamp(12400)
        await self.pose(COACH[12400][1])
        await self.local(12401)
        self.assertTrue(self.role.travel.local_moving)
        point = COACH[12403][1]
        await self.local(12402, point)
        self.assertFalse(self.role.travel.local_moving)
        self.stamp(12403)
        await self.pose(point)
        self.assertLess(math.dist(self.role.actor.body.position, point), .0001)
        await self.local(12406, point)
        self.assertEqual(self.role.actor.body.position, point)
        self.clean()
        await self.move_to(self.role, COACH[14041][1])
        self.stamp(14041)
        await self.pose(COACH[14041][1])
        await self.local(14044)
        self.assertTrue(self.role.travel.local_moving)
        await self.local(14045, point)
        self.assertFalse(self.role.travel.local_moving)
        self.stamp(14046)
        await self.pose(point)
        self.assertLess(math.dist(self.role.actor.body.position, point), .0001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.clean()

    async def local(self, n, point=None):
        self.stamp(n)
        if point is None:
            await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        else:
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(point), b=1)
        await self.barrier()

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
        self.assertTrue(self.role.travel.local_moving)
        for n in poses:
            await self.frames(n, n)
        await self.lesson(lesson[0], lesson[1], lesson[1])
        await self.local(stop, DECK[stop][1])
        self.assertFalse(self.role.travel.local_moving)
        await self.local(stop+1)
        self.stamp(stop+2)
        await self.cast(self.peer, self.role, skill)

    async def contact(self, n, on_land):
        self.stamp(n)
        await self.peer.call('jump_change_land_state', int(on_land))
        await self.barrier()

    async def ended(self, n, skill, *, unmatched=False):
        self.stamp(n)
        tid = self.role.combat.last_tid + (2 if unmatched else 1)
        await self.peer.call('rpc_combat_skill_end', [skill, 0, tid])
        await self.barrier()

    async def test_huashan_paused_combo_and_ground_pursuit(self):
        await self.deck(1, 18394, 18404, range(18408, 18415), (79, 182), 18424, 1201)
        await self.frames(18431, 18450)
        p = self.role
        for _ in range(50):
            if any(m.template == 81023 for m in p.view.private_monsters.values()):
                break
            await asyncio.sleep(.05)
        mob, = (m for m in p.view.private_monsters.values() if m.template == 81023)
        body = mob.body
        floor = body.position[1]
        ground_target = (-32.03236389160156, -11.418932914733887, 49.27692794799805)
        await self.pose(ground_target, self.yaw)
        self.assertLess(abs(p.actor.body.position[1] - floor), 1.)
        ground_motion.shared().prepare(74, body.position, DECK[18474][1])
        await self.frames(18451, 18460)
        async with p.lock:
            body.provoke(p.actor, {}, 1, self.now(), self.world)
            previous_y = body.position[1]
            for tick in range(1, 120):
                body.advance(self.world, p, mob, self.now()+tick/10)
                self.assertLess(abs(body.position[1] - previous_y), 1.)
                previous_y = body.position[1]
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
        async with p.lock:
            for tick in range(1, 80):
                body.advance(self.world, p, mob, self.now()+tick/10)
        await self.frames(18534, 18538)
        await self.contact(18541, False)
        await self.local(18543)
        await self.frames(18555, 18555)
        await self.contact(18569, True)
        await self.frames(18571, 18573)
        self.assertLess(math.dist(p.actor.body.position, DECK[18573][1]), .001)
        body.position = (-32.0452, -11.4189, 49.2741)
        self.check_huashan_distances(mob)
        source = (-32.03236389160156, -11.418932914733887, 49.27692794799805)
        await self.pose(source, self.yaw)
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
        first, yaw = CAMP[2649][1]
        trace = dict(CAMP)
        trace[2649] = CAMP[2649][0], first
        await self.prepare(6, 15257, trace, 2649, yaw=yaw)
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
                self.assertEqual(self.role.actor.body.position, event, (n, self.role.travel.local_moving))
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
                self.assertFalse(self.role.travel.local_moving)
        self.assertEqual(count, 94)
        self.assertLess(math.dist(self.role.actor.body.position,
                                  self.tw.get('tasks', 15257)['target_position']), .5)
        self.clean(combat=True)
