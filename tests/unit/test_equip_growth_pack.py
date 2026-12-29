"""Wave 2A TW 1-69 equipment growth pack: inherit, upgrade, compound, upstage and suits.

All IDs, costs, curves, opening levels and formulas come from the locked TW tables
loaded by ``TwData.load()``; items are prepared with real service helpers (enhance,
refine, gems, equip, upstage) rather than hand-built client dictionaries. Wire tests
run against an isolated loopback ``Server`` on 127.0.0.1.

Status: server-only draft (not yet verified on the real TW Android client).
"""
import asyncio
from bisect import bisect_right
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import math
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.config import Config, ROOT
from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Method, Registry
from hjyy.gateway.dispatcher import dispatch
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.transport.framing import PASSTHROUGH
from hjyy.services import (
    chapter_rules, diamonds, equipment, equip_gems, equip_growth as growth_pack, equip_refine as refine,
    equip_upgrade as enhance, growth,
)
from hjyy.services.console import Console
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync.equipment import ATTRS, BAG, WORN
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from scripts import build_rpc_catalog as rpc_tool
from tests.e2e.support import OfflineTest
from tests.simulator.client import SimulatedClient
from tests.simulator.protocol import apply_area_updates, game_frame, prop, read_prop

RPC_INDICES = {name: index for name, index in (
    ('rpc_inherit_equip', 1375347618), ('rpc_upgrade_equip', 2048176255),
    ('rpc_compound_equip', 1793091775), ('rpc_upstage_equip', 2120799993),
    ('rpc_inherit_equip_back', 574632443), ('rpc_upgrade_equip_back', 879145834),
    ('rpc_compound_equip_back', 1806597601), ('rpc_upstage_equip_back', 1056220423),
)}

SUIT_1110_PIECES = (103101, 104101, 105101, 106101, 107101, 108101)
SUIT_1310_PIECES = (103117, 104117, 105117, 106117, 107117, 108117)


def suit_expected_delta(tw, suit_id, worn_pairs):
    """Independent transcription of client get_suit_attr:209.

    ``worn_pairs`` is ``[(No, stage), ...]`` for pieces of ``suit_id``.
    Returns only the ``attr_or_skill == 1`` base attribute contribution.
    """
    suit = tw.get('equip_suits', suit_id)
    additions = tw.rows.get('equip_suits_addition', {})
    count = len(worn_pairs)
    total_stage = sum(stage for _, stage in worn_pairs)
    expected = Counter()
    for active_num, effect_no in zip(suit['suit_active_num'], suit['suit_effect_no']):
        if count < active_num:
            continue
        effect = additions[effect_no]
        if effect['attr_or_skill'] != 1:
            continue
        levels = effect['suit_effect_level_by_upstep']
        if total_stage < levels[0]:
            continue
        target_inx = max(i for i, upstep in enumerate(levels) if total_stage >= upstep) + 1
        for prop_no, value in effect.get(f'upstep_{target_inx}_attr') or ():
            expected[tw.get('attr_name_consts', prop_no)['prop_name_en']] += value
    return dict(expected)


class PureGrowth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.gems = diamonds.DiamondItems.load(cls.tw)

    def fresh(self, level=60, school=1, gold=10 ** 9):
        state = dict(
            base=dict(school=school, level=level, exp=self.tw.level_start(level), gold=gold),
            attr=dict(HP=100, HP_MAX=100),
        )
        self.items.initialize(state)
        self.gems.initialize(state)
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        return state

    def grant(self, state, no):
        with patch('hjyy.services.equipment.randint', side_effect=lambda low, high: (low + high) // 2):
            key = equipment.grant(state, self.tw, no)
        equipment.validate(state, self.tw)
        return key

    def wear(self, state, no):
        key = self.grant(state, no)
        equipment.move(state, self.tw, key, remove=False)
        equipment.validate(state, self.tw)
        return key

    def do_enhance(self, state, key, times=5, stone=302001):
        self.items.grant(state, stone, times * 4)
        for _ in range(times):
            self.assertEqual(enhance.enhance(state, self.tw, key.encode(), stone, 1), 0)
        equipment.validate(state, self.tw)

    def do_refine(self, state, key, mode=1, roll=0.5):
        spec = self.tw.get('refine_attr', mode)
        self.items.grant(state, spec['refining_material_no'], spec['material_num'] * 10)
        when = dict(now=1600000000, created=1600000000)
        with patch.object(refine, 'random', return_value=roll), \
                patch.object(refine, 'randint', side_effect=lambda lo, hi: hi):
            self.assertEqual(refine.preview(state, self.tw, key.encode(), mode, -1, [], 0, **when), 0)
            self.assertEqual(refine.confirm(state, self.tw, key.encode(), 1, 0), 0)
        equipment.validate(state, self.tw)

    def count_stuff(self, state, no):
        return sum(stack['wrap_count'] for _, stack in item_entries(state[NORMAL_BAG])
                   if stack['No'] == no)

    def grant_compound_cost(self, state, e_no):
        row = self.tw.get('equips', e_no)
        self.items.grant(state, row['compound_material_no'], row['compound_material_amount'])
        if row.get('compound_paper_no'):
            self.items.grant(state, row['compound_paper_no'], row['compound_paper_amount'])

    def grant_stage_cost(self, state, mode, next_stage):
        row = self.tw.get('equip_stage', mode * 100 + next_stage)
        for no, amount in zip(row['cost_stuff_no_list'], row['cost_stuff_num_list']):
            self.items.grant(state, no, amount)
        return row

    def reject(self, expected, func, *args):
        before = deepcopy(args[0])
        self.assertEqual(func(*args), expected)
        self.assertEqual(args[0], before, 'rejected operation mutated caller state')

    # -- contract / schema -------------------------------------------------

    def test_registry_catalog_signatures_and_sync_flags(self):
        names = load_rpc_names(rpc_tool.INSTALLED)
        catalog = RpcCatalog.load(rpc_tool.EXPORT)
        snapshot = Registry(names, catalog=catalog).current
        for name, index in RPC_INDICES.items():
            evidence = catalog.get(index)
            self.assertIsNotNone(evidence, name)
            self.assertEqual(evidence.name, name)
            if name in ('rpc_inherit_equip', 'rpc_upgrade_equip', 'rpc_compound_equip', 'rpc_upstage_equip'):
                self.assertEqual(calculate_rpc_index(name), index)
                self.assertIn(index, snapshot.by_index)
                self.assertEqual(snapshot.by_index[index], name)
                self.assertTrue(snapshot.by_name[name].enabled(
                    world=True, travel=False, simulator=False, catalog=True))
                self.assertFalse(snapshot.by_name[name].enabled(
                    world=True, travel=False, simulator=False, catalog=False))

        inherit = snapshot.by_name['rpc_inherit_equip']
        self.assertIsInstance(inherit, Method)
        self.assertEqual(inherit.signatures, {(8, 0), (12, 1)})
        self.assertEqual(inherit.wire_signatures, ((8, ()), (12, ('callback_id',))))
        evidence = catalog.get(RPC_INDICES['rpc_inherit_equip'])
        self.assertEqual(inherit.signatures, set(evidence.sampled_arities))
        for name in ('rpc_upgrade_equip', 'rpc_compound_equip', 'rpc_upstage_equip'):
            self.assertEqual(snapshot.by_name[name].signatures, {(1, 0)})

        expected_backs = {
            'rpc_inherit_equip_back': (('action', 'errcode', 'inherit_id'), ('Int', 'Int', 'Str')),
            'rpc_upgrade_equip_back': (('action', 'errcode', 'e_ID'), ('Int', 'Int', 'Str')),
            'rpc_compound_equip_back': (('action', 'errcode', 'e_No'), ('Int', 'Int', 'Int')),
            'rpc_upstage_equip_back': (('action', 'errcode'), ('Int', 'Int')),
        }
        for name, (arg_names, arg_types) in expected_backs.items():
            method = catalog.get(RPC_INDICES[name])
            self.assertEqual(method.directions, ('S2C',))
            decl, = method.s2c_decls
            self.assertEqual((decl.arg_names, decl.arg_types), (arg_names, arg_types))

        declarations = property_schema()['modules']['hexm/common/property_define/avatar/equips.py']
        fields = next(entry for entry in declarations['classes'] if entry['name'] == 'Equip')
        flags = {p['name']: p['flag_mask'] for p in fields['properties']}
        self.assertEqual(int(CATALOG.child(BAG).item.child('stage').flags), flags['stage'])

            # Error constants used on the wire (Spec 2.2).
        self.assertEqual(growth_pack.SUCCEED, 112026)
        self.assertEqual(growth_pack.FAILED, 112027)
        self.assertEqual((growth_pack.LEVEL_NOT_OPEN, growth_pack.NO_EQUIP, growth_pack.NO_MATERIAL), (112009, 112011, 112012))
        self.assertEqual((growth_pack.NOT_ENOUGH_GOLD, growth_pack.BAG_TOO_FULL), (112016, 112019))
        self.assertEqual((growth_pack.INHERIT_EMPTY, growth_pack.EQUIP_LEVEL_GT), (112024, 112025))
        self.assertEqual(growth_pack.EQUIP_MAX_STAGE, 112085)

        # gameplay_opening_rule verified gates.
        for rule_id, level, button in ((7, 22, 'equip'), (8, 28, 'equip'), (15, 54, 'making'), (14, 55, 'making')):
            rule = self.tw.get('gameplay_opening_rule', rule_id)
            self.assertEqual((rule['level'], rule['button_id']), (level, button))

        # stage saved_fields bounds in equipment.validate and OWNER schema validation.
        state = self.fresh()
        key = self.grant(state, 101116)
        self.assertIn('stage', CATALOG.child(BAG).item.children)
        for bad in (0, 5, -1, '2', 1.5, True):
            draft = deepcopy(state)
            draft[BAG][key]['stage'] = bad
            with self.assertRaises(FieldError):
                equipment.validate(draft, self.tw)
        for good in (None, 1, 4):
            draft = deepcopy(state)
            if good is None:
                draft[BAG][key].pop('stage', None)
            else:
                draft[BAG][key]['stage'] = good
            equipment.validate(draft, self.tw)
            projected = CATALOG.project(draft, View.OWNER)
            CATALOG.child(BAG).validate(projected[BAG])
            CATALOG.child(WORN).validate(projected[WORN])

    def test_equip_template_and_grant_accept_upstep_but_reject_wjb(self):
        row = self.tw.get('equips', 101116)
        self.assertGreater(row['upstep_mode'], 0)
        self.assertEqual(equipment._template(self.tw, 101116)['id'], 101116)
        wjb = next(no for no, r in self.tw.rows['equips'].items()
                   if r.get('is_wjb') and r.get('type') == 1 and r.get('subtype') in range(1, 13)
                   and r.get('wraplimit') == 1 and r.get('bind_type') in (1, 2) and r.get('durability'))
        with self.assertRaises(FieldError):
            equipment._template(self.tw, wjb)
        compose_items = [e for s in range(1, 11) for e in self.tw.get('equip_compose', s)['equip_list']]
        self.assertEqual(len(compose_items), 77)
        for no in compose_items:
            equipment._template(self.tw, no)
        # chapter_rules._grant_gear must also grant upstep gear (not silently skip it).
        state = self.fresh()
        chapter_rules._grant_gear(state, self.tw, 103117, 1)
        # Reward settlement must see the refusal to roll back the whole task.
        before = deepcopy(state[BAG])
        with self.assertRaisesRegex(FieldError, 'unsupported_equipment'):
            chapter_rules._grant_gear(state, self.tw, wjb, 1)
        self.assertEqual(state[BAG], before)
        granted = [item['No'] for key, item in state[BAG].items() if key != 'capacity']
        self.assertEqual(granted, [103117])
        equipment.validate(state, self.tw)

    # -- 1. Inherit --------------------------------------------------------

    def test_pickup_bound_equipment_cannot_be_unbound_in_bag_or_worn(self):
        state = self.fresh()
        key = self.grant(state, 101113)
        self.assertEqual(self.tw.get('equips', 101113)['bind_type'], 2)
        for root in (BAG, WORN):
            with self.subTest(root=root):
                if root == WORN:
                    equipment.move(state, self.tw, key, remove=False)
                equipment.validate(state, self.tw)
                state[root][key]['bind'] = 0
                with self.assertRaisesRegex(FieldError, 'invalid_bind'):
                    equipment.validate(state, self.tw)
                state[root][key]['bind'] = 1

        key = self.grant(state, 103117)
        self.assertEqual(self.tw.get('equips', 103117)['bind_type'], 1)
        for bind in (0, 1):
            state[BAG][key]['bind'] = bind
            equipment.validate(state, self.tw)

    def test_inherit_8_and_12_args_power_refine_bind_and_cost(self):
        for argc in (8, 12):
            for want_power, want_refine in ((True, False), (False, True), (True, True)):
                with self.subTest(argc=argc, power=want_power, refine=want_refine):
                    state = self.fresh(level=60)
                    old_key = self.grant(state, 101113)   # lv20 -> inherit_cost tier 2 target check uses NEW row
                    # Target lv30 (101114) -> tier 2 (level_min 11, level_max 30).
                    new_key = self.grant(state, 101114)
                    self.do_enhance(state, old_key, times=8)
                    self.do_refine(state, old_key, mode=1, roll=0.5)
                    state[BAG][old_key]['bind'] = 1
                    equipment.validate(state, self.tw)

                    old_item = state[BAG][old_key]
                    old_power = old_item['power']
                    old_refine = deepcopy(old_item['refine_info'])
                    self.assertTrue(old_power > 0 and old_refine)
                    new_row = self.tw.get('equips', 101114)
                    new_curve = enhance._curve(self.tw, new_row)
                    limit = self.tw.get('equip_enhance_limit', state['base']['level'])['enhance_max_level']
                    cap = min(len(new_curve), limit)
                    cost_row = next(self.tw.get('inherit_cost', i)
                                    for i in range(1, growth_pack.INHERIT_INDEX_LIMIT + 1)
                                    if self.tw.get('inherit_cost', i)['level_min']
                                    <= new_row['level_require'] <= self.tw.get('inherit_cost', i)['level_max'])
                    expected_cost = ((cost_row['inherit_enhance_cost'] if want_power else 0)
                                     + (cost_row['inherit_refining_cost'] if want_refine else 0))
                    gold_before = state['base']['gold']

                    iid = b'inherit-pack-0001'
                    if argc == 8:
                        args = (old_key.encode(), new_key.encode(), want_power, want_refine,
                                False, [], [], iid)
                    else:
                        args = (old_key.encode(), new_key.encode(), want_power, want_refine,
                                False, False, False, 0, 0, [], [], iid)
                    self.assertEqual(growth_pack.inherit(state, self.tw, *args), growth_pack.OK)
                    self.assertEqual(state['base']['gold'], gold_before - expected_cost)

                    new_item, old_item = state[BAG][new_key], state[BAG][old_key]
                    if want_power:
                        expected_power = min(new_curve[cap - 1], old_power)
                        self.assertEqual(new_item['power'], expected_power)
                        self.assertEqual(new_item['enhance_level'], bisect_right(new_curve, expected_power))
                        self.assertLessEqual(new_item['enhance_level'], limit)
                        self.assertNotIn('power', old_item)
                        self.assertNotIn('enhance_level', old_item)
                    else:
                        self.assertNotIn('power', new_item)
                    if want_refine:
                        self.assertEqual(new_item['refine_info'], old_refine)
                        self.assertEqual(old_item['refine_info'], {})
                        self.assertEqual(old_item['refine_info_new'], {})
                    self.assertEqual(new_item['bind'], 1)
                    equipment.validate(state, self.tw)
                    projected = CATALOG.project(state, View.OWNER)
                    CATALOG.child(BAG).validate(projected[BAG])

    def test_inherit_level_cap_and_target_curve_truncation(self):
        # Character cap table value is honored in _curve_cap even on short curves.
        row = self.tw.get('equips', 101115)
        curve, cap = growth_pack._curve_cap(self.tw, {'base': {'level': 22}}, row)
        self.assertEqual(cap, min(len(curve), self.tw.get('equip_enhance_limit', 22)['enhance_max_level']))

        # Full power on lv40 101115 (curve max 2470, level 16) inherited into lv20
        # 101113 (shorter curve) truncates to target curve cap, not above it.
        state = self.fresh(level=22)
        old_key = self.grant(state, 101115)
        new_key = self.grant(state, 101113)
        self.items.grant(state, 302005, 100)
        for _ in range(40):
            if enhance.enhance(state, self.tw, old_key.encode(), 302005, 5) != 0:
                break
        old_power = state[BAG][old_key]['power']
        old_level = state[BAG][old_key]['enhance_level']
        self.assertGreater(old_power, 0)
        new_curve = enhance._curve(self.tw, self.tw.get('equips', 101113))
        self.assertEqual(growth_pack.inherit(
            state, self.tw, old_key.encode(), new_key.encode(), True, False, False, [], [], b'cap1'), 0)
        expected_power = min(new_curve[min(len(new_curve), 22) - 1], old_power)
        self.assertEqual(state[BAG][new_key]['power'], expected_power)
        self.assertLess(state[BAG][new_key]['power'], old_power)
        self.assertLess(state[BAG][new_key]['enhance_level'], old_level)
        self.assertLessEqual(state[BAG][new_key]['enhance_level'], 22)
        equipment.validate(state, self.tw)

    def test_inherit_refine_clamps_into_lower_level_target_intervals(self):
        state = self.fresh(level=60)
        old_key = self.grant(state, 101116)   # lv40 refine pool
        new_key = self.grant(state, 101113)   # lv20 refine pool (tighter maxima)
        self.do_refine(state, old_key, mode=1, roll=0.96)
        source_refine = state[BAG][old_key]['refine_info']
        self.assertIn(28, [pair[0] for pair in source_refine.values()])
        self.assertEqual(growth_pack.inherit(
            state, self.tw, old_key.encode(), new_key.encode(), 0, 1, 0, [], [], b'clamp1'), 0)
        moved = state[BAG][new_key]['refine_info']

        def bounds(no):
            row = self.tw.get('equips', no)
            lo_map, hi_map = {}, {}
            for mode in self.tw.rows['refine_attr']:
                detail = refine._detail(self.tw, row, mode)
                if detail:
                    for i in range(1, 31):
                        if detail.get(f'item_weight_{i}'):
                            prop = detail[f'item_prop_{i}']
                            lo_map[prop] = min(lo_map.get(prop, 10 ** 9), detail[f'item_min_{i}'])
                            hi_map[prop] = max(hi_map.get(prop, 0), detail[f'item_max_{i}'])
            return lo_map, hi_map

        src_lo, src_hi = bounds(101116)
        dst_lo, dst_hi = bounds(101113)
        clamped_any = False
        for slot, (prop, value) in moved.items():
            self.assertEqual(prop, source_refine[slot][0])
            self.assertTrue(dst_lo[prop] <= value <= dst_hi[prop], (prop, value, dst_lo[prop], dst_hi[prop]))
            if src_lo[prop] <= source_refine[slot][1] <= src_hi[prop] and not (
                    dst_lo[prop] <= source_refine[slot][1] <= dst_hi[prop]):
                clamped_any = True
        self.assertTrue(clamped_any, f'expected at least one clamped line: {source_refine} -> {moved}')
        self.assertEqual(state[BAG][old_key]['refine_info'], {})
        self.assertEqual(state[BAG][old_key]['refine_info_new'], {})
        equipment.validate(state, self.tw)

    def test_inherit_rejections_are_atomic(self):
        state = self.fresh(level=60)
        old_key = self.grant(state, 101114)
        new_key = self.grant(state, 101115)
        self.do_enhance(state, old_key, times=4)
        self.do_refine(state, old_key, mode=1, roll=0.5)
        self.gems.grant(state, 303002, 1)
        self.assertEqual(equip_gems.socket(state, self.tw, old_key.encode(), 1, 303002)[0], 0)
        equipment.validate(state, self.tw)

        o, n = old_key.encode(), new_key.encode()

        def inh(*rest):
            return lambda: growth_pack.inherit(state, self.tw, *rest)

        cases = [
            (growth_pack.INHERIT_EMPTY, (o, o, True, False, False, [], [], b'i1')),
            (growth_pack.INHERIT_EMPTY, (o, n, False, False, False, [], [], b'i2')),
            (growth_pack.NO_EQUIP, (b'f' * 24, n, True, False, False, [], [], b'i3')),
            (growth_pack.NO_EQUIP, (o, b'f' * 24, True, False, False, [], [], b'i4')),
            (growth_pack.NO_EQUIP, ('capacity', n, True, False, False, [], [], b'i5')),
            (growth_pack.NO_EQUIP, (123, n, True, False, False, [], [], b'i6')),
            (growth_pack.INVALID, (o, n, True, False, False, [], [])),
            (growth_pack.INVALID, (o, n, True, False, False, [], [], b'i', b'extra')),
            (growth_pack.INVALID, (o, n, True, False, False, 'bad', [], b'i')),
            (growth_pack.INVALID, (o, n, 2, False, False, [], [], b'i')),
            (growth_pack.INVALID, (o, n, True, False, False, True, [], b'i')),
        ]
        for code, args in cases:
            self.reject(code, growth_pack.inherit, state, self.tw, *args)

        # Unmodeled 1-69 slots / refine_enhance / purify / jingzhuo never charge.
        self.reject(growth_pack.INHERIT_EMPTY, growth_pack.inherit,
                    state, self.tw, o, n, True, False, False, [1], [], b'i')
        self.reject(growth_pack.INHERIT_EMPTY, growth_pack.inherit,
                    state, self.tw, o, n, True, False, True, [], [], b'i')
        self.reject(growth_pack.INHERIT_EMPTY, growth_pack.inherit,
                    state, self.tw, o, n, True, False, False, False, True, 0, 0, [], [], b'i')

        # Empty or missing selected data returns INHERIT_EMPTY, never silently debits.
        plain_old = self.grant(state, 101172)
        self.reject(growth_pack.INHERIT_EMPTY, growth_pack.inherit,
                    state, self.tw, plain_old.encode(), n, True, False, False, [], [], b'i')
        plain_new = self.grant(state, 101172)
        self.reject(growth_pack.INHERIT_EMPTY, growth_pack.inherit,
                    state, self.tw, n, plain_new.encode(), False, True, False, [], [], b'i')

        # 12-arg plan mismatch returns INVALID; refine on unrefined source is empty.
        self.reject(growth_pack.INVALID, growth_pack.inherit,
                    state, self.tw, o, n, False, True, False, False, False, 1, 0, [], [], b'i')
        self.reject(growth_pack.INHERIT_EMPTY, growth_pack.inherit,
                    state, self.tw, plain_old.encode(), n, False, True, False,
                    False, False, 0, 0, [], [], b'i')

        # Level gate boundary: rule 7 opens at 22.
        state['base']['level'] = self.tw.get('gameplay_opening_rule', 7)['level'] - 1
        self.reject(growth_pack.LEVEL_NOT_OPEN, growth_pack.inherit,
                    state, self.tw, o, n, True, False, False, [], [], b'i')
        state22 = self.fresh(level=22)
        s_old = self.grant(state22, 101113)
        s_new = self.grant(state22, 101114)
        self.do_enhance(state22, s_old, times=4)
        self.assertEqual(growth_pack.inherit(
            state22, self.tw, s_old.encode(), s_new.encode(), True, False, False, [], [], b'ok22'), 0)
        equipment.validate(state22, self.tw)

        # Insufficient gold rolls back power/refine transfer atomically.
        state2 = self.fresh(level=60, gold=10 ** 9)
        k1 = self.grant(state2, 101114)
        k2 = self.grant(state2, 101115)   # lv40 target -> tier 3 enhance cost 3000
        self.do_enhance(state2, k1, times=5)
        self.do_refine(state2, k1, mode=1, roll=0.5)
        state2['base']['gold'] = 3000 + 6000 - 1
        self.reject(growth_pack.NOT_ENOUGH_GOLD, growth_pack.inherit,
                    state2, self.tw, k1.encode(), k2.encode(), True, True, False, [], [], b'poor')

    # -- 2. Upgrade --------------------------------------------------------

    def test_upgrade_preserves_instance_power_gem_refine_stage_and_rate(self):
        state = self.fresh(level=60)
        key = self.wear(state, 101115)
        self.do_enhance(state, key, times=6)
        self.gems.grant(state, 303002, 1)
        self.assertEqual(equip_gems.socket(state, self.tw, key.encode(), 1, 303002)[0], 0)
        self.do_refine(state, key, mode=1, roll=0.5)
        self.items.grant(state, 309003, 50)

        worn = state[WORN][key]
        old_index_absent = 'index' not in worn
        old_power = worn['power']
        old_rates = dict(worn['BASE_ATTR_RATE'])
        old_refine = deepcopy(worn['refine_info'])
        self.assertTrue(any(0.0 < old_rates[k] < 1.0 for k in old_rates))

        # 101115 -> 101116 (target lv40, gains upstep_mode=11, gem hole 2->3).
        gold_before = state['base']['gold']
        cost = self.tw.get('equips', 101115)['upgrade_cost']
        self.assertEqual(growth_pack.upgrade(state, self.tw, key.encode()), growth_pack.OK)
        self.assertEqual(state['base']['gold'], gold_before - cost)
        self.assertNotIn(key, state[BAG])
        item = state[WORN][key]
        self.assertEqual(item['No'], 101116)
        self.assertEqual('index' not in item, old_index_absent)
        self.assertEqual(item['diamond_info'], {1: 303002})
        self.assertEqual(item['refine_info'], old_refine)
        target_row = self.tw.get('equips', 101116)
        self.assertEqual(item['durability_max'], target_row['durability'])
        self.assertLessEqual(item['durability'], target_row['durability'])
        new_curve = enhance._curve(self.tw, target_row)
        expected_power = min(new_curve[-1], old_power)
        self.assertEqual(item['power'], expected_power)
        self.assertEqual(item['enhance_level'], bisect_right(new_curve, expected_power))

        # BASE_ATTR_RATE factor preservation with exact [MIN, MAX] bounds and 0.001 _rat.
        self.assert_rates_match(item, old_rates, target_row)
        equipment.validate(state, self.tw)
        projected = CATALOG.project(state, View.OWNER)
        CATALOG.child(WORN).validate(projected[WORN])

        # Upstage worn 101116 to stage 2, then upgrade to 101117 keeping stage == 2.
        self.grant_stage_cost(state, 11, 2)
        self.assertEqual(growth_pack.upstage(state, self.tw, key.encode()), 0)
        self.assertEqual(item['stage'], 2)
        item = state[WORN][key]
        old_rates = dict(item['BASE_ATTR_RATE'])
        self.assertEqual(growth_pack.upgrade(state, self.tw, key.encode()), growth_pack.OK)
        item = state[WORN][key]
        self.assertEqual((item['No'], item['stage']), (101117, 2))
        self.assertEqual(item['diamond_info'], {1: 303002})
        self.assert_rates_match(item, old_rates, self.tw.get('equips', 101117))
        equipment.validate(state, self.tw)
        growth.recalculate(state, self.tw)
        self.assertGreater(state['attr']['XIUWEI'], 0)
        self.assertEqual(state['base']['max_xiuwei'], state['attr']['XIUWEI'])

        # Bag instance keeps key and index.
        bkey = self.grant(state, 101170)   # 101170 -> 101177 uses bound-on-gift 307001
        index_before = state[BAG][bkey]['index']
        self.assertEqual(state[BAG][bkey]['bind'], 0)
        self.items.grant(state, 307001, 1)
        self.assertEqual(growth_pack.upgrade(state, self.tw, bkey.encode()), 0)
        self.assertEqual(state[BAG][bkey]['No'], 101177)
        self.assertEqual(state[BAG][bkey]['index'], index_before)
        self.assertEqual(state[BAG][bkey]['bind'], 1)  # bind_on_gift material contagion
        equipment.validate(state, self.tw)

    def assert_rates_match(self, item, old_rates, target_row):
        expected_base, expected_rates = {}, {}
        for key in ATTRS:
            low, high = target_row.get(key + '_MIN'), target_row.get(key + '_MAX')
            if not low or not high:
                continue
            if key in ('P_ATK_MAX', 'M_ATK_MAX'):
                low = max(low, expected_base.get(key[:-3] + 'MIN', low))
            low, high = sorted((low, high))
            factor = old_rates.get(key, old_rates.get(key + '_rat'))
            if type(factor) in (int, float) and 0.0 <= factor <= 1.0:
                value = min(high, max(low, int(round(low + (high - low) * factor))))
            else:
                value = item['BASE_ATTR'][key]
            expected_base[key] = value
            f_new = 1.0 if value == high else (value - low) / (high - low)
            expected_rates[key] = expected_rates[key + '_rat'] = f_new
        for key, value in expected_base.items():
            self.assertEqual(item['BASE_ATTR'][key], value, key)
            self.assertEqual(item['BASE_ATTR_RATE'][key], item['BASE_ATTR_RATE'][key + '_rat'])
            self.assertAlmostEqual(item['BASE_ATTR_RATE'][key], expected_rates[key], places=12)

    def test_upgrade_rejections_are_atomic(self):
        state = self.fresh(level=60)
        key = self.grant(state, 101114)   # -> 101115 requires level 40, cost 30000 + 309003x1
        self.items.grant(state, 309003, 5)
        wire_id = key.encode()

        # Rule 8 opens at 28, but target level_require 40 still gates.
        state['base']['level'] = self.tw.get('gameplay_opening_rule', 8)['level'] - 1
        self.reject(growth_pack.LEVEL_NOT_OPEN, growth_pack.upgrade, state, self.tw, wire_id)
        state['base']['level'] = 28
        self.reject(growth_pack.EQUIP_LEVEL_GT, growth_pack.upgrade, state, self.tw, wire_id)
        state['base']['level'] = 39
        self.reject(growth_pack.EQUIP_LEVEL_GT, growth_pack.upgrade, state, self.tw, wire_id)
        state['base']['level'] = 40
        state['base']['school'] = 2   # wrong school for school_require=1 item
        self.reject(growth_pack.EQUIP_LEVEL_GT, growth_pack.upgrade, state, self.tw, wire_id)
        state['base']['school'] = 1

        # Material shortage with plenty of gold: no gold or material debit.
        state_no_mat = self.fresh(level=60, gold=10 ** 6)
        k_nm = self.grant(state_no_mat, 101114)
        self.reject(growth_pack.NO_MATERIAL, growth_pack.upgrade, state_no_mat, self.tw, k_nm.encode())
        self.assertEqual(state_no_mat['base']['gold'], 10 ** 6)

        # Gold shortage with full materials.
        state_no_gold = self.fresh(level=60, gold=29999)
        k_ng = self.grant(state_no_gold, 101114)
        self.items.grant(state_no_gold, 309003, 1)
        self.reject(growth_pack.NOT_ENOUGH_GOLD, growth_pack.upgrade, state_no_gold, self.tw, k_ng.encode())
        self.assertEqual(self.count_stuff(state_no_gold, 309003), 1)

        # Non-upgradable template and forged IDs.
        k_plain = self.grant(state, 101172)
        self.assertIsNone(self.tw.get('equips', 101172).get('upgrade_target_equip_no'))
        for bad in (k_plain.encode(), b'0' * 24, b'capacity', None, 101114, []):
            self.reject(growth_pack.NO_EQUIP, growth_pack.upgrade, state, self.tw, bad)

        # Boundary level 40 succeeds cleanly.
        self.assertEqual(growth_pack.upgrade(state, self.tw, wire_id), 0)
        equipment.validate(state, self.tw)

    # -- 3. Compound -------------------------------------------------------

    def test_compound_all_ten_schools_at_opening_level_54(self):
        for school in range(1, 11):
            whitelist = self.tw.get('equip_compose', school)['equip_list']
            self.assertEqual(growth_pack.unlocked_rule({'base': {'level': 54}}, self.tw, 15, 'making'), True)
            for e_no in whitelist:
                with self.subTest(school=school, e_no=e_no):
                    state = self.fresh(level=54, school=school, gold=10 ** 8)
                    row = self.tw.get('equips', e_no)
                    self.grant_compound_cost(state, e_no)
                    gold_before = state['base']['gold']
                    before_keys = set(state[BAG]) - {'capacity'}
                    self.assertEqual(growth_pack.compound(state, self.tw, e_no), growth_pack.OK)
                    new_keys = (set(state[BAG]) - {'capacity'}) - before_keys
                    self.assertEqual(len(new_keys), 1)
                    key = next(iter(new_keys))
                    self.assertEqual(state[BAG][key]['No'], e_no)
                    self.assertEqual(state['base']['gold'], gold_before - row['compound_cost'])
                    self.assertEqual(self.count_stuff(state, row['compound_material_no']), 0)
                    self.assertEqual(self.count_stuff(state, row['compound_paper_no']), 0)
                    equipment.validate(state, self.tw)
                    projected = CATALOG.project(state, View.OWNER)
                    CATALOG.child(BAG).validate(projected[BAG])

    def test_compound_rejections_atomic_including_full_bag_and_e_no_minus_one(self):
        # Forged cross-school / non-whitelist / malformed e_No.
        other_school_nos = []
        s1_list = set(self.tw.get('equip_compose', 1)['equip_list'])
        for school in range(2, 11):
            other_school_nos.extend(self.tw.get('equip_compose', school)['equip_list'])
        sample_other = next(no for no in other_school_nos if no not in s1_list)
        state = self.fresh(level=54, school=1)
        row = self.tw.get('equips', 103117)
        self.grant_compound_cost(state, 103117)
        state['base']['gold'] = 10 ** 7
        for bad in (sample_other, 103217, 101101, -1, 0, '103117', b'103117', True, 103117.0, None):
            self.reject(growth_pack.NO_EQUIP, growth_pack.compound, state, self.tw, bad)

        # Level below rule 15 (54).
        state['base']['level'] = 53
        self.reject(growth_pack.LEVEL_NOT_OPEN, growth_pack.compound, state, self.tw, 103117)
        state['base']['level'] = 54

        # Low gold and missing paper never partially debit.
        rich = self.fresh(level=54, school=1, gold=row['compound_cost'] - 1)
        self.grant_compound_cost(rich, 103117)
        self.reject(growth_pack.NOT_ENOUGH_GOLD, growth_pack.compound, rich, self.tw, 103117)
        no_paper = self.fresh(level=54, school=1, gold=10 ** 7)
        self.items.grant(no_paper, row['compound_material_no'], row['compound_material_amount'])
        self.items.grant(no_paper, row['compound_paper_no'], row['compound_paper_amount'] - 1)
        self.reject(growth_pack.NO_MATERIAL, growth_pack.compound, no_paper, self.tw, 103117)

        # Full equipment bag: _free fails BEFORE pay -> BAG_TOO_FULL and zero debit.
        full = self.fresh(level=60, school=1, gold=10 ** 8)
        for _ in range(full[BAG]['capacity']):
            self.grant(full, 101101)
        self.grant_compound_cost(full, 103117)
        with self.assertRaises(FieldError):
            equipment._free(full[BAG])
        self.reject(growth_pack.BAG_TOO_FULL, growth_pack.compound, full, self.tw, 103117)

        # Bound-on-gift materials mark the new product bind=1 (use upgrade/compound
        # goods only where real bind_on_gift exists; otherwise stays bind_type default).
        self.assertIn(row['bind_type'], (1, 2))

    # -- 4. Upstage, XIUWEI linkage and suits ------------------------------

    def test_upstage_progression_costs_max_and_stage_attr(self):
        state = self.fresh(level=54)
        key = self.wear(state, 101116)
        row = self.tw.get('equips', 101116)
        mode, max_stage = row['upstep_mode'], row['upstep_num']
        self.assertEqual((mode, max_stage, row['upstepable']), (11, 4, 1))

        self.assertEqual(growth_pack.upstage(state, self.tw, key.encode()), growth_pack.LEVEL_NOT_OPEN)
        state['base']['level'] = 55
        state['base']['exp'] = self.tw.level_start(55)

        # Pre-grant a fixed reserve so we can verify exact per-step deltas.
        for no in (309001, 309003, 356001):
            self.items.grant(state, no, 500)
        state['base']['gold'] = 10 ** 9

        prev_bonuses = equipment.bonuses(state, self.tw)
        prev_rat = 0.0
        prev_xiuwei = None
        for next_stage in range(2, max_stage + 1):
            # Insufficient first material on a separate copy -> NO_MATERIAL, atomic.
            sr = self.tw.get('equip_stage', mode * 100 + next_stage)
            poor = deepcopy(state)
            for no in sr['cost_stuff_no_list']:
                for skey in list(poor[NORMAL_BAG]):
                    if skey not in ('capacity', 'count') and poor[NORMAL_BAG][skey]['No'] == no:
                        del poor[NORMAL_BAG][skey]
            self.reject(growth_pack.NO_MATERIAL, growth_pack.upstage, poor, self.tw, key.encode())

            gold_before = state['base']['gold']
            counts_before = {no: self.count_stuff(state, no) for no in sr['cost_stuff_no_list']}
            self.assertEqual(growth_pack.upstage(state, self.tw, key.encode()), 0)
            self.assertEqual(state[WORN][key]['stage'], next_stage)
            self.assertEqual(state['base']['gold'], gold_before - sr['cost_coin'])
            for no, amount in zip(sr['cost_stuff_no_list'], sr['cost_stuff_num_list']):
                self.assertEqual(self.count_stuff(state, no), counts_before[no] - amount)
            equipment.validate(state, self.tw)
            projected = CATALOG.project(state, View.OWNER)
            CATALOG.child(WORN).validate(projected[WORN])

            # stage_attr = BASE_ATTR[k] * add_property_pct, parallel with enhance_level * rat.
            current_bonuses = equipment.bonuses(state, self.tw)
            rat = sr['add_property_pct']
            base_attrs = state[WORN][key]['BASE_ATTR']
            self.assertGreater(rat, 0)
            for k, base_value in base_attrs.items():
                if k.endswith('_rat') or k not in ATTRS:
                    continue
                expected_delta = base_value * (rat - prev_rat)
                actual_delta = current_bonuses.get(k, 0) - prev_bonuses.get(k, 0)
                self.assertAlmostEqual(actual_delta, expected_delta, places=9, msg=f'{k}@{next_stage}')
            prev_bonuses = current_bonuses
            prev_rat = rat

            growth.recalculate(state, self.tw)
            xiuwei = state['attr']['XIUWEI']
            if prev_xiuwei is not None:
                self.assertGreater(xiuwei, prev_xiuwei)
            prev_xiuwei = xiuwei
            self.assertEqual(state['base']['max_xiuwei'], xiuwei)

        # Max stage: 112085 without any debit.
        self.reject(growth_pack.EQUIP_MAX_STAGE, growth_pack.upstage, state, self.tw, key.encode())

        # Non-upstageable and forged items.
        plain_key = self.grant(state, 101172)
        self.assertEqual(growth_pack.upstage(state, self.tw, plain_key.encode()), growth_pack.EQUIP_MAX_STAGE)
        self.assertEqual(growth_pack.upstage(state, self.tw, b'1' * 24), growth_pack.NO_EQUIP)

        # Durability 0 excludes stage_attr and base attributes.
        live_bonuses = equipment.bonuses(state, self.tw)
        state[WORN][key]['durability'] = 0
        self.assertEqual(equipment.bonuses(state, self.tw), {})
        state[WORN][key]['durability'] = row['durability']
        self.assertEqual(equipment.bonuses(state, self.tw), live_bonuses)

        # Gold shortage on upstage leaves stage/materials unchanged.
        state2 = self.fresh(level=55, gold=0)
        k2 = self.wear(state2, 101116)
        self.grant_stage_cost(state2, 11, 2)
        self.reject(growth_pack.NOT_ENOUGH_GOLD, growth_pack.upstage, state2, self.tw, k2.encode())

    def test_suit_base_attributes_and_passive_skill_skip(self):
        for sid, pieces in ((1110, SUIT_1110_PIECES), (1310, SUIT_1310_PIECES)):
            suit = self.tw.get('equip_suits', sid)
            self.assertTrue(any(self.tw.get('equip_suits_addition', e)['attr_or_skill'] == 2
                               for e in suit['suit_effect_no']))

        # Suit 1110: 0/1/2/6 pieces -> STR bonus only from 2-piece attr effect.
        for count in (1, 2, 6):
            state = self.fresh(level=60)
            for no in SUIT_1110_PIECES[:count]:
                self.wear(state, no)
            equipment.validate(state, self.tw)
            actual = equipment.bonuses(state, self.tw)
            # Recompute expected non-suit sum piece by piece with deterministic rolls.
            base_only = self.single_piece_sum(SUIT_1110_PIECES[:count], {})
            delta = suit_expected_delta(self.tw, 1110, [(no, 1) for no in SUIT_1110_PIECES[:count]])
            for key in set(actual) | set(base_only):
                self.assertAlmostEqual(actual.get(key, 0), base_only.get(key, 0) + delta.get(key, 0),
                                      places=9, msg=key)

        # Durability 0 piece neither counts its own base nor activates suit threshold.
        # (103101 and 104101 carry no STR in BASE_ATTR, so suit STR is 0 without activation.)
        state = self.fresh(level=60)
        k1 = self.wear(state, 103101)
        k2 = self.wear(state, 104101)
        self.assertNotIn('STR', state[WORN][k1]['BASE_ATTR'])
        self.assertNotIn('STR', state[WORN][k2]['BASE_ATTR'])
        self.assertEqual(equipment.bonuses(state, self.tw).get('STR', 0), 4)
        state[WORN][k2]['durability'] = 0
        self.assertEqual(equipment.bonuses(state, self.tw).get('STR', 0), 0)
        state[WORN][k2]['durability'] = self.tw.get('equips', 104101)['durability']
        self.assertEqual(equipment.bonuses(state, self.tw).get('STR', 0), 4)

        # Suit 1310: multi-bucket total_stage selection and passive attr_or_skill==2 skip.
        scenarios = [
            (1, {0: 1}), (2, {0: 1, 1: 1}), (2, {0: 3, 1: 3}),
            (4, {0: 3, 1: 3, 2: 3, 3: 3}), (6, {i: 4 for i in range(6)}),
        ]
        for count, stages in scenarios:
            pairs = [(SUIT_1310_PIECES[i], stages[i]) for i in range(count)]
            state = self.fresh(level=60)
            for no in SUIT_1310_PIECES[:count]:
                k = self.wear(state, no)
                state[WORN][k]['stage'] = stages[0]
            # Use per-piece stages matching `stages`.
            for (no, stage), (k, item) in zip(pairs, state[WORN].items()):
                self.assertEqual(item['No'], no)
                item['stage'] = stage
            equipment.validate(state, self.tw)
            actual = equipment.bonuses(state, self.tw)
            base_only = self.single_piece_sum([no for no, _ in pairs], dict(zip(range(count), [s for _, s in pairs])))
            delta = suit_expected_delta(self.tw, 1310, pairs)
            # Passive skills (attr_or_skill==2) must contribute no stray keys.
            for key, value in delta.items():
                self.assertAlmostEqual(actual.get(key, 0) - base_only.get(key, 0), value, places=9, msg=key)
            for key in set(actual) | set(base_only):
                self.assertAlmostEqual(actual.get(key, 0), base_only.get(key, 0) + delta.get(key, 0),
                                      places=9, msg=f'suit 1310 key {key}')

    def single_piece_sum(self, nos, index_stages):
        total = Counter()
        for i, no in enumerate(nos):
            st = index_stages.get(i, 1)
            state = self.fresh(level=60)
            k = self.wear(state, no)
            state[WORN][k]['stage'] = st
            for key, value in equipment.bonuses(state, self.tw).items():
                total[key] += value
        return dict(total)


class WireCallbacks(OfflineTest):
    """Real loopback Server + SimulatedClient over 127.0.0.1 (no external hosts)."""

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, framework=True, catalog_items=True,
                              spaceno=74, id_format='base64',
                              users=('test_user_001',))

    async def asyncSetUp(self):
        self.server = await self.enterAsyncContext(Server(self.config))
        self.world = self.server.world
        self.tw = self.world.tw
        self.items = NormalItems.load(self.tw)
        self.admin = Console(self.world, test_inventory=True, test_actions=True, test_balances=True)
        self.index_to_name = {}
        for name in ('rpc_inherit_equip_back', 'rpc_upgrade_equip_back',
                     'rpc_compound_equip_back', 'rpc_upstage_equip_back', 'rpc_helper_from_server'):
            self.index_to_name[self.server.rpc_catalog.get(name).index] = name

    def _pump_allowed(self):
        return {9: pb.AoiGuid, 10: pb.AoiProp, 11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg}

    async def settle(self, client):
        async with asyncio.timeout(5):
            while True:
                player = self.world.players.get(client.entity.guid)
                if player is not None and not player.pending:
                    return
                await asyncio.sleep(0.01)

    async def send_rpc(self, client, name, args, kwargs=None):
        index = self.server.rpc_catalog.get(name).index
        msg = pb.AreaMessage(
            type=pb.AreaMessage.MT_CLIENT_GAME, id=client.entity.id, guid=client.entity.guid,
            method=pb.Md5OrIndex(index=index, md5=name.encode()),
        )
        payload = dict(kwargs or {})
        payload['__args'] = list(args)
        msg.param.CopyFrom(prop(payload))
        await client.send(game_frame(9, msg))

    async def roundtrip_rpc(self, client, name, args, kwargs=None):
        await self.send_rpc(client, name, args, kwargs=kwargs)
        sent = time.time()
        await client.call('time_sync', sent)
        return await self._drain_until_time_sync(client, sent)

    async def _drain_until_time_sync(self, client, sent):
        replies = []
        async with asyncio.timeout(5):
            while True:
                method, msg = await client.receive(self._pump_allowed())
                if method == 10 and msg.guid == client.entity.guid:
                    apply_area_updates(client.properties, msg.props)
                elif method == 11 and msg.guid == client.entity.guid:
                    if msg.method.md5 == b'client_sync':
                        return replies
                    if msg.method.index in self.index_to_name:
                        name = (msg.method.md5.decode() if msg.method.md5
                                else self.index_to_name[msg.method.index])
                        replies.append((name, read_prop(msg.param)))

    async def world_mutate(self, guid, fn):
        holder = {}

        def mutate(state):
            holder['out'] = fn(state)
            return uuid4().hex.encode()

        receipt = await self.world.change(guid, uuid4().hex, mutate)
        await self.server.db.delivered(receipt)
        return holder['out']

    async def create_player(self, client, level=60, gold=50_000_000):
        await client.login('test_user_001')
        pid = await client.create('神兵测试')
        await client.enter(pid)
        guid = client.entity.guid
        await self.admin.execute(f'@lv {level}', guid=guid)

        def fund(state):
            state['base']['gold'] = gold
            return True

        await self.world_mutate(guid, fund)
        return guid, pid

    async def add_equip(self, client, no):
        guid = client.entity.guid
        tw = self.tw

        def op(state):
            return equipment.grant(state, tw, no)

        return await self.world_mutate(guid, op)

    async def add_goods(self, client, no, amount):
        items = self.items
        guid = client.entity.guid

        def op(state):
            items.grant(state, no, amount)
            return True

        await self.world_mutate(guid, op)

    async def test_dispatch_rejects_mismatched_inherit_signatures(self):
        async with self.client() as c:
            guid, _ = await self.create_player(c)
            session = self.world.players[guid].session
            msg = pb.AreaMessage(
                type=pb.AreaMessage.MT_CLIENT_GAME, id=c.entity.id, guid=guid,
                method=pb.Md5OrIndex(index=RPC_INDICES['rpc_inherit_equip']))
            for count, kwargs in ((8, {'callback_id': 77}), (12, {}), (12, {'other': 77}),
                                  (12, {'callback_id': 77, 'other': 1}), (13, {})):
                with self.subTest(count=count, kwargs=kwargs):
                    msg.param.CopyFrom(prop(dict(kwargs, __args=[0] * count)))
                    reason = 'unexpected positional' if count == 13 else 'Unexpected RPC signature'
                    with self.assertRaisesRegex(ValueError, reason):
                        await dispatch(session, PASSTHROUGH, game_frame(9, msg)[6:])

    async def test_wire_callbacks_8_12_args_compound_minus_one_and_relogin(self):
        inherit_wire = 'b64inherit00012345'
        async with self.client() as c:
            guid, pid = await self.create_player(c, level=60)
            k_src = await self.add_equip(c, 101113)
            k_dst = await self.add_equip(c, 101114)

            def boost(state):
                self.items.grant(state, 302001, 20)
                for _ in range(5):
                    assert enhance.enhance(state, self.tw, k_src.encode(), 302001, 1) == 0
                return state[BAG][k_src]['power']

            src_power = await self.world_mutate(guid, boost)
            self.assertGreater(src_power, 0)

            # 1) 12-pos with callback_id (NetCallHelper.call_server wire shape).
            args12 = [k_src.encode(), k_dst.encode(), True, False, False,
                      False, False, 0, 0, [], [], inherit_wire]
            replies = await self.roundtrip_rpc(c, 'rpc_inherit_equip', args12, kwargs={'callback_id': 77})
            self.assertIn(('rpc_inherit_equip_back', [112026, 0, inherit_wire.encode()]), replies)
            helper = [r for n, r in replies if n == 'rpc_helper_from_server']
            self.assertTrue(any(r[0] == 77 and r[1] == {
                'r': 1, 'err': 0, 'inherit_id': inherit_wire.encode()} for r in helper), helper)

            # 2) 8-pos direct EquipAttrService.inherit_equip shape, no kwargs -> no helper RPC.
            k_src2 = await self.add_equip(c, 101113)
            await self.add_goods(c, 302001, 5)
            await self.world_mutate(
                guid, lambda state: enhance.enhance(state, self.tw, k_src2.encode(), 302001, 1))
            inherit8 = 'b64inherit0008arg'
            replies8 = await self.roundtrip_rpc(c, 'rpc_inherit_equip', [
                k_src2.encode(), k_src.encode(), True, False, False, [], [], inherit8,
            ])
            self.assertIn(('rpc_inherit_equip_back', [112026, 0, inherit8.encode()]), replies8)
            self.assertFalse(any(n == 'rpc_helper_from_server' for n, _ in replies8), replies8)

            # 3) Inherit failure callback (action 112027, err, r=0).
            fail_replies = await self.roundtrip_rpc(c, 'rpc_inherit_equip', [
                k_dst.encode(), k_dst.encode(), True, False, False,
                False, False, 0, 0, [], [], 'failcb0000000001',
            ], kwargs={'callback_id': 88})
            self.assertIn(('rpc_inherit_equip_back', [112027, 112024, b'failcb0000000001']), fail_replies)
            helper_fail = [r for n, r in fail_replies if n == 'rpc_helper_from_server' and r[0] == 88]
            self.assertEqual(helper_fail, [[88, {
                'r': 0, 'err': 112024, 'inherit_id': b'failcb0000000001'}]])

            # 4) Upgrade over wire: e_ID echoed, 101115 -> 101116.
            k_up = await self.add_equip(c, 101115)
            await self.add_goods(c, 309003, 5)
            up_replies = await self.roundtrip_rpc(c, 'rpc_upgrade_equip', [k_up.encode()])
            self.assertIn(('rpc_upgrade_equip_back', [112026, 0, k_up.encode()]), up_replies)
            self.assertEqual(c.properties[BAG][k_up]['No'], 101116)

            k_bad = await self.add_equip(c, 101172)
            bad_up = await self.roundtrip_rpc(c, 'rpc_upgrade_equip', [k_bad.encode()])
            self.assertIn(('rpc_upgrade_equip_back', [112027, 112011, k_bad.encode()]), bad_up)

            # 5) Compound over wire: success (112026, 0, e_No), failure (112027, err, -1).
            r_comp = self.tw.get('equips', 103117)
            await self.add_goods(c, r_comp['compound_material_no'], r_comp['compound_material_amount'])
            await self.add_goods(c, r_comp['compound_paper_no'], r_comp['compound_paper_amount'])
            comp_ok = await self.roundtrip_rpc(c, 'rpc_compound_equip', [103117])
            self.assertIn(('rpc_compound_equip_back', [112026, 0, 103117]), comp_ok)
            comp_fail = await self.roundtrip_rpc(c, 'rpc_compound_equip', [103217])
            self.assertIn(('rpc_compound_equip_back', [112027, 112011, -1]), comp_fail)

            # 6) Upstage over wire: 2-tuple reply only, product 103117 has upstep_mode 12.
            stage_row = self.tw.get('equip_stage', 12 * 100 + 2)
            for no, amount in zip(stage_row['cost_stuff_no_list'], stage_row['cost_stuff_num_list']):
                await self.add_goods(c, no, amount)
            comp_keys = [k for k, it in c.properties[BAG].items()
                         if isinstance(it, dict) and it.get('No') == 103117]
            self.assertEqual(len(comp_keys), 1)
            comp_key = comp_keys[0]
            up_ok = await self.roundtrip_rpc(c, 'rpc_upstage_equip', [comp_key.encode()])
            self.assertIn(('rpc_upstage_equip_back', [112026, 0]), up_ok)
            self.assertEqual(c.properties[BAG][comp_key]['stage'], 2)

            up_fail = await self.roundtrip_rpc(c, 'rpc_upstage_equip', [k_bad.encode()])
            self.assertIn(('rpc_upstage_equip_back', [112027, 112085]), up_fail)
            self.assertTrue(all(len(r) == 2 for n, r in up_fail if n == 'rpc_upstage_equip_back'), up_fail)

        await self.wait_empty()

        # Full relogin on a brand-new TCP client: stage, upgrade No and compound survive.
        async with self.client() as c2:
            rows = await c2.login('test_user_001')
            self.assertEqual(len(rows), 1)
            await c2.enter(pid)
            self.assertEqual(c2.properties[BAG][k_up]['No'], 101116)
            self.assertEqual(c2.properties[BAG][comp_key]['No'], 103117)
            self.assertEqual(c2.properties[BAG][comp_key]['stage'], 2)
            self.assertIn(k_dst, c2.properties[BAG])

    async def test_wire_gate_level_below_22_rejected(self):
        async with self.client() as c:
            guid, _ = await self.create_player(c, level=21)
            k_old = await self.add_equip(c, 101113)
            k_new = await self.add_equip(c, 101114)
            await self.add_goods(c, 302001, 5)
            await self.world_mutate(
                guid, lambda state: enhance.enhance(state, self.tw, k_old.encode(), 302001, 1))
            replies = await self.roundtrip_rpc(c, 'rpc_inherit_equip', [
                k_old.encode(), k_new.encode(), True, False, False, [], [], b'lv21check000001',
            ])
            self.assertIn(('rpc_inherit_equip_back', [112027, 112009, b'lv21check000001']), replies)
            stored = self.world.players[guid].actor.properties.snapshot(View.STORE)
            self.assertNotIn('power', stored[BAG][k_new])
            self.assertEqual(stored['base']['gold'], 50_000_000)

if __name__ == '__main__':
    unittest.main()
