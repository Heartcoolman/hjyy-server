"""R2-C playtest fixes: four use_stuff items, two welfare/aojian RPCs and forces queries."""
import asyncio
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_outfits, imp_playtest_r2c
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (consumables, day_play, equipment, forces_panel, growth,
                           item_settings, mail, recovery, stacks, title)
from hjyy.services.combat import Combat
from hjyy.services.task_items import NORMAL_BAG, NormalItems, TaskItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View
from tests.unit import test_mail_system as mail_cases

NOW = int(datetime(2026, 3, 2, 12, tzinfo=day_play.TZ).timestamp())
RPCS = RpcCatalog.load(EXPORT)


class GapRecorder:
    def __init__(self):
        self.records = []

    def record(self, category, subject, reason, *, session=None):
        self.records.append((category, subject, reason))


class Harness(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def make_state(self, level=1):
        state = dict(base=dict(school=1, level=level, exp=self.tw.level_start(level)),
                     attr=dict(HP=100, HP_MAX=100))
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        self.items.initialize(state)
        TaskItems.load(self.tw).initialize(state)
        recovery.advance(state, self.tw, 1000, login=True)
        return state

    def add(self, state, no, count=1):
        self.items.grant(state, no, count)
        return next(key for key, entry in item_entries(state[NORMAL_BAG]) if entry['No'] == no)

    def count(self, props, no):
        bag = props.snapshot_root(NORMAL_BAG, View.STORE)
        return sum(entry['wrap_count'] for _, entry in item_entries(bag)
                   if entry['No'] == no)

    def make_world(self, props):
        class World:
            def __init__(self):
                self.tw = self_cls.tw
                self.props = props
                self.flushed = 0
                self.receipts = []
                self.players = {}
                self.gaps = GapRecorder()
                self.app = SimpleNamespace(
                    db=SimpleNamespace(delivered=AsyncMock()),
                    config=SimpleNamespace(catalog_items=True, level_cap=None),
                    gaps=self.gaps,
                )
                self.app.world = self
                self.outfits = SimpleNamespace(
                    unlock=Mock(side_effect=AssertionError('outfits.unlock called')),
                    restore_live=Mock(side_effect=AssertionError('outfits.restore_live called')),
                )

            async def change_locked(self, player, operation, mutate, *, extra_commit=None):
                with self.props.edit() as state:
                    result = mutate(state)
                    growth.recalculate(state, self_cls.tw)
                    recovery.cancel_on_death(state, self_cls.tw)
                    item_settings.validate(state, self_cls.tw)
                    self_cls.items.validate(state)
                receipt = f'receipt-{len(self.receipts)}'
                self.receipts.append((operation, result, receipt))
                return receipt

            async def flush_owner(self, player):
                self.flushed += 1

        self_cls = self
        return World()

    def make_player(self, state):
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        world = self.make_world(props)
        session = SimpleNamespace(
            reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()), state='IN_GAME',
            app=world.app, log=Mock(), is_simulator=False, unknown=Mock(),
            session_id='sid', entity=SimpleNamespace(guid=1),
        )
        actor = SimpleNamespace(
            properties=props, body=SimpleNamespace(spaceno=74, level=state['base']['level']),
            entity=SimpleNamespace(wire_id=b'id'), sync=Mock(), guid=1,
        )
        player = SimpleNamespace(
            actor=actor, session=session, lock=asyncio.Lock(), pending=False,
            combat=Combat(), view=SimpleNamespace(epoch=1), manual_epoch=None,
        )
        world.players[1] = player
        return world, player, props, session

    def fill_bag(self, state, count=39, excluded=()):
        excluded = {397133, 500326, 3112025, 339886, 500322, 505385,
                    3188058, 3188059, 3188060, 3188061,
                    3391384, 3391385, 3391386, *excluded}
        used = []
        for no, row in sorted(self.tw.rows['stuff_items'].items()):
            if len(used) >= count:
                break
            if (row.get('wraplimit') == 1 and row.get('type') == 3
                    and row.get('subtype') != 3 and no not in excluded
                    and mail.item_kind(self.tw, no) == 'normal'):
                self.items.grant(state, no, 1)
                used.append(no)
        self.assertEqual(len(used), count)
        self.assertEqual(len(list(item_entries(state[NORMAL_BAG]))), count)
        return used


class Routes(unittest.TestCase):
    def test_five_routes_are_registered_in_imp_playtest_r2c(self):
        registry = Registry(catalog=RPCS).current
        expected = {
            'rpc_small_gift_get_free_gift': (0,),
            'aojian_select_reward': (1,),
            'get_all_force_region': (0,),
            'get_force_data': (1,),
            'shilizhan_get_vote_data': (0,),
        }
        module = registry.modules['imp_playtest_r2c']
        self.assertEqual(set(module), set(expected))
        for name, arity in expected.items():
            method = registry.by_name[name]
            self.assertIs(module[name], method)
            self.assertEqual(method.arity, arity)
            self.assertEqual(method.requires, 'catalog')
            evidence = RPCS.get(calculate_rpc_index(name))
            self.assertIn('C2S', evidence.directions)
        for name in ('get_all_force_region', 'get_force_data'):
            evidence = RPCS.get(calculate_rpc_index(name))
            self.assertIn('S2C', evidence.directions)


class ItemPlans(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def state(self, level=50):
        state = dict(base=dict(school=1, level=level, exp=self.tw.level_start(level)),
                     attr=dict(HP=100, HP_MAX=100))
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        return state

    def test_locked_rows_map_to_the_four_kinds(self):
        self.assertTrue(title.is_title_item(self.tw.get('stuff_items', 3390764)))
        cases = {3390764: None, 371097: 'emotion', 3105167: 'chat_custom',
                 830400: 'book'}
        for no, kind in cases.items():
            self.assertEqual(consumables.playtest_kind(self.tw.rows['stuff_items'][no]),
                             kind)
        self.assertIsNone(consumables.playtest_kind(None))
        self.assertIsNone(consumables.playtest_kind(self.tw.rows['stuff_items'][507093]))
        self.assertIsNone(consumables.playtest_kind(self.tw.rows['stuff_items'][337001]))
        row = self.tw.rows['stuff_items'][830400]
        self.assertEqual((row['book_content'], row['first_rewards']), (830400, 58002))
        self.assertEqual(self.tw.rows['stuff_items'][3390764]['tittle_id'], 32061)
        self.assertEqual(self.tw.rows['stuff_items'][371097]['action_no'], 748)

    def test_title_plan_grants_title_and_refuses_repeat_or_missing_root(self):
        state = self.state()
        row = self.tw.rows['stuff_items'][3390764]
        self.assertIsNone(consumables.plan_playtest_item(state, self.tw, row, NOW))
        self.assertEqual(title._apply_item(state, self.tw, row, NOW),
                         (stacks.OK, title.ADD_TITLE, {'tid': '32061'}, None))
        self.assertEqual(state['title']['title']['32061'], {})
        self.assertEqual(title._apply_item(state, self.tw, row, NOW),
                         (stacks.BAD_ITEM, None, None, 'already_owned'))
        missing = self.state()
        del missing['title']
        self.assertEqual(title._apply_item(missing, self.tw, row, NOW),
                         (stacks.BAD_ITEM, None, None, 'missing_title_root'))
        self.assertEqual(title._apply_item(self.state(), self.tw, self.tw.get('stuff_items', 339001), NOW),
                         (stacks.BAD_ITEM, None, None, 'unknown_title'))

    def test_emotion_chat_and_book_plans_send_the_client_callbacks(self):
        state = self.state()
        emotion = consumables.plan_playtest_item(
            state, self.tw, self.tw.rows['stuff_items'][371097], NOW)
        self.assertEqual(emotion.errcode, stacks.OK)
        self.assertEqual(emotion.replies, (
            ('emotion_do_event',
             {'errcode': 1, 'event': 2, 'data': {'emotion_id': 748}}),))
        self.assertEqual(emotion.gaps, ())
        chat = consumables.plan_playtest_item(
            state, self.tw, self.tw.rows['stuff_items'][3105167], NOW)
        self.assertEqual(chat.errcode, stacks.OK)
        self.assertEqual(chat.replies, (
            ('chat_do_event',
             {'event': 10, 'errcode': 0,
              'data': {'stuff_no': 3105167, 'pre_time': -1}}),))
        self.assertEqual(chat.gaps, ())
        book = consumables.plan_playtest_item(
            state, self.tw, self.tw.rows['stuff_items'][830400], NOW)
        self.assertEqual(book.errcode, stacks.OK)
        self.assertEqual(book.replies, (('rpc_use_book_back', 830400),))
        self.assertEqual(book.gaps,
                         ('book_first_reward_unavailable',))
        self.assertIsNone(consumables.plan_playtest_item(
            state, self.tw, self.tw.rows['stuff_items'][337001], NOW))


class ItemPersistence(mail_cases._MailLoopback):
    async def test_unlocks_and_unread_counts_share_a_single_snapshot_after_logout(self):
        c, player, _ = await self.login(0)
        keys = {}

        def stock(state):
            state['base'].update(level=50, exp=self.tw.level_start(50))
            for no in (3390764, 371097, 3105167, 830400):
                self.world.normal_items.grant(state, no, 1)
                keys[no] = next(k for k, item in item_entries(state[NORMAL_BAG]) if item['No'] == no)
            return b'r2-items'

        await self.edit_state(player, 'r2-items', stock)
        for no, key in keys.items():
            await c.call(calculate_rpc_index('rpc_use_stuff'), key.encode())
            await self.settle(c)
            self.assertNotIn(key, c.properties[NORMAL_BAG], no)
        await c.call(calculate_rpc_index('logout_manually'))
        async with asyncio.timeout(5):
            await c._mail_reader
        again, _, _ = await self.login(0)
        for client in (c, again):
            self.assertIn('32061', client.properties['title']['title'])
            self.assertEqual(client.properties['emotion']['unlock_emotions'][748], 1)
            self.assertEqual(client.properties['chat']['custom_show_expire_ts']['touxiang'][137], -1)
            self.assertIn('personal_unread', client.properties['chat'])
            self.assertEqual(client.properties['book_stuffs_got'][830400], 1)
            self.assertEqual(client.properties['book_reward_got'], {})


class ItemRoutes(Harness):
    async def apply(self, world, player, session, key):
        await imp_outfits.apply_outfit(session, 'rpc_use_stuff', (key.encode(),))

    async def test_four_report_items_consume_and_reply_without_outfits(self):
        expected = {
            3390764: ('title', [
                ('title_do_event', {'event': 1, 'errcode': 0, 'data': {'tid': '32061'}}),
                ('rpc_stuff_operation_back', stacks.USE, stacks.OK, {'No': 3390764}),
            ]),
            371097: ('emotion', [
                ('emotion_do_event',
                 {'errcode': 1, 'event': 2, 'data': {'emotion_id': 748}}),
                ('rpc_stuff_operation_back', stacks.USE, stacks.OK, {'No': 371097}),
            ]),
            3105167: ('chat_custom', [
                ('chat_do_event',
                 {'event': 10, 'errcode': 0,
                  'data': {'stuff_no': 3105167, 'pre_time': -1}}),
                ('rpc_stuff_operation_back', stacks.USE, stacks.OK, {'No': 3105167}),
            ]),
            830400: ('book', [
                ('rpc_use_book_back', 830400),
                ('rpc_stuff_operation_back', stacks.USE, stacks.OK, {'No': 830400}),
            ]),
        }
        updates = {
            'emotion': {'emotion': {'unlock_emotions': {748: 1}}},
            'chat_custom': {'chat': {'custom_show_expire_ts': {'touxiang': {137: -1}}}},
            'book': {'book_stuffs_got': {830400: 1}},
        }
        for no, (kind, replies) in expected.items():
            with self.subTest(no=no):
                state = self.make_state(50)
                key = self.add(state, no, 1)
                world, player, props, session = self.make_player(state)
                before = props.snapshot(View.STORE)
                await self.apply(world, player, session, key)
                self.assertEqual([call.args for call in session.reply.await_args_list],
                                 replies)
                self.assertEqual(self.count(props, no), 0)
                self.assertEqual(world.flushed, 1)
                self.assertEqual(world.receipts[0][1],
                                 b'use_title' if kind == 'title' else f'use_playtest_{kind}'.encode())
                self.assertEqual(world.app.db.delivered.await_count, 1)
                self.assertEqual(world.gaps.records, [
                    ('playtest_r2c', 'rpc_use_stuff', 'book_first_reward_unavailable')
                ] if kind == 'book' else [])
                world.outfits.unlock.assert_not_called()
                world.outfits.restore_live.assert_not_called()
                if kind == 'title':
                    self.assertEqual(props.snapshot_root('title', View.OWNER)['title'],
                                     {'32061': {}})
                else:
                    del before[NORMAL_BAG][key]
                    before.update(updates[kind])
                    self.assertEqual(props.snapshot(View.STORE), before)
                if kind == 'book':
                    self.assertEqual(self.count(props, 507093), 0)

    async def test_duplicate_unlock_after_restore_keeps_item(self):
        for no in (3390764, 371097, 3105167, 830400):
            with self.subTest(no=no):
                state = self.make_state(50)
                key = self.add(state, no)
                world, player, props, session = self.make_player(state)
                await self.apply(world, player, session, key)
                state = self.make_state(50)
                stored = props.snapshot(View.STORE)
                for root in ('title', 'emotion', 'chat', 'book_stuffs_got'):
                    if root in stored:
                        state[root] = stored[root]
                key = self.add(state, no)
                world, player, props, session = self.make_player(state)
                await self.apply(world, player, session, key)
                self.assertEqual(self.count(props, no), 1)
                self.assertEqual(session.reply.await_args.args[2], stacks.BAD_ITEM)
                self.assertEqual(world.receipts, [])

    async def test_action_rejects_nonreciprocal_unlock_without_spending_the_stack(self):
        state = self.make_state(50)
        key = self.add(state, 360063)
        world, player, props, session = self.make_player(state)
        self.assertEqual(world.tw.get('stuff_items', 360063)['action_no'], 1027)
        self.assertEqual(world.tw.get('action_infos', 1027)['unlock_stuff'], 360061)
        before = props.snapshot(View.STORE)
        await self.apply(world, player, session, key)
        self.assertEqual(session.reply.await_args.args[2], stacks.BAD_ITEM)
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertEqual(world.receipts, [])

    async def test_refused_title_keeps_stack_and_only_sends_operation_back(self):
        state = self.make_state(50)
        key = self.add(state, 339001, 1)
        world, player, props, session = self.make_player(state)
        before = props.snapshot(View.STORE)
        await self.apply(world, player, session, key)
        self.assertEqual([call.args for call in session.reply.await_args_list], [
            ('rpc_stuff_operation_back', stacks.USE, stacks.BAD_ITEM, {'No': 339001})])
        self.assertEqual(self.count(props, 339001), 1)
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertEqual(world.gaps.records,
                         [('title', 'rpc_use_stuff', 'unknown_title')])
        self.assertEqual(world.receipts, [])
        world.app.db.delivered.assert_not_awaited()
        world.outfits.unlock.assert_not_called()

    async def test_custom_and_equip_slot_title_items_keep_the_title_path(self):
        state = self.make_state(20)
        key = self.add(state, 337001, 1)
        world, player, props, session = self.make_player(state)
        await self.apply(world, player, session, key)
        self.assertEqual([call.args for call in session.reply.await_args_list], [
            ('title_do_event', {'event': 7, 'errcode': 0, 'data': {}}),
            ('rpc_stuff_operation_back', stacks.USE, stacks.OK, {'No': 337001})])
        root = props.snapshot_root('title', View.OWNER)
        self.assertEqual(root['custom_title_grid_num'], 2)
        self.assertEqual(world.gaps.records, [])
        world.outfits.unlock.assert_not_called()


class SmallGiftRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_window_level_duplicate_and_reward(self):
        state = {'base': {'level': 40, 'server_level': self.tw.get('small_gift_conf', 1)['lv_server1']}}
        self.assertEqual(imp_playtest_r2c.small_gift_reward(self.tw), 507093)
        self.assertEqual(imp_playtest_r2c.small_gift_status(self.tw, state, NOW), 0)
        today = day_play.game_day(self.tw, NOW)
        self.assertEqual(imp_playtest_r2c.small_gift_status(
            self.tw, state, NOW, claimed_day=today), 106039)
        next_day = int(datetime(2026, 3, 3, 12, tzinfo=day_play.TZ).timestamp())
        self.assertEqual(imp_playtest_r2c.small_gift_status(
            self.tw, state, next_day, claimed_day=today), 0)
        self.assertEqual(imp_playtest_r2c.small_gift_status(
            self.tw, {'base': {'level': 39}}, NOW), 106049)
        self.assertEqual(imp_playtest_r2c.small_gift_status(
            self.tw, {'base': {'level': 40, 'server_level': 100}}, NOW), 106041)
        before = int(datetime(2020, 8, 14, 4, 59, tzinfo=day_play.TZ).timestamp())
        after = int(datetime(2027, 1, 1, 5, 0, tzinfo=day_play.TZ).timestamp())
        self.assertEqual(imp_playtest_r2c.small_gift_status(self.tw, state, before), 800606)
        self.assertEqual(imp_playtest_r2c.small_gift_status(self.tw, state, after), 800606)
        self.assertEqual(imp_playtest_r2c.small_gift_status(
            TwData(rows={}), state, NOW), 800606)
        self.assertEqual(imp_playtest_r2c.small_gift_status(
            self.tw, {'base': {'level': 40}}, NOW), 106041)


class SmallGift(Harness):
    async def call(self, session, *args):
        wire = decode_args(encode_args(args))[0]
        with patch.object(imp_playtest_r2c, 'time',
                          SimpleNamespace(time=lambda: self.now)):
            await imp_playtest_r2c.rpc_small_gift_get_free_gift(
                session, 'rpc_small_gift_get_free_gift', wire)

    async def test_daily_claim_is_atomic_once_per_day_and_grants_507093(self):
        state = self.make_state(50)
        state['base']['server_level'] = self.tw.get('small_gift_conf', 1)['lv_server1']
        world, player, props, session = self.make_player(state)
        self.now = NOW
        await self.call(session)
        self.assertEqual([call.args for call in session.reply.await_args_list], [
            ('small_gift_do_event',
             {'errcode': 0, 'event': 'small_gift_get_free_gift',
              'data': {'goods_id': 0}})])
        self.assertEqual(self.count(props, 507093), 1)
        self.assertEqual(world.flushed, 1)
        self.assertEqual(world.app.db.delivered.await_count, 1)
        self.assertEqual(world.gaps.records, [])
        saved = props.snapshot_root('activity_info', View.STORE)
        self.assertEqual(saved['small_gift'][10086]['free_gift_ts'], NOW)
        session.reply.reset_mock()
        await self.call(session)
        self.assertEqual(session.reply.await_args_list[-1].args, (
            'small_gift_do_event',
            {'errcode': 106039, 'event': 'small_gift_get_free_gift', 'data': {}}))
        self.assertEqual(self.count(props, 507093), 1)
        self.assertEqual(world.app.db.delivered.await_count, 1)
        session.reply.reset_mock()
        self.now = int(datetime(2026, 3, 3, 12, tzinfo=day_play.TZ).timestamp())
        await self.call(session)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 0)
        self.assertEqual(self.count(props, 507093), 2)
        self.assertEqual(world.app.db.delivered.await_count, 2)

    async def test_level_limit_invalid_args_and_bag_full_do_not_claim(self):
        state = self.make_state(39)
        world, player, props, session = self.make_player(state)
        self.now = NOW
        await self.call(session)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 106049)
        self.assertEqual(self.count(props, 507093), 0)
        session.reply.reset_mock()
        await self.call(session, 1)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 800606)
        self.assertEqual(self.count(props, 507093), 0)
        self.assertEqual(world.gaps.records, [
            ('playtest_r2c', 'rpc_small_gift_get_free_gift', 'invalid_argument')])

        state = self.make_state(50)
        state['base']['server_level'] = self.tw.get('small_gift_conf', 1)['lv_server1']
        self.fill_bag(state, 40, excluded=(507093,))
        world, player, props, session = self.make_player(state)
        before = props.snapshot(View.STORE)
        await self.call(session)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 30)
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertEqual(world.receipts, [])
        world.app.db.delivered.assert_not_awaited()
        freed = next(key for key, _ in
                     item_entries(props.snapshot_root(NORMAL_BAG, View.STORE)))
        with props.edit() as live:
            del live[NORMAL_BAG][freed]
        session.reply.reset_mock()
        await self.call(session)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 0)
        self.assertEqual(self.count(props, 507093), 1)
        self.assertEqual(world.app.db.delivered.await_count, 1)


class AojianReward(Harness):
    def session(self):
        self.gaps = GapRecorder()
        return SimpleNamespace(app=SimpleNamespace(gaps=self.gaps), reply=AsyncMock())

    async def test_valid_choices_reply_event_15_sorted(self):
        for chosen in ([0, 2, 5], [5, 2, 0]):
            with self.subTest(chosen=chosen):
                world, _, props, session = self.make_player(self.make_state(50))
                wire = decode_args(encode_args((chosen,)))[0]
                await imp_playtest_r2c.aojian_select_reward(
                    session, 'aojian_select_reward', wire)
                self.assertEqual(session.reply.await_args_list[-1].args, (
                    'do_aojian_event', 15, 0, {'chosen_list': sorted(chosen)}))
                self.assertEqual(world.gaps.records, [])
                self.assertEqual(props.snapshot_root('pvp_level', View.STORE),
                                 {'battle_pass_zixuan_reward': sorted(chosen)})

    async def test_invalid_choices_reply_err_data_and_do_not_raise(self):
        cases = ((), ([0, 1],), ([0, 1, 2, 3],), ([0, 0, 1],), ([0, 1, 8],),
                 ([-1, 0, 1],), ([True, 0, 1],), ([0, 1, '2'],), ([0, 1, 2.0],),
                 ((0, 1, 2),), (None,), ({0: 1},))
        for args in cases:
            with self.subTest(args=args):
                session = self.session()
                await imp_playtest_r2c.aojian_select_reward(
                    session, 'aojian_select_reward', list(args))
                self.assertEqual(session.reply.await_args_list[-1].args,
                                 ('do_aojian_event', 15, 166078, {}))
                self.assertEqual(self.gaps.records, [
                    ('playtest_r2c', 'aojian_select_reward', 'invalid_argument')])


class ForcesRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_real_force_tables_and_empty_initial_shapes(self):
        self.assertEqual(len(self.tw.rows['forces_info']), 20)
        self.assertEqual(len(self.tw.rows['force_const_config']), 1)
        self.assertIsNone(forces_panel.missing(self.tw))
        self.assertEqual(forces_panel.all_force_region(self.tw), {})
        for fid in (1, 20):
            self.assertEqual(forces_panel.force_data(self.tw, fid), {
                'fid': fid, 'force_region_data': {}, 'force_task': {},
                'force_guild_dict': {}, 'force_friend_dict': {}})
        for bad in (0, 21, -1, '1', True):
            self.assertEqual(forces_panel.force_data(self.tw, bad), {}, bad)
        first = forces_panel.vote_data(self.tw)
        self.assertEqual(first, {'vote_score': {}, 'vote_info': {},
                                 'period_advantage_num': {}})
        first['vote_score'][1] = 2
        self.assertEqual(forces_panel.vote_data(self.tw)['vote_score'], {})
        self.assertEqual(forces_panel.vote_reply(self.tw), {
            'event': 2, 'data': {'vote_score': {}, 'vote_info': {},
                                 'period_advantage_num': {}}})
        self.assertEqual(forces_panel.missing(None), 'missing_table forces_info')
        self.assertEqual(forces_panel.missing(TwData(rows={'forces_info': {}})),
                         'missing_table forces_info')
        self.assertEqual(forces_panel.missing(
            TwData(rows={'forces_info': self.tw.rows['forces_info']})),
            'missing_table force_const_config')


class Forces(Harness):
    def session(self, tw):
        self.gaps = GapRecorder()
        world = SimpleNamespace(tw=tw)
        return SimpleNamespace(app=SimpleNamespace(world=world, gaps=self.gaps),
                               reply=AsyncMock())

    async def test_three_queries_return_compliant_structures(self):
        session = self.session(self.tw)
        await imp_playtest_r2c.get_all_force_region(
            session, 'get_all_force_region', [])
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('get_all_force_region', {}))
        session.reply.reset_mock()
        await imp_playtest_r2c.get_force_data(session, 'get_force_data', [1])
        self.assertEqual(session.reply.await_args_list[-1].args, (
            'get_force_data',
            {'fid': 1, 'force_region_data': {}, 'force_task': {},
             'force_guild_dict': {}, 'force_friend_dict': {}}))
        session.reply.reset_mock()
        await imp_playtest_r2c.get_force_data(session, 'get_force_data', [20])
        self.assertEqual(session.reply.await_args_list[-1].args[1]['fid'], 20)
        session.reply.reset_mock()
        await imp_playtest_r2c.shilizhan_get_vote_data(
            session, 'shilizhan_get_vote_data', [])
        self.assertEqual(session.reply.await_args_list[-1].args, (
            'shilizhan_rpc_event', 0,
            {'event': 2, 'data': {'vote_score': {}, 'vote_info': {},
                                  'period_advantage_num': {}}}))
        self.assertEqual(self.gaps.records, [])

    async def test_unknown_invalid_and_malformed_requests_still_reply(self):
        session = self.session(self.tw)
        await imp_playtest_r2c.get_force_data(session, 'get_force_data', [21])
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('get_force_data', {}))
        self.assertEqual(self.gaps.records, [
            ('playtest_r2c', 'get_force_data', 'unknown_force_id 21')])
        for bad in (0, -1, '1', True):
            session = self.session(self.tw)
            await imp_playtest_r2c.get_force_data(session, 'get_force_data', [bad])
            self.assertEqual(session.reply.await_args_list[-1].args,
                             ('get_force_data', {}))
            self.assertEqual(self.gaps.records, [
                ('playtest_r2c', 'get_force_data', 'invalid_argument')])
        cases = (
            (imp_playtest_r2c.get_all_force_region, 'get_all_force_region',
             [1], ('get_all_force_region', {})),
            (imp_playtest_r2c.get_force_data, 'get_force_data',
             [], ('get_force_data', {})),
            (imp_playtest_r2c.get_force_data, 'get_force_data',
             [1, 2], ('get_force_data', {})),
            (imp_playtest_r2c.shilizhan_get_vote_data, 'shilizhan_get_vote_data',
             [1], ('shilizhan_rpc_event', 0,
                   {'event': 2, 'data': {'vote_score': {}, 'vote_info': {},
                                         'period_advantage_num': {}}})),
        )
        for handler, name, args, expected in cases:
            with self.subTest(name=name, args=args):
                session = self.session(self.tw)
                await handler(session, name, args)
                self.assertEqual(session.reply.await_args_list[-1].args, expected)
                self.assertEqual(self.gaps.records, [
                    ('playtest_r2c', name, 'invalid_argument')])

    async def test_missing_tables_still_reply_empty_structures(self):
        session = self.session(TwData(rows={}))
        await imp_playtest_r2c.get_all_force_region(
            session, 'get_all_force_region', [])
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('get_all_force_region', {}))
        self.assertEqual(self.gaps.records, [
            ('playtest_r2c', 'get_all_force_region',
             'missing_table forces_info')])
        session = self.session(TwData(rows={}))
        await imp_playtest_r2c.get_force_data(session, 'get_force_data', [1])
        self.assertEqual(session.reply.await_args_list[-1].args,
                         ('get_force_data', {}))
        self.assertEqual(self.gaps.records, [
            ('playtest_r2c', 'get_force_data', 'missing_table forces_info')])
        session = self.session(TwData(rows={}))
        await imp_playtest_r2c.shilizhan_get_vote_data(
            session, 'shilizhan_get_vote_data', [])
        self.assertEqual(session.reply.await_args_list[-1].args, (
            'shilizhan_rpc_event', 0,
            {'event': 2, 'data': {'vote_score': {}, 'vote_info': {},
                                  'period_advantage_num': {}}}))
        self.assertEqual(self.gaps.records, [
            ('playtest_r2c', 'shilizhan_get_vote_data',
             'missing_table forces_info')])
        partial = TwData(rows={'forces_info': self.tw.rows['forces_info']})
        session = self.session(partial)
        await imp_playtest_r2c.get_force_data(session, 'get_force_data', [3])
        self.assertEqual(session.reply.await_args_list[-1].args[1]['fid'], 3)
        self.assertEqual(self.gaps.records, [
            ('playtest_r2c', 'get_force_data',
             'missing_table force_const_config')])
        session = self.session(partial)
        await imp_playtest_r2c.shilizhan_get_vote_data(
            session, 'shilizhan_get_vote_data', [])
        self.assertEqual(session.reply.await_args_list[-1].args[0],
                         'shilizhan_rpc_event')
        self.assertEqual(self.gaps.records, [
            ('playtest_r2c', 'shilizhan_get_vote_data',
             'missing_table force_const_config')])


if __name__ == '__main__':
    unittest.main()
