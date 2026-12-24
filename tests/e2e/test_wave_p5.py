"""Wave P5 handlers on temporary, local-only sessions."""
import math
from dataclasses import replace

from hjyy.services.console import Console
from hjyy.sync.schema import View
from . import test_wave_p4 as wave_p4
from .world_case import WorldCase

# spaces.s8.transportation_npc[4], the row next to the 观梦 task.
YUNMENG_COACH = (287.1901, -115.23729705810547, 125.5141)
YUNMENG_YAW = 0.2327


class Coach(WorldCase):
    share = False
    request, ready = wave_p4.WaveP4.request, wave_p4.WaveP4.ready

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def to_jiangnan(self, client):
        player = await self.ready(client, 1)
        await Console(self.world, test_balances=True).execute('@map 5', guid=player.actor.guid)
        await self.request(client)
        await self.arrived(client)
        self.assertEqual(player.actor.body.spaceno, 5)
        return player

    def coach_point(self, radius=1.5):
        x, y, z = YUNMENG_COACH
        return [x + math.sin(YUNMENG_YAW) * radius, y, z + math.cos(YUNMENG_YAW) * radius]

    async def travel(self, client, spaceno, position=None):
        cntl = dict(call_from_client=True, not_has_map_change=True)
        if position is not None:
            cntl['position'] = position
        return await self.request(client, 'apply_enter_space', spaceno, b'', cntl)

    async def test_coach_moves_between_open_world_maps(self):
        await self.start()
        async with self.client() as client:
            player = await self.to_jiangnan(client)
            target = self.coach_point()
            replies = await self.travel(client, 8, target)
            self.assertNotIn('rpc_enter_space_back', replies)
            self.assertEqual(replies['on_teleport_in'][0], 8)
            self.assertEqual(player.actor.body.spaceno, 8)
            for got, want in zip(player.actor.body.position, target):
                self.assertAlmostEqual(got, want, places=3)

    async def test_coach_refuses_points_away_from_a_coach_and_unknown_maps(self):
        await self.start()
        async with self.client() as client:
            player = await self.to_jiangnan(client)
            far = [YUNMENG_COACH[0] + 60, YUNMENG_COACH[1], YUNMENG_COACH[2]]
            replies = await self.travel(client, 8, far)
            self.assertEqual(replies['rpc_enter_space_back'], [8, 10400, {}])
            self.assertEqual(player.actor.body.spaceno, 5)
            # The same map is not a trip.
            replies = await self.travel(client, 5)
            self.assertEqual(replies['rpc_enter_space_back'], [5, 10400, {}])
            self.assertEqual(player.actor.body.spaceno, 5)

    async def test_coach_without_position_lands_on_the_entrance(self):
        await self.start()
        async with self.client() as client:
            player = await self.to_jiangnan(client)
            await self.travel(client, 8)
            entrance = self.world.tw.get('scene_info', 8)['entrance']
            self.assertEqual(player.actor.body.spaceno, 8)
            for got, want in zip(player.actor.body.position, entrance):
                self.assertAlmostEqual(got, want, places=3)
            self.assertEqual(player.actor.properties.snapshot_root('base', View.OWNER)['level'], 64)
