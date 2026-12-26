"""Offline TW 63.1.1.79 tests of the Jinling guild battle and vault."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import guild, p11_treasure_guild_war as war
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.storage import emails, guild as store
from tests.unit.test_p11b_pvp_guild import PROJECT, EXPORT, RpcCatalog, opened


class LocalWorld:
    pass


class Vault(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = RpcCatalog.load(EXPORT, compat=PROJECT / 'data/rpc_names.json')
        cls.registry = Registry(catalog=cls.catalog).current

    def connect(self):
        db = sqlite3.connect(self.path)
        db.execute('PRAGMA foreign_keys=ON')
        db.row_factory = sqlite3.Row
        db.executescript(store.SCHEMA + war.SCHEMA + emails.SCHEMA)
        self.addCleanup(db.close)
        return db

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / 'local.sqlite'
        self.db = self.connect()
        self.now = opened(24, 19, 45)
        self.start = opened(24, 20, 0)
        self.codec = IdCodec('base64')
        self.host, self.guest, self.leader, self.deputy, self.other, self.member = (
            new_id() for _ in range(6))
        for i, (gid, pid) in enumerate(((self.host, self.leader), (self.guest, self.other)), 1):
            store.insert_guild(self.db, dict(gid=gid, hostnum=1, seq=i, name=f'guild{i}', intro='',
                                           gid_force=i + 3, level=4, founder=pid, leader=pid,
                                           created_at=self.now - 60 * 86400))
            store.add_member(self.db, gid, pid, guild.LEADER, self.now)
        store.add_member(self.db, self.host, self.deputy, guild.DEPUTY, self.now)
        store.add_member(self.db, self.host, self.member, guild.FORMAL, self.now)
        self.battle = war.force_match(self.db, self.tw, self.host, self.guest, self.now)
        self.n = self.battle['id']
        for pid, gid in ((self.leader, self.host), (self.deputy, self.host), (self.other, self.guest)):
            war._participate(self.db, self.n, pid, gid)
        self.db.commit()

    def row(self):
        return war._query(self.db, 'SELECT * FROM guild_conflicts WHERE id=?', (self.n,))[0]

    def capture(self, guild_id, number, secs, ident):
        return store.atomic(self.db, war.score, self.tw, self.n, guild_id, 'flag',
                            ident, self.start + secs, number)

    def finish(self):
        for point, minute in ((7, 0), (3, 4), (5, 10), (2, 15), (4, 23)):
            self.assertTrue(self.capture(self.host, point, 60 * minute, f'cap-{point}'))
        self.assertEqual(self.row()['winner'], self.host)

    def view(self):
        return war.vault_view(self.db, self.codec, self.tw, self.host)[14][0]

    def assign(self, actor, member, rewards, op=None):
        return store.atomic(self.db, war.allocate, self.tw, actor, member, 14, 0, rewards, op)

    def test_real_release_order_distance_and_ownership_changes(self):
        self.assertEqual(self.battle['ends'], opened(24, 20, 45))
        self.assertEqual(list(war.force_points(self.tw, self.battle, self.start - 1)), [])
        first, = list(war.force_points(self.tw, self.battle, self.start))
        self.assertEqual(first[0], 7)
        pos = first[1]['point_position']
        self.assertEqual(war.point_at(self.tw, self.battle, self.start, pos), 7)
        for side in ('default_1', 'default_2'):
            self.assertIsNone(war.point_at(self.tw, self.battle, self.start,
                              self.tw.get('guild_force_battle_base', 1)[side]))
        self.assertFalse(self.capture(self.host, 7, -1, 'too_early'))
        self.assertFalse(self.capture(self.host, 3, 239, 'not_released'))
        self.assertTrue(self.capture(self.host, 7, 0, 'first'))
        self.assertFalse(self.capture(self.host, 7, 15, 'same_owner'))
        self.assertFalse(self.capture(self.guest, 7, 14, 'cooldown'))
        self.assertTrue(self.capture(self.guest, 7, 15, 'takeover'))
        self.assertFalse(self.capture(self.host, 7, 30, 'first'))
        self.assertEqual((self.row()['host_flags'], self.row()['guest_flags']), (0, 1))
        flags = war.strongholds(self.db, self.codec, self.tw, self.row(), self.start + 20)
        self.assertEqual(flags[7]['ownership'], {1: self.codec.wire(self.host), 2: self.codec.wire(self.guest)})

    def test_seven_chests_actual_windows_and_single_winner_recover_on_restart(self):
        self.assertFalse(list(war.chest_windows(self.tw, self.start)))
        for i in range(7):
            stamp = self.start + 110 + i * 240
            area, key, pos = next(war.chest_windows(self.tw, stamp))
            row = self.tw.get('spaces.s10004.interactAreaStuff', area)
            self.assertIn(pos, row['center_coordinate_list'])
            self.assertEqual((area, key), (i + 1, '78_1'))
            self.assertFalse(store.atomic(self.db, war._open_chest, self.tw, self.n,
                                         self.host, self.member, area, stamp))
            self.assertTrue(store.atomic(self.db, war._open_chest, self.tw, self.n,
                                        self.host, self.leader, area, stamp))
            self.assertFalse(store.atomic(self.db, war._open_chest, self.tw, self.n,
                                         self.guest, self.other, area, stamp))
        self.assertFalse(list(war.chest_windows(self.tw, self.start + 30 * 60)))
        self.db.close()
        self.db = self.connect()
        self.assertEqual(war.secret_counts(self.db, self.codec, self.row())[self.codec.wire(self.host)], 7)
        self.assertTrue(self.capture(self.host, 1, 1800, 'cap-1'))
        due, active = store.atomic(self.db, war._expire, self.battle['ends'], self.tw)
        self.assertEqual(due[0]['winner'], self.host)
        self.assertFalse(active)
        twice = self.view()
        self.assertEqual(twice['items'][500238]['num'], 7)
        store.atomic(self.db, war.settle_vault, self.tw, self.n)
        self.assertEqual(self.view(), twice)
        mails = list(self.db.execute('SELECT character_id,template_no,reward_json FROM character_emails'))
        self.assertEqual([tuple(row) for row in mails], [(self.leader.hex(), 1377, None)])

    def test_earned_boxes_follow_rank_table_and_treasure_cap(self):
        self.assertEqual(war.force_rewards(self.tw, 0, False, 1, 0), ({}, None))
        self.assertEqual(war.force_rewards(self.tw, 199, True, 1, 0)[0], {500009: 10})
        self.assertEqual(war.force_rewards(self.tw, 200, True, 1, 0)[0], {500009: 15})
        self.assertEqual(war.force_rewards(self.tw, 1000, False, 1, 0)[0], {500010: 11})
        self.assertEqual(war.force_rewards(self.tw, 1000, True, 60, 10),
                         ({500009: 30, 500011: 7, 500238: 21}, 1384))

    def test_permissions_limits_and_allocation_replay(self):
        self.finish()
        self.assertEqual(self.view()['time'], self.now)
        for actor, target, items in (
                (self.member, self.leader, {500009: 1}), (self.leader, self.member, {500009: 1}),
                (self.leader, self.other, {500009: 1}), (self.leader, self.leader, {500009: True}),
                (self.leader, self.leader, {500009: 1, 500238: 1}),
                (self.leader, self.leader, {500009: 9})):
            with self.assertRaises(war.Refuse):
                self.assign(actor, target, items)
        self.assertEqual(self.view()['items'][500009], {'num': 10, 'limit': 8})
        self.assign(self.deputy, self.leader, {500009: 4}, 'frame-42')
        self.db.close()
        self.db = self.connect()
        self.assign(self.deputy, self.leader, {500009: 4}, 'frame-42')
        self.assertEqual(self.view()['items'][500009]['num'], 6)
        with self.assertRaises(war.Refuse):
            self.assign(self.deputy, self.leader, {500009: 1}, 'frame-42')
        pending = war.pending_vault(self.db, self.leader)
        self.assign(self.leader, self.leader, {500009: 4}, 'frame-43')
        with self.assertRaises(war.Refuse):
            store.atomic(self.db, war.mark_vault, self.leader, pending)
        rows = war.pending_vault(self.db, self.leader)
        store.atomic(self.db, war.mark_vault, self.leader, rows)
        self.assertFalse(war.pending_vault(self.db, self.leader))
        with self.assertRaises(war.Refuse):
            self.assign(self.deputy, self.leader, {500009: 1})
        self.assertEqual(self.view()['items'][500009]['num'], 2)
        with self.assertRaises(war.Refuse):
            war.force_match(self.db, self.tw, self.host, self.guest, self.start + 1500)

    def participant(self):
        me = self.leader
        app, world = NS(codec=self.codec), LocalWorld()
        world.app, app.world, world.tw = app, world, self.tw
        props = NS(entity_id=me, state={NORMAL_BAG: {'capacity': NormalItems.load(self.tw).slots}})
        position = self.tw.get('guild_force_battle_stronghold_position', 7)['point_position']
        body = NS(spaceno=war.FORCE_SPACE, level=129, position=position)
        peer = NS(lock=asyncio.Lock(), pending=False, space_id=self.battle['map_id'],
                  actor=NS(guid=42, properties=props, body=body), combat=NS(dead=False))
        peer.session = NS(app=app, entity=NS(guid=42), state='IN_GAME', char=NS(id=me),
                          reply=AsyncMock(), session_id='test', frame_number=1)
        world.players, world.flush_owner = {42: peer}, AsyncMock()
        hub = war._hub(world)
        hub.participants[me], hub.maps[self.n] = (self.host, self.n), self.battle['map_id']

        async def chat(op, *args):
            return op(self.db, *args)

        async def commit(p, name, fn, *, extra_commit):
            self.assertTrue(p.lock.locked())
            draft = deepcopy(props.state)
            result = fn(draft)
            store.atomic(self.db, extra_commit, me, draft)
            props.state = draft
            return result

        async def info(w, pid):
            return war.guild_projection(self.db, self.codec, self.tw, self.host, self.start)

        world.change_locked, app.db = commit, NS(chat=chat, delivered=AsyncMock())
        self.enterContext(patch.object(guild, 'viewer_data', info))
        return world, peer

    async def submit(self, peer, name, *args, **kwargs):
        method = self.registry.by_name[self.registry.by_index[self.catalog.get(name).index]]
        fields = method.match_keywords(len(args), kwargs)
        await method.handler(peer.session, name, args + tuple(kwargs[k] for k in fields))
        return peer.session.reply.call_args.args

    async def test_actual_registry_keywords_atomic_full_bag_retry_and_deduplicated_claim(self):
        self.finish()
        world, peer = self.participant()
        props = peer.actor.properties
        bag = props.state[NORMAL_BAG]
        for idx in range(1, bag['capacity'] + 1):
            bag[new_id().hex()] = {'index': idx, 'No': 500010, 'wrap_count': 1}
        NormalItems.load(self.tw).validate(props.state)
        params = dict(i=0, mem=self.codec.wire(self.leader), rewards={500009: 2}, play_id=14)
        back = war.VAULT_DISPATCH + '_back'
        for _ in range(2):
            result = await self.submit(peer, war.VAULT_DISPATCH, **params)
            self.assertEqual(result[:3], (back, 0, back))
        self.assertEqual(self.view()['items'][500009]['num'], 8)
        self.assertEqual((await self.submit(peer, war.VAULT_RECEIVE))[1], 30)
        self.assertTrue(war.pending_vault(self.db, self.leader))
        self.db.close()
        self.db = self.connect()
        props.state[NORMAL_BAG] = {'capacity': bag['capacity']}
        calls = await asyncio.gather(*(self.submit(peer, war.VAULT_RECEIVE) for _ in range(2)))
        self.assertCountEqual([row[1] for row in calls], [0, guild.PARA])
        self.assertEqual([(v['No'], v['wrap_count']) for k, v in item_entries(props.state[NORMAL_BAG])],
                         [(500009, 2)])
        self.assertFalse(war.pending_vault(self.db, self.leader))
        self.assertEqual(self.view()['in_mems'][self.codec.wire(self.leader)]['items'][500009],
                         dict(num=2, received=2))

    async def test_flag_cannot_complete_by_spamming_or_moving_outside_the_post(self):
        world, peer = self.participant()
        flag = 'guild_force_battle_build_flag'
        hold = self.tw.get('guild_force_battle_base', 1)['unlock_time']
        clock = NS(time=lambda: self.start)
        self.enterContext(patch.object(war, 'time', clock))
        home = peer.actor.body.position
        self.assertEqual((await self.submit(peer, flag))[-1], {'errcode': 0})
        self.assertEqual((await self.submit(peer, flag))[-1], {'errcode': war.NO_FLAG})
        await self.submit(peer, 'guild_battle_interrupt_build_flag')
        await war.tick(world, self.start + hold)
        self.assertEqual(self.row()['host_flags'], 0)
        await self.submit(peer, flag)
        peer.actor.body.position = self.tw.get('guild_force_battle_base', 1)['default_1']
        await war.tick(world, self.start + hold + 1)
        self.assertEqual(self.row()['host_flags'], 0)
        peer.actor.body.position = home
        clock.time = lambda: self.start + hold + 2
        await self.submit(peer, flag)
        await war.tick(world, clock.time() + hold - 1)
        self.assertEqual(self.row()['host_flags'], 0)
        clock.time = lambda: self.start + 2 * hold + 2
        await war.tick(world, clock.time())
        self.assertEqual(self.row()['host_flags'], 1)
        sent = [call.args for call in peer.session.reply.await_args_list]
        for msg in sent:
            self.assertIn('S2C', self.catalog.get(msg[0]).directions)
        packet = next(msg[1] for msg in sent if msg[0] == 'rpc_guild_force_battle_service')
        self.assertEqual(packet['secret_treasure'], {self.codec.wire(self.host): 0,
                                                    self.codec.wire(self.guest): 0})
        self.assertEqual((await self.submit(peer, flag))[-1], {'errcode': war.NO_FLAG})
