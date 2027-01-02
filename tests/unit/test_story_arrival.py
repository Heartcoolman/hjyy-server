"""TW map changes, island continuation and answer-panel input boundaries."""
import asyncio
import math
import time
import unittest

from hjyy.services import chapter
from tests.unit.test_generic_main_story import GenericStoryLive, ancestor_done


class AnswerPanel(unittest.TestCase):
    def test_normal_question_uses_fraction_of_correct_answers(self):
        for ratio in (0, 0.0, 1 / 3, 1, 1.0):
            self.assertTrue(chapter.valid_answer_percent(ratio))
        for invalid in (True, False, '1', None, -0.01, 1.01, 100, math.inf, -math.inf, math.nan):
            self.assertFalse(chapter.valid_answer_percent(invalid), invalid)


class StoryArrival(GenericStoryLive):
    async def test_canghai_saved_progress_resumes_after_load_and_landing(self):
        await self.start()
        done = ancestor_done(self.world.tw, 6, 15410)
        client, player = await self.enter_school(6, prepared_done=done)
        async with player.lock:
            await self.world.visits.leave_ship(player)
        await self.sample(player)
        await client.call('loading_completed', {})
        await self.barrier(client)
        self.assertFalse(self.props(player)['tasks'])
        await self.sample(player)
        tid = self.active_tid_for(player, 15411)
        self.assertIsNotNone(tid)
        self.assertEqual(client.properties[chapter.TASKS][tid]['No'], 15411)
        await self.sample(player)
        self.assertEqual(self.props(player)['tasks'][chapter.CURRENT], tid)
        self.assertEqual(self.props(player)['done'], done)

    async def finish_into_instance(self):
        await self.start()
        done = ancestor_done(self.world.tw, 6, 15417) - {15417}
        client, player = await self.enter_school(6)
        await self.set_done(player, done, active_no=15417)
        await self.complete_objectives(player, 15417)
        tid = self.active_tid_for(player, 15417)
        await self.call_rpc(client, 'finish_task', tid.encode())
        await self.barrier(client)
        self.assertTrue(player.pending)
        self.assertEqual(player.actor.body.spaceno, 15111)
        self.assertIn(15417, self.props(player)['done'])
        self.assertNotIn(15417, client.properties[chapter.FINISHED])
        self.assertNotIn('finish_task_back', self._inboxes[player.actor.guid][1])
        return client, player, tid

    async def test_transfer_defers_finish_until_valid_position(self):
        client, player, tid = await self.finish_into_instance()
        deadline = player.arrival_deadline
        self.assertGreater(deadline, time.monotonic())
        receipt = player.pending_finish[0]
        self.assertIn(receipt, await self.server.db.pending(receipt.entity))
        await client.call('loading_completed', {})
        pos = player.actor.body.position
        for bad_yaw in (7.0, -7.0):
            await client.send(client.movement(*pos, yaw=bad_yaw, speed=0))
        await self.barrier(client)
        self.assertEqual(player.actor.body.position, pos)
        self.assertEqual(player.arrival_deadline, deadline)
        self.assertNotIn(15417, client.properties[chapter.FINISHED])
        self.assertNotIn('finish_task_back', self._inboxes[player.actor.guid][1])
        await self.sample(player)
        self.assertIsNone(player.pending_finish)
        self.assertNotIn(receipt, await self.server.db.pending(receipt.entity))
        self.assertEqual(await self.rpc_inbox(client, 'finish_task_back'),
                         [1, 0, {'task_no': 15417}, tid.encode()])
        follow = self.active_tid_for(player, 15418)
        self.assertEqual(client.properties[chapter.TASKS][follow]['No'], 15418)
        await self.sample(player)
        self.assertFalse(self._inboxes[player.actor.guid][1]['finish_task_back'])

    async def test_load_failure_delivers_committed_finish_once_on_home_arrival(self):
        client, player, tid = await self.finish_into_instance()
        await client.call('space_force_enter_space')
        await self.barrier(client)
        self.assertTrue(player.pending)
        self.assertEqual(player.actor.body.spaceno, self.world.visits.home)
        self.assertNotIn(15417, client.properties[chapter.FINISHED])
        await self.sample(player)
        self.assertEqual(await self.rpc_inbox(client, 'finish_task_back'),
                         [1, 0, {'task_no': 15417}, tid.encode()])
        self.assertEqual(client.properties[chapter.FINISHED][15417], 1)
        self.assertIsNotNone(self.active_tid_for(player, 15418))

    async def test_instance_uses_read_only_scene_and_defers_monsters(self):
        await self.start()
        world = self.world
        rows = world.tables.rows
        done = ancestor_done(world.tw, 3, 2390) - {2390}
        client, player = await self.enter_school(3)
        await self.set_done(player, done, active_no=2390, level=39)
        tid = self.active_tid_for(player, 2390)
        await self.call_rpc(client, 'try_transfer_to_task_inst', tid.encode())
        await self.barrier(client)
        self.assertTrue(player.pending)
        self.assertEqual(player.actor.body.spaceno, 19291)
        self.assertFalse(player.view.private_monsters)
        self.assertEqual(player.travel.limits, world.limits)
        self.assertIs(world.tables.rows, rows)
        self.assertNotIn(19291, rows['scenes'])
        self.assertNotIn(19291, rows['movement'])
        self.assertNotIn(19291, world.visits.routes(world.tables))
        scene = world.visits.scene(19291)
        self.assertEqual(scene['spawn'], world.tw.get('scene_info', 19291)['entrance'])
        with self.assertRaises(TypeError):
            scene['enter'] = 0
        await self.sample(player)
        async with asyncio.timeout(3):
            while not player.view.private_monsters:
                await asyncio.sleep(0.01)
        self.assertEqual({k[0] for k in player.view.private_monsters}, {tid})
        self.assertIs(world.tables.rows, rows)
