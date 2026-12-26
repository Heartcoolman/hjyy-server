"""P9-A TW 63.1.1.79. Real tables, disposable characters only. server-only draft."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from random import Random
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p9_equip_deep as member
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import day_play, equip_growth, equipment, equip_upgrade, p9_equip_deep as deep
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import p9_equip_deep as fields
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.unit.test_p7c_identity_work_and_forge import Harness

TW = TwData.load()
RPCS = RpcCatalog.load(EXPORT)
PURIFY, ADVANCED = 'rpc_purify_equip', 'rpc_purify_enhance_equip'
REFINE = 'rpc_refine_enhance_equip'
UNLOCK, PUT, REMOVE, TURN, UP = ('rpc_equip_mingzhui_' + suffix for suffix in
    ('unlock_slot', 'take_on', 'take_off', 'switch_side_in_place', 'upgrade_in_place'))
COMPOSE, UPGRADE, SWITCH, BREAK, SPLIT, STONE, SHOW, HIDE = ('rpc_mingzhui_' + suffix for suffix in
    ('quick_compose', 'upgrade', 'switch_side', 'decompose', 'decompose_to_peace',
     'stuff_decompose', 'view_take_on', 'view_take_off'))
EXCHANGE, DETACH = 'rpc_equip_attr_teji_exchange', 'rpc_equip_attr_teji_take_off'
OPEN, CHANGE = 'rpc_unlock_teji_slot', 'rpc_change_equip_teji'
FRAGMENT, ROUGH, HARD, SOFT, HAMMER = 3165001, 3165002, 3165003, 3165004, 3165024


def schema():
    # Compose this track independently before the common merger is installed.
    roots = dict(CATALOG.children)
    for name in (BAG, WORN):
        root = roots[name]
        extra = fields.EQUIPS_DATA_CHILDREN if name == WORN else {}
        item = replace(root.item, children={**root.item.children, **fields.EQUIP_ITEM_CHILDREN})
        roots[name] = replace(root, children={**root.children, **extra}, item=item)
    return replace(CATALOG, children=roots)


SCHEMA = schema()


def character(level=129):
    state = dict(base=dict(level=level, school=1, gold=100_000_000, silver=10_000_000),
                 equip_views=dict(dress_views={}, has_views={}, dress_pos={}))
    NormalItems.load(TW).initialize(state)
    equipment.initialize(state, TW)
    return state


def give(state, no, count=1, *, bound=False):
    previous = set(state[NORMAL_BAG])
    no += day_play.BIND_OFFSET if bound else 0
    day_play.grant(state, TW, {no: count}, bound=True)
    return next((k for k in state[NORMAL_BAG] if k not in previous), None)


def gear(state, no, *, worn=False):
    key = equipment.grant(state, TW, no)
    if worn:
        equipment.move(state, TW, key, remove=False)
    return key


def count(state, no, *, bound=None):
    return sum(stack['wrap_count'] for _, stack in item_entries(state[NORMAL_BAG])
               if stack['No'] == no and (bound is None or stack.get('bind', 0) == bound))


def six(state, jade=HARD):
    keys = []
    for no in range(103107, 109107, 1000):
        key = gear(state, no, worn=True)
        keys.append(key)
        for method, args in ((UNLOCK, [key]), (PUT, [key, give(state, jade)])):
            if code := deep.apply(state, TW, method, args):
                raise AssertionError((method, code))
    return keys


class Cases(unittest.TestCase):
    def setUp(self):
        self.s = character()

    def ok(self, method, *args, **options):
        self.assertEqual(deep.apply(self.s, TW, method, args, **options), 0, method)
        SCHEMA.validate(self.s)
        for root in (BAG, WORN):
            for _, item in fields.iter_items(self.s[root]):
                deep.saved_fields(item, TW, TW.get('equips', item['No']))

    def refuse(self, error, method, *args, **options):
        before = deepcopy(self.s)
        self.assertEqual(deep.apply(self.s, TW, method, args, **options), error, method)
        self.assertEqual(self.s, before)

    def test_catalog_signatures_callbacks_and_old_saves(self):
        registry = Registry(catalog=RPCS).current
        self.assertEqual(len(member.ROUTES), 21)
        self.assertEqual(sum('mingzhui' in name for name in member.ROUTES), 13)
        for name, arity in deep.ARITIES.items():
            self.assertEqual(registry.by_name[name].wire_signatures, ((arity, ()),))
            call = member.response(name, (b'a',) * arity, 0)
            if name in (SHOW, HIDE):
                self.assertIsNone(call)
            else:
                self.assertIn('S2C', RPCS.get(calculate_rpc_index(call[0])).directions)
        before = deepcopy(self.s)
        fields.restore(self.s)
        fields.restore(self.s)
        self.assertEqual(self.s, before)
        self.assertEqual(deep.bonuses(self.s, TW), {})
        self.assertEqual(deep.mingzhui_effects(self.s, TW), {})
        self.assertEqual(fields.project_teji(self.s[WORN]), {})
        verify_permissions(SCHEMA)

    def test_unknown_malformed_foreign_and_late_systems(self):
        key = gear(self.s, 101107)
        for bad_key in ('capacity', 'fumo_slots', b'\xff', {}, None, True, key[:12], '0' * 24):
            self.refuse(deep.NO_EQUIP, PURIFY, bad_key)
        self.refuse(deep.INVALID, PURIFY)
        self.refuse(deep.INVALID, 'rpc_finecut', key)
        self.refuse(deep.INVALID, 'rpc_cuifeng', key)
        self.refuse(deep.INVALID, 'rpc_equip_cast', key)
        high = gear(self.s, 101105)  # requires 130
        self.refuse(deep.NO_EQUIP, PURIFY, high)
        self.s['base']['level'] = 130
        for name, arity in deep.ARITIES.items():
            self.refuse(deep.LEVEL, name, *([0] * arity))

    def test_fumo_real_160_gate_even_with_materials(self):
        self.assertEqual(TW.get('gameplay_opening_rule', 148)['level'], 160)
        self.assertEqual(TW.get('stuff_items', 324002)['level_require'], 160)
        give(self.s, 324002, 200)
        for level in (1, 69, 100, 129, 160):
            self.s['base']['level'] = level
            self.refuse(deep.LEVEL, 'rpc_fumo_slot_equip', 1, 324002, 200, 1)
        self.assertNotIn('fumo_slots', self.s[WORN])

    def test_purify_cost_gate_normal_cap_and_durability(self):
        key = gear(self.s, 101107, worn=True)
        self.s['base']['level'] = 99
        self.refuse(deep.LEVEL, PURIFY, key)
        self.s['base']['level'] = 100
        self.refuse(deep.PURIFY_ILLEGAL, ADVANCED, key)
        give(self.s, 322002, 2, bound=True)
        give(self.s, 310002, 99)
        self.refuse(deep.NO_MATERIAL, PURIFY, key)
        give(self.s, 310002, 101)
        self.s['base']['gold'] = 499999
        self.refuse(equip_upgrade.LACK_GOLD, PURIFY, key)
        self.s['base']['gold'] = 1500000
        self.ok(PURIFY, key.encode())
        self.assertEqual(self.s[WORN][key]['bind'], 1)
        self.assertEqual(deep.bonuses(self.s, TW), {'CRI': 30, 'PVP_DMG_UP': 50})
        self.ok(PURIFY, key)
        self.assertEqual(self.s['base']['gold'], 0)
        self.assertEqual(count(self.s, 322002) + count(self.s, 310002), 0)
        self.refuse(equip_upgrade.MAX_ENHANCE, PURIFY, key)
        self.refuse(deep.PURIFY_ILLEGAL, ADVANCED, key)
        self.s[WORN][key]['durability'] = 0
        self.assertEqual(deep.bonuses(self.s, TW), {})

    def test_all_four_advanced_modes(self):
        for no in (109107, 110107, 111107, 112107):
            with self.subTest(no=no):
                self.s = character(100)
                key = gear(self.s, no, worn=True)
                give(self.s, 322002, 16)
                give(self.s, 310002, 2500)
                for _ in range(4):
                    self.refuse(deep.PURIFY_ILLEGAL, ADVANCED, key)
                    self.ok(PURIFY, key)
                first = deep.bonuses(self.s, TW)
                for _ in range(4):
                    self.ok(ADVANCED, key)
                self.assertEqual(self.s[WORN][key]['purify_enhance_level'], 4)
                self.assertEqual(self.s['base']['gold'], 80_000_000)
                self.assertEqual(count(self.s, 322002) + count(self.s, 310002), 0)
                self.assertNotEqual(first, deep.bonuses(self.s, TW))
                self.refuse(equip_upgrade.MAX_ENHANCE, ADVANCED, key)

    def test_refinement_roll_failure_discount_guarantee_and_bonus(self):
        key = gear(self.s, 101101, worn=True)
        item = self.s[WORN][key]
        item['refine_info'] = {1: [8, 100], 2: [8, 60]}
        self.s['base']['level'] = 68
        self.refuse(deep.LEVEL, REFINE, key, 304003)
        self.s['base']['level'] = 69
        self.refuse(deep.REFINE_SELECT, REFINE, key, True)
        self.refuse(deep.REFINE_LACK, REFINE, key, 304003)
        step = TW.get('equip_refine_enhance_data', 2)
        give(self.s, 304003, 2 + 2 * step['refining_material_num'][2] - step['fail_reduce_num'][2])
        self.ok(REFINE, key, 304003)
        self.assertEqual(deep.bonuses(self.s, TW), {'CRI': 8})
        # Force the top draw. Second step is 90%, then 100%.
        rng = SimpleNamespace(randrange=lambda _: 99)
        err = deep.apply(self.s, TW, REFINE, [key, 304003], rng=rng)
        self.assertEqual(err, 112373)
        self.assertEqual(item['refine_enhance_level'], 1)
        self.assertEqual(item['refine_enhance_failed_cnt'], 1)
        self.ok(REFINE, key, 304003, rng=rng)
        self.assertEqual(count(self.s, 304003), 0)
        self.assertEqual(item['refine_enhance_level'], 2)
        self.assertEqual(item['refine_enhance_failed_cnt'], 0)
        self.assertEqual(self.s['base']['gold'], 100_000_000 - 1000 - step['cost_coin'] * 2)
        item['refine_enhance_level'] = 15
        self.refuse(deep.REFINE_CAP, REFINE, key, 304003)

    def test_forged_save_validation_and_hidden_fields(self):
        key = gear(self.s, 101107)
        item = self.s[BAG][key]
        row = TW.get('equips', 101107)
        self.assertEqual(deep.saved_fields(item, TW, row), {})
        for bad in (dict(purify_level=True), dict(purify_level=3), dict(purify_enhance_level=1),
                    dict(refine_enhance_failed_cnt=1), dict(refine_enhance_level=16),
                    dict(mingzhui_slot=0), dict(passive_skill=123456789),
                    dict(own_skills={0: {'cost': 0}}), dict(own_skills={2: {}})):
            with self.subTest(bad=bad), self.assertRaises(FieldError):
                deep.saved_fields(dict(item, **bad), TW, row)
        row = TW.get('equips', 103107)
        for jade in (-2, 3165019, HAMMER, SOFT + 1000, False):
            with self.assertRaises(FieldError):
                deep.saved_fields({'mingzhui_slot': jade}, TW, row)
        item.update(passive_skill=18, own_skills={0: {'passive_skill': 1}}, purify_level=1)
        SCHEMA.validate(self.s)
        self.assertNotIn(BAG, SCHEMA.project(self.s, View.OBSERVER))
        self.assertEqual(SCHEMA.project(self.s, View.STORE)[BAG][key], item)

    def test_chuanshi_real_chain_and_refusal(self):
        self.s = character(79)
        key = gear(self.s, 101144)
        row = TW.get('equips', 101144)
        for no, amount in row['cs_cost']:
            give(self.s, no, amount)
        before = deepcopy(self.s)
        self.assertEqual(deep.chuanshi(self.s, TW, key), deep.LEVEL)
        self.assertEqual(self.s, before)
        self.s['base'].update(level=80, school=2)
        self.assertEqual(deep.chuanshi(self.s, TW, key), deep.BAD_MATERIAL)
        self.s['base']['school'] = 1
        self.assertEqual(deep.chuanshi(self.s, TW, key.encode()), 0)
        self.assertEqual(self.s[BAG][key]['No'], 1011106)
        self.assertEqual(self.s['base']['gold'], before['base']['gold'] - row['cs_gold'])
        self.assertEqual(deep.chuanshi(self.s, TW, key), deep.NO_MATERIAL)
        equipment.validate(self.s, TW)

    def test_purify_refine_and_skill_inheritance_is_atomic(self):
        old = gear(self.s, 109107)
        new = gear(self.s, 109108)
        a, b = self.s[BAG][old], self.s[BAG][new]
        a.update(purify_level=4, purify_enhance_level=1, refine_enhance_level=2,
                 passive_skill=18, own_skills={0: {'passive_skill': 2}}, bind=1)
        args = (old, new, False, False, True, True, False, 0, 0, [-1, 0], [-1, 0], b'local')
        self.s['base']['gold'] = 1
        before = deepcopy(self.s)
        self.assertEqual(deep.inherit(self.s, TW, *args), equip_upgrade.LACK_GOLD)
        self.assertEqual(deep.inherit(self.s, TW, *args[:9], [0, 0], [-1, 0], b'id'), deep.TEJI_SLOT)
        self.assertEqual(before, self.s)
        self.s['base']['gold'] = 1_000_000
        self.assertEqual(deep.inherit(self.s, TW, *args), 0)
        self.assertEqual((b['purify_level'], b['purify_enhance_level'], b['refine_enhance_level']), (4, 1, 2))
        self.assertEqual((b['passive_skill'], b['own_skills'][0]['passive_skill'], b['bind']), (18, 2, 1))
        self.assertNotIn('passive_skill', a)
        self.assertEqual(a['own_skills'], {0: {}})
        cost = next(r for r in TW.rows['inherit_cost'].values() if r['level_min'] <= 120 <= r['level_max'])
        self.assertEqual(self.s['base']['gold'], 1_000_000 - 100_000 - 100_000
                         - cost['inherit_refining_reinforce_cost'] - cost['inherit_skill_cost'] * 2)
        before = deepcopy(self.s)
        self.assertNotEqual(deep.inherit(self.s, TW, *args), 0)
        self.assertEqual(self.s, before)
        self.assertEqual(deep.inherit(self.s, TW, old, new, 0, 0, 0, [], [], b'id'), equip_growth.INHERIT_EMPTY)

    def test_slot_binding_upgrade_turn_and_empty_bag_rollback(self):
        key = gear(self.s, 103107, worn=True)
        other = gear(self.s, 104107)
        wrong = gear(self.s, 101107, worn=True)
        jade = give(self.s, HARD)
        self.s['base']['level'] = 99
        self.refuse(deep.LEVEL, UNLOCK, key)
        self.s['base']['level'] = 100
        self.refuse(deep.NOT_WORN, UNLOCK, other)
        self.refuse(deep.NO_SLOT, UNLOCK, wrong)
        self.refuse(deep.LOCKED, PUT, key, jade)
        self.ok(UNLOCK, key)
        self.refuse(deep.UNLOCKED, UNLOCK, key)
        self.refuse(deep.NO_JADE, REMOVE, key)
        self.refuse(150036, PUT, key, jade, in_battle=True)
        self.ok(PUT, key.encode(), jade.encode())
        self.assertEqual(self.s[WORN][key]['mingzhui_slot'], HARD)
        self.refuse(deep.INVALID_JADE, PUT, key, jade)
        self.refuse(deep.LACK_PEACE, UP, key)
        self.refuse(150035, TURN, key, in_battle=True)
        self.ok(TURN, key)
        self.assertEqual(self.s['base']['silver'], 9_900_000)
        self.assertEqual(self.s[WORN][key]['mingzhui_slot'], SOFT)
        give(self.s, FRAGMENT, 150, bound=True)
        self.ok(UP, key)
        self.assertEqual(self.s['base']['gold'], 97_000_000)
        self.assertEqual(self.s[WORN][key]['mingzhui_slot'], 3165006)
        self.assertEqual(self.s[WORN][key]['bind'], 1)
        self.refuse(150038, REMOVE, key, in_battle=True)
        self.ok(REMOVE, key)
        self.assertEqual(count(self.s, 3165006, bound=True), 1)
        self.assertEqual(self.s[WORN][key]['mingzhui_slot'], 0)
        self.assertEqual(deep.bonuses(self.s, TW), {})

    def test_full_bag_and_replacement_never_discard_or_duplicate(self):
        key = gear(self.s, 103107, worn=True)
        self.ok(UNLOCK, key)
        self.ok(PUT, key, give(self.s, HARD))
        new = give(self.s, SOFT, self.s[NORMAL_BAG]['capacity'])
        self.refuse(equip_growth.BAG_TOO_FULL, REMOVE, key)
        self.ok(PUT, key, new)
        self.assertEqual(count(self.s, HARD, bound=True), 1)
        self.assertEqual(count(self.s, SOFT), 39)
        self.refuse(deep.INVALID_JADE, PUT, key, new)
        self.assertEqual(self.s[WORN][key]['mingzhui_slot'], SOFT)

    def test_linked_appearance_and_passives_require_real_durability(self):
        self.refuse(deep.VIEW_LOCKED, SHOW)
        keys = six(self.s)
        before = deepcopy(self.s)
        effects = deep.mingzhui_effects(self.s, TW)
        self.assertEqual(effects['attrs'], deep.bonuses(self.s, TW))
        self.assertEqual(effects['skills'], {316006: 3})
        self.assertEqual(effects['buffs'][311020], 1)
        self.assertEqual(effects['xiuwei'], 444)
        self.assertEqual(self.s, before)
        self.ok(SHOW)
        views = self.s['equip_views']
        self.assertEqual(views['dress_views'], {977: {'index': 15}})
        self.assertEqual(views['has_views'], {})
        self.ok(HIDE)
        self.assertEqual(views['dress_views'], {})
        self.ok(SHOW)
        for key in keys[:3]:
            self.ok(TURN, key)
        self.assertEqual(deep.mingzhui_effects(self.s, TW)['skills'], {316001: 3})
        self.s[WORN][keys[0]]['durability'] = 0
        deep.refresh_view(self.s, TW)
        self.assertEqual(views['dress_views'], {})
        self.assertNotIn(311020, deep.mingzhui_effects(self.s, TW)['buffs'])
        self.refuse(deep.VIEW_LOCKED, SHOW)
        self.s[WORN][keys[0]]['durability'] = 1
        self.ok(SHOW)
        self.ok(REMOVE, keys[1])
        self.assertEqual(views['dress_views'], {})

    def test_bag_upgrade_side_and_legacy_split(self):
        key = give(self.s, HARD)
        self.s['base']['silver'] = 0
        self.refuse(deep.SILVER, SWITCH, key)
        self.s['base']['silver'] = 100_000
        self.ok(SWITCH, key)
        self.assertEqual(self.s[NORMAL_BAG][key]['No'], SOFT)
        self.assertEqual(self.s['base']['silver'], 0)
        self.refuse(deep.LACK_PEACE, UPGRADE, key)
        give(self.s, FRAGMENT, 150, bound=True)
        self.ok(UPGRADE, key)
        self.assertEqual(self.s[NORMAL_BAG][key]['No'], 3165006)
        self.assertEqual(self.s[NORMAL_BAG][key]['bind'], 1)
        self.ok(BREAK, key)
        self.assertEqual(count(self.s, SOFT, bound=True), 2)
        self.refuse(deep.INVALID_JADE, BREAK, key)
        self.refuse(deep.JADE_CAP, UPGRADE, give(self.s, 3165017))
        self.refuse(deep.NO_JADE, UPGRADE, give(self.s, 3165019))

    def test_quick_compose_consumes_sorted_prefix_returns_excess(self):
        a, b = give(self.s, 3165005), give(self.s, 3165005, bound=True)
        other = give(self.s, SOFT)
        self.refuse(deep.JADE_SIDE, COMPOSE, 3165007, {a: 1, other: 1})
        self.refuse(deep.INVALID_JADE, COMPOSE, 3165007, {a: 1, a.encode(): 1})
        self.refuse(deep.INVALID_JADE, COMPOSE, 3165007, {a: True})
        self.refuse(deep.LACK_STUFF, COMPOSE, 3165007, {a: 1})
        self.refuse(deep.INVALID_JADE, COMPOSE, 3165007, {b: 2})
        self.ok(COMPOSE, 3165007, {b: 1, a.encode(): 1})
        self.assertEqual(count(self.s, HARD, bound=True), 1)
        self.assertEqual(count(self.s, 3165007, bound=True), 1)
        self.assertEqual(count(self.s, SOFT), 1)
        self.refuse(deep.INVALID_JADE, COMPOSE, 3165007, {b: 1, a: 1})
        c, d, extra = give(self.s, HARD), give(self.s, HARD), give(self.s, HARD, bound=True)
        self.ok(COMPOSE, 3165005, {extra: 1, c: 1, d: 1})
        self.assertIn(extra, self.s[NORMAL_BAG])
        self.assertEqual(count(self.s, 3165005, bound=False), 1)

    def test_fragments_require_hammer_and_correct_stone(self):
        key = give(self.s, 3165005)
        self.refuse(deep.LACK_STUFF, SPLIT, key)
        give(self.s, HAMMER, bound=True)
        self.refuse(150037, SPLIT, key, in_battle=True)
        self.ok(SPLIT, key)
        self.assertEqual(count(self.s, FRAGMENT, bound=True), 250)
        self.assertEqual(count(self.s, HAMMER), 0)
        self.refuse(deep.INVALID_JADE, SPLIT, key)
        raw = give(self.s, ROUGH)
        wrong = give(self.s, HAMMER)
        self.refuse(deep.INVALID_JADE, STONE, wrong)
        self.ok(STONE, raw)
        self.assertEqual(count(self.s, FRAGMENT, bound=False), 100)
        self.refuse(deep.INVALID_JADE, STONE, raw)

    def test_teji_slots_switch_exchange_and_detach(self):
        key = gear(self.s, 101160, worn=True)
        item = self.s[WORN][key]
        item['passive_skill'] = 18
        self.refuse(deep.TEJI_BATTLE, OPEN, key, 0, in_battle=True)
        self.refuse(deep.TEJI_SLOT, OPEN, key, 2)
        self.refuse(deep.TEJI_SLOT, CHANGE, key, True)
        self.ok(OPEN, key, 0)
        self.ok(OPEN, key, 1)
        self.assertEqual(self.s['base']['gold'], 99_600_000)
        self.refuse(deep.TEJI_UNLOCKED, OPEN, key, 0)
        self.refuse(deep.TEJI_EMPTY, CHANGE, key, 0)
        item['own_skills'][0].update(passive_skill=2)
        self.refuse(deep.TEJI_FAIR, CHANGE, key, 0, in_fair_lunjian=True)
        self.refuse(deep.FAIR_BLOCKED, REFINE, key, 304003, in_fair_lunjian=True)
        self.ok(CHANGE, key, 0)
        self.assertEqual(fields.project_teji(self.s[WORN]), {2: 1})
        self.assertEqual(item['own_skills'][0], {'passive_skill': 18})
        self.ok(CHANGE, key, 0)
        self.ok(EXCHANGE, key, -1)
        self.assertEqual(count(self.s, 503198, bound=False), 10)
        self.assertEqual(fields.project_teji(self.s[WORN]), {2: 1})
        self.assertEqual(item['own_skills'][0], {})
        self.ok(DETACH, key, -1)
        self.assertEqual(count(self.s, 363001, bound=True), 1)
        self.refuse(deep.TEJI_EMPTY, DETACH, key, -1)
        self.refuse(deep.TEJI_EMPTY, EXCHANGE, key, -1)
        item.update(passive_skill=18, bind=1)
        self.ok(EXCHANGE, key, -1)
        self.assertEqual(count(self.s, 503199, bound=True), 10)

    def test_confirmed_skill_overwrite_transfers_only_active_bonus(self):
        src = gear(self.s, 101160)
        dst = gear(self.s, 101107, worn=True)
        source, target = self.s[BAG][src], self.s[WORN][dst]
        source.update(passive_skill=2, add_skill={'CRI': 5})
        target.update(passive_skill=18, add_skill={'HP_MAX': 80},
                      own_skills={0: {'passive_skill': 1, 'add_skill': {'HIT_RE': 6}}})
        self.assertEqual(deep.bonuses(self.s, TW), {'HP_MAX': 80})
        self.assertEqual(deep.inherit(self.s, TW, src, dst, 0, 0, 0, [-1], [-1], b'id'), 0)
        self.assertEqual(target['passive_skill'], 2)
        self.assertNotIn('passive_skill', source)
        self.assertNotIn('add_skill', source)
        self.assertEqual(deep.bonuses(self.s, TW), {'CRI': 5})
        self.ok(CHANGE, dst, 0)
        self.assertEqual(deep.bonuses(self.s, TW), {'HIT_RE': 6})

    def test_teji_refusals_and_score(self):
        key = gear(self.s, 101160, worn=True)
        item = self.s[WORN][key]
        item.update(passive_skill=20, bind=1)
        self.refuse(deep.TEJI_EXCHANGE, EXCHANGE, key, -1)
        item['passive_skill'] = 3
        self.refuse(deep.TEJI_REMOVE, DETACH, key, -1)
        item.update(passive_skill=1, own_skills={0: {'passive_skill': 2}})
        self.assertEqual(deep.teji_xiuwei(item, TW), 230)
        item['passive_skill'] = 87
        row = TW.get('equip_skill_attr_add', 129)
        self.assertEqual(deep.teji_attack_preview(self.s, TW),
                         {'min_atk': row['min_atk_1'], 'max_atk': row['max_atk_1']})
        give(self.s, HARD, self.s[NORMAL_BAG]['capacity'])
        self.refuse(equip_growth.BAG_TOO_FULL, DETACH, key, -1)

    def test_forge_book_library_and_original_probability(self):
        row = TW.get('equips', 101160)
        item = {'No': 101160}
        self.assertEqual(deep.apply_forge_skill(item, TW, row, -1, -1, rng=Random(0)), 0)
        self.assertNotIn('passive_skill', item)
        self.assertEqual(deep.apply_forge_skill(item, TW, row, 311001, -1, rng=Random(0)), 0)
        self.assertIn(item['passive_skill'], TW.get('equip_skill_store', 71)['special_skills_list'])
        self.assertEqual(deep.apply_forge_skill(item, TW, row, 311001, 363002), 0)
        self.assertEqual(item['passive_skill'], 7)
        self.assertEqual(deep.apply_forge_skill(item, TW, row, -1, 7), deep.BAD_MATERIAL)
        self.assertEqual(item, {'No': 101160, 'passive_skill': 7})


class Wire(unittest.IsolatedAsyncioTestCase):
    """Exercise real codec, signed catalog names, actor lock and disposable SQLite saves."""

    def game(self, state):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        world = Harness(Path(tmp.name) / 'p9a.db', tw=TW, schema=SCHEMA, state=state)
        self.addCleanup(lambda: world.db.__exit__())
        world.player.combat = SimpleNamespace(in_battle=False)
        return world

    def relog(self, world):
        before = world.state()
        self.assertEqual(world.db.pending(world.player.actor.properties.entity_id), [])
        world.relog()
        world.player.combat = SimpleNamespace(in_battle=False)
        self.assertEqual(world.state(), before)

    async def test_wire_purify_reject_and_durable_refine_failure(self):
        state = character(100)
        key = gear(state, 101107, worn=True)
        state[WORN][key]['refine_enhance_level'] = 1
        give(state, 304003, 6)
        give(state, 322002, 1)
        give(state, 310002, 100)
        world = self.game(state)
        self.assertEqual(await world.call(PURIFY, key), [(PURIFY + '_back', [112026, 0, key.encode()])])
        self.assertEqual(await world.call(PURIFY, key), [(PURIFY + '_back', [112027, 112012, key.encode()])])
        with patch.object(deep.SystemRandom, 'randrange', return_value=99):
            self.assertEqual(await world.call(REFINE, key, 304003), [(REFINE + '_back', [112027, 112373])])
        self.assertEqual(world.state()[WORN][key]['refine_enhance_failed_cnt'], 1)
        self.assertEqual(count(world.state(), 304003), 0)
        self.relog(world)
        self.assertEqual(world.state()[WORN][key]['purify_level'], 1)
        self.assertNotIn(WORN, world.state(View.OBSERVER))
        self.assertEqual(await world.call('rpc_fumo_slot_equip', 1, 324002, 200, 1),
                         [('rpc_fumo_slot_equip_back', [112027, 112009, 0])])

    async def test_concurrent_duplicate_mingzhui_request_and_no_stale_session(self):
        state = character(100)
        key = gear(state, 103107, worn=True)
        jade = give(state, HARD)
        world = self.game(state)
        handler = world.registry.current.by_name[UNLOCK].handler
        await asyncio.gather(*(handler(world.session, UNLOCK, (key.encode(),)) for _ in range(2)))
        self.assertEqual(world.sent, [(UNLOCK + '_back', [112026]), (UNLOCK + '_back', [150002])])
        self.assertEqual(world.state()['base']['gold'], 98_000_000)
        world.player.combat.in_battle = True
        self.assertEqual(await world.call(PUT, key, jade), [(PUT + '_back', [150036])])
        world.player.combat.in_battle = False
        self.assertEqual(await world.call(PUT, key, jade), [(PUT + '_back', [112026])])
        self.assertEqual(await world.call(PUT, key, jade), [(PUT + '_back', [150004])])
        session = world.session
        self.relog(world)
        self.assertEqual(world.state()[WORN][key]['mingzhui_slot'], HARD)
        before = world.state()
        await handler(session, REMOVE, [key])
        self.assertEqual(before, world.state())
        self.assertEqual(await world.call(REMOVE, key), [(REMOVE + '_back', [112026])])
        self.relog(world)
        self.assertEqual(count(world.state(), HARD, bound=True), 1)

    async def test_compose_switch_in_place_and_teji_callbacks(self):
        state = character()
        a, b = give(state, HARD), give(state, HARD, bound=True)
        key = gear(state, 101160)
        state[BAG][key].update(passive_skill=18, own_skills={0: {'passive_skill': 2}})
        world = self.game(state)
        self.assertEqual(await world.call(COMPOSE, 3165005, {a: 1, b: 1}), [(COMPOSE + '_back', [112026])])
        jewel = next(k for k, it in item_entries(world.state()[NORMAL_BAG]) if it['No'] == 3165005)
        self.assertEqual(await world.call(SWITCH, jewel), [(SWITCH + '_back', [112026])])
        self.assertEqual(await world.call(EXCHANGE, key, -1), [(EXCHANGE + '_back', [{'r': 1, 'err': 0}])])
        self.assertEqual(await world.call(DETACH, key, -1), [('rpc_equip_attr_take_off_back', [{'err': 0}])])
        self.assertEqual(await world.call(OPEN, key, 1), [(OPEN + '_back', [{'err': 0}])])
        self.relog(world)
        self.assertEqual(world.state()[NORMAL_BAG][jewel]['No'], 3165006)
        self.assertEqual(world.state()[BAG][key]['own_skills'], {0: {}, 1: {}})
        self.assertEqual(count(world.state(), 503198), 10)
        self.assertEqual(count(world.state(), 363001, bound=True), 1)

    async def test_view_only_uses_property_sync_and_survives_relog(self):
        state = character()
        keys = six(state)
        world = self.game(state)
        self.assertEqual(await world.call(SHOW), [])
        self.assertEqual(world.state()['equip_views']['dress_views'], {977: {'index': 15}})
        revision = world.player.actor.properties.revision
        self.assertEqual(await world.call(SHOW), [])
        self.assertEqual(world.player.actor.properties.revision, revision)
        self.relog(world)
        self.assertEqual(await world.call(HIDE), [])
        self.assertEqual(world.state()['equip_views']['dress_views'], {})
        self.assertEqual(await world.call(SHOW), [])
        self.assertEqual(await world.call(REMOVE, keys[0]), [(REMOVE + '_back', [112026])])
        self.relog(world)
        self.assertEqual(world.state()['equip_views']['dress_views'], {})
        self.assertEqual(world.state()['equip_views']['has_views'], {})


if __name__ == '__main__':
    unittest.main()
