"""P4-A sect founding, buildings and stage tasks. server-only draft.

Ids, costs, times and rewards are TW 63.1.1.79 rows. Two things are test fixtures and are not
claims about the game: disciples 1001-1004 (real zongmen_card ids, but recruitment has no P4-A
RPC, so they are written straight into storage) and the diamonds used for a paid rename.

The loopback tests wire the three controller-owned points on their own temporary server instance
only (see wire_like_controller). No module is patched.
"""
import asyncio
from dataclasses import replace
import sqlite3
import time
import unittest

from generated import common_pb2 as pb
from hjyy.entities.avatar_members.registry import Method
from hjyy.services import zongmen, zongmen_buildings as buildings, zongmen_tasks as tasks
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.storage import zongmen as store
from hjyy.sync.live import CATALOG, FieldError, validate_live
from hjyy.sync.schema import Rule, View
from hjyy.sync.zongmen import (OBJ, ROOT, ROOTS, TASK_FIELD, TASK_FIELDS, disciple_levels,
                              initialize)
from tests.e2e.world_case import WorldCase
from tests.simulator.protocol import apply_area_updates, read_prop

NOW = 1_800_000_000
NAME, OTHER_NAME = '大梦宗', '清风阁'
FIXTURES = (1001, 1002, 1003, 1004)
# Phase 1 of zongmen_tasks_phase: disciple jobs on buildings 4, 5, 6, 7 and three upgrades.
JOB_BUILDINGS = dict(zip((4, 6, 5, 7), FIXTURES))
UPGRADES = (6, 5, 7)
FIRST_PHASE = tuple(range(9300, 9307))
EGG, TOKEN = 3171046, 3171064  # hero invitations in rewards[114108] and rewards[50737]


def extended(schema=CATALOG):
    """CATALOG plus exactly what sync/zongmen.py asks the controller to declare."""
    bag = schema.children['tasks_data']
    item = replace(bag.item, children={**bag.item.children, **TASK_FIELDS})
    return replace(schema, children={**schema.children, **ROOTS,
                                     'tasks_data': replace(bag, item=item)})


def instance_of(state, number):
    return next(tid for tid, item in state['tasks_data'].items()
                if tid != 'current_task_id' and item['No'] == number)


def held(state, stuff):
    return sum(item['wrap_count'] for _, item in item_entries(state[NORMAL_BAG])
               if item['No'] == stuff)


class ZongmenRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def character(self, level=64):
        state = dict(base=dict(level=level, diamond=0, free_diamond=0), tasks_data={})
        self.items.initialize(state)
        return state

    def create(self, state, name=NAME):
        zid, space_id = zongmen.new_ids()
        return zongmen.create(state, self.tw, name, hostnum=1, owner_name='踏青', now=NOW,
                              zid=zid, space_id=space_id, normal_items=self.items)

    def founded(self, disciples=()):
        state = self.character()
        self.create(state)
        for number in disciples:
            state[OBJ]['disciples'][number] = {'level': 1}
        state[ROOT]['zongmen_disciple'] = disciple_levels(state[OBJ])
        return state

    def refused(self, code, function, *args, reason=None):
        with self.assertRaises(buildings.Refused) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code, caught.exception.reason)
        if reason:
            self.assertEqual(caught.exception.reason, reason)

    def finish_phase_one(self, state):
        for no in UPGRADES:
            buildings.upgrade(state, self.tw, no, 1, NOW)
        self.assertEqual(buildings.finalize(state, self.tw, NOW + 6), [5, 6, 7])
        for no, disciple in JOB_BUILDINGS.items():
            buildings.add_work(state, self.tw, no, disciple, 4, NOW + 6)
        tasks.mark(state, self.tw)

    def test_level_63_is_refused_and_64_founds_with_table_rows(self):
        self.assertEqual(zongmen.opening_level(self.tw), 64)
        self.assertEqual(self.tw.rows['gameplay_opening_rule'][146]['level'], 64)
        state = self.character(63)
        self.refused(209800, self.create, state)
        self.assertEqual(state[OBJ], {})
        state = self.character(64)
        result = self.create(state)
        obj = state[OBJ]
        self.assertEqual(obj['stock'],
                         {3031: 10000, 3028: 1000, 3029: 1000, 3030: 1000, 3027: 1000})
        self.assertEqual((held(state, EGG), held(state, TOKEN)), (10, 3))
        self.assertEqual({no: b['level'] for no, b in obj['buildings'].items()}, {1: 1, 4: 1})
        self.assertEqual(state[ROOT]['zongmen_building'], {1: 1, 4: 1})
        self.assertEqual((state[ROOT]['has_zongmen'], state[ROOT]['zongmen_create_ts']), (1, NOW))
        self.assertEqual(tuple(number for _, number in result['offered']), FIRST_PHASE)
        self.assertTrue(all(state['tasks_data'][tid][TASK_FIELD] == []
                            for tid, _ in result['offered']))

    def test_name_rule_and_single_sect(self):
        for name, code in (('', 1001), ('一二三四五六七', 1001), ('abc', 209799), ('大 梦', 209799),
                           ('大梦。', 209799)):
            state = self.character()
            self.refused(code, self.create, state, name)
            self.assertEqual((state[OBJ], state['tasks_data']), ({}, {}), name)
        state = self.founded()
        self.refused(209798, self.create, state, OTHER_NAME)
        self.assertEqual(state[OBJ]['name'], NAME)
        self.assertEqual(held(state, EGG), 10)

    def test_full_bag_is_refused_before_anything_is_committed(self):
        state = self.character()
        for index in range(1, state[NORMAL_BAG]['capacity'] + 1):
            state[NORMAL_BAG][f'{index:024x}'] = {'No': EGG, 'wrap_count': 999, 'index': index}
        self.refused(None, self.create, state, reason='bag_full')

    def test_upgrade_time_cost_and_cancel_refund(self):
        state = self.founded()
        obj = state[OBJ]
        upgrade = lambda no, level, now=NOW: buildings.upgrade(state, self.tw, no, level, now)
        self.refused(209835, upgrade, 1, 1)
        self.refused(209834, upgrade, 5, 2)
        self.refused(260312, upgrade, 1, 2)  # 1_2 needs 4153 of 3028, only 1000 held.
        before = dict(obj['stock'])
        upgrade(5, 1)
        self.assertEqual(obj['stock'][3028], before[3028] - 923)
        self.assertEqual(obj['buildings'][5], {'level': 0, 'up_ing': 1, 'start_up_time': NOW})
        self.refused(209833, upgrade, 5, 1)
        self.assertEqual(buildings.finalize(state, self.tw, NOW + 5), [])
        self.assertNotIn(5, state[ROOT]['zongmen_building'])
        cancel = lambda no, level: buildings.cancel(state, self.tw, no, level)
        self.refused(209836, cancel, 5, 2)
        cancel(5, 1)
        self.assertEqual(obj['stock'][3028], before[3028] - 923 + 738)  # back_pro_consume
        self.refused(209836, cancel, 5, 1)
        upgrade(6, 1)
        self.assertEqual(buildings.finalize(state, self.tw, NOW + 6), [6])
        self.assertEqual(state[ROOT]['zongmen_building'], {1: 1, 4: 1, 6: 1})

    def test_refund_and_grants_stop_at_the_warehouse_limit(self):
        state = self.founded()
        buildings.upgrade(state, self.tw, 5, 1, NOW)
        limit = buildings.stock_limits(self.tw, state[OBJ])[3028]
        self.assertEqual(limit, 250000)
        state[OBJ]['stock'][3028] = limit - 1
        buildings.cancel(state, self.tw, 5, 1)
        self.assertEqual(state[OBJ]['stock'][3028], limit)

    def test_upgrade_slots_and_prerequisite(self):
        state = self.founded()
        upgrade = lambda no, level: buildings.upgrade(state, self.tw, no, level, NOW)
        state[OBJ]['stock'] = dict.fromkeys(state[OBJ]['stock'], 100000)
        self.refused(209834, upgrade, 2, 1)  # pro_limit ((1, 5),)
        for no in UPGRADES:
            upgrade(no, 1)
        stock = dict(state[OBJ]['stock'])
        self.refused(209837, upgrade, 1, 2)
        self.assertEqual(state[OBJ]['stock'], stock)
        self.refused(None, upgrade, 99, 1)
        self.refused(None, upgrade, b'5', 1)

    def test_work_assignment_limits_and_marks(self):
        state = self.founded(FIXTURES)
        add = lambda no, who, strength=4: buildings.add_work(state, self.tw, no, who, strength, NOW)
        self.refused(209849, add, 5, 1001)        # Not built.
        self.refused(209849, add, 1, 1001)        # The hall has no link_work.
        self.refused(209849, add, 4, 1005)        # Not owned.
        self.refused(209854, add, 4, 1001, 2)
        self.refused(209847, buildings.dec_work, state, self.tw, 4, 1001)
        add(4, 1001)
        self.assertEqual(state[OBJ]['buildings'][4]['worker'][1001],
                         {'job': 11, 's_t': NOW, 'strength': 4, 'unwork': 0})
        self.refused(209846, add, 4, 1001)
        self.refused(209848, add, 4, 1002)        # link_work_num of 4_1 is 1.
        self.assertEqual(tasks.mark(state, self.tw), [(instance_of(state, 9300), 9300)])
        buildings.change_strength(state, self.tw, 4, 1001, 7)
        self.assertEqual(state[OBJ]['buildings'][4]['worker'][1001]['strength'], 7)
        self.refused(209854, buildings.change_strength, state, self.tw, 4, 1001, 5)
        buildings.dec_work(state, self.tw, 4, 1001)
        tasks.mark(state, self.tw)
        self.assertEqual(state['tasks_data'][instance_of(state, 9300)][TASK_FIELD], [4])

    def test_stage_claims_reject_forgery_and_repeats_then_advance(self):
        state = self.founded(FIXTURES)
        claim = lambda tid: tasks.claim(state, self.tw, tid, self.items)
        batch = lambda types, stage: tasks.claim_batch(state, self.tw, types, stage, self.items)
        self.refused(209832, claim, instance_of(state, 9301), reason='condition_not_met')
        self.refused(209832, claim, 'ff' * 12, reason='unknown_task')
        self.refused(209832, batch, [8], 1, reason='nothing_to_claim')
        self.finish_phase_one(state)
        for number in FIRST_PHASE:
            marks = state['tasks_data'][instance_of(state, number)][TASK_FIELD]
            self.assertEqual(marks, [4] if number % 2 == 0 else [1, 2], number)
        stock = dict(state[OBJ]['stock'])
        first = instance_of(state, 9301)
        self.assertEqual(claim(first)['claimed'], [9301])
        self.assertEqual({k: state[OBJ]['stock'][k] - stock[k] for k in (3027, 3028, 3029, 3030)},
                         {3027: 3000, 3028: 0, 3029: 2000, 3030: 1000})
        self.refused(209832, claim, first, reason='unknown_task')
        self.refused(None, batch, [8], 2, reason='stale_stage')
        self.refused(None, batch, [1], 1, reason='invalid_request')
        for forged in ([8.0], [8, 8], [1, 8]):
            self.refused(None, batch, forged, 1, reason='invalid_request')
        result = batch([8], 1)
        self.assertEqual(result['claimed'], [9300, 9302, 9303, 9304, 9305, 9306])
        self.assertEqual(state[ROOT]['zongmen_finish_task'],
                         [9301, 9300, 9302, 9303, 9304, 9305, 9306])
        self.assertEqual(state[ROOT]['zongmen_task_finish_phase'], [1])
        self.assertEqual(held(state, EGG), 10 + 4 * 5)
        self.assertEqual(held(state, TOKEN), 3 + 2)  # finish_reward 50737
        phase_two = self.tw.rows['zongmen_tasks_phase'][2]['link_task_no']
        self.assertEqual(tuple(n for _, n in result['offered']), phase_two)
        self.assertEqual(sorted(i['No'] for i in state['tasks_data'].values()), sorted(phase_two))
        self.refused(None, batch, [8], 1, reason='stale_stage')

    def test_unprovable_tasks_and_the_gongfa_reward_never_pass(self):
        numbers = [n for p in tasks.phases(self.tw) for n in tasks.links(self.tw, p)]
        self.assertEqual(len(numbers), 133)
        rows = {n: self.tw.rows['tasks'][n] for n in numbers}
        self.assertTrue(all(tasks.is_stage_task(self.tw, n) for n in numbers))
        unprovable = [n for n, row in rows.items() if not tasks.complete(row, [1, 2, 4])]
        self.assertEqual(len(unprovable), 25)
        self.assertFalse(tasks.complete({'kaizong_icon': 1}, [1, 2, 4]))
        refused = {row['reward_hand'] for row in rows.values()
                   if tasks.parse_reward(self.tw, row['reward_hand']) is None}
        self.assertEqual(refused, {50813})
        self.assertEqual(rows[9371]['reward_hand'], 50813)

    def test_first_rename_is_free_then_costs_diamonds(self):
        state = self.founded()
        rename = lambda name, free: zongmen.rename(state, self.tw, name, free)
        self.refused(209801, rename, NAME, True)
        rename(OTHER_NAME, False)  # The server, not the client flag, decides it is free.
        self.assertEqual((state['base']['diamond'], state[OBJ]['free_modify_name_time']), (0, 1))
        state['base'].update(free_diamond=100, diamond=399)
        self.refused(21, rename, NAME, False)
        self.assertEqual((state['base']['free_diamond'], state['base']['diamond']), (100, 399))
        state['base']['diamond'] = 450
        self.refused(None, rename, NAME, True, reason='stale_free_flag')
        rename(NAME, False)
        self.assertEqual((state['base']['free_diamond'], state['base']['diamond']), (0, 50))
        self.assertEqual(state[OBJ]['name'], NAME)

    def test_controller_validation_accepts_only_current_provable_instances(self):
        state = self.founded()
        tid = instance_of(state, 9301)
        for key in list(state['tasks_data']):
            tasks.validate_instance(state, self.tw, key)

        def rejected(change):
            forged = {key: value for key, value in state.items() if key != 'tasks_data'}
            forged['tasks_data'] = {k: dict(v) for k, v in state['tasks_data'].items()}
            change(forged['tasks_data'])
            with self.assertRaises(FieldError):
                tasks.validate_instance(forged, self.tw, tid)

        rejected(lambda t: t[tid].update(No=9307))            # Phase 2 task in phase 1.
        rejected(lambda t: t[tid].update({TASK_FIELD: [4]}))  # A mark the row cannot have.
        rejected(lambda t: t[tid].update(state=2))
        rejected(lambda t: t.update({'aa' * 12: dict(t[tid], ID='aa' * 12)}))

    def test_persisted_view_drops_client_maps_and_initialize_restores_them(self):
        state = self.founded(FIXTURES[:1])
        document = Rule(dict, CATALOG.flags, children=ROOTS)
        roots = {key: state[key] for key in ROOTS}
        owner = document.project(roots, View.OWNER)
        self.assertEqual(set(owner), {ROOT})
        self.assertEqual(owner[ROOT]['zongmen_disciple'], {1001: {'level': 1}})
        self.assertEqual(document.project(roots, View.OBSERVER), {})
        saved = document.project(roots, View.STORE)
        self.assertEqual(saved[OBJ], state[OBJ])
        self.assertNotIn('zongmen_building', saved[ROOT])
        initialize(saved, self.tw)
        self.assertEqual(saved[ROOT], state[ROOT])

    def test_name_reservation_is_unique_and_moves_on_rename(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(store.SCHEMA)
        store.claim_name(db, 1, b'a', NAME)
        self.assertTrue(store.name_taken(db, 1, NAME, b'b'))
        self.assertFalse(store.name_taken(db, 1, NAME, b'a'))
        self.assertFalse(store.name_taken(db, 2, NAME, b'b'))
        with self.assertRaises(store.NameTaken):
            store.claim_name(db, 1, b'b', NAME)
        store.claim_name(db, 1, b'a', OTHER_NAME)
        store.claim_name(db, 1, b'b', NAME)
        self.assertEqual(db.execute('SELECT COUNT(*) FROM zongmen_names').fetchone()[0], 2)


class ZongmenRequests(WorldCase):
    # live.peer_creation accepts only the CATALOG object itself, so the instance-local extended
    # schema cannot be shown to peers. The controller edits CATALOG and is not affected.
    share = False

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def wire_like_controller(self):
        """What the controller adds in live.py, runtime.py, chapter.py and database.py."""
        server, world, schema = self.server, self.world, extended()
        await server.db.chat(lambda db: db.executescript(store.SCHEMA))
        load = server.db.load_properties

        def is_stage(item):
            return tasks.is_stage_task(world.tw, item['No'])

        def split(data):
            entries = data.get('tasks_data', {})
            return {tid: item for tid, item in entries.items()
                    if tid != 'current_task_id' and is_stage(item)}

        async def load_properties(entity, guid, _schema, version, defaults, *, post_restore=None,
                                  migrations=None):
            def restore(data):
                roots = {key: data.pop(key) for key in ROOTS if key in data}
                stage = split(data)
                for tid in stage:
                    del data['tasks_data'][tid]
                post_restore(data)
                data.update(roots)
                data.setdefault('tasks_data', {}).update(stage)
                initialize(data, world.tw)
                validate_live(data, schema)

            return await load(entity, guid, schema, version, defaults, post_restore=restore,
                              migrations=migrations)

        validate = world._validate_inventory

        def validate_inventory(state, session):
            stage = split(state)
            for tid in stage:
                tasks.validate_instance(state, world.tw, tid)
            rest = {k: v for k, v in state.get('tasks_data', {}).items() if k not in stage}
            validate({**state, 'tasks_data': rest}, session)

        server.db.load_properties = load_properties
        world._validate_inventory = validate_inventory

    async def until(self, client, name):
        """Apply this owner's property packets and collect RPCs up to `name`."""
        calls = []
        allowed = {9: pb.AoiGuid, 10: pb.AoiProp, 11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg}
        async with asyncio.timeout(5):
            while not calls or calls[-1][0] != name:
                index, msg = await client.receive(allowed)
                if index == 11 and msg.id == client.entity.id:
                    calls.append((msg.method.md5.decode(), read_prop(msg.param) or []))
                elif index == 10 and msg.guid == client.entity.guid:
                    apply_area_updates(client.properties, msg.props)
        return calls

    async def request(self, client, name, *args):
        await client.call(self.server.rpc_catalog.get(name).index, *args)
        await client.call('time_sync', time.time())
        return (await self.until(client, 'client_sync'))[:-1]

    async def building(self, client, name, *args):
        calls = await self.request(client, name, *args)
        data, = [values[0] for call, values in calls if call == 'back_zongmen_building']
        return data

    async def set_level(self, player, level):
        def change(state):
            state['base']['level'] = level
            state['base']['exp'] = self.world.tw.level_start(level)
            return b'fixture'

        async with player.lock:
            await self.world.change_locked(player, f'fixture-level-{level}', change)

    async def fixture(self, player, name, change):
        def apply(state):
            change(state)
            return b'fixture'

        async with player.lock:
            await self.world.change_locked(player, f'fixture-{name}', apply)
            await self.world.flush_owner(player)

    def stored(self, player, key):
        return player.actor.properties.snapshot_root(key, View.STORE)

    async def names(self):
        rows = await self.server.db.chat(lambda db: db.execute(
            'SELECT name FROM zongmen_names ORDER BY name').fetchall())
        return [row[0] for row in rows]

    def refusals(self, rpc, reason):
        return self.server.gaps.counts[('zongmen', rpc, reason)]

    def test_routes_match_the_rpc_catalog(self):
        from hjyy.diagnostics.rpc_catalog import RpcCatalog
        from hjyy.entities.avatar_members import imp_zongmen
        from hjyy.services.tw_export import EXPORT
        catalog = RpcCatalog.load(EXPORT)
        arities = {'create_zongmen': 1, 'change_name': 2, 'apply_enter_zongmen_space': 0,
                   'build_upgrade': 2, 'build_cancel_upgrade': 2, 'bd_add_disciple_work': 3,
                   'bd_dec_disciple_work': 3, 'bd_change_work_strength': 3}
        expected = {f'rpc_zongmen_{key}': n for key, n in arities.items()}
        expected.update(rpc_try_fetch_zongmen_task_reward=1,
                        rpc_batch_try_fetch_zongmen_task_reward=2)
        self.assertEqual({k: v.arity for k, v in imp_zongmen.ROUTES.items()},
                         {k: (n,) for k, n in expected.items()})
        for name, method in imp_zongmen.ROUTES.items():
            entry = catalog.get(name)
            self.assertIn('C2S', entry.directions, name)
            self.assertIsInstance(method, Method)
            self.assertEqual(method.requires, 'catalog')

    async def test_without_controller_wiring_nothing_is_committed(self):
        await self.start()
        async with self.client() as client:
            player = await self.enter(client, name=None)
            await self.set_level(player, 64)
            revision = player.actor.properties.revision
            zid, space_id = zongmen.new_ids()

            def change(state):
                zongmen.create(state, self.world.tw, NAME, hostnum=1, owner_name='踏青', now=NOW,
                               zid=zid, space_id=space_id, normal_items=self.world.normal_items)

            async with player.lock:
                with self.assertRaises(FieldError):
                    await zongmen.commit(self.world, player, change)
            self.assertEqual(player.actor.properties.revision, revision)
            self.assertFalse(player.actor.properties.has_root(OBJ))

    async def test_protocol_flow_concurrency_and_relogin(self):
        await self.start()
        await self.wire_like_controller()
        world = self.world
        async with self.client() as client, self.client() as rival:
            player = await self.enter(client)
            await self.until_ready(client)
            for level, code in ((None, 209800), (63, 209800)):
                if level:
                    await self.set_level(player, level)
                calls = dict(await self.request(client, 'rpc_zongmen_create_zongmen', NAME))
                self.assertEqual(calls['rpc_zongmen_create_zongmen_back'], [code, b'', {}])
            self.assertEqual(self.stored(player, OBJ), {})
            await self.set_level(player, 64)

            calls = await self.request(client, 'rpc_zongmen_create_zongmen', NAME)
            names = [name for name, _ in calls]
            self.assertEqual(names.count('task_event_from_server'), 7)
            self.assertEqual(names[-1], 'rpc_zongmen_create_zongmen_back')
            code, back_rpc, info = calls[-1][1]
            self.assertEqual((code, back_rpc), (0, b''))
            zid, raw = info['__cc_zid__'], info['__cc_zongmen__']
            self.assertEqual((len(zid), raw['zid'], raw['base']['name']), (16, zid, NAME.encode()))
            self.assertEqual(raw['buildings_info']['buildings_4'], {'level': 1})
            self.assertEqual(raw['buildings_info']['cangku']['stock'][3027], 1000)
            self.assertEqual(client.properties[ROOT]['has_zongmen'], 1)
            self.assertEqual(client.properties[ROOT]['zongmen_building'], {1: 1, 4: 1})
            self.assertNotIn(OBJ, client.properties)
            self.assertEqual(sorted(t['No'] for k, t in client.properties['tasks_data'].items()
                                    if k != 'current_task_id' and t['No'] in FIRST_PHASE),
                             list(FIRST_PHASE))

            calls = dict(await self.request(client, 'rpc_zongmen_create_zongmen', OTHER_NAME))
            self.assertEqual(calls['rpc_zongmen_create_zongmen_back'][0], 209798)

            second = await self.enter(rival, 2)
            await self.set_level(second, 64)
            calls = dict(await self.request(rival, 'rpc_zongmen_create_zongmen', NAME))
            self.assertEqual(calls['rpc_zongmen_create_zongmen_back'], [209801, b'', {}])
            self.assertEqual(self.stored(second, OBJ), {})
            self.assertEqual(await self.names(), [NAME])

            data = await self.building(client, 'rpc_zongmen_build_upgrade', 5, 1)
            self.assertEqual((data['err_code'], data['event']), (0, b'e_zongmen_build_upgrade'))
            self.assertEqual(data['data']['building_no'], 5)
            sent = data['data']['__cc_zongmen__']['buildings_info']
            self.assertEqual(sent['buildings_5']['up_ing'], 1)
            data = await self.building(client, 'rpc_zongmen_build_cancel_upgrade', 5, 1)
            self.assertEqual((data['err_code'], data['event']),
                             (0, b'e_zongmen_build_cancel_upgrade'))
            self.assertEqual(self.stored(player, OBJ)['stock'][3028], 1000 - 923 + 738)
            data = await self.building(client, 'rpc_zongmen_build_cancel_upgrade', 5, 1)
            self.assertEqual((data['err_code'], data['data']), (209836, None))
            await self.fixture(player, 'stock', lambda s: s[OBJ]['stock'].update({3028: 1000}))
            for no in UPGRADES:
                self.assertEqual((await self.building(
                    client, 'rpc_zongmen_build_upgrade', no, 1))['err_code'], 0)
            # The controller's world watch calls this; a later clock stands in for waiting 6 s.
            async with player.lock:
                await zongmen.tick_locked(world, player, int(time.time()) + 10)
            calls = await self.request(client, 'rpc_zongmen_build_upgrade', 99, 1)
            done = [v[0] for n, v in calls if n == 'back_zongmen_building']
            self.assertEqual([d['data']['building_no'] for d in done], [5, 6, 7])
            self.assertTrue(all(d['event'] == b'e_zongmen_build_upgrade_done' for d in done))
            self.assertEqual(self.refusals('rpc_zongmen_build_upgrade', 'unknown_building'), 1)
            self.assertEqual(client.properties[ROOT]['zongmen_building'],
                             {1: 1, 4: 1, 5: 1, 6: 1, 7: 1})

            data = await self.building(client, 'rpc_zongmen_bd_add_disciple_work', 4, 1001,
                                       {'strength': 4})
            self.assertEqual((data['err_code'], data['data']), (209849, None))  # No disciple yet.
            await self.fixture(player, 'disciples', lambda s: s[OBJ]['disciples'].update(
                {n: {'level': 1} for n in FIXTURES}))
            for no, disciple in JOB_BUILDINGS.items():
                data = await self.building(client, 'rpc_zongmen_bd_add_disciple_work', no,
                                           disciple, {'strength': 4})
                self.assertEqual((data['err_code'], data['data']['disciple_no'],
                                  data['data']['is_build_job']), (0, disciple, True))
            data = await self.building(client, 'rpc_zongmen_bd_change_work_strength', 4, 1001,
                                       {'strength': 6})
            self.assertEqual(data['event'], b'e_zongmen_build_work_change_stress')
            data = await self.building(client, 'rpc_zongmen_bd_dec_disciple_work', 4, 1001,
                                       {'strength': 6, 'is_change_work': True})
            self.assertEqual(data['paras']['paras'], {'strength': 6, 'is_change_work': True})

            await self.claim_concurrently(client, player)
            await self.rename(client, player)
            await self.visit(client, player)

        await self.wait_empty()
        async with self.client() as client:
            player = await self.enter(client)
            self.assertEqual(client.map_no, self.map_no)
            root = client.properties[ROOT]
            self.assertEqual(root['zongmen_task_finish_phase'], [1])
            self.assertEqual(sorted(root['zongmen_finish_task']), list(FIRST_PHASE))
            self.assertEqual(root['zongmen_building'], {1: 1, 4: 1, 5: 1, 6: 1, 7: 1})
            self.assertEqual(sorted(root['zongmen_disciple']), list(FIXTURES))
            offered = {t['No'] for k, t in client.properties['tasks_data'].items()
                       if k != 'current_task_id'}
            self.assertLessEqual(set(world.tw.rows['zongmen_tasks_phase'][2]['link_task_no']),
                                 offered)
            body = zongmen.player_info(world, player)
            self.assertEqual(body['__cc_zongmen__']['base']['name'], NAME)

    async def until_ready(self, client):
        await client.call('time_sync', time.time())
        await self.until(client, 'client_sync')
        self.map_no = client.map_no

    async def claim_concurrently(self, client, player):
        """A single claim and a batch claim for the same task, started together."""
        from hjyy.entities.avatar_members.imp_zongmen import ROUTES
        single = 'rpc_try_fetch_zongmen_task_reward'
        batch = 'rpc_batch_try_fetch_zongmen_task_reward'
        state = {'tasks_data': self.stored(player, 'tasks_data')}
        tid = instance_of(state, 9301)
        stock = self.stored(player, OBJ)['stock']
        await asyncio.gather(ROUTES[single].handler(player.session, single, [tid.encode()]),
                             ROUTES[batch].handler(player.session, batch, [[8], 1]))
        await client.call('time_sync', time.time())
        await self.until(client, 'client_sync')
        finished = self.stored(player, ROOT)['zongmen_finish_task']
        self.assertEqual(sorted(finished), list(FIRST_PHASE))
        after = self.stored(player, OBJ)['stock']
        self.assertEqual({k: after[k] - stock[k] for k in (3027, 3028, 3029, 3030)},
                         {3027: 5000, 3028: 5000, 3029: 4000, 3030: 5000})
        self.assertEqual(held({NORMAL_BAG: self.stored(player, NORMAL_BAG)}, EGG), 30)
        self.assertEqual(held({NORMAL_BAG: self.stored(player, NORMAL_BAG)}, TOKEN), 5)
        bag = self.stored(player, NORMAL_BAG)
        for name, args, reason in ((single, (tid,), 'unknown_task'),
                                   (batch, ([8], 1), 'stale_stage'),
                                   (single, ('ff' * 12,), 'unknown_task')):
            before = self.refusals(name, reason)
            self.assertEqual(await self.request(client, name, *args), [])
            self.assertEqual(self.refusals(name, reason), before + 1, reason)
        self.assertEqual(self.stored(player, NORMAL_BAG), bag)

    async def rename(self, client, player):
        calls = dict(await self.request(client, 'rpc_zongmen_change_name', OTHER_NAME, True))
        code, _, info = calls['rpc_zongmen_change_name_back']
        self.assertEqual((code, info['__cc_zongmen__']['base']['free_modify_name_time']), (0, 1))
        self.assertEqual(await self.names(), [OTHER_NAME])
        calls = dict(await self.request(client, 'rpc_zongmen_change_name', NAME, False))
        self.assertEqual(calls['rpc_zongmen_change_name_back'], [21, b'', {}])
        await self.fixture(player, 'diamonds', lambda s: s['base'].update(diamond=500))

        # A reservation that appears after the precheck must roll back the debit as well.
        def change(state):
            zongmen.rename(state, self.world.tw, NAME, False)

        await self.server.db.chat(lambda db: (db.execute(
            'INSERT INTO zongmen_names VALUES (?,?,?)',
            (self.config.server_id, NAME, b'someone-else')), db.commit()))
        revision = player.actor.properties.revision
        async with player.lock:
            with self.assertRaises(store.NameTaken):
                await zongmen.commit(
                    self.world, player, change, extra_commit=lambda db, entity, _:
                    store.claim_name(db, self.config.server_id, entity, NAME))
        self.assertEqual(player.actor.properties.revision, revision)
        self.assertEqual(self.stored(player, 'base')['diamond'], 500)
        self.assertEqual(self.stored(player, OBJ)['name'], OTHER_NAME)
        await self.server.db.chat(lambda db: (db.execute(
            'DELETE FROM zongmen_names WHERE name=?', (NAME,)), db.commit()))

        calls = dict(await self.request(client, 'rpc_zongmen_change_name', NAME, False))
        self.assertEqual(calls['rpc_zongmen_change_name_back'][0], 0)
        self.assertEqual(self.stored(player, 'base')['diamond'], 0)
        self.assertEqual(await self.names(), [NAME])

    async def visit(self, client, player):
        entry = self.server.rpc_catalog.get('rpc_zongmen_apply_enter_zongmen_space')
        await client.call(entry.index)
        calls = await self.until(client, 'on_teleport_in')
        map_no, space_id, xyz, _ = calls[-1][1]
        entrance = self.world.tw.rows['scene_info'][90292]
        self.assertEqual(player.actor.body.spaceno, 90292)
        self.assertEqual(map_no, 90292)
        self.assertEqual(len(space_id), 16)
        self.assertEqual([round(v, 2) for v in xyz],
                         [round(v, 2) for v in entrance['entrance']])
        self.assertEqual(player.session.char.spaceno, self.config.spaceno)


if __name__ == '__main__':
    unittest.main()
