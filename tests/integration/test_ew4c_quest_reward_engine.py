"""TW 63.1.1.79, server-only draft. Local TCP and a disposable SQLite checkpoint."""
from collections import Counter
from dataclasses import replace
from unittest.mock import patch

from hjyy.services import chapter, chapter_rules as rules, cycled_tasks as cycles, equipment
from hjyy.services import island_story, jinling_trial, p9_jianghu_guide as guide, story_engine
from hjyy.services.task_items import item_entries
from hjyy.sync.live import FieldError
from tests.integration import test_wave1c_story as story
from tests.integration.lv129_support import Loopback


class QuestRewards(Loopback):
    checkpoint = story.Story.checkpoint

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def test_second_gear_failure_full_bag_and_retry_survive_cold_restart(self):
        peer, role = await self.checkpoint(1, 15240, 1)
        row = self.tw.get('tasks', 15240)
        tid = self.active(role, row['no'])
        await self.move_to(role, row['event_npc_pos'])
        await self.objective(peer, tid, 'try_finish_task_event', rules.EVENT)
        before = self.snapshot(role)
        back = 'finish_task_back'
        with patch.object(equipment, 'grant', side_effect=FieldError((equipment.BAG,), 'unsupported_equipment')):
            reply = await self.rpc(peer, 'finish_task', tid, back=back)
        self.assertEqual(reply, [False, chapter.STATE_ERROR, {'task_no': row['no']}, tid.encode()])
        for key in (equipment.BAG, chapter.TASKS, chapter.FINISHED, 'base'):
            self.assertEqual(self.snapshot(role)[key], before[key])

        # Exercise both zero free slots and a failed second grant after
        # equipping one item. Free both slots via real inventory RPCs.
        filler, = self.tw.get('tasks', 15237)['reward_stuff_by_school_no'][0]

        second = row['reward_stuff_by_school_no'][0][0]

        def fill(state):
            equipment.grant(state, self.tw, second)
            bag = state[equipment.BAG]
            for _ in range(bag['capacity'] - len(list(item_entries(bag)))):
                equipment.grant(state, self.tw, filler)

        await self.edit(role, fill)
        full = self.snapshot(role)
        self.assertEqual(await self.rpc(peer, 'finish_task', tid, back=back),
                         [False, 119, {'task_no': row['no']}, tid.encode()])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, row['no']), tid)
        self.assertTrue(peer.props[chapter.TASKS][tid][rules.EVENT])
        self.assertNotIn(row['no'], peer.props[chapter.FINISHED])
        self.assertEqual(self.snapshot(role)[equipment.BAG], full[equipment.BAG])
        gold = full['base'].get('gold', 0)
        self.assertEqual(self.base(role).get('gold', 0), gold)
        for no in (filler, second):
            key = next(k for k, item in item_entries(full[equipment.BAG]) if item['No'] == no)
            self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', key, back='rpc_stuff_operation_back'),
                             [3, 0, {}])
            if no == filler:
                one_slot = self.snapshot(role)
                self.assertEqual(await self.rpc(peer, 'finish_task', tid, back=back),
                                 [False, 119, {'task_no': row['no']}, tid.encode()])
                for root in (equipment.BAG, chapter.TASKS, chapter.FINISHED, 'base'):
                    self.assertEqual(self.snapshot(role)[root], one_slot[root])
        await self.finish(peer, tid)
        self.assertNotIn(tid, peer.props[chapter.TASKS])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertTrue(peer.props[chapter.FINISHED][row['no']])
        self.assertNotIn(tid, peer.props[chapter.TASKS])
        self.assertEqual(self.base(role)['gold'], gold + row['gold'])
        granted = Counter(item['No'] for _, item in item_entries(self.snapshot(role)[equipment.BAG])
                          if item['No'] != filler)
        self.assertEqual(granted, Counter(row['reward_stuff_by_school_no'][0]))
        self.assertTrue(self.active(role, row['post_task'][0]))

    async def test_old_checkpoint_at_a_guide_junction_resumes_without_payout(self):
        peer, role = await self.new_peer(0, level=11, school=1)
        done = jinling_trial.history(self.tw, 1)
        parent, = story_engine.next_candidates(self.tw, 1, done, level=11)
        row = self.tw.get('tasks', parent)
        done.add(parent)

        def place(data):
            data[chapter.TASKS].clear()
            data[chapter.FINISHED] = dict.fromkeys(done, True)

        await self.edit(role, place)
        await self.arrive(peer, role, row['target_space'], row['target_position'])
        await self.edit(role, place)
        old = self.base(role)
        await self.restart()
        peer, role = await self.resume(0)
        await self.arrive(peer, role, row['target_space'], row['target_position'])
        await peer.call('loading_completed', {})
        successor, = [n for n in row['post_task'] if self.tw.get('tasks', n).get('chapter_no')]
        await peer.wait_for(lambda: any(t['No'] == successor for _, t in chapter.instances(
            peer.props[chapter.TASKS])), desc='chapter successor')
        self.assertEqual(set(peer.props[chapter.FINISHED]), done)
        self.assertEqual((self.base(role)['exp'], self.base(role).get('gold')), (old['exp'], old.get('gold')))
        self.assertEqual(self.active(role, successor), peer.props[chapter.TASKS][chapter.CURRENT][-1].decode())

    async def test_world_guide_keeps_non_contiguous_steps_and_pays_once(self):
        peer, role = await self.new_peer(0, level=40, school=1)
        steps = guide.chain(self.tw)
        start = self.tw.get('tasks', steps[0])
        scene = start['task_npc_world']
        point, = story_engine.npc_points(self.tw, scene, start['finish_npc_no'])
        await self.arrive(peer, role, scene, point)
        await peer.call('rpc_bigjianghu_enter_space', scene)
        await peer.wait_for(lambda: any(t['No'] == steps[0] for _, t in chapter.instances(
            peer.props[chapter.TASKS])), desc='world guide')
        before = self.base(role).get('gold', 0)
        for no in steps:
            row = self.tw.get('tasks', no)
            tid = self.active(role, no)
            if row.get('target_position'):
                await self.move_to(role, row['target_position'])
                await self.objective(peer, tid, 'finish_task_position', rules.DESTINATION)
                await self.restart()
                peer, role = await self.resume(0)
                await self.arrive(peer, role, scene, row['target_position'])
                self.assertEqual(self.active(role, no), tid)
                self.assertTrue(peer.props[chapter.TASKS][tid][rules.DESTINATION])
            else:
                await self.objective(peer, tid, 'finish_npc_dialog', rules.DIALOG)
            await self.finish(peer, tid)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertTrue(set(steps) <= peer.props[chapter.FINISHED].keys())
        reward = self.tw.get('rewards', self.tw.get('tasks', steps[-1])['reward_table_no'])
        self.assertEqual(self.base(role)['gold'], before + reward['gold'][0])
        for item, low, high in reward['fixed_stuff']:
            self.assertEqual(low, high)
            self.assertEqual(self.item_count(role, item), low)

    async def test_island_prefix_and_school_ring_survive_together(self):
        opening = island_story.route(self.tw, island_story.SCHOOL)
        last = opening[-1]
        peer, role = await self.checkpoint(island_story.SCHOOL, last, 40)
        row = self.tw.get('tasks', last)
        point, = story_engine.npc_points(self.tw, row['task_npc_world'], row['finish_npc_no'])
        await self.arrive(peer, role, row['task_npc_world'], point)
        tid = self.active(role, last)
        await self.objective(peer, tid, 'finish_npc_dialog', rules.DIALOG)
        loop = cycles.school_loops(self.tw)[island_story.SCHOOL]
        ring = str(loop)
        candidate = self.snapshot(role)[cycles.CYCLED][ring]['random_list'][0]
        self.assertIn(candidate, cycles._sequences(self.tw, loop))
        self.assertEqual(await self.rpc(peer, 'start_to_play_cycled_task', loop, candidate,
                                        back='start_to_play_back'), [True, 0])
        active = self.snapshot(role)[chapter.TASKS][ring]
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[chapter.TASKS][ring], active)
        self.assertEqual(self.active(role, last), tid)
        self.assertTrue(set(opening[:-1]) <= peer.props[chapter.FINISHED].keys())
        await self.arrive(peer, role, row['task_npc_world'], point)
        self.assertEqual(await self.rpc(peer, 'finish_task', tid, back='task_play_finish_animation'),
                         [{'task_no': last}])
        await self.objective(peer, tid, 'finish_task_animation', rules.CUTSCENE)
        await self.finish(peer, tid)
        self.assertTrue(set(opening) <= peer.props[chapter.FINISHED].keys())
        self.assertEqual(self.snapshot(role)[chapter.TASKS][ring], active)
        self.assertNotIn(active['No'], peer.props[chapter.FINISHED])
        self.assertEqual(self.item_count(role, row['reward_stuffs_no'][0]), row['reward_stuffs_num'][0])
