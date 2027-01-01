"""Offline simulations from the locked TW 63.1.1.79 tables. server-only draft."""
import asyncio
from copy import deepcopy
from datetime import datetime
import json
import random
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import day_play, guild, p11_treasure_guild_war as war
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.teams import Group
from hjyy.services.tw_data import TwData
from hjyy.storage import guild as store
from hjyy.sync import daily


def database():
    db = sqlite3.connect(':memory:')
    db.execute('PRAGMA foreign_keys = ON')
    db.executescript(store.SCHEMA)
    db.executescript(war.SCHEMA)
    return db


class Conflicts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.db = db = database()
        self.addCleanup(db.close)
        self.now = 1_800_000_000
        self.a, self.b, self.c, self.owner, self.target, self.other = (new_id() for _ in range(6))
        for i, (gid, leader) in enumerate(zip((self.a, self.b, self.c), (self.owner, self.target, self.other)), 1):
            record = dict(gid=gid, hostnum=1, seq=i, name=f'guild{i}', intro='', gid_force=i+3,
                          level=4, founder=leader, leader=leader, created_at=self.now - 60 * 86400)
            store.insert_guild(db, record)
            store.add_member(db, gid, leader, guild.LEADER, self.now)
            store.add_assets(db, gid, 90_000_000, 0, 0, 120_000_000)
        db.commit()

    def quote(self, **kw):
        opts = dict(pid=self.owner, level=129, opponent=self.b, scene=None, start=0,
                    use_stuff=False, now=self.now)
        return war.quote(self.db, self.tw, **(opts | kw))

    def result(self, ident):
        return war._query(self.db, 'SELECT * FROM guild_conflicts WHERE id=?', (ident,))[0]

    def error(self, expected, fn, *args, **kw):
        with self.assertRaises(war.Refuse) as exc:
            fn(*args, **kw)
        self.assertEqual(exc.exception.code, expected)

    def test_declare_permissions_time_and_funds(self):
        member = new_id()
        store.add_member(self.db, self.a, member, guild.FORMAL, self.now)
        for kw, code in ((dict(pid=new_id()), war.NO_GUILD), (dict(pid=member), war.NO_AUTH),
                         (dict(opponent=self.a), war.SELF), (dict(opponent=new_id()), war.TARGET_MISSING),
                         (dict(scene=6), war.WRONG_SPACE), (dict(scene=True), war.WRONG_SPACE),
                         (dict(start=self.now - 1), war.BAD_TIME), (dict(start=self.now + 172801), war.BAD_TIME),
                         (dict(opened=self.now + 1), war.BAD_TIME), (dict(level=9), war.NO_AUTH),
                         (dict(level=130), war.NO_AUTH), (dict(use_stuff=2), guild.PARA)):
            with self.subTest(kw=kw):
                self.error(code, self.quote, **kw)
        self.db.execute('UPDATE guilds SET level=7 WHERE gid=?', (self.b,))
        self.error(war.LEVEL_GAP, self.quote)
        self.db.execute('UPDATE guilds SET level=4,hostnum=2 WHERE gid=?', (self.b,))
        self.error(war.CROSS, self.quote)
        self.db.execute('UPDATE guilds SET hostnum=1 WHERE gid=?', (self.b,))
        self.db.execute('UPDATE guild_assets SET found=4999999 WHERE gid=?', (self.a,))
        self.error(war.SHORT_FUNDS, self.quote, scene=5)
        self.assertEqual(self.quote(use_stuff=True)[5:], (0, 397772, 1))
        self.assertEqual(self.quote(scene=5, use_stuff=True)[5:], (0, 397772, 1))
        self.assertFalse(war.current_wars(self.db, self.a, self.now))

    def test_charge_and_pair_rollback_together(self):
        initial = store.assets(self.db, self.a)
        proposed = self.quote()
        self.assertEqual(proposed[5:], (12_000_000, 0, 0))

        def interrupted(conn):
            war.post_declaration(conn, proposed)
            raise RuntimeError('simulated commit failure')

        with self.assertRaises(RuntimeError):
            store.atomic(self.db, interrupted)
        self.assertEqual(store.assets(self.db, self.a), initial)
        self.assertFalse(war.current_wars(self.db, self.a, self.now))
        ident = store.atomic(self.db, war.post_declaration, proposed)
        self.assertEqual(self.result(ident)['cost'], 12_000_000)
        self.assertEqual(store.assets(self.db, self.a)[0], initial[0] - 12_000_000)
        self.error(war.DUPLICATE, self.quote)
        self.error(war.DUPLICATE, self.quote, pid=self.target, opponent=self.a)
        self.assertEqual(store.assets(self.db, self.b), initial)

    def test_delayed_war_maps_and_three_day_prices(self):
        for i, cost in enumerate((5_000_000, 5_000_000, 6_000_000, 7_500_000)):
            quoted = self.quote(scene=21, start=self.now + 5)
            self.assertEqual(quoted[5], cost)
            ident = store.atomic(self.db, war.post_declaration, quoted)
            self.assertIsNone(war._opposed(self.db, self.tw, self.owner, self.target, 21, self.now))
            self.assertIsNone(war._opposed(self.db, self.tw, self.owner, self.target, 5, self.now + 5))
            battle = war._opposed(self.db, self.tw, self.owner, self.target, 21, self.now + 5)
            self.assertEqual(battle[0]['id'], ident)
            self.now = quoted[4]
            self.assertEqual(war.close_due(self.db, self.now), 1)
            self.assertIsNone(self.result(ident)['winner'])
            if i == 1:
                self.assertEqual(self.quote(use_stuff=1)[-1], 2)
        self.now += 3 * 86400
        self.assertEqual(self.quote(scene=21)[5], 5_000_000)

    def test_only_server_kills_score_and_no_late_result_changes(self):
        ident = war.post_declaration(self.db, self.quote())
        for gid, event, key, change in ((self.a, 'kill', 'life1', True), (self.a, 'kill', 'life1', False),
                                         (self.b, 'kill', 'life1', False), (self.c, 'kill', 'life2', False),
                                         (self.a, 'flag', 'x', False), (self.b, 'heal', 'heal1', True)):
            self.assertEqual(war.score(self.db, self.tw, ident, gid, event, key, self.now), change)
        before = self.result(ident)
        self.assertEqual((before['host_score'], before['guest_score']), (2, 1))
        self.assertFalse(war.score(self.db, self.tw, ident, self.b, 'kill', 'late', before['ends']))
        self.assertEqual(war.close_due(self.db, before['ends']), 1)
        self.assertEqual(war.close_due(self.db, before['ends']), 0)
        self.assertFalse(war.score(self.db, self.tw, ident, self.b, 'kill', 'again', self.now))
        self.assertEqual(self.result(ident)['winner'], self.a)

    def test_force_sign_up_and_capture(self):
        self.now = opened(24, 19, 45)
        self.db.execute('UPDATE guilds SET gid_force=4 WHERE gid=?', (self.b,))
        self.error(guild.FORCE_NOT_IN_TABLE, war.force_match, self.db, self.tw, self.a, self.b, self.now)
        self.db.execute('UPDATE guilds SET gid_force=5 WHERE gid=?', (self.b,))
        queue = [(self.a, {self.owner})]
        gid, battle = war._join(self.db, self.tw, self.target, queue, self.now)
        self.assertEqual((gid, battle['host'], battle['scene']), (self.b, self.a, 10004))
        view = war.guild_projection(self.db, IdCodec(), self.tw, self.a, self.now)
        self.assertEqual(view['force_battle']['match']['gid'], self.b)
        self.assertEqual(view['force_battle']['match']['force_num'], 1)
        self.assertEqual(view['force_battle']['match']['space_id'], battle['map_id'])
        self.assertEqual(war._join(self.db, self.tw, self.owner, [], self.now)[1], battle)
        self.error(war.DUPLICATE, war.force_match, self.db, self.tw, self.a, self.c, self.now)
        ident = battle['id']
        for _ in range(2):
            war._participate(self.db, ident, self.owner, self.a)
        self.assertFalse(war._force_due(self.db, self.owner))
        for i, point in enumerate((7, 3, 5, 2, 4)):
            t = opened(24, 20, 23) + 15 * i
            self.assertTrue(war.score(self.db, self.tw, ident, self.a, 'flag', f'f{i}', t, point))
            self.assertFalse(war.score(self.db, self.tw, ident, self.a, 'flag', f'f{i}x', t+14, point))
        final = self.result(ident)
        self.assertEqual((final['winner'], final['host_flags'], final['host_score']), (self.a, 5, 50))
        wire = IdCodec('base64')
        self.assertEqual(war.force_data(wire, final)['stronghold_num'][wire.wire(self.a)]['score'], 50)
        points = war.strongholds(self.db, wire, self.tw, final)
        self.assertEqual(list(points), [7, 3, 5, 2, 4])
        self.assertEqual(points[5]['owner'], wire.wire(self.a))
        self.assertEqual(points[5]['ownership'], {1: wire.wire(self.a)})
        self.assertEqual(len(war._force_due(self.db, self.owner)), 1)
        self.assertEqual(war._force_due(self.db, self.target), [])
        war._credit_war(self.db, self.owner, ident)
        self.error(war.DUPLICATE, war._credit_war, self.db, self.owner, ident)
        self.assertFalse(war._force_due(self.db, self.owner))

    def test_force_draw_expires_once(self):
        self.now = opened(24, 19, 45)
        battle = war.force_match(self.db, self.tw, self.a, self.b, self.now)
        self.assertEqual(war._expire(self.db, battle['ends'] - 1), ([], True))
        due, active = war._expire(self.db, battle['ends'])
        self.assertFalse(active)
        self.assertEqual(len(due), 1)
        self.assertIsNone(due[0]['winner'])
        self.assertEqual(war._expire(self.db, battle['ends']), ([], False))

    def test_battle_windows_and_live_guild_projection(self):
        for day in (24, 27):
            self.assertFalse(war.activity_open(self.tw, 14, opened(day, 19, 44)))
            self.assertTrue(war.activity_open(self.tw, 14, opened(day, 19, 45)))
            self.assertFalse(war.activity_open(self.tw, 14, opened(day, 20, 45)))
        self.assertFalse(war.activity_open(self.tw, 14, opened(25, 19, 50)))
        self.error(war.BAD_TIME, self.quote, now=opened(24, 8, 59))
        ident = war.post_declaration(self.db, self.quote(scene=5))
        view = war.guild_projection(self.db, IdCodec(), self.tw, self.a, self.now)
        self.assertEqual(view['declare_war']['declare_war_info'][self.b]['space_no'], 5)
        self.assertEqual(view['history_declare_war'], [[self.now, self.b]])
        self.assertEqual(view['declare_war_ts_list'], [[self.now, 5]])
        war.score(self.db, self.tw, ident, self.a, 'kill', '1', self.now)
        war.close_due(self.db, self.now + 2700)
        view = war.guild_projection(self.db, IdCodec(), self.tw, self.b, self.now + 2700)
        self.assertEqual(view['declare_war'], {})
        self.assertEqual(view['history_declare_war_result'][0][self.a]['kill_num'], 1)
        self.assertEqual(view['history_declare_war_result'][0][self.b]['kill_num'], 0)


def adventurer(level=53):
    state = {'base': {'level': level, 'school': 1}, NORMAL_BAG: {}}
    daily.initialize(state, None)
    war.restore_treasure(state)
    return state


def opened(day=23, hour=19, minute=0):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=day_play.TZ).timestamp())


class Treasure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_taipei_window_quota_and_refresh(self):
        for day in (23, 25, 27):
            start = opened(day)
            self.assertFalse(war._hunt_window(self.tw, start - 1))
            self.assertEqual(war._hunt_window(self.tw, start), start + 1800)
            self.assertFalse(war._hunt_window(self.tw, start + 1800))
        self.assertFalse(war._hunt_window(self.tw, opened(24)))
        counters = {}
        for _ in range(3):
            war._hunt_counter(self.tw, counters, True, opened(), claim=True)
        with self.assertRaises(war.Refuse):
            war._hunt_counter(self.tw, counters, True, opened())
        for _ in range(2):
            war._hunt_counter(self.tw, counters, False, opened(), claim=True)
        with self.assertRaises(war.Refuse):
            war._hunt_counter(self.tw, counters, False, opened())
        war._hunt_counter(self.tw, counters, True, opened(25), claim=True)
        self.assertEqual(counters['mine_count_day'], 1)
        self.assertEqual(counters['mine_count_leader'], 1)

    def test_vote_is_unanimous_and_cannot_be_replayed(self):
        ids = (new_id(), new_id(), new_id())
        hunt = war.Hunt(new_id(), ids[0], ids, 5, None, 100, 'x', False)
        hunt.phase, hunt.deadline, hunt.votes = 'vote', 10, dict(zip(ids, 'ann'))
        for invalid in (2, 'yes', {}, 0.5):
            with self.assertRaises(war.Refuse):
                hunt.vote(ids[1], invalid, 1)
        with self.assertRaises(war.Refuse):
            hunt.vote(new_id(), 1, 1)
        with self.assertRaises(war.Refuse):
            hunt.vote(ids[1], 1, 10)
        self.assertEqual(hunt.vote(ids[1], 1, 1), (war.VOTE_UPDATE, False))
        with self.assertRaises(war.Refuse):
            hunt.vote(ids[1], 1, 2)
        self.assertEqual(hunt.vote(ids[2], 0, 3), (war.VOTE_END, False))
        self.assertEqual(hunt.phase, 'found')

    def test_sacrifice_frisk_and_relogin(self):
        state = adventurer()
        state[war.LEDGER] = war.cave_npcs(self.tw, random.Random(6))
        self.assertIn(len(state[war.LEDGER]), range(7, 10))
        war.restore_treasure(state)
        key = next(iter(state[war.LEDGER]))
        with self.assertRaises(war.Refuse):
            war.cave_action(state, self.tw, 'rpc_treasure_cave_frisk', key)
        with self.assertRaises(war.Refuse):
            war.cave_action(state, self.tw, 'rpc_treasure_cave_sacrifice', key)
        day_play.grant(state, self.tw, {357001: 2}, bound=True)
        war.cave_action(state, self.tw, 'rpc_treasure_cave_sacrifice', key)
        self.assertEqual(state[war.LEDGER][key]['state'], 1)
        with self.assertRaises(war.Refuse):
            war.cave_action(state, self.tw, 'rpc_treasure_cave_sacrifice', key)
        war.restore_treasure(state)
        self.assertEqual(state[war.CAVE]['npcs'][key]['state'], 1)
        rolled = war.cave_action(state, self.tw, 'rpc_treasure_cave_frisk', key, rng=random.Random(1))
        self.assertTrue(rolled['stuffs'])
        self.assertEqual(state[war.CAVE]['npcs'][key]['state'], 2)
        previous = deepcopy(state)
        war.restore_treasure(state)
        with self.assertRaises(war.Refuse):
            war.cave_action(state, self.tw, 'rpc_treasure_cave_frisk', key)
        self.assertEqual(state, previous)
        self.assertEqual(sum(x['wrap_count'] for _, x in item_entries(state[NORMAL_BAG]) if x['No'] == 357001), 1)

    def test_claim_ledger_rejects_duplicate_or_concurrent_rolls(self):
        db = database()
        self.addCleanup(db.close)
        pid, peer = new_id(), new_id()
        pack = json.dumps(war._roll(self.tw, 11, random.Random(3)))
        row = (pid, 'a', opened(), pack, 1, 1)
        store.atomic(db, war._reserve, [row])
        with self.assertRaises(war.Refuse):
            store.atomic(db, war._reserve, [(peer, 'b', *row[2:]), (pid, 'b', *row[2:])])
        self.assertFalse(war._pending(db, peer))
        self.assertEqual(war._pending(db, pid), row[1:])
        store.atomic(db, war._mark, pid, 'a')
        with self.assertRaises(war.Refuse):
            store.atomic(db, war._mark, pid, 'a')
        self.assertFalse(war._pending(db, pid))


class SimProperties:
    def __init__(self, pid):
        self.state, self.entity_id = adventurer(), pid

    def snapshot(self, _view):
        return deepcopy(self.state)

    def snapshot_root(self, key, _view):
        return deepcopy(self.state[key])


class TreasureRun(unittest.IsolatedAsyncioTestCase):
    """Use real teams, TW data, collection rules and SQLite with isolated transports."""
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        db = database()
        self.addCleanup(db.close)
        self.db = db

        async def write(peer, op, fn, *, extra_commit=None):
            assert peer.lock.locked()
            prop = peer.actor.properties
            state = deepcopy(prop.state)
            result = fn(state)
            if extra_commit:
                store.atomic(db, extra_commit, prop.entity_id, state)
            prop.state = state
            return result

        async def chat(fn, *args):
            return fn(db, *args)

        codec = IdCodec('base64')
        space = new_id()
        peers = {}
        for i in range(1, 4):
            pid = new_id()
            ent = Entity('Avatar', codec.wire(pid), i)
            body = NS(spaceno=5, level=53, position=(0, 0, 0), yaw=0.)
            actor = NS(properties=SimProperties(pid), guid=i, body=body)
            session = NS(entity=ent, state='IN_GAME', char=NS(id=pid), reply=AsyncMock(), missing_maps=set())
            peers[ent.wire_id] = NS(lock=asyncio.Lock(), actor=actor, pending=False, session=session,
                                    combat=NS(dead=False, in_battle=False), space_id=space, travel=None)
        self.leader, self.second, self.third = peers.values()
        ids = list(peers)
        team = Group(new_id(), ids[0], [*ids, b'', b''], {})
        teams = NS(by_member={p: team for p in peers}, active=peers.get)
        app = NS(codec=codec, db=NS(chat=chat, delivered=AsyncMock()),
                 entity=lambda kind, raw: Entity(kind, codec.wire(raw), 22))
        self.world = NS(app=app, tw=self.tw, teams=teams, visits=NS(instances={5: space}),
                        players={p.actor.guid: p for p in peers.values()}, flush_owner=AsyncMock(), change_locked=write)
        state = self.leader.actor.properties.state
        day_play.grant(state, self.tw, {301003: 1, 301004: 1}, bound=True)
        self.key = next(k for k, x in item_entries(state[NORMAL_BAG]) if x['No'] == 301003)

    async def start(self):
        world = self.world
        now = opened()
        hunt = war.create_hunt(world, self.leader, self.key, now, random.Random(123))
        self.assertIsNone(war.visible_treasure(world, self.leader))
        for p in world.players.values():
            p.actor.body.position = hunt.point.body.position
        await war.hunt_request(world, self.leader, 'treasure_location_check', [self.key.encode()], now)
        self.assertIs(war.visible_treasure(world, self.second), hunt.point)
        await war.hunt_request(world, self.leader, 'treasure_mining_prepare_check', [hunt.ident], now)
        self.assertEqual(hunt.phase, 'vote')
        await war.hunt_request(world, self.second, 'treasure_vote_vote', [True], now + 1)
        await war.hunt_request(world, self.third, 'treasure_vote_vote', [1], now + 2)
        self.assertEqual(hunt.phase, 'approved')
        await war.hunt_request(world, self.leader, 'treasure_mining_continue', [], now + 2)
        self.assertEqual(hunt.phase, 'approved')
        await war.hunt_request(world, self.leader, 'treasure_mining_start', [hunt.ident], hunt.deadline)
        self.assertEqual(hunt.phase, 'dig')
        return hunt

    async def test_paid_dig_and_recovery_after_full_bag(self):
        hunt = await self.start()
        full = self.third.actor.properties.state
        # A bag with no room must leave the fixed roll pending.
        day_play.grant(full, self.tw, {301003: 1}, bound=True)
        full[NORMAL_BAG]['capacity'] = 1
        with self.assertRaises(war.Refuse):
            await war._finish_hunt(self.world, hunt, hunt.deadline - 1)
        await war._finish_hunt(self.world, hunt, hunt.deadline)
        self.assertEqual(hunt.phase, 'done')
        self.assertIsNone(war.visible_treasure(self.world, self.leader))
        for peer in (self.leader, self.second):
            state = peer.actor.properties.state
            self.assertEqual(state[war.HUNT]['mine_count_day'], 1)
            self.assertEqual(day_play.liveness(state), 10)
        self.assertNotIn(301004, [s['No'] for _, s in item_entries(self.leader.actor.properties.state[NORMAL_BAG])])
        pid = self.third.session.char.id
        pending = war._pending(self.db, pid)
        self.assertTrue(pending)
        self.assertEqual(full[war.HUNT]['mine_count_day'], 0)
        full[NORMAL_BAG].pop('capacity')
        async with self.third.lock:
            self.assertTrue(await war.recover_locked(self.world, self.third))
            self.assertFalse(await war.recover_locked(self.world, self.third))
        self.assertFalse(war._pending(self.db, pid))
        final = self.third.actor.properties.state
        self.assertEqual(final[war.HUNT]['mine_count_day'], 1)
        self.assertEqual(final['base']['silver'], json.loads(pending[2])['silver'])
        self.assertEqual(day_play.liveness(final), 10)

    async def test_low_level_far_member_and_move_cancel_do_not_charge(self):
        self.third.actor.body.level = 52
        with self.assertRaises(war.Refuse):
            war.create_hunt(self.world, self.leader, self.key, opened())
        self.third.actor.body.level = 53
        hunt = await self.start()
        self.third.actor.body.position = (99999., 0., 0.)
        with self.assertRaises(war.Refuse) as exc:
            await war._finish_hunt(self.world, hunt, hunt.deadline)
        self.assertEqual(exc.exception.code, war.MEMBER_FAR)
        self.third.actor.body.position = hunt.point.body.position
        self.leader.actor.body.position = (hunt.started[0] + 0.1, *hunt.started[1:])
        with self.assertRaises(war.Refuse):
            await war._finish_hunt(self.world, hunt, hunt.deadline)
        self.assertTrue(await war.abandon_collection(self.world, self.leader))
        self.assertIn(301004, [s['No'] for _, s in item_entries(self.leader.actor.properties.state[NORMAL_BAG])])
        self.assertFalse(war._pending(self.db, self.third.session.char.id))


# PvP: the external clock and scene transport are isolated; registry, TW
# catalog, wire encoder, combat formulas, groups and SQLite are real.
from dataclasses import replace
from unittest.mock import Mock, patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog, load_rpc_names
from hjyy.entities.avatar_members import imp_p11_pvp_guild
from hjyy.entities.avatar_members.registry import PROJECT, Registry
from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair
from hjyy.services import battle_hits
from hjyy.services.combat import Combat
from hjyy.services.tw_export import EXPORT
from hjyy.services.visibility import Actor
from hjyy.sync import lunjian as lj_sync, p11_pvp_guild as pvp_sync, tw_permissions
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View


def composed_schema():
    # Use the live composition, including P12's additions to the P11 rooms.
    return replace(CATALOG, children={k: CATALOG.children[k] for k in (*pvp_sync.ROOTS, 'arena')})


class RoomProperties(SimProperties):
    def has_root(self, key):
        return key in self.state


class LocalPvP(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.names = load_rpc_names(PROJECT / 'data/rpc_names.json')
        cls.catalog = RpcCatalog.load(EXPORT, compat=PROJECT / 'data/rpc_names.json')
        cls.registry = Registry(catalog=cls.catalog).current
        cls.schema = composed_schema()

    def setUp(self):
        self.db = database()
        self.addCleanup(self.db.close)
        self.db.executescript(pvp.SCHEMA)
        self.now = opened(22, 21)
        self.enterContext(patch.object(pvp, 'time', NS(time=lambda: self.now, monotonic=lambda: self.now)))
        self.enterContext(patch.object(pvp.Hub, 'ensure_loop', autospec=True))
        self.enterContext(patch('hjyy.services.formula.random.random', return_value=.5))
        self.errors = []
        self.sequence = 1
        codec = IdCodec('base64')

        async def chat(fn, *args):
            return fn(self.db, *args)

        def entity(kind, raw):
            self.sequence += 1
            return Entity(kind, codec.wire(raw), self.sequence)

        async def write(peer, op, fn, *, extra_commit=None):
            self.assertTrue(peer.lock.locked())
            prop = peer.actor.properties
            state = deepcopy(prop.state)
            result = fn(state)
            self.schema.validate({key: state[key] for key in self.schema.children})
            if extra_commit:
                store.atomic(self.db, extra_commit, prop.entity_id, state)
            prop.state = state
            return result

        async def flush(peer):
            self.assertTrue(peer.lock.locked())

        async def move(peer, scene, xyz, yaw, reason, *, space_id=None):
            self.assertTrue(peer.lock.locked())
            peer.actor.body.spaceno = scene
            peer.actor.body.position = tuple(xyz)
            peer.actor.body.yaw = float(yaw)
            peer.view.epoch += 1
            peer.view.members.clear()
            peer.space_id = codec.parse(space_id) if space_id else main

        main = new_id()
        app = NS(codec=codec, entity=entity, db=NS(chat=chat, delivered=AsyncMock()),
                 config=NS(runtime_mode='debug', ignore_pvp_schedule=False),
                 gaps=NS(error=lambda exc, *args: self.errors.append(exc)))
        visits = NS(instances={5: main}, return_point=lambda peer, origin: origin, story_transfer=move)
        peers = {}
        self.world = app.world = NS(app=app, tw=self.tw, players={}, change_locked=write,
                                    visits=visits, flush_owner=flush,
                                    teams=NS(connections=peers, active=peers.get, by_member={}))
        self.a, self.b = self.player(1), self.player(2)

    def player(self, school, *, previous=None, level=80):
        world = self.world
        pid = previous.session.char.id if previous else new_id()
        entity = world.app.entity('Avatar', pid)
        props = RoomProperties(pid)
        state = props.state
        if previous:
            state = props.state = deepcopy(previous.actor.properties.state)
            level = state['base']['level']
        else:
            state['base'].update(level=level, school=school, nickname='侠客' + str(entity.guid),
                                 body_type=1, server_hostnum=1, gold=100000)
            state['attr'] = fair.normalized(self.tw, state['base'], level)
            state['attr']['XIUWEI'] = 12345
        lj_sync.initialize(state, self.tw)
        pvp_sync.restore(state)
        body = NS(spaceno=5, level=level, school=school, position=(1., 2., 3.), yaw=.3)
        actor = Actor(entity, props, body)
        session = NS(app=world.app, state='IN_GAME', entity=entity, char=NS(id=pid),
                     is_simulator=False, conn=NS(abort=Mock()), sent=[])

        async def reply(name, *args):
            self.assertIn('S2C', self.catalog.get(name).directions)
            self.assertEqual(self.names[self.catalog.get(name).index], name)
            entity.rpc(name, *args)
            session.sent.append((name, *args))

        session.reply = reply
        p = NS(actor=actor, session=session, view=NS(epoch=1, members={}), lock=asyncio.Lock(),
               pending=False, space_id=world.visits.instances[5], combat=Combat())
        world.players[actor.guid] = world.teams.connections[entity.wire_id] = p
        return p

    def props(self, player):
        return player.actor.properties.state

    def group(self, peers):
        ids = [p.session.entity.wire_id for p in peers]
        group = Group(new_id(), ids[0], ids + [b''] * (5 - len(ids)), {})
        self.world.teams.by_member.update(dict.fromkeys(ids, group))
        return group

    def disconnect(self, player):
        pvp.on_player_offline(self.world, player)
        player.session.state = 'CLOSED'
        self.world.players.pop(player.actor.guid)
        self.world.teams.connections.pop(player.session.entity.wire_id, None)

    async def rpc(self, peer, name, *args):
        index = self.catalog.get(name).index
        actual = self.registry.by_index[index]
        self.assertEqual(actual, name)
        method = self.registry.by_name[actual]
        method.match_keywords(len(args), {})
        await method.handler(peer.session, actual, args)
        return peer.session.sent[-1] if peer.session.sent else None

    async def tick(self, delta=0):
        self.now += delta
        await pvp.tick(self.world, self.now)
        if self.errors:
            raise self.errors.pop(0)

    def queue_call(self, key):
        if key in fair.MODES:
            return 'fair_lunjian_match', key.encode()
        if key == pvp.CHIJI:
            return 'match_match', 10
        return key + '_match',

    async def start(self, key, *, begin=True):
        self.now = opened({pvp.OLD: 23, pvp.MOBA: 25}.get(key, 22), 21)
        for p in (self.a, self.b):
            await self.rpc(p, *self.queue_call(key))
            self.assertTrue(pvp.busy(self.world, p), p.session.sent[-1])
        await self.tick()
        if key not in fair.MODES:
            self.assertFalse(pvp.battle_for(self.world, self.a))
            await self.tick(30)
        room = pvp.battle_for(self.world, self.a)
        self.assertIsNotNone(room)
        self.assertEqual(room.phase, pvp.PREPARE)
        if begin:
            await self.tick(room.starts - self.now)
            self.assertEqual(room.phase, pvp.FIGHT)
        return room

    def member(self, peer):
        return pvp.battle_for(self.world, peer).members[peer.session.char.id]

    def see(self, peer, actor):
        peer.view.members[actor.guid] = NS(actor=actor)
        peer.actor.body.position = actor.body.position

    def strike(self, peer, victim):
        self.see(peer, victim)
        cast = NS(row=self.tw.get('skill', '101_1'), growth=self.tw.get('skill_dmg', '101_1'), yaw=.1)
        point = battle_hits._point(self.tw, cast, 10101)
        return pvp.resolve_hit(self.world, peer, [victim], cast, point, self.now)

    async def test_registry_catalog_permissions_and_private_bag(self):
        module = self.registry.modules['imp_p11_pvp_guild']
        self.assertEqual(set(module), set(imp_p11_pvp_guild.ROUTES))
        self.assertEqual(set(module), pvp.REQUESTS.keys() | war.WAR_METHODS.keys()
                         | war.HUNT_METHODS.keys() | {war.VAULT_DISPATCH, war.VAULT_RECEIVE})
        for name, method in module.items():
            self.assertEqual(self.names[self.catalog.get(name).index], name)
            self.assertTrue(method.signatures.issubset(self.catalog.get(name).sampled_arities))
        with patch.dict(tw_permissions._GROUPS, pvp_sync.PERMISSIONS_GROUPS):
            tw_permissions._members.cache_clear()
            try:
                tw_permissions.verify_permissions(self.schema)
            finally:
                tw_permissions._members.cache_clear()
        values = {key: self.props(self.a)[key] for key in self.schema.children}
        self.schema.validate(values)
        self.assertEqual(self.schema.project(values, View.OBSERVER), {})
        own, store_view = (self.schema.project(values, v) for v in (View.OWNER, View.STORE))
        self.assertNotIn('p11_pvp', own)
        self.assertIn('p11_hunt', store_view)
        self.assertNotIn('battle_team', store_view)
        self.assertNotIn('chiji_stuffs_data', store_view['chiji'])

    async def test_cross_rank_and_school_query_through_real_registry(self):
        await self.rpc(self.a, 'rpc_check_cross_pvp_rank', b'lunjian')
        self.assertEqual(self.a.session.sent[-2:], [
            ('rpc_check_cross_pvp_rank_back', b'lunjian', False),
            ('rpc_show_client_tip', {'text_id': fair.CLOSED, 'hint_time': 5.0})])
        a = await self.rpc(self.a, 'school_pvp_get_select_schools')
        b = await self.rpc(self.b, 'school_pvp_get_select_schools')
        self.assertEqual(a, b)
        self.assertEqual(a[0], 'school_pvp_do_event')
        self.assertEqual((a[1]['event'], a[1]['errcode']), (6, 0))
        chosen = a[1]['data']['select_schools']
        self.assertEqual(len(set(chosen) & set(self.tw.rows['school_show'])), 2)
        self.assertEqual(chosen, self.props(self.b)['school_pvp']['select_schools'])
        self.now += 86400
        self.assertNotEqual(a, await self.rpc(self.a, 'school_pvp_get_select_schools'))
        low = self.player(3, level=20)
        self.assertEqual((await self.rpc(low, 'school_pvp_get_select_schools'))[1]['errcode'], fair.LOW)

    async def test_single_gates_schedule_duplicate_cancel_and_stale_queue(self):
        low = self.player(1, level=73)
        for p, key, code in ((low, b'1v1', fair.LOW), (self.a, b'unknown', fair.INVALID),
                             (self.a, b'3v3', fair.NO_TEAM)):
            reply = await self.rpc(p, 'fair_lunjian_match', key)
            self.assertEqual(reply[1]['errcode'], code)
        self.now = opened(23, 21)
        reply = await self.rpc(self.a, 'fair_lunjian_match', b'1v1')
        self.assertEqual(reply[1]['errcode'], fair.CLOSED)
        self.now = opened(22, 21)
        await self.rpc(self.a, 'fair_lunjian_match', b'1v1')
        self.assertEqual(self.props(self.a)[fair.ROOT]['is_in_map'], 1)
        duplicate = await self.rpc(self.a, 'fair_lunjian_match', b'1v1')
        self.assertEqual(duplicate[1]['errcode'], fair.BUSY)
        await self.rpc(self.a, 'fair_lunjian_remove_match', b'1v1')
        self.assertFalse(pvp.busy(self.world, self.a))
        await self.rpc(self.a, 'fair_lunjian_match', b'1v1')
        self.a.view.epoch += 1
        await self.tick()
        self.assertFalse(pvp.busy(self.world, self.a))
        self.assertEqual(self.props(self.a)[fair.ROOT]['is_in_map'], 0)
        self.assertEqual(day_play.liveness(self.props(self.a)), 0)

    async def test_fair_duel_collection_side_validation_verdict_and_relogin(self):
        self.props(self.a)['attr']['P_ATK_MAX'] = 10**7
        room = await self.start(fair.SINGLE, begin=False)
        a, b = self.member(self.a), self.member(self.b)
        self.assertEqual(room.scene, 1005)
        self.assertTrue(self.props(self.a)[fair.ROOT]['is_in_fair_lunjian'])
        self.assertNotEqual(a.attrs['P_ATK_MAX'], self.props(self.a)['attr']['P_ATK_MAX'])
        self.assertFalse(pvp.valid_party(self.a, self.b.actor, self.tw.get('skill', '101_1')))
        no, index = next(iter(a.available.items()))
        target = self.tw.get('fair_lunjian_teji', 1)['pos_a'][index]
        self.a.actor.body.position = (0., 0., 0.)
        far = await self.rpc(self.a, 'fair_lunjian_collect_teji', no, target)
        self.assertEqual(far[1]['errcode'], fair.FAR)
        self.a.actor.body.position = target
        await self.rpc(self.a, 'fair_lunjian_collect_teji', no, list(target))
        self.assertEqual(a.selected, {no})
        self.assertNotIn(no, self.props(self.a)[fair.ROOT]['teji'])
        duplicate = await self.rpc(self.a, 'fair_lunjian_collect_teji', no, target)
        self.assertEqual(duplicate[1]['errcode'], fair.DUPLICATE)
        await self.tick(60)
        self.assertIsNone(self.strike(self.a, self.b.actor))
        self.assertLess(b.hp, b.maximum)
        self.assertEqual(self.props(self.b)['attr']['HP'], b.maximum)
        b.hp = 1
        self.assertIsNone(self.strike(self.a, self.b.actor))
        self.assertEqual((room.phase, room.winner), (pvp.ENDED, 1))
        self.assertIsNotNone(self.strike(self.a, self.b.actor))
        await self.tick()
        self.assertEqual(room.phase, pvp.DONE)
        self.assertEqual(day_play.liveness(self.props(self.a)), 1)
        self.assertEqual(self.props(self.a)['arena']['fair_lunjian_week_arena_score'], 7)
        self.assertEqual(self.props(self.b)['arena']['fair_lunjian_week_arena_score'], 1)
        self.assertGreater(self.props(self.a)[fair.ROOT]['score'], 1000)
        self.assertEqual(self.props(self.a)[fair.ROOT]['day_finish_num_1'], 1)
        await self.tick(3)
        self.assertEqual(self.a.actor.body.spaceno, 5)
        self.assertFalse(self.props(self.a)[fair.ROOT]['is_in_fair_lunjian'])
        self.disconnect(self.a)
        peer = self.player(1, previous=self.a)
        async with peer.lock:
            await pvp.recover_locked(self.world, peer)
        self.assertEqual(self.props(peer)[fair.ROOT]['day_finish_num_1'], 1)
        self.assertEqual(self.props(peer)['arena']['fair_lunjian_week_arena_score'], 7)
        self.assertEqual(self.db.execute('SELECT count(*) FROM p11_results').fetchone()[0], 2)


    async def squad(self, leader, second, third):
        created = await self.rpc(leader, 'battle_team_create', {
            b'name': ('剑阁' + str(leader.actor.guid)).encode(), b'type': b'3v3'})
        self.assertEqual(created[:3], ('battle_team_event', 6, 1))
        self.assertEqual(self.props(leader)['base']['gold'], 50000)
        for other in (second, third):
            sent = await self.rpc(leader, 'battle_team_invite', other.session.entity.wire_id)
            self.assertEqual(sent[:3], ('battle_team_event', 1001, 1))
            invite = other.session.sent[-1]
            self.assertEqual(invite[1], 5001)
            reply = await self.rpc(other, 'battle_team_deal_invite', invite[3]['invite']['pid'], b'0')
            self.assertEqual(reply[:3], ('battle_team_event', 1003, 1))
        self.assertEqual(len(self.props(leader)['battle_team']['battle_team_3v3']['members']), 3)
        return self.group((leader, second, third))

    async def test_roster_checks_six_real_players_and_ally_exclusion(self):
        peers_a = (self.a, self.player(2), self.player(3))
        peers_b = (self.b, self.player(3), self.player(4))
        await self.squad(*peers_a)
        await self.squad(*peers_b)
        bad = await self.rpc(peers_a[1], 'fair_lunjian_match', b'3v3')
        self.assertEqual(bad[1]['errcode'], fair.NOT_LEADER)
        self.props(peers_a[1])['base']['school'] = 1
        bad = await self.rpc(self.a, 'fair_lunjian_match', b'3v3')
        self.assertEqual(bad[1]['errcode'], fair.SAME_SCHOOL)
        self.props(peers_a[1])['base']['school'] = 2
        room = await self.start(fair.TEAM)
        self.assertEqual((len(room.side(1)), len(room.side(2))), (3, 3))
        self.assertFalse(pvp.valid_party(self.a, peers_a[1].actor, self.tw.get('skill', '101_1')))
        self.assertTrue(pvp.valid_party(self.a, self.b.actor, self.tw.get('skill', '101_1')))
        for peer in peers_b:
            self.member(peer).hp = 1
            self.assertIsNone(self.strike(self.a, peer.actor))
        await self.tick()
        self.assertEqual(room.phase, pvp.DONE)
        for p in (*peers_a, *peers_b):
            self.assertEqual(day_play.liveness(self.props(p)), 2)
            self.assertEqual(self.props(p)[fair.ROOT]['day_finish_num'], 1)
        self.assertEqual(self.props(self.a)['arena']['fair_lunjian_week_arena_score'], 15)

    async def test_duplicate_roster_name_expired_invite_and_kick(self):
        command = {'name': '天下', 'type': '3v3'}
        await self.rpc(self.a, 'battle_team_create', command)
        duplicate = await self.rpc(self.b, 'battle_team_create', command)
        self.assertEqual(duplicate[2], 108647)
        self.assertEqual(self.props(self.b)['base']['gold'], 100000)
        await self.rpc(self.a, 'battle_team_invite', self.b.session.entity.wire_id)
        self.now += 21
        denied = await self.rpc(self.b, 'battle_team_deal_invite', self.a.session.entity.wire_id, b'0')
        self.assertNotEqual(denied[2], 1)
        self.assertIsNone(fair.team(self.db, self.b.session.char.id))
        await self.rpc(self.a, 'battle_team_invite', self.b.session.entity.wire_id)
        await self.rpc(self.b, 'battle_team_deal_invite', self.a.session.entity.wire_id, b'0')
        denied = await self.rpc(self.b, 'battle_team_kick', self.a.session.entity.wire_id)
        self.assertNotEqual(denied[2], 1)
        await self.rpc(self.a, 'battle_team_kick', self.b.session.entity.wire_id)
        self.assertIsNone(fair.team(self.db, self.b.session.char.id))
        self.assertFalse(self.props(self.b)['battle_team']['battle_team_3v3']['team_id'])

    async def test_five_matches_only_claim_once_and_real_day_week_boundaries(self):
        self.props(self.a)['arena'].update(arena_score_refresh_time=fair.lunjian.next_week(self.now),
                                          fair_lunjian_week_arena_score=696)
        too_few = await self.rpc(self.a, 'fair_lunjian_reward', b'1v1')
        self.assertEqual(too_few[1]['errcode'], fair.TOO_FEW)
        for _ in range(5):
            await self.start(fair.SINGLE)
            self.member(self.b).hp = 1
            self.assertIsNone(self.strike(self.a, self.b.actor))
            await self.tick()
            await self.tick(3)
        self.assertEqual(day_play.liveness(self.props(self.a)), 5)
        self.assertEqual(self.props(self.a)['arena']['fair_lunjian_week_arena_score'], 700)
        self.assertEqual(self.props(self.a)['arena']['arena_score'], 4)
        bonus = deepcopy(self.props(self.a)['p11_pvp']['bonus_1v1'])
        self.assertEqual(bonus['gold'], 60000)
        day_play.grant(self.props(self.a), self.tw, {301003: 1}, bound=True)
        self.props(self.a)[NORMAL_BAG]['capacity'] = 1
        full = await self.rpc(self.a, 'fair_lunjian_reward', b'1v1')
        self.assertEqual(full[1]['errcode'], fair.FULL)
        self.assertEqual(self.props(self.a)['p11_pvp']['bonus_1v1'], bonus)
        self.assertEqual(self.props(self.a)[fair.ROOT]['has_reward_1'], 0)
        self.props(self.a)[NORMAL_BAG].pop('capacity')
        first = await self.rpc(self.a, 'fair_lunjian_reward', b'1v1')
        self.assertEqual(first[1]['errcode'], 0)
        self.assertEqual(first[1]['data']['reward_no'], 46045)
        self.assertEqual(self.props(self.a)['base']['gold'], 160000)
        again = await self.rpc(self.a, 'fair_lunjian_reward', b'1v1')
        self.assertEqual(again[1]['errcode'], fair.TAKEN)
        self.assertEqual(self.props(self.a)['base']['gold'], 160000)
        self.now += 86400
        async with self.a.lock:
            await pvp.recover_locked(self.world, self.a)
        self.assertEqual(self.props(self.a)[fair.ROOT]['day_finish_num_1'], 0)
        self.assertEqual(self.props(self.a)[fair.ROOT]['has_reward_1'], 0)
        self.assertEqual(self.props(self.a)['arena']['fair_lunjian_week_arena_score'], 700)
        self.now = fair.lunjian.next_week(self.now)
        async with self.a.lock:
            await pvp.recover_locked(self.world, self.a)
        self.assertEqual(self.props(self.a)['arena']['fair_lunjian_week_arena_score'], 0)

    async def test_field_fire_windup_move_cancel_buff_boss_and_respawn(self):
        room = await self.start(pvp.OLD)
        a = self.member(self.a)
        self.assertEqual(room.scene, 4007)
        point = room.points[1]
        self.see(self.a, point)
        await self.rpc(self.a, 'battlefield_collect_start', point.entity.wire_id)
        await self.tick(9)
        self.assertEqual(a.carried, 0)
        self.a.actor.body.position = self.b.actor.body.position
        await self.tick(1)
        self.assertFalse(a.channel)
        self.assertFalse(a.carried)
        self.see(self.a, point)
        await self.rpc(self.a, 'battlefield_collect_start', point.entity.wire_id)
        await self.tick(10)
        self.assertEqual(a.carried, 1)
        self.assertNotIn(1, room.points)
        self.see(self.a, room.points[8])
        await self.rpc(self.a, 'battlefield_fire_fire', room.points[8].entity.wire_id)
        await self.tick(3)
        self.assertEqual(room.score, {1: 30, 2: 0})
        self.assertEqual(self.props(self.a)[pvp.OLD]['fire_scores'][a.wire], 30)
        self.assertFalse(a.carried)
        idx = 13
        pos = self.tw.get('spaces.s4007.navipoint', idx)['position']
        no = room.buffs[idx]
        await self.rpc(self.a, 'battlefield_collect_buff', idx, pos)
        self.assertIn(idx, room.buffs)
        self.a.actor.body.position = pos
        await self.rpc(self.a, 'battlefield_collect_buff', idx, pos)
        self.assertIn(no, a.effects)
        self.assertNotIn(idx, room.buffs)
        await self.tick(30)
        self.assertIn(idx, room.buffs)
        await self.tick(180)
        self.assertIn(1, room.points)
        self.assertEqual(len(room.bosses), 5)
        real = next(actor for actor in room.bosses.values() if actor.template == 28020)
        self.assertIsNone(self.strike(self.a, real))
        self.assertFalse(room.bosses)
        self.assertIn(9110, a.effects)
        self.member(self.b).hp = 1
        self.assertIsNone(self.strike(self.a, self.b.actor))
        self.assertEqual(room.score[1], 31)
        xyz = self.tw.get('spaces.s4007.navipoint', 2)['position']
        await self.rpc(self.b, 'revive_in_battlefield', xyz)
        self.assertEqual(self.member(self.b).hp, 0)
        await self.tick(5)
        await self.rpc(self.b, 'revive_in_battlefield', (1., 2., 3.))
        self.assertEqual(self.member(self.b).hp, 0)
        await self.rpc(self.b, 'revive_in_battlefield', xyz)
        self.assertEqual(self.member(self.b).hp, self.member(self.b).maximum)
        self.assertEqual(tuple(self.b.actor.body.position), xyz)
        await self.tick(room.deadline - self.now)
        self.assertEqual(room.phase, pvp.DONE)
        self.assertEqual(self.props(self.a)[pvp.OLD]['score'], 2000)
        self.assertEqual(self.props(self.b)[pvp.OLD]['score'], 1000)
        self.assertEqual(day_play.liveness(self.props(self.a)), 6)
        self.assertEqual(self.props(self.a)[pvp.OLD]['season_score'], 1032)

    async def test_new_battlefield_uses_second_beacon_and_shared_submit(self):
        room = await self.start(pvp.NEW)
        self.assertEqual(room.scene, 4001)
        self.assertEqual(set(room.fires), {1, 14})
        point = room.points[14]
        self.see(self.a, point)
        await self.rpc(self.a, 'battlefield_new_collect_start', point.entity.wire_id)
        await self.tick(10)
        self.assertEqual(self.member(self.a).carried, 14)
        self.see(self.a, room.points[8])
        await self.rpc(self.a, 'battlefield_fire_fire', room.points[8].entity.wire_id)
        await self.tick(3)
        self.assertEqual(room.score[1], 18)
        await self.tick(room.deadline - self.now)
        self.assertEqual(self.props(self.a)[pvp.OLD]['score'], 2000)
        self.assertEqual(day_play.liveness(self.props(self.a)), 6)
        self.assertEqual(self.props(self.a)[pvp.NEW]['attend_num'], 1)

    async def test_zhulu_real_entrance_timer_revive_cap_and_score(self):
        room = await self.start(pvp.MOBA)
        self.assertEqual(room.scene, 24001)
        self.assertEqual(room.deadline - room.starts, self.tw.get('wanfa_events', '272_111')['e10_jishishijian'])
        self.member(self.b).hp = 1
        self.assertIsNone(self.strike(self.a, self.b.actor))
        await self.tick(4)
        await self.rpc(self.b, 'revive_in_battlefield_moba')
        self.assertEqual(self.member(self.b).hp, self.member(self.b).maximum)
        self.assertEqual(tuple(self.b.actor.body.position), pvp.ZHULU_ENTRY[2])
        await self.tick(room.deadline - self.now)
        self.assertEqual(room.winner, 1)
        self.assertEqual(self.props(self.a)[pvp.MOBA]['total_kill_num'], 1)
        self.assertEqual(day_play.liveness(self.props(self.a)), 10)
        denial = await self.rpc(self.a, 'battlefield_moba_get_weekly_combine_reward')
        self.assertEqual(denial[1]['errcode'], 129298)


    async def test_sword_tomb_box_contention_medication_shrink_and_full_bag(self):
        full = self.props(self.a)
        day_play.grant(full, self.tw, {301003: 1}, bound=True)
        full[NORMAL_BAG]['capacity'] = 1
        room = await self.start(pvp.CHIJI)
        self.assertEqual(room.scene, 4006)
        a, b = self.member(self.a), self.member(self.b)
        self.assertEqual((a.camp, b.camp), (11, 12))
        self.assertTrue(a.flying)
        forged = await self.rpc(self.a, 'chiji_leave_feiting', [1., 2., 3.])
        self.assertEqual(forged[1]['errcode'], fair.FAR)
        for p in (self.a, self.b):
            await self.rpc(p, 'chiji_leave_feiting', [126., 75., 380.])
        self.assertFalse(a.flying)
        for no, xyz, _ in list(room.loot.values()):
            if no == 25022:
                pvp._reveal_areas(self.world, room, xyz)
                break
        box = next(obj for obj in room.boxes.values() if obj.template == 25022)
        cid = box.entity.wire_id
        self.assertEqual(box.properties.snapshot_root('No', View.OBSERVER), '25022_1')
        far = await self.rpc(self.a, 'rpc_pick_up_chiji_stuff', cid, 3106021)
        self.assertEqual(far[2], fair.FAR)
        self.see(self.a, box)
        self.see(self.b, box)
        await self.rpc(self.a, 'rpc_pick_up_chiji_stuff', cid, 3106021)
        self.assertGreaterEqual(a.bag[3106021], 2)
        duplicate = await self.rpc(self.b, 'rpc_pick_up_chiji_stuff', cid, 3106021)
        self.assertNotEqual(duplicate[2], 0)
        self.assertEqual(b.bag, {})
        a.hp = 1
        await self.rpc(self.a, 'rpc_use_chiji_stuff', 3106021)
        self.assertEqual(a.hp, 4001)
        denied = await self.rpc(self.a, 'rpc_use_chiji_stuff', 3106021)
        self.assertEqual(denied[2], fair.BUSY)
        before = a.bag[3106021]
        await self.rpc(self.a, 'rpc_abandon_chiji_stuff', 3106021)
        self.assertEqual(a.bag.get(3106021, 0), before-1)
        dropped = next(obj for obj in room.boxes.values() if obj.template == 25004)
        self.see(self.b, dropped)
        picked = await self.rpc(self.b, 'rpc_pick_up_all_chiji_stuff', dropped.entity.wire_id)
        self.assertEqual(picked[2], 0)
        self.assertEqual(b.bag[3106021], 1)
        self.a.actor.body.position = self.tw.get('spaces.s4006.interactAreaStuff', 82)['center_coordinate']
        self.b.actor.body.position = (1900., -210., 1500.)
        cfg = self.tw.get(pvp.GROUND, 1)
        self.assertEqual(pvp.circle(cfg, 375), (0, 1250.))
        await self.tick(300)
        self.assertEqual(b.hp, b.maximum)
        await self.tick(260)
        self.assertEqual(room.phase, pvp.DONE)
        self.assertEqual((room.winner, b.rank), (11, 2))
        self.assertEqual(day_play.liveness(self.props(self.a)), 6)
        self.assertEqual(self.props(self.a)[pvp.OLD]['score'], 1000)
        pid = self.a.session.char.id
        outstanding = pvp._pending(self.db, pid)
        self.assertEqual(len(outstanding), 1)
        self.assertEqual(json.loads(outstanding[0][3])['stuffs'], [[503705, 1]])
        self.assertEqual(outstanding[0][2], 1)
        await self.tick(60)
        self.assertFalse(a.bag)
        self.assertFalse(self.props(self.a)[pvp.CHIJI]['chiji_stuffs_data'])
        self.props(self.a)[NORMAL_BAG].pop('capacity')
        async with self.a.lock:
            await pvp.recover_locked(self.world, self.a)
            await pvp.recover_locked(self.world, self.a)
        self.assertFalse(pvp._pending(self.db, pid))
        self.assertEqual(self.props(self.a)[pvp.OLD]['score'], 1000)
        self.assertEqual(day_play.liveness(self.props(self.a)), 6)
        self.assertEqual(sorted(item['No'] for _, item in item_entries(self.props(self.a)[NORMAL_BAG])),
                         [301003, 503705])

    async def test_sword_tomb_match_id_schedule_level_and_death(self):
        invalid = await self.rpc(self.a, 'match_match', 9999)
        self.assertEqual(invalid[0:2], ('match_rpc_event', fair.CLOSED))
        self.assertFalse(pvp.busy(self.world, self.a))
        self.now = opened(22, 5)
        closed = await self.rpc(self.a, 'match_match', 10)
        self.assertEqual(closed[1], fair.CLOSED)
        self.now = opened(22, 6)
        low = self.player(3, level=41)
        self.assertEqual((await self.rpc(low, 'match_match', 10))[1], fair.LOW)
        await self.rpc(self.a, 'match_match', 10)
        self.assertIn(10, self.props(self.a)['match']['match_dict'])
        await self.rpc(self.a, 'match_remove_match', 10)
        self.assertFalse(self.props(self.a)['match']['match_dict'])
        room = await self.start(pvp.CHIJI)
        await self.tick(100)
        self.member(self.b).hp = 1
        self.assertIsNone(self.strike(self.a, self.b.actor))
        await self.tick()
        self.assertEqual(room.phase, pvp.DONE)
        self.assertEqual(room.winner, 11)
        self.assertEqual(self.a.session.sent[-1][1]['event'], 5)
        self.assertEqual(self.b.session.sent[-1][1]['event'], 6)
        self.assertEqual(self.props(self.b)[pvp.CHIJI]['rank'], 2)

    async def test_unplayed_timeout_and_loading_failure_cannot_pay(self):
        room = await self.start(fair.SINGLE)
        refused = await self.rpc(self.a, 'fair_lunjian_match', b'1v1')
        self.assertNotEqual(refused[1]['errcode'], 0)
        await self.tick(room.deadline - self.now)
        self.assertEqual(room.phase, pvp.VOID)
        self.assertFalse(pvp.busy(self.world, self.a))
        self.assertEqual(day_play.liveness(self.props(self.a)), 0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM p11_results').fetchone()[0], 0)
        self.now = opened(22, 21)
        await self.rpc(self.a, 'fair_lunjian_match', b'1v1')
        await self.rpc(self.b, 'fair_lunjian_match', b'1v1')
        self.disconnect(self.b)
        await self.tick()
        self.assertTrue(pvp.busy(self.world, self.a))
        self.assertFalse(pvp.busy(self.world, self.b))
        replacement = self.player(3)
        await self.rpc(replacement, 'fair_lunjian_match', b'1v1')
        await self.tick()
        self.assertEqual(pvp.battle_for(self.world, self.a).phase, pvp.PREPARE)
        self.disconnect(replacement)
        await self.tick(60)
        self.assertFalse(pvp.busy(self.world, self.a))
        self.assertFalse(self.props(self.a)[fair.ROOT]['is_in_map'])
        self.assertEqual(day_play.liveness(self.props(self.a)), 0)

    async def test_reconnect_keeps_position_hp_and_offline_verdict_once(self):
        room = await self.start(fair.SINGLE)
        self.assertIsNone(self.strike(self.a, self.b.actor))
        after = self.member(self.b).hp
        origin = tuple(self.b.actor.body.position)
        self.disconnect(self.b)
        peer = self.player(2, previous=self.b)
        async with peer.lock:
            await pvp.recover_locked(self.world, peer)
        self.assertIs(pvp.battle_for(self.world, peer), room)
        self.assertEqual(self.member(peer).hp, after)
        self.assertEqual(tuple(peer.actor.body.position), origin)
        self.assertIsNone(pvp.battle_for(self.world, self.b))
        self.member(peer).hp = 1
        self.assertIsNone(self.strike(self.a, peer.actor))
        self.disconnect(peer)
        await self.tick()
        self.assertEqual(room.phase, pvp.DONE)
        await self.tick(3)
        raw = peer.session.char.id
        self.assertTrue(pvp._pending(self.db, raw))
        saved = self.db.execute('SELECT verdict FROM p11_results WHERE pid=?', (raw,)).fetchone()[0]
        altered = dict(room.results[raw], result=1)
        with self.assertRaises(fair.Reject):
            store.atomic(self.db, pvp._reserve, room.raw.hex(), {raw: altered})
        self.assertEqual(self.db.execute('SELECT verdict FROM p11_results WHERE pid=?', (raw,)).fetchone()[0],
                         saved)
        peer = self.player(2, previous=peer)
        async with peer.lock:
            await pvp.recover_locked(self.world, peer)
            await pvp.recover_locked(self.world, peer)
        self.assertEqual(self.props(peer)[fair.ROOT]['day_finish_num_1'], 1)
        self.assertEqual(self.props(peer)['arena']['fair_lunjian_week_arena_score'], 1)
        self.assertLess(self.props(peer)[fair.ROOT]['score'], 1000)

    async def test_parallel_same_map_rooms_and_stale_epoch_are_isolated(self):
        extra = (self.player(3), self.player(4))
        for p in (self.a, self.b, *extra):
            await self.rpc(p, 'fair_lunjian_match', b'1v1')
        await self.tick()
        await self.tick()
        await self.tick(60)
        first = pvp.battle_for(self.world, self.a)
        second = pvp.battle_for(self.world, extra[0])
        self.assertNotEqual(first.raw, second.raw)
        self.assertEqual(self.a.actor.body.spaceno, extra[0].actor.body.spaceno)
        self.assertEqual(set(pvp.candidates_for(self.world, first.scene, self.a)), {self.b.actor.guid})
        self.assertIsNotNone(self.strike(self.a, extra[0].actor))
        self.b.view.epoch += 1
        self.assertEqual(pvp.candidates_for(self.world, first.scene, self.a), {})
        await self.tick()
        self.assertFalse(pvp.busy(self.world, self.a))
        self.assertIs(pvp.battle_for(self.world, extra[0]), second)

    async def test_failed_verdict_reservation_rolls_back_and_retries(self):
        room = await self.start(fair.SINGLE)
        self.member(self.b).hp = 1
        self.assertIsNone(self.strike(self.a, self.b.actor))
        original = pvp._reserve

        def interrupted(db, key, results):
            original(db, key, results)
            raise sqlite3.OperationalError('simulated power loss')

        with patch.object(pvp, '_reserve', interrupted), self.assertRaises(sqlite3.OperationalError):
            await self.tick()
        self.assertEqual(room.phase, pvp.ENDED)
        self.assertEqual(day_play.liveness(self.props(self.a)), 0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM p11_results').fetchone()[0], 0)
        await self.tick()
        self.assertEqual(room.phase, pvp.DONE)
        self.assertEqual(day_play.liveness(self.props(self.a)), 1)
        self.assertEqual(self.db.execute('SELECT sum(settled) FROM p11_results').fetchone()[0], 2)


    async def test_real_checkpoint_worker_restart_and_idempotent_settlement(self):
        """Use the project's actual SQLite transactions, not just the in-memory transport."""
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import MethodType

        from hjyy.services.runtime import World
        from hjyy.storage.database import Database
        from hjyy.storage.models import Character
        from hjyy.sync.live import LIVE_VERSION, defaults

        world = self.world
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / 'p11-local.sqlite'
        world.app.config.catalog_items = world.app.config.exported_world = False
        world.app.config.server_id = 1
        world.normal_items = world.task_items = None
        for key in ('_validate_inventory', '_commit_locked', 'change_locked'):
            setattr(world, key, MethodType(getattr(World, key), world))
        rules = {**CATALOG.children, **self.schema.children}

        async def open_db():
            db = Database(path)
            await db.open()
            await db.chat(lambda conn: conn.executescript(pvp.SCHEMA) and None)
            await db.enable_properties()
            world.app.db = db
            return db

        async def load(peer, old=False):
            db, guid = world.app.db, peer.actor.guid
            if not old:
                char = Character(peer.session.char.id, '玩家' + str(guid), 80, peer.actor.body.school,
                                 1, {}, 5, (1., 2., 3.), .3, self.now)
                peer.session.char = char
                uid = await db.login('p11_' + str(guid))
                await db.create(uid, 1, char, b'')
            char = peer.session.char
            data = defaults(char, guid, 1)
            data['base'].update(gold=100000)
            daily.initialize(data, None)
            lj_sync.initialize(data, self.tw)
            pvp_sync.restore(data)
            schema = replace(CATALOG, children={name: rules[name] for name in data})
            peer.actor.properties = await db.load_properties(char.id, guid, schema, LIVE_VERSION, data,
                                                              post_restore=pvp_sync.restore)

        db = await open_db()
        try:
            for peer in (self.a, self.b):
                await load(peer)
            room = await self.start(fair.SINGLE)
            self.member(self.b).hp = 1
            self.assertIsNone(self.strike(self.a, self.b.actor))
            # Simulate shutdown after the decisive hit, before the next tick.
            self.assertEqual(room.phase, pvp.ENDED)
            await pvp.close(world)
            self.assertEqual(len(await db.chat(pvp._pending, self.a.session.char.id)), 1)
        finally:
            await db.close()
        for _ in range(2):
            db = await open_db()
            try:
                for peer in (self.a, self.b):
                    await load(peer, old=True)
                    async with peer.lock:
                        await pvp.recover_locked(world, peer)
                    doc = peer.actor.properties.snapshot(View.OWNER)
                    self.assertEqual(doc[fair.ROOT]['day_finish_num_1'], 1)
                    self.assertFalse(doc[fair.ROOT]['is_in_fair_lunjian'])
                    self.assertEqual(doc['arena']['fair_lunjian_week_arena_score'], 7 if peer is self.a else 1)
                    self.assertEqual(day_play.liveness(doc), 1)
                    self.assertFalse(await db.chat(pvp._pending, peer.session.char.id))
            finally:
                await db.close()


    async def test_3v3_private_rank_key_cannot_follow_player_to_new_roster(self):
        peers_a = (self.a, self.player(2), self.player(3))
        peers_b = (self.b, self.player(3), self.player(4))
        await self.squad(*peers_a)
        await self.squad(*peers_b)
        room = await self.start(fair.TEAM)
        for peer in peers_b:
            self.member(peer).hp = 1
            self.assertIsNone(self.strike(self.a, peer.actor))
        await self.tick()
        await self.tick(3)
        tid = room.members[self.a.session.char.id].tid
        self.assertEqual(len(tid), 12)
        for p in peers_a:
            data = self.props(p)
            stats = data['p11_pvp'][fair.TEAM]
            self.assertGreater(stats['score'], 1000)
            self.assertEqual(stats['team_hi'].to_bytes(6, 'big') +
                             stats['team_lo'].to_bytes(6, 'big'), tid)
            owner = self.schema.project({k: data[k] for k in self.schema.children}, View.OWNER)
            self.assertNotIn('p11_pvp', owner)
            self.assertNotIn('team_hi', owner['battle_team']['battle_team_3v3']['base'])
        # Two participants move on, then the original captain disbands.
        for p in (peers_a[1], peers_a[2], self.a):
            result = await self.rpc(p, 'leave_battle_team')
            self.assertEqual(result[2], 1)
        await self.rpc(self.a, 'battle_team_create', {'name': '新战队', 'type': '3v3'})
        new = fair.team(self.db, self.a.session.char.id)[0]
        self.assertNotEqual(tid, new)
        self.assertFalse(fair.current_stats(self.props(self.a)['p11_pvp'], fair.TEAM, new))
        self.assertEqual(self.props(self.a)['battle_team']['battle_team_3v3']['base']['battle_team_score'], 1000)

    async def test_verified_passive_and_timed_teji_only_in_battle(self):
        room = await self.start(fair.SINGLE, begin=False)
        m, enemy = self.member(self.a), self.member(self.b)
        for number in (11331, 10241):
            index = m.available[number]
            self.a.actor.body.position = self.tw.get('fair_lunjian_teji', 1)['pos_a'][index]
            result = await self.rpc(self.a, 'fair_lunjian_collect_teji', number, self.a.actor.body.position)
            self.assertEqual(result[1]['errcode'], 0)
        self.assertEqual(m.effects, {})
        await self.tick(60)
        rated = pvp._attributes(self.world, room, m, self.now)
        self.assertAlmostEqual(rated['HIT_RATE_UP'], m.attrs['HIT_RATE_UP'] + .06)
        fair.proc(self.tw, room, m, enemy, False, self.now, random.Random(1))
        self.assertAlmostEqual(pvp._attributes(self.world, room, enemy, self.now)['P_DEF'],
                               enemy.attrs['P_DEF'] * .9, places=4)
        await self.tick(8)
        self.assertNotIn(10241, enemy.effects)
        self.assertEqual(self.props(self.a)['attr']['HIT_RATE_UP'], m.attrs['HIT_RATE_UP'])


    async def test_configured_levels_and_ten_schools(self):
        for school in self.tw.rows['school_show']:
            self.assertGreater(fair.normalized(self.tw, dict(school=school), 74)['HP'], 0)
        for mode, floor, day in ((pvp.OLD, 42, 23), (pvp.MOBA, 42, 25),
                                 (pvp.NEW, 42, 22), (pvp.CHIJI, 42, 22),
                                 (fair.SINGLE, 74, 22)):
            self.now = opened(day, 21)
            low = self.player(1, level=floor-1)
            await self.rpc(low, *self.queue_call(mode))
            self.assertFalse(pvp.busy(self.world, low))
            eligible = self.player(1, level=floor)
            await self.rpc(eligible, *self.queue_call(mode))
            self.assertTrue(pvp.busy(self.world, eligible))
            await pvp.cancel(self.world, eligible, mode)
        low = self.player(1, level=53)
        failed = await self.rpc(low, 'battle_team_create', {'name': '未达等级', 'type': '3v3'})
        self.assertEqual(failed[2], fair.LOW)
        squad = tuple(self.player(i, level=54) for i in (1, 2, 3))
        await self.squad(*squad)
        await self.rpc(squad[0], 'fair_lunjian_match', b'3v3')
        self.assertTrue(all(pvp.busy(self.world, member) for member in squad))

    async def test_real_hit_cue_and_interest_gate_before_damage(self):
        room = await self.start(fair.SINGLE)
        world, attacker, victim = self.world, self.a, self.b
        victim.actor.body.body_type = 1
        world.piaomiaolu = None
        world.candidates = lambda scene, simulator, viewer: pvp.candidates_for(world, scene, viewer)
        attacker.view.private_monsters = {}
        target = victim.actor.entity.wire_id
        cast = NS(row=self.tw.get('skill', '101_1'), growth=self.tw.get('skill_dmg', '101_1'),
                  yaw=.3, target=target)
        point = battle_hits._point(self.tw, cast, 10101)
        with patch.object(battle_hits, 'valid_party', pvp.valid_party):
            def resolve():
                return battle_hits._targets(world, attacker, cast, point, [[10**8, target]], target)

            self.assertEqual(resolve(), 'hit_target_not_visible')
            attacker.view.members[victim.actor.guid] = NS(actor=victim.actor)
            self.assertIsInstance(resolve(), str)  # different spawn points are out of reach
            self.see(attacker, victim.actor)
            targets = resolve()
            self.assertEqual(targets, [victim.actor])
            before = self.member(victim).hp
            self.assertIsNone(pvp.resolve_hit(world, attacker, targets, cast, point, self.now))
            self.assertTrue(0 < self.member(victim).hp < before)
            self.assertEqual(room.phase, pvp.FIGHT)

    async def test_real_scheduler_claims_queue_and_stops(self):
        await self.rpc(self.a, 'fair_lunjian_match', b'1v1')
        await self.rpc(self.b, 'fair_lunjian_match', b'1v1')
        hub = pvp.state(self.world)
        # Start the production poller explicitly so it cannot race the fixture setup.
        hub.task = asyncio.create_task(hub._loop())
        try:
            async with asyncio.timeout(3):
                while not pvp.battle_for(self.world, self.a):
                    await asyncio.sleep(.01)
            self.assertEqual(pvp.battle_for(self.world, self.a).phase, pvp.PREPARE)
        finally:
            await pvp.close(self.world)
        self.assertTrue(hub.task.done())
        self.assertFalse(pvp.busy(self.world, self.a))
        self.assertFalse(self.errors)
