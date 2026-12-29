"""TW 63.1.1.79. Real TCP, disposable SQLite and table-based scenarios. server-only draft."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (battle_math, chapter, chapter_rules as rules, cycled_tasks as cycles, day_play,
                           dungeon_flow, kill_rewards, p10_scene, qinggong, story_engine)
from hjyy.services.tw_contracts import sync_event
from tests.e2e.support import OfflineTest
from tests.integration import (test_dungeon_coop as coop, test_engine_e2_combat as realtime,
                               test_wave1c_story as story)
from tests.integration.lv129_support import Loopback
from tests.unit import test_p8e_dungeon_flow as flow
from tests.unit.test_generic_main_story import position_for_objective


class Lessons(Loopback):
    checkpoint = story.Story.checkpoint
    records = realtime.Realtime.records
    pause_ticks = realtime.Realtime.pause_ticks
    cast = realtime.Realtime.cast
    cue = realtime.Realtime.cue
    end = realtime.Realtime.end
    packet = realtime.Realtime.packet
    encounter = realtime.Realtime.encounter
    damage = realtime.Realtime.damage

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('task_event_from_server', 'cycled_task_round_finish', 'finish_task_back',
                     'sync_by_id', 'rpc_sync'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5

    async def choose(self, index, school, selection, *, level=19):
        loop = cycles.school_loops(self.tw)[school]
        choices = cycles._sequences(self.tw, loop)
        self.assertIn(selection, choices)
        count = self.tw.get('loop_task', loop)['task_num1']
        draw = [selection] + [n for n in choices if n != selection][:count - 1]
        with patch.object(cycles, '_draw', return_value=draw):
            peer, player = await self.new_peer(index, school=school, level=level)
        self.assertEqual(peer.props[cycles.CYCLED][str(loop)]['random_list'], draw)
        return peer, player, str(loop), draw

    def draw(self, selection, numbers):
        # Restrict only the random roll, keeping _choose, table eligibility,
        # weighted pool validation and the guaranteed final supply unchanged.
        pool = self.tw.get('loop_task_sequence', selection)['random_task_base']
        original = cycles.RANDOM.choices
        steps = iter(numbers)

        def pick(ids, weights=None, **kw):
            if tuple(ids) != pool:
                return original(ids, weights, **kw)
            no = next(steps)
            self.assertGreater(weights[ids.index(no)], 0)
            return [no]
        return patch.object(cycles.RANDOM, 'choices', side_effect=pick)

    async def pick(self, peer, tid, selection, success=True):
        reply = await self.rpc(peer, 'start_to_play_cycled_task', int(tid), selection,
                               back='start_to_play_back')
        self.assertEqual(reply, [True, cycles.OK] if success else [False, cycles.STATE])

    async def submit(self, peer, player, tid, row):
        for field in rules.requirements(self.tw, row):
            if field == rules.HAND_IN:
                scene = row['receiver_space_id']
                point = story_engine.npc_points(self.tw, scene, row['receiver_id'])[0]
                await self.arrive(peer, player, scene, point)
                stacks = {}
                for no, count in cycles.supply_materials(self.tw, row, player.actor.body.level).items():
                    key = await self.grant(player, no, count)
                    stacks[key] = dict(No=no, count=count)
                await self.objective(peer, tid, 'task_finish_hand_in_npc', field, stacks)
            else:
                scene, pos = position_for_objective(self.tw, row, field)
                if not scene and field == rules.DESTINATION:
                    scene = self.tw.get('loop_task', int(tid))['npc_space']
                await self.arrive(peer, player, scene, pos)
                name = next(n for n, key in rules.REQUESTS.items() if key == field)
                await self.objective(peer, tid, name, field)
        if row.get('finish_npc_no'):
            scene, pos = position_for_objective(self.tw, row, rules.DIALOG)
            await self.arrive(peer, player, scene, pos)
        peer.take('task_event_from_server')
        reply = await self.rpc(peer, 'finish_task', tid, back='finish_task_back')
        self.assertEqual(reply, [True, 0, {'task_no': row['no']}, tid.encode()])
        events = [(action, info['task_no']) for key, info, action, _ in peer.take('task_event_from_server')
                  if key == tid.encode()]
        expected = [(chapter.DELETE, row['no'])]
        if tid in peer.props[chapter.TASKS]:
            expected.append((chapter.INSERT, peer.props[chapter.TASKS][tid]['No']))
        self.assertEqual(events, expected)

    async def test_four_schools_five_rings_without_fetch_then_restart(self):
        # The Wudang single-step draw repeats on purpose. No template change
        # must still retire its objective and issue a fresh INSERT.
        samples = ((3, 152, (2019, 2021, 2275, 2277)), (4, 78, (14590, 14590, 14556, 14576)),
                   (1, 121, (2572, 2574, 2578, 2584)), (2, 104, (3023, 3024, 3023, 3024)))
        saved = []
        for idx, (school, selection, steps) in enumerate(samples):
            peer, player, tid, choices = await self.choose(idx, school, selection)
            sequence = self.tw.get('loop_task_sequence', selection)
            reward = self.tw.get('rewards', sequence['additional_reward_no'])
            with self.draw(selection, steps):
                await self.pick(peer, tid, selection)
                for ring, no in enumerate((*steps, *sequence['random_task_base2']), 1):
                    if ring == 2:
                        await self.pick(peer, tid, choices[1], False)
                        await self.pick(peer, tid, selection, False)
                    while no:
                        current = peer.props[chapter.TASKS][tid]
                        self.assertEqual((current['No'], current['cycle_number']), (no, ring))
                        row = self.tw.get('tasks', no)
                        await self.submit(peer, player, tid, row)
                        no = next(iter(row.get('post_task', ())), None)
                    entry = peer.props[cycles.CYCLED][tid]
                    self.assertEqual((entry['total_cnt'], entry['random_result']), (ring, selection))
                    self.assertEqual(peer.props['school_play']['gongxun'], ring * reward['school_gongxun'])
                    self.assertEqual(day_play.liveness(peer.props), ring)
            self.assertNotIn(tid, peer.props[chapter.TASKS])
            self.assertEqual(await peer.wait_rpc('cycled_task_round_finish'), [tid.encode(), row['no']])
            await self.pick(peer, tid, selection, False)
            self.assertFalse(peer.seen('cycled_task_round_finish'))
            saved.append((tid, self.snapshot(player)))
        await self.restart()
        for idx, (tid, before) in enumerate(saved):
            peer, player = await self.resume(idx)
            self.assertNotIn(tid, peer.props[chapter.TASKS])
            for root in (cycles.CYCLED, 'school_play', cycles.NORMAL_BAG):
                self.assertEqual(self.snapshot(player)[root], before[root])

    async def test_legacy_gap_resumes_original_course_only_and_keeps_active_ring(self):
        peer, player, tid, choices = await self.choose(0, 3, 152)

        def previous_version(state):
            state[cycles.CYCLED][tid].update(total_cnt=1, random_result=choices[0], ring_task_no=0)
        await self.edit(player, previous_version)
        await self.restart()
        peer, player = await self.resume(0)
        await self.pick(peer, tid, choices[1], False)
        self.assertNotIn(tid, peer.props[chapter.TASKS])
        await self.pick(peer, tid, choices[0])
        current = peer.props[chapter.TASKS][tid]
        self.assertEqual(current['cycle_number'], 2)
        await self.restart()
        peer, _ = await self.resume(0)
        self.assertEqual(peer.props[chapter.TASKS][tid], current)
        await self.pick(peer, tid, choices[0], False)

    @asynccontextmanager
    async def slow_checkpoint(self):
        blocked, release = asyncio.Event(), asyncio.Event()
        original = self.server.db.commit_properties

        async def hold(state, operation, *args, **opts):
            if operation.startswith('kill:'):
                blocked.set()
                await asyncio.wait_for(release.wait(), 30)
            return await original(state, operation, *args, **opts)

        with patch.object(self.server.db, 'commit_properties', hold):
            try:
                yield blocked
            finally:
                release.set()

    async def enemies(self, peer, player, tid, number):
        row = self.tw.get('tasks', number)
        await self.arrive(peer, player, row['special_monsters_world'], row['special_monsters_pos'][0][0])
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: player.view.scene_loaded)
        await peer.wait_for(lambda: sum(k[0] == tid for k in player.view.private_monsters)
                            == sum(row['kill_special_monsters_num']))
        await self.pause_ticks(player)
        self.now = time.time()
        self.enterContext(patch('time.time', lambda: self.now))
        return [m for k, m in player.view.private_monsters.items() if k[0] == tid]

    async def defeat(self, peer, player, tid, mob):
        # The world watch is paused. Apply its in-combat regeneration rate
        # before the fixture relocates to the next authored spawn.
        async with player.lock:
            await qinggong.tick_locked(self.world, player, time.monotonic())
        await self.approach(peer, player, mob)
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        target = mob.entity.wire_id
        basic = self.tw.get('skill_panel', (player.actor.body.school, 0))['default_skill']
        started = len(self.records('protocol'))
        peer.take('task_event_from_server')
        while mob.body.died is None:
            self.assertLess(self.now, mob.body.expires)
            skill = player.combat.combo or basic
            cue = next(row['hit_point'] for row in self.tw.rows['hit_points'].values()
                       if row.get('skill_id') == skill)
            self.now += self.tw.get('avatar_skill_base', basic)['cd'] + .01
            await self.cast(peer, player, skill, target)
            await self.cue(peer, player, skill, cue, target)
            hit = await self.packet(peer, skill, cue, target)
            self.assertGreater(hit[4], 0)
            await self.end(peer, player, skill, player.combat.combo or 0)
        await peer.wait_rpc('rpc_sync', lambda a: a[0] == sync_event('Die'))
        self.assertEqual(peer.scene_objects[mob.guid][2]['attr']['HP'], 0)
        await peer.wait_rpc('task_event_from_server',
                            lambda a: a[0] == tid.encode() and rules.KILLS.encode() in a[3])
        self.assertEqual(peer.props[chapter.TASKS][tid][rules.KILLS][mob.template], 1)
        events = self.records('protocol')[started:]
        timings = [r for r in events if r['event'] == 'combat_timing' and r['rpc_name'] == 'combat_hit']
        self.assertTrue(timings)
        self.assertTrue(all(r['commit_ms'] == 0 and r['push_ms'] > 0 for r in timings))
        self.assertFalse(any(r['event'] == 'kill_checkpoint' for r in events))

    async def test_wudang_kill_precedes_sqlite_and_immediate_disconnect_waits(self):
        peer, player, tid, _ = await self.choose(0, 4, 78, level=129)
        with self.draw(78, (14537,)):
            await self.pick(peer, tid, 78)
        await self.submit(peer, player, tid, self.tw.get('tasks', 14537))
        mob, = await self.enemies(peer, player, tid, 14538)
        self.assertEqual(mob.template, 26050)
        entity = player.session.char.id
        async with self.slow_checkpoint() as blocked:
            await self.defeat(peer, player, tid, mob)
            await asyncio.wait_for(blocked.wait(), 2)
            before = self.snapshot(player)
            await peer.close()
            self.open_peers.remove(peer)
            await peer.wait_for(lambda: player.actor.guid not in self.world.players)
            self.assertIn(entity, self.server.space.occupants)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(self.snapshot(player)[chapter.TASKS][tid], before[chapter.TASKS][tid])
        self.assertEqual(self.base(player)['exp'], before['base']['exp'])
        with self.draw(78, (14537, 14537)):
            await self.finish(peer, tid)
            self.assertEqual(peer.props[chapter.TASKS][tid]['cycle_number'], 2)
            await self.submit(peer, player, tid, self.tw.get('tasks', 14537))
            old, = await self.enemies(peer, player, tid, 14538)
            async with self.slow_checkpoint() as blocked:
                await self.defeat(peer, player, tid, old)
                await asyncio.wait_for(blocked.wait(), 2)
            await self.finish(peer, tid)
            await self.submit(peer, player, tid, self.tw.get('tasks', 14537))
            new = player.view.private_monsters[tid, old.template]
            self.assertNotEqual(old.entity.wire_id, new.entity.wire_id)
            self.assertIsNone(new.body.died)
            self.assertEqual(peer.props[chapter.TASKS][tid]['cycle_number'], 3)
            self.assertNotIn(rules.KILLS, peer.props[chapter.TASKS][tid])

    async def pure_ship(self):
        self.config = replace(self.config, jinling_trial=False, skip_intro_rewards=False,
                              trial_charge_enabled=False, draft_kill_rewards=False)
        await self.restart()
        peer, player = await self.checkpoint(6, 15238, 1)
        tid = self.active(player, 15238)
        mobs = await self.enemies(peer, player, tid, 15238)
        return peer, player, tid, mobs

    async def test_pure_ship_shutdown_preserves_partial_quota_without_hand_in(self):
        peer, player, tid, mobs = await self.pure_ship()
        async with self.slow_checkpoint() as blocked:
            for mob in mobs[:2]:
                await self.defeat(peer, player, tid, mob)
                await asyncio.wait_for(blocked.wait(), 2)
            before = self.snapshot(player)
            closing = asyncio.create_task(self.restart())
            await peer.wait_for(lambda: player.actor.guid not in self.world.players)
            self.assertFalse(closing.done())
        await closing
        peer, loaded = await self.resume(0)
        self.assertEqual(peer.props[chapter.TASKS][tid][rules.KILLS],
                         {mob.template: 1 for mob in mobs[:2]})
        for root in (chapter.TASKS, cycles.NORMAL_BAG):
            self.assertEqual(self.snapshot(loaded)[root], before[root])
        self.assertEqual(self.base(loaded)['exp'], before['base']['exp'])

    async def test_pure_ship_consecutive_kills_and_synchronous_write_stay_ordered(self):
        peer, player, tid, mobs = await self.pure_ship()
        props = player.actor.properties
        revision = props.revision
        async with self.slow_checkpoint() as blocked:
            for mob in mobs:
                await self.defeat(peer, player, tid, mob)
                await asyncio.wait_for(blocked.wait(), 2)
                self.assertEqual(props.confirmed_revision, revision)
            before = self.snapshot(player)
            self.assertEqual(before[chapter.TASKS][tid][rules.KILLS], rules.quotas(self.tw.get('tasks', 15238)))
            # The hand-in must wait for all prior credits, even though the
            # next TCP hit and the owner task callbacks did not.
            await peer.call('finish_task', tid)
            await peer.wait_for(lambda: player.lock.locked())
            self.assertFalse(peer.seen('finish_task_back'))
        reply = await peer.wait_rpc('finish_task_back')
        self.assertEqual(reply[:2], [True, 0])
        await kill_rewards.flush_checkpoints(self.world, player)
        writes = [r['revision'] for r in self.records('protocol') if r['event'] == 'kill_checkpoint']
        self.assertEqual(writes, list(range(revision + 1, revision + len(mobs) + 1)))
        after = self.snapshot(player)
        self.assertTrue(after[chapter.FINISHED][15238])
        await self.restart()
        _, loaded = await self.resume(0)
        for key in (chapter.FINISHED, cycles.NORMAL_BAG):
            self.assertEqual(self.snapshot(loaded)[key], after[key])
        self.assertEqual(self.base(loaded)['exp'], after['base']['exp'])

    async def test_shared_public_kill_retries_one_frozen_roll_before_credit(self):
        peer, player, mob = await self.encounter(0, 6)
        await self.pause_ticks(player)
        other, fighter = await self.new_peer(1, school=4, level=19)
        await self.arrive(other, fighter, mob.body.point.scene, mob.body.position)
        await self.approach(other, fighter, mob)
        await self.pause_ticks(fighter)
        await self.damage(other, fighter, mob, 401, 40101)
        self.assertGreater(mob.body.hate[fighter.actor.guid], 0)
        before = [self.base(p).get('gold', 0) for p in (player, fighter)]
        hit = battle_math.calculate(self.tw, 'player', battle_math.player_attrs(player.actor),
                                    mob.body.attrs, self.tw.get('skill', '606_1'),
                                    self.tw.get('skill_dmg', '606_1'),
                                    self.tw.get('hit_points', '606_1_60603'), config=self.config)
        # Same deterministic advance to the final hit as the E2 real drop test.
        mob.body.attrs['HP'] = (mob.body.attrs['HP'] - 1) % hit.amount + 1
        mob.body.publish(mob)
        commit = kill_rewards.Plan.commit
        attempts = []

        def fail_once(plan, db, entity, saved):
            commit(plan, db, entity, saved)
            if entity == player.session.char.id:
                pending, = kill_rewards._pending(db, fighter.session.char.id)
                attempts.append((pending, saved['base']['gold']))
                if len(attempts) == 1:
                    raise OSError('transient write failure after enqueue')

        async def joint_write():
            # The killer is the secondary actor. A mirror is forked before
            # the primary commit and must compare against the queued revision.
            async with player.lock, fighter.lock:
                return await p10_scene.commit(self.world, [(fighter, {}), (player, {})])

        with patch.object(kill_rewards.Plan, 'commit', fail_once):
            async with self.slow_checkpoint() as blocked:
                await self.damage(peer, player, mob, 606, 60603)
                await asyncio.wait_for(blocked.wait(), 2)
                self.assertGreater(peer.props['base']['gold'], before[0])
                self.assertEqual(self.base(fighter).get('gold', 0), before[1])
                jointly = asyncio.create_task(joint_write())
                await peer.wait_for(lambda: player.actor.properties.pending_mirror)
                self.assertFalse(jointly.done())
            for receipt in await jointly:
                await self.server.db.delivered(receipt)
            await kill_rewards.drain(self.world)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(await self.server.db.chat(kill_rewards._pending, fighter.session.char.id), [])
        after = [self.base(p)['gold'] for p in (player, fighter)]
        for i, p in enumerate((player, fighter)):
            drop, = [v for (guid, _), v in mob.body.drops.items() if guid == p.actor.guid]
            self.assertEqual(after[i], before[i] + drop.gold)
        await self.restart()
        for i, amount in enumerate(after):
            _, loaded = await self.resume(i)
            self.assertEqual(self.base(loaded)['gold'], amount)


class ExitBeforeOver(OfflineTest):
    asyncSetUp = flow.P8EDungeonFlowTest.asyncSetUp
    asyncTearDown = flow.P8EDungeonFlowTest.asyncTearDown
    open_peers = flow.P8EDungeonFlowTest.open_peers
    make_team = flow.P8EDungeonFlowTest.make_team
    new_peer = flow.P8EDungeonFlowTest.new_peer
    _cancel_loop = flow.P8EDungeonFlowTest._cancel_loop
    enter = flow.P8EDungeonFlowTest.enter

    async def test_quit_during_clear_countdown_closes_both_panels_before_transfer(self):
        peer, player, inst = await self.enter(2040)
        current = inst.flow
        # Stage the exact EW5 interval after rewards but before the delayed
        # OVER. The existing full-flow tests cover normal timer expiry.
        serial, = (i for i, row in current.events.items() if row['No'] == dungeon_flow.OVER)
        seconds = self.world.tw.get('instance_guide', inst.spaceno)['reward_finish_count_down']
        inst.finish_at = self.clock + seconds
        current._schedule(serial, inst.finish_at)
        current._open_countdown(inst, self.clock, self.wall)
        await current.flush(self.world, inst, self.mgr)
        key = current.countdown[0]
        await peer.wait_for(lambda: key in peer.space_data)
        self.assertIn(inst.spaceno, peer.props['space_data']['fuben_info'])
        seen = []
        original = peer._handle

        def capture(method, msg):
            original(method, msg)
            if method in (11, 13):
                name = peer.inbox[-1][0]
                if name in ('rpc_one_team_dungeon_destroy', 'on_teleport_in'):
                    seen.append((name, set(peer.space_data), set(peer.props['space_data'])))
        self.enterContext(patch.object(peer, '_handle', capture))
        await peer.call('apply_quit_space')
        await peer.wait_rpc('on_teleport_in')
        await peer.confirm_arrival()
        await self._cancel_loop()
        self.assertEqual([item[0] for item in seen], ['rpc_one_team_dungeon_destroy', 'on_teleport_in'])
        for _, space, owner in seen:
            self.assertFalse(space.intersection({key, 'quest_no', 'fuben_info', 'monster_target', 'trap_target'}))
            self.assertNotIn('fuben_info', owner)
        self.assertEqual(peer.space_data[f'space_events_{serial}'], serial)
        self.assertFalse(current.ended)
        self.assertIsNone(player.dungeon_panel)
        self.assertIsNone(self.mgr.panel_for_player(player))
        self.assertIsNone(self.mgr.instance_for_player(player))
        self.assertFalse(peer.props['space_data'].get('fuben_info'))
        self.assertNotIn('quest_no', peer.space_data)
        await self.mgr.on_relogin(player)
        await peer.call('apply_back_to_fuben_space', inst.spaceno)
        await peer.drain()
        self.assertEqual(len(seen), 2)
        self.assertFalse(peer.props['space_data'].get('fuben_info'))
