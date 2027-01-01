"""Wave P5 handlers on temporary, local-only sessions."""
import math
import unittest
from dataclasses import replace
from unittest.mock import patch

from hjyy.services.console import Console
from hjyy.sync.schema import View
from . import test_wave_p4 as wave_p4
from .world_case import WorldCase

# spaces.s8.transportation_npc[4], the row next to the 观梦 task.
YUNMENG_COACH = (287.1901, -115.23729705810547, 125.5141)
YUNMENG_YAW = 0.2327


class CoachHelpers(WorldCase):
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


class Coach(CoachHelpers):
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

    async def test_coach_reaches_every_open_world_map_with_coaches(self):
        await self.start()
        from hjyy.services import coach
        tw = self.world.tw
        maps = [n for n in tw.rows['scene_info'] if coach.supported(tw, n)]
        self.assertIn(230018, maps)
        for number in maps:
            # A walk target next to nothing, and the first coach itself.
            for position in (None, [1.0, 2.0, 3.0], list(coach.coaches(tw, number)[0]['position'])):
                xyz, yaw = coach.landing(tw, number, position)
                self.assertEqual((len(xyz), isinstance(yaw, float)), (3, True), number)

    async def test_coach_refuses_the_current_map(self):
        await self.start()
        async with self.client() as client:
            player = await self.to_jiangnan(client)
            # The same map is not a trip.
            replies = await self.travel(client, 5)
            self.assertEqual(replies['rpc_enter_space_back'], [5, 10400, {}])
            self.assertEqual(player.actor.body.spaceno, 5)

    async def test_coach_away_from_a_coach_lands_on_the_entrance(self):
        await self.start()
        async with self.client() as client:
            player = await self.to_jiangnan(client)
            far = [YUNMENG_COACH[0] + 60, YUNMENG_COACH[1], YUNMENG_COACH[2]]
            await self.travel(client, 8, far)
            self.assertEqual(player.actor.body.spaceno, 8)
            # An explicit walk target now selects the nearest coach, s8[4].
            for got, want in zip(player.actor.body.position, self.coach_point()):
                self.assertAlmostEqual(got, want, places=3)
            self.assertEqual(player.actor.properties.snapshot_root('base', View.OWNER)['level'], 64)


class RankSwitch(WorldCase):
    share = False

    async def hotfixes(self):
        await self.start()
        async with self.client() as client:
            await client.login(self.config.users[0])
            return client.hotfixes

    async def test_login_hotfix_moves_rank_boards_onto_this_server(self):
        self.config = replace(self.config, catalog_items=True)
        [item] = await self.hotfixes()
        content = item['content'].decode() if isinstance(item['content'], bytes) else item['content']
        self.assertEqual(item['version'], 6)
        # Run the pushed text against a stand-in of config/client.py.
        import sys, types
        config, client = types.ModuleType('config'), types.ModuleType('config.client')
        config.client = client
        client.ENABLE_RANK_UWSGI_WHOLE = client.ENABLE_RANK_UWSGI = True
        with patch.dict(sys.modules, {'config': config, 'config.client': client}):
            exec(compile(content, 'hotfix', 'exec'), {})
        self.assertIs(client.ENABLE_RANK_UWSGI_WHOLE, False)
        self.assertIs(client.ENABLE_RANK_UWSGI, False)

    async def test_no_hotfix_without_the_local_rank_routes(self):
        self.assertEqual(await self.hotfixes(), [])


class Entrances(CoachHelpers):
    def visible(self, player):
        rows = self.world.candidates(player.actor.body.spaceno, viewer=player)
        return {actor.template for actor in rows.values()}

    async def test_lesson_teacher_and_dungeon_keepers_stand_on_their_points(self):
        await self.start()
        async with self.client() as client:
            player = await self.to_jiangnan(client)
            self.assertLessEqual({406006, 406007}, self.visible(player))
            await self.travel(client, 8, self.coach_point())
            await self.arrived(client)
            self.assertIn(2034, self.visible(player))
            self.assertNotIn(406007, self.visible(player))
        from hjyy.services import entrance_npcs
        for scene in self.world.entrance_npcs:
            for serial, row, npc in entrance_npcs.placements(self.world.scenes, scene):
                self.assertEqual(row['serial_id'], serial)
                self.assertEqual(row['npc_no'], npc['npc_id'])


class EntranceRefusal(WorldCase):
    share = False

    async def test_changed_button_is_not_placed(self):
        await self.start()
        from hjyy.services import entrance_npcs
        from hjyy.services.tables import TableError
        with self.assertRaises(TableError):
            entrance_npcs.verify(self.world.scenes, 8, 2, 2034, entrance_npcs.LESSON, (9,))


class Xingdang(CoachHelpers):
    async def stand_at(self, client, player, xyz):
        client.xyz = tuple(map(float, xyz))
        async with player.lock:
            await self.world.transform_locked(player, client.xyz, 0.0, source='marker')
        await self.request(client)

    async def money(self, client, player, currency, amount):
        await Console(self.world, test_balances=True).execute(
            f'@fixture {currency} {amount}', guid=player.actor.guid)
        await self.request(client)

    def view(self, player, root):
        return player.actor.properties.snapshot_root(root, View.OWNER)

    async def test_daily_divination_draws_once_per_teller_and_pays_on_accept(self):
        await self.start()
        async with self.client() as client:
            player = await self.to_jiangnan(client)
            replies = await self.request(client, 'fuyuan_divine', 18010, 0)
            self.assertEqual(replies['rpc_fuyuan_divine'], [115006, []])  # not at the teller
            row = self.world.tw.get('fuyuan_draw_param', 1)
            where = row['position'][list(row['npc_id']).index(18010)]
            await self.stand_at(client, player, where)
            replies = await self.request(client, 'fuyuan_divine', 18010, 0)
            self.assertEqual(replies['rpc_fuyuan_divine'], [22, []])  # no 铜钱
            await self.money(client, player, 'gold', 30000)
            gold = self.view(player, 'base')['gold']
            replies = await self.request(client, 'fuyuan_divine', 18010, 0)
            code, [number] = replies['rpc_fuyuan_divine']
            self.assertEqual(code, 0)
            self.assertEqual(self.view(player, 'base')['gold'], gold - 10000)
            self.assertEqual(self.view(player, 'fuyuan_data')['last_divine'], number)
            self.assertEqual(self.view(player, 'fuyuan_data')['npcs'], {18010: 1})
            replies = await self.request(client, 'fuyuan_divine', 18010, 0)
            self.assertEqual(replies['rpc_fuyuan_divine'], [115007, []])
            exp = self.view(player, 'base').get('exp', 0)
            replies = await self.request(client, 'fuyuan_divine_accept')
            self.assertEqual(replies['rpc_fuyuan_divine_accept'], [0, [number]])
            self.assertEqual(self.view(player, 'fuyuan_data')['today_divine'], number)
            self.assertGreater(self.view(player, 'base')['exp'], exp)
            self.assertEqual(self.view(player, 'day_play')['play_liveness'][65], 5)
            replies = await self.request(client, 'fuyuan_divine_accept')
            self.assertEqual(replies['rpc_fuyuan_divine_accept'], [115009, []])

    async def test_identity_choice_switch_costs_and_weekly_cooldown(self):
        await self.start()
        async with self.client() as client:
            player = await self.to_jiangnan(client)
            replies = await self.request(client, 'new_identity_confirm_identity', 2, 0)
            self.assertEqual(replies['new_identity_do_event'][0], dict(error=0, event=1, data={}))
            state = self.view(player, 'identity')
            self.assertEqual((state['new_identity'], state['history_new_identity'],
                              state['version_two_switch_times'], state['new_identity_change_cd'],
                              state['new_identity_jingli']), (2, [2], 1, 0, 700))
            self.assertEqual((state['grave_robber_level'], state['new_identity_level']), (1, 0))
            replies = await self.request(client, 'identity_get_all_count')
            [event] = replies['identity_do_event']
            self.assertEqual((event['event'], event['errcode']), (8, 1))
            self.assertEqual(event['data']['count_info'], {1: 0, 2: 1, 3: 0, 4: 0})
            # A never-tried 行当 costs 2000 银两.
            replies = await self.request(client, 'new_identity_confirm_identity', 3, 0)
            self.assertEqual(replies['new_identity_do_event'][0]['error'], 152206)
            replies = await self.request(client, 'new_identity_confirm_identity', 3, 1)
            self.assertEqual(replies['new_identity_do_event'][0]['error'], 152207)
            await self.money(client, player, 'silver', 2500)
            silver = self.view(player, 'base')['silver']
            replies = await self.request(client, 'new_identity_confirm_identity', 3, 1)
            self.assertEqual(replies['new_identity_do_event'][0]['error'], 0)
            self.assertEqual(self.view(player, 'base')['silver'], silver - 2000)
            self.assertGreater(self.view(player, 'identity')['new_identity_change_cd'], 0)
            replies = await self.request(client, 'new_identity_confirm_identity', 2, 2)
            self.assertEqual(replies['new_identity_do_event'][0]['error'], 152205)


class XingdangRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from hjyy.services.tw_data import TwData
        cls.tw = TwData.load()

    def test_return_to_a_tried_identity_needs_the_document_and_cooldown_ends_monday(self):
        from hjyy.services import new_identity
        from hjyy.sync.xingdang import initialize
        data = dict(base=dict(level=30, silver=0), normal_stuffs_data={'capacity': 40})
        initialize(data, self.tw, now=1_798_000_000)
        state = data['identity']
        state.update(new_identity=3, history_new_identity=[2, 3], version_two_switch_times=2)
        self.assertEqual(new_identity.switch_type(state, 2), 2)
        self.assertEqual(new_identity.confirm(data, self.tw, 2, 2, 1_798_000_000), 152208)
        monday = new_identity.next_week(self.tw, 1_798_000_000)
        self.assertGreater(monday, 1_798_000_000)
        self.assertLessEqual(monday - 1_798_000_000, 7 * 86400)
        state['new_identity_change_cd'] = monday
        new_identity.expire(state, monday - 1)
        self.assertEqual(state['new_identity_change_cd'], monday)
        new_identity.expire(state, monday)
        self.assertEqual(state['new_identity_change_cd'], 0)
        data['base']['level'] = 29
        self.assertEqual(new_identity.confirm(data, self.tw, 1, 1, monday), 136173)

    def test_draw_pool_respects_level_weekday_and_type_weights(self):
        from hjyy.services import fuyuan
        rows = self.tw.rows['fuyuan_divine_settings']
        for level, weekday, kind in ((30, 1, 0), (69, 7, 3), (64, 3, 1)):
            pool = fuyuan.candidates(self.tw, level, weekday, kind)
            self.assertTrue(pool)
            for number, weight in pool:
                row = rows[number]
                self.assertTrue(row['level'][0] <= level <= row['level'][1])
                self.assertIn(weekday, row.get('day', (weekday,)))
                self.assertGreater(weight, 0)
        self.assertEqual(fuyuan.price(self.tw, 0, 0), 10000)
        self.assertEqual(fuyuan.price(self.tw, 1, 99), 200000)
