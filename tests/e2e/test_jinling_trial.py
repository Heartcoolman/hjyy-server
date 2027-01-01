import asyncio
from dataclasses import replace

from hjyy.services import coach
from . import test_wave_p4
from .chapter_case import ChapterCase


class JinlingTrial(ChapterCase):
    request = test_wave_p4.WaveP4.request

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, spaceno=7, runtime=self.root / 'catalog-fresh-1234abcd',
                              jinling_trial=True, auto_chapter=True, catalog_items=True)

    async def test_local_yuanbao_packs_sync_once_and_persist(self):
        from unittest.mock import patch
        await self.start()
        async with self.client() as c:
            await self.enter(c)
            old = c.properties['base'].get('diamond', 0)
            amount = old
            for i, (pack, bonus) in enumerate(((60, 4), (300, 26), (900, 80), (1780, 168),
                                              (2980, 288), (5980, 588))):
                pid = f'h42hmt.{pack}yuanbao'.encode()
                with patch('hjyy.services.trial_charge.clock', return_value=1000 + i * 4):
                    info = await self.request(c, 'rpc_get_privateparam', pid)
                    self.assertEqual(info['rpc_charge'], [b'charge', 0, {'product_id': pid}])
                    amount += pack + bonus
                    self.assertEqual(c.properties['base']['diamond'], amount)
                    again = await self.request(c, 'rpc_get_privateparam', pid)
                    self.assertNotEqual(again['rpc_charge'][1], 0)
                    self.assertEqual(c.properties['base']['diamond'], amount)
            self.assertNotIn('trial_charge_ts', c.properties)
        await self.wait_empty()
        async with self.client() as c:
            await self.enter(c)
            with patch('hjyy.services.trial_charge.clock', return_value=1021):
                info = await self.request(c, 'rpc_get_privateparam', b'h42hmt.5980yuanbao')
                self.assertNotEqual(info['rpc_charge'][1], 0)
            for pid in (b'h42hmt.yueka', b'h42hmt.60yuanbao_gift', b'h42hmt.600000yuanbao', b'\xff', 60):
                info = await self.request(c, 'rpc_get_privateparam', pid)
                self.assertEqual(info['rpc_charge'], [b'privateparam', 259180, {}])
            self.assertEqual(c.properties['base']['diamond'], amount)

    async def test_create_first_goal_and_resume(self):
        await self.start()
        async with self.client() as c:
            await self.enter(c)
            self.assertEqual(c.map_no, 7)
            self.assertEqual(c.properties['base']['level'], 11)
            tid = self.tid(c, 6020)
            await self.request(c, 'loading_completed', {})
            await self.admin.execute('@tp task', guid=c.entity.guid)
            await self.request(c, 'finish_task_position', tid)
            await self.request(c, 'finish_task', tid)
            follow = self.tid(c, 2730)
        await self.wait_empty()
        async with self.client() as c:
            await self.enter(c)
            self.assertEqual(self.tid(c, 2730), follow)
            self.assertEqual(c.map_no, 7)

    async def test_visit_all_world_map_destinations_at_trial_level(self):
        await self.start()
        async with self.client() as c:
            await self.enter(c)
            await self.request(c, 'loading_completed', {})
            for scene in (11, 10, 8, 17, 12, 5, 21, 24, 23, 28, 30, 34, 37, 35, 41, 43, 46, 47, 7):
                with self.subTest(scene=scene):
                    point = coach.coaches(self.world.tw, scene)[0]['position']
                    await self.request(c, 'apply_enter_space', scene, b'', dict(position=list(point)))
                    self.assertEqual(c.map_no, scene)
                    await c.send(c.movement(*c.xyz, yaw=c.yaw, speed=0))
                    await self.request(c, 'loading_completed', {})
                    self.assertFalse(self.world.players[c.entity.guid].pending)

    async def test_early_hand_in_waits_for_valid_ground_sample(self):
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            await self.request(c, 'loading_completed', {})
            tid = self.tid(c, 6020)
            await self.admin.execute('@tp task', guid=c.entity.guid)
            await self.request(c)
            await asyncio.sleep(player.travel.limits.burst / c.properties['move_data']['speed'])
            await c.send(c.movement(-971.37744, -3.68362, 269.98685, yaw=-1.67, speed=0))
            await self.request(c, 'finish_task_position', tid)
            self.assertEqual(self.server.counters['rejected_moves'], 0)
            early = await self.request(c, 'finish_task', tid)
            self.assertNotIn('finish_task_back', early)
            self.assertEqual(self.tid(c, 6020), tid)
            await asyncio.sleep(.25)
            await c.send(c.movement(-972.84631, -3.68362, 269.83594, yaw=-1.67, speed=0))
            replies = await self.request(c)
            self.assertEqual(replies['finish_task_back'][:2], [1, 0])
            self.tid(c, 2730)

    async def test_early_hand_in_expires_without_movement(self):
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            await self.request(c, 'loading_completed', {})
            tid = self.tid(c, 6020)
            await self.admin.execute('@tp task', guid=c.entity.guid)
            await self.request(c)
            await asyncio.sleep(player.travel.limits.burst / c.properties['move_data']['speed'])
            await c.send(c.movement(-971.37744, -3.68362, 269.98685, yaw=-1.67, speed=0))
            await self.request(c, 'finish_task_position', tid)
            await self.request(c, 'finish_task', tid)
            self.assertIsNotNone(player.task_arrival)
            async with asyncio.timeout(3):
                while player.task_arrival:
                    await asyncio.sleep(.05)
            replies = await self.request(c)
            self.assertEqual(replies['finish_task_back'][:2], [0, 26])
            self.assertEqual(self.tid(c, 6020), tid)
