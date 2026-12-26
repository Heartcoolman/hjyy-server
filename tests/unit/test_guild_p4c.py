"""TW 63.1.1.79 guilds on disposable databases and a disposable loopback server.

server-only draft: no real client has run any of this.

``GuildHost`` borrows the real commit path (World.change_locked), the real
checkpoint database and the real Avatar RPC encoding. Only the world container,
the session and the scene flush are local, and its property schema is the live
one plus sync.guild.ROOTS and BASE_FIELDS, as main control will compose it.
Nothing in product modules is patched.

Evidence for the values asserted here:
* gameplay_opening_rule[3].level and play_index[588].open_level are 10.
* guild_base[1]: start_level 1, establish_cost 1000000, apprentice_level_max 5.
* guild_level[1] caps members; guild_op_permission caps and ranks titles.
* force_const_config[1] (HD/bin_table/index165#190) and forces_info filtered
  by guild_choose_pos == 1 (guild_force_float.py:255). Only for branch-local
  tests before the main supplement is present, use the verified field subset.
* guild_skill_cost[1] is 2000 coin, 200 contribution, 0 building score.
* play_index[588] runs 19:15 for ten minutes; guild_sit_config[588] uses map
  10001 and guild_sit_position has 300 seats, 24 of them manager seats.
"""
import asyncio
from collections import ChainMap
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest

from generated import common_pb2 as pb
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_guild, imp_guild_sit
from hjyy.entities.avatar_members.registry import Registry
from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import equipment, formula, growth, guild, guild_chat, guild_sit, guild_skills
from hjyy.services.runtime import World
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.storage import guild as store
from hjyy.storage.database import Database
from hjyy.storage.models import Character
from hjyy.sync import guild as sync
from hjyy.sync.live import CATALOG, LIVE, LIVE_VERSION, defaults
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.e2e.world_case import WorldCase
from tests.simulator.protocol import apply_area_updates, game_frame, prop, read_prop

NOW = 1_800_000_000
HOST = 1
FORCE_CONST = {
    'force_new_coefficient': ((1, 1.3), (2, 1.2), (3, 1.1), (-1, 0.7), (-2, 0.8), (-3, 0.9)),
    'force_guild_difference_value': 6, 'guild_quit_cooldown': 60}
FORCES = (4, 5, 6, 7, 13, 14, 15, 16, 17, 18, 19, 20)
COST = 1_000_000
SIT_TIME = datetime(2026, 1, 5, 19, 20, tzinfo=guild_sit.TW).timestamp()
ROUTES = {**imp_guild.ROUTES, **imp_guild_sit.ROUTES}



def compose(schema):
    base = schema.children['base']
    return replace(schema, children={
        **schema.children, **sync.ROOTS,
        'base': replace(base, children={**base.children, **sync.BASE_FIELDS})})


SCHEMA = compose(LIVE)


class Gaps:
    def __init__(self):
        self.records, self.errors = [], []

    def record(self, category, subject, reason, session=None):
        self.records.append((category, subject, reason))

    def error(self, exc, session=None):
        self.errors.append(exc)


class Session:
    def __init__(self, app, char, guid):
        self.app, self.char = app, char
        self.state, self.is_simulator = 'IN_GAME', False
        self.entity = Entity('Avatar', app.codec.wire(new_id()), guid)
        self.conn = SimpleNamespace(abort=lambda: None)
        self.sent = []   # ('properties', delivery) and (rpc name, args), in order

    async def reply(self, name, *args):
        _, payload = self.entity.rpc(name, *args)
        self.sent.append((name, read_prop(pb.AreaMessage.FromString(payload).param) or []))


class GuildHost:
    change_locked = World.change_locked
    _commit_locked = World._commit_locked
    _validate_inventory = World._validate_inventory

    def __init__(self, db, tw):
        self.app = SimpleNamespace(
            world=self, db=db, codec=IdCodec('base64'), gaps=Gaps(),
            config=SimpleNamespace(server_id=HOST, catalog_items=False, exported_world=False))
        self.tw = tw
        self.players = {}
        self.normal_items = self.task_items = None

    async def flush_owner(self, player):
        assert player.lock.locked()
        document = player.actor.properties
        delivery = document.prepare(player.owner)
        if delivery is not None:
            player.session.sent.append(('properties', delivery))
            document.sent(delivery)


class GuildCase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.real = TwData.load()
        fixtures = {}
        if 'force_const_config' not in cls.real.rows:
            fixtures['force_const_config'] = {1: FORCE_CONST}
        if 'forces_info' not in cls.real.rows:
            fixtures['forces_info'] = {i: {'guild_choose_pos': 1} for i in FORCES}
        cls.tw = TwData(ChainMap(fixtures, cls.real.rows)) if fixtures else cls.real

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name) / 'guild.db')
        await self.db.open()
        self.addAsyncCleanup(self.db.close)
        await self.db.enable_properties()
        await self.db.chat(lambda db: db.executescript(store.SCHEMA))
        self.world = GuildHost(self.db, self.tw)
        self.guids = 1000

    async def load(self, char, guid, base):
        data = defaults(char, guid, HOST)
        data['base'].update(base)

        def restore(state):
            sync.initialize(state, self.tw)

        restore(data)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data,
                                             post_restore=restore)

    def connect(self, char, document, spaceno):
        """Publish one character as online in the host world."""
        session = Session(self.world.app, char, document.guid)
        player = SimpleNamespace(
            session=session, lock=asyncio.Lock(), pending=False, pending_finish=None,
            owner=document.join(f'session-{document.guid}', 1, document.guid),
            actor=SimpleNamespace(
                guid=document.guid, properties=document,
                body=SimpleNamespace(spaceno=spaceno, level=char.level)))
        self.world.players[document.guid] = player
        return player

    async def player(self, *, level=10, gold=0, body_type=0, spaceno=10001, **base):
        self.guids += 1
        account = await self.db.login(f'guild_{self.guids}')
        char = Character(new_id(), f'俠客{self.guids}', level, 3, body_type, {}, 74,
                         (0.0, 0.0, 0.0), 0.0, NOW)
        await self.db.create(account, HOST, char, b'')
        document = await self.load(char, self.guids, dict(base, gold=gold))
        player = self.connect(char, document, spaceno)
        player.base = dict(base, gold=gold)
        return player

    def offline(self, player):
        del self.world.players[player.actor.guid]

    async def relogin(self, player):
        char = player.session.char
        document = await self.load(char, player.actor.guid, player.base)
        return self.connect(char, document, player.actor.body.spaceno)

    async def call(self, player, name, /, *args, **kwargs):
        """Dispatch as gateway/dispatcher.py does. Return this caller's new replies."""
        method = ROUTES[name]
        keys = method.match_keywords(len(args), kwargs)
        self.assertIn(len(args), method.arity)
        start = len(player.session.sent)
        await method.handler(player.session, name, [*args, *(kwargs[k] for k in keys)])
        return [item for item in player.session.sent[start:] if item[0] != 'properties']

    async def answer(self, player, name, /, *args, **kwargs):
        """(e_c, info) of the single _back reply of an e_c, back_rpc, info method."""
        replies = [a for n, a in await self.call(player, name, *args, **kwargs)
                   if n == name + '_back']
        self.assertEqual(len(replies), 1)
        code, back, info = replies[0]
        self.assertEqual(back, (name + '_back').encode())
        return code, info

    async def seat(self, player, name):
        replies = await self.call(player, name)
        self.assertEqual([n for n, _ in replies], [name + '_back'])
        return tuple(replies[0][1])

    def wire(self, player):
        return self.world.app.codec.wire(player.session.char.id)

    def base(self, player):
        return player.actor.properties.snapshot_root('base', View.STORE)

    def root(self, player, view=View.STORE):
        return player.actor.properties.snapshot_root('guild', view)

    async def query(self, sql, *args):
        return await self.db.chat(lambda db: [tuple(r) for r in db.execute(sql, args)])

    async def found(self, player, name='青雲', force_id=4):
        code, info = await self.answer(player, 'rpc_guild_create_guild', name=name,
                                       intro='同道相助', force_id=force_id, gold_num=COST)
        self.assertEqual(code, 0)
        return info['__cc_gid__']

    async def admit(self, officer, gid, applicant):
        self.assertEqual((await self.answer(applicant, 'rpc_guild_join',
                                            guild_id_list=[gid]))[0], 0)
        self.assertEqual((await self.answer(officer, 'rpc_guild_reply_request',
                                            pid=self.wire(applicant), op=1))[0], 0)

    def notices(self, player, name):
        return [args for n, args in player.session.sent if n == name]


class Contract(GuildCase):
    def test_routes_are_the_assigned_client_methods_and_load_against_the_catalog(self):
        catalog = RpcCatalog.load(EXPORT)
        loaded = Registry(catalog=catalog).current.by_name
        # The offline-work query belongs to the guild home, not membership.
        home = 'rpc_guild_home_world_stop_offline_work'
        from hjyy.entities.avatar_members import imp_p11_dmj_pve, imp_p11_pvp_guild
        war_and_trials = {n for m in (imp_p11_dmj_pve, imp_p11_pvp_guild)
                          for n in m.ROUTES if n.startswith('rpc_guild')}
        self.assertEqual(len(war_and_trials), 10)
        from hjyy.entities.avatar_members import imp_p12_pvp_guild, imp_p13_frozen_fallback
        from hjyy.entities.avatar_members import imp_b2_guild_force
        additions = {n for m in (imp_p12_pvp_guild, imp_p13_frozen_fallback, imp_b2_guild_force)
                     for n in m.ROUTES if n.startswith('rpc_guild')}
        self.assertEqual({n for n in loaded if n.startswith('rpc_guild')},
                         set(ROUTES) | war_and_trials | additions | {home, 'rpc_guild_pull_stub_data'})
        self.assertEqual(loaded[home].requires, 'catalog')
        self.assertEqual(loaded[home].wire_signatures, ((0, ()),))
        self.assertEqual(len(ROUTES), 17)
        for name, method in ROUTES.items():
            self.assertEqual(method.requires, 'catalog', name)
            self.assertFalse(name.endswith(('_back', '_notify', '_reward')), name)
        keywords = {name: method.keywords for name, method in ROUTES.items() if method.keywords}
        self.assertEqual(keywords, {
            'rpc_guild_create_guild': ('name', 'intro', 'force_id', 'gold_num'),
            'rpc_guild_join': ('guild_id_list',),
            'rpc_guild_reply_request': ('pid', 'op'),
            'rpc_guild_invite_member': ('pid',),
            'rpc_guild_kick': ('kick_pid',),
            'rpc_guild_assign_title': ('assign_pid', 'assign_title'),
            'rpc_guild_learn_skill': ('skill_id',)})

    def test_composed_schema_passes_tw_permissions_and_keeps_guild_private(self):
        verify_permissions(compose(CATALOG))
        verify_permissions(SCHEMA)
        data = {}
        sync.initialize(data, self.real)
        self.assertEqual(SCHEMA.children['guild'].project(data['guild'], View.OBSERVER), {})
        stored = SCHEMA.children['guild'].project(data['guild'], View.STORE)
        self.assertNotIn('guild_sit', stored)
        data['guild']['name'] = '青雲'
        sync.initialize(data, self.real)
        self.assertEqual(data['guild']['name'], '青雲')

    def test_skill_attribute_names_match_attr_name_consts(self):
        rows = self.real.rows['guild_skill_data']
        names = [guild_skills.prop_name(self.real, key) for key in sorted(rows)]
        self.assertEqual(tuple(names), sync.OLD_ATTRS + sync.NEW_ATTRS)

    def test_force_selector_price_and_population_caps_use_archive_rows(self):
        self.assertEqual(guild.force_ids(self.tw), FORCES)
        self.assertFalse(set(FORCES) & self.tw.rows['guild_force_info'].keys())
        config = guild.force_config(self.tw)
        counts = dict.fromkeys(FORCES, 0)
        self.assertEqual(guild.create_cost(self.tw, config, 4, counts), COST)
        counts[4] = 1
        self.assertEqual(guild.create_cost(self.tw, config, 4, counts), 1_300_000)
        self.assertEqual(guild.create_cost(self.tw, config, 5, counts), COST)
        counts[4] = 5
        self.assertFalse(guild.force_full(4, counts, config))
        counts[4] = 6
        self.assertTrue(guild.force_full(4, counts, config))
        counts = dict.fromkeys(FORCES, 1)
        counts[4] = 0
        self.assertEqual(guild.create_cost(self.tw, config, 4, counts), 700_000)


class Creation(GuildCase):
    async def test_missing_force_table_refuses_and_records_the_gap(self):
        self.world.tw = TwData(ChainMap({'force_const_config': {}}, self.tw.rows))
        player = await self.player(gold=COST)
        code, _ = await self.answer(player, 'rpc_guild_create_guild', name='青雲',
                                    intro='同道相助', force_id=4, gold_num=COST)
        self.assertEqual(code, guild.PARA)
        self.assertIn(('guild', 'rpc_guild_create_guild', 'missing_table force_const_config'),
                      self.world.app.gaps.records)
        self.assertEqual(self.base(player)['gold'], COST)
        self.assertEqual(await self.query('SELECT * FROM guilds'), [])

    async def test_level_gold_price_and_input_refusals_change_nothing(self):
        low = await self.player(level=9, gold=COST)
        poor = await self.player(gold=COST - 1)
        rich = await self.player(gold=COST)
        good = dict(name='青雲', intro='同道相助', force_id=4, gold_num=COST)
        for player, change, code in (
                (low, {}, guild.CREATOR_LEVEL_LOW), (poor, {}, guild.GOLD_NOT_ENOUGH),
                (rich, {'gold_num': COST - 1}, guild.NEED_REFRESH),
                (rich, {'name': 'abc'}, guild.INVALID_NAME),
                (rich, {'name': '一二三四五六七'}, guild.INVALID_NAME),
                (rich, {'intro': '  '}, guild.INVALID_INTRO),
                (rich, {'intro': '長' * 51}, guild.INVALID_INTRO),
                (rich, {'force_id': 1}, guild.FORCE_NOT_IN_TABLE)):
            got, _ = await self.answer(player, 'rpc_guild_create_guild', **{**good, **change})
            self.assertEqual(got, code, change)
        self.assertEqual(await self.query('SELECT * FROM guilds'), [])
        self.assertEqual([self.base(p)['gold'] for p in (low, poor, rich)],
                         [COST, COST - 1, COST])

    async def test_level_ten_pays_once_and_properties_reach_the_owner_before_the_reply(self):
        player = await self.player(level=10, gold=COST + 7)
        gid = await self.found(player)
        kinds = [name for name, _ in player.session.sent]
        self.assertEqual(kinds, ['properties', 'rpc_guild_create_guild_back'])
        self.assertEqual(self.base(player)['gold'], 7)
        root = self.root(player)
        self.assertEqual((root['gid'], root['name'], root['gid_title'], root['gid_force'],
                          root['seq'], root['leader_id'], root['gid_mem_list']),
                         (gid, '青雲', 1, 4, 1, self.wire(player), [self.wire(player)]))
        info = player.session.sent[-1][1][2]
        self.assertEqual(info['__cc_guild__']['base']['level'], 1)
        self.assertEqual(info['__cc_guild__']['mem'][self.wire(player).decode()]['title'], 1)
        code, _ = await self.answer(player, 'rpc_guild_create_guild', name='白雲',
                                    intro='再建', force_id=4, gold_num=COST)
        self.assertEqual(code, guild.ALREADY_IN_GUILD)
        other = await self.player(gold=COST)
        code, _ = await self.answer(other, 'rpc_guild_create_guild', name='青雲',
                                    intro='同名', force_id=5, gold_num=COST)
        self.assertEqual((code, self.base(other)['gold']), (guild.NAME_TAKEN, COST))

    async def test_failed_membership_insert_rolls_back_gold_guild_and_properties(self):
        player = await self.player(gold=COST)
        await self.db.chat(lambda db: db.executescript(
            'CREATE TRIGGER fail_member BEFORE INSERT ON guild_members '
            "BEGIN SELECT RAISE(ABORT, 'forced'); END"))
        revision = player.actor.properties.revision
        code, _ = await self.answer(player, 'rpc_guild_create_guild', name='青雲',
                                    intro='同道相助', force_id=4, gold_num=COST)
        self.assertEqual(code, guild.NEED_REFRESH)
        self.assertIsInstance(self.world.app.gaps.errors[0], sqlite3.IntegrityError)
        self.assertEqual(await self.query('SELECT * FROM guilds'), [])
        self.assertEqual(await self.query('SELECT * FROM guild_counters'), [])
        self.assertEqual(player.actor.properties.revision, revision)
        self.assertEqual((self.base(player)['gold'], self.root(player)['gid']), (COST, b''))
        again = await self.relogin(player)
        self.assertEqual((self.base(again)['gold'], self.root(again)['gid']), (COST, b''))

    async def test_two_creations_of_one_name_leave_one_guild_and_one_debit(self):
        first, second = await self.player(gold=COST), await self.player(gold=COST)
        request = dict(name='青雲', intro='同道相助', force_id=4, gold_num=COST)
        replies = await asyncio.gather(
            self.answer(first, 'rpc_guild_create_guild', **request),
            self.answer(second, 'rpc_guild_create_guild', **request))
        self.assertEqual(sorted(code for code, _ in replies), [0, guild.NAME_TAKEN])
        self.assertEqual(sorted([self.base(first)['gold'], self.base(second)['gold']]), [0, COST])
        self.assertEqual(len(await self.query('SELECT * FROM guilds')), 1)

    async def test_force_count_changes_require_a_new_quote_before_debit(self):
        first = await self.player(gold=COST)
        second = await self.player(gold=1_300_000)
        await self.found(first)
        request = dict(name='白雲', intro='同道相助', force_id=4)
        code, _ = await self.answer(second, 'rpc_guild_create_guild', **request, gold_num=COST)
        self.assertEqual((code, self.base(second)['gold']), (guild.NEED_REFRESH, 1_300_000))
        code, _ = await self.answer(second, 'rpc_guild_create_guild', **request,
                                    gold_num=1_300_000)
        self.assertEqual((code, self.base(second)['gold']), (0, 0))

    async def test_one_guild_per_character_is_a_database_constraint(self):
        first, second = await self.player(gold=COST), await self.player(gold=COST)
        await self.found(first)
        other = await self.found(second, '白雲', 5)
        gid = self.world.app.codec.parse(other)
        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.chat(store.atomic, store.add_member, gid,
                               first.session.char.id, guild.FORMAL, NOW)
        self.assertEqual(len(await self.query('SELECT * FROM guild_members')), 2)

    async def test_list_and_force_count(self):
        first, second = await self.player(gold=COST), await self.player(gold=COST)
        a = await self.found(first)
        b = await self.found(second, '白雲', 5)
        code, info = await self.answer(first, 'rpc_guild_get_force_count')
        self.assertEqual((code, info['force_count']),
                         (0, {n: int(n in (4, 5)) for n in FORCES}))
        code, info = await self.answer(first, 'rpc_guild_get_guild_list', 3, -1)
        self.assertEqual((code, info['__para__']), (0, {'reason': 3, 'force_id': -1}))
        self.assertEqual(set(info['guild_list']), {a.decode(), b.decode()})
        row = info['guild_list'][b.decode()]
        self.assertEqual((row['gid'], row['base']['name'], row['base']['leader_id']),
                         (b, '白雲'.encode(), self.wire(second)))
        code, info = await self.answer(first, 'rpc_guild_get_guild_list', 2, 5)
        self.assertEqual(set(info['guild_list']), {b.decode()})
        code, info = await self.answer(first, 'rpc_guild_get_guild_list', 9, -1)
        self.assertEqual((code, info['__para__']['reason']), (guild.PARA, 9))


class Membership(GuildCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.leader = await self.player(gold=COST)
        self.gid = await self.found(self.leader)

    async def test_waiting_kick_from_replaced_session_does_not_mutate_membership(self):
        member = await self.player()
        await self.admit(self.leader, self.gid, member)
        async with guild.guild_lock(self.world):
            request = asyncio.create_task(self.call(
                self.leader, 'rpc_guild_kick', kick_pid=self.wire(member)))
            await asyncio.sleep(0)
            self.offline(self.leader)
            self.leader = await self.relogin(self.leader)
        self.assertEqual(await request, [])
        entry = await self.db.chat(store.membership, member.session.char.id)
        self.assertEqual(self.world.app.codec.wire(entry[0]), self.gid)

    async def test_malformed_batch_and_list_parameters_are_not_applied_or_reflected(self):
        member = await self.player()
        code, _ = await self.answer(member, 'rpc_guild_join', guild_id_list=[self.gid, {}])
        self.assertEqual((code, self.root(member)['req_info']), (guild.PARA, {}))
        code, info = await self.answer(member, 'rpc_guild_get_guild_list', [], {})
        self.assertEqual((code, info['__para__']), (guild.PARA, {}))

    async def test_apply_approve_reject_and_permissions(self):
        low = await self.player(level=9)
        code, _ = await self.answer(low, 'rpc_guild_join', guild_id_list=[self.gid])
        self.assertEqual(code, guild.JOINER_LEVEL_LOW)
        first, second = await self.player(), await self.player()
        self.assertEqual((await self.answer(first, 'rpc_guild_join',
                                            guild_id_list=[self.gid]))[0], 0)
        self.assertEqual(set(self.root(first)['req_info']), {self.gid})
        code, _ = await self.answer(first, 'rpc_guild_join', guild_id_list=[self.gid])
        self.assertEqual(code, guild.ALREADY_APPLIED)
        await self.answer(second, 'rpc_guild_join', guild_id_list=[self.gid])
        code, _ = await self.answer(second, 'rpc_guild_reply_request',
                                    pid=self.wire(first), op=1)
        self.assertEqual(code, guild.NO_GUILD_DATA)
        code, info = await self.answer(self.leader, 'rpc_guild_reply_request',
                                       pid=self.wire(first), op=1)
        self.assertEqual((code, info['pid']), (0, self.wire(first)))
        self.assertEqual((self.root(first)['gid'], self.root(first)['gid_title'],
                          self.root(first)['req_info']), (self.gid, guild.FORMAL, {}))
        # A plain member lacks deal_request.
        code, _ = await self.answer(first, 'rpc_guild_reply_request',
                                    pid=self.wire(second), op=1)
        self.assertEqual(code, guild.PERMISSION_DENIED)
        code, _ = await self.answer(self.leader, 'rpc_guild_reply_request',
                                    pid=self.wire(second), op=2)
        self.assertEqual((code, self.root(second)['gid'], self.root(second)['req_info']),
                         (0, b'', {}))
        code, _ = await self.answer(self.leader, 'rpc_guild_reply_request',
                                    pid=self.wire(second), op=1)
        self.assertEqual(code, guild.REQUEST_HANDLED)

    async def test_offline_applicant_is_admitted_and_synced_at_the_next_login(self):
        applicant = await self.player()
        await self.answer(applicant, 'rpc_guild_join', guild_id_list=[self.gid])
        self.offline(applicant)
        code, info = await self.answer(self.leader, 'rpc_guild_reply_request',
                                       pid=self.wire(applicant), op=1)
        self.assertEqual(code, 0)
        member = info['__cc_guild__']['mem'][self.wire(applicant).decode()]
        self.assertNotIn('online', member)
        again = await self.relogin(applicant)
        self.assertEqual(self.root(again)['gid'], b'')
        await guild.reconcile(self.world, again)
        self.assertEqual((self.root(again)['gid'], self.root(again)['name']),
                         (self.gid, '青雲'))

    async def test_full_guild_refuses_one_more_member(self):
        limit = self.tw.get('guild_level', 1)
        column = self.tw.get('guild_op_permission', guild.FORMAL)['title_max_num_design_name']
        gid = self.world.app.codec.parse(self.gid)

        def fill(db):
            for number in range(limit[column] - 1):
                pid = new_id()
                db.execute('''INSERT INTO avatars(id,account_id,server_id,nickname,level,school,
                    body_type,appearance_json,creation_data,spaceno,pos_x,pos_y,pos_z,yaw,
                    created_at) SELECT ?,account_id,server_id,?,level,school,body_type,
                    appearance_json,creation_data,spaceno,pos_x,pos_y,pos_z,yaw,created_at
                    FROM avatars LIMIT 1''', (pid, f'補位{number}'))
                store.add_member(db, gid, pid, guild.FORMAL, NOW)

        await self.db.chat(store.atomic, fill)
        applicant = await self.player()
        await self.answer(applicant, 'rpc_guild_join', guild_id_list=[self.gid])
        code, _ = await self.answer(self.leader, 'rpc_guild_reply_request',
                                    pid=self.wire(applicant), op=1)
        self.assertEqual((code, self.root(applicant)['gid']), (guild.FORMAL_FULL, b''))

    async def test_invite_needs_authority_and_a_stored_invitation(self):
        member, guest = await self.player(), await self.player()
        await self.admit(self.leader, self.gid, member)
        code, _ = await self.answer(member, 'rpc_guild_invite_member', pid=self.wire(guest))
        self.assertEqual(code, guild.PERMISSION_DENIED)
        code, _ = await self.answer(guest, 'rpc_guild_response_invite_join',
                                    self.gid, self.wire(self.leader))
        self.assertEqual(code, guild.REQUEST_HANDLED)
        code, _ = await self.answer(self.leader, 'rpc_guild_invite_member', pid=self.wire(member))
        self.assertEqual(code, guild.HAS_GUILD_CANNOT_INVITE)
        low = await self.player(level=9)
        code, _ = await self.answer(self.leader, 'rpc_guild_invite_member', pid=self.wire(low))
        self.assertEqual(code, guild.INVITEE_LEVEL_LOW)
        code, _ = await self.answer(self.leader, 'rpc_guild_invite_member', pid=self.wire(guest))
        self.assertEqual(code, 0)
        self.assertIn(('guild', 'rpc_guild_invite_member', 'invite_coming_delivery_not_assigned'),
                      self.world.app.gaps.records)
        code, _ = await self.answer(guest, 'rpc_guild_response_invite_join',
                                    self.gid, self.wire(member))
        self.assertEqual(code, guild.REQUEST_HANDLED)
        self.assertEqual(self.root(guest)['gid'], b'')
        code, info = await self.answer(guest, 'rpc_guild_response_invite_join',
                                       self.gid, self.wire(self.leader))
        self.assertEqual((code, info['__cc_gid__']), (0, self.gid))
        self.assertEqual(self.notices(member, 'rpc_notify_guild_join_back')[-1][2]['pid'],
                         self.wire(guest))

    async def test_kick_needs_fire_member_higher_rank_and_never_the_founder(self):
        deputy, one, two = await self.player(), await self.player(), await self.player()
        for applicant in (deputy, one, two):
            await self.admit(self.leader, self.gid, applicant)
        code, _ = await self.answer(one, 'rpc_guild_kick', kick_pid=self.wire(two))
        self.assertEqual(code, guild.PERMISSION_DENIED)
        code, _ = await self.answer(self.leader, 'rpc_guild_assign_title',
                                    assign_pid=self.wire(deputy), assign_title=guild.DEPUTY)
        self.assertEqual(code, 0)
        code, _ = await self.answer(deputy, 'rpc_guild_kick', kick_pid=self.wire(self.leader))
        self.assertEqual(code, guild.CANNOT_KICK_FOUNDER)
        outsider = await self.player()
        code, _ = await self.answer(deputy, 'rpc_guild_kick', kick_pid=self.wire(outsider))
        self.assertEqual(code, guild.MEM_NOT_IN_GUILD)
        code, info = await self.answer(deputy, 'rpc_guild_kick', kick_pid=self.wire(one))
        self.assertEqual((code, info['pid']), (0, self.wire(one)))
        self.assertEqual((self.root(one)['gid'], self.root(one)['gid_title']), (b'', -1))
        notice = self.notices(one, 'rpc_notify_guild_kick_back')[-1]
        self.assertEqual(notice[2]['__cc_guild__'], {})
        self.assertNotIn(self.wire(one), self.root(two)['gid_mem_list'])
        self.assertEqual(len(await self.query('SELECT * FROM guild_members')), 3)

    async def test_offline_member_kicked_is_cleared_at_the_next_login(self):
        member = await self.player()
        await self.admit(self.leader, self.gid, member)
        self.offline(member)
        code, _ = await self.answer(self.leader, 'rpc_guild_kick', kick_pid=self.wire(member))
        self.assertEqual(code, 0)
        again = await self.relogin(member)
        self.assertEqual(self.root(again)['gid'], self.gid)
        await guild.reconcile(self.world, again)
        self.assertEqual((self.root(again)['gid'], self.root(again)['name']), (b'', '---'))
        self.assertGreater(self.root(again)['guild_quit_time'], 0)

    async def test_assign_title_rules(self):
        deputy, member = await self.player(), await self.player()
        apprentice = await self.player()
        for applicant in (deputy, member, apprentice):
            await self.admit(self.leader, self.gid, applicant)
        await self.db.chat(store.atomic, store.set_title,
                           apprentice.session.char.id, guild.APPRET)

        async def assign(actor, target, title):
            return (await self.answer(actor, 'rpc_guild_assign_title',
                                      assign_pid=self.wire(target), assign_title=title))[0]

        for title in (guild.LEADER, guild.FORMAL, guild.APPRET, 12345):
            self.assertEqual(await assign(self.leader, member, title), guild.PARA, title)
        self.assertEqual(await assign(self.leader, self.leader, guild.DEPUTY), guild.TITLE_SELF)
        self.assertEqual(await assign(member, deputy, guild.DEPUTY), guild.PERMISSION_DENIED)
        self.assertEqual(await assign(self.leader, apprentice, guild.DEPUTY), guild.TITLE_APPRET)
        self.assertEqual(await assign(self.leader, deputy, guild.DEPUTY), 0)
        self.assertEqual(await assign(self.leader, deputy, guild.DEPUTY), guild.TITLE_SAME)
        self.assertEqual(await assign(deputy, self.leader, guild.DEPUTY), guild.PERMISSION_DENIED)
        self.assertEqual(self.root(deputy)['gid_title'], guild.DEPUTY)
        cap = guild.title_limit(self.tw, 1, guild.DEPUTY)
        self.assertGreaterEqual(cap, 1)
        for _ in range(cap - 1):
            extra = await self.player()
            await self.admit(self.leader, self.gid, extra)
            self.assertEqual(await assign(self.leader, extra, guild.DEPUTY), 0)
        self.assertEqual(await assign(self.leader, member, guild.DEPUTY), guild.TITLE_FULL)

    async def test_quit_freezes_half_the_contribution_and_cuts_guild_chat_at_once(self):
        member = await self.player(guild_dkp=501)
        stranger = await self.player()
        await self.admit(self.leader, self.gid, member)
        everyone = {p.session.char.id: p for p in (self.leader, member, stranger)}

        async def hearers(sender):
            found = await guild_chat.audience(self.world, sender.session.char.id, everyone)
            return set(found)

        both = {self.leader.session.char.id, member.session.char.id}
        self.assertEqual(guild_chat.CHANNEL_ID, 5)
        self.assertEqual(await hearers(self.leader), both)
        self.assertEqual(await hearers(stranger), set())
        code, _ = await self.answer(self.leader, 'rpc_guild_quit')
        self.assertEqual(code, guild.LEADER_CANNOT_QUIT)
        code, info = await self.answer(member, 'rpc_guild_quit')
        self.assertEqual((code, info), (0, {'__cc_guild__': {}}))
        self.assertEqual((self.base(member)['guild_dkp'],
                          self.base(member)['freeze_guild_dkp']), (251, 250))
        self.assertEqual(await hearers(self.leader), {self.leader.session.char.id})
        self.assertEqual(await hearers(member), set())
        notice = self.notices(self.leader, 'rpc_notify_guild_quit_back')[-1]
        self.assertEqual(notice[2]['pid'], self.wire(member))
        self.assertEqual(self.root(self.leader)['gid_mem_list'], [self.wire(self.leader)])
        again = await self.relogin(member)
        self.assertEqual((self.root(again)['gid'], self.base(again)['freeze_guild_dkp']),
                         (b'', 250))

    async def test_only_the_leader_disbands_and_every_online_member_is_cleared(self):
        member = await self.player()
        await self.admit(self.leader, self.gid, member)
        code, _ = await self.answer(member, 'rpc_guild_disband_guild')
        self.assertEqual(code, guild.NOT_LEADER)
        code, info = await self.answer(self.leader, 'rpc_guild_disband_guild')
        self.assertEqual((code, info), (0, {'__cc_guild__': {}}))
        self.assertEqual((self.root(self.leader)['gid'], self.root(member)['gid']), (b'', b''))
        for table in ('guilds', 'guild_members', 'guild_applications', 'guild_invites'):
            self.assertEqual(await self.query(f'SELECT * FROM {table}'), [], table)


class Skills(GuildCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.member = await self.player(gold=COST + 5000, guild_dkp=500,
                                        guild_building_score=9)
        await self.found(self.member)

    async def learn(self, skill_id, player=None):
        code, info = await self.answer(player or self.member, 'rpc_guild_learn_skill',
                                       skill_id=skill_id)
        self.assertEqual(info, {})
        return code

    def listed(self, level):
        """Old skills a character of this level may learn without home buildings."""
        return [key for key in sorted(self.tw.rows['guild_skill_data'])
                if guild_skills.level_limit(self.tw, key, level)[0]]

    async def test_upgrade_pays_the_table_row_recomputes_and_survives_relogin(self):
        skill = self.listed(10)[0]
        self.assertEqual(guild_skills.next_cost(self.tw, skill, 1),
                         {'gold': 2000, 'guild_dkp': 200, 'guild_building_score': 0})
        self.assertEqual(await self.learn(skill), 0)
        base, root = self.base(self.member), self.root(self.member)
        self.assertEqual((base['gold'], base['guild_dkp'], base['guild_building_score']),
                         (3000, 300, 9))
        row = self.tw.get('guild_skill_data', skill)
        name = guild_skills.prop_name(self.tw, skill)
        self.assertEqual(root['guild_skill_level'], {skill: 1})
        self.assertEqual(root['guild_attr_add'], {name: row['upgrade_percent'] / 100})
        again = await self.relogin(self.member)
        self.assertEqual(self.root(again)['guild_attr_add'], root['guild_attr_add'])
        self.assertEqual(self.root(again)['guild_skill_level'], {skill: 1})

    async def test_refusals_leave_levels_and_currency_unchanged(self):
        skill = self.listed(10)[0]
        new_skill = next(key for key, row in self.tw.rows['guild_skill_data'].items()
                         if row.get('isnew_skill'))
        self.assertEqual(await self.learn(new_skill), guild_skills.SKILL_LOCKED)
        self.assertEqual(await self.learn(999), guild.PARA)
        outsider = await self.player(gold=5000, guild_dkp=500)
        self.assertEqual(await self.learn(skill, outsider), guild.NO_GUILD_DATA)
        poor = await self.player(gold=1999, guild_dkp=500)
        await self.admit(self.member, self.root(self.member)['gid'], poor)
        self.assertEqual(await self.learn(skill, poor), guild_skills.LACK_GOLD)
        short = await self.player(gold=5000, guild_dkp=199)
        await self.admit(self.member, self.root(self.member)['gid'], short)
        self.assertEqual(await self.learn(skill, short), guild_skills.LACK_DKP)
        for player, gold, dkp in ((poor, 1999, 500), (short, 5000, 199)):
            self.assertEqual((self.base(player)['gold'], self.base(player)['guild_dkp']),
                             (gold, dkp))
            self.assertEqual(self.root(player)['guild_skill_level'], {})

    def test_limits_come_from_level_init_and_the_player_level_cap(self):
        rows = self.tw.rows['guild_skill_data']
        for level in (10, 40, 80):
            cap = guild_skills.player_cap(self.tw, level)
            for key, row in rows.items():
                unlocked, limit = guild_skills.level_limit(self.tw, key, level)
                if row.get('isnew_skill'):
                    self.assertEqual((unlocked, limit), (False, 0))
                else:
                    self.assertEqual(limit, min(row.get('level_init') or 0, cap))
        self.assertEqual(guild_skills.player_cap(self.tw, 10), 3)

    async def test_the_cap_stops_further_upgrades(self):
        skill = self.listed(10)[0]
        limit = guild_skills.level_limit(self.tw, skill, 10)[1]
        rich = await self.player(gold=10 ** 9, guild_dkp=10 ** 6, guild_building_score=10 ** 6)
        await self.admit(self.member, self.root(self.member)['gid'], rich)
        for _ in range(limit):
            self.assertEqual(await self.learn(skill, rich), 0)
        before = self.base(rich)
        self.assertEqual(await self.learn(skill, rich), guild_skills.SKILL_LIMIT)
        self.assertEqual(self.base(rich), before)
        self.assertEqual(self.root(rich)['guild_skill_level'], {skill: limit})

    def test_gang_leaves_feed_the_player_formulas_without_a_second_bonus(self):
        state = dict(base=dict(level=20, school=3, exp=self.real.level_start(20)),
                     attr=dict(HP=100, HP_MAX=100))
        equipment.initialize(state, self.real)
        growth.initialize(state, self.real)
        skill = next(key for key in self.real.rows['guild_skill_data']
                     if guild_skills.prop_name(self.real, key) == 'HP_MAX')
        empty = guild_skills.gang_leaves(state, self.real)
        self.assertEqual((len(empty), set(empty.values())), (13, {0.0}))
        sync.initialize(state, self.real)
        state['guild']['guild_skill_level'] = {skill: 3}
        guild_skills.derive(state, self.real)
        leaves = guild_skills.gang_leaves(state, self.real)
        percent = self.real.get('guild_skill_data', skill)['upgrade_percent']
        self.assertEqual(leaves['GANG_HP_MAX'], 3 * percent / 100)
        self.assertEqual(leaves['GANG_HP_MAX'], state['guild']['guild_attr_add']['HP_MAX'])
        inputs = growth.formula_inputs(state, self.real)
        plain = formula.evaluate(self.real, 'player', ('HP_MAX',),
                                 dict(inputs, **empty))['HP_MAX']
        boosted = formula.evaluate(self.real, 'player', ('HP_MAX',),
                                   dict(inputs, **leaves))['HP_MAX']
        self.assertGreater(boosted, plain)

    async def test_reset_is_refused_without_destroying_levels(self):
        reset = 'rpc_guild_init_all_skills'
        self.assertEqual((await self.answer(self.member, reset))[0],
                         guild_skills.NOTHING_LEARNED)
        skill = self.listed(10)[0]
        self.assertEqual(await self.learn(skill), 0)
        self.assertEqual((await self.answer(self.member, reset))[0], guild_skills.LACK_GOLD)
        base, root = self.base(self.member), self.root(self.member)
        price = self.tw.get('guild_skill_config', 1)['price']
        self.assertEqual(guild_skills.reset_code(self.tw, root, price, NOW), 0)
        root['guild_skill_init_skills_time'] = NOW - 86400
        self.assertEqual(guild_skills.reset_code(self.tw, root, price, NOW),
                         guild_skills.RESET_COOLDOWN)
        rich = await self.player(gold=10 ** 8, guild_dkp=200)
        await self.admit(self.member, self.root(self.member)['gid'], rich)
        self.assertEqual(await self.learn(skill, rich), 0)
        before = self.base(rich)
        self.assertEqual((await self.answer(rich, reset))[0], guild.PARA)
        self.assertIn(('guild', reset, 'reset_refund_rule_unproven'),
                      self.world.app.gaps.records)
        self.assertEqual(self.base(rich), before)
        self.assertEqual(self.root(rich)['guild_skill_level'], {skill: 1})
        self.assertEqual(self.base(self.member), base)

    async def test_force_task_requires_the_daily_round(self):
        code, _ = await self.answer(self.member, 'rpc_guild_take_task')
        self.assertEqual(code, 110058)
        self.assertEqual(self.notices(self.member, 'rpc_guild_get_task_reward_back'), [])
        outsider = await self.player()
        self.assertEqual((await self.answer(outsider, 'rpc_guild_take_task'))[0],
                         guild.NO_GUILD_DATA)


class Meditation(GuildCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = SIT_TIME
        guild_sit.hall(self.world).clock = lambda: self.now
        self.leader = await self.player(gold=COST)
        gid = await self.found(self.leader)
        self.one, self.two = await self.player(), await self.player()
        for applicant in (self.one, self.two):
            await self.admit(self.leader, gid, applicant)

    def sit(self, player):
        return self.root(player, View.OWNER)['guild_sit']['sit']

    def test_window_and_seat_rules(self):
        start, end = guild_sit.window(self.tw, SIT_TIME)
        self.assertEqual((end - start, SIT_TIME - start), (600, 300))
        for moment, open_ in ((start, True), (end, True), (start - 1, False), (end + 1, False)):
            self.assertEqual(guild_sit.window(self.tw, moment) is not None, open_)
        seats = self.tw.rows['guild_sit_position']
        managers = {n for n, row in seats.items() if row.get('manager_seat')}
        self.assertEqual((len(seats), len(managers)), (300, 24))
        self.assertIn(guild_sit.free_seat(self.tw, guild.LEADER, set()), managers)
        self.assertNotIn(guild_sit.free_seat(self.tw, guild.FORMAL, set()), managers)
        self.assertIsNone(guild_sit.free_seat(self.tw, guild.FORMAL, set(seats) - managers))
        self.assertIsNotNone(guild_sit.free_seat(self.tw, guild.LEADER, managers))

    async def test_closed_window_wrong_space_dead_and_non_member_are_refused(self):
        self.now = SIT_TIME - 3600
        self.assertEqual(await self.seat(self.one, 'rpc_guild_sit_get_pos'),
                         (0, guild_sit.PLAY_NOT_OPEN))
        self.now = SIT_TIME
        self.one.actor.body.spaceno = 74
        self.assertEqual(await self.seat(self.one, 'rpc_guild_sit_get_pos'),
                         (0, guild_sit.BAD_POSITION))
        self.one.actor.body.spaceno = 10001
        outsider = await self.player()
        self.assertEqual(await self.seat(outsider, 'rpc_guild_sit_get_pos'),
                         (0, guild.NO_GUILD_DATA))

        def kill(state):
            state['attr']['HP'] = 0
            state['base']['dead_client_info'] = {'is_monster': 1, 'killer': 1,
                                                 'killer_id': bytes(12)}
            return b'dead'

        async with self.one.lock:
            await self.world.change_locked(self.one, 'kill', kill)
        self.assertEqual(await self.seat(self.one, 'rpc_guild_sit_get_pos'),
                         (0, guild_sit.DEAD))
        self.assertEqual(self.sit(self.one), [])

    async def test_concurrent_requests_get_different_seats_and_flush_before_on_back(self):
        first, second = await asyncio.gather(
            self.seat(self.one, 'rpc_guild_sit_get_pos'),
            self.seat(self.two, 'rpc_guild_sit_get_pos'))
        self.assertEqual((first[1], second[1]), (0, 0))
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(await self.seat(self.one, 'rpc_guild_sit_get_pos'), first)
        self.assertEqual(self.sit(self.one), [first[0], 0])
        start = len(self.one.session.sent)
        self.assertEqual(await self.seat(self.one, 'rpc_guild_sit_on'), first)
        self.assertEqual([name for name, _ in self.one.session.sent[start:]],
                         ['properties', 'rpc_guild_sit_on_back'])
        self.assertEqual(self.sit(self.one), [first[0], 1])
        for name in ('rpc_guild_sit_get_pos', 'rpc_guild_sit_on'):
            self.assertEqual(await self.seat(self.one, name), (0, guild_sit.ALREADY_SITTING))
        self.assertEqual(await self.call(self.one, 'rpc_guild_sit_off'), [])
        self.assertEqual(self.sit(self.one), [])
        third = await self.seat(self.leader, 'rpc_guild_sit_get_pos')
        self.assertNotEqual(third[0], second[0])
        self.assertEqual(await self.seat(self.one, 'rpc_guild_sit_on'),
                         (0, guild_sit.BAD_POSITION))
        self.assertEqual(await self.seat(self.one, 'rpc_guild_sit_get_pos'), first)

    async def test_kick_and_leaving_the_scene_release_seats(self):
        first = await self.seat(self.one, 'rpc_guild_sit_get_pos')
        await self.seat(self.one, 'rpc_guild_sit_on')
        await self.answer(self.leader, 'rpc_guild_kick', kick_pid=self.wire(self.one))
        self.assertEqual(self.sit(self.one), [])
        self.assertNotIn(self.one.session.char.id, guild_sit.hall(self.world).seats)
        self.assertEqual(await self.seat(self.two, 'rpc_guild_sit_get_pos'), first)
        self.two.actor.body.spaceno = 74
        await guild_sit.expire(self.world)
        self.assertEqual(self.sit(self.two), [])
        self.assertEqual(guild_sit.hall(self.world).seats, {})

    async def test_expiry_ends_only_seated_members_and_relogin_drops_the_seat(self):
        await self.seat(self.one, 'rpc_guild_sit_get_pos')
        await self.seat(self.one, 'rpc_guild_sit_on')
        await self.seat(self.two, 'rpc_guild_sit_get_pos')
        await guild_sit.expire(self.world)
        self.assertEqual(self.sit(self.one)[1], 1)
        self.now = SIT_TIME + 301
        await guild_sit.expire(self.world)
        self.assertEqual((self.sit(self.one), self.sit(self.two)), ([], []))
        self.assertEqual(self.notices(self.one, 'rpc_guild_sit_end_notify'), [[]])
        self.assertEqual(self.notices(self.two, 'rpc_guild_sit_end_notify'), [])
        for player in (self.one, self.two):
            self.assertEqual(self.notices(player, 'rpc_guild_sit_receive_reward'), [])
        self.now = SIT_TIME
        await self.seat(self.one, 'rpc_guild_sit_get_pos')
        self.offline(self.one)
        again = await self.relogin(self.one)
        self.assertEqual(self.sit(again), [])


class GuildDispatch(WorldCase):
    """Same real dispatch on the branch and after the shared schema migration."""

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def until(self, client, name):
        """Apply this owner's property packets and return the arguments of `name`."""
        while True:
            index, msg = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if index == 11 and msg.method.md5 == name.encode():
                return read_prop(msg.param) or []
            if index == 10 and msg.guid == client.entity.guid:
                apply_area_updates(client.properties, msg.props)

    async def request(self, server, client, name, /, *args, **kwargs):
        message = pb.AreaMessage(
            type=pb.AreaMessage.MT_CLIENT_GAME, id=client.entity.id, guid=client.entity.guid,
            method=pb.Md5OrIndex(index=server.rpc_catalog.get(name).index))
        if args or kwargs:
            message.param.CopyFrom(prop(list(args) if args else kwargs))
        await client.send(game_frame(9, message))
        return await self.until(client, name + '_back')

    async def test_dispatch_checks_catalog_and_rejects_an_unqualified_founder(self):
        server = await self.start()
        async with asyncio.timeout(60), self.client() as client:
            player = await self.enter(client)
            enabled = guild.ready(player)
            has_forces = bool(guild.force_ids(server.world.tw))
            code, back, info = await self.request(server, client, 'rpc_guild_get_force_count')
            self.assertEqual(back, b'rpc_guild_get_force_count_back')
            self.assertEqual(code, guild.OK if enabled and has_forces else guild.PARA)
            if code == guild.OK:
                self.assertEqual(info['force_count'], dict.fromkeys(FORCES, 0))
            code, _, info = await self.request(
                server, client, 'rpc_guild_get_guild_list', 3, -1)
            self.assertEqual(code, guild.OK if enabled else guild.PARA)
            self.assertEqual(info['__para__'], {'reason': 3, 'force_id': -1})
            code, _, _ = await self.request(
                server, client, 'rpc_guild_create_guild', name='青雲', intro='同道相助',
                force_id=4, gold_num=COST)
            expected = (guild.CREATOR_LEVEL_LOW if enabled and has_forces
                        and guild.force_config(server.world.tw) else guild.PARA)
            self.assertEqual(code, expected)
            seat, code = await self.request(server, client, 'rpc_guild_sit_get_pos')
            self.assertEqual(seat, 0)
            self.assertIn(code, (guild_sit.PLAY_NOT_OPEN, guild.NO_GUILD_DATA)
                          if enabled else (guild.PARA,))
            if enabled:
                self.assertIsNone(await server.db.chat(store.membership, player.session.char.id))


if __name__ == '__main__':
    unittest.main()
