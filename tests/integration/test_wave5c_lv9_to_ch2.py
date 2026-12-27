"""TW 63.1.1.79 server-only draft. All five presets and a custom Mingge path."""
from tests.integration.pure_solo import ShaolinJourney


class MinggeBridge(ShaolinJourney):
    async def journey(self, preset, idx, *, custom=False):
        await self.boot(create=True)
        await self.opening()
        await self.mingge(preset, idx, custom=custom)
        if preset == 1:
            await self.restart()
            for expected in (2730, 2877, 2899):
                tid, no = self.active()
                self.assertEqual(no, expected)
                await self.finish(tid)
            self.assertEqual(self.tw.get('tasks', self.active()[1])['chapter_no'], 2)
            await self.restart()
        await self.stop()

    async def test_hero_to_chapter_two(self):
        await self.journey(1, 178)

    async def test_enchantress(self):
        await self.journey(2, 179)

    async def test_champion(self):
        await self.journey(3, 181)

    async def test_hermit(self):
        await self.journey(4, 182)

    async def test_custom_hermit_peaceful_branch(self):
        await self.journey(4, 182, custom=True)

    async def test_scholar(self):
        await self.journey(5, 180)
