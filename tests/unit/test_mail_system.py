"""Wave 2B mail system tests against locked TW 63.1.1.79 tables and loopback server.

All network traffic is restricted to 127.0.0.1 and all databases live in per-test
temporary directories. Client contract evidence cited in src/hjyy/services/mail.py.
"""
import asyncio
import copy
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.config import Config
from hjyy.gm.service import GmService
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import diamonds, equipment, level_cap, mail
from hjyy.services.console import Console
from hjyy.services.diamonds import is_diamond
from hjyy.services.task_items import (
    BAG as TASK_BAG, NORMAL_BAG, NormalItems, item_entries,
)
from hjyy.services.tw_data import TwData
from hjyy.storage import emails as store
from hjyy.storage.database import Database
from hjyy.sync.schema import View
from tests.simulator.client import SimulatedClient
from tests.simulator.protocol import INDEX, apply_area_updates, read_prop, rpc_frame

# Real locked TW 63.1.1.79 template numbers (verified against TwData in setUpClass).
ITEM_BOX = 505001           # stuff_items: 元宝宝箱(首日), wraplimit 9999 -> normal bag
ITEM_NORMAL_A = 201043      # stuff_items: wraplimit 10 -> normal bag
ITEM_NORMAL_FULL1 = 201003  # stuff_items: 震岳冠, wraplimit 1 (non-stack) -> normal bag
ITEM_NORMAL_FULL2 = 201004  # stuff_items: 修罗冠, wraplimit 1 (non-stack) -> normal bag
ITEM_GEM = 303001           # stuff_items: 1级月光石, type=3 subtype=3 -> diamond bag
ITEM_TASK = 400211          # task_stuffs: 宣纸, wraplimit 20 -> task bag
ITEM_EQUIP = 101001         # equips: 朴刀 -> equip bag

RPC_NAMES = (
    'rpc_email_pull_emails', 'rpc_email_pull_emails_back',
    'rpc_email_set_emails_read', 'rpc_email_set_emails_read_back',
    'rpc_email_delete_emails', 'rpc_email_delete_emails_back',
    'rpc_email_receive_email_reward', 'rpc_email_receive_email_reward_back',
    'rpc_email_receive_multi_emails_reward',
    'rpc_client_notify_receive_email',
    'rpc_email_receive_email', 'rpc_email_receive_email_lst',
    'rpc_email_unread_num_changed',
    'rpc_email_send_box_pull_emails', 'rpc_email_send_box_pull_emails_back',
    'rpc_email_send_box_delete_emails', 'rpc_email_send_box_delete_emails_back',
)
INDEX_BY_NAME = {name: calculate_rpc_index(name) for name in RPC_NAMES}
NAME_BY_INDEX = {idx: name for name, idx in INDEX_BY_NAME.items()}


def text(value):
    return value.decode('utf-8') if isinstance(value, bytes) else value


def bivector(value):
    return [(int(k), int(v)) for k, v in value]


def bag_entries(state, root):
    return [v for _, v in item_entries(state.get(root, {}))]


def bag_count(state, root, no):
    return sum(v['wrap_count'] for v in bag_entries(state, root) if v['No'] == no)


def equip_count(state, no):
    return sum(1 for v in bag_entries(state, equipment.BAG) if v['No'] == no)


def non_stack_normal_ids(tw, count):
    """Real normal-bag item numbers with wraplimit 1 that NormalItems.grant accepts."""
    normal = NormalItems.load(tw)
    picked = []
    scratch = {'normal_stuffs_data': {'capacity': max(40, count + 10)}}
    for no, row in sorted(tw.rows['stuff_items'].items()):
        if len(picked) >= count:
            break
        if row.get('wraplimit', 1) == 1 and not is_diamond(tw, no):
            try:
                normal.grant(scratch, no, 1)
                picked.append(no)
            except Exception:
                continue
    assert len(picked) >= count
    return picked


class MailWireAndStorageUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        assert ITEM_BOX in cls.tw.rows['stuff_items'] and not is_diamond(cls.tw, ITEM_BOX)
        assert ITEM_NORMAL_A in cls.tw.rows['stuff_items']
        assert ITEM_NORMAL_FULL1 in cls.tw.rows['stuff_items']
        assert ITEM_NORMAL_FULL2 in cls.tw.rows['stuff_items']
        assert ITEM_GEM in cls.tw.rows['stuff_items'] and is_diamond(cls.tw, ITEM_GEM)
        assert ITEM_TASK in cls.tw.rows['task_stuffs']
        assert ITEM_EQUIP in cls.tw.rows['equips']

    def _fake_world(self, cap=None):
        return type('FakeWorld', (), {
            'tw': self.tw,
            'app': type('FakeApp', (), {'config': type('FakeCfg', (), {'level_cap': cap})()})(),
        })()

    def test_locked_item_ids_and_routing(self):
        self.assertEqual(mail.item_kind(self.tw, ITEM_BOX), 'normal')
        self.assertEqual(mail.item_kind(self.tw, ITEM_GEM), 'diamond')
        self.assertEqual(mail.item_kind(self.tw, ITEM_TASK), 'task')
        self.assertEqual(mail.item_kind(self.tw, ITEM_EQUIP), 'equip')
        for bad_no in (99999999, 1, -5, 0):
            with self.assertRaises(mail.MailError):
                mail.normalize_reward(self.tw, {'stuffs': [(bad_no, 1)]})

    def test_reward_bivector_and_is_re_wire_contract(self):
        reward = mail.normalize_reward(self.tw, {
            'exp': 120,
            'tokens': [(3, 500), (2, 200), (3, 100), (0, 7), (2000, 11), (0, 0), (2000, -5)],
            'stuffs': [(ITEM_BOX, 3), (ITEM_NORMAL_A, 2), (ITEM_GEM, 1), (ITEM_TASK, 0), (99999998, 0)],
        })
        # v <= 0 dropped before template validation, positive merged & sorted.
        self.assertEqual(reward['tokens'], [[0, 7], [2, 200], [3, 600], [2000, 11]])
        self.assertEqual(reward['stuffs'], [[ITEM_NORMAL_A, 2], [ITEM_GEM, 1], [ITEM_BOX, 3]])

        row = {
            'eid': 'a' * 32, 'character_id': 'b' * 24, 'etype': 3, 'template_no': 0,
            'sender': '系统管理员', 'sender_npc': 8007, 'title': '标题', 'content': '正文',
            'is_read': 0, 'is_claimed': 0, 'created_at': 1700000000,
            'expire_at': 1700000000 + mail.EMAIL_DEFAULT_EXPIRE_TS,
            'reward_json': json.dumps(reward, ensure_ascii=False),
        }
        em = mail.serialize_email(row)
        self.assertEqual(set(em), {
            'eid', 'No', 'etype', 'sender', 'receiver', 'etime', 'expire_ts',
            'title', 'content', 'is_read', 'is_favorites', 'info',
        })
        self.assertEqual(em['eid'], 'a' * 32)
        self.assertEqual(em['No'], 0)
        self.assertEqual(em['etype'], 3)
        self.assertEqual(em['receiver'], 'b' * 24)
        self.assertEqual(em['expire_ts'], em['etime'] + 2592000)
        self.assertIs(em['is_read'], False)
        self.assertIs(em['is_favorites'], False)
        info = em['info']
        self.assertEqual(info['sender_npc'], 8007)
        # Spec 2.4 / Section 5.1: unclaimed attachment mail explicitly writes is_re=False.
        self.assertIn('is_re', info)
        self.assertIs(info['is_re'], False)
        wire_reward = info['reward']
        self.assertEqual(wire_reward['exp'], 120)
        self.assertIsInstance(wire_reward['tokens'], list)
        self.assertIsInstance(wire_reward['stuffs'], list)
        for pair in wire_reward['tokens'] + wire_reward['stuffs']:
            self.assertIs(type(pair), tuple)
            self.assertEqual(len(pair), 2)
            self.assertGreater(pair[1], 0)
        self.assertEqual(bivector(wire_reward['tokens']), [(0, 7), (2, 200), (3, 600), (2000, 11)])
        self.assertEqual(bivector(wire_reward['stuffs']),
                         [(ITEM_NORMAL_A, 2), (ITEM_GEM, 1), (ITEM_BOX, 3)])

        # Same transformation RewardPack.unserialize + _bivector2dict performs.
        unpacked = mail.reward_pack_data({
            k: (bivector(v) if k in ('tokens', 'stuffs') else v) for k, v in wire_reward.items()
        })
        self.assertEqual(unpacked['exp'], 120)
        self.assertEqual(unpacked['tokens'], {0: 7, 2: 200, 3: 600, 2000: 11})
        self.assertEqual(unpacked['stuffs'], {ITEM_GEM: 1, ITEM_BOX: 3, ITEM_NORMAL_A: 2})

        # Claimed attachment -> is_re True (EmailItem.set_received also sets info['is_re']=True).
        row['is_claimed'] = 1
        self.assertIs(mail.serialize_email(row)['info']['is_re'], True)

        # No attachment or all-zero reward -> 'reward' key absent.
        row['reward_json'] = None
        self.assertNotIn('reward', mail.serialize_email(row)['info'])
        row['reward_json'] = json.dumps({'exp': 0, 'tokens': [(3, 0)], 'stuffs': [(ITEM_BOX, 0)]})
        self.assertNotIn('reward', mail.serialize_email(row)['info'])

        # Unsupported token ids and negative exp rejected (no fake money/stuff IDs).
        with self.assertRaises(mail.MailError):
            mail.normalize_reward(self.tw, {'tokens': [(1, 100)]})  # BLACK_COIN unsupported
        with self.assertRaises(mail.MailError):
            mail.normalize_reward(self.tw, {'tokens': [(99999, 100)]})
        with self.assertRaises(mail.MailError):
            mail.normalize_reward(self.tw, {'exp': -1})

    def test_store_idempotency_expiry_unread_and_delete_guard(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        store.ensure_schema(conn)
        now = 1_700_000_000
        r1, c1 = store.insert_email(
            conn, eid='e1', character_id='u1', etype=3, title='t1', content='c1',
            reward_json=json.dumps({'tokens': [[3, 10]]}), created_at=now, expire_at=now + 100,
            idempotency_key='key-1')
        self.assertTrue(c1)
        r2, c2 = store.insert_email(
            conn, eid='e2', character_id='u1', etype=3, title='t2', content='c2',
            created_at=now, expire_at=-1, idempotency_key='key-1')
        self.assertFalse(c2)
        self.assertEqual(r2['eid'], 'e1')
        self.assertEqual(store.count_unread(conn, 'u1', 3, now), 1)

        # Unclaimed attachment blocks deletion (all-or-nothing keeps client cache aligned).
        code, deleted, _ = store.delete_emails(conn, 'u1', 3, ['e1'], now)
        self.assertEqual(code, mail.ERR_EMAIL_REWARD_NOT_RECEIVE)
        self.assertEqual(deleted, [])
        self.assertIsNotNone(store.get_email(conn, 'u1', 'e1'))

        # Cross-owner isolation.
        self.assertIsNone(store.get_email(conn, 'u2', 'e1'))
        self.assertFalse(store.mark_read(conn, 'u2', 3, ['e1'], now))
        self.assertFalse(store.mark_claimed(conn, 'u2', 'e1', 3, now))
        code, _, _ = store.delete_emails(conn, 'u2', 3, ['e1'], now)
        self.assertEqual(code, mail.ERR_EMAIL_EID_INVALID)

        # Expiry boundary: live strictly before expire_at; cleanup soft-deletes once.
        self.assertEqual(len(store.list_emails(conn, 'u1', 3, now + 99)), 1)
        self.assertEqual(len(store.list_emails(conn, 'u1', 3, now + 100)), 0)
        self.assertEqual(store.count_unread(conn, 'u1', 3, now + 100), 0)
        self.assertEqual(store.cleanup_expired(conn, 'u1', now + 101), 1)
        self.assertEqual(store.cleanup_expired(conn, 'u1', now + 101), 0)

        # Never-expire (expire_at = -1) is never cleaned up.
        store.insert_email(conn, eid='e3', character_id='u1', etype=3, title='t', content='c',
                           created_at=now, expire_at=-1)
        self.assertEqual(store.cleanup_expired(conn, 'u1', now + 10_000_000), 0)
        self.assertEqual(store.count_unread(conn, 'u1', 3, now + 10_000_000), 1)

        # Expired/soft-deleted mail can no longer be claimed; live unclaimed row flips once.
        self.assertFalse(store.mark_claimed(conn, 'u1', 'e1', 3, now + 102))
        store.insert_email(conn, eid='e4', character_id='u1', etype=3, title='t', content='c',
                           reward_json=json.dumps({'tokens': [[3, 5]]}),
                           created_at=now, expire_at=now + 1_000_000)
        self.assertTrue(store.mark_claimed(conn, 'u1', 'e4', 3, now + 102))
        self.assertFalse(store.mark_claimed(conn, 'u1', 'e4', 3, now + 102))

    def test_apply_reward_precheck_atomicity_and_level_cap(self):
        state = {
            'base': {'level': 5, 'exp': self.tw.level_start(5), 'school': 1,
                     'gold': 10, 'silver': 20, 'diamond': 3, 'festival_coins': {2000: 4}},
            'normal_stuffs_data': {'capacity': 40},
            'diamond_stuffs_data': {'capacity': 200},
            'task_stuffs_data': {'capacity': 25},
            equipment.BAG: {'capacity': 30},
            equipment.WORN: {},
        }
        normal = NormalItems.load(self.tw)
        fillers = non_stack_normal_ids(self.tw, 40)
        for no in fillers:
            normal.grant(state, no, 1)
        before = copy.deepcopy(state)
        spare = next(no for no in non_stack_normal_ids(self.tw, 60) if no not in fillers)
        reward = mail.normalize_reward(self.tw, {
            'exp': 500, 'tokens': [(3, 999), (2, 888), (0, 77)],
            'stuffs': [(ITEM_BOX, 1), (ITEM_GEM, 2), (101001, 1), (spare, 1)],
        })
        with self.assertRaises(Exception):
            mail.apply_reward(self._fake_world(), state, reward)
        # Zero partial mutation on the caller's draft when one item fails.
        self.assertEqual(state, before)

        # Empty bag + world level seal -> level_cap respected, all 4 item bags routed.
        state['normal_stuffs_data'] = {'capacity': 40}
        mail.apply_reward(self._fake_world(cap=10), state, mail.normalize_reward(self.tw, {
            'exp': 10_000_000, 'tokens': [(0, 5), (2, 7), (3, 9), (2000, 11)],
            'stuffs': [(ITEM_BOX, 2), (ITEM_GEM, 3), (ITEM_TASK, 4), (ITEM_EQUIP, 2)],
        }))
        self.assertEqual(state['base']['level'], 10)
        self.assertEqual(state['base']['exp'], level_cap.exp_ceiling(self.tw, 10))
        self.assertEqual(self.tw.level_for_exp(state['base']['exp']), 10)
        self.assertEqual((state['base']['diamond'], state['base']['silver'],
                          state['base']['gold'], state['base']['festival_coins'][2000]), (8, 27, 19, 15))
        self.assertEqual(bag_count(state, NORMAL_BAG, ITEM_BOX), 2)
        self.assertEqual(bag_count(state, diamonds.BAG, ITEM_GEM), 3)
        self.assertEqual(bag_count(state, TASK_BAG, ITEM_TASK), 4)
        self.assertEqual(equip_count(state, ITEM_EQUIP), 2)
        self.assertEqual(bag_count(state, NORMAL_BAG, ITEM_GEM), 0)

        # Uncapped grant matches tw.grant_exp.
        fresh = {
            'base': {'level': 5, 'exp': self.tw.level_start(5), 'school': 1},
            'normal_stuffs_data': {'capacity': 40}, 'diamond_stuffs_data': {'capacity': 200},
            'task_stuffs_data': {'capacity': 25},
        }
        mail.apply_reward(self._fake_world(), fresh, mail.normalize_reward(self.tw, {'exp': 500}))
        expected = copy.deepcopy(fresh['base'])
        expected.update(level=5, exp=self.tw.level_start(5))
        level_cap.grant_exp_capped(self.tw, expected, 500, None)
        self.assertEqual(fresh['base']['exp'], expected['exp'])
        self.assertEqual(fresh['base']['level'], expected['level'])


class _MailLoopback(unittest.IsolatedAsyncioTestCase):
    """Loopback server harness with a single background reader per live client."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.users = tuple(f'test_user_{i + 1:03d}' for i in range(8))
        self.server = None
        await self.start_server()

    def _make_config(self, *, level_cap_value=None):
        return replace(
            Config.for_test(self.root), framework=True, spaceno=74, catalog_items=True,
            travel_checks=True, share_avatars=True, id_format='base64', tick_seconds=0.02,
            level_cap=level_cap_value, users=self.users)

    async def start_server(self, *, level_cap_value=None):
        server = Server(self._make_config(level_cap_value=level_cap_value))
        await server.__aenter__()
        self.server = server
        self.config = server.config
        self.world = server.world
        self.tw = server.world.tw

    async def stop_server(self):
        server, self.server = self.server, None
        if server is not None:
            await server.__aexit__(None, None, None)

    async def asyncTearDown(self):
        await self.stop_server()

    async def barrier(self, c):
        """Drain socket until the M0 time_sync echo (only before background reader)."""
        await c.call('time_sync', time.time())
        async with asyncio.timeout(5):
            while True:
                kind, msg = await c.receive({
                    8: pb.AoiInfo, 9: pb.AoiGuid, 10: pb.AoiProp, 11: pb.AreaMessage,
                    12: pb.AreaCreateEntityMsg})
                if kind == 10 and msg.guid == c.entity.guid:
                    apply_area_updates(c.properties, msg.props)
                if kind == 11 and msg.id == c.entity.id and msg.method.index == INDEX['client_sync']:
                    args = read_prop(msg.param) or []
                    if args and args[0] == 900001:
                        return

    def _install_reader(self, c):
        inbox, q = [], asyncio.Queue()
        c._mail_q, c._mail_inbox = q, inbox

        async def reader():
            try:
                while True:
                    length, method = struct.unpack('<IH', await c._read(6))
                    payload = await c._read(length - 2)
                    if method == 10:
                        msg = pb.AoiProp.FromString(payload)
                        if msg.guid == c.entity.guid:
                            apply_area_updates(c.properties, msg.props)
                        continue
                    if method != 11:
                        continue
                    msg = pb.AreaMessage.FromString(payload)
                    if msg.id != c.entity.id:
                        continue
                    args = read_prop(msg.param) or []
                    name = (msg.method.md5.decode('utf-8')
                            if msg.method.md5 else NAME_BY_INDEX.get(msg.method.index, str(msg.method.index)))
                    inbox.append((name, args))
                    await q.put((name, args))
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                inbox.append(('__reader_error__', [type(exc).__name__, str(exc)]))

        task = asyncio.create_task(reader(), name=f'mail-test-reader-{id(c)}')
        self.addAsyncCleanup(self._cancel_task, task)
        c._mail_reader = task

    async def _cancel_task(self, task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _close_client(self, c):
        try:
            await c.__aexit__(None, None, None)
        except Exception:
            pass

    async def login(self, user_index, *, server=None, loaded=True):
        """Login (reusing existing character if present) and start background reader."""
        srv = server or self.server
        uid = self.config.users[user_index]
        c = SimulatedClient(srv.port, srv.public_key, self.config.id_format)
        await c.__aenter__()
        self.addAsyncCleanup(self._close_client, c)
        rows = await c.login(uid)
        pid = rows[0]['id'] if rows else await c.create(f'飞鸿{uid[-3:]}')
        await c.enter(pid)
        player = srv.world.players[c.entity.guid]
        if player.pending:
            await c.send(c.movement(*c.xyz, yaw=c.yaw, speed=0))
        await self.barrier(c)
        raw_id = player.session.char.id
        self._install_reader(c)
        if loaded:
            await c.call('loading_completed', {})
            await c.call('time_sync', time.time())
            await self.wait_rpc(c, 'client_sync', pred=lambda a: a and a[0] == 900001)
            if player.mail_login_task is not None:
                await player.mail_login_task
        return c, player, raw_id

    async def create_offline_character(self, user_index):
        """Create/return a character and disconnect it cleanly (so it is offline)."""
        c, player, raw_id = await self.login(user_index)
        guid = c.entity.guid
        await self._cancel_task(c._mail_reader)
        await c.__aexit__(None, None, None)
        async with asyncio.timeout(5):
            while guid in self.world.players:
                await asyncio.sleep(0.01)
        return raw_id

    async def get_row(self, raw_id, eid):
        """Read a mail row on the Database worker thread (main thread must not touch db.db)."""
        return await self.server.db.chat(
            lambda conn: store.get_email(conn, raw_id.hex(), eid))

    async def edit_state(self, player, operation, fn):
        async with player.lock:
            receipt = await self.world.change_locked(player, operation, fn)
        await self.server.db.delivered(receipt)
        return receipt

    async def send_rpc(self, c, name, *args):
        await c.send(rpc_frame(c.entity, INDEX_BY_NAME[name], *args))

    async def wait_rpc(self, c, name, *, timeout=5.0, pred=None):
        q, inbox = c._mail_q, c._mail_inbox
        deadline = time.monotonic() + timeout
        while True:
            for i, (n, args) in enumerate(list(inbox)):
                if n == '__reader_error__':
                    self.fail(f'reader failed: {args}')
                if n == name and (pred is None or pred(args)):
                    inbox.pop(i)
                    return args
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.fail(f'timed out waiting for {name}; inbox keys={[n for n, _ in inbox][-15:]}')
            async with asyncio.timeout(remaining):
                await q.get()

    def drain_named(self, c, name):
        inbox = c._mail_inbox
        found = [args for n, args in inbox if n == name]
        c._mail_inbox[:] = [(n, args) for n, args in inbox if n != name]
        return found

    async def settle(self, c):
        """Background-reader-safe barrier via time_sync -> client_sync(900001)."""
        await c.send(rpc_frame(c.entity, INDEX['time_sync'], time.time()))
        await self.wait_rpc(c, 'client_sync', pred=lambda a: a and a[0] == 900001)
        await asyncio.sleep(0.05)


class MailLifecycleLiveTests(_MailLoopback):
    async def test_login_badges_wait_for_loading_and_only_cover_inbox_once(self):
        raw_id = await self.create_offline_character(0)
        for etype in (1, 2, 3, 5):
            await mail.send_mail(self.server, raw_id, etype=etype, title='未读', content='离线信件')
        c, player, _ = await self.login(0, loaded=False)
        self.assertIsNone(player.mail_login_task)
        await mail.send_mail(self.server, raw_id, etype=3, title='未读', content='加载期间')
        await self.settle(c)
        self.assertEqual(self.drain_named(c, 'rpc_email_receive_email'), [])
        self.assertEqual(self.drain_named(c, 'rpc_email_unread_num_changed'), [])

        await c.call('loading_completed', {})
        await self.settle(c)
        task = player.mail_login_task
        self.assertIsNotNone(task)
        await task
        await c.call('loading_completed', {})
        await self.settle(c)
        self.assertIs(player.mail_login_task, task)
        self.assertEqual(self.drain_named(c, 'rpc_email_unread_num_changed'),
                         [[0, 1, 1], [0, 2, 1], [0, 3, 2]])

    async def test_catalog_disabled_never_starts_mail_login(self):
        await self.stop_server()
        config = replace(self._make_config(), catalog_items=False)
        async with Server(config) as server:
            with patch.object(mail, 'on_login') as on_login:
                c, player, raw_id = await self.login(0, server=server)
                self.assertIsNone(player.mail_login_task)
                on_login.assert_not_called()
            await mail.send_mail(server, raw_id, title='未读', content='未开启邮件功能')
            await self.settle(c)
            self.assertEqual(self.drain_named(c, 'rpc_email_unread_num_changed'), [])

    async def test_single_and_multi_claim_flush_before_replies_in_same_delivery(self):
        c, player, raw_id = await self.login(0)
        session = player.session
        flush, reply, delivery = self.world.flush_owner, session.reply, mail.movement_delivery
        events = []
        rewards = []

        @asynccontextmanager
        async def track_delivery(owner):
            async with delivery(owner):
                events.append('begin')
                yield
                events.append('end')

        async def track_flush(owner):
            await flush(owner)
            if asyncio.current_task() is not player.task:
                events.append('flush')

        async def track_reply(name, *args):
            events.append(name)
            if name == 'rpc_reward_recieve':
                rewards.append(args[0])
            await reply(name, *args)

        for multi in (False, True):
            with self.subTest(multi=multi):
                ids = [await mail.send_mail(self.server, raw_id, title='附件', content='铜钱',
                                            reward={'tokens': [(3, 50)]})
                       for _ in range(2 if multi else 1)]
                events.clear()
                rewards.clear()
                with (patch.object(mail, 'movement_delivery', track_delivery),
                      patch.object(self.world, 'flush_owner', track_flush),
                      patch.object(session, 'reply', track_reply)):
                    if multi:
                        await mail.handle_claim_multi(session, 'rpc_email_receive_multi_emails_reward', [3, ids])
                    else:
                        await mail.handle_claim_one(session, 'rpc_email_receive_email_reward', [3, ids[0]])
                self.assertEqual(rewards, [{'reward': {
                    'tokens': [[3, 50]], 'stuffs': [], 'special_stuffs': []}}] * len(ids))
                self.assertEqual(events, ['begin'] + ['rpc_reward_recieve'] * len(ids)
                                 + ['flush'] + [
                    'rpc_email_receive_email_reward_back', 'rpc_email_set_emails_read_back'
                ] * len(ids) + ['rpc_email_unread_num_changed', 'end'])

    async def test_full_lifecycle_with_level_seal_online_push_and_restart(self):
        raw_id = await self.create_offline_character(0)
        reward = {
            'exp': 150,
            'tokens': [(3, 1000), (2, 500), (0, 12), (2000, 30)],
            'stuffs': [(ITEM_BOX, 2), (ITEM_GEM, 3), (ITEM_TASK, 4), (ITEM_EQUIP, 1)],
        }
        eid_main = await mail.send_mail(
            self.server, raw_id, title='主奖励', content='奖励内容', reward=reward,
            idempotency_key='offline-main-1')
        eid_dup = await mail.send_mail(
            self.server, raw_id, title='重复', content='x', reward=reward,
            idempotency_key='offline-main-1')
        self.assertEqual(eid_main, eid_dup)
        eid_plain = await mail.send_mail(self.server, raw_id, title='纯文本', content='没有附件')
        eid_keep = await mail.send_mail(self.server, raw_id, title='未读保留', content='保留',
                                       reward={'tokens': [(3, 50)]})

        # Restart server with world level seal (level_cap=2) before logging in.
        await self.stop_server()
        await self.start_server(level_cap_value=2)
        self.assertEqual(self.server.config.level_cap, 2)

        c, player, _ = await self.login(0)
        # Login pushes non-zero unread badge for etype=3 (count=3: 主奖励, 纯文本, 未读保留).
        badge = await self.wait_rpc(
            c, 'rpc_email_unread_num_changed', pred=lambda a: a[1] == 3 and a[2] == 3)
        self.assertEqual(badge, [0, 3, 3])

        # Also send etype=1 (TRAN_EMAIL) to online character to test multi-etype push/badge.
        eid_tran = await mail.send_mail(self.server, raw_id, etype=1, title='交易行', content='成交')
        push_tran = await self.wait_rpc(c, 'rpc_email_receive_email')
        self.assertEqual(text(push_tran[1]['eid']), eid_tran)
        self.assertEqual(push_tran[1]['etype'], 1)
        badge_tran = await self.wait_rpc(c, 'rpc_email_unread_num_changed', pred=lambda a: a[1] == 1)
        self.assertEqual(badge_tran, [0, 1, 1])

        await self.send_rpc(c, 'rpc_email_pull_emails', 3, 0, 50)
        e_c, lst, et, start = await self.wait_rpc(c, 'rpc_email_pull_emails_back')
        self.assertEqual((e_c, et, start), (0, 3, 0))
        self.assertEqual(len(lst), 3)
        plain_wire = next(x for x in lst if text(x['eid']) == eid_plain)
        self.assertNotIn('reward', plain_wire['info'])
        main_wire = next(x for x in lst if text(x['eid']) == eid_main)
        self.assertEqual(main_wire['info']['is_re'], 0)  # explicit False on wire
        self.assertEqual(text(main_wire['sender']), '系统管理员')
        self.assertEqual(text(main_wire['receiver']), raw_id.hex())
        self.assertEqual(bivector(main_wire['info']['reward']['tokens']),
                         [(0, 12), (2, 500), (3, 1000), (2000, 30)])
        self.assertEqual(bivector(main_wire['info']['reward']['stuffs']), [
            (ITEM_EQUIP, 1), (ITEM_GEM, 3), (ITEM_TASK, 4), (ITEM_BOX, 2),
        ])

        # Claim main reward under level_cap=2: exp capped at level 2 ceiling.
        before = player.actor.properties.snapshot(View.STORE)
        await self.send_rpc(c, 'rpc_email_receive_email_reward', 3, eid_main)
        args = await self.wait_rpc(
            c, 'rpc_email_receive_email_reward_back', pred=lambda a: a[0] == 0)
        self.assertEqual((args[0], args[1], text(args[2])), (0, 3, eid_main))
        unread_after = await self.wait_rpc(c, 'rpc_email_unread_num_changed', pred=lambda a: a[1] == 3)
        self.assertEqual(unread_after, [0, 3, 2])

        after = player.actor.properties.snapshot(View.STORE)
        self.assertEqual(after['base']['gold'] - before['base'].get('gold', 0), 1000)
        self.assertEqual(after['base']['silver'] - before['base'].get('silver', 0), 500)
        self.assertEqual(after['base']['diamond'] - before['base'].get('diamond', 0), 12)
        self.assertEqual(after['base']['festival_coins'][2000] -
                         before['base'].get('festival_coins', {}).get(2000, 0), 30)
        self.assertLessEqual(after['base']['exp'], level_cap.exp_ceiling(self.tw, 2))
        self.assertEqual(self.tw.level_for_exp(after['base']['exp']), after['base']['level'])
        self.assertLessEqual(after['base']['level'], 2)
        self.assertEqual(bag_count(after, NORMAL_BAG, ITEM_BOX), 2)
        self.assertEqual(bag_count(after, diamonds.BAG, ITEM_GEM), 3)
        self.assertEqual(bag_count(after, TASK_BAG, ITEM_TASK), 4)
        self.assertEqual(equip_count(after, ITEM_EQUIP), 1)
        self.assertEqual(bag_count(after, NORMAL_BAG, ITEM_GEM), 0)

        # SQLite row is atomically is_claimed=1 AND is_read=1; pull reflects is_re True.
        row_db = await self.get_row(raw_id, eid_main)
        self.assertEqual((row_db['is_claimed'], row_db['is_read']), (1, 1))
        self.drain_named(c, 'rpc_email_pull_emails_back')
        await self.send_rpc(c, 'rpc_email_pull_emails', 3, 0, 50)
        _, lst2, _, _ = await self.wait_rpc(c, 'rpc_email_pull_emails_back')
        main_row = next(x for x in lst2 if text(x['eid']) == eid_main)
        self.assertEqual(main_row['info']['is_re'], 1)
        self.assertEqual(main_row['is_read'], 1)

        # Explicit set_emails_read on plain mail -> unread drops by 1 (2 -> 1).
        self.drain_named(c, 'rpc_email_unread_num_changed')
        self.drain_named(c, 'rpc_email_set_emails_read_back')
        await self.send_rpc(c, 'rpc_email_set_emails_read', 3, [eid_plain])
        read_back = await self.wait_rpc(c, 'rpc_email_set_emails_read_back')
        self.assertEqual((read_back[0], read_back[1]), (0, 3))
        self.assertEqual([text(e) for e in read_back[2]], [eid_plain])
        self.assertEqual(await self.wait_rpc(c, 'rpc_email_unread_num_changed'), [0, 3, 1])

        # Delete read plain mail.
        await self.send_rpc(c, 'rpc_email_delete_emails', 3, [eid_plain])
        del_back = await self.wait_rpc(c, 'rpc_email_delete_emails_back')
        self.assertEqual(del_back[0], 0)
        self.assertEqual({text(e) for e in del_back[2]}, {eid_plain})
        self.assertEqual((await self.get_row(raw_id, eid_plain))['deleted'], 1)

        # Online push of another sys mail while in game.
        online_eid = await mail.send_mail(self.server, raw_id, title='在线新邮件', content='实时')
        pushed = await self.wait_rpc(
            c, 'rpc_email_receive_email', pred=lambda a: text(a[1]['eid']) == online_eid)
        self.assertEqual(pushed[0], 0)
        await self.wait_rpc(c, 'rpc_email_unread_num_changed', pred=lambda a: a[1] == 3 and a[2] == 2)

        # Restart server on the same SQLite database: read/claim/unread state survives.
        await self.stop_server()
        await self.start_server(level_cap_value=2)
        c2, _, _ = await self.login(0)
        await self.send_rpc(c2, 'rpc_email_pull_emails', 3, 0, 50)
        e_c, lst3, _, _ = await self.wait_rpc(c2, 'rpc_email_pull_emails_back')
        self.assertEqual(e_c, 0)
        by_eid = {text(x['eid']): x for x in lst3}
        self.assertEqual(set(by_eid), {online_eid, eid_main, eid_keep})
        self.assertNotIn(eid_plain, by_eid)  # deleted stayed deleted across restart
        self.assertEqual(by_eid[eid_main]['info']['is_re'], 1)
        self.assertEqual(by_eid[eid_main]['is_read'], 1)
        self.assertEqual(by_eid[online_eid]['is_read'], 0)
        badge2 = await self.wait_rpc(c2, 'rpc_email_unread_num_changed', pred=lambda a: a[1] == 3)
        self.assertEqual(badge2, [0, 3, 2])

    async def test_pagination_limit_order_errors_send_box_and_notify_swallowed(self):
        raw_id = await self.create_offline_character(1)
        t0 = int(time.time()) - 500
        for i in range(55):
            await mail.send_mail(self.server, raw_id, title=f'第{i:02d}封', content=str(i), now=t0 + i)

        c, _, _ = await self.login(1)
        await self.send_rpc(c, 'rpc_email_pull_emails', 3, 0, 100)
        e_c, page1, et, start = await self.wait_rpc(c, 'rpc_email_pull_emails_back')
        self.assertEqual((e_c, len(page1), et, start), (0, 50, 3, 0))
        self.assertEqual(text(page1[0]['title']), '第54封')
        self.assertEqual(text(page1[-1]['title']), '第05封')

        await self.send_rpc(c, 'rpc_email_pull_emails', 3, 50, 50)
        e_c, page2, _, start = await self.wait_rpc(
            c, 'rpc_email_pull_emails_back', pred=lambda a: a[3] == 50)
        self.assertEqual((e_c, len(page2), start), (0, 5, 50))
        self.assertEqual(text(page2[0]['title']), '第04封')
        self.assertEqual(text(page2[-1]['title']), '第00封')
        self.assertFalse({text(x['eid']) for x in page1} & {text(x['eid']) for x in page2})

        # num=0 -> (0, [], etype, start) with e_c=0 (safe empty list for client cache).
        await self.send_rpc(c, 'rpc_email_pull_emails', 3, 0, 0)
        zero = await self.wait_rpc(c, 'rpc_email_pull_emails_back', pred=lambda a: a[3] == 0 and a[0] == 0)
        self.assertEqual(zero, [0, [], 3, 0])

        # start=-1 -> ERR_EMAIL_INDEX (16010) with e_c != 0 so client skips cache.
        await self.send_rpc(c, 'rpc_email_pull_emails', 3, -1, 10)
        bad = await self.wait_rpc(c, 'rpc_email_pull_emails_back', pred=lambda a: a[0] != 0)
        self.assertEqual(bad, [mail.ERR_EMAIL_INDEX, [], 3, -1])

        # Non-inbox etype (4, 5, 99) on inbox RPC -> non-zero (never e_c=0 with None cache list).
        for etype in (4, 5, 99):
            await self.send_rpc(c, 'rpc_email_pull_emails', etype, 0, 10)
            resp = await self.wait_rpc(c, 'rpc_email_pull_emails_back', pred=lambda a, e=etype: a[2] == e)
            self.assertEqual(resp[0], mail.ERR_EMAIL_PULL_FAILED)
            await self.send_rpc(c, 'rpc_email_set_emails_read', etype, [])
            resp = await self.wait_rpc(
                c, 'rpc_email_set_emails_read_back', pred=lambda a, e=etype: a[1] == e)
            self.assertNotEqual(resp[0], 0)
            await self.send_rpc(c, 'rpc_email_delete_emails', etype, [])
            resp = await self.wait_rpc(
                c, 'rpc_email_delete_emails_back', pred=lambda a, e=etype: a[1] == e)
            self.assertNotEqual(resp[0], 0)

        # Send box compatibility: login pull on real client calls rpc_email_send_box_pull_emails(0, N).
        await self.send_rpc(c, 'rpc_email_send_box_pull_emails', 0, 30)
        self.assertEqual(await self.wait_rpc(c, 'rpc_email_send_box_pull_emails_back'), [0, [], 0])
        await self.send_rpc(c, 'rpc_email_send_box_delete_emails', ['abc', 'def'])
        sdel = await self.wait_rpc(c, 'rpc_email_send_box_delete_emails_back')
        self.assertEqual([sdel[0], [text(x) for x in sdel[1]]], [0, ['abc', 'def']])

        # rpc_client_notify_receive_email is swallowed with NO reply and NO unknown_rpc gap.
        await self.settle(c)
        self.drain_named(c, 'rpc_email_unread_num_changed')
        self.drain_named(c, 'rpc_email_receive_email')
        unknown_before = self.server.counters['unknown_rpc']
        session_obj = next(s for s in self.server._sessions if s.entity and s.entity.guid == c.entity.guid)
        unknown_session_before = sum(session_obj.unknown_counts.values())
        await self.send_rpc(c, 'rpc_client_notify_receive_email', ['e1', 'e2'])
        await self.settle(c)
        self.assertEqual(self.server.counters['unknown_rpc'], unknown_before)
        self.assertEqual(sum(session_obj.unknown_counts.values()), unknown_session_before)
        self.assertEqual([n for n, _ in c._mail_inbox if n.startswith('rpc_email_')], [])


class MailSecurityAndAtomicityLiveTests(_MailLoopback):
    async def test_replay_unclaimed_delete_cross_owner_and_concurrent_idempotency(self):
        raw_a = await self.create_offline_character(0)
        raw_b = await self.create_offline_character(1)
        eid_reward = await mail.send_mail(
            self.server, raw_a, title='A的奖励', content='c', reward={'tokens': [(3, 777)]})
        eid_plain = await mail.send_mail(self.server, raw_a, title='A的无附件', content='c')

        # Concurrent duplicate idempotency_key calls produce exactly one row and one eid.
        results = await asyncio.gather(*[
            mail.send_mail_detail(self.server, raw_a, title='并发幂等', content='c',
                                  reward={'tokens': [(3, 1)]}, idempotency_key='concurrent-key')
            for _ in range(8)
        ])
        self.assertEqual(len({r['eid'] for r in results}), 1)
        self.assertEqual(sum(1 for r in results if r['created']), 1)

        ca, pa, _ = await self.login(0)
        cb, pb_player, _ = await self.login(1)

        # Cross-character pull never leaks A's eids to B.
        await self.send_rpc(cb, 'rpc_email_pull_emails', 3, 0, 50)
        e_cb, b_list, _, _ = await self.wait_rpc(cb, 'rpc_email_pull_emails_back')
        self.assertEqual((e_cb, b_list), (0, []))

        # B attempts A's eid on claim / read / delete -> 16002, A's row and B's assets unchanged.
        b_gold_before = pb_player.actor.properties.snapshot_root('base', View.STORE).get('gold', 0)
        for req, back, payload in (
            ('rpc_email_receive_email_reward', 'rpc_email_receive_email_reward_back', (3, eid_reward)),
            ('rpc_email_set_emails_read', 'rpc_email_set_emails_read_back', (3, [eid_reward])),
            ('rpc_email_delete_emails', 'rpc_email_delete_emails_back', (3, [eid_reward])),
        ):
            self.drain_named(cb, back)
            await self.send_rpc(cb, req, *payload)
            resp = await self.wait_rpc(cb, back)
            self.assertEqual(resp[0], mail.ERR_EMAIL_EID_INVALID, req)

        self.drain_named(cb, 'rpc_email_receive_email_reward_back')
        await self.send_rpc(cb, 'rpc_email_receive_multi_emails_reward', 3, [eid_reward])
        self.assertEqual((await self.wait_rpc(cb, 'rpc_email_receive_email_reward_back'))[0],
                         mail.ERR_EMAIL_EID_INVALID)
        self.assertEqual(pb_player.actor.properties.snapshot_root('base', View.STORE).get('gold', 0),
                         b_gold_before)

        for eid in (eid_reward, eid_plain):
            row = await self.get_row(raw_a, eid)
            self.assertEqual((row['is_read'], row['is_claimed'], row['deleted']), (0, 0, 0))

        # A pulls own 3 mails.
        await self.send_rpc(ca, 'rpc_email_pull_emails', 3, 0, 50)
        _, a_list, _, _ = await self.wait_rpc(ca, 'rpc_email_pull_emails_back')
        self.assertEqual(len(a_list), 3)

        # Unclaimed attachment delete -> 16009, original retained; mixed batch also retained.
        self.drain_named(ca, 'rpc_email_delete_emails_back')
        await self.send_rpc(ca, 'rpc_email_delete_emails', 3, [eid_reward])
        self.assertEqual((await self.wait_rpc(ca, 'rpc_email_delete_emails_back'))[0],
                         mail.ERR_EMAIL_REWARD_NOT_RECEIVE)
        self.drain_named(ca, 'rpc_email_delete_emails_back')
        await self.send_rpc(ca, 'rpc_email_delete_emails', 3, [eid_plain, eid_reward])
        self.assertEqual((await self.wait_rpc(ca, 'rpc_email_delete_emails_back'))[0],
                         mail.ERR_EMAIL_REWARD_NOT_RECEIVE)
        self.assertEqual((await self.get_row(raw_a, eid_plain))['deleted'], 0)

        # Replay attack: concurrent claims of the SAME eid (8 parallel RPC frames) grant exactly once.
        self.drain_named(ca, 'rpc_email_receive_email_reward_back')
        gold0 = pa.actor.properties.snapshot_root('base', View.STORE).get('gold', 0)
        for _ in range(8):
            await self.send_rpc(ca, 'rpc_email_receive_email_reward', 3, eid_reward)
        seen_codes = []
        for _ in range(8):
            args = await self.wait_rpc(ca, 'rpc_email_receive_email_reward_back')
            seen_codes.append(args[0])
        await self.settle(ca)
        self.assertEqual(seen_codes.count(0), 1)
        self.assertEqual(seen_codes.count(mail.ERR_EMAIL_RECEIVE_AGAIN), 7)
        self.assertEqual(pa.actor.properties.snapshot_root('base', View.STORE).get('gold', 0) - gold0, 777)
        row_claimed = await self.get_row(raw_a, eid_reward)
        self.assertEqual((row_claimed['is_claimed'], row_claimed['is_read']), (1, 1))

        # After claim, deletion succeeds; claiming deleted mail then returns 16002.
        self.drain_named(ca, 'rpc_email_delete_emails_back')
        await self.send_rpc(ca, 'rpc_email_delete_emails', 3, [eid_reward])
        self.assertEqual((await self.wait_rpc(ca, 'rpc_email_delete_emails_back'))[0], 0)
        self.assertEqual((await self.get_row(raw_a, eid_reward))['deleted'], 1)
        self.drain_named(ca, 'rpc_email_receive_email_reward_back')
        await self.send_rpc(ca, 'rpc_email_receive_email_reward', 3, eid_reward)
        self.assertEqual((await self.wait_rpc(ca, 'rpc_email_receive_email_reward_back'))[0],
                         mail.ERR_EMAIL_EID_INVALID)

        # No-attachment mail claim -> 16004.
        self.drain_named(ca, 'rpc_email_receive_email_reward_back')
        await self.send_rpc(ca, 'rpc_email_receive_email_reward', 3, eid_plain)
        self.assertEqual((await self.wait_rpc(ca, 'rpc_email_receive_email_reward_back'))[0],
                         mail.ERR_EMAIL_NO_REWARD)

    async def test_full_bag_atomic_rollback_and_equip_bag_full(self):
        raw_id = await self.create_offline_character(2)
        c, player, _ = await self.login(2)
        fillers = non_stack_normal_ids(self.tw, 40)
        spare_normal = next(no for no in non_stack_normal_ids(self.tw, 80) if no not in fillers)
        normal_items = self.world.normal_items

        def fill(state):
            state[NORMAL_BAG] = {'capacity': 40}
            for no in fillers:
                normal_items.grant(state, no, 1)
            return b'fill-bag'

        await self.edit_state(player, 'test.mail.fillbag', fill)
        before = player.actor.properties.snapshot(View.STORE)
        # Mail has exp + gold + silver + diamond + gem + equip + one non-stack normal item that cannot fit.
        eid_full = await mail.send_mail(
            self.server, raw_id, title='满包奖励', content='c',
            reward={'exp': 300, 'tokens': [(3, 5000), (2, 2000), (0, 10)],
                    'stuffs': [(ITEM_BOX, 1), (ITEM_GEM, 1), (ITEM_EQUIP, 1), (spare_normal, 1)]})
        await self.send_rpc(c, 'rpc_email_receive_email_reward', 3, eid_full)
        back = await self.wait_rpc(c, 'rpc_email_receive_email_reward_back')
        self.assertEqual(back, [mail.ERR_BAG_NORMAL_FULL, 3, eid_full.encode()])
        await self.settle(c)
        # Completely untouched: exp, currencies, normal bag, gem bag, equip bag, is_claimed all unchanged.
        after = player.actor.properties.snapshot(View.STORE)
        for root in ('base', 'exp' if 'exp' in after else 'base', NORMAL_BAG, diamonds.BAG, TASK_BAG,
                     equipment.BAG):
            self.assertEqual(after.get(root), before.get(root), root)
        row = await self.get_row(raw_id, eid_full)
        self.assertEqual((row['is_claimed'], row['is_read']), (0, 0))

        # Equip bag full case (separate mail without normal stuffs).
        eid_equip = await mail.send_mail(
            self.server, raw_id, title='装备满包', content='c',
            reward={'tokens': [(3, 1234)], 'stuffs': [(ITEM_EQUIP, 1)]})

        def fill_equip(state):
            equipment.initialize(state, self.tw)
            for _ in range(30):
                equipment.grant(state, self.tw, ITEM_EQUIP)
            return b'fill-equip'

        await self.edit_state(player, 'test.mail.fillequip', fill_equip)
        gold_before_eq = player.actor.properties.snapshot_root('base', View.STORE).get('gold', 0)
        self.drain_named(c, 'rpc_email_receive_email_reward_back')
        await self.send_rpc(c, 'rpc_email_receive_email_reward', 3, eid_equip)
        self.assertEqual((await self.wait_rpc(c, 'rpc_email_receive_email_reward_back'))[0],
                         mail.ERR_BAG_NORMAL_FULL)
        self.assertEqual((await self.get_row(raw_id, eid_equip))['is_claimed'], 0)
        self.assertEqual(player.actor.properties.snapshot_root('base', View.STORE).get('gold', 0),
                         gold_before_eq)

    async def test_multi_claim_reports_prior_success_on_storage_error(self):
        c, player, raw_id = await self.login(0)
        ids = [await mail.send_mail(self.server, raw_id, title='附件', content='铜钱',
                                    reward={'tokens': [(3, 50)]}) for _ in range(2)]
        claim = mail.claim_reward

        async def fail_second(world, owner, etype, eid, **kwargs):
            if eid == ids[1]:
                raise sqlite3.OperationalError()
            return await claim(world, owner, etype, eid, **kwargs)

        before = c.properties['base'].get('gold', 0)
        with patch.object(mail, 'claim_reward', fail_second):
            await mail.handle_claim_multi(player.session, 'rpc_email_receive_multi_emails_reward', [3, ids])
        await self.settle(c)
        replies = self.drain_named(c, 'rpc_email_receive_email_reward_back')
        self.assertEqual([(code, text(eid)) for code, _, eid in replies],
                         [(0, ids[0]), (mail.ERR_EMAIL_RECEIVE_REWARD_FAILED, ids[1])])
        self.assertEqual(c.properties['base']['gold'], before + 50)
        self.assertEqual((await self.get_row(raw_id, ids[1]))['is_claimed'], 0)

    async def test_multi_claim_stops_at_middle_full_bag_keeping_prior_claims(self):
        raw_id = await self.create_offline_character(3)
        c, player, _ = await self.login(3)
        fillers = non_stack_normal_ids(self.tw, 40)
        spares = [no for no in non_stack_normal_ids(self.tw, 80) if no not in fillers]
        item_one, item_two = spares[0], spares[1]
        normal_items = self.world.normal_items

        def fill39(state):
            state[NORMAL_BAG] = {'capacity': 40}
            for no in fillers[:39]:
                normal_items.grant(state, no, 1)
            return b'fill-39'

        await self.edit_state(player, 'test.mail.fill39', fill39)

        # Mail 1: 1 non-stack item (fits into last free slot #40).
        t_now = int(time.time()) - 10
        e1 = await mail.send_mail(self.server, raw_id, title='一', content='c',
                                  reward={'stuffs': [(item_one, 1)]}, now=t_now)
        # Mail 2: gold + 1 non-stack item (fails because 0 normal slots left).
        e2 = await mail.send_mail(self.server, raw_id, title='二', content='c',
                                  reward={'tokens': [(3, 888)], 'stuffs': [(item_two, 1)]}, now=t_now + 1)
        # Mail 3: silver only (must NOT be attempted after e2 fails — immediate stop).
        e3 = await mail.send_mail(self.server, raw_id, title='三', content='c',
                                  reward={'tokens': [(2, 666)]}, now=t_now + 2)

        silver0 = player.actor.properties.snapshot_root('base', View.STORE).get('silver', 0)
        gold0 = player.actor.properties.snapshot_root('base', View.STORE).get('gold', 0)
        await self.send_rpc(c, 'rpc_email_receive_multi_emails_reward', 3, [e1, e2, e3])

        b1 = await self.wait_rpc(c, 'rpc_email_receive_email_reward_back', pred=lambda a: text(a[2]) == e1)
        b2 = await self.wait_rpc(c, 'rpc_email_receive_email_reward_back', pred=lambda a: text(a[2]) == e2)
        self.assertEqual(b1[0], 0)
        self.assertEqual(b2[0], mail.ERR_BAG_NORMAL_FULL)
        unread_push = await self.wait_rpc(c, 'rpc_email_unread_num_changed')
        self.assertEqual(unread_push[0], 0)
        await self.settle(c)
        # e3 never received any callback.
        self.assertEqual([a for a in self.drain_named(c, 'rpc_email_receive_email_reward_back')
                          if text(a[2]) == e3], [])

        # e1 retained & claimed, e2 & e3 unclaimed; zero partial gold from e2, zero silver from e3.
        snap = player.actor.properties.snapshot(View.STORE)
        self.assertEqual(bag_count(snap, NORMAL_BAG, item_one), 1)
        self.assertEqual(bag_count(snap, NORMAL_BAG, item_two), 0)
        self.assertEqual(snap['base'].get('gold', 0), gold0)
        self.assertEqual(snap['base'].get('silver', 0), silver0)
        self.assertEqual((await self.get_row(raw_id, e1))['is_claimed'], 1)
        self.assertEqual((await self.get_row(raw_id, e2))['is_claimed'], 0)
        self.assertEqual((await self.get_row(raw_id, e3))['is_claimed'], 0)

    async def test_expired_mail_filtered_cleaned_and_never_expire(self):
        raw_id = await self.create_offline_character(4)
        # Keep login on the valid side of the boundary regardless of socket latency.
        now = int(time.time())
        self.enterContext(patch.object(mail, 'time', SimpleNamespace(time=lambda: now)))
        long_ago = now - 40 * mail.ONE_DAY_SECOND
        eid_exp = await mail.send_mail(self.server, raw_id, title='过期信', content='c',
                                      reward={'tokens': [(3, 999)]}, now=long_ago)
        self.assertEqual((await self.get_row(raw_id, eid_exp))['expire_at'],
                         long_ago + mail.EMAIL_DEFAULT_EXPIRE_TS)

        # Direct insert with 1-second future expiry for online-expiry test.
        short_row, _ = await self.server.db.chat(
            lambda conn: store.insert_email(
                conn, eid='s' * 32, character_id=raw_id.hex(), etype=3, title='短命', content='c',
                reward_json=json.dumps({'tokens': [[3, 555]]}),
                created_at=now - 30, expire_at=now + 1))
        self.assertEqual(short_row['eid'], 's' * 32)
        eid_alive = await mail.send_mail(self.server, raw_id, title='有效信', content='c')
        eid_forever = await mail.send_mail(
            self.server, raw_id, title='永久', content='c', expire_days=-1)

        em_forever = mail.serialize_email(await self.get_row(raw_id, eid_forever))
        self.assertEqual(em_forever['expire_ts'], -1)

        c, player, _ = await self.login(4)
        # Login cleaned the 40-day-old expired mail; unread=3 (短命 + 有效信 + 永久).
        badge = await self.wait_rpc(c, 'rpc_email_unread_num_changed')
        self.assertEqual(badge, [0, 3, 3])
        self.assertEqual((await self.get_row(raw_id, eid_exp))['deleted'], 1)

        # Claiming the 40-day-old expired mail -> 16002 and zero gold.
        await self.send_rpc(c, 'rpc_email_receive_email_reward', 3, eid_exp)
        self.assertEqual((await self.wait_rpc(c, 'rpc_email_receive_email_reward_back'))[0],
                         mail.ERR_EMAIL_EID_INVALID)
        self.assertEqual(player.actor.properties.snapshot_root('base', View.STORE).get('gold', 0), 0)

        # At expire_at the short mail must disappear and its reward must be refused.
        now = short_row['expire_at']
        await self.send_rpc(c, 'rpc_email_pull_emails', 3, 0, 50)
        _, lst, _, _ = await self.wait_rpc(c, 'rpc_email_pull_emails_back')
        self.assertEqual({text(x['eid']) for x in lst}, {eid_alive, eid_forever})

        self.drain_named(c, 'rpc_email_receive_email_reward_back')
        await self.send_rpc(c, 'rpc_email_receive_email_reward', 3, 's' * 32)
        self.assertEqual((await self.wait_rpc(c, 'rpc_email_receive_email_reward_back'))[0],
                         mail.ERR_EMAIL_EID_INVALID)
        self.assertEqual(player.actor.properties.snapshot_root('base', View.STORE).get('gold', 0), 0)

        # Never-expire mail is claimable.
        eid_forever_r = await mail.send_mail(
            self.server, raw_id, title='永久奖励', content='c', reward={'tokens': [(3, 42)]},
            expire_days=-1)
        await self.send_rpc(c, 'rpc_email_receive_email_reward', 3, eid_forever_r)
        ok = await self.wait_rpc(
            c, 'rpc_email_receive_email_reward_back', pred=lambda a: a[0] == 0)
        self.assertEqual(text(ok[2]), eid_forever_r)


class MailGmServiceTests(_MailLoopback):
    async def test_gm_send_mail_online_offline_list_and_offline_db(self):
        raw_id = await self.create_offline_character(5)
        raw_other = await self.create_offline_character(6)
        gm = GmService(app=self.server, console=Console(self.world, test_balances=True),
                       mode='live', log_dir=self.root / 'gm_logs')

        # Offline character mail via GM -> persisted, listed, no fake item IDs.
        res_off = await gm.send_mail(raw_id, 'GM离线', '离线正文', {'tokens': [(3, 100)]})
        self.assertTrue(res_off['ok'])
        self.assertTrue(res_off['created'])
        before_count = len(await gm.list_emails(raw_id))

        with self.assertRaises(ValueError):
            await gm.send_mail(raw_id.hex(), '坏物品', 'c', {'stuffs': [(88888888, 1)]})
        with self.assertRaises(ValueError):
            await gm.send_mail(raw_id.hex(), '坏货币', 'c', {'tokens': [(99999, 1)]})
        self.assertEqual(len(await gm.list_emails(raw_id)), before_count)
        failed_audits = [e for e in gm.audit.recent(20) if e['action'] == 'send_mail' and not e['ok']]
        self.assertEqual(len(failed_audits), 2)
        ok_audits = [e for e in gm.audit.recent(20) if e['action'] == 'send_mail' and e['ok']]
        self.assertGreaterEqual(len(ok_audits), 1)

        # Online character mail via GM triggers immediate push and is claimable by player.
        c, player, _ = await self.login(5)
        res_on = await gm.send_mail(raw_id, 'GM在线', '在线正文', reward={'tokens': [(3, 300)], 'exp': 20})
        self.assertTrue(res_on['ok'])
        push = await self.wait_rpc(c, 'rpc_email_receive_email',
                                   pred=lambda a: text(a[1]['eid']) == res_on['eid'])
        self.assertEqual(push[0], 0)
        self.assertEqual(text(push[1]['title']), 'GM在线')
        lst = await gm.list_emails(raw_id)
        titles = {e['title'] for e in lst}
        self.assertIn('GM离线', titles)
        self.assertIn('GM在线', titles)
        self.assertFalse(any(e['character_id'] != raw_id.hex() for e in lst))

        await self.send_rpc(c, 'rpc_email_receive_email_reward', 3, res_on['eid'])
        ok_back = await self.wait_rpc(c, 'rpc_email_receive_email_reward_back', pred=lambda a: a[0] == 0)
        self.assertEqual(text(ok_back[2]), res_on['eid'])
        self.assertEqual(player.actor.properties.snapshot_root('base', View.STORE).get('gold', 0), 300)

        # Only an explicitly authorized standalone writer may bypass the running server.
        other_path = self.root / 'standalone.sqlite3'
        tmp_db = Database(other_path)
        await tmp_db.open()
        await tmp_db.close()

        gm_off = GmService(mode='offline', db_path=other_path, log_dir=self.root / 'gm_off_logs',
                           allow_offline_mail=True)
        r_off = await gm_off.send_mail(raw_other.hex(), '离线库直发', 'c', {'stuffs': [(ITEM_BOX, 2)]})
        self.assertTrue(r_off['ok'])
        listed = await gm_off.list_emails(raw_other)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]['title'], '离线库直发')
        self.assertEqual(listed[0]['reward']['stuffs'], [[ITEM_BOX, 2]])
        with self.assertRaises(ValueError):
            await gm_off.send_mail(raw_other, '无效模板', 'c', {'stuffs': [(77777777, 1)]})
        self.assertEqual(len(await gm_off.list_emails(raw_other)), 1)
