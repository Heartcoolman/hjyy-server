"""P7-C identity_work (市井百业天赋) events and equip forging (作坊打造). server-only draft.

Rows are the locked TW 63.1.1.79 tables. Harness runs the real member handlers,
RPC codec, property schema and SQLite checkpoints with the composed schema.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_life_craft
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import equip_forge, equipment, identity_work
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import daily, p7_life_craft
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from hjyy.sync.tw_permissions import verify_permissions

TW = TwData.load()
RPCS = RpcCatalog.load(EXPORT)
SCHEMA = daily.with_bound_items(replace(CATALOG, children={**CATALOG.children, **p7_life_craft.ROOTS}))
GUID, ENTITY = 424245, b'p7c-iden-001'
HEX_ID = re.compile(rb'[0-9a-f]{24}')
FORGE_NO = 101160  # equip_forge[1].equip_list member
ATLAS, METAL, TABLE_NO, BOOK = 308002, 307001, 311001, 363002
S2C = ('identity_work_do_event', 'rpc_forge_equip_back')


def character(level=100, school=1, gold=36000, exp=0, new_identity=1):
    state = dict(base=dict(level=level, school=school, gold=gold, exp=exp),
                 normal_stuffs_data={'capacity': 40},
                 equip_stuffs_data={'capacity': 30},
                 equips_data={},
                 anqi_data={},
                 identity={'new_identity': new_identity})
    daily.initialize(state, TW)
    p7_life_craft.initialize(state, TW)
    return state


def count(state, number):
    return sum(item['wrap_count'] for _, item in item_entries(state[NORMAL_BAG])
               if item['No'] == number)


def put(state, number, amount=1, *, bind=0, slot=1):
    item = dict(No=number, wrap_count=amount, index=slot)
    if bind:
        item['bind'] = 1
    state[NORMAL_BAG][f'{slot:024x}'] = item


def put_elite(state, no, *, key=None, bind=0, cost_stuff_up=0, wrap_count=1, index=1):
    bag = state['elite_chef_stuffs_data']
    key = key or f'{index:024x}'
    bag[key] = dict(No=no, ID=key, index=index, bind=bind, wrap_count=wrap_count,
                    cost_stuff_up=cost_stuff_up, stuff_add_ts=0)
    return key


class FakeRng:
    def __init__(self, pick=0):
        self.pick, self.seen = pick, []

    def choices(self, population, weights=None):
        self.seen.append((list(population), list(weights) if weights is not None else None))
        return [population[self.pick]]


class Contract(unittest.TestCase):
    def test_identity_and_forge_routes_and_catalog_evidence(self):
        routes = Registry(catalog=RPCS).current.by_name
        expected = {'rpc_identity_work_talent_upgrade': 1, 'rpc_identity_work_talent_inlay': 2,
                    'rpc_identity_work_talent_inlay_off': 1,
                    'rpc_identity_work_talent_authenticate': 1,
                    'rpc_identity_work_talent_skill_activate': 1,
                    'rpc_identity_work_clean_read_point': 1, 'rpc_forge_equip': 4}
        for name, arity in expected.items():
            self.assertEqual(imp_life_craft.C2S[name], arity)
            method = routes[name]
            self.assertEqual((method.arity, method.requires), ((arity,), 'catalog'), name)
            evidence = RPCS.get(calculate_rpc_index(name))
            self.assertIn('C2S', evidence.directions)
            self.assertEqual(tuple(evidence.sampled_arities), ((arity, 0),), name)
        for name in S2C:
            self.assertEqual(RPCS.get(calculate_rpc_index(name)).directions, ('S2C',), name)
            self.assertNotIn(name, routes)

    def test_identity_work_roots_project_owner_and_store(self):
        verify_permissions(SCHEMA)
        state = character()
        state['identity_work']['talent'][1] = 5
        state['identity_work']['talent_skill'][1] = 1
        state['identity_work']['red_point'][1] = 1
        key = put_elite(state, 3188046, index=1)
        state['identity_work']['inlay'][2] = dict(
            No=3188050, ID='f' * 24, index=1, bind=0, wrap_count=1, cost_stuff_up=0,
            extra={'cost_stuff_up': 0})
        SCHEMA.validate(state)
        owner = SCHEMA.project(state, View.OWNER)
        stored = SCHEMA.project(state, View.STORE)
        self.assertEqual(owner['identity_work']['talent'], {1: 5})
        self.assertEqual(owner['identity_work']['talent_skill'], {1: 1})
        self.assertEqual(owner['identity_work']['inlay'][2]['extra'], {'cost_stuff_up': 0})
        self.assertEqual(owner['elite_chef_stuffs_data'][key]['No'], 3188046)
        self.assertNotIn('has_sync_to_homeworld', owner['elite_chef_stuffs_data'])
        self.assertIn('has_sync_to_homeworld', stored['elite_chef_stuffs_data'])
        self.assertEqual(stored['identity_work']['red_point'], {1: 1})
        self.assertFalse(set(p7_life_craft.ROOTS) & set(SCHEMA.project(state, View.OBSERVER)))

    def test_identity_work_table_facts(self):
        talents = TW.rows['identity_work_talent']
        self.assertEqual(len(talents), 20)
        self.assertEqual((talents[1]['stage_name'], talents[1]['level_up_limit'],
                          talents[1]['enhance_condition'], talents[1]['level_up_exp'],
                          talents[1]['level_up_token_exp'], talents[1]['level_up_stuff_id']),
                         (1, 10, 10, 5, 1, 3188044))
        self.assertNotIn('open_condition', talents[1])
        self.assertEqual(talents[2]['open_condition'], (1, 10))
        self.assertEqual((talents[11]['level_up_limit'], talents[11]['enhance_condition']), (15, 15))
        self.assertNotIn('open_condition', talents[11])
        self.assertEqual(talents[20]['open_condition'], (19, 15))
        upgrades = TW.rows['identity_work_upgrade']
        self.assertEqual(len(upgrades), 24)
        self.assertEqual((upgrades[1]['level_1'], upgrades[1]['level_10']), (36000, 264000))
        self.assertEqual((upgrades[4]['level_15'], upgrades[5]['level_1'],
                          upgrades[5]['level_10']), (1152000, 3, 19))
        self.assertEqual((upgrades[10]['level_1'], upgrades[24]['level_15']), (5, 353))
        inlay = TW.rows['identity_work_talent_inlay']
        self.assertEqual(len(inlay), 320)
        self.assertEqual(inlay['1_3188046']['enhance_buf'], 0.165)
        self.assertNotIn('1_3188045', inlay)
        auth = TW.rows['identity_work_authenticate']
        self.assertEqual(len(auth), 20)
        self.assertEqual(auth['3188045_1_0']['final_stuff_id'],
                         ((3188046, 5400), (3188050, 4000), (3188054, 400), (3188058, 200)))
        self.assertEqual(auth['3188045_1_1']['final_stuff_id'][0], (3188046, 5350))
        self.assertEqual(auth['3188045_2_0']['final_stuff_id'][0][0], 3188048)
        stuffs = TW.rows['identity_work_stuff']
        self.assertEqual(len(stuffs), 17)
        self.assertNotIn('stuff_up', stuffs[3188045])
        self.assertEqual((stuffs[3188046]['stuff_up'], stuffs[3188046]['hd_id']), (260, 1))
        skills = TW.rows['identity_work_talent_skill']
        self.assertEqual(len(skills), 4)
        self.assertEqual((skills[1]['stage_name'], skills[1]['stuff_id']), ((1, 50), (3188044, 30)))
        self.assertEqual((skills[4]['stage_name'], skills[4]['stuff_id']), ((4, 75), (3188044, 150)))
        stages = TW.rows['identity_work_stage_to_talent']
        self.assertEqual(len(stages), 4)
        self.assertEqual(stages[1]['id_list'], (1, 2, 3, 4, 5))
        self.assertEqual({stage: row['unlock_level']
                          for stage, row in TW.rows['identity_work_stage_ui_name'].items()},
                         {1: 30, 2: 90, 3: 110, 4: 140})

    def test_forge_table_facts(self):
        forge = TW.rows['equip_forge']
        self.assertEqual(list(forge), [1])
        listed = forge[1]['equip_list']
        self.assertEqual(len(listed), 396)
        self.assertIn(FORGE_NO, listed)
        self.assertNotIn(191011, listed)
        row = TW.rows['equips'][FORGE_NO]
        self.assertEqual((row['forge_cost'], row['forge_atlas_no'], row['forge_atlas_amount'],
                          row['forge_metal_no'], row['forge_metal_amount'],
                          row['forge_table_no'], row['forge_table_amount']),
                         (10000, 308002, 3, 307001, 10, 311001, 3))
        self.assertEqual(row['forge_special_no'][0], BOOK)
        self.assertEqual(row['forge_special_amount'][0], 1)
        self.assertEqual((row['level_require'], row['school_require'], row['subtype']), (70, 1, 1))
        self.assertEqual(sorted(TW.rows['equip_dazao_region']), list(range(1, 16)))
        self.assertEqual(TW.rows['stuff_config'][1]['initial_num'], 30)
        self.assertEqual(TW.rows['stuff_config'][2]['initial_num'], 40)
        self.assertEqual(TW.rows['stuff_config'][18]['initial_num'], 100)


class Talents(unittest.TestCase):
    def test_upgrade_pays_gold_and_stuff(self):
        state = character(level=100, gold=36000)
        put(state, 3188044, 3, slot=1)
        self.assertEqual(identity_work.upgrade_talent(state, TW, 1),
                         (0, 1, {'talent_id': 1, 'talent_level': 1}))
        self.assertEqual(state['base']['gold'], 0)
        self.assertEqual(count(state, 3188044), 0)
        self.assertEqual(state['identity_work']['talent'], {1: 1})
        SCHEMA.validate(state)

    def test_upgrade_second_level_cost_rises(self):
        state = character(gold=100000)
        state['identity_work']['talent'][1] = 1
        put(state, 3188044, 3, slot=1)
        self.assertEqual(identity_work.upgrade_talent(state, TW, 1),
                         (0, 1, {'talent_id': 1, 'talent_level': 2}))
        self.assertEqual(state['identity_work']['talent'], {1: 2})
        self.assertEqual(state['base']['gold'], 40000)
        self.assertEqual(count(state, 3188044), 0)
        SCHEMA.validate(state)

    def test_upgrade_max_level_open_condition_and_stage(self):
        full = character(gold=1000000)
        full['identity_work']['talent'][1] = 10
        put(full, 3188044, 100, slot=1)
        before = deepcopy(full)
        self.assertEqual(identity_work.upgrade_talent(full, TW, 1), (143339, 0, {}))
        self.assertEqual(full, before)
        locked = character()
        self.assertEqual(identity_work.upgrade_talent(locked, TW, 2), (143341, 0, {}))
        low = character(level=29, gold=36000)
        put(low, 3188044, 3, slot=1)
        before = deepcopy(low)
        self.assertEqual(identity_work.upgrade_talent(low, TW, 1), (143370, 0, {}))
        self.assertEqual(low, before)
        low['base']['level'] = 30
        self.assertEqual(identity_work.upgrade_talent(low, TW, 1)[0], 0)
        gate = character(level=90, gold=TW.rows['identity_work_upgrade'][2]['level_1'])
        gate['identity_work']['talent'] = {1: 10, 2: 10, 3: 10, 4: 10, 5: 9}
        need = TW.rows['identity_work_upgrade'][10]['level_1']
        put(gate, 3188044, need, slot=1)
        before = deepcopy(gate)
        self.assertEqual(identity_work.upgrade_talent(gate, TW, 6), (143359, 0, {}))
        self.assertEqual(gate, before)
        gate['identity_work']['talent'][5] = 10
        self.assertEqual(identity_work.upgrade_talent(gate, TW, 6),
                         (0, 1, {'talent_id': 6, 'talent_level': 1}))

    def test_upgrade_short_gold_stuff_and_unknown_talent(self):
        poor = character(gold=35999)
        put(poor, 3188044, 3, slot=1)
        before = deepcopy(poor)
        self.assertEqual(identity_work.upgrade_talent(poor, TW, 1), (22, 0, {}))
        self.assertEqual(poor, before)
        short = character(gold=36000)
        put(short, 3188044, 2, slot=1)
        before = deepcopy(short)
        self.assertEqual(identity_work.upgrade_talent(short, TW, 1), (143343, 0, {}))
        self.assertEqual(short, before)
        for bad in (99, '1', None, True):
            self.assertEqual(identity_work.upgrade_talent(character(), TW, bad),
                             (143340, 0, {}), bad)

    def test_inlay_moves_elite_item_into_talent(self):
        state = character()
        state['identity_work']['talent'][1] = 10
        key = put_elite(state, 3188046, index=1)
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, key),
                         (0, 3, {'talent_id': 1, 'stuff_id': key}))
        self.assertNotIn(key, state['elite_chef_stuffs_data'])
        entry = state['identity_work']['inlay'][1]
        self.assertEqual((entry['No'], entry['ID'], entry['extra']),
                         (3188046, key, {'cost_stuff_up': 0}))
        SCHEMA.validate(state)

    def test_inlay_errors_and_replacement(self):
        state = character()
        key = put_elite(state, 3188046, index=1)
        before = deepcopy(state)
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, key), (143351, 0, {}))
        self.assertEqual(state, before)
        state['identity_work']['talent'][1] = 10
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, 'e' * 24), (143349, 0, {}))
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, 5), (143349, 0, {}))
        self.assertEqual(identity_work.inlay_stuff(state, TW, 99, key), (143340, 0, {}))
        asc = put_elite(state, 3188045, index=2, key='b' * 24)
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, asc), (143352, 0, {}))
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, key), (0, 3, {'talent_id': 1, 'stuff_id': key}))
        second = put_elite(state, 3188061, index=2, key='c' * 24, bind=1, cost_stuff_up=5)
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, second),
                         (0, 3, {'talent_id': 1, 'stuff_id': second}))
        entry = state['identity_work']['inlay'][1]
        self.assertEqual((entry['No'], entry['ID'], entry['extra']),
                         (3188061, second, {'cost_stuff_up': 5}))
        bag = state['elite_chef_stuffs_data']
        self.assertNotIn(second, bag)
        back = [(k, v) for k, v in bag.items() if k not in ('capacity', 'initialized',
                                                             'has_sync_to_homeworld',
                                                             'migrate_from_normal_stuffs')]
        self.assertEqual(len(back), 2)  # old inlay + the never-inlaid 3188045
        moved_key = next(k for k, v in back if v['No'] == 3188046)
        moved = bag[moved_key]
        self.assertNotEqual(moved_key, key)
        self.assertEqual((moved['ID'], moved['cost_stuff_up'], moved['bind']),
                         (moved_key, 0, 0))
        self.assertNotIn('extra', moved)
        self.assertTrue(1 <= moved['index'] <= 100)
        SCHEMA.validate(state)

    def test_inlay_replacement_on_a_full_elite_bag(self):
        state = character()
        state['identity_work']['talent'][1] = 10
        state['elite_chef_stuffs_data']['capacity'] = 2
        first = put_elite(state, 3188046, index=1)
        second = put_elite(state, 3188061, index=2)
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, first)[0], 0)
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, second)[0], 0)
        bag = state['elite_chef_stuffs_data']
        items = {k: v for k, v in bag.items() if k not in ('capacity', 'initialized',
                                                           'has_sync_to_homeworld',
                                                           'migrate_from_normal_stuffs')}
        self.assertEqual(len(items), 1)
        only = next(iter(items.values()))
        self.assertEqual((only['No'], only['index'], state['identity_work']['inlay'][1]['No']),
                         (3188046, 1, 3188061))
        SCHEMA.validate(state)

    def test_inlay_off_returns_item_and_respects_full_bag(self):
        state = character()
        state['identity_work']['talent'][1] = 10
        key = put_elite(state, 3188046, index=1)
        self.assertEqual(identity_work.inlay_off(state, TW, 1), (143354, 0, {}))
        self.assertEqual(identity_work.inlay_off(state, TW, 99), (143340, 0, {}))
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, key)[0], 0)
        self.assertEqual(identity_work.inlay_off(state, TW, 1), (0, 4, {'talent_id': 1}))
        self.assertNotIn(1, state['identity_work']['inlay'])
        bag = state['elite_chef_stuffs_data']
        fresh = [(k, v) for k, v in bag.items() if k not in ('capacity', 'initialized',
                                                             'has_sync_to_homeworld',
                                                             'migrate_from_normal_stuffs')]
        self.assertEqual(len(fresh), 1)
        new_key, item = fresh[0]
        self.assertEqual((item['No'], item['ID'], item['cost_stuff_up'], 'extra' in item),
                         (3188046, new_key, 0, False))
        SCHEMA.validate(state)
        state['elite_chef_stuffs_data']['capacity'] = 1
        other = put_elite(state, 3188061, index=1)
        state['identity_work']['talent'][1] = 10
        self.assertEqual(identity_work.inlay_stuff(state, TW, 1, other)[0], 0)
        bag = state['elite_chef_stuffs_data']
        self.assertEqual(len([k for k in bag if len(k) == 24]), 1)
        before = deepcopy(state)
        self.assertEqual(identity_work.inlay_off(state, TW, 1), (143358, 0, {}))
        self.assertEqual(state, before)

    def test_authenticate_replaces_item_by_identity_weights(self):
        state = character(new_identity=1)
        key = put_elite(state, 3188045, index=1)
        rng = FakeRng(pick=1)
        err, event, data = identity_work.authenticate(state, TW, key, rng=rng)
        self.assertEqual((err, event), (0, 6))
        self.assertEqual((data['stuff_id'], data['new_stuff_no']), (key, 3188050))
        self.assertEqual(rng.seen, [([3188046, 3188050, 3188054, 3188058],
                                     [5400, 4000, 400, 200])])
        self.assertRegex(data['new_stuff_id'], r'^[0-9a-f]{24}$')
        bag = state['elite_chef_stuffs_data']
        self.assertNotIn(key, bag)
        fresh = bag[data['new_stuff_id']]
        self.assertEqual((fresh['No'], fresh['ID'], fresh['index'], fresh['cost_stuff_up'],
                          fresh['bind'], fresh['wrap_count']),
                         (3188050, data['new_stuff_id'], 1, 0, 0, 1))
        SCHEMA.validate(state)

    def test_authenticate_stage_weights_and_identity_branches(self):
        for cost, expected in ((1, ([3188046, 3188050, 3188054, 3188058],
                                    [5350, 3750, 600, 250])),
                               (9, ([3188046, 3188050, 3188054, 3188058],
                                    [5150, 3500, 1000, 350]))):
            state = character(new_identity=1)
            key = put_elite(state, 3188045, index=1, cost_stuff_up=cost)
            rng = FakeRng(pick=2)
            err, event, data = identity_work.authenticate(state, TW, key, rng=rng)
            self.assertEqual((err, event, data['new_stuff_no']), (0, 6, 3188054))
            self.assertEqual(rng.seen, [expected])
        state = character(new_identity=2)
        key = put_elite(state, 3188045, index=1)
        rng = FakeRng(pick=0)
        err, _, data = identity_work.authenticate(state, TW, key, rng=rng)
        self.assertEqual((err, data['new_stuff_no']), (0, 3188048))
        self.assertEqual(rng.seen[0][0], [3188048, 3188052, 3188056, 3188060])
        state = character(new_identity=1)
        key = put_elite(state, 3188045, index=1)
        err, event, data = identity_work.authenticate(state, TW, 3188045, rng=FakeRng())
        self.assertEqual((err, event, data['stuff_id']), (0, 6, key))

    def test_authenticate_errors_and_full_bag(self):
        state = character()
        self.assertEqual(identity_work.authenticate(state, TW, 'e' * 24), (143356, 0, {}))
        self.assertEqual(identity_work.authenticate(state, TW, 3188045), (143356, 0, {}))
        key = put_elite(state, 3188046, index=1)
        self.assertEqual(identity_work.authenticate(state, TW, key), (143357, 0, {}))
        for bad in (None, 3.5, []):
            self.assertEqual(identity_work.authenticate(state, TW, bad), (143357, 0, {}), bad)
        asc = put_elite(state, 3188045, index=2)
        unset = character(new_identity=0)
        put_elite(unset, 3188045, index=1)
        before = deepcopy(unset)
        self.assertEqual(identity_work.authenticate(unset, TW, f'{1:024x}'), (143357, 0, {}))
        self.assertEqual(unset, before)
        full = character()
        full['elite_chef_stuffs_data']['capacity'] = 1
        key = put_elite(full, 3188045, index=1)
        put_elite(full, 3188046, index=1, key='d' * 24)
        before = deepcopy(full)
        self.assertEqual(identity_work.authenticate(full, TW, key), (143358, 0, {}))
        self.assertEqual(full, before)

    def test_activate_skill_checks_stage_total_and_stuff(self):
        state = character()
        state['identity_work']['talent'] = {tid: 10 for tid in range(1, 6)}
        put(state, 3188044, 30, slot=1)
        self.assertEqual(identity_work.activate_talent_skill(state, TW, 1),
                         (0, 2, {'skill_id': 1}))
        self.assertEqual(state['identity_work']['talent_skill'], {1: 1})
        self.assertEqual(count(state, 3188044), 0)
        SCHEMA.validate(state)
        self.assertEqual(identity_work.activate_talent_skill(state, TW, 1), (143344, 0, {}))
        self.assertEqual(identity_work.activate_talent_skill(state, TW, 99), (143340, 0, {}))
        low = character()
        low['identity_work']['talent'] = {tid: 9 for tid in range(1, 6)}
        put(low, 3188044, 30, slot=1)
        before = deepcopy(low)
        self.assertEqual(identity_work.activate_talent_skill(low, TW, 1), (143351, 0, {}))
        self.assertEqual(low, before)
        poor = character()
        poor['identity_work']['talent'] = {tid: 10 for tid in range(1, 6)}
        put(poor, 3188044, 29, slot=1)
        before = deepcopy(poor)
        self.assertEqual(identity_work.activate_talent_skill(poor, TW, 1), (143343, 0, {}))
        self.assertEqual(poor, before)
        stage2 = character()
        stage2['identity_work']['talent'] = {**{tid: 10 for tid in range(1, 6)},
                                             **{tid: 9 for tid in range(6, 11)}}
        put(stage2, 3188044, 50, slot=1)
        self.assertEqual(identity_work.activate_talent_skill(stage2, TW, 2), (143351, 0, {}))

    def test_clean_read_point_is_idempotent(self):
        state = character()
        state['identity_work']['red_point'] = {1: 1, 2: 1, 3: 1}
        self.assertEqual(identity_work.clean_read_point(state, TW, 1),
                         (0, 7, {'talent_id': 1, 'talent_id_list': [1]}))
        self.assertEqual(state['identity_work']['red_point'], {2: 1, 3: 1})
        self.assertEqual(identity_work.clean_read_point(state, TW, [2, 3]),
                         (0, 7, {'talent_id': 2, 'talent_id_list': [2, 3]}))
        self.assertEqual(state['identity_work']['red_point'], {})
        held = deepcopy(state)
        self.assertEqual(identity_work.clean_read_point(state, TW, [2]),
                         (0, 7, {'talent_id': 2, 'talent_id_list': [2]}))
        self.assertEqual(state, held)
        self.assertEqual(identity_work.clean_read_point(state, TW, (5,)),
                         (0, 7, {'talent_id': 5, 'talent_id_list': [5]}))
        self.assertEqual(identity_work.clean_read_point(state, TW, [5, 'x', True, 0, -1, 5]),
                         (0, 7, {'talent_id': 5, 'talent_id_list': [5]}))
        self.assertEqual(identity_work.clean_read_point(state, TW, {4: 1}),
                         (0, 7, {'talent_id': 4, 'talent_id_list': [4]}))
        self.assertEqual(identity_work.clean_read_point(state, TW, 'x'),
                         (0, 7, {'talent_id': 0, 'talent_id_list': []}))
        SCHEMA.validate(state)


class Forging(unittest.TestCase):
    def stock(self, state, *, table=True, book=False):
        put(state, ATLAS, 3, slot=1)
        put(state, METAL, 10, slot=2)
        if table:
            put(state, TABLE_NO, 3, slot=3)
        if book:
            put(state, BOOK, 1, slot=4)

    def assert_fail(self, state, args, code, e_no=FORGE_NO):
        before = deepcopy(state)
        action, err, out_no, out_id = equip_forge.forge(state, TW, *args)
        self.assertEqual((action, err, out_no, out_id),
                         (equip_forge.FAILD, code, e_no, ''))
        self.assertEqual(state, before)

    def test_forge_success_rolls_new_instance(self):
        state = character(level=100, school=1, gold=20000)
        self.stock(state)
        action, err, e_no, key = equip_forge.forge(state, TW, FORGE_NO, TABLE_NO, 1, -1)
        self.assertEqual((action, err, e_no), (equip_forge.SUCCEED, equip_forge.SUCCEED, FORGE_NO))
        self.assertRegex(key, r'^[0-9a-f]{24}$')
        self.assertEqual(state['base']['gold'], 10000)
        for number in (ATLAS, METAL, TABLE_NO):
            self.assertEqual(count(state, number), 0, number)
        item = state['equip_stuffs_data'][key]
        self.assertEqual((item['No'], item['index'], item['durability']), (FORGE_NO, 0, 220))
        self.assertTrue(item['BASE_ATTR'])
        SCHEMA.validate(state)
        equipment.validate(state, TW)

    def test_forge_special_book_and_argument_orders(self):
        for args in ((FORGE_NO, TABLE_NO, 1, BOOK), (FORGE_NO, TABLE_NO, BOOK, 1),
                     (FORGE_NO, TABLE_NO, -1, BOOK)):
            state = character(level=100, school=1, gold=20000)
            self.stock(state, book=True)
            action, err, e_no, key = equip_forge.forge(state, TW, *args)
            self.assertEqual((action, err, e_no),
                             (equip_forge.SUCCEED, equip_forge.SUCCEED, FORGE_NO), args)
            self.assertEqual(count(state, BOOK), 0, args)
            self.assertEqual(count(state, ATLAS), 0, args)
            self.assertEqual(state['equip_stuffs_data'][key]['No'], FORGE_NO)
        state = character(level=100, school=1, gold=20000)
        self.stock(state, table=False, book=True)
        action, err, e_no, key = equip_forge.forge(state, TW, FORGE_NO, -1, 1, BOOK)
        self.assertEqual((action, err), (equip_forge.SUCCEED, equip_forge.SUCCEED))
        self.assertEqual(count(state, BOOK), 0)
        self.assertEqual(count(state, ATLAS), 0)

    def test_forge_bad_target_table_region_book(self):
        state = character(level=100, school=1, gold=20000)
        self.stock(state)
        self.assert_fail(state, ('x', TABLE_NO, 1, -1), equip_forge.NO_EQUIP, e_no=0)
        self.assert_fail(state, (999999, TABLE_NO, 1, -1), equip_forge.NO_EQUIP, e_no=999999)
        self.assert_fail(state, (191011, TABLE_NO, 1, -1), equip_forge.NO_EQUIP, e_no=191011)
        self.assert_fail(state, (FORGE_NO, 311002, 1, -1), equip_forge.NOT_FORGE_TABLE)
        self.assert_fail(state, (FORGE_NO, TABLE_NO, 99, 98), equip_forge.EQUIP_DAZAO_NO_REGION)
        self.assert_fail(state, (FORGE_NO, TABLE_NO, 1, 999999),
                         equip_forge.FORGE_SPECIAL_STUFF_ERROR)
        self.assert_fail(state, (FORGE_NO, TABLE_NO, '1', -1),
                         equip_forge.FORGE_SPECIAL_STUFF_ERROR)

    def test_forge_short_gold_materials_level_and_school(self):
        poor = character(level=100, school=1, gold=9999)
        self.stock(poor)
        self.assert_fail(poor, (FORGE_NO, TABLE_NO, 1, -1), equip_forge.NOT_ENOUGH_GOLD)
        short = character(level=100, school=1, gold=20000)
        put(short, ATLAS, 3, slot=1)
        put(short, TABLE_NO, 3, slot=3)
        self.assert_fail(short, (FORGE_NO, TABLE_NO, 1, -1), equip_forge.NO_MATERIAL)
        short_book = character(level=100, school=1, gold=20000)
        self.stock(short_book)
        self.assert_fail(short_book, (FORGE_NO, TABLE_NO, 1, BOOK), equip_forge.NO_MATERIAL)
        low = character(level=69, school=1, gold=20000)
        self.stock(low)
        self.assert_fail(low, (FORGE_NO, TABLE_NO, 1, -1), equip_forge.LACK_LEVEL)
        other = character(level=100, school=2, gold=20000)
        self.stock(other)
        self.assert_fail(other, (FORGE_NO, TABLE_NO, 1, -1), equip_forge.LACK_LEVEL)

    def test_forge_full_equip_bag_is_atomic(self):
        state = character(level=100, school=1, gold=20000)
        self.stock(state)
        for index in range(30):
            state['equip_stuffs_data'][f'{index + 1:024x}'] = {'index': index}
        self.assert_fail(state, (FORGE_NO, TABLE_NO, 1, -1), equip_forge.BAG_TOO_FULL)


class Harness:
    """One disposable character behind the real handlers and SQLite checkpoints."""

    def __init__(self, path, *, tw=TW, schema=SCHEMA, state=None):
        self.path, self.tw, self.schema = path, tw, schema
        self.defaults = state if state is not None else character()
        self.registry = Registry(catalog=RPCS)
        self.gaps, self.sent = [], []
        self.open()

    def open(self):
        self.db = Checkpoints(self.path).__enter__()
        properties = self.db.load(ENTITY, GUID, self.schema, 1, deepcopy(self.defaults))
        self.app = SimpleNamespace(world=self, db=self, gaps=self)
        self.session = SimpleNamespace(app=self.app, entity=SimpleNamespace(guid=GUID),
                                       state='IN_GAME', reply=self.reply)
        self.player = SimpleNamespace(session=self.session, lock=asyncio.Lock(), pending=False,
                                      actor=SimpleNamespace(guid=GUID, properties=properties))
        self.players = {GUID: self.player}

    def relog(self):
        self.db.__exit__()
        self.open()

    def state(self, view=View.STORE):
        return self.player.actor.properties.snapshot(view)

    async def change_locked(self, player, operation, mutate):
        assert player.lock.locked()
        properties = player.actor.properties
        draft = properties.fork()
        receipt = self.db.execute(ENTITY, draft, operation, mutate)
        properties.publish(draft)
        return receipt

    async def server_event(self, operation, mutate):
        async with self.player.lock:
            def apply(state):
                mutate(state)
                return operation.encode()
            await self.delivered(await self.change_locked(self.player, operation, apply))

    async def flush_owner(self, player):
        assert player.lock.locked()

    async def delivered(self, receipt):
        self.db.delivered(receipt)

    def record(self, category, subject, reason, *, session=None):
        self.gaps.append((subject, reason))

    async def reply(self, name, *args):
        assert 'S2C' in RPCS.get(calculate_rpc_index(name)).directions
        self.sent.append((name, decode_args(encode_args(args))[0]))

    async def call(self, name, *args):
        self.sent.clear()
        wire = decode_args(encode_args(args))[0]
        await self.registry.current.by_name[name].handler(self.session, name, wire)
        return list(self.sent)


class Protocol(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'identity.db'

    def harness(self, **kwargs):
        harness = Harness(self.path, **kwargs)
        self.addCleanup(lambda: harness.db.__exit__())
        return harness

    async def test_upgrade_inlay_and_relog(self):
        state = character(level=100, gold=36000)
        put(state, 3188044, 3, slot=1)
        key = put_elite(state, 3188046, index=1)
        game = self.harness(state=state)
        self.assertEqual(await game.call('rpc_identity_work_talent_upgrade', 1),
                         [('identity_work_do_event', [0, 1, {'talent_id': 1, 'talent_level': 1}])])
        saved = game.state()
        self.assertEqual(saved['identity_work']['talent'], {1: 1})
        self.assertEqual(saved['base']['gold'], 0)
        self.assertEqual(count(saved, 3188044), 0)
        self.assertEqual(await game.call('rpc_identity_work_talent_upgrade', 2),
                         [('identity_work_do_event', [143341, 0, {}])])
        self.assertEqual(await game.call('rpc_identity_work_talent_inlay', 1, key),
                         [('identity_work_do_event', [143351, 0, {}])])
        self.assertEqual(game.state()['identity_work']['inlay'], {})

        def promote(data):
            data['identity_work']['talent'][1] = 10

        await game.server_event('promote', promote)
        self.assertEqual(await game.call('rpc_identity_work_talent_inlay', 1, key),
                         [('identity_work_do_event',
                           [0, 3, {'talent_id': 1, 'stuff_id': key.encode()}])])
        saved = game.state()
        self.assertEqual(saved['identity_work']['inlay'][1]['No'], 3188046)
        self.assertEqual(saved['identity_work']['inlay'][1]['ID'], key)
        self.assertNotIn(key, saved['elite_chef_stuffs_data'])
        game.relog()
        saved = game.state()
        self.assertEqual(saved['identity_work']['talent'], {1: 10})
        self.assertEqual(saved['identity_work']['inlay'][1]['No'], 3188046)
        self.assertEqual(await game.call('rpc_identity_work_talent_inlay_off', 1),
                         [('identity_work_do_event', [0, 4, {'talent_id': 1}])])
        saved = game.state()
        self.assertEqual(saved['identity_work']['inlay'], {})
        bag = saved['elite_chef_stuffs_data']
        self.assertNotIn(key, bag)
        moved = [item for name, item in bag.items() if len(name) == 24]
        self.assertEqual([item['No'] for item in moved], [3188046])

    async def test_authenticate_skill_and_read_point_and_relog(self):
        state = character(new_identity=1)
        key = put_elite(state, 3188045, index=1)
        state['identity_work']['talent'] = {tid: 10 for tid in range(1, 11)}
        state['identity_work']['red_point'] = {1: 1, 2: 1}
        put(state, 3188044, 30, slot=1)
        game = self.harness(state=state)
        (reply, payload), = await game.call('rpc_identity_work_talent_authenticate', key)
        self.assertEqual(reply, 'identity_work_do_event')
        err, event, data = payload
        self.assertEqual((err, event), (0, 6))
        self.assertEqual(data['stuff_id'], key.encode())
        self.assertIn(data['new_stuff_no'], (3188046, 3188050, 3188054, 3188058))
        self.assertRegex(data['new_stuff_id'], HEX_ID)
        new_key = data['new_stuff_id'].decode()
        saved = game.state()
        self.assertNotIn(key, saved['elite_chef_stuffs_data'])
        self.assertEqual(saved['elite_chef_stuffs_data'][new_key]['No'], data['new_stuff_no'])
        self.assertEqual(saved['elite_chef_stuffs_data'][new_key]['cost_stuff_up'], 0)
        self.assertEqual(await game.call('rpc_identity_work_talent_skill_activate', 1),
                         [('identity_work_do_event', [0, 2, {'skill_id': 1}])])
        self.assertEqual(game.state()['identity_work']['talent_skill'], {1: 1})
        self.assertEqual(count(game.state(), 3188044), 0)
        self.assertEqual(await game.call('rpc_identity_work_talent_skill_activate', 1),
                         [('identity_work_do_event', [143344, 0, {}])])
        self.assertEqual(await game.call('rpc_identity_work_clean_read_point', [1]),
                         [('identity_work_do_event',
                           [0, 7, {'talent_id': 1, 'talent_id_list': [1]}])])
        self.assertEqual(game.state()['identity_work']['red_point'], {2: 1})
        game.relog()
        saved = game.state()
        self.assertEqual(saved['identity_work']['talent_skill'], {1: 1})
        self.assertEqual(saved['identity_work']['red_point'], {2: 1})
        self.assertEqual(saved['identity_work']['talent'][1], 10)
        self.assertIn(new_key, saved['elite_chef_stuffs_data'])

    async def test_forge_equip_protocol_and_relog(self):
        state = character(level=100, school=1, gold=20000)
        put(state, ATLAS, 3, slot=1)
        put(state, METAL, 10, slot=2)
        put(state, TABLE_NO, 3, slot=3)
        game = self.harness(state=state)
        sent = await game.call('rpc_forge_equip', FORGE_NO, TABLE_NO, 1, -1)
        self.assertEqual(len(sent), 1)
        name, (action, errcode, e_no, e_id) = sent[0]
        self.assertEqual((name, action, errcode, e_no),
                         ('rpc_forge_equip_back', 112026, 112026, FORGE_NO))
        self.assertRegex(e_id, HEX_ID)
        key = e_id.decode()
        saved = game.state()
        self.assertEqual(saved['base']['gold'], 10000)
        self.assertEqual(saved['equip_stuffs_data'][key]['No'], FORGE_NO)
        for number in (ATLAS, METAL, TABLE_NO):
            self.assertEqual(count(saved, number), 0, number)
        game.relog()
        saved = game.state()
        self.assertEqual(saved['equip_stuffs_data'][key]['No'], FORGE_NO)
        self.assertEqual(saved['base']['gold'], 10000)
        before = saved
        self.assertEqual(await game.call('rpc_forge_equip', FORGE_NO, TABLE_NO, 1, -1),
                         [('rpc_forge_equip_back', [112027, 112012, FORGE_NO, b''])])
        self.assertEqual(game.state(), before)
        self.assertEqual(await game.call('rpc_forge_equip', 999999, TABLE_NO, 1, -1),
                         [('rpc_forge_equip_back', [112027, 112011, 999999, b''])])
        self.assertEqual(game.state(), before)
