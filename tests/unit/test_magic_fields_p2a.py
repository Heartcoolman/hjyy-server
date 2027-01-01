"""P2-A generic magic field engine tests."""
from contextlib import contextmanager
from copy import deepcopy
import asyncio
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities.base import Entity
from hjyy.services import battle_effects, battle_fields, growth, equipment
from hjyy.services.battle_math import Hit, monster_attrs
from hjyy.services.combat import Cast, Combat
from hjyy.services.tw_data import TwData
from hjyy.sync.schema import View


# 133 panel-related fields across the ten schools. Excluded are only the
# legacy small-numbered development rows, alternate 106/116 copies, duplicated
# 601xx/602xx/34801xx copies, and the old 200xx attach-buff helper fields that
# are not part of the panel table set.
_EXCLUDED = {
    1, 2, 3, 4, 5, 6, 7, 11, 12, 17, 18, 20, 24,
    10809, 10811, 11811, 13101,
    60169001, 60171001,
    3480141, 3480142,
    20001, 20002, 20003, 20004, 20005, 20006, 20008, 20009,
    20010, 20011, 20012, 20013, 20014, 20015, 20016, 20017,
    20021, 20022, 20023,
}


def _is_copy(number):
    text = str(number)
    return (text.startswith('106') or text.startswith('116')
            or text.startswith('60213') or text.startswith('60214'))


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
        self.reward_encounters = {}
        self.visits = SimpleNamespace(instances={})
        self.app = SimpleNamespace(db=SimpleNamespace(delivered=self._delivered))
        self.unlock = None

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
        for p in players:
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


def _character(tw, school=3, level=40, scene=5, pos=(0.0, 0.0, 0.0),
               yaw=0.0, guid=1, old_school=0):
    state = {'base': dict(school=school, level=level, exp=tw.level_start(level)),
             'attr': dict(HP=100, HP_MAX=100),
             'tasks_data': {}, 'tasks_finish_map': {}}
    if old_school:
        state['base']['old_school'] = old_school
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


def _monster(tw, guid=1000, no=10114, scene=5, pos=(0.0, 0.0, 0.0), yaw=0.0):
    template = tw.get('monsters', no)
    point = SimpleNamespace(scene=scene, serial=1, number=no, template=template,
                            innate=(), task_id=None)
    attrs = monster_attrs(tw, template)
    entity = Entity('Monster', (guid + 100).to_bytes(8, 'little'), guid)
    published = []
    body = SimpleNamespace(
        point=point, attrs=attrs, effects={}, position=tuple(pos), yaw=yaw,
        died=None, retired=False, resolving=False, expires=None, hate={}, target=b'',
        sequence=0, next_attack=0,
        provoke=lambda *a: None, publish=lambda actor: published.append(dict(body.effects)),
        advance=lambda *a: False,
    )
    mob = SimpleNamespace(guid=guid, entity=entity, body=body, template=no,
                          placement=1, properties=None, published=published,
                          synced=[], sync=lambda e, d, **kw: mob.synced.append((e, d)))
    return mob


def _boss(tw, **kwargs):
    mob = _monster(tw, **kwargs)
    mob.body.point.template = dict(mob.body.point.template, base_type='BOSS')
    return mob


def _cast(tw, skill, main=None, target=b'', now=1000.0, growth_level=1, yaw=0.0):
    if isinstance(skill, int):
        row = tw.rows['skill'][f'{skill}_1']
    else:
        row = skill
    skill_id = row['id']
    growth_row = tw.rows['skill_dmg'].get(f'{skill_id}_{growth_level}')
    if growth_row is None:
        growth_row = tw.rows['skill_dmg'][f'{skill_id}_1']
    return Cast(row, growth_row, main if main is not None else skill_id,
                1, 1, target, now + 1000.0, yaw=yaw)


def _field_request(number, target=b'', combo=1, level=1):
    return [b'', number, level, b'', b'', b'', b'', b'', target, b'',
            b'create_1', 0.0, [0.0, 0.0, 0.0], combo, []]


def _panel_fields(tw):
    rows = []
    for row in tw.rows['magic_fields'].values():
        school = row.get('school')
        if not (isinstance(school, int) and 1 <= school <= 10):
            continue
        if row['no'] in _EXCLUDED or _is_copy(row['no']):
            continue
        rows.append(row)
    return sorted(rows, key=lambda row: row['no'])


class MagicFieldsP2ATests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        growth.check_tables(cls.tw)

    def _school_player(self, school, pos=(0.0, 0.0, 0.0), yaw=0.0, guid=1):
        tw = self.tw
        world = _World(tw)
        player = _character(tw, school=school, level=40, pos=pos, yaw=yaw, guid=guid)
        mob = _monster(tw, guid=1000 + school, scene=5, pos=(0.0, 0.0, 0.0))
        world.add(player)
        world.add_monster(mob)
        return world, player, mob

    def test_133_panel_fields_register_without_unsupported_error(self):
        rows = _panel_fields(self.tw)
        self.assertEqual(len(rows), 133)
        replacements = {324002, 323005, 323006}
        placeholders = {324001: 324, 323004: 323}
        for row in rows:
            with self.subTest(number=row['no']):
                school = row['school']
                world, player, mob = self._school_player(school)
                now = 1000.0
                usn = row.get('use_skill_num')
                if row['no'] in placeholders:
                    combo = placeholders[row['no']]
                    cast = Cast({'id': combo, 'name': ''}, None, combo, 1, 1, b'',
                                now + 1000.0)
                    target = b''
                elif usn:
                    cast = _cast(self.tw, int(usn), now=now)
                    combo = cast.row['id']
                    target = b''
                else:
                    combo = 101
                    cast = Cast({'id': combo, 'name': ''}, None, combo, 1, 1, b'',
                                now + 1000.0)
                    target = b''
                if row.get('center') == 2 and row['no'] not in placeholders:
                    party = tuple(cast.row.get('target_party') or (0,))
                    if 0 in party:
                        target = mob.entity.wire_id
                    elif 3 in party and 1 not in party and 4 not in party:
                        ally = _character(self.tw, school=school, guid=2)
                        world.add(ally)
                        world.teams = SimpleNamespace(by_member=dict.fromkeys(
                            (player.actor.entity.wire_id, ally.actor.entity.wire_id), object()))
                        target = ally.actor.entity.wire_id
                    else:
                        target = player.actor.entity.wire_id
                    cast.target = target
                player.combat.cast = cast
                error = battle_fields.create(
                    world, player, _field_request(row['no'], target, combo), now)
                if row['no'] in replacements:
                    self.assertEqual(error, 'unavailable_magic_replacement')
                else:
                    self.assertNotEqual(error, 'unsupported_magic_field')
                    self.assertIsNone(error)

    def test_705_ally_center_uses_skill_party_and_reach(self):
        world, caster, mob = self._school_player(7)
        ally = _character(self.tw, school=7, guid=2, pos=(30.0, 0.0, 0.0))
        world.add(ally)
        target = ally.actor.entity.wire_id
        mob.body.position = (30.0, 0.0, 0.0)
        caster.combat.cast = _cast(self.tw, 705, target=mob.entity.wire_id)
        self.assertEqual(battle_fields.create(
            world, caster, _field_request(705001, mob.entity.wire_id, 705), 1000.0),
            'invalid_magic_target')
        mob.body.position = caster.actor.body.position
        caster.combat.cast = _cast(self.tw, 705, target=target)
        request = _field_request(705001, target, 705)
        self.assertEqual(battle_fields.create(world, caster, request, 1000.0),
                         'invalid_magic_target')
        ally.actor.body.position = (1.0, 0.0, 0.0)
        self.assertIsNone(battle_fields.create(world, caster, request, 1000.0))
        field, = caster.combat.fields
        self.assertEqual(field.center, (1.0, 1.0, 0.0))
        self.assertEqual(field.row['target_party'], (0,))
        self.assertEqual(battle_fields._field_mobs(world, caster, field), [mob])

    def test_center_uses_dead_ally_for_revive_cast(self):
        world, caster, _ = self._school_player(3)
        ally = _character(self.tw, guid=2, pos=(2.0, 0.0, 0.0))
        world.add(ally)
        ally.combat.dead = True
        cast = _cast(self.tw, 310, target=ally.actor.entity.wire_id)
        row = self.tw.get('magic_fields', '413001_1')
        center = battle_fields._initial_center(world, caster, row, cast, _field_request(413001))
        self.assertEqual(center, ally.actor.body.position)

    async def test_413001_grants_caster_buff_when_mob_leaves(self):
        world, caster, mob = self._school_player(4)
        target = mob.entity.wire_id
        caster.combat.cast = _cast(self.tw, 413, target=target)
        self.assertIsNone(battle_fields.create(
            world, caster, _field_request(413001, target, 413), 1000.0))
        mob.body.position = (30.0, 0.0, 0.0)
        await battle_fields.tick(world, caster, 1000.1)
        self.assertEqual(caster.combat.effects[4016].duration, 25.0)

    async def test_damage_field_dispatches_friendly_target_two_once(self):
        # Exercise the routing matrix with real caster and mixed-party buff entries.
        base = self.tw.get('magic_fields', '413001_1')
        mixed = self.tw.get('magic_fields', '10639_1')
        for dct in (1, 2, 3):
            for party in ((1,), mixed['target_party']):
                with self.subTest(dct=dct, party=party):
                    world, caster, mob = self._school_player(4)
                    ally = _character(self.tw, school=4, guid=2)
                    world.add(ally)
                    row = dict(base, damage_calc_type=dct, target_party=party,
                               buffs=base['buffs'] + mixed['buffs'])
                    field = battle_fields.Field(_cast(self.tw, 413), row,
                                                mob.body.position, 1000.0, ())
                    # A lethal hit clears effects, so keep the mob alive for the count.
                    with patch('hjyy.services.battle_hits.calculate',
                               return_value=Hit(1, False, False, False)), \
                            patch.object(battle_effects, 'apply', wraps=battle_effects.apply) as apply:
                        await battle_fields._fire(world, caster, field, 1000.0)
                    self.assertIn(4016, caster.combat.effects)
                    self.assertIn(9694, caster.combat.effects)
                    self.assertIn(9694, ally.combat.effects)
                    self.assertIsNone(mob.body.died)
                    self.assertEqual(9694 in mob.body.effects, 0 in party)
                    numbers = [call.args[2] for call in apply.call_args_list]
                    self.assertEqual(numbers.count(4016), 1)
                    self.assertEqual(numbers.count(9694), 2 + int(0 in party))

    async def test_ally_state_rechecked_under_lock_for_buff_and_heal(self):
        for changed in ('dead', 'scene'):
            for action in ('heal', 'buff'):
                with self.subTest(changed=changed, action=action):
                    world, caster, _ = self._school_player(3)
                    ally = _character(self.tw, guid=2)
                    world.add(ally)
                    ally.state['attr']['HP'] = 10

                    class ChangingLock(asyncio.Lock):
                        async def __aenter__(self):
                            await super().__aenter__()
                            if changed == 'dead':
                                ally.combat.dead = True
                            else:
                                ally.actor.body.spaceno += 1

                    ally.lock = ChangingLock()
                    if action == 'heal':
                        ally2 = _character(self.tw, guid=3)
                        world.add(ally2)
                        ally2.state['attr']['HP'] = 10
                        row = self.tw.get('magic_fields', '20007_1')
                        field = battle_fields.Field(_cast(self.tw, 3201), row,
                                                    caster.actor.body.position, 1000.0, ())
                        await battle_fields._fire(world, caster, field, 1000.0)
                        self.assertEqual(ally.state['attr']['HP'], 10)
                        self.assertGreater(ally2.state['attr']['HP'], 10)
                    else:
                        buff, = self.tw.get('magic_fields', '413001_1')['buffs']
                        await battle_fields._apply_ally_buff(world, caster, ally, buff, 0, 1000.0)
                        self.assertNotIn(4016, ally.combat.effects)
                    self.assertTrue(ally.combat.dead or ally.actor.body.spaceno != 5)

    def test_trigger_timers_for_all_js_types(self):
        build = battle_fields._build_timers
        self.assertEqual(build({'js_type': 0, 'lifetime': 2.5}), (0.0,))
        self.assertEqual(build({'js_type': 1, 'lifetime': 15.0, 'interval': 0.5}),
                         tuple(i * .5 for i in range(30)))
        self.assertEqual(build({'js_type': 1, 'lifetime': 5.0, 'interval': 0}),
                         (0.0,))
        self.assertEqual(build({'js_type': 2, 'lifetime': 10.0}), (0.2,))
        self.assertEqual(build({'js_type': 2, 'lifetime': 0.2}), (0.0,))
        self.assertEqual(build({'js_type': 3, 'lifetime': 4.0,
                                'interval_list': (0.156, 0.5)}), (0.156, 0.5))
        self.assertEqual(build({'js_type': 3, 'lifetime': 4.0,
                                'interval_list': (-1.0, 0.0, 0.5, 4.0, 5.0)}),
                         (0.0, 0.5))
        self.assertEqual(build({'js_type': 3, 'lifetime': 4.0, 'interval_list': ()}), ())
        self.assertEqual(build({'js_type': None, 'lifetime': 5.0}), ())
        self.assertEqual(build({'js_type': 0, 'lifetime': 0}), ())
        self.assertEqual(build({'js_type': 0, 'lifetime': None}), ())

    def test_rectangle_and_cylinder_geometry(self):
        tw = self.tw
        now = 1000.0
        # 605001 is a rectangle created through the generic cross-ID path.
        world_r, caster_r, mob_r = self._school_player(6, guid=6)
        caster_r.combat.cast = _cast(tw, 605, main=605, now=now)
        error = battle_fields.create(
            world_r, caster_r, _field_request(605001, b'', 605), now)
        self.assertIsNone(error)
        created_rect, = caster_r.combat.fields
        self.assertEqual(created_rect.timers, tuple(i * 1.0 for i in range(7)))
        mob_r.body.position = (0.0, 0.0, 5.0)
        self.assertTrue(battle_fields._inside(world_r, created_rect, mob_r))
        mob_r.body.position = (10.0, 0.0, 5.0)
        self.assertFalse(battle_fields._inside(world_r, created_rect, mob_r))

        world, player, mob = self._school_player(1)
        rect = tw.rows['magic_fields']['605001_1']
        field = battle_fields.Field(Cast({'id': 601}, None, 601, 1, 1, b'', 2000.0),
                                    rect, (0.0, 0.0, 0.0), 1000.0, (0.0,), yaw=0.0)
        mob.body.position = (0.0, 0.0, 5.0)
        self.assertTrue(battle_fields._inside(world, field, mob))
        mob.body.position = (10.0, 0.0, 5.0)
        self.assertFalse(battle_fields._inside(world, field, mob))
        mob.body.position = (0.0, 0.0, -5.0)
        self.assertFalse(battle_fields._inside(world, field, mob))
        mob.body.position = (0.0, 5.0, 5.0)
        self.assertFalse(battle_fields._inside(world, field, mob))
        mob.body.position = (0.0, 4.0, 5.0)
        self.assertTrue(battle_fields._inside(world, field, mob))
        # A +90 degree yaw points the rectangle along +X instead of +Z.
        field.yaw = math.pi / 2
        mob.body.position = (5.0, 0.0, 0.0)
        self.assertTrue(battle_fields._inside(world, field, mob))
        mob.body.position = (0.0, 0.0, 5.0)
        self.assertFalse(battle_fields._inside(world, field, mob))

        cyl = tw.rows['magic_fields']['323001_1']
        cylinder = battle_fields.Field(Cast({'id': 323}, None, 323, 1, 1, b'', 2000.0),
                                       cyl, (0.0, 0.0, 0.0), 1000.0, (0.0,), yaw=0.0)
        mob.body.position = (0.0, 0.0, 0.0)
        self.assertTrue(battle_fields._inside(world, cylinder, mob))
        mob.body.position = (30.0, 0.0, 0.0)
        self.assertFalse(battle_fields._inside(world, cylinder, mob))
        mob.body.position = (0.0, 5.0, 0.0)
        self.assertFalse(battle_fields._inside(world, cylinder, mob))

    async def test_cross_id_use_skill_num_heal_and_damage(self):
        tw = self.tw
        world, caster, mob = self._school_player(3)
        now = 1000.0
        # 325001 references skill 307 while the player casts 325.
        caster.state['attr']['HP'] = 10
        caster.combat.cast = _cast(tw, 325, main=325, now=now)
        error = battle_fields.create(world, caster, _field_request(325001, b'', 325), now)
        self.assertIsNone(error)
        field, = caster.combat.fields
        self.assertEqual(field.timers, tuple(i * .7 for i in range(math.ceil(6.0 / .7))))
        from hjyy.services import battle_hits
        original = battle_hits.calculate
        seen = []

        def spy(call_tw, kind, attacker, victim, skill, growth_row, point, **kw):
            seen.append((skill['id'], growth_row['id'], point['skill_id'], point['damage_pct']))
            return original(call_tw, kind, attacker, victim, skill, growth_row, point, **kw)

        async with caster.lock:
            with patch('hjyy.services.battle_hits.calculate', side_effect=spy):
                await battle_fields.tick(world, caster, now + .7)
        self.assertTrue(seen)
        self.assertEqual(seen[0][:3], (307, 307, 307))
        self.assertAlmostEqual(seen[0][3], 0.125)
        self.assertGreater(caster.state['attr']['HP'], 10)

        # 20007 references 3201; a heal pulse targets friendly players.
        world2, healer, _ = self._school_player(3, guid=2)
        healer.state['attr']['HP'] = 10
        healer.combat.cast = _cast(tw, 3201, main=3201, now=now)
        error = battle_fields.create(world2, healer, _field_request(20007, b'', 3201), now)
        self.assertIsNone(error)
        seen.clear()
        async with healer.lock:
            with patch('hjyy.services.battle_hits.calculate', side_effect=spy):
                await battle_fields.tick(world2, healer, now + .6)
        self.assertTrue(seen)
        self.assertEqual(seen[0][:3], (3201, 3201, 3201))
        self.assertGreater(healer.state['attr']['HP'], 10)

    async def test_self_skill_power_fields_deal_damage(self):
        tw = self.tw
        now = 1000.0
        # 900001: no use_skill_num, SKILL_POWER in the field row.
        world, caster, mob = self._school_player(1)
        caster.combat.cast = Cast({'id': 101, 'name': ''}, None, 101, 1, 1,
                                  mob.entity.wire_id, now + 1000.0)
        error = battle_fields.create(
            world, caster, _field_request(900001, mob.entity.wire_id, 101), now)
        self.assertIsNone(error)
        field, = caster.combat.fields
        self.assertEqual(field.timers, (.8,))
        before = mob.body.attrs['HP']
        from hjyy.services import battle_hits
        original = battle_hits.calculate
        seen = []

        def spy(call_tw, kind, attacker, victim, skill, growth_row, point, **kw):
            seen.append((skill['id'], growth_row['id'], point['skill_id'],
                         point['damage_pct'], point['field']['no']))
            return original(call_tw, kind, attacker, victim, skill, growth_row, point, **kw)

        async with caster.lock:
            with patch('hjyy.services.battle_hits.calculate', side_effect=spy):
                await battle_fields.tick(world, caster, now + .8)
        self.assertTrue(seen)
        self.assertEqual(seen[0], (900001, 900001, 900001, 1.0, 900001))
        self.assertLess(mob.body.attrs['HP'], before)

        # 900402: school 4, center 4, movement 6; follows the target and hits.
        world2, caster2, mob2 = self._school_player(4, guid=3)
        mob2.body.position = (2.0, 0.0, 3.0)
        caster2.combat.cast = Cast({'id': 401, 'name': ''}, None, 401, 1, 1,
                                   mob2.entity.wire_id, now + 1000.0)
        error = battle_fields.create(
            world2, caster2, _field_request(900402, mob2.entity.wire_id, 401), now)
        self.assertIsNone(error)
        field2, = caster2.combat.fields
        mob2.body.position = (4.0, 0.0, 2.0)
        before2 = mob2.body.attrs['HP']
        async with caster2.lock:
            await battle_fields.tick(world2, caster2, now + .2)
        self.assertEqual(field2.center, (4.0, 0.0, 2.0))
        self.assertLess(mob2.body.attrs['HP'], before2)

    async def test_pure_buff_fields_dispatch_by_target_code(self):
        tw = self.tw
        now = 1000.0
        # 217001: enemy buffs, skipping req-gated buffs.
        world, caster, mob = self._school_player(2)
        caster.combat.cast = Cast({'id': 201, 'name': ''}, None, 201, 1, 1, b'',
                                  now + 1000.0)
        error = battle_fields.create(world, caster, _field_request(217001, b'', 201), now)
        self.assertIsNone(error)
        async with caster.lock:
            await battle_fields.tick(world, caster, now + .7)
        self.assertIn(540200, mob.body.effects)
        self.assertIn(6, mob.body.effects)
        self.assertNotIn(2050, mob.body.effects)

        # 710001: friendly-targeted decontrol buff on self.
        world2, caster2, _ = self._school_player(7, guid=2)
        caster2.combat.cast = Cast({'id': 701, 'name': ''}, None, 701, 1, 1, b'',
                                   now + 1000.0)
        error = battle_fields.create(world2, caster2, _field_request(710001, b'', 701), now)
        self.assertIsNone(error)
        async with caster2.lock:
            await battle_fields.tick(world2, caster2, now + .1)
        self.assertIn(7110, caster2.combat.effects)

        # 1001009001: enemy target buff.
        world3, caster3, mob3 = self._school_player(10, guid=3)
        caster3.combat.cast = Cast({'id': 1001001, 'name': ''}, None, 1001001, 1, 1, b'',
                                   now + 1000.0)
        error = battle_fields.create(world3, caster3,
                                     _field_request(1001009001, b'', 1001001), now)
        self.assertIsNone(error)
        async with caster3.lock:
            await battle_fields.tick(world3, caster3, now + .2)
        self.assertIn(540010, mob3.body.effects)

        # 1001009002: target 8 to enemies, target 13/12 to friendly players.
        world4, caster4, mob4 = self._school_player(10, guid=4)
        ally = _character(tw, school=10, level=40, guid=5)
        world4.add(ally)
        caster4.combat.cast = Cast({'id': 1001001, 'name': ''}, None, 1001001, 1, 1, b'',
                                   now + 1000.0)
        error = battle_fields.create(world4, caster4,
                                     _field_request(1001009002, b'', 1001001), now)
        self.assertIsNone(error)
        async with caster4.lock:
            await battle_fields.tick(world4, caster4, now + .2)
            self.assertNotIn(540131, ally.combat.effects)
        await battle_fields.dispatch_pending(world4, caster4, now + .2)
        self.assertIn(540132, mob4.body.effects)
        self.assertIn(540131, caster4.combat.effects)
        self.assertIn(540131, ally.combat.effects)

    async def test_dynamic_follow_movement_owner_and_target(self):
        tw = self.tw
        now = 1000.0
        # movement 3: 325001 follows its caster.
        world, caster, _ = self._school_player(3)
        caster.combat.cast = _cast(tw, 325, main=325, now=now)
        error = battle_fields.create(world, caster, _field_request(325001, b'', 325), now)
        self.assertIsNone(error)
        field, = caster.combat.fields
        caster.actor.body.position = (7.0, 0.0, 9.0)
        await battle_fields.tick(world, caster, now + 0.1)
        self.assertEqual(field.center, (7.0, 0.0, 9.0))

        # movement 6: 706001 follows its locked target.
        world2, caster2, mob = self._school_player(7, guid=2)
        mob.body.position = (2.0, 0.0, 2.0)
        caster2.combat.cast = _cast(tw, 706, main=706, target=mob.entity.wire_id, now=now)
        error = battle_fields.create(world2, caster2,
                                     _field_request(706001, mob.entity.wire_id, 706), now)
        self.assertIsNone(error)
        field2, = caster2.combat.fields
        mob.body.position = (5.0, 0.0, 6.0)
        await battle_fields.tick(world2, caster2, now + 0.05)
        self.assertEqual(field2.center, (5.0, 0.0, 6.0))

    async def test_boss_hit_reduces_cooldown_generically(self):
        tw = self.tw
        now = 1000.0
        cases = (
            (6, 606, 606001, 0.0, 1.0, 'duration'),
            (7, 706, 706001, 0.2, 3.0, 'deadline'),
            (7, 708, 708001, 0.6, 1.5, 'duration'),
        )
        for index, (school, skill, number, delay, reduction, mode) in enumerate(cases):
            with self.subTest(number=number):
                world, caster, _ = self._school_player(school, guid=10 + index)
                mob = _boss(tw, guid=2000 + index, scene=5, pos=(0.0, 0.0, 0.0))
                world.add_monster(mob)
                caster.combat.cast = _cast(tw, skill, main=skill,
                                           target=mob.entity.wire_id, now=now)
                if mode == 'duration':
                    caster.combat.pending_cd = skill
                    caster.combat.duration = 10.0
                else:
                    caster.combat.deadlines[skill] = now + 10.0
                error = battle_fields.create(
                    world, caster, _field_request(number, mob.entity.wire_id, skill), now)
                self.assertIsNone(error)
                field, = caster.combat.fields
                async with caster.lock:
                    await battle_fields.tick(world, caster, now + delay)
                self.assertTrue(field.reduced)
                if mode == 'duration':
                    self.assertEqual(caster.combat.duration, 10.0 - reduction)
                else:
                    self.assertEqual(caster.combat.deadlines[skill], now + 10.0 - reduction)

    async def test_cross_school_and_old_324_contract_rejections(self):
        tw = self.tw
        now = 1000.0
        world, caster, mob = self._school_player(3)
        caster.combat.cast = _cast(tw, 323, main=323, target=mob.entity.wire_id, now=now)
        error = battle_fields.create(
            world, caster, _field_request(217001, mob.entity.wire_id, 323), now)
        self.assertEqual(error, 'unmatched_magic_field')
        # Casting 324 cannot create 320's damage field.
        caster.combat.cast = _cast(tw, 324, main=324, target=b'', now=now)
        error = battle_fields.create(
            world, caster, _field_request(320001, caster.actor.entity.wire_id, 324), now)
        self.assertEqual(error, 'unmatched_magic_field')

    async def test_20007_dual_player_heal_skips_locked_ally_without_deadlock(self):
        tw = self.tw
        now = 1000.0
        world = _World(tw)
        caster = _character(tw, school=3, level=40, guid=1)
        ally = _character(tw, school=3, level=40, guid=2)
        mob = _monster(tw, guid=1000)
        world.add(caster, ally)
        world.add_monster(mob)
        caster.state['attr']['HP'] = 10
        ally.state['attr']['HP'] = 10
        caster.combat.cast = _cast(tw, 3201, main=3201, now=now)
        error = battle_fields.create(world, caster, _field_request(20007, b'', 3201), now)
        self.assertIsNone(error)
        field, = caster.combat.fields
        await ally.lock.acquire()
        try:
            async with caster.lock:
                await battle_fields.tick(world, caster, now + .6)
        finally:
            ally.lock.release()
        self.assertGreater(caster.state['attr']['HP'], 10)
        self.assertEqual(ally.state['attr']['HP'], 10)
        async with caster.lock:
            await battle_fields.tick(world, caster, now + 1.2)
        await battle_fields.dispatch_pending(world, caster, now + 1.2)
        self.assertGreater(ally.state['attr']['HP'], 10)
        self.assertTrue(field.index >= 3)

    async def test_friendly_buff_is_skipped_while_target_lock_is_held(self):
        tw = self.tw
        now = 1000.0
        world = _World(tw)
        caster = _character(tw, school=10, level=40, guid=1)
        ally = _character(tw, school=10, level=40, guid=2)
        world.add(caster, ally)
        world.teams = SimpleNamespace(by_member=dict.fromkeys(
            (caster.actor.entity.wire_id, ally.actor.entity.wire_id), object()))
        caster.combat.cast = Cast({'id': 1001001, 'name': ''}, None, 1001001, 1, 1, b'',
                                  now + 1000.0)
        error = battle_fields.create(
            world, caster, _field_request(1001008001, b'', 1001001), now)
        self.assertIsNone(error)
        await ally.lock.acquire()
        try:
            async with caster.lock:
                await battle_fields.tick(world, caster, now + .2)
        finally:
            ally.lock.release()
        self.assertIn(540004, caster.combat.effects)
        self.assertNotIn(540004, ally.combat.effects)
        async with caster.lock:
            await battle_fields.tick(world, caster, now + .4)
        await battle_fields.dispatch_pending(world, caster, now + .4)
        self.assertIn(540004, ally.combat.effects)


if __name__ == '__main__':
    unittest.main()
