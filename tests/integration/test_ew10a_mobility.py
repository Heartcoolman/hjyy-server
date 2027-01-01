"""63.1.1.79, EW9 Android movement through loopback and disposable SQLite.

See test_ew10a_frames for capture boundaries. Restore the last checked yaw
when absent. Rebuild STOP from the paired pose, IDs from the live session
and spell slots from the accepted cast. Never inject a logged correction.
"""
from dataclasses import replace
import math

from hjyy.protocol.entity_id import new_id
from hjyy.services import (actions, airborne, airwalls, chapter, movement, p10_scene_rides,
                           p10_scene_seats, qinggong)
from hjyy.services.visibility import Stationary
from tests.integration import test_ew9a_mobility_walls as previous
from tests.integration.lv129_support import Loopback
from tests.unit.test_ew10a_frames import MAIN, PURE
from tests.unit.test_ew10a_mobility import HARBOR


class _Path:
    clock = previous.Ship.clock
    at = previous.Ship.at
    pose = previous.Ship.pose
    barrier = previous.Ship.barrier
    records = previous.Ship.records
    pause_ticks = previous.Ship.pause_ticks
    gameplay_time = previous.Ship.gameplay_time
    cast = previous.Ship.cast
    stamp = previous.Ship.stamp
    clean = previous.Ship.clean
    local = previous.Ship.local
    harbor = previous.Ship.harbor

    async def setup_path(self, school, scene, ledger, first, *, running=False):
        peer, role = self.peer, self.role = await self.new_peer(0, school=school)
        await self.arrive(peer, role, scene)
        await self.pause_ticks(role)
        self.clock()
        self.gameplay_time()
        if running:
            await peer.call('rpc_run_set_mode', 1)
            await peer.wait_for(lambda: peer.props['move_data']['run_mode'] == 1)
        self.trace = ledger
        self.base = ledger[first][0]
        await self.move_to(role, ledger[first][1])
        await self.sample(first)

    async def sample(self, n, *, private=False):
        _, xyz, *yaw = self.trace[n]
        self.stamp(n)
        body = self.role.actor.body
        old = body.position, self.role.travel.updated, self.role.travel.remaining
        await self.pose(xyz, yaw[0] if yaw else body.yaw)
        if private:
            self.assertEqual(old, (body.position, self.role.travel.updated, self.role.travel.remaining), n)
        else:
            self.assertLess(math.dist(body.position, xyz), .0001, (n, self.records('protocol')[-3:]))


class Wire(_Path, Loopback):
    async def test_ground_drop_is_cumulative_on_the_wire(self):
        await self.setup_path(6, 23, PURE, 10686)
        x, y, z = self.role.actor.body.position
        self.at(1010)
        await self.pose((x, y-3., z))
        first = self.role.actor.body.position
        self.assertAlmostEqual(first[1], y-3.)
        self.at(1020)
        await self.peer.call(actions.GROUND, 0)
        await self.peer.call(actions.GROUND, 1)
        await self.pose((x, y-6., z))
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertEqual(self.role.actor.body.position, first)

    async def test_ferry_follow_does_not_arm_transform_reminder(self):
        self.peer, self.role = await self.new_peer(0, school=4)
        row = p10_scene_seats._ferry(self.world, 34)
        await self.arrive(self.peer, self.role, 34, row['point6'])
        await self.pause_ticks(self.role)
        p = self.role
        async with p.lock:
            driver = Stationary(row['point1'], row['orientation'])
            await p10_scene_rides.follow(self.world, p, driver, source='ferry')
            await p.air.tick(p, p.travel.updated+movement.DELIVERY_TIMEOUT)
            self.assertEqual(p.actor.body.position, driver.position)
            self.assertIsNone(p.travel.relocation)
        self.clean()

    async def test_room_wall_snapshot_reaches_mobile_monster(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        flow = inst.flow
        gate = next(w for w in airwalls.scene(flow.scene).values()
                    if not w.get('is_loaded') and airwalls.ordinary(w))
        a, b = previous.crossing(gate)
        async with self.role.lock:
            mob = flow._station(self.world, inst, 4)
            await self.world.flush_owner(self.role)
            self.assertEqual(mob.body.private_space, inst.space_id)
            mob.body.position = a
            flow.active_walls.add(gate['serial_id'])
            flow._publish_walls()
            self.assertFalse(mob.body._move(self.world, b, 1.))
            self.assertEqual(mob.body.position, a)
            flow.active_walls.remove(gate['serial_id'])
            flow._publish_walls()
            self.assertTrue(mob.body._move(self.world, b, 1.))
            self.assertEqual(mob.body.position, b)

    async def test_p2206_unguided_patrol_last_combo_finishes_after_cooldown(self):
        await self.setup_path(6, 74, PURE, 1594, running=True)
        p = self.role
        for n, (_, value, *_) in PURE.items():
            if not 1594 < n <= 2230:
                continue
            self.stamp(n)
            if value == 'start_local_move':
                await self.local(n)
            elif value == 'stop_local_move':
                await self.local(n, PURE[2206][1])
                self.assertIsNotNone(p.travel.queued)
                self.assertLess(p.travel.queued.deadline, self.now())
            elif value == 'rpc_combat_skill_end':
                no = p.combat.cast.row['id']
                await self.peer.call(value, [no, 607 if n == 1706 else 0, p.combat.last_tid+1])
                await self.barrier()
            elif type(value) is int:
                await self.cast(self.peer, p, value)
                if value in (603, 607):
                    await self.keyword_call(self.peer, 'combat_skill_start_cd', skill_id=[p.combat.cast.main])
                    await self.barrier()
            else:
                await self.sample(n)
        self.clean(combat=True)
        self.assertIsNone(p.travel.queued)
        await self.pose(PURE[1594][1], p.actor.body.yaw)
        self.assertEqual(self.server.counters['rejected_moves'], 1)

    async def test_p10702_to_p10823_full_running_batch_then_reject_old_correction(self):
        await self.setup_path(6, 23, PURE, 10686)
        for n, (_, value, *_) in PURE.items():
            if 10686 < n <= 10823:
                if value == 'stop_local_move':
                    await self.local(n, PURE[10823][1])
                else:
                    await self.sample(n)
        self.clean()
        await self.pose(PURE[10728][1])
        self.assertEqual(self.server.counters['rejected_moves'], 1)

    async def test_p18630_to_p18650_water_transitions_and_repeated_rise(self):
        await self.setup_path(3, 19286, PURE, 18617)
        for n, (_, value, *_) in PURE.items():
            if 18617 < n <= 18650:
                if n in (18630, 18644):
                    self.stamp(n)
                    await self.peer.call(value[0], value[1], 19286)
                    await self.barrier()
                else:
                    await self.sample(n)
        self.clean()
        x, y, z = self.role.actor.body.position
        await self.pose((x, y+1.5, z))
        self.assertEqual(self.server.counters['rejected_moves'], 1)

    async def test_p6400_jump_timeout_discards_three_water_echoes_once_each(self):
        await self.setup_path(3, 5, MAIN, 6298, running=True)
        p = self.role
        for n, (_, value, *_) in MAIN.items():
            if not 6298 < n <= 6407:
                continue
            self.stamp(n)
            body = p.actor.body
            if value == 'jump_timeout':
                async with p.lock:
                    self.assertTrue(await p.air.tick(p, self.now()))
                await self.barrier()
            elif value == 'start_local_move':
                await self.local(n)
            elif value == 'stop_local_move':
                await self.local(n, body.position)
            elif type(value[0]) is str:
                name, code = value
                # StateJump arguments other than code are unlogged.
                args = ([code, list(body.position), body.position[1]] if name == actions.JUMP
                        else [code, 5] if name == qinggong.WATER else [code])
                await self.peer.call(name, *args)
                await self.barrier()
            else:
                await self.sample(n, private=n > 6400)
        self.clean()
        events = [r['event'] for r in self.records('protocol')]
        self.assertEqual(events.count('jump_recovery'), 1)
        self.assertEqual(events.count('jump_timeout_tail_discarded'), 3)
        self.assertEqual(p.actor.body.position, MAIN[6298][1])
        self.at(self.exact+1000*movement.NORMAL_INTERVAL)
        await self.pose(MAIN[6407][1])
        self.assertEqual(self.server.counters['rejected_moves'], 1)

    async def test_p13128_and_all_five_boss_dashes(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        self.trace, self.base = MAIN, MAIN[12880][0]
        flow = inst.flow
        origin = (155.9575958251953, -220.2645263671875, 409.7746887207031)
        await self.move_to(self.role, origin)
        self.at(300)
        await self.pose(origin, 3.1374)
        # Trigger the TW movie event and use its issued callback. P12880
        # records the request but does not expose the callback bytes.
        event = flow.events[19]
        flow._emit_event(event['serial_id'], event)
        await flow.flush(self.world, inst, self.mgr)
        info = dict(cutscene_no=event['anim_id'], cutscene_id=flow.emitted_events[-1][1]['id'])
        self.stamp(12880)
        await self.keyword_call(self.peer, 'rpc_start_cutscene', **info, skill_id_interrupted=0)
        await self.barrier()
        self.stamp(13124)
        await self.keyword_call(self.peer, 'rpc_stop_cutscene', **info, skip=0, save=1)
        await self.barrier()
        await self.sample(13128, private=True)
        async with self.role.lock:
            target = flow._station(self.world, inst, 80)
            await self.world.flush_owner(self.role)
        self.assertIn(target.guid, self.role.view.members)
        for first, begin, out, back, end in HARBOR:
            # Other attacks between clips are outside these motion windows.
            # Each starts from its final independently verified pose.
            await self.move_to(self.role, MAIN[first][1])
            await self.sample(first)
            await self.local(begin-2)
            self.stamp(begin)
            await self.cast(self.peer, self.role, 420, target.entity.wire_id)
            await self.keyword_call(self.peer, 'combat_skill_start_cd', skill_id=[420])
            await self.barrier()
            for n in (out, out+1):
                await self.sample(n, private=True)
            if back:
                for n in MAIN:
                    if back <= n < end:
                        await self.sample(n)
            self.stamp(end)
            await self.peer.call('rpc_combat_skill_end', [420, 0, self.role.combat.last_tid+1])
            await self.barrier()
        await self.local(13956, self.role.actor.body.position)
        self.clean(combat=True)
        events = [r['event'] for r in self.records('protocol')]
        self.assertEqual(events.count('movie_tail_discarded'), 1)
        self.assertEqual(events.count('local_skill_pose_discarded'), 10)
        await self.pose(MAIN[13923][1])
        self.assertEqual(self.server.counters['rejected_moves'], 1)


class Deck(_Path, Loopback):
    checkpoint = previous.Ship.checkpoint
    lesson = previous.Ship.lesson
    jump = previous.Ship.jump
    ended = previous.Ship.ended
    prepare = previous.Ship.prepare

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def test_late_story_start_cannot_consume_the_exit_recheck(self):
        self.peer, p = await self.checkpoint(6, chapter.rules.END, 1)
        await self.pause_ticks(p)
        self.clock()
        tid = self.active(p, chapter.rules.END)
        number, = self.tw.get('tasks', chapter.rules.END)['animation_no']
        movie = chapter.StoryMovie(number, tid, p.view.epoch)
        async with p.lock:
            p.air.arm_pending_movie(p, movie, self.now())
        self.at(1000*airborne.MOVIE_START_TIMEOUT)
        await self.keyword_call(self.peer, 'rpc_start_cutscene', cutscene_no=number,
                                cutscene_id=new_id(), skill_id_interrupted=0)
        await self.barrier()
        async with p.lock:
            self.assertIsNone(p.air.playback)
            self.assertIs(p.air.expire_pending_movie(p, self.now()), movie)
            self.assertIsNone(p.story_movie)
        self.assertNotIn(number, p.watched_movies)
        self.assertEqual(self.active(p, chapter.rules.END), tid)

    async def test_p8727_real_third_echo_then_ground(self):
        await self.prepare(6, 15248, PURE, 8659, yaw=PURE[8659][2])
        await self.lesson(91, 199, 200)
        await self.local(8679)
        jump = await self.jump(8680, self.tw.get('guider_task', 200)['special_list'][:3])
        for n in (8683, 8684, 8685, 8687, 8688):
            await self.sample(n)
        await self.lesson(133, 317, 317)
        await self.local(8700, jump.last)
        await self.local(8701)
        self.stamp(8702)
        await self.cast(self.peer, self.role, 6201)
        self.stamp(8715)
        # Rebuild the failed successor from the TW combo. The log reports
        # the prior main skill and unmatched END, not the successor payload.
        await self.cast(self.peer, self.role, 6202, error=True)
        await self.ended(8719, 6201, unmatched=True)
        await self.local(8724, PURE[8725][1])
        for n in (8725, 8726, 8727):
            await self.sample(n, private=True)
        await self.sample(8730)
        self.clean(combat=True)
        events = [r['event'] for r in self.records('protocol')]
        self.assertEqual(events.count('air_skill_tail_discarded'), 3)
        await self.pose(PURE[8727][1])
        self.assertEqual(self.server.counters['rejected_moves'], 1)


class Dummy(Loopback):
    hero = previous.Motion.hero
    enter_room = previous.Motion.enter_room
    clock = previous.Motion.clock
    pause_ticks = previous.Motion.pause_ticks
    send = previous.Motion.send
    barrier = previous.Motion.barrier
    cast = previous.Motion.cast
    end = previous.Motion.end
    clean = previous.Motion.clean
    records = previous.Motion.records

    async def test_p9076_fifth_paid_roll(self):
        peer, p = await self.hero(17, 7849)
        await self.move_to(p, MAIN[9012][1])
        await self.enter_room()
        await self.clock()
        self.tick = MAIN[9074][0]
        await self.keyword_call(peer, 'start_local_move', space_id=peer.raw.space_id)
        self.tick = MAIN[9076][0]
        await self.cast(peer, p, 400)
        self.tick = MAIN[9079][0]
        await peer.call(actions.ROLL_COST)
        await self.barrier()
        self.assertTrue(p.travel.roll.paid)
        for n in range(9084, 9089):
            self.tick, xyz, *yaw = MAIN[n]
            await self.send(xyz, yaw[0] if yaw else p.actor.body.yaw, n)
        self.assertAlmostEqual(p.travel.roll.used, 5.785812, places=5)
        self.tick = MAIN[9089][0]
        await self.end(peer, p, 400)
        self.clean(battle=True)
