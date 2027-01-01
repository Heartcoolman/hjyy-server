"""TW meridian progression, schema, AP_* bonuses and owner RPC delivery."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from generated import common_pb2 as pb

from hjyy.config import Config
from hjyy.diagnostics import replay
from hjyy.entities.avatar_members import imp_jingmai
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol import rpc_index
from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.services import equipment, formula, growth, jingmai, p8_jieyi
from hjyy.services.attribute_panel import ATTR_REQUEST, AttributePanel
from hjyy.services.runtime import World
from hjyy.services.tables import TableError
from hjyy.services.task_items import item_entries
from hjyy.services.tw_data import TwData
from hjyy.app import Server
from hjyy.storage.models import Character
from hjyy.sync.delta import Change, Op
from hjyy.sync.engine import Properties
from hjyy.sync.live import (
    CATALOG, LIVE_VERSION, FieldError, _validate_jingmai, validate_live,
)
from hjyy.sync.schema import View
from hjyy.sync.store import _restore
from hjyy.sync.tw_permissions import empty_plans, verify_permissions


def count_of(state, number):
    return sum(item['wrap_count'] for _, item in item_entries(state.get(jingmai.BAG, {}))
               if item.get('No') == number)


def effect(tw, xuewei_id, stage, school):
    table = tw.rows['jingmai_lvup_effect']
    return (table.get(f'{xuewei_id}_{stage}_{school}')
            or table.get(f'{xuewei_id}_{stage}_0') or {})


def make_state(tw, *, level=30, school=1, old_school=0, gold=0):
    state = dict(base=dict(school=school, level=level, exp=tw.level_start(level)),
                 attr=dict(HP=100, HP_MAX=100))
    if old_school:
        state['base']['old_school'] = old_school
    equipment.initialize(state, tw)
    state[jingmai.DATA] = empty_plans()
    growth.initialize(state, tw)
    if gold:
        state['base']['gold'] = gold
    return state


class JingmaiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        growth.check_tables(cls.tw)
        cls.bag = jingmai.JingmaiBag.load(cls.tw)

    def character(self, *, level=30, school=1, old_school=0, gold=0, bag=True):
        state = make_state(self.tw, level=level, school=school,
                           old_school=old_school, gold=gold)
        if bag:
            self.bag.initialize(state)
        return state

    def assert_unchanged(self, state, before, err, expected):
        self.assertEqual(err, expected)
        self.assertEqual(state, before)


class JingmaiSchemaTests(JingmaiCase):
    def test_schema_permissions_empty_plans_and_replay_contract(self):
        verify_permissions(CATALOG)
        for root in (jingmai.DATA, jingmai.BAG):
            rule = CATALOG.children[root]
            self.assertEqual(int(rule.flags), 10)
            self.assertTrue(rule.allows(View.OWNER))
            self.assertTrue(rule.allows(View.STORE))
            self.assertFalse(rule.allows(View.OBSERVER))
        plans = empty_plans()
        self.assertEqual(plans, {n: dict(ID=n, No=n, points={}, lines={}) for n in range(1, 11)})
        self.assertEqual(jingmai._blank_data(self.tw), plans)
        for plan in plans.values():
            self.assertEqual(set(plan), {'ID', 'No', 'points', 'lines'})
        self.assertNotIn('status', plans[1])
        self.assertNotIn('jm_group_lock_status', plans)
        state = self.character()
        self.assertEqual(state[jingmai.DATA], plans)
        self.assertEqual(CATALOG.project(state, View.OWNER)[jingmai.DATA], plans)
        observer = CATALOG.project(state, View.OBSERVER)
        self.assertNotIn(jingmai.DATA, observer)
        self.assertNotIn(jingmai.BAG, observer)

        def encode(fields):
            message = pb.AreaCreateEntityMsg()
            message.props.props.extend(assignments(fields))
            return message.SerializePartialToString()

        public = {'base': {'level': 1}}
        self.assertEqual(replay.check_avatar(encode(dict(public, jingmai_data=plans))), 10)
        progressed = deepcopy(plans)
        progressed[1]['points'][1001] = dict(
            ID=1001, is_unlocked=1, stage=1, is_active=1)
        payload = encode(dict(public, jingmai_data=progressed))
        self.assertEqual(replay.check_avatar(payload, owner_plans=progressed), 9)
        with self.assertRaises(ValueError):
            replay.check_avatar(payload)
        with self.assertRaises(ValueError):
            replay.check_avatar(payload, public)
        with self.assertRaises(ValueError):
            replay.check_avatar(payload, public, owner_plans=progressed)
        with self.assertRaises(ValueError):
            replay.check_avatar(encode(dict(public, jingmai_data=plans)), owner_plans=progressed)

    def test_jingmai_schema_and_live_validation(self):
        state = self.character()
        state[jingmai.DATA][1]['points'][1001] = dict(
            ID=1001, is_unlocked=1, stage=1, is_active=1)
        state[jingmai.DATA][1]['lines'][1002] = dict(ID=1002, exp=50)
        state[jingmai.DATA]['jm_group_lock_status'] = {2: 1}
        state[jingmai.DATA]['status'] = 5
        state[jingmai.DATA]['jm_attr_cand'] = {}
        CATALOG.validate(state)
        _validate_jingmai(state[jingmai.DATA])
        saved = CATALOG.project(state, View.STORE)
        self.assertEqual(saved[jingmai.DATA][1]['points'][1001]['ID'], 1001)
        self.assertEqual(saved[jingmai.DATA]['jm_group_lock_status'], {2: 1})

        for mutate in (
                lambda d: d[1]['points'][1001].update(ID=1002),
                lambda d: d[1]['lines'][1002].update(ID=1003),
                lambda d: d[1]['lines'][1002].update(exp=-1),
                lambda d: d[1].update(ID=2),
                lambda d: d[1].update(No=2),
                lambda d: d.update({11: dict(ID=11, No=11, points={}, lines={})}),
                lambda d: d.update({0: dict(ID=0, No=0, points={}, lines={})})):
            bad = deepcopy(state[jingmai.DATA])
            mutate(bad)
            with self.subTest(mutate=mutate), self.assertRaises(FieldError):
                _validate_jingmai(bad)

        for mutate in (
                lambda d: d.update({'status': 'bad'}),
                lambda d: d[1]['points'][1001].update(unknown=1),
                lambda d: d[1]['lines'][1002].update(unknown=1),
                lambda d: d[1]['points'].update({'1001': dict(ID=1001)}),
                lambda d: d['jm_group_lock_status'].update({'2': 1}),
                lambda d: d[1].update(lines={'1002': dict(ID=1002, exp=1)})):
            bad = deepcopy(state)
            mutate(bad[jingmai.DATA])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                CATALOG.validate(bad)

        # The real catalog key set remains accepted as an empty owner checkpoint.
        live_state = self._prepared(with_progress=False)
        validate_live(live_state, CATALOG)
        progressed = deepcopy(live_state)
        progressed['jingmai_data'][1]['points'][1001] = dict(
            ID=1001, is_unlocked=1, stage=1, is_active=1)
        validate_live(progressed, CATALOG)
        bad_live = deepcopy(progressed)
        bad_live['jingmai_data'][1]['lines'][1002] = dict(ID=1002, exp=-1)
        with self.assertRaises(FieldError):
            validate_live(bad_live, CATALOG)

    def _prepared(self, *, with_progress=False):
        # A complete CATALOG document without starting a listener.
        state = self.character()
        state.update(
            hostnum=74,
            equip_views=dict(hide_weapon=False),
            jump=dict(JP=0.0, JP_resume_ts=0.0, JP_resume_speed=0.0,
                      JP_resume_accelerated_speed=0.0, is_promoter=0, fyzb_cd_data={},
                      InWater=0, InDeepWater=0),
            tasks_data={}, tasks_finish_map={}, normal_stuffs_data={'capacity': 40},
            drug_data=dict(food_hp_cd=0, food_mp_cd=0, drug_hp_cd=0, drug_mp_cd=0),
            recovery_timers={},
            mounts_data={'has_mounts': {}, 'dress_mount': -1, 'dress_mounts': {}},
            mount=dict(is_riding=False, used_mount='', riding_mode=0, is_flying=False),
            player_setting_data={
                key: False if key.endswith('_auto') else 0.0 if key.endswith('_rat') else 0
                for key in CATALOG.children['player_setting_data'].children},
            base=dict(state['base'], nickname='经脉', body_type=1, dead_client_info={},
                      server_hostnum=74, face_info_version=1, GraphParameters={}),
        )
        state['attr']['QINGGONG_VALUE'] = 100
        self.bag.initialize(state)
        return state

    def test_bag_real_materials_and_grant_validation(self):
        self.assertEqual((self.bag.slots, self.bag.max_slots), (50, 2000))
        config = self.tw.get('stuff_config', 31)
        self.assertEqual((self.bag.slots, self.bag.max_slots),
                         (config['initial_num'], config['num_cap']))
        for number in (301704, 301705, 3013001, 3013101, 3013008, 3013108):
            self.assertTrue(jingmai.is_jingmai(self.tw, number))
        for number in (0, -1, True, '301705', 700203, 1, None):
            self.assertFalse(jingmai.is_jingmai(self.tw, number))
        state = self.character()
        before = deepcopy(state)
        with self.assertRaises(TableError):
            self.bag.grant(state, 700203, 1)
        self.assertEqual(state, before)
        self.bag.grant(state, 301705, 25)
        self.bag.grant(state, 301704, 3)
        self.bag.validate(state)
        self.assertEqual(count_of(state, 301705), 25)
        self.assertEqual(count_of(state, 301704), 3)
        self.assertEqual(len(list(item_entries(state[jingmai.BAG]))), 2)
        for _, item in item_entries(state[jingmai.BAG]):
            self.assertTrue(item['index'] >= 1)
            self.assertTrue(item['wrap_count'] > 0)
        CATALOG.validate(state)
        with self.assertRaises(TableError):
            jingmai.JingmaiBag.load(TwData({
                'stuff_config': {31: {'no': 30, 'initial_num': 50}},
            }))
        with self.assertRaises(TableError):
            self.bag.limits(700203)


class JingmaiBonusTests(JingmaiCase):
    def test_all_twenty_ap_leaves_and_real_effect_totals(self):
        leaves = {node[1] for node in formula.graphs()['player']['nodes']
                  if isinstance(node, (list, tuple)) and node
                  and node[0] == 'NameExpr' and isinstance(node[1], str)
                  and node[1].startswith('AP_')}
        self.assertEqual(leaves, {'AP_' + name for name in jingmai.AP_ATTRS})
        self.assertEqual(len(leaves), 20)
        points = [
            (4, 4009), (10, 10001), (10, 10002), (10, 10003), (10, 10004),
            (10, 10005), (10, 10006), (10, 10007), (10, 10008), (10, 10009),
            (2, 2003), (9, 9001),
        ]
        state = dict(base=dict(school=1), jingmai_data=empty_plans())
        expected = {}
        ap = jingmai.AP_ATTRS
        for plan_id, xuewei_id in points:
            state['jingmai_data'][plan_id]['points'][xuewei_id] = dict(
                ID=xuewei_id, is_unlocked=1, stage=1, is_active=1)
            row = effect(self.tw, xuewei_id, 1, 1)
            for key, value in row.items():
                if type(value) not in (int, float) or isinstance(value, bool):
                    continue
                if key == 'xiuwei':
                    expected['XIUWEI'] = expected.get('XIUWEI', 0) + value
                elif key == 'MAIN_ATK_MIN':
                    expected['P_ATK_MIN'] = expected.get('P_ATK_MIN', 0) + value
                elif key == 'MAIN_ATK_MAX':
                    expected['P_ATK_MAX'] = expected.get('P_ATK_MAX', 0) + value
                elif key in ap:
                    expected[key] = expected.get(key, 0) + value
        bonuses = jingmai.bonuses(state, self.tw)
        self.assertEqual(set(bonuses), set(ap))
        self.assertEqual(bonuses, expected)
        self.assertGreater(bonuses['HP_MAX'], 0)
        self.assertEqual(bonuses, jingmai.bonuses(state, self.tw.rows))

    def test_active_stage_school_and_fallback_rules(self):
        state = dict(base=dict(school=1), jingmai_data=empty_plans())
        point = state['jingmai_data'][1]['points'][1001] = dict(
            ID=1001, is_unlocked=1, stage=1, is_active=1)
        self.assertEqual(jingmai.bonuses(state, self.tw),
                         dict(HP_MAX=43, HIT_RE=5, PVP_DMG_UP=5))
        for field, value in (('is_active', 0), ('is_unlocked', 0), ('stage', 0),
                             ('stage', -1), ('stage', True)):
            trial = deepcopy(state)
            trial['jingmai_data'][1]['points'][1001][field] = value
            self.assertEqual(jingmai.bonuses(trial, self.tw), {}, (field, value))
        trial = deepcopy(state)
        trial['jingmai_data'][1]['points'][1001] = 'invalid'
        self.assertEqual(jingmai.bonuses(trial, self.tw), {})
        trial = deepcopy(state)
        trial['jingmai_data'][1]['points']['bad'] = dict(
            ID='bad', is_unlocked=1, stage=1, is_active=1)
        self.assertEqual(jingmai.bonuses(trial, self.tw),
                         dict(HP_MAX=43, HIT_RE=5, PVP_DMG_UP=5))
        self.assertEqual(jingmai.bonuses(dict(base=dict(school=1)), self.tw), {})
        self.assertEqual(jingmai.bonuses(dict(base=dict(school=1), jingmai_data=[]), self.tw), {})

        # School-specific rows and physical/magic MAIN_ATK variants.
        for school, expected in (
                (1, dict(HP_MAX=43, HIT=6, PVP_DMG_UP=5)),
                (3, dict(M_DEF=7, HP_MAX=131, CRI_RE=4, PVP_DMG_UP=5)),
                (10, dict(HP_MAX=242, HIT=3, PVP_DMG_UP=5))):
            state = dict(base=dict(school=school), jingmai_data=empty_plans())
            state['jingmai_data'][1]['points'][1002] = dict(
                ID=1002, is_unlocked=1, stage=1, is_active=1)
            self.assertEqual(jingmai.bonuses(state, self.tw), expected, school)

        for old_school, keys in ((1, ('P_ATK_MAX', 'P_ATK_MIN')),
                                 (3, ('M_ATK_MAX', 'M_ATK_MIN'))):
            state = dict(base=dict(school=10, old_school=old_school),
                         jingmai_data=empty_plans())
            for xuewei_id in (1006, 1007):
                state['jingmai_data'][1]['points'][xuewei_id] = dict(
                    ID=xuewei_id, is_unlocked=1, stage=1, is_active=1)
            bonuses = jingmai.bonuses(state, self.tw)
            for key in keys:
                self.assertEqual(bonuses[key], 4, (old_school, key))
            self.assertNotIn('P_ATK_MAX' if old_school == 3 else 'M_ATK_MAX', bonuses)
            self.assertEqual(bonuses['HP_MAX'], 242 * 2)
            self.assertEqual(bonuses['PVP_DMG_UP'], 10)

        # Missing school-specific row falls back to _0; strings/bools are ignored.
        fake = SimpleNamespace(rows={
            'school_attrs_summary': {1: {'atk_type': 1}},
            'second_school_base_config': {},
            'jingmai_lvup_effect': {'7_1_0': {
                'HP_MAX': 9, 'xiuwei': 2, 'PVP_DMG_UP': True,
                'MAIN_ATK_MIN': 3, 'tag': 'ignored',
            }},
        })
        state = dict(base=dict(school=1), jingmai_data=empty_plans())
        state['jingmai_data'][1]['points'][7] = dict(
            ID=7, is_unlocked=1, stage=1, is_active=1)
        self.assertEqual(jingmai.bonuses(state, fake),
                         dict(HP_MAX=9, P_ATK_MIN=3, XIUWEI=2))
        # A truthy blank fallback must not replace a missing effect with bools.
        fake.rows['jingmai_lvup_effect']['7_1_0'] = {'ok': 1, 'flag': True}
        self.assertEqual(jingmai.bonuses(state, fake), {})

    def test_growth_formula_inputs_and_recalculation(self):
        state = make_state(self.tw, level=30, school=1)
        before = deepcopy(state)
        self.assertNotIn('AP_HP_MAX', growth.formula_inputs(state, self.tw))
        state['jingmai_data'][1]['points'][1001] = dict(
            ID=1001, is_unlocked=1, stage=1, is_active=1)
        inputs = growth.formula_inputs(state, self.tw)
        self.assertEqual(inputs['AP_HP_MAX'], 43)
        self.assertEqual(inputs['AP_HIT_RE'], 5)
        self.assertEqual(inputs['AP_PVP_DMG_UP'], 5)
        growth.recalculate(state, self.tw)
        for key in ('HP_MAX', 'HIT_RE', 'PVP_DMG_UP'):
            expected = effect(self.tw, 1001, 1, 1)[key]
            self.assertEqual(state['attr'][key], before['attr'][key] + expected)
        self.assertGreater(state['attr']['XIUWEI'], before['attr']['XIUWEI'])
        self.assertEqual(state['base']['max_xiuwei'], state['attr']['XIUWEI'])

        # Every AP_* output of bonuses reaches the formula input namespace.
        full = dict(base=dict(school=1), jingmai_data=empty_plans())
        for plan_id, xuewei_id in ((4, 4009), (10, 10001), (10, 10002), (10, 10003),
                                   (10, 10004), (10, 10005), (10, 10006),
                                   (10, 10007), (10, 10008), (10, 10009),
                                   (2, 2003), (9, 9001)):
            full['jingmai_data'][plan_id]['points'][xuewei_id] = dict(
                ID=xuewei_id, is_unlocked=1, stage=1, is_active=1)
        full.update(base=state['base'], attr=state['attr'], skills=state['skills'],
                    equip_stuffs_data=state['equip_stuffs_data'], equips_data=state['equips_data'])
        totals = jingmai.bonuses(full, self.tw)
        inputs = growth.formula_inputs(full, self.tw)
        for key, value in totals.items():
            self.assertEqual(inputs['AP_' + key], value)


class JingmaiServiceTests(JingmaiCase):
    def test_acceptance_unlock_line_upgrade_switch_and_group(self):
        state = self.character(level=30, school=1)
        self.bag.grant(state, 301705, 12)
        self.bag.grant(state, 301704, 30)
        base_attr = deepcopy(state['attr'])
        base_xiuwei = state['attr']['XIUWEI']

        self.assertEqual(jingmai.unlock(state, self.tw, 1, 1001), 0)
        self.assertEqual(count_of(state, 301705), 11)
        self.assertEqual(state['jingmai_data'][1]['points'][1001],
                         dict(ID=1001, is_unlocked=1, stage=1, is_active=1))
        row = effect(self.tw, 1001, 1, 1)
        for key in ('HP_MAX', 'HIT_RE', 'PVP_DMG_UP'):
            self.assertEqual(state['attr'][key], base_attr[key] + row[key])
        self.assertGreater(state['attr']['XIUWEI'], base_xiuwei)
        self.assertEqual(state['base']['max_xiuwei'], max(base_attr['XIUWEI'], state['attr']['XIUWEI']))

        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.unlock(state, self.tw, 1, 1002),
                              jingmai.ERR_JM_UNLOCK_LACK_EXP)
        self.assertEqual(jingmai.line_exp_by_stuff(state, self.tw, 1, 1002, 301705, 20), 0)
        self.assertEqual(count_of(state, 301705), 6)  # 5 bottles fill exactly 50/50.
        self.assertEqual(state['jingmai_data'][1]['lines'][1002], dict(ID=1002, exp=50))
        self.assertEqual(state['attr'], before['attr'])
        before = deepcopy(state)
        self.assert_unchanged(
            state, before,
            jingmai.line_exp_by_stuff(state, self.tw, 1, 1002, 301705, 1),
            jingmai.ERR_JM_LINE_EXP_ALREADY_MAX)

        attr_before = deepcopy(state['attr'])
        xiuwei_before = state['attr']['XIUWEI']
        self.assertEqual(jingmai.unlock(state, self.tw, 1, 1002), 0)
        self.assertEqual(count_of(state, 301704), 29)
        self.assertEqual(state['jingmai_data'][1]['points'][1002]['is_active'], 1)
        row = effect(self.tw, 1002, 1, 1)
        for key in ('HP_MAX', 'HIT', 'PVP_DMG_UP'):
            self.assertEqual(state['attr'][key], attr_before[key] + row[key])
        self.assertGreater(state['attr']['XIUWEI'], xiuwei_before)

        attr_before = deepcopy(state['attr'])
        xiuwei_before = state['attr']['XIUWEI']
        self.assertEqual(jingmai.upgrade(state, self.tw, 1, 1001), 0)
        self.assertEqual(count_of(state, 301704), 28)
        self.assertEqual(state['jingmai_data'][1]['points'][1001]['stage'], 2)
        first = effect(self.tw, 1001, 1, 1)
        second = effect(self.tw, 1001, 2, 1)
        for key in ('HP_MAX', 'HIT_RE', 'PVP_DMG_UP'):
            self.assertEqual(state['attr'][key], attr_before[key] + second[key] - first[key])
        self.assertGreater(state['attr']['XIUWEI'], xiuwei_before)

        # A seeded active 1011 opens its two same-group branches.
        state['jingmai_data'][1]['points'][1011] = dict(
            ID=1011, is_unlocked=1, stage=1, is_active=1)
        self.assertEqual(jingmai.unlock(state, self.tw, 1, 1012), 0)
        self.assertEqual(count_of(state, 301704), 18)
        self.assertEqual(state['jingmai_data'][1]['points'][1012]['is_active'], 1)
        self.assertEqual(jingmai.unlock(state, self.tw, 1, 1014), 0)
        self.assertEqual(count_of(state, 301704), 8)
        self.assertEqual(state['jingmai_data'][1]['points'][1014]['is_active'], 0)

        with patch('hjyy.services.growth.recalculate', wraps=growth.recalculate) as recalc:
            self.assertEqual(jingmai.switch(state, self.tw, 1, 1014, 1012), 0)
            recalc.assert_called_once_with(state, self.tw)
        self.assertEqual(count_of(state, 301704), 7)
        self.assertEqual(state['jingmai_data'][1]['points'][1012]['is_active'], 0)
        self.assertEqual(state['jingmai_data'][1]['points'][1014]['is_active'], 1)
        self.assertEqual(jingmai.switch(state, self.tw, 1, 1012, 1014), 0)
        self.assertEqual(state['jingmai_data'][1]['points'][1012]['is_active'], 1)
        self.assertEqual(state['jingmai_data'][1]['points'][1014]['is_active'], 0)

        before = deepcopy(state)
        self.assert_unchanged(
            state, before, jingmai.check_group_lock_status(state, self.tw, 2),
            jingmai.ERR_JM_UNLOCK_LACK_COND)
        self.assertNotIn('jm_group_lock_status', state['jingmai_data'])
        state['jingmai_data'][8]['points'][8011] = dict(
            ID=8011, is_unlocked=1, stage=1, is_active=1)
        self.assertEqual(jingmai.check_group_lock_status(state, self.tw, 2), 0)
        self.assertEqual(state['jingmai_data']['jm_group_lock_status'], {2: 1})
        self.assertEqual(jingmai.check_group_lock_status(state, self.tw, 1), 0)
        self.assertEqual(state['jingmai_data']['jm_group_lock_status'], {2: 1, 1: 1})

    def test_line_exp_limits_and_unlock_atomicity(self):
        state = self.character()
        self.bag.grant(state, 301705, 20)
        self.bag.grant(state, 301704, 20)
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              jingmai.line_exp_by_stuff(state, self.tw, 1, 1002, 301705, 1),
                              jingmai.ERR_JM_POINT_LOCKED)
        for args in ((1, 1002, 301705, 0), (1, 1002, 301705, -1), (1, 1002, 301705, True),
                     (1, 1002, 301705, '1'), (1, 1001, 301705, 1), (1, 9999, 301705, 1),
                     (2, 1002, 301705, 1), (0, 1002, 301705, 1), (11, 1002, 301705, 1),
                     (True, 1002, 301705, 1), (1, True, 301705, 1), (1, '1002', 301705, 1),
                     (1, [], 301705, 1)):
            before = deepcopy(state)
            self.assert_unchanged(state, before,
                                  jingmai.line_exp_by_stuff(state, self.tw, *args),
                                  jingmai.ERR_INVALID)
        self.assertEqual(jingmai.unlock(state, self.tw, 1, 1001), 0)
        before = deepcopy(state)
        for stuff_no in (301704, 0, None, '301705'):
            self.assert_unchanged(
                state, before,
                jingmai.line_exp_by_stuff(state, self.tw, 1, 1002, stuff_no, 1),
                jingmai.ERR_INVALID)
        # The partial pour and the capping pour consume exactly the remaining doses.
        self.assertEqual(jingmai.line_exp_by_stuff(state, self.tw, 1, 1002, 301705, 1), 0)
        self.assertEqual(state['jingmai_data'][1]['lines'][1002]['exp'], 10)
        self.assertEqual(jingmai.line_exp_by_stuff(state, self.tw, 1, 1002, 301705, 100), 0)
        self.assertEqual(state['jingmai_data'][1]['lines'][1002]['exp'], 50)
        self.assertEqual(count_of(state, 301705), 14)
        before = deepcopy(state)
        self.assert_unchanged(
            state, before,
            jingmai.line_exp_by_stuff(state, self.tw, 1, 1002, 301705, 1),
            jingmai.ERR_JM_LINE_EXP_ALREADY_MAX)

        # An empty 1012 branch has no exp_max, so pouring its line is already maxed.
        state['jingmai_data'][1]['points'][1011] = dict(
            ID=1011, is_unlocked=1, stage=1, is_active=1)
        self.bag.grant(state, 301705, 5)
        before = deepcopy(state)
        self.assert_unchanged(
            state, before,
            jingmai.line_exp_by_stuff(state, self.tw, 1, 1012, 301705, 1),
            jingmai.ERR_JM_LINE_EXP_ALREADY_MAX)
        # Group 2 plans (9 and 10) are locked before check_group_lock_status.
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              jingmai.line_exp_by_stuff(state, self.tw, 9, 9002, 301705, 1),
                              jingmai.ERR_FORBIDDEN)
        self.assert_unchanged(state, before, jingmai.unlock(state, self.tw, 9, 9001),
                              jingmai.ERR_JM_UNLOCK_LACK_COND)

        # Missing bottles do not change the line or bag.
        shortage = self.character()
        self.bag.grant(shortage, 301705, 1)
        self.assertEqual(jingmai.unlock(shortage, self.tw, 1, 1001), 0)
        before = deepcopy(shortage)
        self.assert_unchanged(
            shortage, before,
            jingmai.line_exp_by_stuff(shortage, self.tw, 1, 1002, 301705, 1),
            jingmai.ERR_LACK_STUFF)

        # Unlock preflight, hidden points, ownership, already unlocked and groups.
        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.unlock(state, self.tw, 1, 1001),
                              jingmai.ERR_JM_BAD_CONDITION)
        self.assert_unchanged(state, before, jingmai.unlock(state, self.tw, 1, 1013),
                              jingmai.ERR_JM_BAD_CONDITION)
        self.assert_unchanged(state, before, jingmai.unlock(state, self.tw, 1, 1004),
                              jingmai.ERR_JM_UNLOCK_LACK_COND)
        for plan_id, xuewei_id in ((2, 1001), (1, 9999), (11, 1001), (True, 1001),
                                   (1, False), (1, '1001')):
            self.assert_unchanged(state, before,
                                  jingmai.unlock(state, self.tw, plan_id, xuewei_id),
                                  jingmai.ERR_INVALID)

        # A multi-material unlock is debited only when every required material is present.
        branch = self.character()
        branch['jingmai_data'][1]['points'][1008] = dict(
            ID=1008, is_unlocked=1, stage=1, is_active=1)
        self.bag.grant(branch, 3013001, 1)
        before = deepcopy(branch)
        self.assert_unchanged(branch, before, jingmai.unlock(branch, self.tw, 1, 1011),
                              jingmai.ERR_LACK_STUFF)
        self.bag.grant(branch, 3013101, 1)
        self.assertEqual(jingmai.unlock(branch, self.tw, 1, 1011), 0)
        self.assertEqual(count_of(branch, 3013001), 0)
        self.assertEqual(count_of(branch, 3013101), 0)
        self.assertEqual(branch['jingmai_data'][1]['points'][1011]['is_active'], 1)

    def test_upgrade_costs_limits_and_optional_gold(self):
        state = self.character()
        self.bag.grant(state, 301705, 2)
        self.bag.grant(state, 301704, 30)
        self.assertEqual(jingmai.unlock(state, self.tw, 1, 1001), 0)
        point_row = self.tw.get('jingmai_point', 1001)
        mode = point_row['xuewei_shengchong_cost_mode_id']
        costs = self.tw.get('jingmai_lvup_cost', mode)['xuewei_shengchong_cost_item']
        before_stage = deepcopy(state['attr'])
        for stage in range(2, 2 + len(costs)):
            before_count = count_of(state, 301704)
            debit = sum(amount for number, amount in costs[stage - 2] if number == 301704)
            self.assertEqual(jingmai.upgrade(state, self.tw, 1, 1001), 0)
            self.assertEqual(state['jingmai_data'][1]['points'][1001]['stage'], stage)
            self.assertEqual(count_of(state, 301704), before_count - debit)
        self.assertEqual(state['jingmai_data'][1]['points'][1001]['stage'], 6)
        self.assertGreater(state['attr']['XIUWEI'], before_stage['XIUWEI'])
        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.upgrade(state, self.tw, 1, 1001),
                              jingmai.ERR_JM_POINT_CANNOT_UPGRADE)
        self.assertEqual(jingmai.upgrade(state, self.tw, 1, 1009), jingmai.ERR_JM_POINT_LOCKED)
        for plan_id, xuewei_id in ((2, 1001), (1, 9999), (11, 1001), (True, 1001),
                                   (1, False), (1, '1001')):
            self.assert_unchanged(state, before,
                                  jingmai.upgrade(state, self.tw, plan_id, xuewei_id),
                                  jingmai.ERR_INVALID)
        before = deepcopy(state)
        state['jingmai_data'][1]['points'][1011] = dict(
            ID=1011, is_unlocked=1, stage=1, is_active=1)
        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.upgrade(state, self.tw, 1, 1011),
                              jingmai.ERR_JM_POINT_CANNOT_UPGRADE)
        state['jingmai_data'][1]['points'][1011]['stage'] = 0
        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.upgrade(state, self.tw, 1, 1011),
                              jingmai.ERR_JM_POINT_CANNOT_UPGRADE)
        state['jingmai_data'][1]['points'][1011]['stage'] = True
        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.upgrade(state, self.tw, 1, 1011),
                              jingmai.ERR_JM_POINT_CANNOT_UPGRADE)
        state['jingmai_data'][1]['points'][1011]['stage'] = 1
        state['jingmai_data'][1]['points'][1011]['is_unlocked'] = 0
        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.upgrade(state, self.tw, 1, 1011),
                              jingmai.ERR_JM_POINT_LOCKED)

        # Missing effect row and optional coin costs use the same validated path.
        rows = dict(self.tw.rows)
        rows['jingmai_lvup_effect'] = {}
        fake = SimpleNamespace(rows=rows)
        minimal = {
            'base': dict(school=1, gold=9),
            'jingmai_data': empty_plans(),
            'jingmai_stuffs_data': {
                'capacity': 50,
                'a' * 24: dict(No=301704, wrap_count=5, index=1),
            },
        }
        minimal['jingmai_data'][1]['points'][1001] = dict(
            ID=1001, is_unlocked=1, stage=1, is_active=1)
        before = deepcopy(minimal)
        self.assert_unchanged(minimal, before, jingmai.upgrade(minimal, fake, 1, 1001),
                              jingmai.ERR_JM_POINT_CANNOT_UPGRADE)

        rows['jingmai_lvup_effect'] = self.tw.rows['jingmai_lvup_effect']
        cost_row = dict(self.tw.get('jingmai_lvup_cost', mode))
        cost_row['xuewei_shengchong_cost_coin'] = (10,) * len(costs)
        lvup = dict(self.tw.rows['jingmai_lvup_cost'])
        lvup[mode] = cost_row
        rows['jingmai_lvup_cost'] = lvup
        before = deepcopy(minimal)
        self.assert_unchanged(minimal, before, jingmai.upgrade(minimal, fake, 1, 1001),
                              jingmai.ERR_LACK_GOLD)
        minimal['base']['gold'] = 10
        self.assertEqual(jingmai.upgrade(minimal, fake, 1, 1001), 0)
        self.assertEqual(minimal['base']['gold'], 0)
        self.assertEqual(minimal['jingmai_data'][1]['points'][1001]['stage'], 2)
        self.assertEqual(minimal['jingmai_stuffs_data']['a' * 24]['wrap_count'], 4)

        # Weak/zero cost values and missing bag entries are rejected atomically.
        weak = self.character()
        weak['jingmai_data'][1]['points'][1001] = dict(
            ID=1001, is_unlocked=1, stage=1, is_active=1)
        before = deepcopy(weak)
        self.assert_unchanged(weak, before, jingmai.upgrade(weak, self.tw, 1, 1001),
                              jingmai.ERR_LACK_STUFF)

    def test_switch_validation_direction_and_group_lock(self):
        state = self.character()
        state['base']['gold'] = 100
        self.bag.grant(state, 301704, 5)
        points = state['jingmai_data'][1]['points']
        points[1012] = dict(ID=1012, is_unlocked=1, stage=1, is_active=1)
        points[1014] = dict(ID=1014, is_unlocked=1, stage=1, is_active=0)
        growth.recalculate(state, self.tw)
        before_attr = deepcopy(state['attr'])
        with patch('hjyy.services.growth.recalculate', wraps=growth.recalculate) as recalc:
            self.assertEqual(jingmai.switch(state, self.tw, 1, 1014, 1012), 0)
            recalc.assert_called_once_with(state, self.tw)
        self.assertEqual(count_of(state, 301704), 4)
        self.assertEqual((points[1012]['is_active'], points[1014]['is_active']), (0, 1))
        self.assertEqual(state['attr'], before_attr)
        self.assertEqual(jingmai.switch(state, self.tw, 1, 1012, 1014), 0)
        self.assertEqual((points[1012]['is_active'], points[1014]['is_active']), (1, 0))
        self.assertEqual(count_of(state, 301704), 3)

        before = deepcopy(state)
        for args in ((1, 1014, 1014), (2, 1014, 1012), (11, 1014, 1012),
                     (True, 1014, 1012), (1, True, 1012), (1, 1014, '1012'), (1, '1014', 1012),
                     (1, [], 1012), (1, 1014, [])):
            self.assert_unchanged(state, before, jingmai.switch(state, self.tw, *args),
                                  jingmai.ERR_INVALID)
        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.switch(state, self.tw, 1, 1014, 1001),
                              jingmai.ERR_JM_POINT_LOCKED)
        # Already active target / inactive source fail before any debit.
        before = deepcopy(state)
        self.assert_unchanged(state, before, jingmai.switch(state, self.tw, 1, 1012, 1014),
                              jingmai.ERR_JM_BAD_CONDITION)
        trial = deepcopy(state)
        trial['jingmai_data'][1]['points'][1012]['is_active'] = 0
        before = deepcopy(trial)
        self.assert_unchanged(trial, before, jingmai.switch(trial, self.tw, 1, 1014, 1012),
                              jingmai.ERR_JM_BAD_CONDITION)
        # Locked target/source.
        locked = deepcopy(state)
        locked['jingmai_data'][1]['points'][1002] = dict(
            ID=1002, is_unlocked=0, stage=1, is_active=0)
        before = deepcopy(locked)
        self.assert_unchanged(locked, before, jingmai.switch(locked, self.tw, 1, 1014, 1002),
                              jingmai.ERR_JM_POINT_LOCKED)
        # Different or missing switch_valid_group.
        no_group = self.character()
        no_group['jingmai_data'][1]['points'][1001] = dict(
            ID=1001, is_unlocked=1, stage=1, is_active=1)
        no_group['jingmai_data'][1]['points'][1002] = dict(
            ID=1002, is_unlocked=1, stage=1, is_active=0)
        before = deepcopy(no_group)
        self.assert_unchanged(no_group, before, jingmai.switch(no_group, self.tw, 1, 1002, 1001),
                              jingmai.ERR_JM_BAD_CONDITION)
        # Missing material and locked high group.
        poor = deepcopy(state)
        poor[jingmai.BAG] = {'capacity': 50}
        before = deepcopy(poor)
        self.assert_unchanged(poor, before, jingmai.switch(poor, self.tw, 1, 1014, 1012),
                              jingmai.ERR_LACK_STUFF)
        group = self.character()
        group[jingmai.DATA][9]['points'][9001] = dict(
            ID=9001, is_unlocked=1, stage=1, is_active=1)
        group[jingmai.DATA][9]['points'][9002] = dict(
            ID=9002, is_unlocked=1, stage=1, is_active=0)
        before = deepcopy(group)
        self.assert_unchanged(group, before, jingmai.switch(group, self.tw, 9, 9001, 9002),
                              jingmai.ERR_FORBIDDEN)
        before = deepcopy(group)
        self.assert_unchanged(group, before, jingmai.switch(group, self.tw, 9, 9002, 9001),
                              jingmai.ERR_FORBIDDEN)

    def test_check_group_lock_status_rules(self):
        state = self.character()
        self.assertEqual(jingmai.check_group_lock_status(state, self.tw, 1), 0)
        self.assertEqual(state['jingmai_data']['jm_group_lock_status'], {1: 1})
        self.assertEqual(jingmai.check_group_lock_status(state, self.tw, 1), 0)
        self.assertEqual(state['jingmai_data']['jm_group_lock_status'], {1: 1})
        for group_id in (0, 3, -1, True, '2', None):
            before = deepcopy(state)
            self.assert_unchanged(state, before,
                                  jingmai.check_group_lock_status(state, self.tw, group_id),
                                  jingmai.ERR_INVALID)
        # Group 2 requires both points unlocked AND active.
        state['jingmai_data'][1]['points'][1011] = dict(
            ID=1011, is_unlocked=1, stage=1, is_active=0)
        state['jingmai_data'][8]['points'][8011] = dict(
            ID=8011, is_unlocked=1, stage=1, is_active=1)
        before = deepcopy(state)
        self.assert_unchanged(
            state, before, jingmai.check_group_lock_status(state, self.tw, 2),
            jingmai.ERR_JM_UNLOCK_LACK_COND)
        state['jingmai_data'][1]['points'][1011]['is_active'] = 1
        self.assertEqual(jingmai.check_group_lock_status(state, self.tw, 2), 0)
        self.assertEqual(state['jingmai_data']['jm_group_lock_status'], {1: 1, 2: 1})
        malformed = self.character()
        malformed['jingmai_data']['jm_group_lock_status'] = []
        before = deepcopy(malformed)
        self.assert_unchanged(
            malformed, before, jingmai.check_group_lock_status(malformed, self.tw, 1),
            jingmai.ERR_INVALID)

    def test_attribute_panel_updates_on_jingmai_data_delta(self):
        state = self.character(level=30, school=1)
        self.bag.grant(state, 301705, 2)
        panel = AttributePanel()
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        owner = props.join('owner', 1, 1)
        peer = props.join('peer', 1, 2)
        props.sent(props.prepare(owner))
        props.sent(props.prepare(peer))
        self.assertEqual(panel.query(props, self.tw, ATTR_REQUEST, [b'XIUWEI', b'HP_MAX'])[0],
                         'rpc_get_attr_back')
        old = dict(panel.attrs)
        with props.edit() as data:
            self.assertEqual(jingmai.unlock(data, self.tw, 1, 1001), 0)
        delivery = props.prepare(owner)
        self.assertIn('jingmai_data', {c.path[0] for c in delivery.delta})
        updates = list(panel.updates(props, self.tw, delivery))
        self.assertTrue(updates)
        self.assertEqual(updates[0][0], 'rpc_get_attr_back')
        self.assertEqual(updates[0][1]['HP_MAX'], old['HP_MAX'] + 43)
        self.assertTrue(any(name == 'rpc_xiuwei_increase' for name, _ in updates))
        self.assertEqual(updates[-1][0], 'rpc_xiuwei_increase')
        self.assertEqual(updates[-1][1]['old_xiuwei'], old['XIUWEI'])
        # Observer deliveries never receive owner-panel callbacks.
        observer = SimpleNamespace(
            audience=SimpleNamespace(view=View.OBSERVER),
            delta=(Change(Op.SET, ('jingmai_data',)),))
        self.assertEqual(list(panel.updates(props, self.tw, observer)), [])
        props.sent(delivery)

        # A jingmai_data-only delta still triggers the owner subscription.
        props2 = Properties(2, CATALOG, LIVE_VERSION, {
            **state, 'jingmai_data': state['jingmai_data'], 'attr': state['attr'] | {
                'XIUWEI': state['attr']['XIUWEI'], 'HP_MAX': state['attr']['HP_MAX']},
        })
        panel2 = AttributePanel()
        panel2.attrs = {'XIUWEI': state['attr']['XIUWEI'] - 1, 'HP_MAX': state['attr']['HP_MAX'] - 1}
        delivery2 = SimpleNamespace(
            audience=SimpleNamespace(view=View.OWNER),
            delta=(Change(Op.SET, ('jingmai_data',)),))
        values = list(panel2.updates(props2, self.tw, delivery2))
        self.assertTrue(values)
        self.assertEqual(values[0][0], 'rpc_get_attr_back')


class JingmaiHandlerTests(JingmaiCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guid = 77
        state = self.character(level=30, school=1)
        self.bag.grant(state, 301705, 20)
        self.bag.grant(state, 301704, 30)
        self.props = Properties(self.guid, CATALOG, LIVE_VERSION, state)
        self.flushed = []
        self.world = SimpleNamespace(
            app=None, tw=self.tw, players={}, change_locked=self.change_locked,
            flush_owner=self.flush_owner)
        self.app = SimpleNamespace(
            world=self.world, db=SimpleNamespace(delivered=AsyncMock()),
            config=SimpleNamespace(catalog_items=True))
        self.world.app = self.app
        self.session = SimpleNamespace(
            state='IN_GAME', entity=SimpleNamespace(guid=self.guid), app=self.app,
            reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()), is_simulator=False,
            log=Mock())
        self.player = SimpleNamespace(
            session=self.session, lock=asyncio.Lock(), pending=False,
            actor=SimpleNamespace(guid=self.guid, properties=self.props))
        self.world.players[self.guid] = self.player

    async def change_locked(self, player, operation, edit):
        self.assertTrue(player.lock.locked())
        with player.actor.properties.edit() as state:
            return edit(state)

    async def flush_owner(self, player):
        self.assertTrue(player.lock.locked())
        self.flushed.append(player)

    async def test_routes_and_owner_rpc_replies(self):
        routes = Registry()
        expected = {
            'rpc_jm_line_exp_by_stuff': (4,), 'rpc_jm_unlock': (2,),
            'rpc_jm_upgrade': (2,), 'rpc_jm_switch': (3,),
            'rpc_jm_check_group_lock_status': (1,),
        }
        for name, arity in expected.items():
            method = routes.current.by_name[name]
            self.assertEqual(method.arity, arity)
            self.assertEqual(method.requires, 'catalog')
            self.assertEqual(routes.current.by_index[rpc_index.calculate_rpc_index(name)], name)

        await imp_jingmai.handle(self.session, 'rpc_jm_unlock', (1, 1001))
        self.session.reply.assert_awaited_once_with('rpc_jm_unlock', 0, [1, 1001])
        self.assertEqual(self.flushed, [self.player])
        self.app.db.delivered.assert_awaited_once()
        owner = self.props.snapshot(View.OWNER)
        self.assertEqual(owner[jingmai.DATA][1]['points'][1001]['ID'], 1001)
        self.assertEqual(count_of(owner, 301705), 19)

        # A failed request still replies with the error and echoed args, with no commit.
        self.session.reply.reset_mock()
        self.flushed.clear()
        self.app.db.delivered.reset_mock()
        before = deepcopy(self.props.snapshot(View.OWNER))
        await imp_jingmai.handle(self.session, 'rpc_jm_unlock', (1, 1002))
        self.session.reply.assert_awaited_once_with(
            'rpc_jm_unlock', jingmai.ERR_JM_UNLOCK_LACK_EXP, [1, 1002])
        self.assertEqual(self.flushed, [])
        self.app.db.delivered.assert_not_awaited()
        self.assertEqual(self.props.snapshot(View.OWNER), before)

        await imp_jingmai.handle(
            self.session, 'rpc_jm_line_exp_by_stuff', (1, 1002, 301705, 5))
        self.session.reply.assert_awaited_with(
            'rpc_jm_line_exp_by_stuff', 0, [1, 1002])
        owner = self.props.snapshot(View.OWNER)
        self.assertEqual(owner[jingmai.DATA][1]['lines'][1002]['exp'], 50)
        self.assertEqual(count_of(owner, 301705), 14)
        await imp_jingmai.handle(self.session, 'rpc_jm_unlock', (1, 1002))
        self.session.reply.assert_awaited_with('rpc_jm_unlock', 0, [1, 1002])
        await imp_jingmai.handle(self.session, 'rpc_jm_upgrade', (1, 1001))
        self.session.reply.assert_awaited_with('rpc_jm_upgrade', 0, [1, 1001])

        # rpc_jm_switch replies with the integer-key S2C dictionary.
        with self.props.edit() as data:
            data[jingmai.DATA][1]['points'][1011] = dict(
                ID=1011, is_unlocked=1, stage=1, is_active=1)
            data[jingmai.DATA][1]['points'][1012] = dict(
                ID=1012, is_unlocked=1, stage=1, is_active=1)
            data[jingmai.DATA][1]['points'][1014] = dict(
                ID=1014, is_unlocked=1, stage=1, is_active=0)
        self.session.reply.reset_mock()
        await imp_jingmai.handle(self.session, 'rpc_jm_switch', (1, 1014, 1012))
        self.session.reply.assert_awaited_once_with(
            'rpc_jm_switch', 0, {0: 1, 1: 1014, 2: 1012})
        owner = self.props.snapshot(View.OWNER)
        self.assertEqual(owner[jingmai.DATA][1]['points'][1012]['is_active'], 0)
        self.assertEqual(owner[jingmai.DATA][1]['points'][1014]['is_active'], 1)

        # Group check failure/success and state persistence.
        self.session.reply.reset_mock()
        await imp_jingmai.handle(self.session, 'rpc_jm_check_group_lock_status', (2,))
        self.session.reply.assert_awaited_once_with(
            'rpc_jm_check_group_lock_status', jingmai.ERR_JM_UNLOCK_LACK_COND, [2])
        await imp_jingmai.handle(self.session, 'rpc_jm_check_group_lock_status', (1,))
        self.session.reply.assert_awaited_with('rpc_jm_check_group_lock_status', 0, [1])
        with self.props.edit() as data:
            data[jingmai.DATA][8]['points'][8011] = dict(
                ID=8011, is_unlocked=1, stage=1, is_active=1)
        await imp_jingmai.handle(self.session, 'rpc_jm_check_group_lock_status', (2,))
        self.session.reply.assert_awaited_with('rpc_jm_check_group_lock_status', 0, [2])
        owner = self.props.snapshot(View.OWNER)
        self.assertEqual(owner[jingmai.DATA]['jm_group_lock_status'][2], 1)

    async def test_handler_preserves_server_only_stack_metadata_and_gates(self):
        owner = self.props.snapshot(View.OWNER)
        key, item = next((key, item) for key, item in item_entries(owner[jingmai.BAG])
                         if item['No'] == 301705)
        with self.props.edit() as data:
            data[jingmai.BAG][key]['ts_got'] = 77
        await imp_jingmai.handle(self.session, 'rpc_jm_unlock', (1, 1001))
        self.session.reply.assert_awaited_with('rpc_jm_unlock', 0, [1, 1001])
        self.assertEqual(self.props.snapshot(View.OWNER)[jingmai.BAG][key]['wrap_count'], 19)
        self.assertEqual(self.props._state[jingmai.BAG][key]['ts_got'], 77)

        # Missing player, pending transition or wrong state never replies or commits.
        self.session.reply.reset_mock()
        self.app.db.delivered.reset_mock()
        original_players = self.world.players
        self.world.players = {}
        await imp_jingmai.handle(self.session, 'rpc_jm_unlock', (1, 1002))
        self.session.reply.assert_not_awaited()
        self.app.db.delivered.assert_not_awaited()
        self.world.players = original_players
        self.player.pending = True
        await imp_jingmai.handle(self.session, 'rpc_jm_unlock', (1, 1002))
        self.session.reply.assert_not_awaited()
        self.player.pending = False
        self.session.state = 'WAIT_LOGIN'
        await imp_jingmai.handle(self.session, 'rpc_jm_unlock', (1, 1002))
        self.session.reply.assert_not_awaited()


class JingmaiRuntimeTests(JingmaiCase, unittest.IsolatedAsyncioTestCase):
    async def test_owner_restore_initializes_empty_and_preserves_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = replace(Config.for_test(Path(tmp)), framework=True, catalog_items=True,
                             auto_chapter=False, tick_seconds=0.02, spaceno=74)
            app = Server(config)
            world = World(app)
            world.chat.restore = AsyncMock(return_value={})
            # An empty directory query returns no row. Empty projections are maps.
            async def chat(operation, *args):
                return None if operation is p8_jieyi._directory else {}

            db = SimpleNamespace(delivered=AsyncMock(), chat=chat)
            db.saved = None

            async def load_properties(entity, guid, schema, version, defaults, *,
                                      post_restore=None, migrations=None):
                if db.saved is None:
                    data = deepcopy(defaults)
                else:
                    data = _restore(schema, defaults, db.saved)
                if post_restore is not None:
                    post_restore(data)
                return Properties(guid, schema, version, data)

            db.load_properties = load_properties
            app.db = db
            char = Character(new_id(), '经脉测试', 30, 1, 1, {}, 74,
                             (0.0, 0.0, 0.0), 0.0, 1)
            # Login includes the owner's arena profile in the same snapshot.
            avatar = SimpleNamespace(guid=91, wire_id=app.codec.wire(char.id))
            session = SimpleNamespace(session_id='s1', is_simulator=False, state='IN_GAME')
            player, delivery, props = await world.prepare(session, char, avatar)
            owner = player.actor.properties.snapshot(View.OWNER)
            self.assertEqual(owner[jingmai.DATA], empty_plans())
            self.assertEqual(set(owner[jingmai.DATA]), set(range(1, 11)))
            self.assertNotIn('jm_group_lock_status', owner[jingmai.DATA])
            self.assertNotIn(jingmai.BAG, owner)

            state = player.actor.properties
            with state.edit() as data:
                data[jingmai.DATA][1]['points'][1001] = dict(
                    ID=1001, is_unlocked=1, stage=1, is_active=1)
                growth.recalculate(data, world.tw)
            db.saved = state.snapshot(View.STORE)
            restored_xiuwei = db.saved['attr']['XIUWEI']
            session2 = SimpleNamespace(session_id='s2', is_simulator=False, state='IN_GAME')
            player2, delivery2, props2 = await world.prepare(session2, char, avatar)
            restored = player2.actor.properties.snapshot(View.OWNER)
            self.assertEqual(restored[jingmai.DATA][1]['points'][1001], dict(
                ID=1001, is_unlocked=1, stage=1, is_active=1))
            self.assertEqual(restored['attr']['XIUWEI'], restored_xiuwei)
            self.assertEqual(player2.actor.properties.snapshot(View.STORE)[jingmai.DATA],
                             db.saved[jingmai.DATA])


if __name__ == '__main__':
    unittest.main()
