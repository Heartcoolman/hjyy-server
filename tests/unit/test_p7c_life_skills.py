"""P7-C life skills, collect / occupy, life equipment and free compose. server-only draft.

Rows are the locked TW 63.1.1.79 tables. Harness runs the real member handlers,
RPC codec, property schema and SQLite checkpoints with the composed schema.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_life_craft, imp_local_queries, imp_phone_cleanup
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import day_play, life_skills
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
PRE_SCHEMA = daily.with_bound_items(replace(
    CATALOG, children={key: value for key, value in CATALOG.children.items()
                       if key not in p7_life_craft.ROOTS}))
GUID, ENTITY = 424244, b'p7c-life-001'
TOOL = '348003'  # 破旧的鱼竿, life_equip_data.collect_type == 1
TOOL_NO = 348003
UMBRELLA = 348033  # interact_func == (1,)
S2C = ('interact_com_learn_skill_back', 'rpc_interactcom_collect_back',
       'rpc_interactcom_collect_accelerate_back', 'rpc_interactcom_finish_collect_back',
       'rpc_interactcom_occupy_use_back', 'rpc_interactcom_get_build_interactcom_info_back',
       'rpc_life_equips_equip_stuff_back', 'rpc_life_equips_open_suit_fangan_back')
LIFE = p7_life_craft.LIFE_EQUIPS
KEY_A, KEY_B, KEY_C = 'a' * 24, 'b' * 24, 'c' * 24


def character(level=100, school=3, gold=2000, exp=0, new_identity=1):
    state = dict(base=dict(level=level, school=school, gold=gold, exp=exp),
                 normal_stuffs_data={'capacity': 40},
                 equip_stuffs_data={'capacity': 30},
                 equips_data={},
                 anqi_data={},
                 identity={'new_identity': new_identity})
    daily.initialize(state, TW)
    p7_life_craft.initialize(state, TW)
    return state


def stacks(state, number):
    return sorted((item.get('bind', 0), item['wrap_count'])
                  for _, item in item_entries(state[NORMAL_BAG]) if item['No'] == number)


def count(state, number):
    return sum(amount for _, amount in stacks(state, number))


def put(state, number, amount=1, *, bind=0, slot=1):
    item = dict(No=number, wrap_count=amount, index=slot)
    if bind:
        item['bind'] = 1
    state[NORMAL_BAG][f'{slot:024x}'] = item


def life_item(no, *, index=0, bind=0, suit_no=None):
    row = TW.rows['equips'][no]
    item = dict(No=no, index=index, bind=bind, durability=row['durability'],
                durability_max=row['durability'], base_attr_initialized=1,
                BASE_ATTR={}, BASE_ATTR_RATE={})
    if suit_no is not None:
        item['life_equip_suit_no'] = suit_no
    return item


class FakeRng:
    def __init__(self, value=0.0, pick=0):
        self.value, self.pick = value, pick

    def random(self):
        return self.value

    def choices(self, population, weights=None):
        return [population[self.pick]]

    def randint(self, a, b):
        return a


class Contract(unittest.TestCase):
    def test_routes_are_the_twenty_one_client_calls(self):
        routes = Registry(catalog=RPCS).current.by_name
        self.assertEqual(len(imp_life_craft.ROUTES), 21)
        self.assertEqual(len(imp_life_craft.ROUTE_NAMES), 21)
        for name, arity in imp_life_craft.C2S.items():
            method = routes[name]
            self.assertEqual((method.arity, method.requires), ((arity,), 'catalog'), name)
            evidence = RPCS.get(calculate_rpc_index(name))
            self.assertIn('C2S', evidence.directions)
            self.assertEqual(tuple(evidence.sampled_arities), ((arity, 0),), name)
        for name in S2C:
            evidence = RPCS.get(calculate_rpc_index(name))
            self.assertEqual(evidence.directions, ('S2C',), name)
            self.assertNotIn(name, routes)

    def test_forbidden_routes_stay_out_of_this_module(self):
        self.assertIn('life_attr_fetch_attrs', imp_local_queries.READS)
        self.assertIn('life_attr_fetch_attrs', Registry(catalog=RPCS).current.by_name)
        for name in ('rpc_life_equip_unequip', 'rpc_life_equip_close_umbrella'):
            self.assertIn(name, imp_phone_cleanup.ROUTES)
            self.assertNotIn(name, imp_life_craft.ROUTES)
        self.assertNotIn('life_attr_fetch_attrs', imp_life_craft.ROUTES)
        self.assertEqual(set(imp_life_craft.NO_REPLY) <= set(imp_life_craft.ROUTES), True)
        self.assertEqual(len(set(imp_life_craft.ROUTES) & set(imp_phone_cleanup.ROUTES)), 0)

    def test_schema_projects_owner_store_and_observer(self):
        verify_permissions(SCHEMA)
        self.assertTrue(daily.supports_bound_items(SCHEMA))
        self.assertTrue(set(p7_life_craft.ROOTS) <= set(SCHEMA.children))
        state = character()
        state[LIFE]['life_equip_suit_open'] = 2
        state['interactcom_skill']['collect'] = {'entity_id': 7, 'tool_id': TOOL_NO,
                                                 'skill_id': 1, 'accelerate': 0}
        state['interactcom_skill']['occupy'][501] = 1
        state['interactcom_skill']['fish_buff_no'] = 7
        state['interactcom_skill']['collect_skill'][1] = [2, 5]
        state['life_attr_data']['water_level'] = 4
        state['life_attr_data']['hum_suffer'] = 4
        state['life_attr_data']['temp_is_lock'] = 1
        state[LIFE][KEY_A] = life_item(191011, index=0, suit_no=1)
        SCHEMA.validate(state)
        owner = SCHEMA.project(state, View.OWNER)
        for root in p7_life_craft.ROOTS:
            self.assertIn(root, owner)
        self.assertEqual(owner['interactcom_skill']['collect_skill'], {1: [2, 5]})
        self.assertNotIn('collect', owner['interactcom_skill'])
        self.assertNotIn('occupy', owner['interactcom_skill'])
        self.assertNotIn('fish_buff_no', owner['interactcom_skill'])
        self.assertEqual(owner[LIFE][KEY_A]['life_equip_suit_no'], 1)
        self.assertNotIn('hum_suffer', owner['life_attr_data'])
        self.assertNotIn('temp_is_lock', owner['life_attr_data'])
        self.assertNotIn('water_level', owner['life_attr_data'])
        stored = SCHEMA.project(state, View.STORE)
        self.assertEqual(stored['life_attr_data']['water_level'], 4)
        self.assertEqual(stored['interactcom_skill']['collect'],
                         {'entity_id': 7, 'tool_id': TOOL_NO, 'skill_id': 1, 'accelerate': 0})
        self.assertEqual(stored['interactcom_skill']['occupy'], {501: 1})
        self.assertEqual(stored['interactcom_skill']['collect_skill'], {1: [2, 5]})
        self.assertNotIn('fish_buff_no', stored['interactcom_skill'])
        self.assertNotIn('hum_suffer', stored['life_attr_data'])
        self.assertNotIn('temp_orig', stored['life_attr_data'])
        self.assertNotIn('temp_is_lock', stored['life_attr_data'])
        self.assertFalse(set(p7_life_craft.ROOTS) & set(SCHEMA.project(state, View.OBSERVER)))
        SCHEMA.validate(stored)

    def test_defaults_are_private_and_initialize_fills_only_missing(self):
        first, second = p7_life_craft.defaults(), p7_life_craft.defaults()
        self.assertEqual(set(first), set(p7_life_craft.ROOTS))
        first['interactcom_skill']['collect_skill'][1] = [1, 0]
        self.assertEqual(second['interactcom_skill']['collect_skill'], {})
        SCHEMA.validate(p7_life_craft.defaults())
        state = {}
        p7_life_craft.initialize(state, TW)
        self.assertEqual(state, p7_life_craft.defaults())
        state[LIFE]['life_equip_suit_open'] = 3
        del state['identity_work']['talent']
        p7_life_craft.initialize(state, TW)
        self.assertEqual(state[LIFE]['life_equip_suit_open'], 3)
        self.assertEqual(state['identity_work']['talent'], {})
        self.assertEqual(sorted(state[LIFE]), ['capacity', 'fangan_open_by_user',
                                              'life_equip_destroy_record',
                                              'life_equip_suit_open'])
        p7_life_craft.prepare(state, TW, LIFE)
        self.assertEqual(state[LIFE]['life_equip_suit_open'], 3)

    def test_table_facts_used_by_the_branch(self):
        rows = TW.rows['life_equip_data']
        self.assertEqual(sorted(no for no, row in rows.items()
                                if tuple(row.get('interact_func') or ()) == (1,)),
                         [348033, 348034, 348035, 348036, 348037])
        self.assertEqual(sorted(no for no, row in rows.items() if row.get('collect_type') == 1),
                         list(range(348003, 348023)))
        self.assertEqual(len(TW.rows['com_free_compose_data']), 1420)
        row = TW.rows['com_free_compose_data'][18]
        self.assertEqual((row['key_stuff'], row['key_stuff_min'], row['all_stuff_total_min'],
                          row['rate'], row['final_suc_stuff'], row['final_fail_stuff']),
                         ((341011,), (1,), 1, 0.5, (30001,), (30002,)))
        self.assertEqual(TW.rows['com_free_compose_data'][7510]['key_stuff'],
                         (326153, 326153, 326154))
        self.assertEqual(TW.rows['equips'][191011]['suit'], 101)
        self.assertEqual(TW.rows['equips'][191021]['suit'], 102)
        self.assertEqual(TW.rows['equips'][191011]['is_life'], 1)
        self.assertEqual(TW.rows['equips'][191011]['level_require'], 1)
        self.assertEqual(TW.rows['com_collect_skill']['1_1']['player_level'], 4)
        self.assertEqual(TW.rows['com_collect_skill']['1_1']['exp'], 30)
        self.assertEqual(TW.rows['com_collect_skill']['1_1']['learn_fee'], 1000)
        self.assertEqual(TW.rows['com_collect_skill']['1_2']['player_level'], 8)


class Learning(unittest.TestCase):
    def test_learn_first_level_pays_fee(self):
        state = character(gold=2000)
        self.assertEqual(life_skills.learn_skill(state, TW, 0, 1, 1),
                         (0, {'data': [0, 1]}))
        self.assertEqual(state['interactcom_skill']['collect_skill'], {1: [1, 0]})
        self.assertEqual(state['base']['gold'], 1000)
        SCHEMA.validate(state)

    def test_learn_string_title_and_compose(self):
        state = character()
        self.assertEqual(life_skills.learn_skill(state, TW, '採集技能', 1, 1),
                         (0, {'data': [0, 1]}))
        self.assertEqual(life_skills.learn_skill(state, TW, '合成技能', 1, 1),
                         (0, {'data': [1, 1]}))
        self.assertEqual(state['interactcom_skill']['compose_skill'], {1: [1, 0]})
        self.assertEqual(state['base']['gold'], 0)
        self.assertEqual(life_skills.learn_skill(state, TW, '采集技能', 4, 1),
                         (22, {'data': [0, 4]}))
        SCHEMA.validate(state)

    def test_learn_next_level_and_level_gate(self):
        state = character(level=7)
        state['interactcom_skill']['collect_skill'][1] = [1, 0]
        before = deepcopy(state)
        self.assertEqual(life_skills.learn_skill(state, TW, 0, 1, 2),
                         (112006, {'data': [0, 1]}))
        self.assertEqual(state, before)
        state['base']['level'] = 8
        self.assertEqual(life_skills.learn_skill(state, TW, 0, 1, 2),
                         (0, {'data': [0, 1]}))
        self.assertEqual(state['interactcom_skill']['collect_skill'], {1: [2, 0]})
        self.assertEqual(state['base']['gold'], 2000)
        SCHEMA.validate(state)

    def test_learn_rejects_skip_repeat_unknown_and_low_gold(self):
        state = character()
        state['interactcom_skill']['collect_skill'][1] = [2, 0]
        before = deepcopy(state)
        for args in ((0, 1, 1), (0, 1, 2), (0, 1, 4), (0, 999, 1), (0, 1, 0)):
            self.assertEqual(life_skills.learn_skill(state, TW, *args),
                             (103008, {'data': [0, args[1] if type(args[1]) is int else 0]}), args)
        err, data = life_skills.learn_skill(state, TW, 'bad', 'x', 1)
        self.assertEqual(err, 103008)
        self.assertIsInstance(data['data'], list)
        self.assertEqual(len(data['data']), 2)
        self.assertEqual(state, before)
        poor = character(gold=0)
        poor_before = deepcopy(poor)
        self.assertEqual(life_skills.learn_skill(poor, TW, 0, 1, 1), (22, {'data': [0, 1]}))
        self.assertEqual(poor, poor_before)


class Collecting(unittest.TestCase):
    def started(self, state, entity=1001, tool=TOOL):
        self.assertEqual(life_skills.start_collect(state, TW, entity, tool), 0)

    def test_start_collect_picks_highest_skill_and_is_idempotent(self):
        state = character()
        state['interactcom_skill']['collect_skill'] = {1: [1, 0], 4: [2, 0]}
        self.assertEqual(life_skills.start_collect(state, TW, 1001, TOOL), 0)
        self.assertEqual(state['interactcom_skill']['collect'],
                         {'entity_id': 1001, 'tool_id': TOOL_NO, 'skill_id': 4, 'accelerate': 0})
        held = deepcopy(state)
        self.assertEqual(life_skills.start_collect(state, TW, 1001, int(TOOL)), 0)
        self.assertEqual(state, held)
        self.assertEqual(life_skills.start_collect(state, TW, 1002, TOOL),
                         life_skills.AVATAR_IN_COLLECTING)
        self.assertEqual(state, held)
        SCHEMA.validate(state)

    def test_start_collect_errors(self):
        state = character()
        before = deepcopy(state)
        self.assertEqual(life_skills.start_collect(state, TW, 1001, TOOL),
                         life_skills.NOT_COLLECTED_SKILL)
        state['interactcom_skill']['collect_skill'] = {1: [1, 0]}
        state_before = deepcopy(state)
        for tool in ('abc', '348033', 999999, None, '348001', '²'.encode(), b'1' * 5000):
            self.assertEqual(life_skills.start_collect(state, TW, 1001, tool),
                             life_skills.COLLECT_TOOL_INVALID, tool)
        for entity in (0, -1, 'x', True, None):
            self.assertEqual(life_skills.start_collect(state, TW, entity, TOOL),
                             life_skills.COLLECT_DATA_INVALID, entity)
        self.assertEqual(state, state_before)
        self.assertEqual(before['interactcom_skill']['collect'], {})

    def test_accelerate_levels_and_errors(self):
        state = character()
        self.assertEqual(life_skills.accelerate_collect(state, TW, 1001, 0),
                         (152512, {'collect_id': 1001, 'accelerate_level': 0}))
        state['interactcom_skill']['collect_skill'] = {1: [1, 0]}
        self.started(state)
        self.assertEqual(life_skills.accelerate_collect(state, TW, 1001, 0),
                         (0, {'collect_id': 1001, 'accelerate_level': 0}))
        self.assertEqual(state['interactcom_skill']['collect']['accelerate'], 1)
        self.assertEqual(life_skills.accelerate_collect(state, TW, 1001, 0)[0], 152515)
        self.assertEqual(life_skills.accelerate_collect(state, TW, 1001, 1),
                         (0, {'collect_id': 1001, 'accelerate_level': 1}))
        self.assertEqual(state['interactcom_skill']['collect']['accelerate'], 2)
        self.assertEqual(life_skills.accelerate_collect(state, TW, 1001, 1)[0], 152515)
        self.assertEqual(life_skills.accelerate_collect(state, TW, 999, 0)[0], 152514)
        held = deepcopy(state)
        self.assertEqual(life_skills.accelerate_collect(state, TW, 1001, 2)[0], 152513)
        self.assertEqual(life_skills.accelerate_collect(state, TW, 1001, '1')[0], 152513)
        self.assertEqual(state, held)

    def test_finish_collect_grants_exp_and_clears(self):
        state = character()
        state['interactcom_skill']['collect_skill'] = {1: [1, 0]}
        self.started(state)
        self.assertEqual(life_skills.finish_collect(state, TW, 1001),
                         (0, {'skill_id': 1, 'skill_level': 1, 'exp': 3, 'items': {}}))
        self.assertEqual(state['interactcom_skill']['collect'], {})
        self.assertEqual(state['interactcom_skill']['collect_skill'], {1: [1, 3]})
        self.assertEqual(life_skills.finish_collect(state, TW, 1001)[0],
                         life_skills.COLLECT_DATA_INVALID)
        SCHEMA.validate(state)

    def test_finish_collect_levels_up_and_pays_level_reward(self):
        state = character()
        state['interactcom_skill']['collect_skill'] = {1: [20, 8000]}
        self.started(state)
        err, data = life_skills.finish_collect(state, TW, 1001)
        self.assertEqual(err, 0)
        self.assertEqual((data['skill_id'], data['skill_level'], data['exp']), (1, 21, 1120))
        self.assertEqual(state['interactcom_skill']['collect_skill'], {1: [21, 1120]})
        self.assertEqual(state['base']['exp'], 32000)
        SCHEMA.validate(state)

    def test_finish_collect_drops_reward_item_and_bag_full(self):
        row = TW.rows['com_collect_skill']['1_1']
        table = {**TW.rows['com_collect_skill'],
                 '1_1': {**row, 'reward': 10061}}
        tw = TwData(rows={**TW.rows, 'com_collect_skill': table})
        state = character()
        state['interactcom_skill']['collect_skill'] = {1: [1, 0]}
        self.started(state)
        err, data = life_skills.finish_collect(state, tw, 1001)
        self.assertEqual(err, 0)
        self.assertTrue(data['items'])
        for number, amount in data['items'].items():
            self.assertGreaterEqual(count(state, number), amount)
        SCHEMA.validate(state)
        full = character()
        full['interactcom_skill']['collect_skill'] = {1: [1, 0]}
        self.started(full)
        for slot in range(1, 41):
            put(full, 206064, 1, slot=slot)
        before = deepcopy(full)
        self.assertEqual(life_skills.finish_collect(full, tw, 1001),
                         (life_skills.BAG_FULL, {}))
        self.assertEqual(full, before)

    def test_finish_collect_wrong_target_and_lost_skill(self):
        state = character()
        before = deepcopy(state)
        self.assertEqual(life_skills.finish_collect(state, TW, 1001),
                         (life_skills.COLLECT_DATA_INVALID, {}))
        self.assertEqual(state, before)
        state['interactcom_skill']['collect'] = {'entity_id': 1001, 'tool_id': TOOL_NO,
                                                 'skill_id': 2, 'accelerate': 0}
        before = deepcopy(state)
        self.assertEqual(life_skills.finish_collect(state, TW, 1001),
                         (life_skills.NOT_COLLECTED_SKILL, {}))
        self.assertEqual(life_skills.finish_collect(state, TW, 999),
                         (life_skills.COLLECT_DATA_INVALID, {}))
        self.assertEqual(state, before)


class OccupyAndAttrs(unittest.TestCase):
    def test_occupy_and_release_are_idempotent(self):
        state = character()
        self.assertEqual(life_skills.occupy_use(state, TW, 501), 0)
        self.assertEqual(state['interactcom_skill']['occupy'], {501: 1})
        held = deepcopy(state)
        self.assertEqual(life_skills.occupy_use(state, TW, 501), 0)
        self.assertEqual(state, held)
        self.assertEqual(life_skills.occupy_use(state, TW, 502), life_skills.AVATAR_IN_USEING)
        self.assertEqual(state, held)
        self.assertEqual(life_skills.occupy_use(state, TW, 0), life_skills.COLLECT_DATA_INVALID)
        self.assertEqual(life_skills.occupy_use(state, TW, 'x'),
                         life_skills.COLLECT_DATA_INVALID)
        self.assertEqual(life_skills.release_use(state, TW, 501), 0)
        self.assertEqual(state['interactcom_skill']['occupy'], {})
        released = deepcopy(state)
        self.assertEqual(life_skills.release_use(state, TW, 999), 0)
        self.assertEqual(life_skills.release_use(state, TW, 'x'),
                         life_skills.COLLECT_DATA_INVALID)
        self.assertEqual(state, released)
        SCHEMA.validate(state)

    def test_build_info_answers_an_empty_map(self):
        state = character()
        before = deepcopy(state)
        for value in ([1, 2], {}, 1, None):
            self.assertEqual(life_skills.build_interactcom_info(state, TW, value),
                             (0, {'data': {}}))
        self.assertEqual(state, before)

    def test_water_level_and_fetch_life_attrs(self):
        state = character()
        self.assertEqual(life_skills.fetch_life_attrs(state),
                         {name: 0 for name in life_skills.LIFE_ATTR_FIELDS})
        self.assertEqual(life_skills.modify_water_level(state, TW, 4), 0)
        self.assertEqual(state['life_attr_data']['hum_suffer'], 4)
        self.assertEqual(state['life_attr_data']['water_level'], 4)
        self.assertEqual(life_skills.fetch_life_attrs(state)['hum_suffer'], 4)
        held = deepcopy(state)
        for level in (3, True, '1', None, -1):
            self.assertEqual(life_skills.modify_water_level(state, TW, level),
                             life_skills.INTER_COM_CAN_NOT_USE, level)
        self.assertEqual(state, held)
        state['life_attr_data']['hum_suffer'] = 0
        state['life_attr_data']['water_level'] = 5
        self.assertEqual(life_skills.fetch_life_attrs(state)['hum_suffer'], 5)
        SCHEMA.validate(state)


class LifeEquips(unittest.TestCase):
    def equip_bag(self, state, key, no, index=0):
        state['equip_stuffs_data'][key] = life_item(no, index=index)

    def test_open_suit_fangan_limit_and_cost(self):
        fees = [TW.get('life_suit_unlock_cost', n).get('fee', 0) for n in range(1, 7)]
        self.assertEqual(fees, [0, 100000, 150000, 250000, 400000, 500000])
        state = character(gold=sum(fees))
        for opened, fee in enumerate(fees, 1):
            balance = state['base']['gold']
            if fee:
                state['base']['gold'] = fee - 1
                before = deepcopy(state)
                self.assertEqual(life_skills.open_suit_fangan(state, TW), life_skills.FANGAN_NO_GOLD)
                self.assertEqual(state, before)
                state['base']['gold'] = balance
            self.assertEqual(life_skills.open_suit_fangan(state, TW), 0)
            self.assertEqual(state[LIFE]['life_equip_suit_open'], opened)
            self.assertEqual(state['base']['gold'], balance - fee)
        self.assertEqual(state['base']['gold'], 0)
        self.assertEqual(life_skills.open_suit_fangan(state, TW), life_skills.FANGAN_LIMIT)
        self.assertEqual(state[LIFE]['life_equip_suit_open'], 6)
        SCHEMA.validate(state)

    def test_equip_stuff_moves_item_from_equip_bag(self):
        state = character()
        state[LIFE]['life_equip_suit_open'] = 1
        self.equip_bag(state, KEY_A, 191011)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_A, 1), 0)
        self.assertNotIn(KEY_A, state['equip_stuffs_data'])
        self.assertEqual(state[LIFE][KEY_A]['life_equip_suit_no'], 1)
        self.assertEqual(state[LIFE][KEY_A]['index'], 0)
        self.assertEqual(state[LIFE][KEY_A]['No'], 191011)
        SCHEMA.validate(state)
        held = deepcopy(state)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_A, 1), 0)
        self.assertEqual(state, held)

    def test_equip_stuff_rejects_bad_id_suit_and_level(self):
        state = character(level=1)
        state[LIFE]['life_equip_suit_open'] = 1
        self.equip_bag(state, KEY_A, 191031, index=1)
        self.equip_bag(state, KEY_B, 191011, index=2)
        self.equip_bag(state, KEY_C, 101160, index=3)
        before = deepcopy(state)
        for key in ('zz', 'a' * 23, 123, None):
            self.assertEqual(life_skills.equip_stuff(state, TW, key, 1), life_skills.NO_EQUIP, key)
        self.assertEqual(life_skills.equip_stuff(state, TW, 'd' * 24, 1), life_skills.NO_EQUIP)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_C, 1), life_skills.NO_EQUIP)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_A, 1), life_skills.LACK_LEVEL)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_B, 2), life_skills.FANGAN_NO_EXISTS)
        for suit in (0, 7, '1', True):
            self.assertEqual(life_skills.equip_stuff(state, TW, KEY_B, suit),
                             life_skills.FANGAN_NO_EXISTS, suit)
        self.assertEqual(state, before)

    def test_equip_stuff_replaces_same_suit_slot(self):
        state = character()
        state[LIFE]['life_equip_suit_open'] = 1
        self.equip_bag(state, KEY_A, 191011, index=0)
        self.equip_bag(state, KEY_B, 191021, index=1)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_A, 1), 0)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_B, 1), 0)
        self.assertNotIn(KEY_A, state[LIFE])
        self.assertEqual(state[LIFE][KEY_B]['life_equip_suit_no'], 1)
        self.assertNotIn(KEY_B, state['equip_stuffs_data'])
        back = state['equip_stuffs_data'][KEY_A]
        self.assertNotIn('life_equip_suit_no', back)
        self.assertEqual(back['No'], 191011)
        self.assertEqual(back['index'], 0)
        SCHEMA.validate(state)

    def test_equip_stuff_allows_other_suit_and_other_part(self):
        state = character()
        state[LIFE]['life_equip_suit_open'] = 2
        self.equip_bag(state, KEY_A, 191011, index=0)
        self.equip_bag(state, KEY_B, 191021, index=1)
        self.equip_bag(state, KEY_C, 191012, index=2)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_A, 1), 0)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_B, 2), 0)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_C, 1), 0)
        held = sorted(key for key in state[LIFE] if type(key) is str and len(key) == 24)
        self.assertEqual(held, sorted([KEY_A, KEY_B, KEY_C]))
        self.assertEqual((state[LIFE][KEY_A]['life_equip_suit_no'],
                          state[LIFE][KEY_B]['life_equip_suit_no'],
                          state[LIFE][KEY_C]['life_equip_suit_no']), (1, 2, 1))
        SCHEMA.validate(state)

    def test_equip_stuff_life_bag_full(self):
        state = character()
        state[LIFE]['life_equip_suit_open'] = 1
        for index in range(30):
            state[LIFE][f'{index + 1:024x}'] = life_item(191022, index=index, suit_no=1)
        self.equip_bag(state, KEY_A, 191011, index=0)
        before = deepcopy(state)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_A, 1),
                         life_skills.LIFE_WEAPON_BAG_FULL)
        self.assertEqual(state, before)

    def test_equip_stuff_equip_bag_full_on_replace(self):
        state = character()
        state[LIFE]['life_equip_suit_open'] = 2
        state[LIFE][KEY_B] = life_item(191011, index=0, suit_no=1)
        state[LIFE][KEY_C] = life_item(191021, index=1, suit_no=2)
        for index in range(30):
            self.equip_bag(state, f'{index + 1:024x}', 191022, index=index)
        before = deepcopy(state)
        self.assertEqual(life_skills.equip_stuff(state, TW, KEY_C, 1), life_skills.BAG_FULL)
        self.assertEqual(state, before)

    def test_active_suit_fangan_and_clear_destroy_record(self):
        state = character()
        self.assertEqual(life_skills.active_suit_fangan(state, TW, 1, 1), 0)
        self.assertEqual(state[LIFE]['fangan_open_by_user'], {1: 1})
        self.assertEqual(life_skills.active_suit_fangan(state, TW, 1, 0), 0)
        self.assertEqual(state[LIFE]['fangan_open_by_user'], {1: 0})
        self.assertEqual(life_skills.active_suit_fangan(state, TW, 1, True), 0)
        self.assertEqual(state[LIFE]['fangan_open_by_user'], {1: 1})
        held = deepcopy(state)
        for args in ((1, 2), (7, 1), (0, 1), ('1', 1), (True, 1), (1, '1')):
            self.assertEqual(life_skills.active_suit_fangan(state, TW, *args),
                             life_skills.FANGAN_NO_EXISTS, args)
        self.assertEqual(state, held)
        state[LIFE]['life_equip_destroy_record'] = {'1_2': 191012}
        self.assertEqual(life_skills.clear_destroy_record(state, TW), 0)
        self.assertEqual(state[LIFE]['life_equip_destroy_record'], {})
        empty = deepcopy(state)
        self.assertEqual(life_skills.clear_destroy_record(state, TW), 0)
        self.assertEqual(state, empty)
        SCHEMA.validate(state)


class LifeWeapon(unittest.TestCase):
    def test_equip_life_weapon_and_open_umbrella(self):
        state = character()
        self.assertEqual(life_skills.equip_life_weapon(state, TW, UMBRELLA), 0)
        self.assertEqual(state['anqi_data'],
                         {'life_equip_no': UMBRELLA, 'life_equip_open_umbrella': 0})
        self.assertEqual(life_skills.open_umbrella(state, TW), 0)
        self.assertEqual(state['anqi_data']['life_equip_open_umbrella'], 1)
        self.assertEqual(life_skills.open_umbrella(state, TW), 0)
        SCHEMA.validate(state)
        self.assertEqual(life_skills.equip_life_weapon(state, TW, TOOL_NO), 0)
        self.assertEqual(state['anqi_data'],
                         {'life_equip_no': TOOL_NO, 'life_equip_open_umbrella': 0})
        before = deepcopy(state)
        self.assertEqual(life_skills.open_umbrella(state, TW),
                         life_skills.INTER_COM_CAN_NOT_USE)
        for number in (999999, 'x', None, True):
            self.assertEqual(life_skills.equip_life_weapon(state, TW, number),
                             life_skills.INTER_COM_CAN_NOT_USE, number)
        self.assertEqual(state, before)

    def test_open_umbrella_needs_an_equipped_umbrella(self):
        state = character()
        before = deepcopy(state)
        self.assertEqual(life_skills.open_umbrella(state, TW),
                         life_skills.INTER_COM_CAN_NOT_USE)
        state['anqi_data']['life_equip_no'] = 348001  # 破旧的罐子 hand_use 21
        before = deepcopy(state)
        self.assertEqual(life_skills.open_umbrella(state, TW),
                         life_skills.INTER_COM_CAN_NOT_USE)
        self.assertEqual(state, before)


class FreeCompose(unittest.TestCase):
    def test_id18_success_and_fail_outcomes(self):
        state = character()
        day_play.grant(state, TW, {341011: 1}, bound=True)
        err, out = life_skills.free_compose(state, TW, 18, {341011: 1}, rng=FakeRng(value=0.0))
        self.assertEqual((err, out), (0, {303001: 1}))
        self.assertEqual(count(state, 341011), 0)
        self.assertFalse(list(item_entries(state['identity_stuffs_data'])))
        self.assertEqual([(s['No'], s['wrap_count']) for _, s in item_entries(state['diamond_stuffs_data'])],
                         [(303001, 1)])
        SCHEMA.validate(state)
        fail = character()
        put(fail, 341011, 1, slot=1)
        err, out = life_skills.free_compose(fail, TW, 18, [(341011, 1)], rng=FakeRng(value=0.99))
        self.assertEqual((err, out), (0, {301022: 1}))
        self.assertEqual(count(fail, 341011), 0)
        self.assertEqual(count(fail, 301022), 1)
        bare = character()
        put(bare, 341011, 1, slot=1)
        self.assertEqual(life_skills.free_compose(bare, TW, 18, [341011],
                                                  rng=FakeRng(value=0.0)), (0, {303001: 1}))

    def test_id4_total_min_and_materials_aggregation(self):
        state = character()
        for slot, number in enumerate((341002, 341003, 341004, 341005, 341006), start=1):
            put(state, number, 1, slot=slot)
        before = deepcopy(state)
        short = {341002: 1, 341003: 1, 341004: 1, 341005: 1, 341006: 1}
        self.assertEqual(life_skills.free_compose(state, TW, 4, short, rng=FakeRng())[0], 31)
        self.assertEqual(state, before)
        self.assertEqual(life_skills.free_compose(state, TW, 4, {341002: 2, 341003: 1, 341004: 1},
                                                  rng=FakeRng())[0], 31)
        put(state, 341002, 1, slot=10)
        rng = FakeRng(value=0.99)
        err, out = life_skills.free_compose(state, TW, 4, {341002: 2, 341003: 1, 341004: 1,
                                                          341005: 1, 341006: 1}, rng=rng)
        self.assertEqual((err, out), (0, {902001: 1}))
        for number in (341002, 341003, 341004, 341005, 341006):
            self.assertEqual(count(state, number), 0, number)
        self.assertEqual(count(state, 902001), 1)

    def test_duplicate_key_stuff_aggregates_minimum(self):
        state = character()
        put(state, 326153, 1, slot=1)
        put(state, 326154, 1, slot=2)
        before = deepcopy(state)
        self.assertEqual(life_skills.free_compose(state, TW, 7510, {326153: 1, 326154: 1},
                                                  rng=FakeRng())[0], 31)
        self.assertEqual(state, before)
        put(state, 326153, 1, slot=3)
        err, out = life_skills.free_compose(state, TW, 7510, {326153: 2, 326154: 1},
                                            rng=FakeRng(value=0.5))
        self.assertEqual((err, out), (0, {372014: 1}))
        self.assertEqual(count(state, 326153), 0)
        self.assertEqual(count(state, 326154), 0)
        self.assertEqual(count(state, 372014), 1)

    def test_zero_minimum_entries_stay_optional(self):
        mins = {341149: 2, 341152: 1, 341153: 1, 341154: 3, 341155: 2, 341156: 5}
        state = character()
        slot = 1
        for number, amount in mins.items():
            put(state, number, amount, slot=slot)
            slot += 1
        before = deepcopy(state)
        self.assertEqual(life_skills.free_compose(state, TW, 363, {341142: 1},
                                                  rng=FakeRng())[0], 31)
        self.assertEqual(state, before)
        put(state, 341142, 1, slot=20)
        rng, expected_rng = FakeRng(value=0.1), FakeRng(value=0.1)
        err, out = life_skills.free_compose(state, TW, 363, mins, rng=rng)
        self.assertEqual(err, 0)
        self.assertEqual(out, day_play.roll(TW, 50050, 100, expected_rng))
        self.assertEqual(count(state, 341142), 1)

    def test_rate_one_and_unknown_entries(self):
        state = character()
        for slot, number in enumerate((396001, 396002, 396003, 396004, 396015), start=1):
            put(state, number, 3, slot=slot)
        before = deepcopy(state)
        self.assertEqual(life_skills.free_compose(state, TW, 25, {396001: 3},
                                                  rng=FakeRng())[0], 31)
        self.assertEqual(state, before)
        pairs = [(number, 3) for number in (396001, 396002, 396003, 396004, 396015)]
        err, out = life_skills.free_compose(state, TW, 25, pairs, rng=FakeRng(value=0.999))
        self.assertEqual((err, out), (0, {378010: 1}))
        for number in (396001, 396002, 396003, 396004, 396015):
            self.assertEqual(count(state, number), 0, number)
        self.assertEqual(count(state, 378010), 1)

    def test_bad_formula_materials_and_missing_stock(self):
        state = character()
        before = deepcopy(state)
        for formula in (999999, '18', True, None):
            self.assertEqual(life_skills.free_compose(state, TW, formula, {341011: 1},
                                                      rng=FakeRng())[0], 109463, formula)
        for bad in (1, {'341011': -1}, {341011: 0}, [(341011, '1')], None, {341011: True},
                    [341011, 1], {'²': 1}, {'1' * 5000: 1}):
            self.assertEqual(life_skills.free_compose(state, TW, 18, bad, rng=FakeRng())[0],
                             109314, bad)
        self.assertEqual(life_skills.free_compose(state, TW, 18, {341012: 1},
                                                  rng=FakeRng())[0], 109314)
        self.assertEqual(life_skills.free_compose(state, TW, 18, [], rng=FakeRng())[0], 31)
        self.assertEqual(life_skills.free_compose(state, TW, 18, {341011: 1},
                                                  rng=FakeRng())[0], 31)
        self.assertEqual(state, before)

    def test_full_bag_rejects_without_consuming_materials(self):
        rows = dict(TW.rows['com_free_compose_data'])
        rows[999999] = {'key_stuff': (341011,), 'key_stuff_min': (1,),
                        'all_stuff_total_min': 1, 'rate': 1.0,
                        'final_suc_stuff': (10061, 10063, 30001, 30002),
                        'final_fail_stuff': None}
        tw = TwData(rows={**TW.rows, 'com_free_compose_data': rows})
        state = character()
        for slot in range(1, 40):
            put(state, 206064, 1, slot=slot)
        put(state, 341011, 1, slot=40)
        before = deepcopy(state)
        err, out = life_skills.free_compose(state, tw, 999999, {341011: 1}, rng=FakeRng())
        self.assertEqual((err, out), (life_skills.BAG_FULL, {}))
        self.assertEqual(state, before)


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
        self.path = Path(temp.name) / 'life.db'

    def harness(self, **kwargs):
        harness = Harness(self.path, **kwargs)
        self.addCleanup(lambda: harness.db.__exit__())
        return harness

    async def test_learn_collect_accelerate_finish_flow_and_relog(self):
        game = self.harness()
        self.assertEqual(await game.call('interact_com_learn_skill', 0, 1, 1),
                         [('interact_com_learn_skill_back', [0, {'data': [0, 1]}])])
        state = game.state()
        self.assertEqual(state['interactcom_skill']['collect_skill'], {1: [1, 0]})
        self.assertEqual(state['base']['gold'], 1000)
        self.assertEqual(await game.call('rpc_interactcom_collect', 1001, TOOL),
                         [('rpc_interactcom_collect_back', [0])])
        self.assertEqual(game.state()['interactcom_skill']['collect'],
                         {'entity_id': 1001, 'tool_id': TOOL_NO, 'skill_id': 1, 'accelerate': 0})
        self.assertEqual(await game.call('rpc_interactcom_collect_accelerate', 1001, 0),
                         [('rpc_interactcom_collect_accelerate_back',
                           [0, {'collect_id': 1001, 'accelerate_level': 0}])])
        self.assertEqual(game.state()['interactcom_skill']['collect']['accelerate'], 1)
        self.assertEqual(await game.call('rpc_interactcom_collect_accelerate', 1001, 0),
                         [('rpc_interactcom_collect_accelerate_back',
                           [152515, {'collect_id': 1001, 'accelerate_level': 0}])])
        self.assertEqual(await game.call('rpc_ahead_finish_collect', 1001),
                         [('rpc_interactcom_finish_collect_back', [0])])
        state = game.state()
        self.assertEqual(state['interactcom_skill']['collect'], {})
        self.assertEqual(state['interactcom_skill']['collect_skill'], {1: [1, 3]})
        game.relog()
        state = game.state()
        self.assertEqual(state['interactcom_skill']['collect_skill'], {1: [1, 3]})
        self.assertEqual(state['base']['gold'], 1000)
        self.assertEqual(await game.call('rpc_ahead_finish_collect', 1001),
                         [('rpc_interactcom_finish_collect_back', [109306])])
        self.assertEqual(await game.call('rpc_interactcom_collect', 1002, '348033'),
                         [('rpc_interactcom_collect_back', [109310])])
        self.assertEqual(await game.call('interact_com_learn_skill', '合成技能', 1, 1),
                         [('interact_com_learn_skill_back', [0, {'data': [1, 1]}])])
        state = game.state()
        self.assertEqual(state['interactcom_skill']['compose_skill'], {1: [1, 0]})
        self.assertEqual(state['base']['gold'], 0)
        self.assertEqual(await game.call('interact_com_learn_skill', 1, 4, 1),
                         [('interact_com_learn_skill_back', [22, {'data': [1, 4]}])])

    async def test_occupy_release_build_info_and_water_level(self):
        game = self.harness()
        self.assertEqual(await game.call('rpc_interactcom_occupy_use', 501),
                         [('rpc_interactcom_occupy_use_back', [0])])
        self.assertEqual(game.state()['interactcom_skill']['occupy'], {501: 1})
        self.assertEqual(await game.call('rpc_interactcom_occupy_use', 502),
                         [('rpc_interactcom_occupy_use_back', [109320])])
        self.assertEqual(await game.call('rpc_interactcom_release_use', 501), [])
        self.assertEqual(game.state()['interactcom_skill']['occupy'], {})
        self.assertEqual(await game.call('rpc_interactcom_release_use', 999), [])
        self.assertEqual(await game.call('rpc_interactcom_get_build_interactcom_info', 1),
                         [('rpc_interactcom_get_build_interactcom_info_back', [0, {'data': {}}])])
        self.assertEqual(await game.call('life_attr_hum_modify_water_level', 4), [])
        self.assertEqual(game.state()['life_attr_data']['water_level'], 4)
        game.relog()
        stored = game.state()['life_attr_data']
        self.assertEqual(stored['water_level'], 4)
        self.assertEqual(stored.get('hum_suffer', 0), 0)
        self.assertEqual(await game.call('life_attr_hum_modify_water_level', 3), [])
        self.assertEqual(game.state()['life_attr_data']['water_level'], 4)

    async def test_life_equips_routes_and_relog(self):
        state = character()
        state['equip_stuffs_data'][KEY_A] = life_item(191011, index=0)
        game = self.harness(state=state)
        self.assertEqual(await game.call('rpc_life_equips_open_suit_fangan'),
                         [('rpc_life_equips_open_suit_fangan_back', [0])])
        self.assertEqual(game.state()[LIFE]['life_equip_suit_open'], 1)
        self.assertEqual(await game.call('rpc_life_equips_equip_stuff', KEY_A, 1),
                         [('rpc_life_equips_equip_stuff_back', [0])])
        life = game.state()[LIFE]
        self.assertEqual((life[KEY_A]['life_equip_suit_no'], life[KEY_A]['index']), (1, 0))
        self.assertNotIn(KEY_A, game.state()['equip_stuffs_data'])
        self.assertEqual(await game.call('rpc_life_equip_active_suit_fangan', 1, 1), [])
        self.assertEqual(game.state()[LIFE]['fangan_open_by_user'], {1: 1})
        self.assertEqual(await game.call('rpc_life_equip_clear_destroy_record'), [])
        game.relog()
        life = game.state()[LIFE]
        self.assertEqual(life['life_equip_suit_open'], 1)
        self.assertEqual(life[KEY_A]['life_equip_suit_no'], 1)
        self.assertEqual(life['fangan_open_by_user'], {1: 1})
        self.assertNotIn(KEY_A, game.state()['equip_stuffs_data'])
        self.assertEqual(await game.call('rpc_life_equips_equip_stuff', KEY_A, 2),
                         [('rpc_life_equips_equip_stuff_back', [109507])])

    async def test_life_weapon_and_umbrella_routes_and_relog(self):
        game = self.harness()
        self.assertEqual(await game.call('rpc_life_equip_equip', UMBRELLA), [])
        self.assertEqual(game.state()['anqi_data'],
                         {'life_equip_no': UMBRELLA, 'life_equip_open_umbrella': 0})
        self.assertEqual(await game.call('rpc_life_equip_open_umbrella'), [])
        self.assertEqual(game.state()['anqi_data'],
                         {'life_equip_no': UMBRELLA, 'life_equip_open_umbrella': 1})
        game.relog()
        self.assertEqual(game.state()['anqi_data'],
                         {'life_equip_no': UMBRELLA, 'life_equip_open_umbrella': 1})
        self.assertEqual(await game.call('rpc_life_equip_equip', TOOL_NO), [])
        self.assertEqual(game.state()['anqi_data'],
                         {'life_equip_no': TOOL_NO, 'life_equip_open_umbrella': 0})
        self.assertEqual(await game.call('rpc_life_equip_open_umbrella'), [])
        self.assertEqual(game.state()['anqi_data']['life_equip_open_umbrella'], 0)
        self.assertEqual(await game.call('rpc_life_equip_equip', 999999), [])
        self.assertEqual(game.state()['anqi_data']['life_equip_no'], TOOL_NO)

    async def test_fail_closed_before_schema_merge(self):
        pre_state = character()
        for root in p7_life_craft.ROOTS:
            pre_state.pop(root)
        game = self.harness(schema=PRE_SCHEMA, state=pre_state)
        before = game.state()
        calls = {
            'interact_com_learn_skill': (0, 1, 1), 'rpc_interactcom_collect': (1001, TOOL),
            'rpc_interactcom_collect_accelerate': (1001, 0), 'rpc_ahead_finish_collect': (1001,),
            'rpc_interactcom_occupy_use': (501,), 'rpc_interactcom_release_use': (501,),
            'rpc_interactcom_get_build_interactcom_info': (1,),
            'life_attr_hum_modify_water_level': (4,),
            'rpc_life_equips_equip_stuff': (KEY_A, 1), 'rpc_life_equips_open_suit_fangan': (),
            'rpc_life_equip_active_suit_fangan': (1, 1), 'rpc_life_equip_clear_destroy_record': (),
            'rpc_life_equip_equip': (UMBRELLA,), 'rpc_life_equip_open_umbrella': (),
            'rpc_identity_work_talent_upgrade': (1,), 'rpc_identity_work_talent_inlay': (1, KEY_A),
            'rpc_identity_work_talent_inlay_off': (1,),
            'rpc_identity_work_talent_authenticate': (KEY_A,),
            'rpc_identity_work_talent_skill_activate': (1,),
            'rpc_identity_work_clean_read_point': (1,), 'rpc_forge_equip': (101160, 311001, 1, -1),
        }
        self.assertEqual(set(calls), set(imp_life_craft.ROUTE_NAMES))
        for name, args in calls.items():
            self.assertEqual(await game.call(name, *args), [], name)
            root = imp_life_craft.ROUTE_INFO[name][0]
            reason = ('life_craft_roots_not_integrated' if root in PRE_SCHEMA.children
                      else 'daily_roots_not_integrated')
            self.assertEqual(game.gaps[-1], (name, reason), name)
        self.assertEqual(game.state(), before)

    async def test_malformed_arguments_answer_error_codes(self):
        game = self.harness()
        self.assertEqual(await game.call('interact_com_learn_skill', 'bad', 'x', 1),
                         [('interact_com_learn_skill_back', [103008, {'data': [0, 0]}])])
        self.assertEqual(await game.call('rpc_interactcom_collect', 'x', 'abc'),
                         [('rpc_interactcom_collect_back', [109306])])
        self.assertEqual(await game.call('rpc_interactcom_collect_accelerate', 'x', 'y'),
                         [('rpc_interactcom_collect_accelerate_back',
                           [152512, {'collect_id': 0, 'accelerate_level': 0}])])
        self.assertEqual(await game.call('rpc_life_equips_equip_stuff', 123, 'x'),
                         [('rpc_life_equips_equip_stuff_back', [112011])])
        self.assertEqual(await game.call('life_attr_hum_modify_water_level', '1'), [])
        self.assertEqual(game.state()['life_attr_data']['water_level'], 0)
        self.assertEqual(game.state()['base']['gold'], 2000)
