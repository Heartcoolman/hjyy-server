"""江湖缥缈录 solo challenge against the real TW 63.1.1.79 tables (server-only draft).

Client and table evidence is recorded in the modules under test. These tests use a
real property database, the real character commit (World.change_locked and
_commit_locked) and real RPC encoding. The wiring the main controller still has to
add is composed on the instances only: the new root joins the catalog schema, and
the commit validator keeps the story offer rules away from this feature's tasks
while running piaomiaolu.validate. Movement, AOI and damage are stood in for.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from itertools import count
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.config import Config
from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.imp_npc_dialog import dialog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.entities.base import Entity
from hjyy.protocol import rpc_index
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.protocol.prop_codec import decode
from hjyy.services import chapter, equipment, growth, mounts, piaomiaolu as service, qinggong, recovery
from hjyy.services.diamonds import DiamondItems
from hjyy.services.dungeon import daily_reset_ts
from hjyy.services.piaomiaolu_instance import Instances, monster_level
from hjyy.services.runtime import World
from hjyy.services.task_items import NORMAL_BAG, NormalItems, TaskItems
from hjyy.services.tw_data import TwData
from hjyy.storage.database import Database
from hjyy.storage.models import Character
from hjyy.sync import piaomiaolu as sync
from hjyy.sync.engine import Properties
from hjyy.sync.live import (CATALOG, LIVE_VERSION, MIGRATIONS, default_instance_data, defaults,
                            validate_live)
from hjyy.sync.schema import View
from hjyy.sync.teams import empty as empty_team
from hjyy.sync.tw_permissions import empty_plans
from scripts import build_rpc_catalog as rpc_tool

SCHEMA = replace(CATALOG, children={**CATALOG.children, **sync.ROOTS})
ROOT = sync.ROOT
C2S = {'piaomiaolu_add_ins': (1872259033, 1), 'piaomiaolu_challenge_boss': (699449553, 0),
       'piaomiaolu_exchange_chip': (2047230963, 0), 'piaomiaolu_get_ins': (1352473293, 0),
       'piaomiaolu_sao_dang': (226175026, 0),
       'rpc_piaomiaolu_send_a_key_message': (332653119, 0)}


def setUpModule():
    global TW
    TW = TwData.load()


def local(year, month, day, hour):
    return time.mktime((year, month, day, hour, 0, 0, 0, 0, -1))


MONDAY = local(2026, 3, 2, 12)      # a Monday noon; the week reset is 05:00


class Entrance(unittest.IsolatedAsyncioTestCase):
    async def test_jiangnan_scholar_is_visible_and_accepts_dialog(self):
        with tempfile.TemporaryDirectory() as root:
            app = Server(replace(Config.for_test(Path(root)), framework=True, spaceno=74,
                                 catalog_items=True, auto_chapter=True))
            app.world = world = await asyncio.to_thread(World, app)
            actors = [a for a in world.candidates(5).values() if a.template == 9007]
            self.assertEqual(len(actors), 1)
            npc = actors[0]
            self.assertEqual(npc.entity.kind, 'BattleNpc')
            visible = npc.properties.snapshot(View.OBSERVER)
            self.assertEqual((visible['No'], visible['serial_id']), (9007, 17))
            # TW npc_talk.py:1147 ignores absent or non-positive options.
            self.assertEqual(visible['chat']['avail_chat_options'], {1: 1})
            self.assertEqual(npc.body.position, TW.get('spaces.s5.npc', 17)['position'])
            self.assertNotIn(npc.guid, world.candidates(74))
            session = SimpleNamespace(app=app, entity=app.entity('Avatar', new_id()),
                                      state='IN_GAME', is_simulator=False, log=lambda *a, **kw: None)
            view = SimpleNamespace(members={npc.guid: SimpleNamespace(actor=npc)}, dialog_npc=None)
            body = SimpleNamespace(spaceno=5, position=npc.body.position)
            props = Properties(session.entity.guid, SCHEMA, LIVE_VERSION, {ROOT: sync.defaults()})
            world.players[session.entity.guid] = SimpleNamespace(
                session=session, view=view, actor=SimpleNamespace(body=body, properties=props),
                lock=asyncio.Lock(),
                pending=False, air=SimpleNamespace(active=False), combat=SimpleNamespace(dead=False))
            args = [dict(npc_id=npc.entity.wire_id, npc_no=npc.template)]
            await dialog(session, 'chat_with_npc_begin', args)
            self.assertIs(view.dialog_npc, npc)
            await dialog(session, 'chat_with_npc_end', args)
            self.assertIsNone(view.dialog_npc)


class _Visits:
    """Records transfers. A new map stays pending until the client arrives."""

    def __init__(self):
        self.log = []

    async def _go(self, player, scene, xyz, yaw, reason):
        body = player.actor.body
        body.spaceno, body.position, body.yaw = scene, tuple(xyz), yaw
        player.pending = True
        self.log.append((scene, reason))

    async def dungeon_transfer(self, player, spaceno, space_id, xyz, yaw, reason):
        await self._go(player, spaceno, xyz, yaw, reason)
        self.space_id = space_id

    async def story_transfer(self, player, dest, xyz, yaw, reason):
        await self._go(player, dest, xyz, yaw, reason)

    def return_point(self, player, fallback=(5, None, None)):
        scene, xyz, yaw = fallback                  # same shape Visits.return_point takes
        return (scene, xyz, yaw) if scene else (74, (1.0, 2.0, 3.0), 0.5)


class _World:
    change_locked = World.change_locked
    _commit_locked = World._commit_locked

    def __init__(self, db):
        guids = count(5000)
        codec = IdCodec('raw')
        self.errors, self.gaps = [], []
        self.tw, self.players, self.dungeons, self.now = TW, {}, None, MONDAY
        self.app = SimpleNamespace(
            db=db, codec=codec, config=SimpleNamespace(catalog_items=True, level_cap=None),
            entity=lambda name, raw: Entity(name, codec.wire(raw), next(guids)),
            gaps=SimpleNamespace(error=lambda exc, session=None: self.errors.append(exc),
                                 record=lambda *a, **k: self.gaps.append(a)))
        self.visits = _Visits()
        self.piaomiaolu = Instances(self, auto=False)
        self.piaomiaolu.clock = lambda: self.now
        self.refuse_commits = False

    async def flush_owner(self, player):
        if not player.lock.locked():
            raise RuntimeError('Character lock required')
        if not player.pending:
            player.sent.append(('flush', player.actor.properties.snapshot_root(ROOT, View.OWNER)))

    def _validate_inventory(self, state, session):
        if self.refuse_commits:
            raise ValueError('injected commit failure')
        chapter.validate_offer(state, self.tw)


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name) / 'data' / 'hjyy.sqlite3')
        await self.db.open()
        await self.db.enable_properties()
        self.addAsyncCleanup(self.db.close)
        self.world = _World(self.db)
        self.manager = self.world.piaomiaolu

    async def character(self, level=61, number=1):
        account = await self.db.login(f'test_user_{number:03d}')
        char = Character(new_id(), f'缥缈{number}', level, 1, 1, {}, 74, (1.0, 2.0, 3.0), 0.5, 1)
        await self.db.create(account, 1, char, b'')
        return await self.login(char, guid=number)

    async def login(self, char, *, guid):
        """A fresh connection restoring the persisted character."""
        data = defaults(char, guid, 1)

        def restore(data):
            # The catalog branch of World.prepare's restore, plus this feature's root.
            NormalItems.load(TW).initialize(data)
            DiamondItems.load(TW).initialize(data)
            equipment.initialize(data, TW)
            TaskItems.load(TW).initialize(data)
            data['base'].setdefault('exp', TW.level_start(data['base']['level']))
            data.setdefault('jingmai_data', empty_plans())
            growth.initialize(data, TW)
            data['team'] = empty_team()
            data.setdefault('instance_data', default_instance_data())
            drop = data.setdefault('drop_ascrip_data', {'refresh_ts': 0, 'num_map': {}})
            drop.setdefault('refresh_ts', daily_reset_ts(MONDAY))
            drop.setdefault('num_map', {})
            data.setdefault('votes', {})
            data.setdefault('roll_votes', {})
            recovery.advance(data, TW, recovery.wall_ms(), login=True)
            qinggong.initialize(data, TW, time.time())
            mounts.initialize(data, TW, char.spaceno, int(time.time()))
            sync.initialize(data, TW)
            validate_live(data, SCHEMA)

        state = await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data,
                                              post_restore=restore, migrations=MIGRATIONS)
        sent = []
        entity = Entity('Avatar', char.id, guid)

        async def reply(name, *args):
            entity.rpc(name, *args)                      # must be encodable
            sent.append((name, deepcopy(args)))

        async def send(method, payload):
            self.assertEqual(method, GATE_CLIENT['set_space_data'])
            message = pb.SpaceData.FromString(payload)
            key = decode(message.key)
            key = key.decode() if type(key) is bytes else key
            if message.HasField('value'):
                sent.append(('space', key, decode(message.value)))
            else:
                sent.append(('space_del', key))

        session = SimpleNamespace(
            app=SimpleNamespace(world=self.world, gaps=self.world.app.gaps), entity=entity,
            char=char, state='IN_GAME', reply=reply, is_simulator=False,
            conn=SimpleNamespace(send=send, abort=lambda: None), log=lambda *a, **k: None)
        body = SimpleNamespace(level=state.snapshot_root('base', View.OWNER)['level'],
                               spaceno=74, position=(1.0, 2.0, 3.0), yaw=0.5)
        actor = SimpleNamespace(guid=guid, entity=entity, body=body, properties=state,
                                sync=lambda *a, **k: None)
        player = SimpleNamespace(session=session, actor=actor, pending=False,
                                 lock=asyncio.Lock(), sent=sent)
        self.world.players[guid] = player
        return player

    # helpers ---------------------------------------------------------------
    def read(self, player, name=ROOT):
        return player.actor.properties.snapshot_root(name, View.STORE)

    def store(self, player):
        return player.actor.properties.snapshot(View.STORE)

    def tasks(self, player):
        return {key: row for key, row in self.read(player, 'tasks_data').items()
                if key != 'current_task_id'}

    async def edit(self, player, change):
        async with player.lock:
            def mutate(state):
                change(state)
                return b'test'
            await self.world.change_locked(player, f'test:{new_id().hex()}', mutate)

    async def call(self, player, name, *args):
        start = len(player.sent)
        await service.request(player.session, name, args)
        return player.sent[start:]

    async def event(self, player, name, *args):
        """The single piaomiaolu_do_event answering one request."""
        events = [item[1][0] for item in await self.call(player, name, *args)
                  if item[0] == 'piaomiaolu_do_event']
        self.assertEqual(len(events), 1)
        return events[0]

    def events(self, player):
        return [item[1][0] for item in player.sent if item[0] == 'piaomiaolu_do_event']

    def space(self, player, key=None):
        rows = [(item[1], item[2]) for item in player.sent if item[0] == 'space']
        return rows if key is None else [value for name, value in rows if name == key]

    async def tick(self, seconds=0.0):
        self.world.now += seconds
        await self.manager.tick()

    async def enter(self, player, scene):
        await self.manager.enter_space(player.session, scene)
        self.assertEqual(player.actor.body.spaceno, scene)
        player.pending = False
        await self.tick()
        return self.manager.instance_for_player(player)

    async def leave(self, player):
        self.assertTrue(await self.manager.exit_player(player.session))
        player.pending = False

    def kill(self, run):
        for actor in list(run.monsters.values()):
            if actor.body.died is None:
                actor.body.attrs['HP'] = 0
                actor.body.died = self.world.now
                self.manager.notify_monster_dead(run, actor)

    async def finish(self, run):
        for _ in range(12):
            if run.finished:
                return
            self.kill(run)
            await self.tick(5)
        self.fail('scripted run never finished')

    async def clear(self, player, idx):
        self.assertEqual((await self.event(player, 'piaomiaolu_add_ins', idx))['errcode'], 1)
        run = await self.enter(player, service.CHAPTERS[idx // 100][idx % 100][1])
        await self.finish(run)
        self.assertTrue(run.settled)
        await self.leave(player)
        return run


class Contract(unittest.TestCase):
    def test_rules_and_entrance_chain_come_from_the_tables(self):
        rules = service.load_rules(TW)
        self.assertEqual((rules.open_level, rules.max_level), (61, 108))
        self.assertEqual((rules.rewarded_per_day, rules.runs_per_week), (2, 5))
        self.assertEqual(rules.chapters[1].first_rewards, (47100, 47101, 47102))
        self.assertEqual(rules.chapters[1].repeat_rewards, (47201, 47202, 47203))
        self.assertEqual(rules.chapters[1].boss_reward, 47103)
        self.assertEqual((sum(rules.chapters[1].fragments), sum(rules.chapters[1].chips)), (6, 6))
        self.assertEqual((rules.boss_levels[1], rules.boss_levels[2]), (50, 70))
        self.assertEqual(len(service.SCENE_TASKS), 25)
        self.assertEqual(set(rules.chapters), {1, 2, 3, 4})
        self.assertEqual(service.SCENE_TASKS[7112], 9011)
        self.assertNotIn(8007, [row['monster_no'] for row in TW.rows['spaces.s7001.monster'].values()])
        self.assertEqual(TW.get('spaces.s7001.monster', 1)['monster_no'], 8006)
        # Task numbers are level 109 scenes and must never be entered as maps.
        self.assertFalse(Instances(None).supported(9001))

    def test_monster_level_follows_the_scene_row(self):
        adjusted, fixed = TW.get('scene_info', 7103), TW.get('scene_info', 7001)
        self.assertEqual([monster_level(7103, adjusted, n) for n in (20, 45, 90)], [30, 45, 61])
        self.assertEqual(monster_level(7001, fixed, 61), 74)

    def test_repeat_rows_pay_no_unconditional_exp_and_gate_extras_by_level(self):
        for number in (47201, 47202, 47203):
            self.assertNotIn('exp', service.roll(TW, number, 108))
        with self.assertRaises(ValueError):
            service.roll(TW, 47201, 120)

    def test_client_methods_are_registered_with_the_archive_catalog(self):
        routes = Registry(load_rpc_names(rpc_tool.INSTALLED),
                          catalog=RpcCatalog.load(rpc_tool.EXPORT)).current.by_name
        for name, (index, arity) in C2S.items():
            self.assertEqual(rpc_index.calculate_rpc_index(name), index)
            self.assertEqual(routes[name].signatures, {(arity, 0)})
            self.assertEqual(routes[name].requires, 'catalog')
        self.assertEqual(rpc_index.calculate_rpc_index('piaomiaolu_do_event'), 220542245)
        self.assertNotIn('piaomiaolu_do_event', routes)

    def test_restore_adds_defaults_without_touching_progress(self):
        data = {ROOT: {'fragment': 4, 'ins_finish_before': {100: 7}}}
        sync.initialize(data, TW)
        self.assertEqual((data[ROOT]['fragment'], data[ROOT]['ins_finish_before']), (4, {100: 7}))
        self.assertEqual((data[ROOT]['boss_idx'], data[ROOT]['max_ins_avail']), (1, 100))


class Requests(Case):
    async def test_only_the_task_owner_sees_the_instance_guide(self):
        owner = await self.character()
        other = await self.character(number=2)
        owner.actor.body.spaceno = other.actor.body.spaceno = 5
        await self.event(owner, 'piaomiaolu_add_ins', 100)
        guide = self.manager.task_entrance(owner, 5)
        self.assertEqual((guide.entity.kind, guide.template), ('Npc', 409007))
        self.assertEqual(guide.body.position, TW.get('tasks', 9008)['task_npc_pos'])
        self.assertEqual(guide.properties.snapshot(View.OBSERVER)['No'], 409007)
        self.assertIs(self.manager.task_entrance(owner, 5), guide)
        self.assertIsNone(self.manager.task_entrance(other, 5))
        self.assertIsNone(self.manager.task_entrance(owner, 7))
        tid = self.read(owner)['task_ins_id']
        await self.edit(owner, lambda state: service.fail_task(state, 9008, tid))
        self.assertIsNone(self.manager.task_entrance(owner, 5))

    async def test_level_60_is_refused_and_61_accepts_with_properties_first(self):
        low = await self.character(level=60)
        self.assertEqual(await self.event(low, 'piaomiaolu_add_ins', 100),
                         {'event': 2, 'errcode': 14, 'data': {}})
        self.assertEqual(self.tasks(low), {})
        player = await self.character(level=61, number=2)
        sent = await self.call(player, 'piaomiaolu_add_ins', 100)
        self.assertEqual([item[0] for item in sent], ['flush', 'piaomiaolu_do_event'])
        self.assertEqual(sent[1][1][0], {'event': 2, 'errcode': 1, 'data': {'task_ins': 100}})
        root = self.read(player)
        (tid, task), = self.tasks(player).items()
        self.assertEqual((root['task_ins'], root['task_ins_id']), (100, tid))
        self.assertEqual(task, {'ID': tid, 'No': 9008, 'state': 3})
        # The client may track this task; the story rules must still accept the commit.
        await self.edit(player, lambda state: state['tasks_data'].update(current_task_id=tid))
        self.assertEqual(self.read(player, 'tasks_data')['current_task_id'], tid)

    async def test_legacy_first_chapter_flag_does_not_allow_sweep(self):
        player = await self.character(level=100)
        await self.edit(player, lambda d: d[ROOT].update(
            boss_idx=2, max_ins_avail=200, all_boss_finished=True))
        self.assertEqual(await self.call(player, 'piaomiaolu_sao_dang'), [])
        await self.event(player, 'piaomiaolu_get_ins')
        self.assertFalse(self.read(player)['all_boss_finished'])
        self.assertEqual(self.read(player)['max_ins_avail'], 200)

    async def test_missing_scene_tables_leave_no_accepted_task_or_charged_chip(self):
        player = await self.character(level=100)
        await self.edit(player, lambda d: d[ROOT].update(boss_idx=2, max_ins_avail=200))
        tables = ('piaomiaolu_boss', 'piaomiaolu_config', 'play_index', 'tasks', 'npcs', 'scene_info')
        self.world.tw = TwData({key: TW.rows[key] for key in tables})
        before = self.store(player)
        event = await self.event(player, 'piaomiaolu_add_ins', 200)
        self.assertEqual(event['errcode'], service.ERR_INS_UNABLE)
        self.assertEqual(self.store(player), before)
        self.world.tw = TW
        await self.edit(player, lambda d: d[ROOT].update(chip=6))
        self.world.tw = TwData({key: TW.rows[key] for key in tables})
        before = self.store(player)
        event = await self.event(player, 'piaomiaolu_challenge_boss')
        self.assertEqual(event['errcode'], service.ERR_INS_UNABLE)
        self.assertEqual(self.store(player), before)

    async def test_order_indices_and_empty_pockets(self):
        player = await self.character()

        async def code(name, *args):
            return (await self.event(player, name, *args))['errcode']

        self.assertEqual(await code('piaomiaolu_add_ins', 101), 5)     # locked stage
        self.assertEqual(await code('piaomiaolu_add_ins', 103), 2)
        self.assertEqual(await code('piaomiaolu_add_ins', 200), 14)    # chapter two is level 70
        self.assertEqual(await code('piaomiaolu_add_ins', 'x'), 2)
        self.assertEqual(await code('piaomiaolu_exchange_chip'), 7)
        self.assertEqual(await code('piaomiaolu_challenge_boss'), 7)
        self.assertEqual(await code('piaomiaolu_add_ins', 100), 1)
        self.assertEqual(await code('piaomiaolu_add_ins', 100), 11)
        self.assertEqual(await self.event(player, 'piaomiaolu_get_ins'),
                         {'event': 1, 'errcode': 1, 'data': {}})
        # The client shows success for any E_SHAO_DANG, so refusals stay silent.
        self.assertEqual(await self.call(player, 'piaomiaolu_sao_dang'), [])
        self.assertEqual(await self.call(player, 'rpc_piaomiaolu_send_a_key_message'), [])
        self.assertEqual(len(self.world.gaps), 2)

    async def test_entry_needs_the_matching_accepted_task(self):
        player = await self.character()
        await self.manager.enter_space(player.session, 7103)
        self.assertEqual(player.sent[-1], ('rpc_enter_space_back', (7103, 10400, {})))
        await self.event(player, 'piaomiaolu_add_ins', 100)
        for scene in (7102, 7002, 7001):
            await self.manager.enter_space(player.session, scene)
            self.assertEqual(player.sent[-1], ('rpc_enter_space_back', (scene, 10400, {})))
        self.assertEqual(self.world.visits.log, [])

    async def test_a_failed_commit_leaves_nothing_behind(self):
        player = await self.character()
        before = self.store(player)
        self.world.refuse_commits = True
        with self.assertRaises(ValueError):
            await service.request(player.session, 'piaomiaolu_add_ins', (100,))
        self.assertEqual(self.store(player), before)
        self.assertEqual(self.events(player), [])
        self.world.refuse_commits = False
        again = await self.login(player.session.char, guid=1)
        self.assertEqual(self.store(again)[ROOT], before[ROOT])
        self.assertEqual(self.tasks(again), {})


class Runs(Case):
    async def test_script_releases_waves_and_settles_the_first_clear_once(self):
        player = await self.character()
        await self.event(player, 'piaomiaolu_add_ins', 100)
        before = self.store(player)
        run = await self.enter(player, 7103)
        self.assertEqual(self.space(player, 'quest_no'), [1, 2])
        self.assertEqual(sorted(a.placement for a in run.monsters.values()), [1, 2, 3])
        self.assertEqual(self.space(player, 'monster_target')[-1], {8013: [0, 2], 8015: [0, 1]})
        self.assertEqual(self.manager.candidates_for(player), run.monsters)
        self.kill(run)
        await self.tick(1)
        self.assertEqual(self.space(player, 'quest_no'), [1, 2, 3])
        self.assertEqual(len(run.monsters), 9)
        self.assertIn({8013: [2, 2], 8015: [1, 1]}, self.space(player, 'monster_target'))
        self.assertFalse(run.finished)
        await self.finish(run)
        self.assertEqual(self.space(player, 'quest_no'), [1, 2, 3, 4])
        self.assertTrue(self.space(player, 'space_events_9'))

        state = self.store(player)
        root = state[ROOT]
        self.assertEqual((root['fragment'], root['max_ins_avail']), (1, 101))
        self.assertEqual((root['task_ins'], root['task_ins_id']), (0, ''))
        self.assertEqual(set(root['ins_finish_before']), {100})
        self.assertEqual(set(root['ins_finish_today']), {100})
        self.assertEqual(self.tasks(player), {})
        self.assertGreater(state['base']['exp'], before['base']['exp'])
        numbers = {row['No'] for key, row in state[NORMAL_BAG].items() if key != 'capacity'}
        self.assertTrue({339329, 310001, 302003, 324001} <= numbers)
        self.assertEqual(self.events(player)[-2:], [
            {'event': 4, 'errcode': 1, 'data': {'num': 1, 'task_ins': 100}},
            {'event': 6, 'errcode': 1, 'data': {'task_ins': 100}}])
        await self.tick(5)
        await self.tick(5)
        self.assertEqual(self.store(player), state)
        again = await self.login(player.session.char, guid=1)
        self.assertEqual(self.store(again)[ROOT], root)
        self.assertEqual(self.store(again)[NORMAL_BAG], state[NORMAL_BAG])

    async def test_other_runs_monsters_and_living_monsters_never_count(self):
        first, second = await self.character(), await self.character(number=2)
        for player in (first, second):
            await self.event(player, 'piaomiaolu_add_ins', 100)
        mine, theirs = await self.enter(first, 7103), await self.enter(second, 7103)
        self.assertNotEqual(mine.space_id, theirs.space_id)
        self.assertFalse(set(mine.monsters) & set(theirs.monsters))
        for actor in theirs.monsters.values():
            actor.body.died = self.world.now
            self.manager.notify_monster_dead(mine, actor)       # forged owner
        for actor in mine.monsters.values():
            self.manager.notify_monster_dead(mine, actor)       # still alive
        self.assertEqual(mine.killed, set())
        await self.tick(1)
        self.assertEqual(len(mine.monsters), 3)
        self.assertEqual(self.read(first)['fragment'], 0)

    async def test_disconnect_resumes_the_same_run(self):
        player = await self.character()
        await self.event(player, 'piaomiaolu_add_ins', 100)
        run = await self.enter(player, 7103)
        self.kill(run)
        await self.tick(1)
        self.manager.on_player_offline(player)
        del self.world.players[1]
        await self.tick(100)
        back = await self.login(player.session.char, guid=1)
        await self.tick(1)
        self.assertEqual(self.tasks(back)[run.tid]['state'], 3)     # no failure at home
        resumed = await self.enter(back, 7103)
        self.assertIs(resumed, run)
        self.assertEqual(self.world.visits.space_id, run.space_id)
        self.assertEqual(self.space(back, 'quest_no'), [3])
        self.assertEqual(len(self.space(back, 'monster_target')), 1)
        await self.finish(run)
        self.assertEqual(self.read(back)['fragment'], 1)

    async def test_expiry_while_away_costs_nothing(self):
        player = await self.character()
        await self.event(player, 'piaomiaolu_add_ins', 100)
        run = await self.enter(player, 7103)
        self.manager.on_player_offline(player)
        player.actor.body.spaceno = 74
        await self.tick(601)
        self.assertEqual(self.manager.runs, {})
        self.assertEqual(self.tasks(player)[run.tid]['state'], 3)
        self.assertIsNot(await self.enter(player, 7103), run)

    async def test_leaving_or_running_out_of_time_fails_the_task_only(self):
        player = await self.character()
        await self.event(player, 'piaomiaolu_add_ins', 100)
        run = await self.enter(player, 7103)
        await self.leave(player)
        self.assertEqual(player.actor.body.spaceno, 74)
        self.assertEqual(self.tasks(player)[run.tid]['state'], 7)
        self.assertEqual((self.read(player)['task_ins'], self.read(player)['fragment']), (0, 0))
        self.assertFalse(await self.manager.exit_player(player.session))

        await self.event(player, 'piaomiaolu_add_ins', 100)
        (tid, task), = self.tasks(player).items()                  # the failed one is replaced
        self.assertNotEqual(tid, run.tid)
        await self.enter(player, 7103)
        await self.tick(601)
        self.assertEqual(self.tasks(player)[tid]['state'], 7)
        self.assertEqual(self.world.visits.log[-1], (74, 'piaomiaolu_timeout'))
        self.assertEqual(self.manager.runs, {})

    async def test_a_run_created_from_inside_its_scene_still_leaves(self):
        player = await self.character()
        await self.event(player, 'piaomiaolu_add_ins', 100)
        player.actor.body.spaceno = 7103                 # no remembered home, as after a restart
        await self.enter(player, 7103)
        await self.leave(player)
        self.assertEqual(player.actor.body.spaceno, 74)

    async def test_full_chapter_exchanges_six_chips_and_beats_the_boss_once(self):
        player = await self.character()
        for idx in (100, 101, 102):
            await self.clear(player, idx)
        self.assertEqual((self.read(player)['fragment'], self.read(player)['max_ins_avail']), (6, 102))
        for chip in range(1, 7):
            self.assertEqual((await self.event(player, 'piaomiaolu_exchange_chip'))['errcode'], 1)
            self.assertEqual(self.read(player)['chip'], chip)
        self.assertEqual((await self.event(player, 'piaomiaolu_exchange_chip'))['errcode'], 6)
        self.assertEqual((await self.event(player, 'piaomiaolu_challenge_boss'))['errcode'], 1)
        self.assertEqual((await self.event(player, 'piaomiaolu_challenge_boss'))['errcode'], 12)

        lost = await self.enter(player, 7001)                      # a loss keeps the chips
        await self.leave(player)
        self.assertEqual(self.events(player)[-1], {'event': 7, 'errcode': 1, 'data': {}})
        self.assertEqual((self.read(player)['chip'], self.read(player)['task_boss_id']), (6, ''))
        self.assertEqual(self.tasks(player)[lost.tid]['state'], 7)

        await self.event(player, 'piaomiaolu_challenge_boss')
        run = await self.enter(player, 7001)
        self.assertEqual(run.monsters, {})
        await self.tick(1)                                          # 0.5 s opening delay
        self.assertEqual([a.template for a in run.monsters.values()], [8006])
        self.assertEqual(self.space(player, 'space_events_3')[-1], {'No': 7002, 'id': 3})
        before = self.store(player)
        self.kill(run)
        await self.tick(0)
        self.assertFalse(run.finished)                              # event 2 waits 2 s
        await self.tick(3)
        self.assertTrue(run.settled)
        state = self.store(player)
        root = state[ROOT]
        self.assertEqual((root['boss_idx'], root['chip'], root['task_boss_id']), (2, 0, ''))
        self.assertEqual(root['max_ins_avail'], 200)
        self.assertGreater(state['base']['exp'], before['base']['exp'])
        self.assertIn(339332, {row['No'] for key, row in state[NORMAL_BAG].items()
                               if key != 'capacity'})
        self.assertEqual(self.events(player)[-1], {'event': 7, 'errcode': 1, 'data': {}})
        await self.leave(player)
        self.assertFalse(root['all_boss_finished'])
        self.assertEqual((await self.event(player, 'piaomiaolu_challenge_boss'))['errcode'], 10)
        self.assertEqual((await self.event(player, 'piaomiaolu_exchange_chip'))['errcode'], 7)

    async def test_a_new_week_pays_one_repeat_award_per_stage_and_no_fragment(self):
        player = await self.character()
        self.world.now = local(2026, 3, 1, 12)                     # Sunday
        for idx in (100, 101, 102):
            await self.clear(player, idx)
        self.world.now = local(2026, 3, 2, 4)                      # still the old week
        self.assertEqual((await self.event(player, 'piaomiaolu_add_ins', 100))['errcode'], 3)
        self.world.now = local(2026, 3, 2, 6)
        await self.event(player, 'piaomiaolu_get_ins')
        self.assertEqual(self.read(player)['ins_finish_today'], {})
        self.assertEqual(set(self.read(player)['ins_finish_before']), {100, 101, 102})

        first_clear = dict(self.read(player)['ins_finish_before'])
        for idx, row in ((100, 47201), (101, 47202), (102, 47203)):
            before = self.store(player)
            await self.clear(player, idx)
            after = self.store(player)
            paid = TW.get('rewards', row)
            self.assertEqual(after['base']['exp'], before['base']['exp'])   # exp_id curve absent
            for key in ('gold', 'silver'):
                self.assertEqual(after['base'].get(key, 0) - before['base'].get(key, 0), paid[key][0])
            held = lambda state: sum(item['wrap_count'] for key, item in state[NORMAL_BAG].items()
                                     if key != 'capacity' and item['No'] == 310001)
            self.assertEqual(held(after) - held(before), 3)
            self.assertEqual(after[ROOT]['fragment'], 6)
            self.assertEqual((await self.event(player, 'piaomiaolu_add_ins', idx))['errcode'], 3)
        self.assertEqual(self.read(player)['ins_finish_before'], first_clear)
        self.assertEqual(set(self.read(player)['ins_finish_today']), {100, 101, 102})

    async def test_repeat_rules_follow_level_and_the_five_weekly_runs(self):
        rules = service.load_rules(TW)
        now = local(2026, 3, 9, 6)
        root = dict(sync.defaults(), ins_finish_before={100: 1}, max_ins_avail=102)

        def state(level, done=()):
            return {'base': {'level': level},
                    ROOT: dict(root, ins_finish_today={key: now for key in done})}

        self.assertEqual(service.owed(rules, state(108), 9008, 100, now), (47201, 0))
        self.assertEqual(service.owed(rules, state(109), 9008, 100, now), (None, 0))
        self.assertEqual(service.owed(rules, state(108, [100]), 9008, 100, now), (None, 0))
        self.assertEqual(service.owed(rules, state(108, range(1, 6)), 9008, 100, now), (None, 0))
        self.assertEqual(service.owed(rules, state(109), 9006, 101, now), (47101, rules.chapters[1].fragments[1]))

        fresh = state(109)[ROOT]
        self.assertEqual(service.accept_error(rules, fresh, 109, 100, now), service.ERR_LEVEL_LIMIT)
        self.assertEqual(service.accept_error(rules, fresh, 108, 100, now), service.ERR_OK)
        self.assertEqual(service.accept_error(rules, fresh, 109, 101, now), service.ERR_OK)

    async def test_full_bag_keeps_the_finished_run_until_there_is_room(self):
        player = await self.character()

        def stuff(state):
            bag = state[NORMAL_BAG]
            size = bag.get('capacity') or 0
            if not size:
                NormalItems.load(TW).initialize(state)
                bag = state[NORMAL_BAG]
                size = bag['capacity']
            for index in range(1, size + 1):
                bag[f'{index:024x}'] = dict(No=201043, wrap_count=1, index=index)

        await self.edit(player, stuff)
        await self.event(player, 'piaomiaolu_add_ins', 100)
        run = await self.enter(player, 7103)
        before = self.store(player)
        await self.finish(run)
        self.assertFalse(run.settled)
        self.assertEqual(self.store(player), before)                # nothing half paid
        await self.tick(6)
        self.assertEqual(len(self.world.errors), 1)                 # logged once
        await self.tick(700)                                        # past expiry: no failure
        self.assertEqual(self.tasks(player)[run.tid]['state'], 3)
        await self.leave(player)
        self.assertEqual(self.tasks(player)[run.tid]['state'], 3)

        def empty(state):
            state[NORMAL_BAG] = {'capacity': state[NORMAL_BAG]['capacity']}

        await self.edit(player, empty)
        await self.tick(6)
        self.assertEqual(self.read(player)['fragment'], 1)
        self.assertEqual(self.tasks(player), {})
        self.assertEqual(self.manager.runs, {})


if __name__ == '__main__':
    unittest.main()
