"""TW 63.1.1.79 Guanshan, server-only draft. No existing player data is opened."""

import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import random
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p9_guanshan as wire
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (battle_effects, chapter, diamonds, equip_gems, equip_rebuild, equip_refine, equip_upgrade,
                           equipment, growth, p9_guanshan as gs, qinggong)
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.sync import p9_guanshan as sync, tw_permissions
from hjyy.sync.avatar import KEEP, PRIVATE
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.p9_guanshan import FINISHED, ROOT
from hjyy.sync.schema import Rule, View
from hjyy.sync.store import Checkpoints
from scripts import build_rpc_catalog as rpc_tool

NOW = 1780000000
ENTITY = b'guanshan0001'


def schema_for_branch():
    # P9-B owns school_change_info. Before integration use the three reviewed
    # PlayerBase integer fields that equip_attr_service and school_change_service read.
    base = CATALOG.children['base']
    own = PRIVATE | KEEP
    info = Rule(dict, own, children={k: Rule(int, own) for k in (
        'last_school', 'last_main_school', 'last_change_school_time')})
    base = replace(base, children={'school_change_info': info, **base.children, **sync.BASE_CHILDREN})
    return replace(CATALOG, children={**CATALOG.children, **sync.ROOTS, 'base': base})


def transfer_args(target, body):
    # face_util.dump_face_data2 binary form. P9-B validates the full appearance.
    packed = b'\xff\x03\0\0' + b'1\x001\x00' + str(body).encode() + b'\x001\x00\x01\x01\x65\x00\x001.0'
    return target, body, packed, 1, 1, 1


def finish(state, tw, number):
    """Only simulate chapter's post-objective callback, never trust a client task ID."""
    tasks = state[chapter.TASKS]
    tid = next(key for key, row in chapter.instances(tasks) if row['No'] == number)
    del tasks[tid]
    if tasks.get(chapter.CURRENT) == tid:
        del tasks[chapter.CURRENT]
    state[chapter.FINISHED][number] = True
    gs.after_finish(state, tw, number, [])


class Fixtures:
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.cfg = cls.tw.get('second_school_base_config', 10)
        cls.schema = schema_for_branch()

    def character(self, school=1, level=129):
        base = dict(school=school, level=level, exp=self.tw.level_start(level), gold=5_000_000,
                    body_type=self.tw.get('school_show', school)['bodytype'][0])
        state = dict(base=base, attr=dict(HP=100, HP_MAX=100), tasks_data={}, tasks_finish_map={})
        self.items.initialize(state)
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        qinggong.initialize(state, self.tw, NOW)
        sync.restore(state)
        return state

    def run_rpc(self, state, name, *args, now=NOW, blocked=False):
        return gs.apply(state, self.tw, name, args, now=now, blocked=blocked,
                        zongpai=Mock() if name == gs.CHANGE else None)

    def reject(self, state, expected, name, *args, **kwargs):
        before = deepcopy(state)
        with self.assertRaises(gs.Refused) as raised:
            self.run_rpc(state, name, *args, **kwargs)
        self.assertEqual(raised.exception.code, expected)
        self.assertEqual(state, before)

    def unlock(self, state):
        self.run_rpc(state, gs.SOLO, 10)
        for no in self.cfg['normal_task_list']:
            finish(state, self.tw, no)
            if no in self.cfg['join_task']:
                self.run_rpc(state, gs.UNLOCK, 10, 1)
                fight = self.cfg['fight_task']
                finish(state, self.tw, fight)
                finish(state, self.tw, self.tw.get('tasks', fight)['post_task'][0])

    def cultivate(self, state):
        self.unlock(state)
        self.items.grant(state, self.cfg['jungong_item'], 77)
        self.run_rpc(state, gs.DONATE, 10, self.cfg['jungong_item'], 77)
        for _ in range(5):
            self.run_rpc(state, gs.ENHANCE, 10)

    def ready(self, state):
        self.cultivate(state)
        self.run_rpc(state, gs.JOIN, 10)
        for _ in range(7):
            tasks = [t['No'] for _, t in chapter.instances(state[chapter.TASKS])]
            self.assertEqual(len(tasks), 1)
            row = self.tw.get('tasks', tasks[0])
            if row.get('school_no'):
                self.assertIn(state['base']['school'], row['school_no'])
            finish(state, self.tw, tasks[0])
        self.assertIn(self.cfg['long_finish_task'], state[ROOT][FINISHED])
        self.items.grant(state, self.cfg['long_need_item'], 1)

    def transfer(self, state, school, now=NOW):
        event = self.run_rpc(state, gs.CHANGE, *transfer_args(school, state['base']['body_type']), now=now)
        growth.recalculate(state, self.tw)
        return event

    def quit(self, state):
        self.run_rpc(state, gs.QUIT, 10)
        finish(state, self.tw, self.cfg['quit_finish_task'])
        self.transfer(state, state['base']['old_school'], NOW + self.cfg['change_cd'])

    def wear(self, state, number):
        with patch.object(equipment, 'randint', new=lambda low, high: (low + high) // 2):
            key = equipment.grant(state, self.tw, number)
        equipment.move(state, self.tw, key, remove=False)
        return key

    def reload(self, saved):
        sync.restore(saved)
        # Before the merger, exercise exactly the default panel hook that P9-C
        # exports. On the integrated catalog use the production initializer.
        if ROOT not in CATALOG.children:
            base = saved['base']
            native = gs.Combat.skills(self.tw, base)
            supplied = saved['skills']
            default = gs.extend_skills(native.copy(), self.tw, base, saved)
            self.assertEqual(default.keys(), supplied.keys())
            for no in default.keys() - native.keys():
                self.assertEqual(supplied[no], default[no])
            saved['skills'] = {no: supplied[no] for no in native}
            growth.initialize(saved, self.tw)
            saved['skills'] = supplied
        else:
            growth.initialize(saved, self.tw)
        qinggong.initialize(saved, self.tw, NOW)
        equipment.validate(saved, self.tw)


class GuanshanTests(Fixtures, unittest.TestCase):
    def test_routes_exact_arity_names_and_permissions(self):
        names = load_rpc_names(rpc_tool.INSTALLED)
        catalog = RpcCatalog.load(rpc_tool.EXPORT)
        routes = Registry(names, catalog=catalog).current
        self.assertEqual(len(wire.ROUTES), 8)
        self.assertNotIn(gs.CHANGE, wire.ROUTES)
        self.assertEqual(len(routes.by_index), len(routes.by_name))
        for name, method in wire.ROUTES.items():
            index = calculate_rpc_index(name)
            self.assertEqual(names[index], name)
            self.assertEqual(routes.by_index[index], name)
            self.assertEqual(method.signatures, set(catalog.get(index).sampled_arities))
            self.assertEqual(method.requires, 'catalog')
        for reply in ('rpc_second_school_enhance_back', 'rpc_second_school_jungong_donate',
                      'rpc_swap_guanshan_equip_back', 'rpc_notice_pop',
                      'rpc_change_body_type_by_stuff_back',
                      *(f'rpc_{n}_back' for n in (gs.SOLO, gs.JOIN, gs.QUIT))):
            index = calculate_rpc_index(reply)
            self.assertEqual(names[index], reply)
            self.assertIn('S2C', catalog.get(index).directions)
        with patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(self.schema)

    def test_legacy_restore_visibility_and_shape(self):
        state = dict(base=dict(school=3, body_type=0, old_school=2))
        sync.restore(state)
        old = deepcopy(state)
        sync.restore(state)
        self.assertEqual(state, old)
        self.assertEqual(state[ROOT], {FINISHED: []})
        self.assertEqual(state['base']['old_school'], 2)
        self.assertEqual(self.schema.project(state, View.OBSERVER), {'base': {'school': 3, 'body_type': 0}})
        state[ROOT].update({10: {'level': 3}, FINISHED: [87107]})
        state['base'].update(second_school=10, second_school_type=2, creation_school=3)
        sync.restore(state)
        self.assertEqual(self.schema.project(state, View.OWNER)[ROOT], {FINISHED: [87107], 10: {'level': 3}})
        self.assertNotIn('creation_school', self.schema.project(state, View.OWNER)['base'])
        self.assertEqual(self.schema.project(state, View.STORE)['base']['creation_school'], 3)
        with self.assertRaises(ValueError):
            sync.ROOTS[ROOT].validate({'10': {'level': 3}})

    def test_levels_task_gate_and_weapon_projection(self):
        state = self.character(level=39)
        self.reject(state, gs.SHORT_LEVEL, gs.SOLO, 10)
        self.reject(state, gs.SHORT_LEVEL, gs.UNLOCK, 10, 1)
        state = self.character(level=40)
        self.reject(state, gs.NEED_TASK, gs.UNLOCK, 10, 1)
        self.reject(state, gs.LOCKED, gs.CHOOSE, 1)
        self.reject(state, gs.WRONG_TYPE, gs.UNLOCK, 10, True)
        self.reject(state, gs.WRONG_TYPE, gs.UNLOCK, 10, -1)
        self.reject(state, gs.WRONG_TYPE, gs.UNLOCK, 1, 1)
        self.unlock(state)
        self.assertEqual(state[ROOT][10], {'level': 1})
        self.assertEqual(state['base']['second_school'], 10)
        self.assertEqual(state['base']['school'], 1)
        self.assertEqual(state['base']['second_school_type'], 1)
        self.assertTrue({2001006, 2001009, 2001011, 2001013, 2100001, 2100019} <= state['skills'].keys())
        self.reject(state, gs.ALREADY_UNLOCKED, gs.UNLOCK, 10, 1)
        self.reject(state, gs.TASK_UNLOCKED, gs.SOLO, 10)
        self.reject(state, gs.WRONG_TYPE, gs.CHOOSE, True)
        self.reject(state, gs.WRONG_TYPE, gs.CHOOSE, 3)
        previous = deepcopy(state['skills']['slot'])
        self.run_rpc(state, gs.CHOOSE, 2)
        self.assertEqual(state['skills']['slot'], previous)
        self.assertEqual(state['base']['second_school_type'], 2)
        self.assertTrue({2001016, 2100002, 2100019} <= state['skills'].keys())
        self.assertTrue({-1, 2001006, 2100001}.isdisjoint(state['skills']))
        self.assertNotIn(-1, state['skills']['slot'])
        self.reject(state, gs.TASK_LEVEL, gs.JOIN, 10)
        legacy = self.character(2, 40)
        legacy[ROOT][FINISHED].append(87107)
        self.run_rpc(legacy, gs.UNLOCK, 10, 2)
        self.assertIn(2100004, legacy['skills'])
        legacy['base']['level'] = 130
        self.reject(legacy, gs.INVALID, gs.CHOOSE, 1)

    def test_side_tasks_do_not_change_main_tracking_or_allow_duplicates(self):
        state = self.character()
        main = chapter._start(state[chapter.TASKS], chapter.START)
        before = deepcopy(state[chapter.TASKS])
        self.run_rpc(state, gs.SOLO, 10)
        self.reject(state, gs.TASK_ACTIVE, gs.SOLO, 10)
        for no in self.cfg['normal_task_list']:
            self.assertEqual(gs.story_view(state, self.tw)[chapter.TASKS], before)
            self.assertEqual(state[chapter.TASKS][chapter.CURRENT], main)
            finish(state, self.tw, no)
        self.assertEqual(state[ROOT][FINISHED], list(self.cfg['normal_task_list']))
        self.assertEqual(gs.story_view(state, self.tw)[chapter.FINISHED], {})
        self.reject(state, gs.TASK_DONE, gs.SOLO, 10)
        self.assertFalse(gs.is_task(self.tw, chapter.START))
        self.assertFalse(gs.is_task(self.tw, self.cfg['task_start'][0]))
        self.assertTrue(gs.is_task(self.tw, self.cfg['fight_task']))
        for no in range(87008, 87049):
            self.assertTrue(gs.is_task(self.tw, no))
        chapter._start(state[chapter.TASKS], 87013)
        with self.assertRaises(FieldError):
            gs.story_view(state, self.tw)

    def test_donation_currency_level_costs_and_no_overpay(self):
        state = self.character(level=89)
        self.reject(state, gs.TASK_LOCKED, gs.JOIN, 10)
        self.unlock(state)
        self.reject(state, gs.TASK_NOT_MAX, gs.JOIN, 10)
        self.reject(state, gs.LACK_COIN, gs.ENHANCE, 10)
        self.reject(state, gs.LACK_ITEM, gs.DONATE, 10, 301890, 1)
        self.items.grant(state, 301890, 78)
        for number, count in ((301799, 1), (301890, -1), (301890, True), (301890, 0)):
            self.reject(state, gs.INVALID, gs.DONATE, 10, number, count)
        self.reject(state, gs.MAX_LEVEL, gs.DONATE, 10, 301890, 78)
        self.run_rpc(state, gs.DONATE, 10, 301890, 14)
        self.assertEqual(state['base']['festival_coins'], {1538: 14000})
        state['base']['gold'] = 499999
        self.reject(state, gs.LACK_MONEY, gs.ENHANCE, 10)
        state['base']['gold'] = 5_000_000
        self.run_rpc(state, gs.ENHANCE, 10)
        self.assertEqual(state['base']['gold'], 4_500_000)
        self.assertEqual(state['base']['festival_coins'], {1538: 0})
        self.run_rpc(state, gs.DONATE, 10, 301890, 63)
        for stage in range(3, 7):
            self.run_rpc(state, gs.ENHANCE, 10)
            self.assertEqual(state[ROOT][10]['level'], stage)
        self.assertEqual(state['base']['gold'], 0)
        self.assertEqual(state['base']['festival_coins'][1538], 0)
        self.assertEqual(sum(row['wrap_count'] for _, row in item_entries(state[NORMAL_BAG])), 1)
        self.reject(state, gs.MAX_LEVEL, gs.DONATE, 10, 301890, 1)
        self.reject(state, gs.MAX_LEVEL, gs.ENHANCE, 10)
        self.reject(state, gs.TASK_TIME, gs.JOIN, 10, now=1)
        self.run_rpc(state, gs.JOIN, 10)
        self.reject(state, gs.TASK_ACTIVE, gs.JOIN, 10)

    def test_nine_schools_formal_roundtrip_and_relogin(self):
        for school in self.tw.get('school_change_data', 1)['school_id']:
            with self.subTest(school=school):
                state = self.character(school)
                self.ready(state)
                self.run_rpc(state, gs.CHOOSE, 2)
                body = state['base']['body_type']
                self.assertEqual(state[ROOT][FINISHED][-7:][1], 87009 + 4 * (school - 1))
                self.assertEqual(state[ROOT][FINISHED][-2:], [87045, 87046])
                key = self.wear(state, int(f'101{school}27'))
                original = deepcopy(state[WORN][key])
                panel = state['skills']['slot']
                first = panel[1]
                state['skills'][first]['_level'] = 2
                state['skills'][panel[9]]['exp'] = 7
                panel[1], panel[2] = panel[2], panel[1]
                learned = deepcopy(state['skills'])
                state['jump']['JP'] = 121.0
                event = self.transfer(state, 10)
                self.assertEqual(event[1:], (87048, chapter.DELETE))
                self.assertEqual(state['base']['old_school'], school)
                self.assertEqual(state['base']['creation_school'], school)
                self.assertEqual(state['base']['school_change_info']['last_school'], school)
                self.assertEqual(state['base']['second_school'], 10)
                self.assertEqual(state['base']['school'], 10)
                self.assertEqual(state['jump']['JP'], 121.0)
                self.assertEqual(state['attr']['FLY_SPD'], self.tw.get('jump_cost', '10_fast_4')['fly_speed'])
                self.assertEqual(state['skills']['slot'][5], 1010201)
                self.assertEqual(state['skills']['slot'][15:18], [0, 0, 0])
                self.assertEqual(state['skills'][state['skills']['slot'][2]]['_level'], 2)
                self.assertEqual(state['skills'][state['skills']['slot'][9]]['exp'], 7)
                self.assertIn(2100020, state['skills'])
                self.assertNotIn(2001016, state['skills'])
                kind = self.tw.get('school_attrs_summary', school)['atk_type']
                mapped = self.tw.get('equip_to_guanshan', f'10_{kind}_1_27')['cast_equip_no']
                self.assertEqual(state[WORN][key]['No'], mapped)
                self.assertEqual(growth.school_keys(self.tw, state['base'])[0], f'10_129_{kind}')
                equipment.validate(state, self.tw)
                peer = self.schema.project(state, View.OBSERVER)
                self.assertEqual(peer['base'], dict(level=129, school=10, body_type=body))
                self.assertNotIn(ROOT, peer)
                self.assertNotIn('skills', peer)
                self.assertNotIn(sync.ROLLS, self.schema.project(state, View.OWNER)[ROOT])
                saved = self.schema.project(state, View.STORE)
                self.reload(saved)
                self.assertEqual(saved[ROOT], state[ROOT])
                self.assertEqual(saved['skills'], state['skills'])
                self.assertEqual(saved['jump']['JP'], state['jump']['JP'])
                self.assertEqual(saved['attr']['XIUWEI'], state['attr']['XIUWEI'])
                self.run_rpc(saved, gs.SWAP, key.encode())
                self.assertEqual(saved[WORN][key]['No'], self.tw.get('equips', mapped)['sub_trans'])
                self.quit(saved)
                self.assertEqual(saved[WORN][key], original)
                self.assertEqual(saved['base']['school'], school)
                self.assertEqual(saved['base']['old_school'], 0)
                self.assertEqual(saved['base']['creation_school'], school)
                self.assertEqual(saved[ROOT][FINISHED], [87423, 87424, 87425, 87108, 87209, 87426, 87427])
                self.assertEqual(saved['skills'], learned)
                self.assertIn(self.tw.get('school_to_jump_skill', school)['skill_id'], saved['skills'])
                if school == 5:
                    self.assertEqual(saved['skills']['slot'][5], 5201)
                    self.assertIn(5203, saved['skills'])
                self.reload(saved)
                self.assertEqual(saved['skills'], learned)
                self.run_rpc(saved, gs.JOIN, 10)
                self.assertEqual([row['No'] for _, row in chapter.instances(saved[chapter.TASKS])], [87008])

    def test_formal_gates_cost_cooldown_and_wrong_return(self):
        low = self.character(level=88)
        self.cultivate(low)
        self.reject(low, gs.TASK_LEVEL, gs.JOIN, 10)
        self.reject(low, gs.LONG_LEVEL, gs.CHANGE, *transfer_args(10, 1))
        state = self.character(level=89)
        self.cultivate(state)
        self.reject(state, gs.LONG_TASK, gs.CHANGE, *transfer_args(10, 1))
        self.reject(state, gs.TASK_WRONG_SCHOOL, gs.QUIT, 10)
        self.run_rpc(state, gs.JOIN, 10)
        for no in (87008, 87009, 87010, 87011, 87012, 87045, 87046):
            finish(state, self.tw, no)
        self.reject(state, gs.NEED_CONTRACT, gs.CHANGE, *transfer_args(10, 1))
        self.items.grant(state, 301799, 1)
        self.reject(state, gs.SAME_BODY, gs.CHANGE, *transfer_args(10, 0))
        self.reject(state, gs.NOT_STARTED, gs.CHANGE, *transfer_args(10, 1), now=1)
        self.transfer(state, 10)
        self.assertEqual(list(item_entries(state[NORMAL_BAG])), [])
        self.reject(state, gs.WRONG_TYPE, gs.CHOOSE, 2)
        self.reject(state, gs.TASK_WRONG_SCHOOL, gs.JOIN, 10)
        self.reject(state, gs.LONG_TASK, gs.CHANGE, *transfer_args(1, 1), now=NOW + 604800)
        self.run_rpc(state, gs.QUIT, 10)
        self.reject(state, gs.TASK_ACTIVE, gs.QUIT, 10)
        finish(state, self.tw, 87047)
        self.reject(state, gs.WRONG_TYPE, gs.CHANGE, *transfer_args(2, 1), now=NOW + 604800)
        self.reject(state, gs.COOLDOWN, gs.CHANGE, *transfer_args(1, 1), now=NOW + 604799)
        self.transfer(state, 1, NOW + 604800)
        self.assertEqual(state['base']['school'], 1)
        self.assertEqual(state['base']['second_school_type'], 1)
        self.reject(state, gs.LONG_TASK, gs.CHANGE, *transfer_args(10, 1), now=NOW + 1209600)

    def test_switching_when_busy_never_touches_data(self):
        state = self.character()
        self.ready(state)
        for name, count in gs.ARITY.items():
            self.reject(state, gs.IN_BATTLE, name, *([10] * count), blocked=True)
        self.reject(state, gs.IN_BATTLE, gs.CHANGE, *transfer_args(10, 1), blocked=True)
        state['attr']['HP'] = 0
        self.reject(state, gs.IN_BATTLE, gs.CHANGE, *transfer_args(10, 1))

    def test_existing_ordinary_transfer_preserves_creation_school_and_secondary(self):
        state = self.character()
        self.unlock(state)
        self.wear(state, 101127)
        for target in (2, 5, 8, 1):
            gs.switch_school(state, self.tw, target, NOW, body_type=1)
            self.assertEqual(state['base']['school'], target)
            self.assertEqual(state['base']['creation_school'], 1)
            self.assertEqual(state['base']['second_school'], 10)
            self.assertIn(2001006, state['skills'])
            self.assertIn(self.tw.get('school_to_jump_skill', target)['skill_id'], state['skills'])
            self.assertEqual(next(iter(state[WORN].values()))['No'], int(f'101{target}27'))
            equipment.validate(state, self.tw)
            self.reload(self.schema.project(state, View.STORE))

    def test_invalid_and_unmapped_equipment_rejects_entire_transfer(self):
        state = self.character()
        self.ready(state)
        key = self.wear(state, 101127)
        self.reject(state, gs.SWAP_FAILED, gs.SWAP, key)
        # An actual hidden TW template with no cast_equip_no. It follows the
        # valid weapon, exercising rollback after a partial conversion and debit.
        bad = self.wear(state, 104172)
        self.assertTrue(self.tw.get('equips', state[WORN][bad]['No'])['is_hide'])
        self.reject(state, gs.SWAP_FAILED, gs.CHANGE, *transfer_args(10, 1))
        equipment.move(state, self.tw, bad, remove=True)
        self.transfer(state, 10)
        self.reject(state, gs.SWAP_FAILED, gs.SWAP, bad)
        for bogus in (True, 'capacity', -1, b'0' * 24, b'bad'):
            self.reject(state, equip_upgrade.NO_EQUIP, gs.SWAP, bogus)
        high = equipment.grant(state, self.tw, 1310020)
        self.assertEqual(self.tw.get('equips', 1310020)['level_require'], 135)
        self.reject(state, gs.SWAP_FAILED, gs.SWAP, high)
        equipment.move(state, self.tw, key, remove=True)
        old = deepcopy(state[BAG][key])
        self.run_rpc(state, gs.SWAP, key)
        self.run_rpc(state, gs.SWAP, key)
        self.assertEqual(state[BAG][key], old)

    def test_real_enhance_gems_refine_and_pending_rebuild_survive_switch(self):
        state = self.character()
        self.ready(state)
        state['base']['gold'] = 10 ** 8
        key = self.wear(state, 101127)
        self.items.grant(state, 302001, 5)
        for _ in range(5):
            self.assertEqual(equip_upgrade.enhance(state, self.tw, key.encode(), 302001, 1), 0)
        gems = diamonds.DiamondItems.load(self.tw)
        gems.initialize(state)
        gems.grant(state, 303002, 1)
        self.assertEqual(equip_gems.socket(state, self.tw, key.encode(), 1, 303002)[0], 0)
        spec = self.tw.get('refine_attr', 1)
        self.items.grant(state, spec['refining_material_no'], spec['material_num'])
        with patch.object(equip_refine, 'random', return_value=0.5), \
                patch.object(equip_refine, 'randint', side_effect=lambda low, high: high):
            self.assertEqual(equip_refine.preview(state, self.tw, key.encode(), 1, -1, [], 0,
                                                 now=NOW, created=NOW), 0)
            self.assertEqual(equip_refine.confirm(state, self.tw, key.encode(), 1, 0), 0)
        row = self.tw.get('equips', 101127)
        self.items.grant(state, row['rebuild_cost_stuff_no'], row['rebuild_cost_stuff_num'])
        self.assertEqual(equip_rebuild.preview(state, self.tw, key.encode(), False, rng=random.Random(4)), 0)
        original = deepcopy(state[WORN][key])
        self.transfer(state, 10)
        self.run_rpc(state, gs.SWAP, key)
        converted = state[WORN][key]
        for field in ('diamond_info', 'refine_info', 'refine_info_new', 'power', 'enhance_level'):
            self.assertEqual(converted[field], original[field])
        self.assertIn('M_ATK_MIN', converted['BASE_ATTR'])
        self.assertIn('M_ATK_MIN', converted[equip_rebuild.PENDING])
        equipment.validate(state, self.tw)
        self.quit(state)
        self.assertEqual(state[WORN][key], original)
        equipment.validate(state, self.tw)

    def test_conversion_does_not_overwrite_new_gear_fields_or_container_metadata(self):
        state = self.character()
        self.ready(state)
        key = self.wear(state, 101127)
        # P9-A contributes the corresponding validated property rules at merge.
        extras = dict(mingzhui_slot={1: 3165003, 2: -1}, purify_level=1, purify_enhance_level=1,
                      refine_enhance_level=1)
        state[WORN][key].update(deepcopy(extras))
        state[WORN]['fumo_slots'] = {}
        self.run_rpc(state, gs.CHANGE, *transfer_args(10, 1))
        self.run_rpc(state, gs.SWAP, key)
        self.assertEqual({k: state[WORN][key][k] for k in extras}, extras)
        self.assertEqual(state[WORN]['fumo_slots'], {})

    def test_all_supported_mappings_reversible_without_rounding_drift(self):
        counts = Counter()
        for number, row in self.tw.rows['equips'].items():
            if (row.get('school_require') not in range(1, 10) or row.get('level_require', 1) > 129
                    or row.get('is_wjb')):
                continue
            try:
                target = gs.destination(self.tw, number, 10)
            except gs.Refused as exc:
                self.assertEqual(exc.reason, 'missing_equipment_mapping')
                self.assertEqual(row.get('is_hide'), 1)
                counts['hidden'] += 1
                continue
            back = gs.destination(self.tw, target['id'], row['school_require'])
            self.assertEqual(back['id'], number)
            state = {ROOT: {}}
            with patch.object(equipment, 'randint', new=lambda low, high: (low + high) // 2):
                item = equipment._entry(row)
            before = deepcopy(item)
            for destination in (target, self.tw.get('equips', target['sub_trans']), back):
                gs._convert('example', item, destination, state, self.tw)
            self.assertEqual(item, before, number)
            self.assertNotIn(sync.ROLLS, state[ROOT])
            counts['mapped'] += 1
        self.assertEqual(counts, {'mapped': 3933, 'hidden': 27})


    def test_checkpoint_and_selection_screen_rollback_replay_and_reopen(self):
        state = self.character(5)
        self.ready(state)
        key = self.wear(state, 101527)
        original = deepcopy(state[WORN][key])
        with Checkpoints(':memory:') as db:
            db.db.execute('CREATE TABLE avatars(id BLOB PRIMARY KEY, school INTEGER, '
                          'body_type INTEGER, remove_ts INTEGER)')
            db.db.execute('INSERT INTO avatars VALUES (?,?,?,0)', (ENTITY, 5, 1))
            props = db.load(ENTITY, 1, self.schema, 1, state)

            def change(draft):
                self.transfer(draft, 10)
                return b'joined'

            def fail(connection, entity, saved):
                gs.commit_school(connection, entity, saved)
                raise RuntimeError('injected failure after avatar update')

            with self.assertRaises(RuntimeError):
                db.execute(ENTITY, props, 'join', change, on_commit=fail)
            self.assertEqual(props.revision, 0)
            self.assertEqual(props.snapshot(View.STORE), self.schema.project(state, View.STORE))
            self.assertIsNone(db.receipt(ENTITY, 'join'))
            self.assertEqual(db.db.execute('SELECT school FROM avatars').fetchone(), (5,))
            first = db.execute(ENTITY, props, 'join', change, on_commit=gs.commit_school)
            self.assertEqual(db.execute(ENTITY, props, 'join', change, on_commit=fail), first)
            self.assertEqual(props.revision, 1)
            self.assertEqual(db.db.execute('SELECT school,body_type FROM avatars').fetchone(), (10, 1))
            self.assertEqual(list(item_entries(props.snapshot(View.STORE)[NORMAL_BAG])), [])
            loaded = db.load(ENTITY, 1, self.schema, 1, state, post_restore=self.reload)
            self.assertEqual(loaded.snapshot(View.STORE), props.snapshot(View.STORE))
            self.assertEqual(loaded.snapshot(View.OBSERVER)['base']['school'], 10)

            def leave(draft):
                self.run_rpc(draft, gs.SWAP, key)
                self.quit(draft)
                return b'left'

            db.execute(ENTITY, loaded, 'quit', leave, on_commit=gs.commit_school)
            after = db.load(ENTITY, 1, self.schema, 1, state, post_restore=self.reload)
            self.assertEqual(after.snapshot(View.STORE)[WORN][key], original)
            self.assertEqual(db.db.execute('SELECT school FROM avatars').fetchone(), (5,))
            self.assertEqual(after.snapshot(View.OWNER)['skills']['slot'][5], 5201)
            self.assertIn(5203, after.snapshot(View.OWNER)['skills'])

    def test_changed_roll_invalidates_precision_cache(self):
        state = self.character()
        self.ready(state)
        key = self.wear(state, 101127)
        self.transfer(state, 10)
        item = state[WORN][key]
        row = self.tw.get('equips', item['No'])
        with patch.object(equipment, 'randint', new=lambda low, high: high):
            item['BASE_ATTR'], item['BASE_ATTR_RATE'] = equipment._attributes(row)
        self.quit(state)
        restored = state[WORN][key]
        self.assertTrue(all(value == 1 for value in restored['BASE_ATTR_RATE'].values()))
        self.assertNotIn(key, state[ROOT].get(sync.ROLLS, {}))


class FormTests(Fixtures, unittest.TestCase):
    def player(self, state):
        body = SimpleNamespace(school=state['base']['school'], spaceno=46)
        props = Properties(1, self.schema, 1, state)
        return SimpleNamespace(actor=SimpleNamespace(properties=props, guid=1, body=body), combat=gs.Combat())

    def cast(self, player, no, at=NOW):
        return gs.combat_skill(self.tw, player, no, at)

    def denied(self, player, no, at=NOW):
        with self.assertRaises(TableError) as result:
            self.cast(player, no, at)
        self.assertEqual(result.exception.reason, 'unavailable_skill')

    def activate(self, player, no):
        opener = self.cast(player, no)
        for buff in opener.row['skill_begin_buff']:
            battle_effects.apply(player.combat.effects, self.tw, buff, NOW, player.actor.body.spaceno)
        return opener

    def test_blade_timer_cancel_and_combo_authorization(self):
        state = self.character()
        self.denied(self.player(state), 2100001)
        self.unlock(state)
        player = self.player(state)
        for no in (2001001, 2001006, 2001016, 2100002, 2100003, 2100019, 2100020):
            self.denied(player, no)
        native = state['skills']['slot'][1]
        self.assertIsNone(self.cast(player, native))
        self.assertEqual(self.activate(player, 2100001).first['cd'], 600.0)
        self.assertEqual(player.combat.effects[540070].duration, 30.0)
        self.assertTrue(gs.in_form(player.combat, NOW))
        self.assertFalse(gs.in_form(player.combat, NOW + 30))
        self.assertEqual(self.cast(player, 2001001).panel['skill_slot'], 'attack')
        for i, no in enumerate((2001006, 2001009, 2001011, 2001013), 1):
            self.assertEqual(self.cast(player, no).panel['skill_slot'], f'skill_{i}')
        self.assertIsNone(self.cast(player, state['skills']['slot'][5]))
        for no in (native, 2100001, 2100002, 2001016, 2001007, 2001010, 2001017):
            self.denied(player, no)
        player.combat.pending_cd = 2001006
        player.combat.combo = 2001007
        player.combat.combo_until = NOW + 2
        self.assertEqual(self.cast(player, 2001007).first['id'], 2001006)
        self.denied(player, 2001007, NOW + 2)
        player.combat.replaced_skills[2001009] = (2001010, NOW + 5)
        self.assertEqual(self.cast(player, 2001010).first['id'], 2001009)
        self.denied(player, 2001010, NOW + 6)
        self.assertIsNotNone(self.cast(player, 2001006, NOW + 29.99))
        self.denied(player, 2001006, NOW + 30)
        self.denied(player, 2100019, NOW + 30)
        self.assertIsNone(self.cast(player, native, NOW + 30))
        cancel = self.cast(player, 2100019, NOW + 12)
        gs.remove_cast_buffs(player.combat.effects, cancel)
        self.assertFalse(gs.in_form(player.combat, NOW + 12))
        self.assertNotIn(540070, player.combat.effects)
        self.assertIn(540100, player.combat.effects)
        self.denied(player, 2001006, NOW + 13)
        self.assertIsNone(self.cast(player, native, NOW + 13))

    def test_spear_isolated_by_school_scene_and_buff_source(self):
        state = self.character(3)
        self.unlock(state)
        self.run_rpc(state, gs.CHOOSE, 2)
        player = self.player(state)
        for other in (2100002, 2100005, 2100020):
            self.denied(player, other)
        self.activate(player, 2100006)
        self.assertEqual(self.cast(player, 2001016).panel['skill_slot'], 'attack_new')
        self.assertIsNone(self.cast(player, state['skills']['slot'][1]))
        for other in (2001001, 2001006, 2001013, 2001017, 2001023):
            self.denied(player, other)
        player.actor.body.spaceno = 5
        self.denied(player, 2001016)
        player.actor.body.spaceno = 46
        marker = player.combat.effects[540081]
        for bad in (marker._replace(duration=300), marker._replace(source_guid=999),
                    marker._replace(start=NOW + 5)):
            player.combat.effects[540081] = bad
            self.denied(player, 2001016)
        player.combat.effects[540081] = marker
        battle_effects.apply(player.combat.effects, self.tw, 540070, NOW, 46)
        self.denied(player, 2001016)
        del player.combat.effects[540081]
        self.denied(player, 2001016)

    def test_cultivation_rank_drives_verified_cooldown_and_main_school_form(self):
        state = self.character()
        self.unlock(state)
        self.items.grant(state, 301890, 77)
        self.run_rpc(state, gs.DONATE, 10, 301890, 77)
        for rank, cd in enumerate((600, 550, 500, 450, 400, 300), 1):
            if rank > 1:
                self.run_rpc(state, gs.ENHANCE, 10)
            player = self.player(state)
            self.assertEqual(state['skills'][2100001]['_level'], rank)
            self.assertEqual(self.cast(player, 2100001).first['cd'], cd)
            self.assertEqual(self.tw.get('skill_dmg', f'2100001_{rank}')['cd'], cd)
        forged = deepcopy(state)
        forged['skills'][2100001]['_level'] = 1
        self.denied(self.player(forged), 2100001)
        forged = deepcopy(state)
        forged['skills'][2100001]['cd'] = 0.0
        self.denied(self.player(forged), 2100001)
        self.run_rpc(state, gs.JOIN, 10)
        for no in (87008, 87009, 87010, 87011, 87012, 87045, 87046):
            finish(state, self.tw, no)
        self.items.grant(state, 301799, 1)
        self.transfer(state, 10)
        player = self.player(state)
        self.assertEqual(self.cast(player, 2100020).first['cd'], 300)
        for no in (2001006, 2001016, 2100001, 2100019):
            self.denied(player, no)


class DispatchTests(Fixtures, unittest.IsolatedAsyncioTestCase):
    def session(self, db, state, stream):
        props = db.load(ENTITY, 1, self.schema, 1, state)
        actor = SimpleNamespace(properties=props, guid=1)
        player = SimpleNamespace(lock=asyncio.Lock(), actor=actor, pending=False,
                                 combat=SimpleNamespace(in_battle=False, dead=False),
                                 air=SimpleNamespace(active=False))

        async def change_locked(owner, operation, mutate, *, extra_commit=None):
            self.assertIs(owner, player)
            self.assertTrue(player.lock.locked())
            await asyncio.sleep(0)  # Give the second request a chance to enter.

            def checked(draft):
                token = mutate(draft)
                growth.recalculate(draft, self.tw)
                equipment.validate(draft, self.tw)
                gs.story_view(draft, self.tw)
                return token

            receipt = db.execute(ENTITY, props, operation, checked, on_commit=extra_commit)
            stream.append(('commit', receipt.revision))
            return receipt

        async def flush(owner):
            self.assertIs(owner, player)
            stream.append(('flush', props.revision))

        async def reply(*args):
            self.assertTrue(player.lock.locked())
            stream.append(args)

        async def delivered(receipt):
            db.delivered(receipt)

        app = SimpleNamespace(db=SimpleNamespace(delivered=delivered))
        app.world = SimpleNamespace(app=app, players={1: player}, change_locked=change_locked,
                                    tw=self.tw, flush_owner=flush)
        player.session = SimpleNamespace(app=app, entity=actor, state='IN_GAME', reply=reply)
        return player.session, player

    async def test_concurrent_unlock_donation_weapon_change_and_callbacks(self):
        state = self.character()
        state[ROOT][FINISHED].append(87425)
        self.items.grant(state, 301890, 14)
        stream = []
        with Checkpoints(':memory:') as db:
            session, player = self.session(db, state, stream)

            async def request(name, *args):
                await wire.ROUTES[name].handler(session, name, args)

            async def announce(world, owner, receipt, tid, number, event):
                self.assertEqual((number, event), (self.cfg['fight_task'], chapter.INSERT))
                await world.flush_owner(owner)
                await world.app.db.delivered(receipt)

            with patch.object(chapter, 'notify_locked', announce):
                await asyncio.gather(request(gs.UNLOCK, 10, 1), request(gs.UNLOCK, 10, 1))
            self.assertEqual(stream, [
                ('commit', 1), ('flush', 1),
                ('rpc_second_school_enhance_back', {'event': 'e_second_school_unlock', 'errcode': 0}),
                ('rpc_second_school_enhance_back', {'event': 'e_second_school_unlock', 'errcode': 150509})])
            await asyncio.gather(request(gs.DONATE, 10, 301890, 14), request(gs.DONATE, 10, 301890, 14))
            self.assertEqual(stream[-2:], [
                ('rpc_second_school_jungong_donate', {'errcode': 0}),
                ('rpc_second_school_jungong_donate', {'errcode': 150504})])
            await request(gs.ENHANCE, 10)
            self.assertEqual(stream[-1], ('rpc_second_school_enhance_back',
                                          {'event': 'e_second_school_enhance', 'errcode': 0}))
            player.combat.in_battle = True
            await request(gs.CHOOSE, 2)
            self.assertEqual(stream[-1], ('rpc_notice_pop', 235253, []))
            player.combat.in_battle = False
            await asyncio.gather(request(gs.CHOOSE, 2), request(gs.CHOOSE, 2))
            self.assertEqual(stream[-2:], [('commit', 4), ('flush', 4)])
            self.assertEqual(player.actor.properties.revision, 4)
            saved = player.actor.properties.snapshot(View.STORE)
            self.assertEqual(saved[ROOT][10]['level'], 2)
            self.assertEqual(saved['base']['second_school_type'], 2)
            self.assertEqual(saved['base']['festival_coins'][1538], 0)
            self.assertEqual(saved['base']['gold'], 4500000)
            self.assertEqual(list(item_entries(saved[NORMAL_BAG])), [])
            self.assertEqual(db.pending(ENTITY), [])

    async def test_fetch_and_swap_wire_callbacks(self):
        stream = []

        async def notify(world, player, receipt, tid, no, event):
            await world.flush_owner(player)
            self.assertEqual(player.actor.properties.snapshot(View.OWNER)[chapter.TASKS][tid]['No'], no)
            self.assertEqual(event, chapter.INSERT)
            await world.app.db.delivered(receipt)

        for name, expected in ((gs.SOLO, 87423), (gs.JOIN, 87008), (gs.QUIT, 87047)):
            state = self.character()
            if name == gs.JOIN:
                self.cultivate(state)
            elif name == gs.QUIT:
                self.ready(state)
                key = self.wear(state, 101127)
                self.transfer(state, 10)
            with Checkpoints(':memory:') as db, patch.object(chapter, 'notify_locked', side_effect=notify):
                session, player = self.session(db, state, stream)
                await wire.operate(session, name, (10,))
                self.assertEqual(stream[-2:], [('flush', 1), (f'rpc_{name}_back', 0)])
                self.assertEqual([v['No'] for _, v in chapter.instances(
                    player.actor.properties.snapshot(View.OWNER)[chapter.TASKS])], [expected])
                await wire.operate(session, name, (10,))
                self.assertEqual(stream[-1], (f'rpc_{name}_back', 2))
                if name == gs.QUIT:
                    await wire.operate(session, gs.SWAP, (key.encode(),))
                    self.assertEqual(stream[-2:], [('flush', 2), ('rpc_swap_guanshan_equip_back', 112026)])

    async def test_formal_change_serializes_duplicate_request_and_appearance_commit(self):
        state = self.character()
        self.ready(state)
        stream = []
        hooks = Mock()
        hooks.school_appearance.return_value = {'face_info_version': 2}
        hooks.apply_appearance.side_effect = lambda draft, preview: draft['base'].update(preview)

        async def reply(session, name, code):
            stream.append(('formal_reply', code))

        async def notify(world, player, receipt, *event):
            self.assertEqual(event[1:], (87048, chapter.DELETE))
            await world.flush_owner(player)
            await world.app.db.delivered(receipt)

        with Checkpoints(':memory:') as db, patch.object(chapter, 'notify_locked', side_effect=notify):
            db.db.execute('CREATE TABLE avatars(id BLOB PRIMARY KEY, school INTEGER, '
                          'body_type INTEGER, remove_ts INTEGER)')
            db.db.execute('INSERT INTO avatars VALUES (?,?,?,0)', (ENTITY, 1, 1))
            session, player = self.session(db, state, stream)
            await asyncio.gather(*(gs.transact(session, gs.CHANGE, transfer_args(10, 1), reply,
                                               zongpai=hooks) for _ in range(2)))
            self.assertEqual(stream, [('commit', 1), ('flush', 1),
                                      ('formal_reply', 0), ('formal_reply', gs.WRONG_TYPE)])
            self.assertEqual(db.db.execute('SELECT school FROM avatars').fetchone(), (10,))
            for hook in ('save_school', 'restore_school', 'commit_appearance', 'apply_appearance',
                         'update_appearance'):
                getattr(hooks, hook).assert_called_once()
            self.assertEqual(player.actor.properties.snapshot(View.OWNER)['base']['face_info_version'], 2)
            self.assertEqual(db.pending(ENTITY), [])


if __name__ == '__main__':
    unittest.main()
