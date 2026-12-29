"""论剑 score, honour and duel rewards, plus the sect gongfa reward. server-only draft.

Rows are locked TW 63.1.1.79 tables; expected scores are worked from
LunjianProp.set_lunjian_score:80. The forfeit case patches SERVER_DRAFT_POLICY.
"""
import asyncio
from collections import ChainMap
from dataclasses import replace
from datetime import datetime
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import draft_policy, lunjian as rules, lunjian_battle as arena
from hjyy.services import lunjian_match as queue, zongmen, zongmen_buildings, zongmen_tasks
from hjyy.services.console import Console
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG
from hjyy.sync.lunjian import ARENA, ROOT, blank, initialize
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from hjyy.sync.zongmen import OBJ, ROOT as SECT, TASK_FIELD
from tests.e2e.world_case import WorldCase
from tests.unit import test_lunjian_p4f as p4f


def tw_time(*args):
    return datetime(*args, tzinfo=rules.TW).timestamp()


def forfeit_policy():
    document = json.loads(draft_policy.PATH.read_bytes())
    document['lunjian']['disconnect'] = 'forfeit'
    return patch.object(draft_policy, 'load', return_value=draft_policy.parse(document))


def held(state, number):
    return sum(item['wrap_count'] for _, item in item_entries(state[NORMAL_BAG])
               if item['No'] == number)


class ScoreRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_elo_uses_the_own_band_and_clamps(self):
        score = lambda own, other, won: rules.new_score(self.tw, own, other, won)
        self.assertEqual((score(1000, 1000, True), score(1000, 1000, False)), (1012, 994))
        # 999 is band 2 (K 32, K_lose 10) while 1000 is band 3 (24, 12).
        self.assertEqual((score(999, 999, True), score(999, 999, False)), (1015, 994))
        self.assertEqual((score(1012, 994, False), score(994, 1012, True)), (1005, 1010))
        self.assertEqual((score(2999, 2999, True), score(0, 0, False)), (3000, 0))

    def test_derived_fields_school_counter_and_first_tiers(self):
        root = blank()
        rules.settle_score(root, self.tw, 1000, True)
        self.assertEqual((root['score'], root['delta_score'], root['score_level'],
                          root['is_score_level_up']),
                         (1012, 12, 2, True))
        rules.settle_score(root, self.tw, 1012, True)
        self.assertFalse(root['is_score_level_up'])
        rules.record_school(root, 3, True)
        rules.record_school(root, 3, False)
        rules.record_school(root, 11, True)
        self.assertEqual(root['win_3'], {'total': 2, 'win': 1})
        self.assertNotIn('win_11', root)
        self.assertEqual(rules.pending_first_rewards(self.tw, root), [(2, 46017)])
        root['score_level_reward'][2] = 1
        self.assertEqual(rules.pending_first_rewards(self.tw, root), [])

    def test_honour_cap_clears_on_monday_five(self):
        arena_root = initialize({}, self.tw)[ARENA]
        saturday = tw_time(2026, 12, 26, 12)
        self.assertEqual(rules.add_arena_score(arena_root, self.tw, 10, saturday), 10)
        self.assertEqual(arena_root['arena_score_refresh_time'], tw_time(2026, 12, 28, 5))
        arena_root['lunjian_week_arena_score'] = 495
        monday_early = tw_time(2026, 12, 28, 4, 59)
        self.assertEqual(rules.add_arena_score(arena_root, self.tw, 10, monday_early), 5)
        self.assertEqual(rules.add_arena_score(arena_root, self.tw, 10, monday_early), 0)
        self.assertEqual(rules.add_arena_score(arena_root, self.tw, 1, tw_time(2026, 12, 28, 5, 1)), 1)
        self.assertEqual((arena_root['arena_score'], arena_root['lunjian_week_arena_score']),
                         (16, 1))

    def test_daily_gift_restarts_at_five(self):
        root = dict(blank(), day_finish_num=3, has_reward=1,
                    last_finish_time=int(tw_time(2026, 12, 24, 6)))
        rules.refresh_day(root, self.tw, tw_time(2026, 12, 25, 4, 59))
        self.assertEqual((root['day_finish_num'], root['has_reward']), (3, 1))
        rules.refresh_day(root, self.tw, tw_time(2026, 12, 25, 5))
        self.assertEqual((root['day_finish_num'], root['has_reward']), (0, 0))

    def test_match_rewards_below_level_120(self):
        for number in (46371, 46372):
            for level in (19, 69, 119):
                self.assertEqual(queue.match_reward(self.tw, number, level),
                                 ({3118022: 1}, [2021]))

    def test_full_bag_skips_each_reward_whole_and_retries_the_first_tier(self):
        items = NormalItems.load(self.tw)
        data = initialize(dict(base=dict(level=19)), self.tw)
        items.initialize(data)
        data[ROOT]['score'] = 1012
        for index in range(1, data[NORMAL_BAG]['capacity'] + 1):
            data[NORMAL_BAG][f'{index:024x}'] = {'No': 3171046, 'wrap_count': 999, 'index': index}
        world = SimpleNamespace(tw=self.tw)
        before = dict(data[NORMAL_BAG])
        self.assertEqual(queue.grant_duel_rewards(world, data, True),
                         ([], ['reward_exp_unverified', 'match_reward_refused',
                               'first_reward_refused']))
        # The tier row also pays gold; nothing of a refused row is applied.
        self.assertEqual((data[NORMAL_BAG], data['base'].get('gold', 0)), (before, 0))
        self.assertEqual(data[ROOT]['score_level_reward'], {})
        for key in list(data[NORMAL_BAG]):
            if key != 'capacity':
                del data[NORMAL_BAG][key]
        first, gaps = queue.grant_duel_rewards(world, data, False)
        self.assertEqual((first, gaps), ([46017], ['reward_exp_unverified']))
        self.assertEqual((held(data, 3118022), held(data, 302004), data['base']['gold']),
                         (1, 10, 50000))
        self.assertEqual(data[ROOT]['score_level_reward'], {2: 1})

    def test_new_fields_are_owner_only_and_declared(self):
        verify_permissions(CATALOG)
        data = initialize({}, self.tw)
        for key in (ROOT, ARENA):
            CATALOG.children[key].validate(data[key])
            self.assertEqual(CATALOG.children[key].project(data[key], View.OBSERVER), {}, key)
        self.assertEqual(CATALOG.children[ROOT].project(data[ROOT], View.OWNER)['score_level'], 1)

    def test_server_shutdown_and_unstarted_duels_are_never_forfeits(self):
        def run(state, stopping):
            gaps = SimpleNamespace(record=lambda *args, **kwargs: None)
            world = SimpleNamespace(tw=self.tw, app=SimpleNamespace(
                gaps=gaps, _stopping=SimpleNamespace(is_set=lambda: stopping)))
            sides = {n: arena.Side(n, bytes([n]), None, (), 0, 0) for n in (1, 2)}
            battle = arena.Battle('x', 1005, b'', 0.0, sides, 0.0, state=state)
            arena.disconnected(world, battle, sides[1])
            return battle.state, battle.winner, sides[1].gone

        with forfeit_policy():
            self.assertEqual(run(arena.FIGHTING, False), (arena.ENDED, 2, True))
            self.assertEqual(run(arena.FIGHTING, True), (arena.ABANDONED, None, False))
            self.assertEqual(run(arena.ENTERING, False), (arena.ABANDONED, None, False))
        self.assertEqual(run(arena.FIGHTING, False), (arena.ABANDONED, None, False))


class SectGongfa(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def phase_with(self, number):
        state = dict(base=dict(level=64, diamond=0, free_diamond=0), tasks_data={})
        self.items.initialize(state)
        zid, space_id = zongmen.new_ids()
        zongmen.create(state, self.tw, '大梦宗', hostnum=1, owner_name='踏青', now=1_800_000_000,
                       zid=zid, space_id=space_id, normal_items=self.items)
        phase = next(p for p in zongmen_tasks.phases(self.tw)
                     if number in zongmen_tasks.links(self.tw, p))
        state['tasks_data'] = {}
        state[SECT]['zongmen_finish_task'] = [
            n for p in zongmen_tasks.phases(self.tw) if p < phase
            for n in zongmen_tasks.links(self.tw, p)]
        state[OBJ]['buildings'][2] = {'level': 1}
        zongmen_tasks.offer(state, self.tw)
        zongmen_tasks.mark(state, self.tw)
        tid = next(tid for tid, item in state['tasks_data'].items() if item['No'] == number)
        return state, tid

    def test_task_9371_puts_the_mapped_book_in_the_sect_stock_once(self):
        state, tid = self.phase_with(9371)
        self.assertTrue(state['tasks_data'][tid][TASK_FIELD])
        obj = state[OBJ]
        before = dict(obj['stock'])
        limits = zongmen_buildings.stock_limits(self.tw, obj)
        zongmen_tasks.claim(state, self.tw, tid, self.items)
        self.assertEqual(obj['stock'][3171002], 1)
        for resource in (3027, 3028, 3029, 3030):
            self.assertEqual(obj['stock'][resource],
                             before[resource] + max(0, min(3000, limits[resource] - before[resource])))
        cangku = zongmen_buildings.buildings_info(self.tw, obj)['cangku']
        self.assertEqual(cangku['stock'][3171002], 1)
        self.assertNotIn(3171002, cangku['stock_limit'])
        CATALOG.children[OBJ].validate(obj)
        with self.assertRaises(zongmen_buildings.Refused):
            zongmen_tasks.claim(state, self.tw, tid, self.items)
        self.assertEqual(obj['stock'][3171002], 1)

    def test_an_unmapped_token_refuses_the_whole_reward(self):
        tw = TwData(ChainMap({'zongmen_miji_mapping': {}}, self.tw.rows))
        self.assertIsNone(zongmen_tasks.parse_reward(tw, 50813))
        self.assertEqual(zongmen_tasks.parse_reward(self.tw, 50813),
                         ([(3027, 3000), (3028, 3000), (3029, 3000), (3030, 3000), (3171002, 1)],
                          []))


class Loopback(WorldCase):
    users = 2
    until, drain, request = p4f.Requests.until, p4f.Requests.drain, p4f.Requests.request
    events = staticmethod(p4f.Requests.events)
    lv, land, wait, duel = (p4f.Requests.lv, p4f.Requests.land, p4f.Requests.wait,
                            p4f.Requests.duel)
    player, ljroot, ready = p4f.Requests.player, p4f.Requests.ljroot, p4f.Requests.ready

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True, spaceno=p4f.HOME)

    async def start(self):
        await super().start()
        self.use_lunjian_window()
        self.addAsyncCleanup(arena.close, self.world)
        self.balances = Console(self.world, test_balances=True)

    async def leave_arena(self, client):
        await client.call(self.server.rpc_catalog.get('arena_leave_battle_space').index)
        await self.until(client, 'on_teleport_in', seconds=8)
        await self.land(client)

    async def back_home(self, battle, *clients):
        for client in clients:
            await self.leave_arena(client)
        await self.wait(lambda: battle.state == arena.CLOSED)

    def stored(self, client, root):
        return self.player(client).actor.properties.snapshot_root(root, View.STORE)

    async def finish(self, battle, winner, loser):
        arena.apply_damage(self.world, self.player(winner), self.player(loser), 10**9)
        await self.wait(lambda: battle.state == arena.SETTLED)
        return {c: self.events(await self.drain(c)) for c in (winner, loser)}

    async def test_two_duels_score_from_pre_match_values_and_pay_once(self):
        await self.start()
        world = self.world
        async with self.client() as a, self.client() as b:
            await self.ready(a, 1)
            await self.ready(b, 2)
            school = a.properties['base']['school'], b.properties['base']['school']
            gold = a.properties['base'].get('gold', 0)
            battle, _ = await self.duel(a, b)
            events = await self.finish(battle, a, b)
            self.assertEqual(events[a], [(5, 1, {'reward_no': 46017})])
            self.assertEqual(events[b], [])
            ra, rb = self.stored(a, ROOT), self.stored(b, ROOT)
            self.assertEqual((ra['score'], ra['delta_score'], ra['score_level']), (1012, 12, 2))
            self.assertEqual((rb['score'], rb['delta_score'], rb['score_level']), (994, -6, 1))
            self.assertEqual(a.properties[ROOT]['score'], 1012)
            self.assertEqual(ra[f'win_{school[1]}'], {'total': 1, 'win': 1})
            self.assertEqual(rb[f'win_{school[0]}'], {'total': 1, 'win': 0})
            self.assertEqual((a.properties[ARENA]['arena_score'],
                              b.properties[ARENA]['arena_score']), (10, 1))
            self.assertEqual(self.stored(b, ARENA)['lunjian_week_arena_score'], 1)
            self.assertEqual(a.properties['base']['gold'] - gold, 50000)
            bag_a = self.stored(a, NORMAL_BAG)
            self.assertEqual((held({NORMAL_BAG: bag_a}, 3118022), held({NORMAL_BAG: bag_a}, 302004)),
                             (1, 10))
            self.assertEqual(held({NORMAL_BAG: self.stored(b, NORMAL_BAG)}, 3118022), 1)
            sides = battle.record['sides']
            result = rules.result_params(sides[battle.record['winner']],
                                         sides[battle.record['loser']])
            self.assertEqual((result['lose']['begin_score'], result['lose']['end_score']),
                             (1000, 994))
            await self.back_home(battle, a, b)

            arena.state(world).opened = 0  # the duel helper checks the first arena
            battle, _ = await self.duel(a, b)
            events = await self.finish(battle, b, a)
            self.assertEqual(events[a], [])
            self.assertEqual(events[b], [(5, 1, {'reward_no': 46017})])
            self.assertEqual((self.ljroot(a)['score'], self.ljroot(b)['score']), (1005, 1010))
            self.assertEqual((self.stored(a, ARENA)['arena_score'],
                              self.stored(b, ARENA)['arena_score']), (11, 11))
            self.assertEqual(held({NORMAL_BAG: self.stored(a, NORMAL_BAG)}, 302004), 10)

    async def test_forfeit_commits_both_before_the_absent_character_is_released(self):
        await self.start()
        world = self.world
        with forfeit_policy():
            async with self.client() as a:
                async with self.client() as b:
                    await self.ready(a, 1)
                    await self.ready(b, 2)
                    battle, _ = await self.duel(a, b)
                    pid = b.entity.id
                async with asyncio.timeout(5):
                    while self.server.snapshot()['sessions'] > 1:
                        await asyncio.sleep(0.005)
                # The pair must already be committed at logout. The arena loop
                # can still be delivering the verdict to the connected player.
                self.assertEqual(battle.reason, 'forfeit')
                record = arena.state(world).records[battle.id]
                self.assertEqual(sorted(record['score_delta'].values()), [-6, 12])
                await self.wait(lambda: battle.state != arena.ENDED)
                self.assertIn(battle.state, (arena.SETTLED, arena.CLOSED))
                await self.leave_arena(a)
                self.assertEqual((a.map_no, self.ljroot(a)['score'], self.ljroot(a)['is_win']),
                                 (p4f.HOME, 1012, True))
            await self.wait_empty()
        async with self.client() as b:
            await self.enter(b, 2)
            await self.drain(b)
            self.assertEqual(b.entity.id, pid)
            root = b.properties[ROOT]
            self.assertEqual((root['score'], root['day_finish_num'], b.properties[ARENA]['arena_score']),
                             (994, 1, 1))

    async def test_login_after_five_clears_yesterdays_gift_flags(self):
        await self.start()
        world = self.world
        async with self.client() as a:
            await self.ready(a, 1)

            def yesterday(data):
                data[ROOT].update(day_finish_num=1, has_reward=1,
                                  last_finish_time=int(time.time()) - 86_400)
                return b'fixture'

            await world.change(a.entity.guid, 'fixture:yesterday', yesterday)
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a, 1)
            await self.drain(a)
            root = a.properties[ROOT]
            self.assertEqual((root['day_finish_num'], root['has_reward']), (0, 0))
            self.assertEqual(self.events(await self.request(a, 'lunjian_reward')), [(4, 4, {})])


if __name__ == '__main__':
    unittest.main()
