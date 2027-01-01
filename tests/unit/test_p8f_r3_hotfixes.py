"""P8-F R3 hotfixes: rebuild loop, diamond unlock, rank/guide/movement edges.

No pytest. Client evidence lives in the docstrings of imp_equip_guild_r2.py,
imp_p8f_r3.py, sync/p8_r3.py and services/{equip_rebuild,xiuwei_rank,guides,
movement}.py.
"""
import asyncio
import copy
from collections import Counter
import random
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from hjyy.entities.avatar_members import imp_equip_guild_r2, imp_p8f_r3, imp_xiuwei_rank
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.entity_id import IdCodec
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (chapter, diamonds, equip_rebuild, equipment, growth, guides,
                           mail, xiuwei_rank)
from hjyy.services.diamonds import DiamondItems
from hjyy.services.movement import Limits, MoveError, Travel
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import p8_r3, tw_permissions
from hjyy.storage import emails as email_store
from hjyy.sync.engine import Properties
from hjyy.sync.equipment import BAG
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import Rule, View
from scripts import build_rpc_catalog as rpc_tool

REBUILDABLE = 101103
STUFF, PROTECTOR, REBUILD_GOLD = 310002, 359001, 10000
UNLOCK_ITEM = 3169117
UNLOCK_EMAIL = 128


def merged_catalog():
    return Rule(CATALOG.kind, CATALOG.flags,
                children={**CATALOG.children, **p8_r3.ROOTS})


class Gaps:
    """Same key shape as hjyy.diagnostics.gaps.Gaps without a journal."""

    def __init__(self):
        self.counts = Counter()

    def record(self, category, subject, reason, *, session=None):
        self.counts[(category, subject, reason)] += 1

    def error(self, error, session=None):
        self.counts[('runtime', type(error).__name__)] += 1


def character(tw, items, gems, *, level=89, gold=10 ** 7):
    state = dict(base=dict(school=1, level=level, exp=tw.level_start(level), gold=gold),
                 attr=dict(HP=100, HP_MAX=100))
    items.initialize(state)
    gems.initialize(state)
    equipment.initialize(state, tw)
    growth.initialize(state, tw)
    return state


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = rpc_tool.RpcCatalog.load(
            rpc_tool.EXPORT / 'rpc_catalog_full.json',
            compat=rpc_tool.EXPORT / 'rpc_names_compat.json')

    def test_new_routes_carry_client_evidence(self):
        current = Registry(catalog=self.catalog).current
        self.assertEqual(set(current.modules['imp_p8f_r3']),
                         {'rpc_diamond_new_prop_unlock'})
        self.assertEqual(current.by_name['rpc_diamond_new_prop_unlock'].signatures, {(1, 0)})
        self.assertEqual(current.by_name['equip_rebuild_confirm'].signatures, {(1, 0)})
        evidence = self.catalog.get(calculate_rpc_index('rpc_diamond_new_prop_unlock'))
        self.assertIn('C2S', evidence.directions)
        self.assertEqual(evidence.c2s_sample_callers[0].scope,
                         'CharacterPropertyBase._dmg_lock_click')


class RebuildLoop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.gems = DiamondItems.load(cls.tw)

    def pair(self):
        state = character(self.tw, self.items, self.gems)
        with patch('hjyy.services.equipment.randint', side_effect=lambda a, b: (a + b) // 2):
            key = equipment.grant(state, self.tw, REBUILDABLE)
        self.items.grant(state, STUFF, 80)
        self.items.grant(state, PROTECTOR, 5)
        return state, key

    def count(self, state, no):
        return sum(stack['wrap_count'] for _, stack in item_entries(state[NORMAL_BAG])
                   if stack['No'] == no)

    def test_preview_keeps_base_and_confirm_replaces_it(self):
        state, key = self.pair()
        base = copy.deepcopy(state[BAG][key]['BASE_ATTR'])
        self.assertEqual(equip_rebuild.preview(
            state, self.tw, key.encode(), False, rng=random.Random(3)), 0)
        item = state[BAG][key]
        pending = copy.deepcopy(item['REBUILD_BASE_ATTR'])
        self.assertEqual(item['BASE_ATTR'], base)
        self.assertTrue(pending and item['REBUILD_BASE_ATTR_RATE'])
        # The real item schema accepts the pending roll: validate is not patched.
        equipment.validate(state, self.tw)
        self.assertEqual(self.count(state, STUFF), 80 - 8)
        self.assertEqual(self.count(state, PROTECTOR), 5)
        self.assertEqual(state['base']['gold'], 10 ** 7 - REBUILD_GOLD)
        self.assertEqual(equip_rebuild.confirm(state, self.tw, key.encode()), 0)
        item = state[BAG][key]
        self.assertEqual(item['BASE_ATTR'], pending)
        self.assertEqual((item['REBUILD_BASE_ATTR'], item['REBUILD_BASE_ATTR_RATE']), ({}, {}))
        equipment.validate(state, self.tw)
        self.assertEqual(equip_rebuild.confirm(state, self.tw, key.encode()),
                         equip_rebuild.REBUILD_NO_ATTRS)

    def test_protector_never_lowers_a_current_attribute(self):
        state, key = self.pair()
        base = state[BAG][key]['BASE_ATTR']
        self.assertEqual(equip_rebuild.preview(
            state, self.tw, key.encode(), True, rng=random.Random(1)), 0)
        pending = state[BAG][key]['REBUILD_BASE_ATTR']
        names = [name for name in base if not name.endswith('_rat')]
        self.assertTrue(all(pending[name] >= base[name] for name in names))
        self.assertTrue(any(pending[name] > base[name] for name in names))
        self.assertEqual(self.count(state, PROTECTOR), 4)
        equipment.validate(state, self.tw)


class RebuildRoute(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        items, gems = NormalItems.load(self.tw), DiamondItems.load(self.tw)
        state = character(self.tw, items, gems)
        with patch('hjyy.services.equipment.randint', side_effect=lambda a, b: (a + b) // 2):
            self.key = equipment.grant(state, self.tw, REBUILDABLE)
        items.grant(state, STUFF, 80)
        items.grant(state, PROTECTOR, 1)
        self.props = Properties(1, CATALOG, LIVE_VERSION, state)
        world = self.world = SimpleNamespace(tw=self.tw, players={}, flushed=0, receipts=[])

        async def change_locked(player, operation, mutate):
            with self.props.edit() as draft:
                result = mutate(draft)
            receipt = f'receipt-{len(world.receipts)}'
            world.receipts.append((operation, result))
            return receipt

        async def flush_owner(player):
            world.flushed += 1

        world.change_locked = change_locked
        world.flush_owner = flush_owner
        app = SimpleNamespace(world=world, db=SimpleNamespace(delivered=AsyncMock()),
                              config=SimpleNamespace(catalog_items=True, level_cap=None),
                              gaps=Gaps())
        world.app = app
        self.session = SimpleNamespace(
            app=app, reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()),
            state='IN_GAME', log=Mock(), entity=SimpleNamespace(guid=1),
            char=SimpleNamespace(id=b'\x00' * 11 + b'\x07', school=1))
        player = SimpleNamespace(actor=SimpleNamespace(properties=self.props),
                                 session=self.session, lock=asyncio.Lock(), pending=False)
        world.players[1] = player

    async def test_preview_then_confirm_completes_the_client_loop(self):
        key = self.key.encode()
        await imp_equip_guild_r2.operate_equip(self.session, 'equip_rebuild', (key, 1))
        self.assertEqual(self.session.reply.await_args.args,
                         ('rpc_equip_studio', 'rebuild', 0, {}))
        item = self.props.snapshot_root(BAG, View.STORE)[self.key]
        pending = copy.deepcopy(item['REBUILD_BASE_ATTR'])
        self.assertTrue(pending and item['REBUILD_BASE_ATTR_RATE'])
        equipment.validate(self.props.snapshot(View.STORE), self.tw)
        await imp_equip_guild_r2.operate_equip(self.session, 'equip_rebuild_confirm', (key,))
        self.assertEqual(self.session.reply.await_args.args,
                         ('rpc_equip_studio', 'rebuild_confirm', 0, {}))
        item = self.props.snapshot_root(BAG, View.STORE)[self.key]
        self.assertEqual(item['BASE_ATTR'], pending)
        self.assertEqual((item['REBUILD_BASE_ATTR'], item['REBUILD_BASE_ATTR_RATE']), ({}, {}))
        self.assertEqual(self.world.flushed, 2)
        self.assertEqual(self.world.app.db.delivered.await_count, 2)


class DiamondHarness(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def make(self, *, level=19, schema=None, root=True):
        document = {'base': {'level': level}}
        if root:
            document[p8_r3.ROOT] = p8_r3.blank()
        props = Properties(1, schema or merged_catalog(), LIVE_VERSION, document)
        world = SimpleNamespace(tw=self.tw, players={}, flushed=0, receipts=[])

        async def change_locked(player, operation, mutate):
            with props.edit() as draft:
                result = mutate(draft)
            receipt = f'receipt-{len(world.receipts)}'
            world.receipts.append((operation, result))
            return receipt

        async def flush_owner(player):
            world.flushed += 1

        world.change_locked = change_locked
        world.flush_owner = flush_owner
        app = SimpleNamespace(world=world, db=SimpleNamespace(delivered=AsyncMock()),
                              config=SimpleNamespace(catalog_items=True, level_cap=None),
                              gaps=Gaps())
        world.app = app
        session = SimpleNamespace(
            app=app, reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()),
            state='IN_GAME', log=Mock(), entity=SimpleNamespace(guid=1),
            char=SimpleNamespace(id=b'\x00' * 11 + b'\x01', school=1))
        player = SimpleNamespace(actor=SimpleNamespace(properties=props), session=session,
                                 lock=asyncio.Lock(), pending=False)
        world.players[1] = player
        return session, props, world, app


class DiamondUnlock(DiamondHarness):
    async def test_first_unlock_persists_flag_and_sends_the_template_mail(self):
        session, props, world, app = self.make()
        with patch.object(imp_p8f_r3.mail.mail_service, 'send_mail',
                          AsyncMock(return_value='eid')) as send:
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(session.reply.await_args.args,
                         ('shenbing_do_event', {'event': 'new_attr_send_mail', 'errcode': 0}))
        self.assertEqual(props.snapshot_root(p8_r3.ROOT, View.OWNER)['is_send_email_new_prop'], 1)
        self.assertEqual(world.flushed, 1)
        app.db.delivered.assert_awaited_once()
        send.assert_awaited_once()
        call = send.await_args.kwargs
        template = self.tw.rows['sys_emails'][UNLOCK_EMAIL]
        self.assertEqual(call['etype'], mail.SYS_EMAIL)
        self.assertEqual((call['title'], call['content']),
                         (template['title'], template['content']))
        self.assertEqual((call['sender_npc'], call['template_no']),
                         (template['sender_npc'], UNLOCK_EMAIL))
        self.assertEqual(call['reward']['stuffs'], list(template['reward_list']))
        self.assertEqual(call['source'], 'diamond_new_prop_unlock')
        self.assertIn(session.char.id.hex(), call['idempotency_key'])
        self.assertEqual(app.gaps.counts, Counter())

    async def test_repeat_unlock_reuses_mail_key_without_character_write(self):
        session, _, world, _ = self.make()
        with patch.object(imp_p8f_r3.mail.mail_service, 'send_mail',
                          AsyncMock(return_value='eid')) as send:
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
            original_key = send.await_args.kwargs['idempotency_key']
            send.reset_mock()
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(session.reply.await_args.args[1]['errcode'], 0)
        send.assert_awaited_once()
        self.assertEqual(send.await_args.kwargs['idempotency_key'], original_key)
        self.assertEqual(len(world.receipts), 1)
        self.assertIs(session.log.call_args.kwargs['already'], True)
        self.assertIs(session.log.call_args.kwargs['changed'], False)

    async def test_level_and_item_failures_answer_client_codes_without_writes(self):
        session, props, world, app = self.make(level=18)
        with patch.object(imp_p8f_r3.mail.mail_service, 'send_mail',
                          AsyncMock(return_value='eid')) as send:
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(session.reply.await_args.args[1]['errcode'],
                         imp_p8f_r3.ERR_LACK_LEVEL)
        self.assertEqual(app.gaps.counts[('diamond_new_prop', imp_p8f_r3.NAME, 'level')], 1)
        self.assertFalse(world.receipts)
        self.assertEqual(props.snapshot_root(p8_r3.ROOT, View.OWNER)['is_send_email_new_prop'], 0)
        send.assert_not_awaited()

        session, _, world, app = self.make()
        with patch.object(imp_p8f_r3.mail.mail_service, 'send_mail',
                          AsyncMock(return_value='eid')) as send:
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [123])
            self.assertEqual(session.reply.await_args.args[1]['errcode'],
                             imp_p8f_r3.ERR_STUFF_ID)
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [b'3169117'])
        self.assertEqual(session.reply.await_args.args[1]['errcode'],
                         imp_p8f_r3.ERR_STUFF_ID)
        self.assertEqual(app.gaps.counts[('diamond_new_prop', imp_p8f_r3.NAME,
                                          'unknown_item')], 1)
        self.assertEqual(app.gaps.counts[('diamond_new_prop', imp_p8f_r3.NAME,
                                          'invalid_request')], 1)
        self.assertFalse(world.receipts)
        send.assert_not_awaited()

    async def test_missing_root_or_unmerged_schema_fails_closed(self):
        session, _, world, app = self.make(root=False)
        with patch.object(imp_p8f_r3.mail.mail_service, 'send_mail',
                          AsyncMock(return_value='eid')) as send:
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(session.reply.await_args.args[1]['errcode'], imp_p8f_r3.ERR_SYS)
        self.assertEqual(app.gaps.counts[('diamond_new_prop', imp_p8f_r3.NAME,
                                          'missing_root')], 1)
        self.assertFalse(world.receipts)
        send.assert_not_awaited()

        old_catalog = Rule(CATALOG.kind, CATALOG.flags, children={
            key: rule for key, rule in CATALOG.children.items() if key != p8_r3.ROOT})
        session, _, _, app = self.make(schema=old_catalog, root=False)
        with patch.object(imp_p8f_r3.mail.mail_service, 'send_mail',
                          AsyncMock(return_value='eid')):
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(session.reply.await_args.args[1]['errcode'], imp_p8f_r3.ERR_SYS)
        self.assertEqual(app.gaps.counts[('diamond_new_prop', imp_p8f_r3.NAME,
                                          'schema_not_integrated')], 1)

    async def test_mail_failure_preserves_the_client_retry_entry(self):
        session, props, world, app = self.make()
        with patch.object(imp_p8f_r3.mail.mail_service, 'send_mail',
                          AsyncMock(side_effect=RuntimeError('boom'))):
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(session.reply.await_args.args[1]['errcode'], imp_p8f_r3.ERR_SYS)
        self.assertEqual(app.gaps.counts[('diamond_new_prop', imp_p8f_r3.NAME, 'mail_failed')], 1)
        self.assertEqual(app.gaps.counts[('runtime', 'RuntimeError')], 1)
        self.assertEqual(props.snapshot_root(p8_r3.ROOT, View.OWNER)['is_send_email_new_prop'], 0)
        self.assertFalse(world.receipts)
        self.assertEqual(world.flushed, 0)

    async def test_disconnect_during_mail_does_not_write_the_stale_player(self):
        session, props, world, _ = self.make()

        async def send(*args, **kwargs):
            self.assertFalse(world.players[1].lock.locked())
            session.state = 'CLOSED'
            return 'eid'

        with patch.object(mail.mail_service, 'send_mail', send):
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(props.snapshot_root(p8_r3.ROOT, View.OWNER)['is_send_email_new_prop'], 0)
        self.assertFalse(world.receipts)
        session.reply.assert_not_awaited()

    async def test_failed_mail_is_repaired_once_with_the_client_template_id(self):
        session, props, world, app = self.make()
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        email_store.ensure_schema(conn)

        async def chat(fn, *args):
            return fn(conn, *args)

        app.db.chat = chat
        world.players[1].mail_login_task = None
        with patch.object(mail.mail_service, 'send_mail',
                          AsyncMock(side_effect=RuntimeError('temporary write failure'))):
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(session.reply.await_args.args[1]['errcode'], imp_p8f_r3.ERR_SYS)
        self.assertEqual(props.snapshot_root(p8_r3.ROOT, View.OWNER)['is_send_email_new_prop'], 0)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM character_emails').fetchone()[0], 0)
        # The mail transaction succeeds, but the process/connection fails
        # before the character flag can be committed. Retrying must reuse it.
        async def fail_after_mail(*args, **kwargs):
            self.assertFalse(world.players[1].lock.locked())
            await mail.send_mail(*args, **kwargs)
            raise RuntimeError('interrupted after mail commit')

        with patch.object(mail.mail_service, 'send_mail', fail_after_mail):
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
        self.assertEqual(session.reply.await_args.args[1]['errcode'], imp_p8f_r3.ERR_SYS)
        self.assertEqual(props.snapshot_root(p8_r3.ROOT, View.OWNER)['is_send_email_new_prop'], 0)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM character_emails').fetchone()[0], 1)
        for _ in range(2):
            await imp_p8f_r3.unlock(session, imp_p8f_r3.NAME, [UNLOCK_ITEM])
            self.assertEqual(session.reply.await_args.args[1]['errcode'], 0)
        rows = conn.execute('SELECT * FROM character_emails').fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(world.receipts), 1)
        self.assertEqual(mail.serialize_email(rows[0])['info']['sysid'], UNLOCK_EMAIL)
        self.assertEqual(email_store.reward_of(dict(rows[0]))['stuffs'],
                         sorted([list(pair) for pair in self.tw.rows['sys_emails'][UNLOCK_EMAIL]['reward_list']]))
        other_source = dict(rows[0], source='dungeon')
        self.assertNotIn('sysid', mail.serialize_email(other_source)['info'])


class DiamondSchema(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_root_matches_tw_declarations_and_owner_visibility(self):
        root = p8_r3.ROOTS[p8_r3.ROOT]
        self.assertEqual(int(root.flags), 10)
        self.assertEqual(p8_r3.PERMISSIONS_GROUPS[p8_r3.ROOT],
                         ('avatar/stuffs.DragonDiamondStuffs', 'avatar/stuffs.StuffsBagBase'))
        with patch.dict(tw_permissions._GROUPS, p8_r3.PERMISSIONS_GROUPS):
            tw_permissions._members.cache_clear()
            try:
                members = tw_permissions._members(p8_r3.ROOT)
                tw_permissions.verify_permissions(merged_catalog())
            finally:
                tw_permissions._members.cache_clear()
        self.assertEqual(set(root.children), set(members))
        for name, rule in root.children.items():
            self.assertTrue(rule.allows(View.OWNER), name)
            self.assertTrue(rule.allows(View.STORE), name)
            self.assertFalse(rule.allows(View.OBSERVER), name)
        item = {'No': UNLOCK_ITEM, 'index': 0, 'wrap_count': 1, 'stuff_add_ts': 0,
                'ts_got': 0, 'bind': 0, 'ts_sale_lock': 0, 'use_cd_ts': 0,
                'original_id': '', 'original_name': '', 'diamond_skill': 2,
                'refine_info': [1, 2], 'enhance_level': 0, 'enhance_progress': 0,
                'own_skills': {1: 2}}
        root.validate({**p8_r3.blank(), 'a' * 24: item})
        for broken in ({**p8_r3.blank(), 'not-an-instance': item},
                       {**p8_r3.blank(), 'a' * 24: {**item, 'No': 'x'}},
                       {**p8_r3.blank(), 'is_send_email_new_prop': 'x'}):
            with self.assertRaises(ValueError):
                root.validate(broken)
        state = p8_r3.restore({'base': {'level': 19}})
        props = Properties(1, merged_catalog(), LIVE_VERSION, state)
        self.assertEqual(set(props.snapshot_root(p8_r3.ROOT, View.OWNER)),
                         set(p8_r3.blank()))
        self.assertNotIn(p8_r3.ROOT, merged_catalog().project(state, View.OBSERVER))

    def test_restore_fills_defaults_without_resetting_progress(self):
        self.assertEqual(p8_r3.restore({})[p8_r3.ROOT], p8_r3.blank())
        kept = {**p8_r3.blank(), 'is_send_email_new_prop': 1, 'forge_history': [7]}
        data = p8_r3.restore({p8_r3.ROOT: kept})
        self.assertIs(data[p8_r3.ROOT], kept)
        self.assertEqual((kept['is_send_email_new_prop'], kept['forge_history']), (1, [7]))
        self.assertEqual(set(kept), set(p8_r3.blank()))
        self.assertEqual(p8_r3.restore({p8_r3.ROOT: None})[p8_r3.ROOT], p8_r3.blank())


class RankBoards(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        char_id = b'\x00' * 11 + b'\x09'
        rows = [dict(pid=char_id, order=1, nickname='me', school=1, level=89,
                     xiuwei=10, forbid=0)]

        async def chat(operation, *args):
            return rows

        self.gaps = Gaps()
        world = SimpleNamespace(tw=self.tw, players={})
        app = SimpleNamespace(world=world, db=SimpleNamespace(chat=chat),
                              config=SimpleNamespace(level_cap=None, server_id=1001),
                              codec=IdCodec('base64'), gaps=self.gaps)
        self.session = SimpleNamespace(
            app=app, reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()),
            state='IN_GAME', log=Mock(), entity=SimpleNamespace(guid=1),
            char=SimpleNamespace(id=char_id))
        player = SimpleNamespace(session=self.session, lock=asyncio.Lock(), pending=False)
        world.players[1] = player

    async def test_known_unimplemented_board_logs_its_name_and_replies_empty(self):
        await imp_xiuwei_rank.request(self.session, 'rank_get_ranklist', (b'war_camp', 1))
        self.assertEqual(self.session.reply.await_args.args, (
            xiuwei_rank.RANKLIST,
            dict(r=0, rank_name='war_camp', page=1, rank=[],
                 my_rank=xiuwei_rank.NOT_LISTED, my_data={})))
        self.session.log.assert_called_once_with(
            'protocol', event='xiuwei_rank_rejected', rpc_name='rank_get_ranklist',
            reason='unavailable_board', board='war_camp')
        self.assertEqual(self.gaps.counts[
            ('xiuwei_rank', 'rank_get_ranklist', 'unavailable_board')], 1)

    async def test_names_absent_from_the_tw_table_stay_unanswered(self):
        for bad in (b'xiuwei', b'wei_school0'):
            self.session.reply.reset_mock()
            await imp_xiuwei_rank.request(self.session, 'rank_get_ranklist', (bad, 1))
            self.session.reply.assert_not_awaited()
        self.assertEqual(self.gaps.counts[
            ('xiuwei_rank', 'rank_get_ranklist', 'unknown_board')], 2)

    async def test_implemented_board_still_answers_with_its_committed_row(self):
        await imp_xiuwei_rank.request(self.session, 'rank_get_ranklist', (b'wei_total', 1))
        name, data = self.session.reply.await_args.args
        self.assertEqual((name, data['r'], data['rank_name'], data['page'], data['my_rank']),
                         ('rank_rpc_get_ranklist', 1, 'wei_total', 1, 0))
        self.assertEqual([entry['score'] for entry in data['rank']], [10])


class GuideEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def state(self, level=25, school=1):
        return dict(base=dict(level=level, school=school), tasks_data={},
                    tasks_finish_map={})

    def apply(self, state, progress, name, *args, **kw):
        return guides.apply(state, self.tw, 74, progress, name, args, 100.5, **kw)

    def test_mid_section_report_before_any_record_is_a_no_write(self):
        state, progress = self.state(), guides.Progress()
        before = copy.deepcopy((state, progress))
        for step, start in ((31, 1), (31, 0), (33, 1)):
            self.assertFalse(self.apply(state, progress, guides.STEP, 16, step, start))
            self.assertEqual((state, progress), before)

    def test_late_end_replay_and_resume_do_not_pollute_progress(self):
        state, progress = self.state(), guides.Progress()
        self.assertTrue(self.apply(state, progress, guides.START, 16))
        self.assertFalse(self.apply(state, progress, guides.STEP, 16, 30, 1))
        self.assertFalse(self.apply(state, progress, guides.STEP, 16, 30, 0))
        after = copy.deepcopy((state, progress))
        self.assertFalse(self.apply(state, progress, guides.STEP, 16, 30, 0))
        self.assertEqual((state, progress), after)
        self.assertFalse(self.apply(state, progress, guides.STEP, 16, 31, 1))
        self.assertEqual(progress.active, (16, 31))

    def test_implicit_resume_preempts_a_stale_cursor_but_not_an_explicit_begin(self):
        state, progress = self.state(), guides.Progress()
        self.assertTrue(self.apply(state, progress, guides.START, 16))
        self.apply(state, progress, guides.STEP, 16, 30, 1)
        self.apply(state, progress, guides.STEP, 16, 30, 0)
        self.apply(state, progress, guides.START, 27)
        self.apply(state, progress, guides.STEP, 27, 63, 1)
        self.assertEqual(sorted(v['No'] for v in guides._records(state['guides'])), [16, 27])
        progress = progress.for_epoch(1)
        self.assertFalse(self.apply(state, progress, guides.START, 27))
        self.assertFalse(self.apply(state, progress, guides.STEP, 27, 63, 1))
        self.assertFalse(self.apply(state, progress, guides.STEP, 16, 31, 1))
        self.assertEqual(progress.active, (16, 31))
        with self.assertRaisesRegex(guides.GuideError, '^step_busy$'):
            self.apply(state, progress, guides.STEP, 27, 63, 1)
        self.assertEqual(sorted(v['No'] for v in guides._records(state['guides'])), [16, 27])
        self.assertFalse(any(v['is_finished'] for v in guides._records(state['guides'])))
        guides.validate(state, self.tw)

    def test_stale_camera_cursor_does_not_block_or_create_a_record(self):
        state = self.state(level=1, school=6)
        chapter._start(state['tasks_data'], 15229)
        progress = guides.Progress(active=(99, 1))
        self.assertFalse(guides.apply(state, self.tw, 74, progress, guides.START, (1,),
                                      100., auto_chapter=True))
        self.assertIsNone(progress.active)
        self.assertEqual(progress.expected, {1: 1})
        self.assertNotIn('guides', state)


class ArrivalTolerance(unittest.TestCase):
    def setUp(self):
        self.limits = Limits((-20, -5, -20), (20, 5, 20), 10, 4)

    def travel(self, now=100.0):
        return Travel.start(self.limits, now)

    def test_terrain_settling_is_bounded_by_the_horizontal_arrival_radius(self):
        travel = self.travel()
        travel.check((0, 0, 0), (0.3, -0.8, 0), 0, 0, 100.0, arrival_yaw=0.0)
        self.assertAlmostEqual(travel.remaining, 4 - .3)
        self.assertAlmostEqual(travel.vertical_used, .8)
        travel = self.travel()
        travel.check((0, 0, 0), (0, -1.0, 0), 0, 0, 100.0, arrival_yaw=0.0)
        self.assertEqual(travel.remaining, 4.)
        self.assertEqual(travel.vertical_used, 1.)

    def test_horizontal_offsets_beyond_tolerance_are_still_teleports(self):
        for xyz in ((0.6, 0, 0), (1, 0, 0), (0.4, 0, 0.4)):
            travel = self.travel()
            with self.assertRaisesRegex(MoveError, 'arrival_position'):
                travel.check((0, 0, 0), xyz, 0, 0, 100.0, arrival_yaw=0.0)
            self.assertEqual((travel.remaining, travel.updated), (4, 100.0))

    def test_vertical_settle_beyond_one_burst_and_wrong_facing_are_rejected(self):
        with self.assertRaisesRegex(MoveError, 'arrival_position'):
            self.travel().check((0, 0, 0), (0, -4.01, 0), 0, 0, 100.0, arrival_yaw=0.0)
        with self.assertRaisesRegex(MoveError, 'arrival_direction'):
            self.travel().check((0, 0, 0), (0, -0.25, 0), 0.1, 0, 100.0, arrival_yaw=0.0)
        # One full turn is the same facing.
        self.travel().check((0, 0, 0), (0, -0.25, 0), -6.2831853, 0, 100.0, arrival_yaw=0.0)

    def test_relocation_and_far_samples_keep_their_old_bounds(self):
        travel = self.travel()
        travel.relocate(140)
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            travel.check((0, 0, 0), (3, 0, 0), 0, 1, 140)
        travel.check((0, 0, 0), (0, -0.25, 0), 0, 0, 140)
        travel = self.travel(140)
        travel.relocate(140)
        with self.assertRaisesRegex(MoveError, 'arrival_position'):
            travel.check((0, 0, 0), (3, -1, 0), 0, 1, 140, arrival_yaw=0.0)


if __name__ == '__main__':
    unittest.main()
