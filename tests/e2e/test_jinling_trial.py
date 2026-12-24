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
