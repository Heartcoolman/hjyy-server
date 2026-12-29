"""P8-C: achievement, book reading, yayun rewards and R3 chat custom equip."""
import asyncio
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p8_achieve_book as imp
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (day_play, equipment, growth, item_settings,
                           p8_achieve_book as rules, recovery)
from hjyy.services.combat import Combat
from hjyy.services.task_items import NORMAL_BAG, NormalItems, TaskItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import p8_achieve_book as sync_p8, tw_permissions
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION, R2_ROOTS, restore_r2
from hjyy.sync.schema import View

NOW = int(datetime(2026, 3, 2, 12, tzinfo=day_play.TZ).timestamp())
REBACK_NOW = int(datetime(2022, 8, 20, 12, tzinfo=day_play.TZ).timestamp())
RPCS = RpcCatalog.load(EXPORT)


def merged_schema(catalog=CATALOG):
    chat = catalog.children['chat']
    activity = catalog.children['activity_info']
    return replace(catalog, children={
        **catalog.children,
        **sync_p8.ROOTS,
        'chat': replace(chat, children={**chat.children, **sync_p8.CHAT_CHILDREN}),
        'activity_info': replace(activity, children={
            **activity.children, **sync_p8.ACTIVITY_CHILDREN}),
    })


SCHEMA = merged_schema()


class GapRecorder:
    def __init__(self):
        self.records = []

    def record(self, category, subject, reason, *, session=None):
        self.records.append((category, subject, reason))


class SchemaAndRoutes(unittest.TestCase):
    def test_roots_and_chat_children_pass_tw_permissions(self):
        self.assertEqual(set(sync_p8.ROOTS), {
            'achievement', 'fetch_book_reward_got', 'yayun_achieve',
            'yayun_shop_data', 'book_read_got'})
        self.assertFalse(set(sync_p8.ROOTS) & (set(R2_ROOTS) | {'chat', 'book_stuffs_got',
                                                               'book_reward_got'}))
        self.assertTrue(set(sync_p8.CHAT_CHILDREN) <= {
            'custom_show', 'custom_show_expire_ts', 'custom_show_extra'})
        chat = SCHEMA.children['chat']
        self.assertIs(chat.children['custom_show_expire_ts'].kind, dict)
        self.assertIn('touxiang', chat.children['custom_show_expire_ts'].children)
        self.assertEqual(len(chat.children['custom_show_expire_ts'].children), 9)
        self.assertEqual(chat.flags, CATALOG.children['chat'].flags)
        self.assertIn('yayun_reback_info', SCHEMA.children['activity_info'].children)
        groups = dict(tw_permissions._GROUPS)
        groups.update(sync_p8.PERMISSIONS_GROUPS)
        with patch.object(tw_permissions, '_GROUPS', groups):
            tw_permissions._members.cache_clear()
            try:
                tw_permissions.verify_permissions(SCHEMA)
            finally:
                tw_permissions._members.cache_clear()

    def test_restore_defaults_and_r2_values(self):
        state = {
            'chat': {'custom_show_expire_ts': {'touxiang': {137: -1}}},
            'activity_info': {'small_gift': {10086: {'free_gift_ts': NOW}}},
            'book_reward_got': {},
        }
        sync_p8.restore(state)
        sync_p8.restore(state)
        self.assertEqual(state['chat']['custom_show_expire_ts']['touxiang'], {137: -1})
        for key in sync_p8.CUSTOM_KEYS:
            self.assertIn(key, state['chat']['custom_show_expire_ts'])
        self.assertEqual(state['book_read_got'], {})
        self.assertEqual(state['book_reward_got'], {})
        self.assertEqual(state['fetch_book_reward_got'], {})
        self.assertEqual(state['achievement'], {
            'achievements': {}, 'finish_achievements': [], 'achieve_point': 0,
            'season_to_score': {}, 'season_claims': {},
            'showing_achievements': [], 'tag_achievements': []})
        self.assertEqual(state['yayun_achieve']['new_achievements'], {})
        self.assertEqual(state['yayun_shop_data'], {})
        self.assertEqual(state['activity_info']['yayun_reback_info'],
                         {'data_index': 1, 'reward_theme': []})
        self.assertEqual(state['activity_info']['small_gift'][10086]['free_gift_ts'], NOW)
        self.assertNotIn('yayun_reback', state)
        SCHEMA.validate(state)

    def test_ten_routes_load_without_duplicates(self):
        registry = Registry(catalog=RPCS).current
        expected = {
            'achievement_get_reward': (1,),
            'show_achievement': (1, 2),
            'tianjige_get_friend_achievement': (0,),
            'rpc_finish_read_book': (1,),
            'rpc_yayun_reback_event': (1,),
            'rpc_yayun_show_refresh': (0,),
            'rpc_sort_yayun_group': (1,),
            'yayun_bitch_buy_jinfangxiu': (1,),
            'chat_use_custom_show': (2,),
            'chat_use_custom_show_extra': (2,),
        }
        module = registry.modules['imp_p8_achieve_book']
        self.assertEqual(set(module), set(expected))
        for name, arity in expected.items():
            method = registry.by_name[name]
            self.assertIs(module[name], method)
            self.assertEqual(method.arity, arity)
            self.assertEqual(method.requires, 'catalog')
            evidence = RPCS.get(calculate_rpc_index(name))
            self.assertIn('C2S', evidence.directions)
            self.assertTrue(method.signatures.issubset(evidence.sampled_arities))
        names = [name for routes in registry.modules.values() for name in routes]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(registry.by_index), len(registry.by_name))
        for reply in ('chat_do_event', 'achievement_do_event',
                      'tianjige_get_friend_achievement_back',
                      'rpc_sort_yayun_group_back', 'rpc_yayun_reback_event'):
            self.assertIn('S2C', RPCS.get(calculate_rpc_index(reply)).directions)


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_roll_reward_components_and_gaps(self):
        self.assertEqual(rules.roll_reward(self.tw, 51037, 90),
                         rules.Roll((), 20000, 0, 0, ()))
        item = rules.roll_reward(self.tw, 44093, 50)
        self.assertEqual((item.items, item.gold, item.gaps), (((339863, 1),), 20000, ()))
        token = rules.roll_reward(self.tw, 58002, 50)
        self.assertEqual(token, rules.Roll((), 0, 0, 0, ('reward_token_unavailable',)))
        score = rules.roll_reward(self.tw, 110318, 50)
        self.assertEqual(score, rules.Roll((), 0, 0, 0, ('reward_gamescore_unavailable',)))
        sub = rules.roll_reward(self.tw, 46278, 50)
        self.assertEqual((sub.items, sub.gold), (((390043, 1),), 10000))
        book = rules.roll_reward(self.tw, 21002, 50)
        self.assertEqual((book.items, book.exp, book.gaps),
                         (((339128, 1),), 1000, ('reward_token_unavailable',)))
        with self.assertRaises(day_play.Unsupported):
            rules.roll_reward(self.tw, 51037, 50, depth=4)

    def test_yayun_level_ranges(self):
        self.assertEqual(rules.yayun_level(self.tw, 0), 1)
        self.assertEqual(rules.yayun_level(self.tw, 15), 1)
        self.assertEqual(rules.yayun_level(self.tw, 16), 2)
        self.assertEqual(rules.yayun_level(self.tw, 36), 3)
        self.assertEqual(rules.yayun_level(self.tw, 125), 3)
        self.assertEqual(rules.yayun_level(self.tw, 126), 4)
        self.assertEqual(rules.yayun_level(self.tw, 1066), 7)
        self.assertEqual(rules.yayun_level(TwData(rows={}), 9999), 1)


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
        restore_r2(state)
        sync_p8.restore(state)
        return state

    def count(self, props, no):
        bag = props.snapshot_root(NORMAL_BAG, View.STORE)
        return sum(entry['wrap_count'] for _, entry in item_entries(bag)
                   if entry['No'] == no)

    def bind_of(self, props, no):
        bag = props.snapshot_root(NORMAL_BAG, View.STORE)
        return {entry.get('bind', 0) for _, entry in item_entries(bag) if entry['No'] == no}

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

    def make_player(self, state, schema=SCHEMA):
        props = Properties(1, schema, LIVE_VERSION, state)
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

    async def call(self, name, session, *args, now=NOW):
        wire = decode_args(encode_args(args))[0]
        with patch.object(imp, 'time', SimpleNamespace(time=lambda: now)):
            await imp.ROUTES[name].handler(session, name, wire)

    @staticmethod
    def replies(session):
        return [call.args for call in session.reply.await_args_list]


class ChatCustom(Harness):
    async def test_r3_equip_unlock_locked_and_unequip(self):
        state = self.make_state(50)
        state['chat']['custom_show_expire_ts']['touxiang'][137] = -1
        state['chat']['custom_show_expire_ts']['liaotiankuang'][5] = NOW + 600
        state['chat']['custom_show_expire_ts']['mingzi_diban'][7] = NOW - 1
        world, player, props, session = self.make_player(state)

        await self.call('chat_use_custom_show', session, b'touxiang', 137)
        self.assertEqual(self.replies(session), [
            ('chat_do_event', {'event': 11, 'errcode': 0, 'data': {}})])
        self.assertEqual(props.snapshot_root('chat', View.STORE)['custom_show'],
                         {'touxiang': 137})
        self.assertEqual(world.flushed, 1)
        self.assertEqual(world.app.db.delivered.await_count, 1)
        self.assertEqual(world.gaps.records, [])

        session.reply.reset_mock()
        await self.call('chat_use_custom_show', session, b'touxiang', 999)
        self.assertEqual(self.replies(session), [
            ('chat_do_event', {'event': 11, 'errcode': 800271, 'data': {}})])
        self.assertEqual(props.snapshot_root('chat', View.STORE)['custom_show'],
                         {'touxiang': 137})
        self.assertEqual(world.gaps.records, [
            ('p8c', 'chat_use_custom_show', 'chat_not_unlocked')])
        self.assertEqual(len(world.receipts), 1)
        self.assertEqual(world.app.db.delivered.await_count, 1)

        session.reply.reset_mock()
        await self.call('chat_use_custom_show', session, 'liaotiankuang', 5)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 0)
        self.assertEqual(props.snapshot_root('chat', View.STORE)['custom_show']
                         ['liaotiankuang'], 5)

        session.reply.reset_mock()
        await self.call('chat_use_custom_show', session, b'mingzi_diban', 7)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 800271)

        session.reply.reset_mock()
        await self.call('chat_use_custom_show', session, b'touxiang', 0)
        self.assertEqual(self.replies(session), [
            ('chat_do_event', {'event': 11, 'errcode': 0, 'data': {}})])
        self.assertNotIn('touxiang', props.snapshot_root('chat', View.STORE)['custom_show'])
        self.assertEqual(world.app.db.delivered.await_count, 3)

        session.reply.reset_mock()
        await self.call('chat_use_custom_show', session, b'unknown_key', 1)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 800268)
        session.reply.reset_mock()
        await self.call('chat_use_custom_show', session, b'touxiang', '137')
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 800270)

    async def test_head_icon_default_and_extra_toggle(self):
        state = self.make_state(50)
        world, player, props, session = self.make_player(state)
        await self.call('chat_use_custom_show', session, b'head_icon', 163)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 0)
        self.assertEqual(props.snapshot_root('chat', View.STORE)['custom_show'],
                         {'head_icon': 163})

        session.reply.reset_mock()
        await self.call('chat_use_custom_show_extra', session, 'custom_player_bg',
                        {'invisible_to_self': True})
        self.assertEqual(self.replies(session), [
            ('chat_do_event', {'event': 54, 'errcode': 0, 'data': {}})])
        extra = props.snapshot_root('chat', View.STORE)['custom_show_extra']
        self.assertIs(extra['custom_player_bg']['invisible_to_self'], True)

        session.reply.reset_mock()
        await self.call('chat_use_custom_show_extra', session, 'touxiang',
                        {'invisible_to_self': True})
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 800270)
        session.reply.reset_mock()
        await self.call('chat_use_custom_show_extra', session, 'custom_player_bg',
                        {'invisible_to_self': 'yes'})
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 800270)
        self.assertEqual(world.gaps.records, [
            ('p8c', 'chat_use_custom_show_extra', 'chat_extra_unsupported_key'),
            ('p8c', 'chat_use_custom_show_extra', 'chat_extra_invalid_payload')])


class Achievement(Harness):
    def finished(self, state, aids):
        for aid in aids:
            state['achievement']['achievements'][str(aid)] = {
                'finish': 1, 'reward': 0, 'time': NOW}
        state['achievement']['finish_achievements'] = list(aids)

    async def test_claim_gold_point_and_duplicate(self):
        state = self.make_state(90)
        self.finished(state, [1010109])
        world, player, props, session = self.make_player(state)
        await self.call('achievement_get_reward', session, 1010109)
        self.assertEqual(self.replies(session), [
            ('achievement_do_event', {'event': 2, 'errcode': 0, 'data': {}})])
        self.assertEqual(world.gaps.records, [])
        saved = props.snapshot(View.STORE)
        self.assertEqual(saved['base']['gold'], 20000)
        self.assertEqual(saved['achievement']['achieve_point'], 1)
        self.assertEqual(saved['achievement']['achievements']['1010109']['reward'], 1)
        self.assertEqual((world.flushed, world.app.db.delivered.await_count), (1, 1))

        session.reply.reset_mock()
        await self.call('achievement_get_reward', session, 1010109)
        self.assertEqual(self.replies(session), [
            ('achievement_do_event', {'event': 2, 'errcode': 121774, 'data': {}})])
        self.assertEqual(props.snapshot_root('base', View.STORE)['gold'], 20000)
        self.assertEqual(len(world.receipts), 1)
        self.assertEqual(world.gaps.records, [
            ('p8c', 'achievement_get_reward', 'achievement_reward_already')])

        session.reply.reset_mock()
        # Level milestones now complete naturally. This level 90 character
        # has not reached the level 100 award.
        await self.call('achievement_get_reward', session, 1010110)
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 3)
        session.reply.reset_mock()
        await self.call('achievement_get_reward', session, '1010109')
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 3)
        self.assertEqual(world.app.db.delivered.await_count, 1)

    async def test_claim_item_sub_reward_silver_and_unsupported_token(self):
        state = self.make_state(50)
        self.finished(state, [6010619, 2010117, 25010130, 11960101])
        world, player, props, session = self.make_player(state)

        await self.call('achievement_get_reward', session, 6010619)
        self.assertEqual(self.replies(session)[-1][1]['errcode'], 0)
        self.assertEqual(self.count(props, 339863), 1)
        self.assertEqual(props.snapshot_root('base', View.STORE)['gold'], 20000)
        self.assertEqual(props.snapshot_root('achievement', View.STORE)['achieve_point'], 10)

        session.reply.reset_mock()
        await self.call('achievement_get_reward', session, 2010117)
        self.assertEqual(self.replies(session)[-1][1]['errcode'], 0)
        bag = props.snapshot_root('dzp_stuffs_data', View.STORE)
        self.assertEqual(sum(v['wrap_count'] for _, v in item_entries(bag) if v['No'] == 390043), 1)
        self.assertEqual(self.count(props, 390043), 0)
        self.assertEqual(props.snapshot_root('base', View.STORE)['gold'], 30000)
        self.assertEqual(props.snapshot_root('achievement', View.STORE)['achieve_point'], 12)

        session.reply.reset_mock()
        await self.call('achievement_get_reward', session, 25010130)
        self.assertEqual(self.replies(session)[-1][1]['errcode'], 0)
        self.assertEqual(props.snapshot_root('base', View.STORE)['silver'], 2000)

        session.reply.reset_mock()
        await self.call('achievement_get_reward', session, 11960101)
        self.assertEqual(self.replies(session)[-1][1]['errcode'], 1)
        self.assertEqual(world.gaps.records, [
            ('p8c', 'achievement_get_reward', 'reward_gamescore_unavailable')])
        entry = props.snapshot_root('achievement', View.STORE)['achievements']['11960101']
        self.assertEqual(entry['reward'], 0)
        self.assertEqual(len(world.receipts), 3)

    async def test_bad_decimal_show_and_purchase_keys_do_not_commit(self):
        state = self.make_state(50)
        self.finished(state, [1010109])
        world, player, props, session = self.make_player(state)
        for key in ('²', '1' * 5000):
            await self.call('show_achievement', session, {key: 1})
            self.assertEqual(self.replies(session)[-1][1]['errcode'], 3)
            await self.call('yayun_bitch_buy_jinfangxiu', session, {key: 1})
            self.assertEqual(world.gaps.records[-1][-1], 'invalid_argument')
        self.assertFalse(world.receipts)
        await self.call('show_achievement', session, {'1010109': 1})
        self.assertEqual(self.replies(session)[-1][1]['errcode'], 0)

    async def test_show_achievement_one_and_two_arg_payloads(self):
        state = self.make_state(50)
        self.finished(state, [1010109, 1010101, 1010102, 1010103, 1010104])
        world, player, props, session = self.make_player(state)

        await self.call('show_achievement', session, {1010109: True, 1010101: True})
        self.assertEqual(self.replies(session), [
            ('achievement_do_event',
             {'event': 3, 'errcode': 0, 'data': {'aids': {1010109: 0, 1010101: 1}}})])
        self.assertEqual(props.snapshot_root('achievement', View.STORE)['showing_achievements'],
                         [1010109, 1010101])

        session.reply.reset_mock()
        await self.call('show_achievement', session, 1010102, 1)
        self.assertEqual(self.replies(session), [
            ('achievement_do_event',
             {'event': 3, 'errcode': 0,
              'data': {'aids': {1010109: 0, 1010101: 1, 1010102: 2}}})])
        self.assertEqual(props.snapshot_root('achievement', View.STORE)['showing_achievements'],
                         [1010109, 1010101, 1010102])

        session.reply.reset_mock()
        await self.call('show_achievement', session, {1010109: 0})
        self.assertEqual(props.snapshot_root('achievement', View.STORE)['showing_achievements'],
                         [1010101, 1010102])

        session.reply.reset_mock()
        await self.call('show_achievement', session, {1010103: 1, 1010104: 1})
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 3)
        self.assertEqual(world.gaps.records[-1],
                         ('p8c', 'show_achievement', 'too_many_showing'))

        session.reply.reset_mock()
        await self.call('show_achievement', session, {'bad': 1})
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 3)
        session.reply.reset_mock()
        await self.call('show_achievement', session, 1010106, 1)  # 60 required, currently 50
        self.assertEqual(session.reply.await_args_list[-1].args[1]['errcode'], 3)
        self.assertEqual(world.gaps.records[-1],
                         ('p8c', 'show_achievement', 'achievement_not_finished'))

    async def test_tianjige_friend_achievement_replies_empty_dict(self):
        state = self.make_state(50)
        world, player, props, session = self.make_player(state)
        await self.call('tianjige_get_friend_achievement', session)
        self.assertEqual(self.replies(session), [
            ('tianjige_get_friend_achievement_back', 0, {})])
        self.assertEqual(world.gaps.records, [
            ('p8c', 'tianjige_get_friend_achievement',
             'friend_achievement_dongtai_unavailable')])
        self.assertEqual(world.receipts, [])
        session.reply.reset_mock()
        await self.call('tianjige_get_friend_achievement', session, 1)
        self.assertEqual(session.reply.await_args_list[-1].args[1:],
                         (0, {}))
        self.assertIn(('p8c', 'tianjige_get_friend_achievement', 'invalid_argument'),
                      world.gaps.records)


class BookRead(Harness):
    async def test_finish_read_grants_partial_reward_once(self):
        state = self.make_state(50)
        state['book_stuffs_got'] = {820400: 1}
        world, player, props, session = self.make_player(state)
        await self.call('rpc_finish_read_book', session, 820400)
        session.reply.assert_not_awaited()
        self.assertEqual(world.flushed, 1)
        self.assertEqual(world.app.db.delivered.await_count, 1)
        self.assertEqual(world.gaps.records, [
            ('p8c', 'rpc_finish_read_book', 'reward_token_unavailable')])
        saved = props.snapshot(View.STORE)
        self.assertEqual(saved['base']['exp'], self.tw.level_start(50) + 1000)
        self.assertEqual(saved['base']['level'], 50)
        self.assertEqual(saved['book_read_got'], {820400: 1})
        self.assertEqual(saved['book_reward_got'], {820400: 1})
        self.assertEqual(self.count(props, 339128), 1)

        await self.call('rpc_finish_read_book', session, 820400)
        self.assertEqual(len(world.receipts), 1)
        self.assertEqual(world.app.db.delivered.await_count, 1)
        self.assertEqual(self.count(props, 339128), 1)
        self.assertEqual(world.gaps.records[-1],
                         ('p8c', 'rpc_finish_read_book', 'book_already_read'))

    async def test_token_only_book_records_progress_without_reward_flag(self):
        state = self.make_state(50)
        state['book_stuffs_got'] = {830400: 1}
        world, player, props, session = self.make_player(state)
        await self.call('rpc_finish_read_book', session, 830400)
        session.reply.assert_not_awaited()
        saved = props.snapshot(View.STORE)
        self.assertEqual(saved['book_read_got'], {830400: 1})
        self.assertEqual(saved.get('book_reward_got', {}), {})
        self.assertEqual(saved['base']['exp'], self.tw.level_start(50))
        self.assertEqual(world.gaps.records, [
            ('p8c', 'rpc_finish_read_book', 'reward_token_unavailable'),
            ('p8c', 'rpc_finish_read_book', 'book_first_reward_unavailable')])

    async def test_unknown_unowned_and_invalid_finish_do_not_commit(self):
        state = self.make_state(50)
        world, player, props, session = self.make_player(state)
        await self.call('rpc_finish_read_book', session, 820400)
        self.assertEqual(world.gaps.records,
                         [('p8c', 'rpc_finish_read_book', 'book_not_owned')])
        await self.call('rpc_finish_read_book', session, 999999)
        self.assertEqual(world.gaps.records[-1],
                         ('p8c', 'rpc_finish_read_book', 'unknown_book_content'))
        await self.call('rpc_finish_read_book', session, '820400')
        self.assertEqual(world.gaps.records[-1],
                         ('p8c', 'rpc_finish_read_book', 'invalid_argument'))
        self.assertEqual(world.receipts, [])
        session.reply.assert_not_awaited()
        self.assertEqual(world.app.db.delivered.await_count, 0)


class Yayun(Harness):
    async def test_show_refresh_sets_show_ts_once(self):
        state = self.make_state(50)
        world, player, props, session = self.make_player(state)
        await self.call('rpc_yayun_show_refresh', session, now=NOW)
        self.assertEqual(props.snapshot_root('yayun_achieve', View.STORE)['show_ts'], NOW)
        self.assertEqual((len(world.receipts), world.flushed), (1, 1))
        await self.call('rpc_yayun_show_refresh', session, now=NOW + 60)
        self.assertEqual(props.snapshot_root('yayun_achieve', View.STORE)['show_ts'], NOW)
        self.assertEqual(len(world.receipts), 1)
        session.reply.assert_not_awaited()

    async def test_sort_yayun_group_saves_index_metadata(self):
        state = self.make_state(50)
        state['yayun_achieve']['new_achievements'] = {
            'is_init': 1, '555': {'index': 0}}
        world, player, props, session = self.make_player(state)
        await self.call('rpc_sort_yayun_group', session, ['10101', '10102'])
        self.assertEqual(self.replies(session), [
            ('rpc_sort_yayun_group_back', 0, {})])
        saved = props.snapshot_root('yayun_achieve', View.STORE)['new_achievements']
        self.assertEqual(saved, {
            'is_init': 1, 'is_group_init': 1,
            '10101': {'index': 0}, '10102': {'index': 1}})
        self.assertEqual(world.gaps.records, [])

        for bad in ([], ['abc'], [10101], ['1', '1']):
            session.reply.reset_mock()
            await self.call('rpc_sort_yayun_group', session, bad)
            self.assertEqual(self.replies(session), [
                ('rpc_sort_yayun_group_back', 3, {})])
        self.assertEqual(len(world.receipts), 1)

    async def test_reback_window_rewards_duplicate_and_mirror(self):
        from hjyy.services.outfits import item_view

        def qualified(theme):
            data = self.make_state(50)
            base = data['base']
            base['body_type'] = self.tw.get('school_show', base['school'])['bodytype'][0]
            views = data.setdefault('equip_views', {}).setdefault('has_views', {})
            themes, groups = rules._reback_tables()
            for no, row in themes.items():
                if no <= theme:
                    for key in row['view'][:row['collect_num']]:
                        for number in groups[key]['stuff_ids']:
                            item = self.tw.get('stuff_items', number)
                            views[item_view(item, base['school'], base['body_type'])] = -1
            rules.recalculate_yayun(data, self.tw)
            return data

        payload = {'event': '_yayun_reback_get_reward', 'theme_id': 1}
        world, player, props, session = self.make_player(self.make_state(50))
        await self.call('rpc_yayun_reback_event', session, payload, now=REBACK_NOW)
        self.assertEqual(self.replies(session), [
            ('rpc_yayun_reback_event', 122958, dict(payload, err=122958))])
        self.assertEqual(world.gaps.records, [
            ('p8c', 'rpc_yayun_reback_event', 'reback_incomplete')])
        self.assertEqual(self.count(props, 3105246), 0)
        self.assertFalse(world.receipts)

        world, player, props, session = self.make_player(qualified(1))
        await self.call('rpc_yayun_reback_event', session, payload, now=REBACK_NOW)
        self.assertEqual(self.replies(session), [
            ('rpc_yayun_reback_event', 0,
             {'err': 0, 'event': '_yayun_reback_get_reward', 'theme_id': 1})])
        self.assertEqual(world.gaps.records, [])
        saved = props.snapshot(View.STORE)
        self.assertEqual(saved['activity_info']['yayun_reback_info'],
                         {'data_index': 1, 'reward_theme': [1]})
        self.assertEqual(self.count(props, 3105246), 1)
        self.assertEqual(self.bind_of(props, 3105246), {1})
        self.assertEqual((world.flushed, world.app.db.delivered.await_count), (1, 1))

        session.reply.reset_mock()
        await self.call('rpc_yayun_reback_event', session, payload, now=REBACK_NOW)
        self.assertEqual(self.replies(session), [
            ('rpc_yayun_reback_event', 122962,
             {'err': 122962, 'event': '_yayun_reback_get_reward', 'theme_id': 1})])
        self.assertEqual(self.count(props, 3105246), 1)
        self.assertEqual(len(world.receipts), 1)

        session.reply.reset_mock()
        await self.call('rpc_yayun_reback_event', session, payload, now=NOW)
        self.assertEqual(session.reply.await_args_list[-1].args[1], 122960)
        before = int(datetime(2022, 8, 12, 4, 59, tzinfo=day_play.TZ).timestamp())
        session.reply.reset_mock()
        await self.call('rpc_yayun_reback_event', session, payload, now=before)
        self.assertEqual(session.reply.await_args_list[-1].args[1], 122959)
        session.reply.reset_mock()
        await self.call('rpc_yayun_reback_event', session,
                        {'event': '_yayun_reback_get_reward', 'theme_id': 9},
                        now=REBACK_NOW)
        self.assertEqual(session.reply.await_args_list[-1].args[1], 122961)
        session.reply.reset_mock()
        await self.call('rpc_yayun_reback_event', session,
                        {'event': 'other', 'theme_id': 1}, now=REBACK_NOW)
        self.assertEqual(session.reply.await_args_list[-1].args[1], 122961)
        self.assertEqual(len(world.receipts), 1)

        world, player, props, session = self.make_player(qualified(4))
        await self.call('rpc_yayun_reback_event', session,
                        {'event': '_yayun_reback_get_reward', 'theme_id': 4},
                        now=REBACK_NOW)
        self.assertEqual(session.reply.await_args_list[-1].args[1], 0)
        self.assertEqual(self.count(props, 508264), 1)
        self.assertEqual(self.count(props, 3391229), 1)
        self.assertEqual(self.bind_of(props, 508264), {0})

    async def test_jfx_buy_charges_diamond_grants_and_enforces_limits(self):
        state = self.make_state(50)
        state['base'].setdefault('festival_coins', {})[2000] = 500
        state['yayun_achieve']['charm_score'] = 1066
        world, player, props, session = self.make_player(state)
        await self.call('yayun_bitch_buy_jinfangxiu', session, {1: 2})
        self.assertEqual(world.gaps.records, [])
        self.assertEqual(props.snapshot_root('base', View.STORE)['festival_coins'][2000], 300)
        self.assertEqual(self.count(props, 301820), 2)
        self.assertEqual(props.snapshot_root('yayun_shop_data', View.STORE),
                         {1: {'count': 2}})
        session.reply.assert_not_awaited()

        await self.call('yayun_bitch_buy_jinfangxiu', session, {51: 2})
        self.assertEqual(props.snapshot_root('base', View.STORE)['festival_coins'][2000], 110)
        self.assertEqual(self.count(props, 301820), 4)
        self.assertEqual(self.bind_of(props, 301820), {0, 1})
        self.assertEqual(props.snapshot_root('yayun_shop_data', View.STORE)[51],
                         {'count': 2})

        receipts = len(world.receipts)
        await self.call('yayun_bitch_buy_jinfangxiu', session, {51: 19})
        self.assertEqual(world.gaps.records, [('p8c', 'yayun_bitch_buy_jinfangxiu',
                                               'jfx_limit_reached')])
        self.assertEqual(len(world.receipts), receipts)
        self.assertEqual(props.snapshot_root('base', View.STORE)['festival_coins'][2000], 110)

        state = self.make_state(50)
        state['base'].setdefault('festival_coins', {})[2000] = 500
        world, player, props, session = self.make_player(state)
        await self.call('yayun_bitch_buy_jinfangxiu', session, {51: 1})
        self.assertEqual(world.gaps.records, [('p8c', 'yayun_bitch_buy_jinfangxiu',
                                               'jfx_shop_locked')])
        self.assertEqual(world.receipts, [])
        await self.call('yayun_bitch_buy_jinfangxiu', session, {1: 1})
        self.assertEqual(self.count(props, 301820), 1)

        state = self.make_state(50)
        state['base'].setdefault('festival_coins', {})[2000] = 50
        state['yayun_achieve']['charm_score'] = 1066
        world, player, props, session = self.make_player(state)
        await self.call('yayun_bitch_buy_jinfangxiu', session, {1: 1})
        self.assertEqual(world.gaps.records, [('p8c', 'yayun_bitch_buy_jinfangxiu',
                                               'jfx_not_enough_currency')])
        await self.call('yayun_bitch_buy_jinfangxiu', session, {999: 1})
        self.assertEqual(world.gaps.records[-1],
                         ('p8c', 'yayun_bitch_buy_jinfangxiu', 'unknown_jfx_item'))
        await self.call('yayun_bitch_buy_jinfangxiu', session, {1: 0})
        self.assertEqual(world.gaps.records[-1],
                         ('p8c', 'yayun_bitch_buy_jinfangxiu', 'invalid_argument'))
        self.assertEqual(world.receipts, [])
        self.assertEqual(self.count(props, 301820), 0)


if __name__ == '__main__':
    unittest.main()
