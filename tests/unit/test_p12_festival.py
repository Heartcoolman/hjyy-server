"""TW 63.1.1.79. Real bind rules, projections, SQLite transactions and RPC codec."""
import asyncio
from dataclasses import replace
from datetime import datetime
from random import Random
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hjyy.config import ROOT
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p12_festival as member
from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services import consumables, day_play, equipment, mall, p12_festival_rules as rules, story_engine
from hjyy.services.p12_festival import FestivalEngine
from hjyy.services.p12_festival_catalog import InvalidPlan, MISSING_MODES, Plugin
from hjyy.services.task_items import NormalItems, TaskItems
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.storage import p12_festival as store
from hjyy.sync import p12_festival as sync, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION, defaults
from hjyy.sync.schema import View
from scripts import festival_client_patch_template as hooks
from tests.unit import test_trade_auction_p6b as support

SCHEMA = sync.extend(replace(support.SCHEMA, children={
    **support.SCHEMA.children, **{k: CATALOG.children[k] for k in (
        'activity_info', 'cycled_tasks_data', 'tasks_data', 'task_stuffs_data')}}))
DAY = 86400
START = int(datetime(2026, 12, 26, 10, 0, tzinfo=day_play.TZ).timestamp())


def window(festival=1, modes=(1, 3, 4, 6, 7, 8, 9), start=START, **options):
    return dict(festival_id=festival, modes=list(modes), start_ts=start, end_ts=start + 3 * DAY,
                exchange_until=start + 4 * DAY) | options


class Festival(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.normal_items = NormalItems.load(cls.tw)
        cls.rpc = RpcCatalog.load(EXPORT)

    player = support.TradeCase.player
    edit = support.TradeCase.edit
    state = support.TradeCase.state
    base = support.TradeCase.base
    give = support.TradeCase.give
    count = support.TradeCase.count

    async def relogin(self, player):
        restored = await support.TradeCase.relogin(self, player)
        restored.base = player.base
        return restored

    async def asyncSetUp(self):
        await support.TradeCase.asyncSetUp(self)
        await self.db.chat(lambda db: db.executescript(
            (ROOT / 'migrations/015_p12_festival.sql').read_text()))
        self.now = START
        self.world.npcs = {}
        self.world.app.entity = self.entity
        self.engine = self.world.festivals = self.create()
        await self.engine.start()
        self.a = await self.player(level=109, diamond=50000)
        self.b = await self.player(level=109, diamond=50000)

    def entity(self, kind, identity):
        self.guids += 1
        return Entity(kind, self.world.app.codec.wire(identity), self.guids)

    def create(self, **kwargs):
        return FestivalEngine(self.world, clock=lambda: self.now, rng=Random(1226), **kwargs)

    def connect(self, char, document):
        player = support.TradeCase.connect(self, char, document)
        player.session.session_id = new_id().hex()
        player.session.frame_number = 0
        player.pending_reward_toasts = []
        player.actor.body.school = char.school
        player.actor.body.spaceno = char.spaceno
        player.actor.body.position = self.tw.get('scene_info', char.spaceno)['entrance']
        return player

    async def load(self, char, guid, base):
        view = await self.engine.login_view(char.id)
        initial = defaults(char, guid, support.HOST)
        initial['base'].update(base, exp=self.tw.level_start(char.level))

        def restore(data):
            self.normal_items.initialize(data)
            TaskItems.load(self.tw).initialize(data)
            equipment.initialize(data, self.tw)
            data.setdefault('cycled_tasks_data', {})
            data.setdefault('activity_open_info', {})
            sync.install(data, view)

        restore(initial)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, initial,
                                             post_restore=restore)

    def owner(self, player):
        return player.actor.properties.snapshot(View.OWNER)

    async def request(self, player, name, *args):
        method = member.ROUTES[name]
        values, kw = decode_args(encode_args(list(args), {}))
        method.match_keywords(len(values), kw)
        player.session.frame_number += 1
        return await method.handler(player.session, name, values)

    async def operate(self, player, name, *args, key=None):
        async with player.lock:
            return await self.engine.settle_locked(player, name, args, key or new_id().hex())

    async def read(self, query, *args):
        return await self.db.chat(lambda db: [tuple(row) for row in db.execute(query, args)])

    def test_all_capabilities_and_raw_contract(self):
        cat = self.engine.catalog
        report = cat.matrix(details=True)
        self.assertEqual((len(report['entries']), len(report['activities'])), (114, 1195))
        self.assertEqual(report['unreferenced'], 371)
        self.assertEqual(set(report['missing']), MISSING_MODES)
        self.assertEqual({i for i, row in report['entries'].items()
                          if row['status'] == 'missing_reference'}, {23, 60, 70, 80, 82})
        self.assertEqual(report['activities'][671]['status'], 'disabled')
        self.assertFalse(cat.mode_info[89].supported)
        self.assertEqual(cat.entrances[1003]['time_server'], (1, 14))
        self.assertFalse(cat.entrance_info[1003].supported)
        self.assertEqual(cat.entrances[103]['end_time'][:3], (2026, 3, 13))
        self.assertTrue(cat.mode_info[1318].supported)
        self.assertNotIn(914, cat.modes)
        self.assertNotIn(914, cat.circles)
        for name, method in member.ROUTES.items():
            self.assertEqual(method.signatures, set(self.rpc.get(name).sampled_arities))
        self.assertEqual(member.ROUTES[rules.SHOP].arity, (3, 4))
        with patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(SCHEMA)

    async def test_gm_validation_no_partial_plan(self):
        for entry, modes in ((23, [155]), (23, [153]), (1, [2]), (1, [671]), (1, [1, 1]),
                             (1003, [552]), (1006, [671])):
            with self.subTest(entry=entry, modes=modes), self.assertRaises(InvalidPlan):
                await self.engine.publish('history', 1, **window(entry, modes))
        for data in (window(end_ts=START), window(exchange_until=START),
                     window(npc_batch=0), window(dynamic_limits={3024007: 1})):
            with self.assertRaises(InvalidPlan):
                await self.engine.publish('history', 1, **data)
        with self.assertRaises(InvalidPlan):
            await self.engine.publish('history', 1, rotation=[window(), window(84, [968])])
        self.assertEqual(await self.read('SELECT * FROM p12_festival_publication'), [])

    async def test_lost_gm_connection_cannot_split_committed_calendar_and_live_npcs(self):
        saved, release = asyncio.Event(), asyncio.Event()
        original = self.db.chat

        async def hold_after_commit(op, *args):
            outcome = await original(op, *args)
            if op is store.publish:
                saved.set()
                await release.wait()
            return outcome

        with patch.object(self.db, 'chat', side_effect=hold_after_commit):
            task = asyncio.create_task(self.engine.publish('spring', 1, **window(npc_batch=1)))
            await asyncio.wait_for(saved.wait(), timeout=3)
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(await self.db.chat(store.current), self.engine.publications)
        self.assertIn(1, self.owner(self.a)['activity_open_info'])
        self.assertTrue(self.engine.candidates(28))
        self.assertFalse((await self.engine.publish('spring', 1, **window(npc_batch=1)))['published'])

    async def test_2018_window_npc_scope_rotation_and_offline_restart(self):
        resident = object()
        self.world.npcs[1] = resident
        schedule = [window(start=START + 1, npc_batch=1), window(103, [1318], start=START + 4 * DAY + 1)]
        plan = await self.engine.publish('spring', 1, rotation=schedule)
        self.assertEqual(plan['state'], 'not_started')
        self.assertFalse(self.engine.candidates(28))
        self.now += 1
        await self.engine.tick()
        self.assertEqual(self.engine.status()['instances']['spring']['state'], 'running')
        active = self.engine.candidates(28)
        self.assertTrue(active)
        all_npcs = {**active, **self.engine.candidates(21)}
        self.assertEqual(len(all_npcs), 14)
        self.assertEqual({a.template for a in all_npcs.values()},
                         set(self.tw.get('activity_npc_refresh_npc_batch', 1)['npc_id']))
        for actor in all_npcs.values():
            row = self.tw.get('activity_npc_refresh_pos', actor.placement)
            self.assertEqual(actor.pose, (*row['position'], row['orientation']))
        old = self.a.actor.properties.revision
        duplicate = await self.engine.publish('spring', 1, rotation=schedule)
        self.assertFalse(duplicate['published'])
        self.assertEqual(active, self.engine.candidates(28))
        self.assertEqual(old, self.a.actor.properties.revision)
        with self.assertRaises(InvalidPlan):
            await self.engine.publish('spring', 1, **window())
        with self.assertRaises(InvalidPlan):
            await self.engine.publish('second', 1, **window())
        self.assertNotIn('second', self.engine.status()['instances'])
        self.assertEqual(self.owner(self.a)['activity_open_info'][1]['shops'], [5])
        self.assertNotIn('activity_open_info', self.state(self.a))
        self.assertFalse(set(sync.ROOTS) - {'activity_open_info'} &
                         self.a.actor.properties.snapshot(View.OBSERVER).keys())
        self.now += 3 * DAY
        await self.engine.tick()
        self.assertEqual(self.owner(self.a)['activity_open_info'][1]['active_modes'], [1])
        self.assertFalse(self.engine.candidates(28))
        self.assertEqual(self.world.npcs[1], resident)
        self.now += DAY
        await self.engine.tick()
        self.assertEqual(set(self.owner(self.b)['activity_open_info']), {103})
        await self.engine.close()
        self.engine = self.world.festivals = self.create()
        await self.engine.start()
        self.assertEqual(self.engine.status()['instances']['spring']['festival_id'], 103)
        self.assertEqual((await self.engine.stop('spring', 2))['state'], 'ended')
        self.assertFalse(self.owner(self.a)['activity_open_info'])
        self.assertFalse((await self.engine.publish('spring', 1, rotation=schedule))['published'])
        self.assertEqual(self.engine.status()['instances']['spring']['state'], 'ended')

    async def test_unregistered_plugin_never_runs_and_approved_lifecycle_is_idempotent(self):
        start, clean = Mock(return_value=object()), Mock()
        adapter = Plugin(552, (rules.ONLINE,), ('festival_activity_table',), start, Mock(), clean)
        with self.assertRaises(InvalidPlan):
            self.create(plugins=(adapter,))
        engine = self.create(plugins=(adapter,), rpc_names=member.ROUTES)
        await engine.start()
        for _ in range(2):
            await engine.publish('open', 1, **window(1003, [552]))
        start.assert_called_once()
        await engine.stop('open', 2)
        await engine.close()
        clean.assert_called_once_with(start.return_value)

    async def test_three_and_four_argument_purchases_and_isolated_limits(self):
        sku = 3024007
        slot = window(84, [968], dynamic_limits={str(sku): 2}, server_limits={sku: 3})
        await self.engine.publish('newyear', 1, **slot)
        for player in (self.a, self.b):
            await self.give(player, 3302401, 100)
        self.assertEqual(await self.request(self.a, rules.SHOP, 302, sku, 1), 0)
        self.assertEqual(self.a.session.sent[-1], (rules.SHOP, [0, [[sku, 1]]]))
        self.assertEqual(await self.request(self.a, rules.SHOP, 302, sku, 1, {'immediate_use': 0}), 0)
        self.assertEqual(self.count(self.a, 500594), 2)
        self.assertEqual(self.count(self.a, 3302401), 80)
        self.a = await self.relogin(self.a)
        self.assertEqual(self.owner(self.a)['festival_shop_data'][sku]['dynamic_limit'], 2)
        self.assertEqual(await self.request(self.a, rules.SHOP, 302, sku, 1), mall.BUY_LIMIT)
        self.assertEqual(await self.request(self.b, rules.SHOP, 302, sku, 1), 0)
        self.assertEqual(await self.request(self.b, rules.SHOP, 302, sku, 1), mall.BUY_LIMIT)
        self.assertEqual(self.count(self.b, 3302401), 90)
        self.assertEqual(await self.request(self.a, rules.SHOP, 301, sku, 1), mall.MALL_NO)
        self.assertEqual(await self.request(self.a, rules.SHOP, 301, 3024001, 1, {'price': 0}), mall.INVALID)
        self.assertEqual(await self.request(self.a, rules.SHOP, 301, 3024001, 1, {'token_deduction_on': 1}),
                         mall.FORBIDDEN)

    async def test_race_for_last_global_item_and_grace(self):
        await self.engine.publish('sku', 1, **window(84, [968], server_limits={3024001: 1}))
        codes = await asyncio.gather(*(self.request(actor, rules.SHOP, 301, 3024001, 1)
                                       for actor in (self.a, self.b)))
        self.assertCountEqual(codes, (0, mall.BUY_LIMIT))
        self.assertEqual(sum(self.base(p)['diamond'] for p in (self.a, self.b)), 100000 - 16)
        self.assertEqual(sum(self.count(p, 532401) for p in (self.a, self.b)), 1)
        self.now += 3 * DAY
        await self.engine.tick()
        self.assertEqual(await self.request(self.a, rules.SHOP, 301, 3024001, 1), rules.ENDED)
        await self.give(self.a, 3302401, 10)
        self.assertEqual(await self.request(self.a, rules.SHOP, 302, 3024007, 1), 0)
        self.now += DAY
        await self.engine.tick()
        self.assertEqual(await self.request(self.a, rules.SHOP, 302, 3024007, 1), rules.CLOSED)

    async def test_full_bag_and_database_failure_restore_cost_and_stock(self):
        await self.engine.publish('full', 1, **window(84, [968], server_limits={3024001: 1}))
        size = self.normal_items.slots
        limit = self.normal_items.limits(3302401)[0]
        await self.give(self.a, 3302401, size * limit)
        before = self.state(self.a)
        self.assertEqual(await self.request(self.a, rules.SHOP, 301, 3024001, 1), mall.BAG_FULL)
        self.assertEqual(before, self.state(self.a))
        await self.db.chat(lambda db: db.execute("""CREATE TRIGGER fail_commit
            BEFORE INSERT ON p12_festival_receipt BEGIN SELECT RAISE(ABORT,'rollback'); END"""))
        before = self.state(self.b)
        with self.assertRaises(sqlite3.IntegrityError):
            await self.request(self.b, rules.SHOP, 301, 3024001, 1)
        self.assertEqual(self.state(self.b), before)
        self.assertEqual(await self.read('SELECT * FROM p12_festival_counter'), [])
        await self.db.chat(lambda db: db.execute('DROP TRIGGER fail_commit'))
        self.assertEqual(await self.request(self.b, rules.SHOP, 301, 3024001, 1), 0)

    async def test_interrupted_notification_and_immediate_open_do_not_reroll(self):
        await self.engine.publish('shop', 1, **window(84, [968]))
        args = (301, 3024001, 1, {'immediate_use': 1})
        with patch.object(self.a.session, 'reply', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                await self.request(self.a, rules.SHOP, *args)
        pending = [r for r in await self.db.pending(self.a.session.char.id)
                   if r.operation.startswith('p12.play.')]
        self.assertEqual(len(pending), 1)
        self.assertEqual(self.count(self.a, 532401), 0)
        self.assertEqual(self.base(self.a)['diamond'], 50000 - 16)
        before = self.state(self.a)
        self.a = await self.relogin(self.a)
        frame = pending[0].operation.split('.', 4)[-1]
        with patch.object(consumables, 'roll_reward', side_effect=AssertionError):
            value, replay = await self.operate(self.a, rules.SHOP, *args, key=frame)
        self.assertFalse(replay)
        self.assertTrue(value['reward'])
        self.assertEqual(self.state(self.a), before)
        await member.confirm_snapshot(self.a.session, self.a.session.char.id,
                                      self.a.actor.properties.revision)
        self.assertIn(pending[0], await self.db.pending(self.a.session.char.id))
        self.assertEqual(await self.request(self.a, rules.SHOP, *args), 0)
        self.assertEqual(self.state(self.a), before)
        self.assertNotIn(pending[0], await self.db.pending(self.a.session.char.id))

    async def test_restore_reuses_limit_and_claim_new_batch_keeps_history(self):
        first = await self.engine.publish('spring', 1, **window())
        await self.give(self.a, 397043, 100)
        self.assertEqual(await self.request(self.a, rules.SHOP, 5, 119, 1), 0)
        self.assertEqual(await self.request(self.a, rules.ONLINE, 9), 0)
        self.assertEqual(self.count(self.a, 205129), 1)
        await self.engine.stop('spring', 2)
        self.assertEqual(await self.request(self.a, rules.ONLINE, 9), rules.CLOSED)
        again = await self.engine.publish('spring', 3, **window())
        self.assertEqual(first['batch_id'], again['batch_id'])
        self.assertEqual(await self.request(self.a, rules.SHOP, 5, 119, 1), mall.BUY_LIMIT)
        self.assertEqual(await self.request(self.a, rules.ONLINE, 9), 0)
        self.assertEqual(self.count(self.a, 205129), 1)
        fresh = await self.engine.publish('spring', 4, new_batch=True, **window())
        self.assertNotEqual(again['batch_id'], fresh['batch_id'])
        self.assertNotIn(119, self.owner(self.a)['festival_shop_data'])
        self.assertEqual(await self.request(self.a, rules.ONLINE, 9), 0)
        self.assertEqual(await self.request(self.a, rules.SHOP, 5, 119, 1), 0)
        self.assertEqual(self.count(self.a, 205129), 2)
        self.assertCountEqual(await self.read("""SELECT batch,COUNT(*) FROM p12_festival_receipt
                                                 GROUP BY batch"""),
                              [(first['batch_id'], 2), (fresh['batch_id'], 2)])

    async def test_daily_login_counts_actual_days_and_duplicate_claim_is_read_only(self):
        await self.engine.publish('login', 1, **window(1004, [562], end_ts=START + 5 * DAY,
                                                       exchange_until=START + 5 * DAY))
        day, reward = self.tw.get('festival_activity_signin_reward', 1)['reward'][0]
        item, low, high = self.tw.get('rewards', reward)['fixed_stuff'][0]
        self.assertEqual(low, high)
        self.assertEqual(await self.request(self.a, rules.SIGN, 562, 2), rules.CLOSED)
        self.assertEqual(await self.request(self.a, rules.SIGN, 562, day), 0)
        before = self.a.actor.properties.revision
        self.assertEqual(await self.request(self.a, rules.SIGN, 562, day), 0)
        self.assertEqual(before, self.a.actor.properties.revision)
        self.assertEqual(self.count(self.a, item), low)
        self.a = await self.relogin(self.a)
        sign = lambda p: self.owner(p)['activity_info']['festival_signin'][562]
        self.assertEqual(sign(self.a), {'signin_day': 1, 'reward': [day]})
        self.world.players.pop(self.b.actor.guid)
        self.now = START + DAY - 5 * 3600 - 1
        await self.engine.tick()
        self.assertEqual(sign(self.a)['signin_day'], 1)
        self.now += 1
        await self.engine.tick()
        self.assertEqual(sign(self.a)['signin_day'], 2)
        self.assertEqual(await self.request(self.a, rules.SIGN, 562, 2), 0)
        self.now += DAY
        await self.engine.tick()
        self.b = await self.relogin(self.b)
        self.assertEqual(sign(self.a)['signin_day'], 3)
        self.assertEqual(sign(self.b)['signin_day'], 2)

    async def test_gather_craft_and_redeem_in_grace(self):
        await self.engine.publish('spring', 1, **window())
        row = self.tw.get('exchange_activity', 1)
        for no in row['need_item_list'][:-1]:
            await self.give(self.a, no)
        before = self.state(self.a)
        self.assertEqual(await self.request(self.a, rules.REDEEM, 1, 1), rules.LACK_STUFF)
        self.assertEqual(self.state(self.a), before)
        await self.give(self.a, row['need_item_list'][-1])
        self.now += 3 * DAY
        await self.engine.tick()
        self.assertEqual(await self.request(self.a, rules.REDEEM, 1, 1), 0)
        self.assertEqual(self.a.session.sent[-1][1][0]['errcode'], rules.EXCHANGE_OK)
        self.assertTrue(all(self.count(self.a, n) == 0 for n in row['need_item_list']))
        self.assertEqual(self.count(self.a, row['reward_item_id']), 1)
        self.assertEqual(self.owner(self.a)['exchange_activity']['exchange_times'], 1)
        self.assertEqual(await self.request(self.a, rules.ONLINE, 7), rules.ENDED)

    async def test_compose_checks_tag_materials_rate_and_atomic_rollback(self):
        await self.engine.publish('bubbles', 1, **window(61, [583]))
        recipe = self.tw.get('com_free_compose_data', 7847)
        stuff = dict(zip(recipe['key_stuff'], recipe['key_stuff_min'], strict=True))
        for no in stuff:
            await self.give(self.a, no)
        call = (67, stuff, '-1', 0, 1)
        before = self.state(self.a)
        with patch.object(self.engine.rng, 'random', return_value=recipe['rate']):
            self.assertEqual(await self.request(self.a, rules.COMPOSE, *call), mall.FORBIDDEN)
        self.assertEqual(self.state(self.a), before)
        with patch.object(self.engine.rng, 'random', return_value=0.0):
            self.assertEqual(await self.request(self.a, rules.COMPOSE, *call), 0)
        self.assertEqual(self.a.session.sent[-1][0], 'rpc_activtiy_general_compose_back')
        self.assertEqual(self.a.session.sent[-1][1][0]['data']['obtained_no'],
                         list(recipe['final_suc_stuff']))
        self.assertTrue(all(self.count(self.a, no) == 0 for no in stuff))
        self.assertEqual(await self.request(self.a, rules.COMPOSE, *call), rules.LACK_STUFF)
        self.assertEqual(await self.request(self.a, rules.COMPOSE, 68, *call[1:]), mall.INVALID)

    async def test_commit_uses_stable_seed_taste_and_taipei_reset(self):
        await self.engine.publish('rice', 1, **window(44, [357]))
        self.assertEqual(await self.request(self.a, rules.CHOOSE, 1), 0)
        self.assertEqual(await self.request(self.a, rules.CHOOSE, 2), mall.FORBIDDEN)
        self.a = await self.relogin(self.a)
        seed = self.owner(self.a)['festival_commit']['seed_orig']
        no = rules._commit_recipe(self.tw.rows, self.tw.get('festival_commit', 2), 1, seed,
                                  day_play.game_day(self.tw, self.now))
        row = self.tw.get('festival_commit_mode', no)
        self.assertEqual(row['zongzi_type'], 1)
        self.assertEqual(await self.request(self.a, rules.COMMIT, 357, 1), rules.COMMIT_MISSING)
        for number, amount in row['need_item_list']:
            await self.give(self.a, number, row['limit_num'] * amount)
        for _ in range(row['limit_num']):
            self.assertEqual(await self.request(self.a, rules.COMMIT, 357, 1), 0)
        self.assertEqual(await self.request(self.a, rules.COMMIT, 357, 1), rules.COMMIT_LIMIT)
        self.assertEqual(self.count(self.a, row['reward_item_id'][0]), row['limit_num'])
        self.now += DAY
        await self.engine.tick()
        self.assertEqual(self.owner(self.a)['festival_commit']['commit_count'], 0)

    async def test_lottery_replay_persists_weighted_result_not_preview(self):
        await self.engine.publish('cloth', 1, **window(84, [974]))
        config = self.tw.get('cloth_lottery_config', 7)
        choices = {v[0] for pool in self.tw.get('rewards', config['suiji_reward'])['random_stuff_list']
                   for v in pool}
        result, receipt = await self.operate(self.a, rules.DRAW, 1, key='first')
        self.assertTrue(receipt)
        self.assertEqual(self.base(self.a)['diamond'], 50000 - config['one_cost'][1])
        self.assertTrue({k for k, _ in result['reward']['stuffs']} <= choices)
        self.a = await self.relogin(self.a)
        with patch.object(consumables, 'roll_reward', side_effect=AssertionError):
            repeated, again = await self.operate(self.a, rules.DRAW, 1, key='first')
            self.assertEqual((repeated, again), (result, None))
        self.assertEqual(self.owner(self.a)['activity_info']['part_lot_7']['count'], 2)
        self.assertEqual(await self.request(self.a, rules.SUBPOOL, 1), mall.FORBIDDEN)

    async def test_box_requires_owned_stack_and_verified_weight(self):
        await self.engine.publish('spring', 1, **window())
        key = await self.give(self.a, 500063)
        with patch.object(consumables, '_pick', wraps=consumables._pick) as pick:
            result, _ = await self.operate(self.a, rules.BOX, 500063, key, 1)
            self.assertTrue(pick.called)
        self.assertEqual(self.count(self.a, 500063), 0)
        token = dict(result['reward']['tokens'])[0]
        lo, hi = self.tw.get('rewards', 61083)['diamond']
        self.assertTrue(lo <= token <= hi)
        await self.engine.publish('spring', 2, **window(79, [884]))
        with patch.object(self.engine.rng, 'randrange', return_value=0):
            result, _ = await self.operate(self.a, rules.SHOP, 271, 3019001, 1, {'immediate_use': 1})
        first = self.tw.get('festival_multi_box', 271)['first_stuff']
        self.assertEqual(self.count(self.a, first), 1)
        self.assertIn(first, self.owner(self.a)['activity_info']['fuyue_box_fashion']['unlock_fashion'])

    async def test_shop_and_bag_openings_count_only_real_rebate_drops_and_replay_the_last_box(self):
        await self.engine.publish('chest', 1, **window(65, [647]))
        cfg = self.tw.get('festival_high_token_rebate', 190)
        token = cfg['coin_stuff']
        offer = self.tw.get('festival_sale', 3005001)
        no = offer['stuff_no']
        self.assertEqual(self.engine.catalog.box_shops[no], 190)
        await self.give(self.a, token, 5)  # Neither a bought box nor an earned drop.
        self.assertEqual(await self.request(self.a, rules.SHOP, 190, offer['id'], 1), 0)
        key = next(k for k, item in rules.item_entries(self.state(self.a)[rules.NORMAL_BAG])
                   if item['No'] == no)
        rid = self.tw.get('stuff_items', no)['item_box']
        pool, = self.tw.get('rewards', rid)['random_stuff_list']
        hit = next(entry for entry in pool if entry[0] == token)
        self.a.session.frame_number += 1  # rpc_use_stuff is a separate inbound frame.
        with patch.object(consumables, '_pick', return_value=hit):
            with patch.object(self.a.session, 'reply', side_effect=ConnectionError):
                async with self.a.lock:
                    with self.assertRaises(ConnectionError):
                        await consumables.use_box_locked(self.world, self.a, key)
            self.assertEqual(self.count(self.a, token), 5 + hit[1])
            result, _ = await self.operate(self.a, rules.SHOP, 190, offer['id'], 1, {'immediate_use': 1})
        self.assertEqual(result['data']['rebate_drops'], 2 * hit[1])
        self.assertEqual(self.count(self.a, token), 5 + 2 * hit[1])
        self.assertEqual(self.count(self.a, no), 0)
        self.a = await self.relogin(self.a)
        await member.confirm_snapshot(self.a.session, self.a.session.char.id, self.a.actor.properties.revision)
        before = self.state(self.a)
        async with self.a.lock:
            self.assertFalse(await self.engine.retry_empty_box_locked(self.a, key, 2))
            self.assertTrue(await self.engine.retry_empty_box_locked(self.a, key, 1))
            self.assertFalse(await self.engine.retry_empty_box_locked(self.a, key, 1))
        self.assertEqual(self.a.session.sent[-1], ('rpc_stuff_operation_back', [1, 0, {'No': no}]))
        self.assertEqual(self.state(self.a), before)
        self.assertEqual(await self.read("SELECT amount FROM p12_festival_counter WHERE kind='rebate_drop'"),
                         [(2 * hit[1],)])

    async def test_line_progress_boxes_are_not_sold_and_precious_tokens_keep_archive_expiry(self):
        await self.engine.publish('winter', 1, **window(87, [1001]))
        account = self.engine.catalog
        self.assertEqual((len(account.box_shops), len(account.line_boxes)), (113, 30))
        self.assertEqual(len(account.bundles), 124)
        blocked = {row['id'] for row in account.shop_items(314) if row['blocked']}
        self.assertTrue({3026001, 3026002, 3026003, 3026004} <= blocked)
        before = self.state(self.a)
        for sid in blocked:
            for args in ((), ({'immediate_use': 1},)):
                self.assertEqual(await self.request(self.a, rules.SHOP, 314, sid, 1, *args), mall.FORBIDDEN)
        self.assertEqual(self.state(self.a), before)
        await self.give(self.a, 3302602, 2)
        expire = int(datetime(*self.tw.get('stuff_items', 3302602)['end_time'], tzinfo=day_play.TZ).timestamp())
        def inventory(ts):
            return account.token_inventory(rules.item_entries(self.state(self.a)[rules.NORMAL_BAG]), ts)
        self.assertFalse(inventory(expire)[3302602]['expired'])
        self.assertEqual(inventory(expire + 1)[3302602],
                         dict(count=2, end_ts=expire, expired=True, decompose=[3302670]))
        self.assertEqual(self.count(self.a, 3302602), 2)

    async def test_deferred_bundle_yields_only_its_fixed_contents_before_any_roll(self):
        await self.engine.publish('chest', 1, **window(65, [647]))
        sale = self.tw.get('festival_sale', 3005002)
        no = sale['stuff_no']
        self.assertEqual(await self.request(self.a, rules.SHOP, 190, sale['id'], 1), 0)
        key = next(k for k, item in rules.item_entries(self.state(self.a)[rules.NORMAL_BAG])
                   if item['No'] == no)
        result, _ = await self.operate(self.a, rules.BOX, no, key, 1)
        self.assertEqual(result['reward']['stuffs'], [[530501, 100]])
        self.assertEqual(self.count(self.a, no), 0)
        self.assertEqual(self.count(self.a, 530501), 100)
        self.assertEqual(self.count(self.a, 3300502), 0)
        self.a = await self.relogin(self.a)
        self.assertEqual(self.base(self.a)['diamond'], 50000 - sale['price'])
        self.assertEqual(self.base(self.a)['token_hongfu'], 240)
        self.assertEqual(self.base(self.a)['festival_coins'][1269], 1360)
        self.assertNotIn('token_hongfu', self.a.actor.properties.snapshot(View.OBSERVER)['base'])

    async def test_token_exchange_and_rebate_use_actual_thresholds(self):
        await self.engine.publish('points', 1, **window(77, [784]))
        row = self.tw.get('token_exchange_reward', 1)
        currency = self.tw.get('token_exchange_setting', 239)['currency']
        self.assertEqual(await self.request(self.a, rules.TOKEN, 1, 239), mall.LACK_MONEY)
        await self.edit(self.a, lambda s: s['base'].update(festival_coins={currency: row['total_token']}))
        for _ in range(2):
            self.assertEqual(await self.request(self.a, rules.TOKEN, 1, 239), 0)
        self.assertEqual(self.base(self.a)['festival_coins'][currency], row['total_token'])
        self.assertTrue(self.owner(self.a)['token_exchange'][239]['reward_get_dict'][1])
        await self.engine.publish('points', 2, **window())
        rebate = self.tw.get('festival_rebate', 1)
        coin = self.tw.get('festival_rebate_intro', 1)['token_id']
        self.assertEqual(await self.request(self.a, rules.REBATE, 1, 0), mall.LACK_MONEY)
        await self.edit(self.a, lambda s: s['base']['festival_coins'].update({coin: rebate['total_token']}))
        for _ in range(2):
            self.assertEqual(await self.request(self.a, rules.REBATE, 1, 0), 0)
        for no, qty in rebate['stuff_no_list']:
            self.assertEqual(self.count(self.a, no), qty)

    async def test_task_claim_selects_real_ring_and_forbids_remote_finish(self):
        await self.engine.publish('flowers', 1, **window(4, [28]))
        self.assertEqual(await self.request(self.a, rules.TASK, 106), 0)
        self.assertEqual(self.state(self.a)['tasks_data']['106']['No'], 6055)
        self.assertEqual(await self.request(self.a, rules.TASK, 106), mall.FORBIDDEN)
        with self.assertRaises(rules.Refused):
            await self.operate(self.a, rules.FINISH, 106, self.a.actor.body)
        self.assertEqual(self.state(self.a)['tasks_data']['106']['No'], 6055)
        await self.operate(self.a, rules.ABANDON, 106)
        self.assertNotIn('106', self.state(self.a)['tasks_data'])

    async def dialogue(self, sequence, number):
        task = self.tw.get('tasks', number)
        self.assertEqual(self.state(self.a)['tasks_data'][str(sequence)]['No'], number)
        body = self.a.actor.body
        body.spaceno = task['task_npc_world']
        body.position = story_engine.npc_points(self.tw, body.spaceno, task['finish_npc_no'])[0]
        with self.assertRaises(rules.Refused):
            await self.operate(self.a, rules.FINISH, sequence, body)
        await self.operate(self.a, 'finish_npc_dialog', sequence, body)
        return await self.operate(self.a, rules.FINISH, sequence, body)

    async def test_2018_flower_interaction_requires_position_time_and_real_receipt(self):
        await self.engine.publish('flowers', 1, **window(4, [28]))
        self.assertEqual(await self.request(self.a, rules.TASK, 106), 0)
        await self.dialogue(106, 6055)
        event = self.tw.get('tasks', 6056)
        body = self.a.actor.body
        old = body.position
        body.position = event['event_npc_pos']
        action = 'try_finish_task_event'
        with self.assertRaises(rules.Refused):
            await self.operate(self.a, action, 106, body)
        self.now += self.tw.get('npcs', event['event_npc_no'])['use_time']
        body.position = old
        with self.assertRaises(rules.Refused):
            await self.operate(self.a, action, 106, body)
        body.position = event['event_npc_pos']
        with self.assertRaises(rules.Refused):
            await self.operate(self.a, rules.FINISH, 106, body)
        await self.operate(self.a, action, 106, body)
        await self.engine.stop('flowers', 2)
        await self.engine.publish('flowers', 3, **window(4, [28]))
        self.assertEqual(self.state(self.a)['tasks_data']['106']['finish_task_event'], 1)
        await self.operate(self.a, rules.FINISH, 106, body)
        await self.dialogue(106, 6057)
        self.assertNotIn('106', self.state(self.a)['tasks_data'])
        self.assertEqual(self.owner(self.a)['festival_activity']['everyday_finish_times'], {28: 1})
        self.assertEqual(await self.request(self.a, rules.TASK, 106), mall.BUY_LIMIT)

    async def test_2018_family_ring_terminal_rewards_are_atomic_and_never_roll_twice(self):
        await self.engine.publish('family', 1, **window(14, [85]))
        self.assertIn((60417, 1), self.engine.catalog.task_choices(154))
        with patch.object(self.engine.rng, 'choices', return_value=[60417]):
            self.assertEqual(await self.request(self.a, rules.TASK, 154), 0)
        await self.dialogue(154, 60417)
        await self.dialogue(154, 60418)
        before = self.base(self.a)['exp']
        result, receipt = await self.dialogue(154, 60419)
        self.assertTrue(receipt)
        self.assertTrue(result['data']['completed'])
        for no, lo, hi in self.tw.get('rewards', 43072)['fixed_stuff']:
            self.assertEqual(lo, hi)
            self.assertEqual(self.count(self.a, no), lo)
        self.assertEqual(self.base(self.a)['exp'], before)
        snapshot = self.state(self.a)
        with self.assertRaises(rules.Refused):
            await self.operate(self.a, rules.FINISH, 154, self.a.actor.body)
        self.assertEqual(self.state(self.a), snapshot)

    async def test_hook_template_handles_aliases_scoped_hosts_and_restoration(self):
        await self.engine.publish('spring', 1, **window())
        base = Mock(return_value=((), ()))
        util = SimpleNamespace(get_whole_festival_time=base,
                               check_activity_opened=lambda _: (False, 'overdue'))
        manager_module = SimpleNamespace(get_whole_festival_time=base)
        manager = SimpleNamespace(check_activity_in_time=lambda *_: False,
                                  _festival_config_cache={1: object()})
        service = SimpleNamespace(check_is_entrance_open=lambda *_: False)
        sale = SimpleNamespace(_sale_stuff_remain_time=lambda _: -1)
        host = [1]
        changed, undo = hooks.install(util, manager_module, manager, service, sale,
            lambda: self.owner(self.a)['activity_open_info'], lambda: self.now,
            lambda ts: datetime.fromtimestamp(ts, day_play.TZ), lambda: host[0])
        self.addCleanup(undo)
        self.assertFalse(manager._festival_config_cache)
        self.assertEqual(manager_module.get_whole_festival_time(1)[0], (2026, 12, 26, 10, 0, 0))
        self.assertTrue(service.check_is_entrance_open({}))
        self.assertEqual(util.check_activity_opened(1), (True, 'doing'))
        self.assertTrue(manager.check_activity_in_time(1))
        self.assertEqual(sale._sale_stuff_remain_time({'data_index': 5}), 3 * DAY)
        self.assertEqual(sale._sale_stuff_remain_time({'data_index': 302}), -1)
        host[0] = 1009
        self.assertFalse(service.check_is_entrance_open({}))
        self.assertEqual(util.check_activity_opened(2), (False, 'overdue'))
        await self.engine.stop('spring', 2)
        changed()
        self.assertEqual(util.get_whole_festival_time(1), ((), ()))
        self.assertEqual(sale._sale_stuff_remain_time({'data_index': 5}), -1)
        undo()
        self.assertIs(manager_module.get_whole_festival_time, base)

    async def test_new_connection_retries_the_lost_lottery_once(self):
        await self.engine.publish('cloth', 1, **window(84, [974]))
        with patch.object(self.world, 'flush_owner', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                await self.request(self.a, rules.DRAW, 1)
        after = self.state(self.a)
        self.a = await self.relogin(self.a)
        await member.confirm_snapshot(self.a.session, self.a.session.char.id,
                                      self.a.actor.properties.revision)
        with patch.object(self.a.session, 'reply', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                await self.request(self.a, rules.DRAW, 1)
        self.a = await self.relogin(self.a)
        await member.confirm_snapshot(self.a.session, self.a.session.char.id,
                                      self.a.actor.properties.revision)
        with patch.object(consumables, 'roll_reward', side_effect=AssertionError):
            self.assertEqual(await self.request(self.a, rules.DRAW, 1), 0)
        self.assertEqual(self.state(self.a), after)
        self.assertEqual(self.a.session.sent[-1][0], 'rpc_reward_recieve')
        self.assertFalse(self.a.session._p12_retry)
        points = self.tw.get('cloth_lottery_config', 7)['appendix_jifen'][0]
        self.assertIn(list(points), self.a.session.sent[-1][1][0]['reward']['tokens'])
        self.assertEqual(await self.request(self.a, rules.DRAW, 1), 0)
        self.assertEqual(self.owner(self.a)['activity_info']['part_lot_7']['count'], 3)

    async def test_task_restore_and_expiry_remove_only_the_owned_ring(self):
        await self.engine.publish('flowers', 1, **window(4, [28]))
        self.assertEqual(await self.request(self.a, rules.TASK, 106), 0)
        self.assertNotIn('p12_festival_rings', self.owner(self.a))
        await self.engine.stop('flowers', 2)
        self.assertNotIn('106', self.state(self.a)['tasks_data'])
        await self.engine.publish('flowers', 3, **window(4, [28]))
        self.assertEqual(self.state(self.a)['tasks_data']['106']['No'], 6055)
        self.now += DAY
        await self.engine.tick()
        self.assertNotIn('106', self.state(self.a)['tasks_data'])
        self.assertEqual(await self.request(self.a, rules.TASK, 106), 0)
        await self.engine.publish('flowers', 4, new_batch=True, **window(4, [28]))
        self.assertNotIn('106', self.state(self.a)['cycled_tasks_data'])

    async def test_late_commit_crossing_end_does_not_spend(self):
        await self.engine.publish('shop', 1, **window(84, [968]))
        before = self.state(self.a)
        original = rules.Transaction.buy

        def cross_end(tx, *args):
            original(tx, *args)
            self.now += 3 * DAY

        with patch.object(rules.Transaction, 'buy', cross_end):
            self.assertEqual(await self.request(self.a, rules.SHOP, 301, 3024001, 1), rules.CLOSED)
        self.assertEqual(before, self.state(self.a))
        self.assertFalse(await self.read('SELECT 1 FROM p12_festival_counter'))
        self.assertFalse(await self.read('SELECT 1 FROM p12_festival_receipt'))

    async def test_independent_instance_cleanup_preserves_other_spawns(self):
        await self.engine.publish('flowers', 1, **window(4, [28], npc_batch=1))
        first = self.engine.candidates(21)
        self.assertTrue(first)
        await self.engine.publish('spring', 1, **window(1, [1], npc_batch=1))
        self.assertEqual(len(self.engine.candidates(21)), len(first) * 2)
        await self.engine.stop('spring', 2)
        self.assertEqual(self.engine.candidates(21), first)
        self.assertEqual(set(self.owner(self.a)['activity_open_info']), {4})

    async def test_gm_command_and_structured_publication_have_the_same_history(self):
        command = ('publish', 'spring', '1', '1', '1,4', str(START), str(START + 3 * DAY),
                   str(START + 4 * DAY), 'restore', '1')
        first = await self.engine.command(command)
        duplicate = await self.engine.administer(dict(
            action='publish', instance='spring', revision=1, **window(1, [4, 1], npc_batch=1)))
        self.assertTrue(first['published'])
        self.assertFalse(duplicate['published'])
        self.assertEqual(first['batch_id'], duplicate['batch_id'])
        self.assertEqual((await self.engine.command(['matrix', '1']))['entry']['status'], 'generic')
        self.assertEqual((await self.engine.command(['status', 'spring']))['instances']['spring']
                         ['state'], 'running')
        with self.assertRaises(InvalidPlan):
            await self.engine.administer(dict(action='publish', instance='spring', revision=2,
                                              ignored=True))
        await self.engine.command(['stop', 'spring', '2'])
        self.assertFalse(self.owner(self.a)['activity_open_info'])

    async def test_missing_auxiliary_rows_are_reported_and_not_synthesized(self):
        refs = self.engine.catalog.matrix(details=True)['dependencies']
        self.assertEqual(refs['disconnected_circle_modes'], [914])
        self.assertEqual(refs['unresolved_rebate_indices'], [315, 316])
        self.assertEqual(sum(refs['preview_counts'].values()), 900)
        self.assertTrue(self.engine.catalog.precious)
        self.assertFalse(MISSING_MODES & self.engine.catalog.modes.keys())
        self.assertEqual(len(self.engine.catalog.shops), 62)
