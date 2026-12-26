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
        for i in range(5):
            t = self.now + 15 * i
            self.assertTrue(war.score(self.db, self.tw, ident, self.a, 'flag', f'f{i}', t))
            self.assertFalse(war.score(self.db, self.tw, ident, self.a, 'flag', f'f{i}x', t+14))
        final = self.result(ident)
        self.assertEqual((final['winner'], final['host_flags'], final['host_score']), (self.a, 5, 50))
        wire = IdCodec('base64')
        self.assertEqual(war.force_data(wire, final)['stronghold_num'][wire.wire(self.a)]['score'], 50)
        points = war.strongholds(self.db, wire, self.tw, final)
        self.assertEqual(sorted(points), [1, 2, 3, 4, 5])
        self.assertEqual(points[5]['owner'], wire.wire(self.a))
        self.assertEqual(points[5]['ownership'], {1: wire.wire(self.a)})
        self.assertEqual(len(war._force_due(self.db, self.owner)), 1)
        self.assertEqual(war._force_due(self.db, self.target), [])
        war._credit_war(self.db, self.owner, ident)
        self.error(war.DUPLICATE, war._credit_war, self.db, self.owner, ident)
        self.assertFalse(war._force_due(self.db, self.owner))

    def test_force_draw_expires_once(self):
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
