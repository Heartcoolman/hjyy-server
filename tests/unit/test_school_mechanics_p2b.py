"""P2-B: school shields, taunt, stealth, combat revive, buff ticks and formulas."""
from contextlib import contextmanager
from copy import deepcopy
import asyncio
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities.base import Entity
from hjyy.services import battle_effects as buffs, battle_fields, battle_hits, equipment, growth, skill_panel
from hjyy.services.battle_hits import (
    _functional_hit, _monster_strike, report, strike, tick_buff_hits,
)
from hjyy.services.battle_math import Hit, calculate, monster_attrs, player_attrs
from hjyy.services.combat import Cast, Combat
from hjyy.services.monsters import Monster, MonsterPoint
from hjyy.services.tables import TableError
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData


class _Props:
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


def _character(tw, school=1, level=40, scene=5, pos=(0.0, 0.0, 0.0),
               yaw=0.0, guid=1):
    state = {'base': dict(school=school, level=level, exp=tw.level_start(level)),
             'attr': dict(HP=100, HP_MAX=100)}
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
    return SimpleNamespace(
        guid=guid, state=state, actor=actor, session=session, revision=0,
        view=SimpleNamespace(members={}, private_monsters={}, epoch=1),
        lock=asyncio.Lock(), combat=Combat(), pending=False,
        synced=synced, logs=logs, replies=replies,
    )


def _monster(tw, guid=1000, no=10114, scene=5, pos=(0.0, 0.0, 0.0), yaw=0.0):
    template = tw.get('monsters', no)
    point = SimpleNamespace(scene=scene, serial=1, number=no, template=template,
                            innate=(), task_id=None)
    attrs = monster_attrs(tw, template)
    entity = Entity('Monster', (guid + 100).to_bytes(8, 'little'), guid)
    body = SimpleNamespace(
        point=point, attrs=attrs, effects={}, position=tuple(pos), yaw=yaw,
        died=None, resolving=False, expires=None, hate={}, target=b'',
        sequence=0, next_attack=0,
        provoke=lambda *a: None, publish=lambda actor: None,
        advance=lambda *a: False,
    )
    mob = SimpleNamespace(guid=guid, entity=entity, body=body, template=no,
                          placement=1, properties=None, synced=[],
                          sync=lambda e, d, **kw: mob.synced.append((e, d)))
    return mob


def _attack_mob(tw, guid=200, no=10114, scene=5, pos=(0.0, 0.0, 0.0),
                gp_damage=None):
    mob = _monster(tw, guid=guid, no=no, scene=scene, pos=pos)
    skill = dict(tw.get('skill', '100301_1'))
    if gp_damage is not None:
        skill['SKILL_GP_DAMAGE'] = gp_damage
    point = {'sid': f'fake_{guid}', 'hit_point': 900000 + guid,
             'skill_id': 100301, 'damage_pct': 0.5, 'buffs': None}
    mob.body.point.attack = (skill, point, 3.0, 4.0)
    return mob


class _MonsterActor:
    def __init__(self, body, guid):
        self.guid = guid
        self.body = body
        self.entity = Entity('Monster', (guid + 100).to_bytes(8, 'little'), guid)
        self.template = body.point.number
        self.placement = body.point.serial
        self.properties = _Props({})
        self.synced = []

    def sync(self, event, data, **kw):
        self.synced.append((event, data))


def _real_monster(tw, no=10114, xyz=(0.0, 0.0, 0.0), yaw=0.0, scene=5,
                  serial=1, guid=1000, hp=1_000_000):
    point = MonsterPoint.template_at(tw, scene, serial, no, xyz, yaw)
    body = Monster(point, xyz, yaw, point.attrs.copy())
    if hp:
        body.attrs['HP'] = body.attrs['HP_MAX'] = hp
    return _MonsterActor(body, guid)


class _Base(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)
        self.now = 100.0


class ShieldTests(_Base):
    async def test_init_shields_variants_and_prune(self):
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1))[0]
        hp_max = p.state['attr']['HP_MAX']
        effects = {}
        buffs.apply(effects, self.tw, 1018, 100.0, 5, battle=True)
        buffs.apply(effects, self.tw, 540022, 100.0, 5, battle=True)
        shields, gp_shields = {}, {}
        buffs.init_shields(effects, p.state['attr'], shields, gp_shields)
        self.assertAlmostEqual(shields[1018], hp_max * 0.2)
        self.assertAlmostEqual(shields[540022], hp_max * 0.2)
        shields[1018] = 30.0
        buffs.init_shields(effects, p.state['attr'], shields, gp_shields)
        self.assertEqual(shields[1018], 30.0)

        row = {'No': 999, 'hp_shield': 10, 'hp_per_shield': 0.2,
               'self_hp_per_shield': 0.1}
        synthetic = {999: buffs.Effect(row, 100.0, 5, 5.0, 1)}
        s2, g2 = {}, {}
        buffs.init_shields(synthetic, {'HP_MAX': 1000}, s2, g2)
        self.assertAlmostEqual(s2[999], 310)

        fx = {}
        buffs.apply(fx, self.tw, 7865, 100.0, 5, battle=True)
        buffs.apply(fx, self.tw, 7883, 100.0, 5, battle=True)
        s3, g3 = {}, {}
        buffs.init_shields(fx, p.state['attr'], s3, g3)
        self.assertEqual(g3[7865], 100)
        self.assertEqual(g3[7883], 50)
        fx.pop(7865)
        buffs.init_shields(fx, p.state['attr'], s3, g3)
        self.assertNotIn(7865, g3)
        self.assertIn(7883, g3)

    async def test_recast_replenishes_only_reapplied_shields(self):
        p, = self.world.add(_character(self.tw))
        fx = {}
        for no in (1018, 540022, 7865):
            buffs.apply(fx, self.tw, no, self.now, 5, battle=True)
        await p.combat.commit(self.world, p, effects=fx, battle=True)
        full = p.state['attr']['HP_MAX'] * 0.2
        p.combat.shields.update({1018: 30, 540022: 20})
        p.combat.gp_shields[7865] = 40
        refreshed = fx.copy()
        for no in (1018, 7865):
            buffs.apply(refreshed, self.tw, no, self.now + 1, 5, battle=True)
        await p.combat.commit(self.world, p, effects=refreshed)
        self.assertEqual(p.combat.shields, {1018: full, 540022: 20})
        self.assertEqual(p.combat.gp_shields, {7865: 100})
        again = refreshed.copy()
        buffs.apply(again, self.tw, 540022, self.now + 2, 5, battle=True)
        await p.combat.commit(self.world, p, effects=again)
        self.assertEqual(p.combat.shields[540022], full)

    async def test_death_prunes_shields_before_flight_cancellation(self):
        p, = self.world.add(_character(self.tw))
        fx = {}
        for no in (540022, 7865):
            buffs.apply(fx, self.tw, no, self.now, 5, battle=True)
        await p.combat.commit(self.world, p, effects=fx, battle=True)
        self.assertIn(7865, p.combat.gp_shields)

        def check_pools(player, stamp):
            self.assertTrue(player.combat.dead)
            self.assertFalse(player.combat.shields)
            self.assertFalse(player.combat.gp_shields)

        lethal = Hit(p.state['attr']['HP_MAX'] * 2, False, False, False)
        p.air = SimpleNamespace(jump_state=0, cancel=check_pools)
        with patch.object(battle_hits, 'calculate', return_value=lethal):
            await _monster_strike(self.world, p, _attack_mob(self.tw), self.now)
        self.assertTrue(p.combat.dead)
        self.assertFalse(p.combat.shields or p.combat.gp_shields)

    async def test_huashan_shield_absorbs_and_break_applies_2049(self):
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1))[0]
        fx = {}
        buffs.apply(fx, self.tw, 1018, 100.0, 5, battle=True)
        await p.combat.commit(self.world, p, effects=fx, battle=True)
        total = p.combat.shields[1018]
        self.assertAlmostEqual(total, p.state['attr']['HP_MAX'] * 0.2)
        initial_hp = p.state['attr']['HP']

        mob = _attack_mob(self.tw, guid=201)
        partial = int(total // 2)
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(partial, False, False, False)):
            await _monster_strike(self.world, p, mob, 100.0)
        self.assertEqual(p.state['attr']['HP'], initial_hp)
        self.assertIn(1018, p.combat.effects)
        self.assertNotIn(2049, p.combat.effects)
        self.assertAlmostEqual(p.combat.shields[1018], total - partial)

        overflow = 50
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(int(p.combat.shields[1018]) + overflow,
                                    False, False, False)):
            await _monster_strike(self.world, p, mob, 101.0)
        self.assertEqual(p.state['attr']['HP'], initial_hp - overflow)
        self.assertNotIn(1018, p.combat.effects)
        self.assertNotIn(1018, p.combat.shields)
        self.assertIn(2049, p.combat.effects)
        self.assertEqual(p.combat.effects[2049].duration, 1.0)

    async def test_lingyin_gp_shield_reduce_and_overflow(self):
        p = self.world.add(_character(self.tw, school=9, level=40, guid=1))[0]
        p.state['attr']['GP'] = 100
        fx = {}
        buffs.apply(fx, self.tw, 7865, 100.0, 5, battle=True)
        await p.combat.commit(self.world, p, effects=fx, battle=True)
        self.assertEqual(p.combat.gp_shields[7865], 100)
        mob = _attack_mob(self.tw, guid=211, gp_damage=60)
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(0, False, False, False)):
            await _monster_strike(self.world, p, mob, 100.0)
        self.assertEqual(p.state['attr']['GP'], 100)
        self.assertEqual(p.combat.gp_shields[7865], 40.0)

        # 7874 风护: REDUCE_GP_DAMAGE 40%; 60 * 0.6 = 36 absorbed by shield.
        p2 = self.world.add(_character(self.tw, school=9, level=40, guid=2))[0]
        p2.state['attr']['GP'] = 100
        fx2 = {}
        buffs.apply(fx2, self.tw, 7865, 100.0, 5, battle=True)
        buffs.apply(fx2, self.tw, 7874, 100.0, 5, battle=True)
        await p2.combat.commit(self.world, p2, effects=fx2, battle=True)
        mob2 = _attack_mob(self.tw, guid=212, gp_damage=60)
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(0, False, False, False)):
            await _monster_strike(self.world, p2, mob2, 100.0)
        self.assertEqual(p2.combat.gp_shields[7865], 64.0)
        self.assertEqual(p2.state['attr']['GP'], 100)

        # Overflow: 200 * 0.6 = 120; shield 100 absorbs, 20 hits GP.
        p3 = self.world.add(_character(self.tw, school=9, level=40, guid=3))[0]
        p3.state['attr']['GP'] = 100
        fx3 = {}
        buffs.apply(fx3, self.tw, 7865, 100.0, 5, battle=True)
        buffs.apply(fx3, self.tw, 7874, 100.0, 5, battle=True)
        await p3.combat.commit(self.world, p3, effects=fx3, battle=True)
        mob3 = _attack_mob(self.tw, guid=213, gp_damage=200)
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(0, False, False, False)):
            await _monster_strike(self.world, p3, mob3, 100.0)
        self.assertNotIn(7865, p3.combat.gp_shields)
        self.assertEqual(p3.state['attr']['GP'], 80)
        self.assertIn(7865, p3.combat.effects)
        # A depleted GP shield is not reinitialized while the buff remains.
        mob4 = _attack_mob(self.tw, guid=214, gp_damage=60)
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(0, False, False, False)):
            await _monster_strike(self.world, p3, mob4, 101.0)
        self.assertNotIn(7865, p3.combat.gp_shields)
        self.assertEqual(p3.state['attr']['GP'], 44)  # 80 - 60*0.6
        new_fx = p3.combat.effects.copy()
        buffs.apply(new_fx, self.tw, 7865, 102.0, 5, battle=True)
        await p3.combat.commit(self.world, p3, effects=new_fx)
        self.assertEqual(p3.combat.gp_shields[7865], 100)


class TauntStealthTests(_Base):
    async def test_taunt_forces_target_and_expiry_returns_highest_hate(self):
        p1 = self.world.add(_character(self.tw, school=2, level=40, guid=1))[0]
        p2 = self.world.add(_character(self.tw, school=1, level=40, guid=2))[0]
        mob = _real_monster(self.tw, no=10114, xyz=(0.0, 0.0, 0.0), guid=1000)
        self.world.add_monster(mob)
        mob.body.hate = {p2.guid: mob.body.attrs["HP"], p1.guid: 1}
        before = mob.body.attrs["HP"]
        mob.body.target = p2.actor.entity.wire_id
        skill = self.tw.get('skill', '207_1')
        growth_row = self.tw.get('skill_dmg', '207_1')
        point = self.tw.get('hit_points', '207_1_20701')
        cast = Cast(skill, growth_row, 207, 1, 1, b'', 200.0)
        await strike(self.world, p1, [mob], cast, point, 100.0)
        self.assertIn(4, mob.body.effects)
        self.assertEqual(mob.body.taunt_by, p1.guid)
        self.assertAlmostEqual(mob.body.taunt_until, 105.0)
        self.assertEqual(mob.body.target, p1.actor.entity.wire_id)
        damage = before - mob.body.attrs['HP']
        self.assertEqual(mob.body.hate[p1.guid], 1 + damage * skill['skill_hate_para'])
        mob.body.provoke(p2.actor, self.tw.get('skill', '101_1'), damage, 101.0, self.world)
        self.assertEqual(mob.body.target, p1.actor.entity.wire_id)
        mob.body.advance(self.world, p1, mob, 101.0)
        self.assertEqual(mob.body.target, p1.actor.entity.wire_id)
        self.assertEqual(mob.body.taunt_by, p1.guid)

        mob.body.advance(self.world, p1, mob, 106.0)
        self.assertIsNone(mob.body.taunt_by)
        self.assertEqual(mob.body.taunt_until, 0.0)
        self.assertEqual(mob.body.target, p2.actor.entity.wire_id)

    async def test_taunt_applied_via_functional_hit(self):
        p = self.world.add(_character(self.tw, school=2, level=40, guid=1))[0]
        mob = _real_monster(self.tw, guid=300, no=10114, scene=5, xyz=(1.0, 0.0, 0.0))
        self.world.add_monster(mob)
        mob.body.effects = {}
        mob.body.hate = {}
        mob.body.target = b''
        point = dict(self.tw.get('hit_points', '207_1_20701'), damage_pct=0.0)
        cast = Cast(self.tw.get('skill', '207_1'), None, 207, 1, 1, b'', 200.0)
        await _functional_hit(self.world, p, [mob], cast, point, 100.0)
        self.assertEqual(mob.body.taunt_by, p.guid)
        self.assertEqual(mob.body.target, p.actor.entity.wire_id)
        self.assertEqual(mob.body.hate, {})
        self.assertIn(4, mob.body.effects)
        mob.body.advance(self.world, p, mob, 101.0)
        self.assertEqual(mob.body.hate, {})
        mob.body.advance(self.world, p, mob, 105.0)
        self.assertFalse(mob.body.target)

    async def test_stealth_drops_aggro_and_cast_breaks_it(self):
        p1 = self.world.add(_character(self.tw, school=5, level=40, guid=1))[0]
        p2 = self.world.add(_character(self.tw, school=1, level=40, guid=2))[0]
        mob = _real_monster(self.tw, no=10114, xyz=(0.0, 0.0, 0.0), guid=1001)
        self.world.add_monster(mob)
        fx = {}
        buffs.apply(fx, self.tw, 5002, 100.0, 5, duration=5.0, battle=True)
        p1.combat.effects = fx
        mob.body.position = (5.0, 0.0, 0.0)
        mob.body.last_step = 101.0
        mob.body.hate = {p1.guid: 100}
        mob.body.target = p1.actor.entity.wire_id
        mob.body.advance(self.world, p1, mob, 101.0)
        self.assertEqual(mob.body.target, b'')
        self.assertTrue(mob.body.returning)
        self.assertNotIn(p1.guid, mob.body.hate)

        # Multiplayer: the next eligible tank becomes the target.
        p1.combat.effects = {}
        fx = {}
        buffs.apply(fx, self.tw, 5002, 100.0, 5, duration=5.0, battle=True)
        p1.combat.effects = fx
        mob.body.position = (0.0, 0.0, 0.0)
        mob.body.returning = False
        mob.body.hate = {p1.guid: 100, p2.guid: 10}
        mob.body.target = p1.actor.entity.wire_id
        mob.body.advance(self.world, p1, mob, 101.0)
        self.assertEqual(mob.body.target, p2.actor.entity.wire_id)
        self.assertNotIn(p1.guid, mob.body.hate)
        self.assertIn(p2.guid, mob.body.hate)

        # Casting removes rm_cond 7/8 stealth; the rogue is eligible again.
        p1.state['attr']['MP'] = 10 ** 6
        panel = {row['skill_slot']: (slot, row['default_skill'])
                 for slot, row in skill_panel.rows(self.tw, 5)}
        no = panel['attack'][1] if 'attack' in panel else next(iter(panel.values()))[1]
        reason = await Combat.begin(p1.combat, self.world, p1,
                                    [0, 0, 0, 0, b'', 0, 0, 0, no, 1, 0, 0, []], 102.0)
        self.assertIsNone(reason)
        self.assertNotIn(5002, p1.combat.effects)
        mob.body.hate[p1.guid] = 120
        mob.body.target = p2.actor.entity.wire_id
        mob.body.advance(self.world, p1, mob, 103.0)
        self.assertEqual(mob.body.target, p1.actor.entity.wire_id)


class AggroTests(_Base):
    def setUp(self):
        super().setUp()
        self.healer, self.tank = self.world.add(
            _character(self.tw, school=3, guid=1), _character(self.tw, school=2, guid=2))
        self.mob = self.world.add_monster(_real_monster(self.tw))
        self.body = self.mob.body
        self.body.hate = {self.tank.guid: 1}
        self.body.target = self.tank.actor.entity.wire_id

    def cast(self, no):
        skill = self.tw.get('skill', f'{no}_1')
        main = skill.get('main_skill', no)
        return Cast(skill, self.tw.get('skill_dmg', f'{main}_1'), main, 1, 1,
                    self.tank.actor.entity.wire_id, 200.0)

    def test_tie_stealth_and_immediate_reselection(self):
        skill = self.tw.get('skill', '101_1')
        self.body.provoke(self.healer.actor, skill, 1, 100, self.world)
        self.assertEqual(self.body.hate[1], self.body.hate[2])
        self.assertEqual(self.body.target, self.tank.actor.entity.wire_id)
        self.body.provoke(self.healer.actor, skill, 1, 101, self.world)
        self.assertEqual(self.body.target, self.healer.actor.entity.wire_id)
        buffs.apply(self.healer.combat.effects, self.tw, 5002, 102, 5, duration=5, battle=True)
        self.body.provoke(self.healer.actor, skill, 1, 103, self.world)
        self.assertNotIn(1, self.body.hate)
        self.assertEqual(self.body.target, self.tank.actor.entity.wire_id)

    async def test_maximum_order_masks_taunt_until_removed(self):
        point = self.tw.get('hit_points', '207_1_20701')
        await _functional_hit(self.world, self.healer, [self.mob], self.cast(207), point, 100)
        self.assertEqual(self.body.target, self.healer.actor.entity.wire_id)
        buffs.apply(self.body.effects, self.tw, 31725, 101, 5, battle=True)
        self.body.advance(self.world, self.tank, self.mob, 101)
        self.assertEqual(self.body.target, self.tank.actor.entity.wire_id)
        self.body.effects.pop(31725)
        self.body.advance(self.world, self.tank, self.mob, 102)
        self.assertEqual(self.body.target, self.healer.actor.entity.wire_id)
        self.body.effects.pop(4)
        self.body.advance(self.world, self.tank, self.mob, 103)
        self.assertEqual(self.body.target, self.tank.actor.entity.wire_id)
        self.assertEqual(self.body.hate, {2: 1})

    async def test_direct_heal_actual_delta_no_pull_or_overheal(self):
        other = self.world.add_monster(_real_monster(self.tw, guid=1001))
        point = self.tw.get('hit_points', '324_1_32401')
        tank = self.tank
        attr = tank.state['attr']
        attr['HP'] = attr['HP_MAX'] - 4
        async with tank.lock:
            for _ in range(2):
                await battle_hits._heal(self.world, self.healer, tank, self.cast(324), point, 100)
        self.assertEqual(tank.state['attr']['HP'], attr['HP_MAX'])
        self.assertEqual(self.body.hate, {1: 3, 2: 1})
        self.assertFalse(other.body.hate)
        self.assertEqual(self.body.target, self.healer.actor.entity.wire_id)
        self.healer.view.members.pop(self.mob.guid)
        tank.state['attr']['HP'] -= 4
        async with tank.lock:
            await battle_hits._heal(self.world, self.healer, tank, self.cast(324), point, 101)
        self.assertEqual(self.body.hate[1], 3)

    async def test_periodic_heal_retains_caster_and_respects_immunity(self):
        tank = self.tank
        team = object()
        self.world.teams = SimpleNamespace(by_member={p.actor.entity.wire_id: team
                                                      for p in (self.healer, tank)})
        tank.state['attr']['HP'] = 1
        point = self.tw.get('hit_points', '326_1_32601')
        async with tank.lock:
            await _functional_hit(self.world, self.healer, [tank.actor], self.cast(326), point, 100)
        await tick_buff_hits(self.world, tank, 100)
        restored = tank.state['attr']['HP'] - 1
        self.assertGreater(restored, 0)
        self.assertEqual(self.body.hate, {1: restored * .75, 2: 1})
        buffs.apply(tank.combat.effects, self.tw, 6, 101, 5, battle=True)
        await tick_buff_hits(self.world, tank, 102)
        self.assertEqual(self.body.hate, {1: restored * .75, 2: 1})
        tank.combat.effects.pop(6)
        del self.world.players[self.healer.guid]
        await tick_buff_hits(self.world, tank, 104)
        self.assertEqual(self.body.hate[2], 1)

    async def test_field_uses_original_skill_hate(self):
        from hjyy.services import battle_fields
        for no, field_no, rate in ((325, 325001, .1), (327, 327001, .75)):
            with self.subTest(no=no):
                tank = self.tank
                tank.state['attr']['HP'] = 1
                self.body.hate = {2: 1}
                self.body.target = tank.actor.entity.wire_id
                row = self.tw.get('magic_fields', f'{field_no}_1')
                field = battle_fields.Field(self.cast(no), row, tank.actor.body.position, 100, ())
                sub, _ = battle_fields._resolve_cast(self.tw, self.healer, field.cast, row, field)
                self.assertEqual(sub.row['type'], row['damage_calc_type'])
                await battle_fields._fire(self.world, self.healer, field, 100)
                restored = tank.state['attr']['HP'] - 1
                self.assertGreater(restored, 0)
                self.assertAlmostEqual(self.body.hate[1], restored * rate)

    def test_loaded_active_passive_and_weather_points(self):
        for scene, serial, reservation, active in ((4902, 1, False, True), (31, 1, True, True),
                                                    (5, 10006, True, False), (5, 10032, True, False)):
            with self.subTest(scene=scene, serial=serial):
                point = MonsterPoint.load(self.tw, scene, serial, reservation)
                x, y, z = point.location.position
                body = Monster(point, (x, y, z), point.location.yaw, point.attrs.copy())
                mob = self.world.add_monster(_MonsterActor(body, 1002))
                p = self.tank
                p.actor.body.spaceno = scene
                p.actor.body.position = (x, y, z + point.template['sight_range'] + 1)
                body.notice(p, mob, 100)
                self.assertFalse(body.hate)
                p.actor.body.position = (x, y, z)
                body.notice(p, mob, 101)
                body.advance(self.world, p, mob, 101)
                self.assertEqual(body.hate, {p.guid: 0} if active else {})
                self.assertEqual(body.target, p.actor.entity.wire_id if active else b'')


class _Dungeon:
    def __init__(self, world):
        self.world = world
        self.boss_in_combat = True

    def instance_for_player(self, player):
        return self

    def candidates_for(self, player):
        return {guid: p.actor for guid, p in self.world.players.items()
                if p.actor.body.spaceno == player.actor.body.spaceno}


class ReviveTests(_Base):
    def test_revive_duration_falls_back_for_invalid_or_missing_buff(self):
        self.assertEqual(battle_hits._revive_duration({}), 3.0)
        for duration in (None, False, True, 0, -1, '5', math.inf, math.nan):
            with self.subTest(duration=duration):
                point = {'buffs': ({'no': 11, 'duration': duration},)}
                self.assertEqual(battle_hits._revive_duration(point), 3.0)


    async def test_310_revives_dead_ally_in_boss_combat_without_item(self):
        p = self.world.add(_character(self.tw, school=3, level=40, guid=1))[0]
        ally = self.world.add(_character(self.tw, school=3, level=40, guid=2))[0]
        self.world.dungeons = _Dungeon(self.world)
        p.state['attr']['MP'] = 10 ** 6
        ally.combat.dead = True
        ally.state['attr']['HP'] = 0
        ally.state['attr']['MP'] = 0
        ally.state['base']['dead_client_info'] = {'is_monster': 1, 'killer': 10114}
        dead_id = ally.actor.entity.wire_id
        self.assertIsNone(await Combat.begin(
            p.combat, self.world, p,
            [0, 0, 0, 0, dead_id, 0, 0, 0, 310, 1, 0, 0, []], 100.0))
        async with p.lock, ally.lock:
            reason = await report(self.world, p, (p.combat.cast.tid + 1,
                [310, '310_1_31001', 0, 0, [[b'x', dead_id]], b''], {}), 100.0)
        self.assertIsNone(reason)
        self.assertFalse(ally.combat.dead)
        self.assertIn(11, ally.combat.effects)
        self.assertEqual(ally.combat.effects[11].duration, 5.0)
        self.assertEqual(ally.state['attr']['HP'],
                         max(1, ally.state['attr']['HP_MAX'] * 50 // 100))
        self.assertEqual(ally.state['attr']['MP'],
                         ally.state['attr']['MP_MAX'] * 50 // 100)
        self.assertEqual(ally.state['base']['dead_client_info'], {})
        self.assertTrue(any(event == sync_event('Revive')
                            for event, _ in ally.synced))
        self.assertFalse(any(method == 'revive_error' for method, _ in p.replies))

    async def test_80001_lethal_save_restores_recorded_hp_after_delay(self):
        p = self.world.add(_character(self.tw, school=8, level=40, guid=1))[0]
        fx = {}
        buffs.apply(fx, self.tw, 80001, 100.0, 5, battle=True)
        recorded = p.state['attr']['HP']
        await p.combat.commit(self.world, p, effects=fx, battle=True)
        hp_max = p.state['attr']['HP_MAX']
        mob = _attack_mob(self.tw, guid=221)
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(hp_max + 500, False, False, False)):
            await _monster_strike(self.world, p, mob, 100.0)
        self.assertFalse(p.combat.dead)
        self.assertEqual(p.state['attr']['HP'], 1)
        self.assertNotIn(80001, p.combat.effects)
        self.assertIn(11, p.combat.effects)
        self.assertEqual(p.combat.effects[11].duration, 1.5)
        self.assertIn(80004, p.combat.effects)
        self.assertFalse(any(event == sync_event('Die')
                             for event, _ in p.synced))
        # The 1.5s invincibility blocks the next server hit without calculating.
        hp_after = p.state['attr']['HP']
        with patch('hjyy.services.battle_hits.calculate',
                   side_effect=AssertionError('must not calculate')):
            await _monster_strike(self.world, p, mob, 101.0)
        self.assertEqual(p.state['attr']['HP'], hp_after)
        self.assertFalse(p.combat.dead)
        await p.combat.restore_life(self.world, p, 101.5)
        self.assertEqual(p.state['attr']['HP'], recorded)
        self.assertIn(80016, p.combat.effects)
        p.air = SimpleNamespace(cancel=lambda *a: False, jump_state=None)
        with patch('hjyy.services.battle_hits.calculate',
                   return_value=Hit(hp_max, False, False, False)):
            await _monster_strike(self.world, p, mob, 105.5)
        self.assertTrue(p.combat.dead)


class BuffHitTests(_Base):
    async def test_3019_periodic_heal_and_buff6_immunity(self):
        p = self.world.add(_character(self.tw, school=3, level=40, guid=1))[0]
        p.state['attr']['HP'] = 100
        fx = {}
        buffs.apply(fx, self.tw, 3019, 100.0, 5, duration=20.0, battle=True)
        await p.combat.commit(self.world, p, effects=fx, battle=True)
        await tick_buff_hits(self.world, p, 100.0)
        self.assertEqual(p.combat.buff_hit_progress[(3019, 100.0)], 1)
        first = p.state['attr']['HP']
        self.assertGreater(first, 100)
        await tick_buff_hits(self.world, p, 101.0)
        self.assertEqual(p.state['attr']['HP'], first)
        await tick_buff_hits(self.world, p, 102.0)
        second = p.state['attr']['HP']
        self.assertGreater(second, first)
        self.assertEqual(p.combat.buff_hit_progress[(3019, 100.0)], 2)
        await tick_buff_hits(self.world, p, 120.0)
        self.assertNotIn((3019, 100.0), p.combat.buff_hit_progress)

        # Buff 6 禁疗 blocks the periodic heal but still advances progress.
        p2 = self.world.add(_character(self.tw, school=3, level=40, guid=2))[0]
        p2.state['attr']['HP'] = 100
        fx2 = {}
        buffs.apply(fx2, self.tw, 6, 100.0, 5, battle=True)
        buffs.apply(fx2, self.tw, 3019, 100.0, 5, duration=20.0, battle=True)
        await p2.combat.commit(self.world, p2, effects=fx2, battle=True)
        await tick_buff_hits(self.world, p2, 100.0)
        self.assertEqual(p2.state['attr']['HP'], 100)
        self.assertEqual(p2.combat.buff_hit_progress[(3019, 100.0)], 1)

    async def test_540200_and_540213_trigger_derived_attacks(self):
        for skill, field, no in ((217, 217001, 540200), (314, 314002, 540213)):
            with self.subTest(skill=skill):
                world = _World(self.tw)
                school = self.tw.get('skill', f'{skill}_1')['school']
                player, = world.add(_character(self.tw, school=school))
                player.state['attr']['SCHOOL_RES'] = 100
                mob = world.add_monster(_real_monster(self.tw, no=81022, hp=None))
                data = [0, [], b'', 0, b'', b'', 0, 0, skill, 1, [], b'', []]
                self.assertIsNone(await player.combat.begin(world, player, data, 100.))
                cue = [b'', field, 1, b'', b'', b'', b'', b'', b'', b'', b'create_1', 0., [], skill, b'']
                self.assertIsNone(battle_fields.create(world, player, cue, 100.))
                before = mob.body.attrs['HP_MAX']
                self.assertEqual(mob.body.attrs['HP'], before)
                await battle_fields.tick(world, player, 100.)
                self.assertEqual(mob.body.effects[no].source_guid, player.actor.guid)
                self.assertNotIn(no, player.combat.effects)
                hp_after = mob.body.attrs['HP']
                self.assertLess(hp_after, before)
                await tick_buff_hits(world, player, 100.1)
                self.assertEqual(mob.body.attrs['HP'], hp_after)
                await battle_fields.tick(world, player, 100.7)
                self.assertLess(mob.body.attrs['HP'], hp_after)

    async def test_tick_isolates_table_error_and_prunes_progress(self):
        p, = self.world.add(_character(self.tw, school=3))
        fx = {}
        buffs.apply(fx, self.tw, 3019, 100., 5, duration=20., battle=True)
        await p.combat.commit(self.world, p, effects=fx, battle=True)
        with patch('hjyy.services.battle_hits._buff_hit',
                   side_effect=TableError('hit_points', 32602, reason='missing_formula_field')):
            await tick_buff_hits(self.world, p, 100.)
        self.assertEqual(p.combat.buff_hit_progress[(3019, 100.)], 1)
        p.combat.effects.clear()
        await tick_buff_hits(self.world, p, 101.)
        self.assertEqual(p.combat.buff_hit_progress, {})


class FormulaTests(_Base):
    async def test_beheal_rate_up_changes_heal(self):
        p = _character(self.tw, school=3, level=40, guid=1)
        base_attrs = buffs.adjust(player_attrs(p.actor), {}, player_tw=self.tw)
        skill = self.tw.get('skill', '326_1')
        growth_row = self.tw.get('skill_dmg', '310_1')
        point = self.tw.get('hit_points', '326_1_32602')

        def heal(effects):
            victim = buffs.adjust(player_attrs(p.actor), effects, player_tw=self.tw)
            return calculate(self.tw, 'player', base_attrs, victim, skill,
                             growth_row, point, random_float=lambda: .5).amount

        base = heal({})
        self.assertGreater(base, 0)
        amounts = {}
        for no in (3036, 7115, 7145):
            fx = {}
            buffs.apply(fx, self.tw, no, 100.0, 5, battle=True)
            actual = heal(fx)
            expected = int(base * max(0.0, 1.0 + buffs.modifier(fx, 'BEHEAL_RATE_UP')))
            self.assertEqual(actual, expected, no)
            amounts[no] = actual
        self.assertGreater(amounts[3036], base)
        self.assertLess(amounts[7115], base)
        self.assertLess(amounts[7145], amounts[7115])

    async def test_boss_damage_increase_and_reduction_rates(self):
        p = _character(self.tw, school=2, level=40, guid=1)
        base_attrs = buffs.adjust(player_attrs(p.actor), {}, player_tw=self.tw)
        skill = self.tw.get('skill', '217_1')
        growth_row = self.tw.get('skill_dmg', '217_1')
        point = self.tw.get('hit_points', '217_1_21702')

        def hit(attacker, victim):
            return calculate(self.tw, 'player', attacker, victim, skill,
                             growth_row, point, boss=True,
                             random_float=lambda: .5).amount

        base = hit(base_attrs, base_attrs)
        self.assertGreater(base, 0)
        fx = {}
        buffs.apply(fx, self.tw, 2054, 100.0, 5, battle=True)
        attacker = buffs.adjust(player_attrs(p.actor), fx, player_tw=self.tw)
        inc = hit(attacker, base_attrs)
        self.assertGreater(inc, base)
        self.assertAlmostEqual(inc / base, 1.15, delta=.03)
        fx2 = {}
        buffs.apply(fx2, self.tw, 2028, 100.0, 5, battle=True)
        victim = buffs.adjust(player_attrs(p.actor), fx2, player_tw=self.tw)
        dec = hit(base_attrs, victim)
        self.assertLess(dec, base)
        self.assertAlmostEqual(dec / base, 0.5, delta=.05)
        both = hit(attacker, victim)
        self.assertAlmostEqual(both / base, 1.15 * 0.5, delta=.05)

    async def test_rate_re_final_no_gp_reduces_monster_damage(self):
        p = _character(self.tw, school=9, level=40, guid=1)
        attacker = buffs.adjust(monster_attrs(self.tw, self.tw.get('monsters', 19357)), {})
        skill = self.tw.get('skill', '304101_1')
        point = self.tw.get('hit_points', '304101_1_30410101')

        def hit(victim):
            return calculate(self.tw, 'monster', attacker, victim, skill, skill,
                             point, random_float=lambda: .5).amount

        base = buffs.adjust(player_attrs(p.actor), {}, player_tw=self.tw)
        with_gp = dict(base, GP=100)
        no_gp = dict(base, GP=0)
        self.assertEqual(hit(with_gp), hit(no_gp))
        fx = {}
        buffs.apply(fx, self.tw, 7865, 100.0, 5, battle=True)
        adjusted = buffs.adjust(player_attrs(p.actor), fx, player_tw=self.tw)
        shielded_gp = dict(adjusted, GP=100)
        shielded_no_gp = dict(adjusted, GP=0)
        self.assertEqual(hit(shielded_gp), hit(with_gp))
        reduced = hit(shielded_no_gp)
        self.assertLess(reduced, hit(no_gp))
        self.assertAlmostEqual(reduced / hit(no_gp), 0.7, delta=.02)

    async def test_monster_strike_passes_boss_flag_and_victim_rate(self):
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1))[0]
        fx = {}
        buffs.apply(fx, self.tw, 2028, 100.0, 5, battle=True)
        await p.combat.commit(self.world, p, effects=fx, battle=True)
        mob = _attack_mob(self.tw, guid=231)
        mob.body.point.template = {'base_type': 'BOSS'}
        captured = {}

        def fake(tw, kind, attacker, victim, skill, growth_row, point, **kw):
            captured.update(kind=kind, boss=kw.get('boss'), victim=victim)
            return Hit(0, False, False, False)

        with patch('hjyy.services.battle_hits.calculate', side_effect=fake):
            await _monster_strike(self.world, p, mob, 100.0)
        self.assertEqual(captured['kind'], 'monster')
        self.assertTrue(captured['boss'])
        self.assertEqual(captured['victim'].get('boss_dmg_re_rate'), 0.5)

    async def test_skill_gp_damage_deducts_monster_gp(self):
        p = self.world.add(_character(self.tw, school=1, level=40, guid=1))[0]
        mob = _monster(self.tw, guid=800, no=10114, scene=5, pos=(2.0, 0.0, 0.0))
        mob.body.attrs['HP_MAX'] = mob.body.attrs['HP'] = 1_000_000
        mob.body.attrs['GP'] = 100
        self.world.add_monster(mob)
        skill = self.tw.get('skill', '119_1')
        growth_row = self.tw.get('skill_dmg', '119_1')
        point = self.tw.get('hit_points', '119_1_11901')
        cast = Cast(skill, growth_row, 119, 1, 1, b'', 200.0)
        await strike(self.world, p, [mob], cast, point, 100.0)
        self.assertEqual(mob.body.attrs['GP'], 31.0)

        mob2 = _monster(self.tw, guid=801, no=10114, scene=5, pos=(2.0, 0.0, 0.0))
        mob2.body.attrs['HP_MAX'] = mob2.body.attrs['HP'] = 1_000_000
        mob2.body.attrs['GP'] = 20
        self.world.add_monster(mob2)
        await strike(self.world, p, [mob2], cast, point, 100.0)
        self.assertEqual(mob2.body.attrs['GP'], 0.0)

        # SKILL_GP_DAMAGE on cast.row is also honored when growth has none.
        mob3 = _monster(self.tw, guid=802, no=10114, scene=5, pos=(2.0, 0.0, 0.0))
        mob3.body.attrs['HP_MAX'] = mob3.body.attrs['HP'] = 1_000_000
        mob3.body.attrs['GP'] = 100
        self.world.add_monster(mob3)
        growth_no_gp = dict(growth_row)
        growth_no_gp.pop('SKILL_GP_DAMAGE', None)
        row_with_gp = dict(skill, SKILL_GP_DAMAGE=25.0)
        cast2 = Cast(row_with_gp, growth_no_gp, 119, 2, 1, b'', 200.0)
        await strike(self.world, p, [mob3], cast2, point, 100.0)
        self.assertEqual(mob3.body.attrs['GP'], 75.0)


if __name__ == '__main__':
    unittest.main()
