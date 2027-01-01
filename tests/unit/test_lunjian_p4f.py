"""P4-F ordinary 华山论剑 on detached states and a disposable loopback world.

Every number is a locked TW 63.1.1.79 row or a lunjian_consts value. The
loopback cases exercise the installed catalog and runtime. server-only draft.
"""
import asyncio
from dataclasses import replace
from datetime import datetime
import math
from random import Random
import time
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.entities.avatar_members import imp_lunjian
from hjyy.services import lunjian as rules, lunjian_battle as arena, lunjian_match as queue, recovery
from hjyy.services.console import Console
from hjyy.services.tables import TableError
from hjyy.services.task_items import item_entries
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync import live
from hjyy.sync.lunjian import FIELDS, LUNJIAN, ROOT, ROOTS, blank, initialize, restore
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.e2e.world_case import WorldCase, transfer_for_test
from tests.simulator.protocol import apply_area_updates, read_prop

EXTENDED = replace(live.CATALOG, children={**live.CATALOG.children, **ROOTS})
HOME = 8  # 云梦, scene_info space_type 0, not a diagnostics visit scene.
C2S = {'lunjian_add_hangup_time': 1, 'lunjian_add_map_bucket': 0, 'lunjian_add_wei_bucket': 0,
       'lunjian_match': 0, 'lunjian_remove_match': 0, 'lunjian_result_world_entities': 2,
       'lunjian_reward': 0, 'arena_get_prepare': 0, 'arena_get_battle_prepare_state': 0,
       'arena_prepare': 0, 'arena_leave_battle_space': 0, 'after_loading_completed_for_test': 1}
S2C = ('lunjian_do_event', 'rpc_lunjian_ask_to_add_map', 'rpc_lunjian_ask_to_add_wei',
       'rpc_lunjian_can_enter_prepare_space')


def tw_time(*args):
    return datetime(*args, tzinfo=rules.TW).timestamp()


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_root_is_the_tw_declaration_and_owner_only(self):
        doc = property_schema()
        module = doc['modules']['hexm/common/property_define/avatar/lunjian.py']
        cls = next(c for c in module['classes'] if c['name'] == 'LunjianProp')
        declared = {p['name']: p for p in cls['properties']}
        self.assertEqual([name for name, _, _ in FIELDS], [p['name'] for p in cls['properties']])
        self.assertEqual({p['flag_mask'] for p in declared.values()}, {10})
        for name, kind, default in FIELDS:
            if kind in (dict, list):
                self.assertIn('$ref', declared[name]['default'], name)
            else:
                self.assertEqual(declared[name]['default'], default, name)
        self.assertEqual(doc['root_entities']['avatar']['properties'][ROOT]['flag_mask'], 10)
        verify_permissions(EXTENDED)
        state = {ROOT: blank()}
        LUNJIAN.validate(state[ROOT])
        self.assertEqual(EXTENDED.children[ROOT].project(state[ROOT], View.OBSERVER), {})
        self.assertEqual(EXTENDED.children[ROOT].project(state[ROOT], View.STORE), state[ROOT])

    def test_initialize_backfills_and_clears_a_stale_queue(self):
        data = {ROOT: {'score': 1200, 'is_in_map': 1, 'match_time': 77}}
        initialize(data, self.tw)
        self.assertEqual((data[ROOT]['is_in_map'], data[ROOT]['match_time']), (1, 77))
        restore(data, self.tw)
        self.assertEqual(set(data[ROOT]), set(blank()))
        self.assertEqual((data[ROOT]['score'], data[ROOT]['is_in_map'], data[ROOT]['match_time']),
                         (1200, 0, 0))
        fresh = initialize({}, self.tw)
        self.assertEqual(fresh[ROOT], blank())

    def test_tables_arenas_levels_and_separate_score_columns(self):
        tw = self.tw
        self.assertEqual(rules.arenas(tw), (1005, 1066))
        self.assertNotIn(1, tw.rows['scene_info'])
        self.assertEqual(rules.spawn_points(tw, 1005), (tuple(tw.get('lunjian', 1005)['pos_1']),
                                                        tuple(tw.get('lunjian', 1005)['pos_2'])))
        self.assertEqual(rules.spawn_points(tw, 1066)[1], tuple(tw.get('lunjian', 1066)['pos_2']))
        self.assertEqual((rules.open_level(tw), tw.get('play_index', 24)['open_level']), (19, 19))
        self.assertEqual(tw.get('gameplay_opening_rule', 25)['level'], 46)
        self.assertEqual([rules.level_map(tw, n) for n in (1, 19, 69, 70, 200)], [1, 1, 1, 2, 8])
        self.assertEqual((rules.score_level(tw, 1000), rules.score_level(tw, 1001)), (1, 2))
        self.assertEqual(rules.k_row(tw, 1000), (3, 24, 12))
        row = rules.config(tw)
        keys = ('reward_no', 'reward_num', 'back_time', 'xiuwei_range',
                'daily_suc_reward_no', 'daily_lose_reward_no')
        self.assertEqual(tuple(row[k] for k in keys), (2014, 1, 3.0, 599, (46371,), (46372,)))

    def test_match_gate_follows_the_client_order(self):
        tw, day = self.tw, (2026, 12, 24)
        noon = tw_time(*day, 12)
        self.assertEqual(rules.match_error(tw, 8, False, noon), rules.ERR_OK)
        self.assertEqual(rules.match_error(tw, 9, False, noon), rules.ERR_OK)  # space_type 11
        self.assertEqual(rules.match_error(tw, 74, False, noon), rules.ERR_NOT_IN_MAIN_WORLD)
        self.assertEqual(rules.match_error(tw, 1005, False, noon), rules.ERR_NOT_IN_MAIN_WORLD)
        self.assertEqual(rules.match_error(tw, 74, False, tw_time(*day, 0, 0)),
                         rules.ERR_NOT_IN_CHALLENGE_TIME)
        self.assertEqual(rules.match_error(tw, 74, True, tw_time(*day, 0, 0)), rules.ERR_IN_TEAM)
        self.assertTrue(rules.in_challenge_time(tw, tw_time(*day, 0, 1)))
        self.assertFalse(rules.in_challenge_time(tw, tw_time(*day, 23, 59)))

    def test_match_counters_and_result_params(self):
        root = blank()
        rules.settle_root(root, True, 50)
        rules.settle_root(root, True, 60)
        self.assertEqual((root['day_finish_num'], root['continuous_win'], root['is_win'],
                          root['last_finish_time'], root['score'], root['delta_score']),
                         (2, 2, True, 60, 1000, 0))
        rules.settle_root(root, False, 70)
        self.assertEqual((root['continuous_win'], root['continuous_lose'], root['is_win']),
                         (0, 1, False))
        info = dict(pid=b'a' * 12, school=3, body_type=0, nickname='甲', begin_score=1000,
                    end_score=1012, begin_arena_score=0, end_arena_score=10, wei=2, won=True)
        result = rules.result_params(info, dict(info, pid=b'b' * 12, end_score=994))
        self.assertEqual((result['win']['begin_score'], result['win']['end_score'],
                          result['lose']['end_score'], result['tie']), (1000, 1012, 994, False))
        self.assertNotIn('won', result['win'])

    def test_reward_errors(self):
        root = blank()
        self.assertEqual(rules.reward_error(self.tw, root), rules.ERR_FINISH_NUM_LIMIT)
        root['day_finish_num'] = 1
        self.assertEqual(rules.reward_error(self.tw, root), rules.ERR_OK)
        root['has_reward'] = 1
        self.assertEqual(rules.reward_error(self.tw, root), rules.ERR_HAS_REWARD)

    def test_buckets_only_widen_upwards_after_a_question(self):
        tw = self.tw
        one = queue.Entry(1, b'1', None, 1, 0, 0.0)
        two = queue.Entry(2, b'2', None, 2, 0, 0.0)
        far = queue.Entry(3, b'3', None, 1, 600, 0.0)
        self.assertFalse(queue._compatible(tw, one, two))
        two.wider_map = True
        self.assertFalse(queue._compatible(tw, one, two))
        one.wider_map = True
        self.assertTrue(queue._compatible(tw, one, two))
        self.assertFalse(queue._compatible(tw, one, far))
        far.wider_wei = True
        self.assertFalse(queue._compatible(tw, one, far))
        one.wider_wei = True
        self.assertTrue(queue._compatible(tw, one, far))

    def test_routes_are_the_client_calls(self):
        self.assertEqual({k: m.arity for k, m in imp_lunjian.ROUTES.items()},
                         {k: (n,) for k, n in C2S.items()})
        self.assertEqual({m.requires for m in imp_lunjian.ROUTES.values()}, {'catalog'})
        self.assertFalse(set(S2C) & set(imp_lunjian.ROUTES))

    def test_bound_reward_pool_preserves_the_signed_item_number(self):
        tw = self.tw
        number = rules.config(tw)['reward_no']
        pool = tw.get('rewards', number)['random_stuff_list'][-1]
        signed = {n for n, _, _ in pool if n}
        real = {tw.get('bind_items', n)['related_real_stuff_id'] for n in signed}
        self.assertEqual(len(real), 6)
        seen = set()
        rng = Random(0)
        for _ in range(500):
            payload, bound = queue._reward(tw, number, rng)
            self.assertTrue(real.isdisjoint(n for n, _ in payload['stuffs']))
            seen.update(bound)
        self.assertEqual(seen, signed)

    def test_missing_arena_rows_fail_closed(self):
        class Broken:
            rows = {'lunjian': {1: {}}, 'scene_info': {}}
        with self.assertRaisesRegex(TableError, 'no_arena'):
            rules.arenas(Broken())


class Requests(WorldCase):
    users = 3

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True, spaceno=HOME)

    async def start(self):
        await super().start()
        self.use_lunjian_window()
        self.addAsyncCleanup(arena.close, self.world)
        self.balances = Console(self.world, test_balances=True)
        return self.server

    # -------------------------------------------------------------- wire

    async def until(self, client, name, *, seconds=5):
        calls = []
        allowed = {4: pb.EntityInfo, 8: pb.AoiInfo, 9: pb.AoiGuid, 10: pb.AoiProp,
                   11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg}
        async with asyncio.timeout(seconds):
            while not calls or calls[-1][0] != name:
                index, msg = await client.receive(allowed)
                if index == 11 and msg.id == client.entity.id:
                    call = msg.method.md5.decode()
                    args = read_prop(msg.param) or []
                    if call == 'on_teleport_in':
                        client.map_no, client.space_id, xyz, client.yaw = args
                        client.xyz = tuple(xyz)
                    calls.append((call, args))
                elif index == 10 and msg.guid == client.entity.guid:
                    apply_area_updates(client.properties, msg.props)
                elif index == 12:
                    calls.append(('create', msg.guid))
        return calls

    async def drain(self, client):
        await client.call('time_sync', time.time())
        return (await self.until(client, 'client_sync'))[:-1]

    async def request(self, client, name, *args):
        await client.call(self.server.rpc_catalog.get(name).index, *args)
        return await self.drain(client)

    @staticmethod
    def events(calls):
        return [(e['event'], e['errcode'], e['data']) for n, (e, *_) in
                ((n, a) for n, a in calls if n == 'lunjian_do_event')]

    async def lv(self, client, level):
        await self.balances.execute(f'@lv {level}', guid=client.entity.guid)
        async with asyncio.timeout(5):
            while client.properties['base']['level'] != level:
                await self.drain(client)

    async def land(self, client):
        await client.send(client.movement(*client.xyz, yaw=client.yaw, speed=0))
        await self.drain(client)
        self.assertFalse(self.world.players[client.entity.guid].pending)

    async def wait(self, ready, seconds=6):
        async with asyncio.timeout(seconds):
            while not ready():
                await asyncio.sleep(0.02)

    def player(self, client):
        return self.world.players[client.entity.guid]

    def ljroot(self, client):
        return self.player(client).actor.properties.snapshot_root(ROOT, View.OWNER)

    async def ready(self, client, number, level=19):
        await self.enter(client, number)
        await self.lv(client, level)

    async def duel(self, a, b):
        """Queue both, return the battle once both have landed in the arena."""
        # @lv raises HP_MAX without filling HP. Keep passive recovery from
        # changing the underlying character during the arena-only HP checks.
        self.enterContext(patch.object(recovery, 'wall_ms', return_value=recovery.wall_ms()))
        self.assertEqual(self.events(await self.request(a, 'lunjian_match')), [(2, 1, {})])
        self.assertEqual(self.ljroot(a)['is_in_map'], 1)
        home = {c: (c.map_no, c.space_id, c.xyz) for c in (a, b)}
        calls = {a: [], b: [(n, x) for n, x in await self.request(b, 'lunjian_match')]}
        for c in (a, b):
            if not any(n == 'on_teleport_in' for n, _ in calls[c]):
                calls[c] += await self.until(c, 'on_teleport_in')
        battle = arena.battle_for(self.world, self.player(a))
        self.assertIs(arena.battle_for(self.world, self.player(b)), battle)
        for i, c in enumerate((a, b)):
            self.assertIn((3, 1, {}), self.events(calls[c]))
            self.assertEqual(c.map_no, 1005)
            self.assertEqual(c.space_id, a.space_id)
            self.assertNotEqual(c.space_id, home[c][1])
            point = rules.spawn_points(self.world.tw, 1005)[i]
            self.assertTrue(all(math.isclose(x, y, abs_tol=1e-3) for x, y in zip(c.xyz, point)))
        for c in (a, b):
            await self.land(c)
            await self.request(c, 'arena_prepare')
        await self.wait(lambda: battle.state == arena.FIGHTING)
        self.assertEqual((self.ljroot(a)['is_in_map'], self.ljroot(b)['is_in_map']), (0, 0))
        return battle, home

    # -------------------------------------------------------------- cases

    async def test_live_skill_report_reduces_only_arena_hp_once(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.ready(a, 1)
            await self.ready(b, 2)
            battle, _ = await self.duel(a, b)
            pa, victim = self.player(a), self.player(b)
            side = battle.sides[victim.actor.guid]
            before = side.hp
            async with victim.lock:
                await self.world.transform_locked(victim, pa.actor.body.position, a.yaw,
                                                  source='arena_test')
            target = b.entity.id
            begin = [a.yaw, list(a.xyz), b'', 0, target, b'', 0, 1, 101, 1, [], b'', []]
            replies = await self.request(a, 'combat_skill_begin', begin)
            self.assertIn('rpc_combat_skill_begin_succ', dict(replies))
            hit = [101, 10101, list(a.xyz), a.yaw, [[target]], target]
            with patch('hjyy.services.formula.random.random', return_value=.5):
                await self.request(a, 'combat_hit', 2, hit, {})
            self.assertLess(side.hp, before)
            after = side.hp
            await self.request(a, 'combat_hit', 2, hit, {})
            self.assertEqual(side.hp, after)
            self.assertEqual(victim.actor.properties.snapshot_root('attr', View.OWNER)['HP'], before)

    async def test_full_duel_settles_once_returns_home_and_survives_relogin(self):
        await self.start()
        world = self.world
        async with self.client() as a, self.client() as b, self.client() as c:
            await self.ready(a, 1)
            await self.ready(b, 2)
            await self.ready(c, 3)
            pa, pb, pc = self.player(a), self.player(b), self.player(c)
            battle, home = await self.duel(a, b)
            # Only the two sides of this arena see and hit each other.
            self.assertEqual(world.candidates(1005, viewer=pa), {pb.actor.guid: pb.actor})
            self.assertIsNone(arena.candidates_for(world, pc))
            for attacker, target in ((pc, pa), (pa, pc), (pa, pa), (pc, pc)):
                self.assertFalse(arena.can_damage(world, attacker, target))
                self.assertIsNone(arena.apply_damage(world, attacker, target, 10))
            self.assertIsNone(arena.apply_damage(world, pa, pb, 0))
            self.assertIsNone(arena.apply_damage(world, pa, pb, 1.5))
            start = pb.actor.properties.snapshot_root('attr', View.OWNER)
            hit = arena.apply_damage(world, pa, pb, 1)
            self.assertEqual((hit['hp'], hit['hp_max'], hit['dead']),
                             (start['HP'] - 1, start['HP_MAX'], False))
            # Battle HP never leaks into attr: a PvP death cannot be persisted.
            self.assertEqual(pb.actor.properties.snapshot_root('attr', View.OWNER), start)
            self.assertTrue(arena.apply_damage(world, pa, pb, 10**9)['dead'])
            self.assertIsNone(arena.apply_damage(world, pb, pa, 10))  # verdict is final
            results = await asyncio.gather(arena.settle(world, battle), arena.settle(world, battle))
            # The arena loop may commit first. Duplicate calls then return the
            # record while that loop is still delivering the two verdicts.
            await self.wait(lambda: battle.state != arena.ENDED)
            self.assertEqual(battle.state, arena.SETTLED)
            self.assertIs(results[0], results[1])
            self.assertIs(results[0], battle.record)
            await self.drain(a)
            await self.drain(b)
            ra, rb = a.properties[ROOT], b.properties[ROOT]
            fields = ('day_finish_num', 'is_win', 'continuous_win', 'continuous_lose', 'score')
            self.assertEqual(tuple(ra[k] for k in fields), (1, True, 1, 0, 1012))
            self.assertEqual(tuple(rb[k] for k in fields), (1, False, 0, 1, 994))
            if 'day_play' in a.properties:
                for participant in (a, b):
                    state = self.player(participant).actor.properties.snapshot_root('day_play', View.STORE)
                    self.assertEqual(state['play_times'][rules.PLAY_INDEX], 1)
            record = arena.state(world).records[battle.id]
            sides = (pa.session.entity.wire_id, pb.session.entity.wire_id)
            self.assertEqual((record['winner'], record['loser']), sides)
            self.assertEqual(record['score_delta'], {sides[0]: 12, sides[1]: -6})
            # A second settle, even a direct one with the same durable key, counts nothing.
            revision = pa.actor.properties.revision
            self.assertIs(await arena.settle(world, battle), record)
            async with pa.lock:
                def again(data):
                    rules.settle_root(data[ROOT], True, 0)
                    return b'lunjian_settle'
                await world.change_locked(pa, f'lunjian:settle:{battle.id}', again)
            self.assertEqual(pa.actor.properties.revision, revision)
            self.assertEqual(self.ljroot(a)['day_finish_num'], 1)
            # Back to the original scene, position and a fresh space id.
            for client in (a, b):
                await client.call(self.server.rpc_catalog.get('arena_leave_battle_space').index)
                await self.until(client, 'on_teleport_in')
                self.assertEqual((client.map_no, client.space_id), home[client][:2])
                self.assertTrue(all(math.isclose(x, y, abs_tol=1e-3)
                                    for x, y in zip(client.xyz, home[client][2])))
                await self.land(client)
            await self.wait(lambda: battle.id not in arena.state(world).battles)
            self.assertIsNone(arena.battle_for(world, pa))
            # Rewards: reward_num completions, then once.
            self.assertEqual(self.events(await self.request(c, 'lunjian_reward')), [(4, 4, {})])
            gold = a.properties['base'].get('gold', 0)
            # Force the real bound pool to pay on the merged inventory schema.
            integrated = 'day_play' in a.properties
            with patch.object(queue, 'SystemRandom', return_value=Random(1 if integrated else 0)):
                calls = await self.request(a, 'lunjian_reward')
            self.assertEqual(self.events(calls), [(4, 1, {'reward_no': 2014})])
            await self.drain(a)
            stacks = item_entries(a.properties['normal_stuffs_data'])
            bag = {item['No']: item['wc'] for _, item in stacks}
            if integrated:
                state = pa.actor.properties.snapshot_root('secret_book_stuffs_data', View.STORE)
                self.assertTrue(any(item.get('bind') == 1 and item['No'] == 321043
                                    for _, item in item_entries(state)))
            for number, count, _ in world.tw.get('rewards', 2014)['fixed_stuff']:
                self.assertGreaterEqual(bag.get(number, 0), count, number)
            earned = a.properties['base'].get('gold', 0) - gold
            self.assertTrue(80000 <= earned <= 92800, earned)
            self.assertEqual(self.events(await self.request(a, 'lunjian_reward')), [(4, 5, {})])
            self.assertEqual(a.properties[ROOT]['has_reward'], 1)
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            await self.drain(a)
            root = a.properties[ROOT]
            fields = ('day_finish_num', 'has_reward', 'is_win', 'is_in_map')
            self.assertEqual(tuple(root[k] for k in fields), (1, 1, True, 0))

    async def test_gates_duplicates_cancel_team_and_offline_queue(self):
        await self.start()
        world = self.world
        async with self.client() as a, self.client() as b:
            await self.enter(a)
            await self.lv(a, 18)
            self.assertEqual(self.events(await self.request(a, 'lunjian_match')),
                             [(2, queue.ERR_MATCH_ENROLL_LEVEL_LIMIT, {})])
            self.assertEqual(self.ljroot(a)['is_in_map'], 0)
            self.assertTrue(any(k[1:] == ('lunjian_match', 'below_open_level')
                                for k in world.app.gaps.counts))
            await self.lv(a, 19)
            self.assertEqual(self.events(await self.request(a, 'lunjian_match')), [(2, 1, {})])
            self.assertEqual(self.events(await self.request(a, 'lunjian_match')), [(2, 2, {})])
            # Alone in the queue: never paired with itself.
            await queue.tick(world)
            self.assertIsNone(arena.battle_for(world, self.player(a)))
            self.assertEqual(list(arena.state(world).queue), [a.entity.guid])
            # Widening needs the server question first.
            entry = arena.state(world).queue[a.entity.guid]
            await self.request(a, 'lunjian_add_wei_bucket')
            await self.request(a, 'lunjian_add_map_bucket')
            self.assertFalse(entry.wider_wei or entry.wider_map)
            entry.joined -= rules.config(world.tw)['xiuwei_wait_time_server']
            await queue.tick(world)
            self.assertIn(('rpc_lunjian_ask_to_add_wei', []), await self.drain(a))
            await self.request(a, 'lunjian_add_wei_bucket')
            self.assertEqual((entry.wider_wei, entry.wider_map), (True, False))
            entry.joined -= rules.config(world.tw)['map_time_next_level']
            await queue.tick(world)
            calls = await self.drain(a)
            self.assertIn(('rpc_lunjian_ask_to_add_map', []), calls)
            self.assertNotIn('rpc_lunjian_ask_to_add_wei', [n for n, _ in calls])
            await self.request(a, 'lunjian_add_map_bucket')
            self.assertTrue(entry.wider_map)
            calls = await self.request(a, 'lunjian_remove_match')
            self.assertEqual(self.events(calls), [(1, 1, {})])
            self.assertEqual(self.ljroot(a)['is_in_map'], 0)
            calls = await self.request(a, 'lunjian_remove_match')
            self.assertEqual(self.events(calls), [(1, 3, {})])
            # Display reports and idle time are recorded, never trusted.
            before = self.player(a).actor.properties.revision
            await self.request(a, 'lunjian_result_world_entities', [a.entity.id], {})
            await self.request(a, 'lunjian_add_hangup_time', 12)
            self.assertEqual(self.player(a).actor.properties.revision, before)
            # Joining a team cancels the queue with the client's 'team' reason.
            await self.request(a, 'lunjian_match')
            await a.call(self.server.rpc_catalog.get('team_create').index, 5)
            calls = await self.until(a, 'lunjian_do_event')
            self.assertEqual(self.events(calls)[-1], (1, 1, {'reason': b'team'}))
            self.assertNotIn(a.entity.guid, arena.state(world).queue)
            self.assertEqual(self.events(await self.request(a, 'lunjian_match')), [(2, 6, {})])
            # Cancel race: match then cancel in one flight. Either no battle, or the cancel lost.
            await self.ready(b, 2)
            await b.call(self.server.rpc_catalog.get('lunjian_match').index)
            calls = await self.request(b, 'lunjian_remove_match')
            self.assertEqual([e[:2] for e in self.events(calls)], [(2, 1), (1, 1)])
            self.assertNotIn(b.entity.guid, arena.state(world).queue)
            self.assertIsNone(arena.battle_for(world, self.player(b)))
            # Not a main-world scene: 2104 is space_type 1.
            await transfer_for_test(world, self.player(b), 2104)
            await self.until(b, 'on_teleport_in')
            await self.land(b)
            self.assertEqual(self.events(await self.request(b, 'lunjian_match')), [(2, 10, {})])
            await transfer_for_test(world, self.player(b), HOME)
            await self.until(b, 'on_teleport_in')
            await self.land(b)
            # Leaving while queued drops the entry; the next login clears the flag.
            self.assertEqual(self.events(await self.request(b, 'lunjian_match')), [(2, 1, {})])
        await self.wait_empty()
        self.assertFalse(arena.state(world).queue)
        async with self.client() as b:
            await self.enter(b, 2)
            await self.drain(b)
            root = b.properties[ROOT]
            self.assertEqual((root['is_in_map'], root['match_time']), (0, 0))

    async def test_cancel_after_the_claim_loses_then_offline_ends_without_a_verdict(self):
        await self.start()
        world = self.world
        async with self.client() as a:
            async with self.client() as b:
                await self.ready(a, 1)
                await self.ready(b, 2)
                pa, pb = self.player(a), self.player(b)
                self.assertEqual(self.events(await self.request(a, 'lunjian_match')), [(2, 1, {})])
                # Hold the first side's lock: the pair is claimed, entering waits.
                async with pa.lock:
                    self.assertEqual(self.events(await self.request(b, 'lunjian_match')),
                                     [(2, 1, {})])
                    await self.wait(lambda: arena.battle_for(world, pb) is not None)
                    battle = arena.battle_for(world, pb)
                    self.assertEqual(battle.state, arena.ENTERING)
                    self.assertFalse(arena.state(world).queue)
                    calls = await self.request(b, 'lunjian_remove_match')
                    self.assertEqual(self.events(calls), [(1, 3, {})])
                    calls = await self.request(b, 'lunjian_match')
                    self.assertEqual(self.events(calls), [(2, 2, {})])
                for c in (a, b):
                    await self.until(c, 'on_teleport_in')
                    self.assertEqual(c.map_no, 1005)
                    await self.land(c)
                    await self.request(c, 'arena_prepare')
                await self.wait(lambda: battle.state == arena.FIGHTING)
            await self.until(a, 'on_teleport_in', seconds=8)
            self.assertEqual(a.map_no, HOME)
            await self.land(a)
            self.assertEqual(battle.state, arena.CLOSED)
            self.assertEqual(battle.reason, 'offline')
            self.assertNotIn(battle.id, arena.state(world).records)
            self.assertEqual(self.ljroot(a)['day_finish_num'], 0)
            self.assertIn(('lunjian', 'battle', 'abandoned_offline'), world.app.gaps.counts)

    async def test_a_failed_second_write_rolls_back_both_results(self):
        await self.start()
        world = self.world
        async with self.client() as a, self.client() as b:
            await self.ready(a, 1)
            await self.ready(b, 2)
            battle, _ = await self.duel(a, b)
            real = arena.save_opponent

            def flaky(*args):
                real(*args)
                raise ValueError('injected after companion write')

            with patch.object(arena, 'save_opponent', flaky):
                arena.apply_damage(world, self.player(a), self.player(b), 10**9)
                await self.wait(lambda: battle.state == arena.ABANDONED)
            self.assertEqual(battle.reason, 'settle_failed')
            self.assertNotIn(battle.id, arena.state(world).records)
            for client in (a, b):
                self.assertEqual(self.ljroot(client), blank())
                entity = self.player(client).actor.properties.entity_id
                receipt = await world.app.db._run(world.app.db.checkpoints.receipt,
                                                   entity, 'lunjian:settle:' + battle.id)
                self.assertIsNone(receipt)
        await self.wait_empty()
        async with self.client() as a, self.client() as b:
            await self.enter(a, 1)
            await self.enter(b, 2)
            for client in (a, b):
                self.assertEqual(self.ljroot(client), blank())

    async def test_reentering_same_scene_does_not_rejoin_a_duel(self):
        await self.start()
        world = self.world
        async with self.client() as a, self.client() as b:
            await self.ready(a, 1)
            await self.ready(b, 2)
            battle, _ = await self.duel(a, b)
            pa, pb = self.player(a), self.player(b)
            async with pb.lock:
                await world.visits.story_transfer(pb, battle.arena, pb.actor.body.position,
                                                  pb.actor.body.yaw, 'other_instance')
            await self.until(b, 'on_teleport_in')
            self.assertNotEqual(a.space_id, b.space_id)
            await self.land(b)
            self.assertEqual(arena.candidates_for(world, pa), {})
            self.assertEqual(arena.candidates_for(world, pb), {})
            self.assertIsNone(arena.apply_damage(world, pa, pb, 1))
            await self.wait(lambda: battle.state == arena.ABANDONED)
            self.assertIsNone(battle.record)

    async def test_scene_duration_closes_without_a_verdict(self):
        await self.start()
        world = self.world
        async with self.client() as a, self.client() as b:
            await self.ready(a, 1)
            await self.ready(b, 2)
            battle, _ = await self.duel(a, b)
            duration = world.tw.get('scene_info', battle.arena)['duration']
            battle.created -= duration
            await self.wait(lambda: battle.state == arena.ABANDONED)
            self.assertEqual(battle.reason, 'scene_expired')
            self.assertIsNone(battle.record)
            self.assertFalse(arena.can_damage(world, self.player(a), self.player(b)))


if __name__ == '__main__':
    unittest.main()
