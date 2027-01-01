"""P1-A: school skills, school resource, buffs, geometry and multi-target hits."""
from contextlib import contextmanager
from copy import deepcopy
import asyncio
import math
import random
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities.base import Entity
from hjyy.entities.avatar_members import imp_combat
from hjyy.services import (
    battle_effects as buffs, battle_range, combat, equipment, growth, skill_panel,
)
from hjyy.services.battle_hits import (
    _apply, _functional_hit, _invincible, _monster_strike, _point, _targets, report,
)
from hjyy.services.battle_math import Hit, calculate, monster_attrs, player_attrs
from hjyy.services.combat import Cast, Combat, SCHOOL_RES_MAX, _visible_target, valid_party
from hjyy.services.monsters import MonsterPoint
from hjyy.services.tables import TableError
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.sync.growth import ATTRS, PUBLIC_ATTRS, STATS
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions


class _Props:
    """Owner-root reader backed by the same mutable dict as a fake player."""

    def __init__(self, state):
        self._state = state

    def snapshot_root(self, name, view):
        return deepcopy(self._state[name])

    def has_root(self, name):
        return name in self._state

    @contextmanager
    def edit(self):
        draft = deepcopy(self._state)
        yield draft
        self._state.clear()
        self._state.update(draft)


class _World:
    def __init__(self, tw):
        self.tw = tw
        self.players = {}
        self.monsters = {}
        self.flushed = []
        self.app = SimpleNamespace(db=SimpleNamespace(delivered=self._delivered))

    async def _delivered(self, receipt):
        return None

    def add(self, *players):
        for p in players:
            self.players[p.guid] = p
            p.session.app.world = self
        for viewer in self.players.values():
            for p in players:
                viewer.view.members[p.guid] = SimpleNamespace(actor=p.actor)
        for guid, mob in self.monsters.items():
            for p in players:
                p.view.members[guid] = SimpleNamespace(actor=mob)
        return players

    def add_monster(self, mob, *players):
        self.monsters[mob.guid] = mob
        for p in self.players.values():
            p.view.members[mob.guid] = SimpleNamespace(actor=mob)
        return mob

    def candidates(self, scene, simulator=False):
        result = {g: p.actor for g, p in self.players.items()
                  if p.actor.body.spaceno == scene}
        result.update({g: m for g, m in self.monsters.items()
                       if m.body.point.scene == scene})
        return result

    async def change_locked(self, player, operation, change):
        draft = deepcopy(player.state)
        change(draft)
        player.state.clear()
        player.state.update(draft)
        player.revision += 1
        return None

    async def flush_owner(self, player):
        self.flushed.append((player.guid, player.revision))


def _character(tw, school=1, level=40, old_school=0, scene=5, pos=(0.0, 0.0, 0.0),
               yaw=0.0, guid=1, attr=None):
    state = {'base': dict(school=school, level=level, exp=tw.level_start(level)),
             'attr': dict(HP=100, HP_MAX=100)}
    if old_school:
        state['base']['old_school'] = old_school
    if attr:
        state['attr'].update(attr)
    equipment.initialize(state, tw)
    growth.initialize(state, tw)
    props = _Props(state)
    entity = Entity('Avatar', guid.to_bytes(8, 'little'), guid)
    show = tw.get('school_show', school)
    body_type = show['bodytype'][0]
    body = SimpleNamespace(school=school, body_type=body_type, level=level,
                           position=tuple(pos), yaw=yaw, spaceno=scene)
    synced, logs, replies = [], [], []

    async def reply(method, data):
        replies.append((method, data))

    session = SimpleNamespace(
        app=SimpleNamespace(world=None),
        conn=SimpleNamespace(abort=lambda: None),
        reply=reply,
        log=lambda *a, **k: logs.append((a, k)),
        is_simulator=False,
        state='IN_GAME',
    )
    actor = SimpleNamespace(
        entity=entity, properties=props, body=body, guid=guid,
        sync=lambda event, data, **kw: synced.append((event, data)),
        activity=SimpleNamespace(finish=lambda **kw: None),
        stop_run=lambda *a, **kw: None,
    )
    player = SimpleNamespace(
        guid=guid, state=state, actor=actor, session=session, revision=0,
        view=SimpleNamespace(members={}, private_monsters={}, epoch=1),
        lock=asyncio.Lock(), combat=Combat(), pending=False,
        synced=synced, logs=logs, replies=replies,
    )
    return player


def _monster(tw, guid=1000, no=10114, scene=5, pos=(0.0, 0.0, 0.0), yaw=0.0,
             innate=()):
    template = tw.get('monsters', no)
    point = SimpleNamespace(scene=scene, serial=1, number=no, template=template,
                            innate=tuple(innate), task_id=None)
    attrs = monster_attrs(tw, template)
    entity = Entity('Monster', (guid + 100).to_bytes(8, 'little'), guid)
    published = []
    body = SimpleNamespace(
        point=point, attrs=attrs, effects={}, position=tuple(pos), yaw=yaw,
        died=None, resolving=False, expires=None, hate={}, target=b'',
        sequence=0, next_attack=0,
        provoke=lambda *a: None, publish=lambda actor: published.append(dict(body.effects)),
        advance=lambda *a: False,
    )
    mob = SimpleNamespace(guid=guid, entity=entity, body=body, template=no,
                          placement=1, properties=None, published=published,
                          synced=[], sync=lambda e, d, **kw: mob.synced.append((e, d)))
    return mob


def _cast_args(no, tid=1, target=b'', waiting=0):
    return [0, 0, 0, 0, target, 0, 0, waiting, no, tid, 0, 0, []]


def _ctx():
    return SimpleNamespace(epoch=1)


class SchemaAndGrowthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        growth.check_tables(cls.tw)

    def test_school_res_permissions_and_projection(self):
        self.assertIsNone(verify_permissions(CATALOG))
        rule = ATTRS['SCHOOL_RES']
        public = PUBLIC_ATTRS.children['SCHOOL_RES']
        self.assertIs(rule.kind, int)
        self.assertIs(public.kind, int)
        self.assertTrue(rule.allows(View.OWNER))
        self.assertTrue(rule.allows(View.STORE))
        self.assertTrue(public.allows(View.OWNER))
        self.assertTrue(public.allows(View.OBSERVER))
        self.assertTrue(public.allows(View.STORE))
        projected = PUBLIC_ATTRS.project(
            {'HP': 12, 'HP_MAX': 30, 'SCHOOL_RES': 42}, View.OBSERVER)
        self.assertEqual(projected, {'HP': 12, 'HP_MAX': 30})
        owned = PUBLIC_ATTRS.project(
            {'HP': 12, 'HP_MAX': 30, 'SCHOOL_RES': 42}, View.OWNER)
        self.assertEqual(owned['SCHOOL_RES'], 42)
        state = _character(self.tw, school=10, level=30).state
        state['attr']['SCHOOL_RES'] = 77
        growth.recalculate(state, self.tw)
        peer = CATALOG.project(state, View.OBSERVER)
        saved = CATALOG.project(state, View.STORE)
        self.assertNotIn('SCHOOL_RES', peer['attr'])
        self.assertEqual(peer['attr'], {k: state['attr'][k]
                                        for k in ('HP', 'HP_MAX', 'QINGGONG_VALUE')})
        self.assertEqual(saved['attr']['SCHOOL_RES'], 77)

    def test_school_res_recalculate_initializes_clamps_and_preserves(self):
        state = _character(self.tw, school=1, level=30).state
        self.assertEqual(state['attr']['SCHOOL_RES'], 0)
        state['attr']['SCHOOL_RES'] = 77
        growth.recalculate(state, self.tw)
        self.assertEqual(state['attr']['SCHOOL_RES'], 77)
        state['attr']['SCHOOL_RES'] = 150
        growth.recalculate(state, self.tw)
        self.assertEqual(state['attr']['SCHOOL_RES'], SCHOOL_RES_MAX)
        state['attr']['SCHOOL_RES'] = -4
        growth.recalculate(state, self.tw)
        self.assertEqual(state['attr']['SCHOOL_RES'], 0)
        state['attr']['SCHOOL_RES'] = 1.5
        with self.assertRaises(FieldError):
            growth.recalculate(state, self.tw)
        state['attr']['SCHOOL_RES'] = True
        with self.assertRaises(FieldError):
            growth.recalculate(state, self.tw)

    def test_all_schools_panel_lengths_and_guan_shan_slot18(self):
        for school in range(1, 11):
            with self.subTest(school=school):
                state = _character(self.tw, school=school, level=30).state
                skills = Combat.skills(self.tw, state['base'])
                slots = skills['slot']
                if school == 10:
                    self.assertEqual(len(slots), 19)
                    self.assertEqual(slots[15:], [0, 0, 0, 1001018])
                    self.assertEqual(slots[18], 1001018)
                    self.assertIn(1001018, skills)
                    self.assertEqual(skills[1001018]['_level'], 1)
                    self.assertEqual(skills[1001018]['cd'], 8.0)
                    for no in (1010202, 1010203):
                        self.assertIn(no, skills)
                else:
                    self.assertEqual(len(slots), 15)
                    self.assertNotIn(1001018, slots)
                self.assertIn(slots[0], skills)

    def test_old_guan_shan_15_slot_save_migrates_without_losing_resource(self):
        original = _character(self.tw, school=10, level=30).state
        original['attr']['SCHOOL_RES'] = 77
        old = deepcopy(original)
        old_slots = original['skills']['slot'][:15]
        old_skills = {'slot': deepcopy(old_slots)}
        for no in old_slots:
            if no and no in original['skills']:
                old_skills[no] = deepcopy(original['skills'][no])
        self.assertNotIn(1001018, old_skills)
        old['skills'] = old_skills
        growth.initialize(old, self.tw)
        self.assertEqual(len(old['skills']['slot']), 19)
        self.assertEqual(old['skills']['slot'][15:], [0, 0, 0, 1001018])
        self.assertIn(1001018, old['skills'])
        self.assertIn(1010202, old['skills'])
        self.assertIn(1010203, old['skills'])
        self.assertEqual(old['attr']['SCHOOL_RES'], 77)
        self.assertEqual(old['attr']['XIUWEI'], original['attr']['XIUWEI'])
        self.assertEqual(old['base']['max_xiuwei'], original['base']['max_xiuwei'])

    def test_slot_error_and_skill_inputs_skip_non_panel_placeholders(self):
        state = _character(self.tw, school=10, level=30).state
        base, skills = state['base'], state['skills']
        slots = skills['slot']
        self.assertEqual(skill_panel.slot_error(self.tw, base, slots, slots.copy()), 0)
        swapped = slots.copy()
        swapped[1], swapped[2] = slots[2], slots[1]
        self.assertEqual(skill_panel.slot_error(self.tw, base, slots, swapped), 0)
        bad = slots.copy()
        bad[15] = 1001030
        self.assertEqual(skill_panel.slot_error(self.tw, base, slots, bad), skill_panel.INVALID)
        bad2 = slots.copy()
        bad2[15] = slots[1]
        bad2[1] = 0
        self.assertEqual(skill_panel.slot_error(self.tw, base, slots, bad2), skill_panel.INVALID)
        current_bad = slots.copy()
        current_bad[15] = 1001030
        self.assertEqual(skill_panel.slot_error(self.tw, base, current_bad, slots),
                         skill_panel.INVALID)
        names = dict(growth._skill_inputs(self.tw, base, skills))
        self.assertTrue(names)
        # Non-panel placeholders are skipped, but a non-placeholder value there fails.
        broken = deepcopy(skills)
        broken['slot'][16] = 1001001
        with self.assertRaises(FieldError):
            list(growth._skill_inputs(self.tw, base, broken))
        # School 10 formulas still evaluate with the sparse tail.
        growth.recalculate(state, self.tw)


class BuffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def school_buff_ids(self):
        ids = set()
        school_skill_ids = {r['id']: r.get('school') for r in self.tw.rows['skill'].values()}
        def add(value):
            if type(value) is int and value > 0:
                ids.add(value)
            elif type(value) in (tuple, list):
                for item in value:
                    add(item)
        for row in self.tw.rows['skill'].values():
            if row.get('school') in range(1, 11):
                for key in ('skill_begin_buff', 'skill_end_buff'):
                    add(row.get(key))
        for point in self.tw.rows['hit_points'].values():
            if school_skill_ids.get(point.get('skill_id')) in range(1, 11):
                for buff in point.get('buffs') or ():
                    if hasattr(buff, 'get'):
                        add(buff.get('no'))
        return ids

    def test_all_school_buffs_apply_without_table_error(self):
        ids = self.school_buff_ids()
        existing = {no for no in ids if f'{no}_1' in self.tw.rows['buffs']}
        self.assertGreaterEqual(len(existing), 186)
        levels = {}
        for row in self.tw.rows['buffs'].values():
            no = row.get('No')
            if no in ids:
                levels.setdefault(no, set()).add(row.get('level', 1))
        random.seed(7)
        for no in sorted(ids):
            for level in sorted(levels.get(no, (1,))):
                effects = {}
                try:
                    buffs.apply(effects, self.tw, no, 100.0, 5, level=level,
                                duration=None, battle=True)
                except TableError as exc:
                    self.fail(f'{no}_{level} raised {exc}')
        # Missing rows are logged/skipped, never raised.
        for no in (2008, 9010403, 9010803, 99999999):
            effects = {}
            buffs.apply(effects, self.tw, no, 100.0, 5, battle=True)
            self.assertEqual(effects, {})

    def test_rm_cond_duration_and_casting_lifecycle(self):
        fx = {}
        buffs.apply(fx, self.tw, 3036, 100.0, 5)
        self.assertEqual(fx[3036].duration, 8.0)
        fx = {}
        buffs.apply(fx, self.tw, 1018, 100.0, 5)
        self.assertEqual(fx[1018].duration, 10.0)
        fx = {}
        buffs.apply(fx, self.tw, 2015, 100.0, 5)
        self.assertEqual(fx[2015].duration, 5.0)
        fx = {}
        buffs.apply(fx, self.tw, 2015, 100.0, 5, duration=2.5)
        self.assertEqual(fx[2015].duration, 2.5)
        fx = {}
        buffs.apply(fx, self.tw, 6, 100.0, 5)
        self.assertEqual(fx[6].duration, 0.0)
        # rm_cond 7 (stealth) and 8 both disappear when a skill is cast.
        for no in (5001, 5002):
            fx = {}
            buffs.apply(fx, self.tw, no, 100.0, 5)
            self.assertIn(no, buffs.active(fx, 101.0, 5, battle=False, casting=False))
            self.assertNotIn(no, buffs.active(fx, 101.0, 5, battle=False, casting=True))

    def test_purge_control_keeps_non_control_effects(self):
        fx = {}
        buffs.apply(fx, self.tw, 1000001, 100.0, 5, duration=10)
        buffs.apply(fx, self.tw, 3036, 100.0, 5)
        buffs.apply(fx, self.tw, 7115, 100.0, 5)
        self.assertTrue(buffs.has(fx, 'control'))
        self.assertTrue(buffs.has(fx, 'fb_skill'))
        self.assertTrue(buffs.has(fx, 'fb_move'))
        purged = buffs.purge_control(fx)
        self.assertNotIn(1000001, purged)
        self.assertIn(3036, purged)
        self.assertIn(7115, purged)
        self.assertFalse(buffs.has(purged, 'control'))
        self.assertFalse(buffs.has(purged, 'fb_skill'))
        self.assertFalse(buffs.has(purged, 'fb_move'))

    def test_adjust_percent_rates_flat_values_and_buff_table_columns(self):
        row = {'No': 999, 'level': 1, 'P_ATK_RATE': 0.1, 'M_ATK_RATE': 0.2,
               'P_DEF_RATE': 0.5, 'M_DEF_RATE': 0.25,
               'RATE_RE_FINAL': 0.15, 'RATE_RE_CRI': 0.2, 'RATE_UP_CRI': 0.3,
               'M_DMG_RATE_UP': 0.4, 'P_DMG_RATE_UP': 0.5, 'RATE_UP_FINAL': 0.1,
               'BEHEAL_RATE_UP': 0.2, 'boss_dmg_re_rate': 0.3, 'CON': 5}
        fx = {999: buffs.Effect(row, 0.0, 5, 0.0, 1)}
        attrs = {'P_ATK_MIN': 100, 'P_ATK_MAX': 200, 'M_ATK_MIN': 100,
                 'M_ATK_MAX': 200, 'P_DEF': 100, 'M_DEF': 100,
                 'RATE_RE_FINAL': 0, 'RATE_RE_CRI': 0, 'RATE_UP_CRI': 0,
                 'M_DMG_RATE_UP': 0, 'P_DMG_RATE_UP': 0, 'RATE_UP_FINAL': 0,
                 'BEHEAL_RATE_UP': 0, 'boss_dmg_re_rate': 0, 'CON': 1}
        out = buffs.adjust(attrs, fx)
        self.assertAlmostEqual(out['P_ATK_MIN'], 110)
        self.assertAlmostEqual(out['P_ATK_MAX'], 220)
        self.assertAlmostEqual(out['M_ATK_MIN'], 120)
        self.assertAlmostEqual(out['M_ATK_MAX'], 240)
        self.assertAlmostEqual(out['P_DEF'], 150)
        self.assertAlmostEqual(out['M_DEF'], 125)
        self.assertAlmostEqual(out['RATE_RE_FINAL'], 0.15)
        self.assertAlmostEqual(out['RATE_RE_CRI'], 0.2)
        self.assertAlmostEqual(out['RATE_UP_CRI'], 0.3)
        self.assertAlmostEqual(out['M_DMG_RATE_UP'], 0.4)
        self.assertAlmostEqual(out['P_DMG_RATE_UP'], 0.5)
        self.assertAlmostEqual(out['RATE_UP_FINAL'], 0.1)
        self.assertAlmostEqual(out['BEHEAL_RATE_UP'], 0.2)
        self.assertAlmostEqual(out['boss_dmg_re_rate'], 0.3)
        self.assertEqual(out['CON'], 6)

        # The shipped TW table spells attack percentages with MIN/MAX columns.
        actual = {}
        buffs.apply(actual, self.tw, 1002, 100.0, 5)
        actual_out = buffs.adjust(
            {'P_ATK_MIN': 100, 'P_ATK_MAX': 200, 'M_ATK_MIN': 100,
             'M_ATK_MAX': 200, 'P_DEF': 100, 'M_DEF': 100}, actual)
        self.assertAlmostEqual(actual_out['P_ATK_MIN'], 110)
        self.assertAlmostEqual(actual_out['P_ATK_MAX'], 220)
        self.assertAlmostEqual(actual_out['M_ATK_MIN'], 110)
        self.assertAlmostEqual(actual_out['M_ATK_MAX'], 220)
        defense = {}
        buffs.apply(defense, self.tw, 10002, 100.0, 5)
        defense_out = buffs.adjust({'P_DEF': 100, 'M_DEF': 100}, defense)
        self.assertAlmostEqual(defense_out['P_DEF'], 400)
        self.assertAlmostEqual(defense_out['M_DEF'], 400)

    def test_stacked_real_defense_debuffs_never_make_defense_negative(self):
        effects = {no: buffs.Effect(self.tw.get('buffs', no), 0.0, 5, 0.0, 1)
                   for no in ('20005_11', '1048_1')}
        out = buffs.adjust({'P_DEF': 100, 'M_DEF': 100}, effects)
        self.assertEqual((out['P_DEF'], out['M_DEF']), (0, 0))

    def test_attack_and_defense_percentage_floor(self):
        keys = ('P_DEF', 'M_DEF', 'P_ATK_MIN', 'P_ATK_MAX', 'M_ATK_MIN', 'M_ATK_MAX')
        for rate in (-1.5, -1.0, -0.5, 0.5):
            with self.subTest(rate=rate), patch.object(
                    buffs, 'modifier', side_effect=lambda fx, key:
                    rate if key in {k + '_RATE' for k in keys} else 0):
                out = buffs.adjust(dict.fromkeys(keys, 100), {1: object()})
                for key in keys:
                    self.assertEqual(out[key], 100 * max(0, 1 + rate))

    def test_invincibility_helper(self):
        self.assertFalse(_invincible({}))
        fx = {}
        buffs.apply(fx, self.tw, 2015, 100.0, 5)
        self.assertTrue(_invincible(fx))
        fx = {}
        buffs.apply(fx, self.tw, 11, 100.0, 5)
        self.assertTrue(_invincible(fx))
        fx = {}
        buffs.apply(fx, self.tw, 6, 100.0, 5)
        self.assertFalse(_invincible(fx))


class GeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        school = cls.tw.get('school_show', 1)
        cls.target = SimpleNamespace(
            entity=SimpleNamespace(kind='Avatar'),
            body=SimpleNamespace(school=1, body_type=school['bodytype'][0],
                                 position=(0.0, 0.0, 0.0)))
        cls.radius = battle_range.collision_radius(cls.tw, cls.target)

    def at(self, x=0.0, y=0.0, z=0.0):
        self.target.body.position = (x, y, z)
        return self.target

    def test_area_types_point_cylinder_rectangle_sphere(self):
        tw = self.tw
        tr = self.radius
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, {}, self.at(9, 9, 9)))
        self.assertTrue(battle_range.in_area(
            tw, (0, 0, 0), 0, {'area_type': 1}, self.at(9, 9, 9)))
        cylinder = {'area_type': 2, 'radius': 5.0, 'height': (4, -2)}
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, cylinder,
                                             self.at(0, 0, 5 + tr - 0.01)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, cylinder,
                                              self.at(0, 0, 5 + tr)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, cylinder,
                                              self.at(0, 4, 0)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, cylinder,
                                              self.at(0, -2, 0)))
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, cylinder,
                                             self.at(0, 1, 0)))
        # Cube: width x length straight ahead of +Z, rotated by yaw.
        cube = {'area_type': 3, 'width': 4.0, 'length': 10.0, 'height': (4, -2)}
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, cube, self.at(0, 0, 5)))
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, cube, self.at(0, 0, 10 + tr - .01)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, cube, self.at(0, 0, 10 + tr + .01)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, cube, self.at(2 + tr + .1, 0, 5)))
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), math.pi / 2, cube,
                                             self.at(5, 0, 0)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), math.pi / 2, cube,
                                              self.at(0, 0, 5)))
        fallback = {'area_type': 3, 'radius': 5.0, 'height': (4, -2)}
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, fallback,
                                             self.at(0, 0, 5 + tr - .01)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, fallback,
                                              self.at(0, 0, 5 + tr)))
        sphere = {'area_type': 5, 'radius': 5.0}
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, sphere,
                                             self.at(0, 0, 5 + tr)))
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, sphere,
                                             self.at(0, 5 + tr, 0)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, sphere,
                                              self.at(0, 5 + tr + .01, 0)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, sphere,
                                              self.at(0, 0, -(5 + tr + .01))))

    def test_area_type_four_fan_offset_angle_and_full_circle(self):
        tw = self.tw
        tr = self.radius
        fan = {'area_type': 4, 'radius': 10.0, 'height': (4, -2),
               'angle': 60, 'offset_angle': 0}
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, fan, self.at(0, 0, 5)))
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, fan,
                                             self.at(5 * math.sin(math.pi / 4), 0,
                                                     5 * math.cos(math.pi / 4))))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, fan, self.at(5, 0, 0)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, fan, self.at(0, 0, -5)))
        # Inside the target's own collision radius around the centre always hits.
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, fan,
                                             self.at(0, 0, tr / 2)))
        # Height and outer cylinder radius still gate the fan.
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, fan, self.at(0, 5, 2)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, fan,
                                              self.at(0, 0, 10 + tr + .01)))
        offset = dict(fan, offset_angle=math.pi / 2)
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, offset, self.at(-5, 0, 0)))
        self.assertFalse(battle_range.in_area(tw, (0, 0, 0), 0, offset, self.at(0, 0, 5)))
        wide = dict(fan, angle=180)
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, wide, self.at(0, 0, -5)))
        unset = {'area_type': 4, 'radius': 10.0, 'height': (4, -2)}
        self.assertTrue(battle_range.in_area(tw, (0, 0, 0), 0, unset, self.at(0, 0, -5)))


class CombatEngineTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)
        self.now = 100.0

    async def begin(self, player, no, target=b'', now=None, tid=1, waiting=0):
        if now is not None:
            self.now = now
        return await Combat.begin(player.combat, self.world, player, _cast_args(no, tid, target), self.now)

    async def test_all_schools_regular_fly_ultimate_qianjin_and_guan_shan(self):
        for school in range(1, 11):
            panel = {p['skill_slot']: (slot, p['default_skill'])
                     for slot, p in skill_panel.rows(self.tw, school)}
            cases = []
            for slot_name in ('attack', 'skill_1', 'fly_skill_1', 'qianjinzhui'):
                if slot_name in panel:
                    cases.append(panel[slot_name][1])
            if school == 10:
                cases.append(panel['attack_new'][1])
            for no in cases:
                with self.subTest(school=school, no=no):
                    p = self.world.add(_character(self.tw, school=school, level=40))[0]
                    p.state['attr']['MP'] = 10**6
                    p.state['attr']['SCHOOL_RES'] = 0
                    result = await self.begin(p, no)
                    self.assertIsNone(result, (school, no))
                    row = self.tw.get('skill', f'{no}_1')
                    expected = int((row.get('SCHOOL_RES_GET') or 0)
                                   + (row.get('skill_begin_nuqi') or 0))
                    self.assertEqual(p.state['attr']['SCHOOL_RES'],
                                     min(SCHOOL_RES_MAX, expected))
            # Every big skill is gated by SCHOOL_RES >= 100 and spends it.
            big_slot, big = panel['big_skill_1']
            p = self.world.add(_character(self.tw, school=school, level=40))[0]
            p.state['attr']['MP'] = 10**6
            p.state['attr']['SCHOOL_RES'] = 99
            before = deepcopy(p.state)
            self.assertEqual(await self.begin(p, big), 'insufficient_school_res')
            self.assertEqual(p.state, before)
            p = self.world.add(_character(self.tw, school=school, level=40))[0]
            p.state['attr']['MP'] = 10**6
            p.state['attr']['SCHOOL_RES'] = 100
            self.assertIsNone(await self.begin(p, big))
            self.assertEqual(p.state['attr']['SCHOOL_RES'], 0)

    async def test_school_res_gain_clamps_and_combo_child_own_gain(self):
        p = self.world.add(_character(self.tw, school=1, level=40))[0]
        p.state['attr']['MP'] = 10**6
        p.state['attr']['SCHOOL_RES'] = 98
        row = self.tw.get('skill', '130_1')
        gain = int((row.get('SCHOOL_RES_GET') or 0) + (row.get('skill_begin_nuqi') or 0))
        self.assertGreater(gain, 0)
        self.assertIsNone(await self.begin(p, 130))
        self.assertEqual(p.state['attr']['SCHOOL_RES'], min(100, 98 + gain))
        # 705 has both SCHOOL_RES_GET and skill_begin_nuqi; they add once per cast.
        p = self.world.add(_character(self.tw, school=7, level=40))[0]
        p.state['attr']['MP'] = 10**6
        p.state['attr']['SCHOOL_RES'] = 0
        row = self.tw.get('skill', '705_1')
        self.assertIsNone(await self.begin(p, 705))
        self.assertEqual(p.state['attr']['SCHOOL_RES'],
                         int((row.get('SCHOOL_RES_GET') or 0) + (row.get('skill_begin_nuqi') or 0)))
        # Combo child only grants its own SCHOOL_RES_GET.
        p = self.world.add(_character(self.tw, school=10, level=40))[0]
        p.state['attr']['MP'] = 10**6
        p.state['attr']['SCHOOL_RES'] = 0
        main = self.tw.get('skill', '1001030_1')
        child = self.tw.get('skill', f"{main['combo']}_1")
        self.assertEqual(await self.begin(p, 1001030), None)
        self.assertEqual(p.state['attr']['SCHOOL_RES'],
                         int((main.get('SCHOOL_RES_GET') or 0) + (main.get('skill_begin_nuqi') or 0)))
        gain_before = p.state['attr']['SCHOOL_RES']
        self.assertEqual(await self.begin(p, main['combo'], target=b'', now=self.now, tid=2), None)
        self.assertEqual(p.state['attr']['SCHOOL_RES'],
                         min(100, gain_before + int(child.get('SCHOOL_RES_GET') or 0)))

    async def test_multi_charge_705_and_1001018_windows_and_replacements(self):
        # 705 release_count=2: first cast keeps a charge outside main cd.
        p = self.world.add(_character(self.tw, school=7, level=40))[0]
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self.begin(p, 705, now=100.0))
        self.assertEqual(p.combat.charges.get(705), (1, 120.0))
        self.assertNotIn(705, p.combat.deadlines)
        self.assertIsNone(p.combat.start_cd([705], 100.1))
        self.assertNotIn(705, p.combat.deadlines)
        self.assertIsNone(await self.begin(p, 705, now=102.0, tid=2))
        self.assertNotIn(705, p.combat.charges)
        self.assertNotIn(705, p.combat.deadlines)
        self.assertIsNone(p.combat.start_cd([705], 102.5))
        self.assertEqual(p.combat.deadlines[705], 122.5)
        self.assertIsNone(p.combat.start_cd([705], 103.0))
        p.combat.stop(p, 103.5)
        self.assertEqual(p.combat.deadlines[705], 122.5)
        # Expired charge enters the full main cooldown instead of casting.
        p = self.world.add(_character(self.tw, school=7, level=40))[0]
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self.begin(p, 705, now=100.0))
        self.assertEqual(await self.begin(p, 705, now=121.0, tid=2), 'cooldown')
        self.assertNotIn(705, p.combat.charges)
        self.assertEqual(p.combat.deadlines[705], 141.0)

        # 1001018 release_count=3 and on-start replacement 1001047.
        p = self.world.add(_character(self.tw, school=10, level=40))[0]
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self.begin(p, 1001018, now=100.0))
        self.assertEqual(p.combat.charges[1001018], (2, 110.0))
        self.assertEqual(p.combat.replaced_skills[1001018][0], 1001047)
        self.assertGreaterEqual(p.combat.replaced_skills[1001018][1], 108.0)
        self.assertIsNone(await self.begin(p, 1001047, now=102.0, tid=2))
        self.assertEqual(p.combat.charges[1001018][0], 1)
        self.assertIsNone(await self.begin(p, 1001018, now=104.0, tid=3))
        self.assertNotIn(1001018, p.combat.charges)
        self.assertNotIn(1001018, p.combat.deadlines)
        p.combat.stop(p, 104.5)
        self.assertEqual(p.combat.deadlines[1001018], 112.5)
        self.assertIsNone(p.combat.start_cd([1001018], 105.0))
        self.assertEqual(p.combat.deadlines[1001018], 112.5)

    async def test_self_cast_with_locked_monster_and_group_heal_locked_ally(self):
        for no, school in ((226, 2), (3201, 3)):
            with self.subTest(no=no):
                p = self.world.add(_character(self.tw, school=school))[0]
                p.state['attr'].update(MP=10**6, SCHOOL_RES=100)
                target = (self.world.add_monster(_monster(self.tw), p) if no == 226
                          else self.world.add(_character(self.tw, guid=2))[0].actor)
                self.assertIsNone(await self.begin(p, no, target=target.entity.wire_id))

    async def test_on_end_combo_and_pre_cast_target_replacement(self):
        p = self.world.add(_character(self.tw, school=2, level=40))[0]
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self.begin(p, 211, now=100.0))
        self.assertIsNone(p.combat.end(p, [211, 0, 2], 100.1))
        self.assertEqual(p.combat.replaced_skills[211][0], 228)
        self.assertGreaterEqual(p.combat.replaced_skills[211][1], 108.1)
        self.assertIsNone(await self.begin(p, 228, now=100.2, tid=2))
        self.assertEqual(p.combat.cast.row['id'], 228)

        p = self.world.add(_character(self.tw, school=3, level=40))[0]
        p.state['attr']['MP'] = 10**6
        self.assertEqual(await self.begin(p, 310, now=100.0), 'cast_target_not_visible')
        self.assertNotIn(310, p.combat.replaced_skills)
        self.assertIsNone(await self.begin(p, 326, now=100.1, target=p.actor.entity.wire_id))
        self.assertEqual(p.combat.cast.row['id'], 326)

    async def test_ignore_gcd_and_same_cd_bookkeeping(self):
        # Attack slot skills do not start a common gcd; a non-attack does.
        p = self.world.add(_character(self.tw, school=1, level=40))[0]
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self.begin(p, 130, now=100.0))
        self.assertEqual(p.combat.common_id, 130)
        self.assertGreater(p.combat.common_end, 100.0)
        # A synthetic row marked ignore_gcd bypasses and does not refresh gcd.
        p2 = self.world.add(_character(self.tw, school=1, level=40, guid=2))[0]
        p2.state['attr']['MP'] = 10**6
        row = dict(self.tw.get('skill', '130_1'), ignore_gcd=1,
                   same_cd_skill=(115,))
        with patch.object(p2.combat, '_active_replacement', return_value=None):
            with patch('hjyy.services.combat._row', side_effect=lambda tw, school, no: row):
                self.assertIsNone(await self.begin(p2, 130, now=100.0))
        self.assertNotIn(130, p2.combat.deadlines)
        self.assertEqual(p2.combat.same_cd.get(130), (115,))

    async def test_decontrol_purges_control_and_allows_cast(self):
        p = self.world.add(_character(self.tw, school=1, level=40))[0]
        p.state['attr']['MP'] = 10**6
        buffs.apply(p.combat.effects, self.tw, 1000001, 100.0, 5, duration=10)
        buffs.apply(p.combat.effects, self.tw, 3036, 100.0, 5)
        self.assertEqual(await self.begin(p, 130), 'disabled_cast')
        self.assertIn(1000001, p.combat.effects)
        self.assertIsNone(await self.begin(p, 131))
        self.assertNotIn(1000001, p.combat.effects)
        self.assertFalse(buffs.has(p.combat.effects, 'control'))
        self.assertFalse(buffs.has(p.combat.effects, 'fb_skill'))
        self.assertFalse(buffs.has(p.combat.effects, 'fb_move'))
        self.assertIn(3036, p.combat.effects)

    async def test_target_type_three_dead_ally_allowed_and_buff_applied(self):
        p = self.world.add(_character(self.tw, school=3, level=40, guid=1))[0]
        ally = self.world.add(_character(self.tw, school=3, level=40, guid=2))[0]
        p.state['attr']['MP'] = 10**6
        ally.combat.dead = True
        dead_id = ally.actor.entity.wire_id
        self.assertTrue(valid_party(p, ally.actor, self.tw.get('skill', '310_1')))
        self.assertTrue(_visible_target(self.world, p, dead_id, self.tw.get('skill', '310_1')))
        # 31001 is a damaging point but avatar targets take the functional path.
        self.assertIsNone(await self.begin(p, 310, target=dead_id))
        async with p.lock, ally.lock:
            reason = await report(self.world, p, (p.combat.cast.tid + 1,
                                  [310, '310_1_31001', 0, 0, [[b'x', dead_id]], b''], {}),
                                  self.now)
        self.assertIsNone(reason)
        self.assertIn(11, ally.combat.effects)

    def test_valid_party_matrix(self):
        p = SimpleNamespace(actor=SimpleNamespace(entity=SimpleNamespace(kind='Avatar')))
        other = SimpleNamespace(entity=SimpleNamespace(kind='Avatar'))
        mob = SimpleNamespace(entity=SimpleNamespace(kind='Monster'))
        cases = (
            ('Monster', {'target_party': (0,), 'type': 1}, mob, True),
            ('Monster', {'target_party': (1,), 'type': 1}, mob, False),
            ('other', {'target_party': (1,), 'type': 1}, other, True),
            ('not_on_team', {'target_party': (3,), 'type': 1}, other, False),
            ('other', {'target_party': (0,), 'type': 1}, other, False),
            ('self4', {'target_party': (4,), 'type': 1}, p.actor, True),
            ('self1', {'target_party': (1,), 'type': 1}, p.actor, True),
            ('self0', {'target_party': (0,), 'type': 1}, p.actor, False),
            ('self-heal', {'target_party': (0,), 'type': 6}, p.actor, True),
            ('self-buff', {'target_party': (0,), 'type': 4}, p.actor, True),
        )
        for name, row, actor, expected in cases:
            with self.subTest(name=name, row=row):
                self.assertEqual(valid_party(p, actor, row), expected)
        self.assertFalse(valid_party(p, None, {'target_party': (0,)}))

    async def test_participants_lock_all_heal_targets(self):
        p = self.world.add(_character(self.tw, school=9, level=40, guid=1))[0]
        ally = self.world.add(_character(self.tw, school=9, level=40, guid=2))[0]
        mob = self.world.add_monster(_monster(self.tw, guid=100, pos=(0, 0, 1)), p, ally)
        p.combat.cast = Cast(self.tw.get('skill', '907_1'),
                             self.tw.get('skill_dmg', '907_1'), 907, 1, 1, b'', 0)
        data = [907, '907_1_90702', 0, 0,
                [[b'a', p.actor.entity.wire_id], [b'b', ally.actor.entity.wire_id],
                 [b'c', mob.entity.wire_id]], b'']
        owners = imp_combat._participants(self.world, p, 'combat_hit', (1, data, {}))
        self.assertEqual(owners, (p, ally))
        self.assertEqual(imp_combat._participants(self.world, p, 'other', (1, data, {})), (p,))
        p.combat.cast = None
        self.assertEqual(imp_combat._participants(self.world, p, 'combat_hit', (1, data, {})), (p,))


class HitTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)
        self.now = 100.0
        random.seed(11)

    async def _start(self, player, no, target=b'', tid=1, now=None):
        if now is not None:
            self.now = now
        return await Combat.begin(player.combat, self.world, player,
                                  _cast_args(no, tid, target), self.now)

    async def test_point_accepts_zero_damage_and_tuple_buffs(self):
        cast = Cast(self.tw.get('skill', '133_1'),
                    self.tw.get('skill_dmg', '133_1'), 133, 133, 1, b'', 0)
        self.assertIs(_point(self.tw, cast, '133_1_13303'),
                      self.tw.get('hit_points', '133_1_13303'))
        self.assertIs(_point(self.tw, cast, 13303),
                      self.tw.get('hit_points', '133_1_13303'))
        self.assertIsNone(_point(self.tw, cast, '133_1_13399'))
        point = {'buffs': (
            {'target': 4, 'no': (3019, 3036), 'level': 1, 'percent': 10000,
             'duration': (20.0, 8.0), 'target_num': 1},
            {'target': 4, 'no': None},
            {'target': 4, 'no': 99999999},
            {'target': 2, 'no': 1018, 'level': 1, 'percent': 10000},
        )}
        fx = {}
        _apply(self.tw, fx, point, 4, 0, 100.0, 5, True)
        self.assertIn(3019, fx)
        self.assertIn(3036, fx)
        self.assertEqual(fx[3019].duration, 20.0)
        self.assertEqual(fx[3036].duration, 8.0)
        self.assertNotIn(1018, fx)
        fx = {}
        _apply(self.tw, fx, point, 4, 1, 100.0, 5, True)
        self.assertEqual(fx, {})

    async def test_zero_damage_functional_hit_applies_side_buffs_without_hp_or_hate(self):
        # 13303: zero damage, side 2 buff 1019 on the monster.
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1))[0]
        mob = self.world.add_monster(_monster(self.tw, guid=100, pos=(0, 0, 0)), p)
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self._start(p, 133))
        hp = mob.body.attrs['HP']
        async with p.lock:
            reason = await report(self.world, p, (2,
                [133, '133_1_13303', 0, 0, [[b'', mob.entity.wire_id]], b''], {}),
                self.now)
        self.assertIsNone(reason)
        self.assertEqual(mob.body.attrs['HP'], hp)
        self.assertFalse(mob.body.hate)
        self.assertIn(1019, mob.body.effects)
        self.assertTrue(mob.published)

        # 22602: three side 1 buffs on the caster and no monster damage.
        p = self.world.add(_character(self.tw, school=2, level=40, guid=2))[0]
        mob = self.world.add_monster(_monster(self.tw, guid=101, no=10114,
                                              pos=(0, 0, 0)), p)
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self._start(p, 226, tid=1))
        hp = mob.body.attrs['HP']
        async with p.lock:
            reason = await report(self.world, p, (2,
                [226, '226_1_22602', 0, 0, [[b'', mob.entity.wire_id]], b''], {}),
                self.now)
        self.assertIsNone(reason)
        self.assertEqual(mob.body.attrs['HP'], hp)
        self.assertFalse(mob.body.hate)
        for no in (2022, 103, 2038):
            self.assertIn(no, p.combat.effects)

    async def test_functional_team_friend_buffs_do_not_apply_to_monsters(self):
        p = self.world.add(_character(self.tw, school=3))[0]
        mob = self.world.add_monster(_monster(self.tw), p)
        row = self.tw.get('skill', '326_1')
        cast = Cast(row, None, 310, 1, 1, b'', 110.0)
        point = _point(self.tw, cast, '326_1_32601')
        self.assertTrue(any(b.get('target') == 4 for b in point['buffs']))
        await _functional_hit(self.world, p, [mob], cast, point, 100.0)
        self.assertEqual(mob.body.effects, {})
        self.assertEqual(mob.published, [])

    async def test_functional_hit_on_ally_applies_tuple_target_four_buffs(self):
        p = self.world.add(_character(self.tw, school=3, level=40, guid=1))[0]
        ally = self.world.add(_character(self.tw, school=3, level=40, guid=2,
                                         pos=(1.0, 0.0, 0.0)))[0]
        second, outsider = self.world.add(*(_character(self.tw, school=3, level=40, guid=g,
                                                      pos=(float(g), 0., 0.)) for g in (3, 4)))
        team = object()
        self.world.teams = SimpleNamespace(by_member={a.actor.entity.wire_id: team
                                                      for a in (p, ally, second)})
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self._start(p, 326, target=p.actor.entity.wire_id, tid=2))
        # 3019 emits 32602 from server timers only. A caller may submit
        # the animation's 32601, but not claim an extra tick in either form.
        for key in (32602, b'326_1_32602'):
            self.assertIsNone(_point(self.tw, p.combat.cast, key))
        self.assertIsNotNone(_point(self.tw, p.combat.cast, 32601))
        async with p.lock, ally.lock, second.lock, outsider.lock:
            reason = await report(self.world, p, (3,
                [326, '326_1_32601', 0, 0,
                 [[b'', a.actor.entity.wire_id] for a in (p, outsider, ally, second)], b''], {}),
                self.now)
        self.assertIsNone(reason)
        self.assertIn(3019, p.combat.effects)
        self.assertNotIn(3036, p.combat.effects)
        for member in (ally, second):
            self.assertIn(3019, member.combat.effects)
            self.assertIn(3036, member.combat.effects)
        self.assertFalse(outsider.combat.effects)

    async def test_group_heal_multiple_allies_heal_immunity_and_beheal_bonus(self):
        p = self.world.add(_character(self.tw, school=9, level=40, guid=1,
                                      pos=(0, 0, 0)))[0]
        ally = self.world.add(_character(self.tw, school=9, level=40, guid=2,
                                         pos=(1, 0, 0)))[0]
        p.state['attr']['MP'] = 10**6
        p.state['attr']['HP'] = 1
        ally.state['attr']['HP'] = 1
        self.assertIsNone(await self._start(p, 907))
        cast_tid = p.combat.cast.tid
        async with p.lock, ally.lock:
            with patch('hjyy.services.battle_hits.calculate',
                       side_effect=lambda *a, **k: calculate(*a, random_float=lambda: .5, **k)):
                reason = await report(self.world, p, (cast_tid + 1,
                    [907, '907_1_90702', 0, 0,
                     [[b'a', p.actor.entity.wire_id], [b'b', ally.actor.entity.wire_id]], b''], {}),
                    self.now)
        self.assertIsNone(reason)
        self.assertGreater(p.state['attr']['HP'], 1)
        self.assertGreater(ally.state['attr']['HP'], 1)
        packed = [e for e in p.synced if e[0] == sync_event('BehitPacked')]
        self.assertEqual(len(packed), 1)
        self.assertEqual(len(packed[0][1][1]), 2)

        # Buff 6 (禁疗) zeroes only the marked ally's healing.
        p = self.world.add(_character(self.tw, school=9, level=40, guid=3,
                                      pos=(0, 0, 0)))[0]
        ally = self.world.add(_character(self.tw, school=9, level=40, guid=4,
                                         pos=(1, 0, 0)))[0]
        p.state['attr']['MP'] = 10**6
        p.state['attr']['HP'] = 1
        ally.state['attr']['HP'] = 1
        buffs.apply(ally.combat.effects, self.tw, 6, 100.0, 5)
        self.assertIsNone(await self._start(p, 907))
        cast_tid = p.combat.cast.tid
        async with p.lock, ally.lock:
            with patch('hjyy.services.battle_hits.calculate',
                       side_effect=lambda *a, **k: calculate(*a, random_float=lambda: .5, **k)):
                reason = await report(self.world, p, (cast_tid + 1,
                    [907, '907_1_90702', 0, 0,
                     [[b'a', p.actor.entity.wire_id], [b'b', ally.actor.entity.wire_id]], b''], {}),
                    self.now)
        self.assertIsNone(reason)
        self.assertGreater(p.state['attr']['HP'], 1)
        self.assertEqual(ally.state['attr']['HP'], 1)

        # BEHEAL_RATE_UP increases the healed amount deterministically.
        def heal_with(extra_buff):
            caster = self.world.add(_character(self.tw, school=9, level=40, guid=5,
                                               pos=(0, 0, 0)))[0]
            victim = self.world.add(_character(self.tw, school=9, level=40, guid=6,
                                               pos=(1, 0, 0)))[0]
            caster.state['attr']['MP'] = 10**6
            victim.state['attr']['HP'] = 1
            if extra_buff:
                buffs.apply(victim.combat.effects, self.tw, 3036, 100.0, 5)
            return caster, victim

        p1, a1 = heal_with(False)
        p2, a2 = heal_with(True)
        for p, a in ((p1, a1), (p2, a2)):
            await self._start(p, 907)
            async with p.lock, a.lock:
                with patch('hjyy.services.battle_hits.calculate',
                           side_effect=lambda *args, **kw: calculate(*args,
                                                                     random_float=lambda: .5, **kw)):
                    await report(self.world, p, (p.combat.cast.tid + 1,
                        [907, '907_1_90702', 0, 0,
                         [[b'a', p.actor.entity.wire_id], [b'b', a.actor.entity.wire_id]], b''], {}),
                        self.now)
        self.assertGreater(a2.state['attr']['HP'], a1.state['attr']['HP'])

    async def test_monster_strike_zero_damage_under_invincibility(self):
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1,
                                      pos=(1000.0, 0.0, 1000.0)))[0]
        point = MonsterPoint.load(self.tw, 5, 10006, True)
        x, y, z = point.location.position
        p.actor.body.position = (x, y, z)
        mob = _monster(self.tw, guid=200, no=point.number, scene=5,
                       pos=(x, y, z), innate=point.innate)
        mob.body.point = point
        mob.body.attrs = dict(point.attrs)
        p.state['attr']['HP'] = p.state['attr']['HP_MAX'] = 99999
        buffs.apply(p.combat.effects, self.tw, 2015, 100.0, 5)
        before = p.state['attr']['HP']
        await _monster_strike(self.world, p, mob, 100.0)
        self.assertEqual(p.state['attr']['HP'], before)
        self.assertFalse(p.combat.dead)
        self.assertTrue(mob.synced)

    async def test_self_shield_and_stealth_zero_damage_points(self):
        # 13101 applies the shield to the caster with no targets listed.
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1))[0]
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self._start(p, 131))
        async with p.lock:
            reason = await report(self.world, p, (2,
                [131, '131_1_13101', 0, 0, [], b''], {}), self.now)
        self.assertIsNone(reason)
        self.assertIn(1018, p.combat.effects)
        # 52001 applies stealth to the caster.
        p = self.world.add(_character(self.tw, school=5, level=40, guid=2))[0]
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self._start(p, 520))
        async with p.lock:
            reason = await report(self.world, p, (2,
                [520, '520_1_52001', 0, 0, [], b''], {}), self.now)
        self.assertIsNone(reason)
        self.assertIn(5002, p.combat.effects)

    async def test_no_growth_skill_still_begins_and_runs_functional_cue(self):
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1))[0]
        p.state['attr']['MP'] = 10**6
        self.assertIsNone(await self._start(p, 1101))
        self.assertIsNone(p.combat.cast.growth)
        async with p.lock:
            reason = await report(self.world, p, (2,
                [1101, '1101_1_110101', 0, 0, [], b''], {}), self.now)
        self.assertIsNone(reason)

    async def test_geometry_rejection_and_single_target_mismatch(self):
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1,
                                      pos=(0, 0, 0)))[0]
        far = self.world.add_monster(_monster(self.tw, guid=300, pos=(100, 0, 0)), p)
        p.state['attr']['MP'] = 10**6
        cast = Cast(self.tw.get('skill', '226_1'), self.tw.get('skill_dmg', '226_1'),
                    226, 226, 1, b'', 0)
        point = self.tw.get('hit_points', '226_1_22601')
        res = _targets(self.world, p, cast, point, [[b'', far.entity.wire_id]], b'')
        self.assertEqual(res, 'hit_outside_area')


class GuanShanDamageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.foe = monster_attrs(cls.tw, cls.tw.get('monsters', 10114))

    def hit(self, no, key, attacker):
        skill = self.tw.get('skill', f'{no}_1')
        growth = self.tw.get('skill_dmg', f'{no}_1')
        point = self.tw.get('hit_points', key)
        return calculate(self.tw, 'player', attacker, self.foe, skill, growth, point,
                         random_float=lambda: .5)

    def test_level30_guan_shan_damage_is_not_floor_four(self):
        points = ((1001001, '1001001_1_100100101'),
                  (1001030, '1001030_1_100103001'),
                  (1001032, '1001032_1_100103201'))
        for old_school in (0, 3):
            state = _character(self.tw, school=10, level=30,
                               old_school=old_school).state
            attacker = dict(state['attr'], level=30, m_school=10,
                            old_school=old_school)
            for no, key in points:
                with self.subTest(old_school=old_school, no=no):
                    hit = self.hit(no, key, attacker)
                    self.assertGreater(hit.amount, 4)
                    self.assertAlmostEqual(hit.amount, round(hit.amount))

    def test_old_school_selects_physical_or_magic_branch(self):
        # 10_30_1 has high physical attack; swapping old_school selects the
        # injected IS_P_SCHOOL / IS_M_SCHOOL flag branch in formula_player.
        physical_attrs = dict(self.tw.get('avatar_attrs', '10_30_1'),
                              level=30, m_school=10)
        physical = self.hit(1001001, '1001001_1_100100101',
                            dict(physical_attrs, old_school=0))
        magical = self.hit(1001001, '1001001_1_100100101',
                           dict(physical_attrs, old_school=3))
        self.assertGreater(physical.amount, magical.amount)
        self.assertGreater(magical.amount, 4)
        magic_attrs = dict(self.tw.get('avatar_attrs', '10_30_2'),
                           level=30, m_school=10)
        magic_physical = self.hit(1001001, '1001001_1_100100101',
                                  dict(magic_attrs, old_school=0))
        magic_native = self.hit(1001001, '1001001_1_100100101',
                                dict(magic_attrs, old_school=3))
        self.assertGreater(magic_native.amount, magic_physical.amount)
        self.assertGreater(magic_physical.amount, 4)

    def test_school_key_variant_fallback_and_player_attrs_old_school(self):
        self.assertEqual(growth.school_keys(self.tw, dict(school=10, level=30))[0],
                         '10_30_1')
        self.assertEqual(growth.school_keys(self.tw, dict(school=10, level=30,
                                                          old_school=3))[0],
                         '10_30_2')
        self.assertEqual(growth.school_keys(self.tw, dict(school=10, level=30,
                                                          old_school=10))[0],
                         '10_30_1')
        player = _character(self.tw, school=10, level=30, old_school=3)
        attrs = player_attrs(player.actor)
        self.assertEqual(attrs['old_school'], 3)
        self.assertEqual(attrs['level'], 30)
        self.assertEqual(attrs['m_school'], 10)
        self.assertIn('P_ATK_MIN', attrs)
        self.assertEqual(attrs['SCHOOL_RES'], 0)

class MissingAttackRangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_all_self_cast_panel_skills_accept_locked_targets(self):
        source = _character(self.tw).actor
        target = _monster(self.tw)
        checked = set()
        for school in range(1, 11):
            for _, panel in skill_panel.rows(self.tw, school):
                no = panel['default_skill']
                row = self.tw.get('skill', f'{no}_1')
                if (row.get('attack_distance_horizontal') is None
                        and row.get('attack_distance_vertical') is None):
                    with self.subTest(no=no):
                        self.assertTrue(battle_range.in_reach(self.tw, source, target, row))
                    checked.add(no)
        self.assertTrue({207, 226, 217, 131, 3201, 314, 421, 520,
                         1001011, 1001009} <= checked)

    def test_find_distance_fallback_still_checks_distance(self):
        source = _character(self.tw).actor
        target = _monster(self.tw)
        row = dict(self.tw.get('skill', '705_1'), attack_distance_horizontal=None,
                   attack_distance_vertical=None)
        self.assertTrue(battle_range.in_reach(self.tw, source, target, row))
        target.body.position = (row['find_distance_horizontal'] + 100, 0, 0)
        self.assertFalse(battle_range.in_reach(self.tw, source, target, row))


if __name__ == '__main__':
    unittest.main()
