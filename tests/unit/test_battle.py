"""TW combat table contracts, without sockets or persistent worlds."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from hjyy.services import battle_effects as buffs
from hjyy.services.battle_math import calculate, elements, monster_attrs
from hjyy.services.battle_range import collision_radius, in_reach
from hjyy.services.combat import Cast, Combat, mana_cost
from hjyy.services.battle_hits import _point
from hjyy.services.monsters import MonsterPoint
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.sync.schema import View


class BattleTables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.fighter = dict(cls.tw.get('avatar_attrs', '1_1_0'))
        cls.foe = monster_attrs(cls.tw, cls.tw.get('monsters', 10114))

    def resolve(self, no, cue, samples, level=1):
        skill = self.tw.get('skill', f'{no}_1')
        growth = self.tw.get('skill_dmg', f"{skill.get('main_skill', no)}_{level}")
        point = self.tw.get('hit_points', f'{no}_1_{cue}')
        return calculate(self.tw, 'player', self.fighter, self.foe, skill, growth, point,
                         random_float=iter(samples).__next__)

    def _cast(self):
        row = self.tw.get('skill', '101_1')
        player = SimpleNamespace(view=SimpleNamespace(epoch=1), actor=Mock())
        state = Combat(cast=Cast(row, self.tw.get('skill_dmg', '101_1'), 101, 7, 1, b'', 12),
                       last_tid=7, combo=row['combo'], pending_cd=101, duration=row['cd'])
        return state, player

    def test_ended_interrupt_and_late_cooldown_never_extend_deadline(self):
        state, player = self._cast()
        self.assertEqual(state.end(player, [101, 130, 7], 10), 'unmatched_skill_end')
        self.assertEqual(state.end(player, [101, True, 8], 10), 'unmatched_skill_end')
        self.assertEqual(state.start_cd([130], 10), 'unmatched_cooldown')
        self.assertFalse(state.deadlines)
        self.assertIsNone(state.end(player, [101, 130, 8], 10))
        self.assertIsNone(state.cast)
        self.assertIsNone(state.combo)
        self.assertIsNone(state.start_cd([101], 10.1))
        self.assertIsNone(state.end(player, [101, 130, 8], 10.2))
        self.assertEqual(state.deadlines, {101: 10.5})
        player.actor.sync.assert_called_once()
        player.view.epoch += 1
        self.assertEqual(state.end(player, [101, 130, 8], 10.3), 'unmatched_skill_end')

    def test_followup_window_cannot_survive_expiry_or_a_map_change(self):
        for change_map in (False, True):
            state, player = self._cast()
            self.assertIsNone(state.end(player, [101, 102, 8], 11))
            self.assertEqual((state.combo, state.combo_until), (102, 12))
            state._expire_cast(player, 11.1)
            self.assertFalse(state.deadlines)
            now = 11.2 if change_map else 12
            player.view.epoch += int(change_map)
            state._expire_cast(player, now)
            self.assertEqual(state.deadlines, {101: now + .5})
            self.assertIsNone(state.combo)
            player.actor.sync.assert_called_once()

    def test_server_timeout_then_end_notice_and_cooldown_in_either_order(self):
        for early in (True, False):
            state, player = self._cast()
            if early:
                self.assertIsNone(state.start_cd([101], 11))
            state._expire_cast(player, 12)
            self.assertIsNone(state.end(player, [101, 0, 8], 12.1))
            self.assertIsNone(state.start_cd([101], 12.2))
            self.assertEqual(state.deadlines, {101: 11.5 if early else 12.5})
            player.actor.sync.assert_called_once()

    def test_refined_weapon_and_elemental_skill_keep_independent_damage(self):
        # The first accepted weapon preview on Android was 毒攻 +1 (property 11).
        key = self.tw.get('attr_name_consts', 11)['prop_name_en']
        self.assertEqual(key, 'PRO_ATK_A')
        original = self.resolve(101, 10101, [.5] * 8)
        self.fighter = dict(self.fighter, **{key: 1})
        self.assertIsNone(elements(self.tw, self.fighter, self.tw.get('skill_dmg', '101_1')))
        self.assertEqual(self.resolve(101, 10101, [.5] * 8), original)
        self.assertEqual(self.fighter[key], 1)
        self.fighter = dict(self.tw.get('avatar_attrs', '1_68_0'))
        growth = self.tw.get('skill_dmg', '104_68')
        self.assertGreater(growth['SKILL_ADD_ATK_C'], 0)
        self.assertIsNone(elements(self.tw, self.fighter, growth))
        self.assertGreater(self.resolve(104, 10401, [.5] * 8, level=68).amount, 0)
        with self.assertRaises(TableError):
            elements(TwData({'school_c_pro_atk': {}}), self.fighter, growth)

    def test_real_health_damage_and_rolls(self):
        self.assertEqual(self.foe['HP_MAX'], 12)
        self.assertEqual(monster_attrs(self.tw, self.tw.get('monsters', 3061))['HP'], 3282000)
        # Both random judgements are resolved exactly once before calculating.
        normal = self.resolve(101, 10101, [.5] * 8)
        self.assertEqual((normal.amount, normal.critical, normal.blocked), (19, False, False))
        # Both judgements refer to the same random(0, 100, _RANDOM_PRE)
        # graph node. The second level's crit threshold exceeds the 5% block floor.
        self.fighter = dict(self.tw.get('avatar_attrs', '1_2_0'))
        normal = self.resolve(101, 10101, [.5] * 8)
        critical = self.resolve(101, 10101, [.06] + [.5] * 7)
        self.assertTrue(critical.critical)
        self.assertGreater(critical.amount, normal.amount)
        self.assertTrue(self.resolve(101, 10101, [0] * 8).blocked)
        self.assertGreater(self.resolve(130, 13002, [.5] * 8).amount,
                           self.resolve(130, 13001, [.5] * 8).amount)
        self.assertGreater(self.resolve(130, 13002, [.5] * 8, level=2).amount,
                           self.resolve(130, 13002, [.5] * 8).amount)

    def test_skill_mana_reduction_uses_client_ceiling_and_real_effect(self):
        effects = {}
        buffs.apply(effects, self.tw, 1040, 1, 5)
        self.assertEqual(mana_cost(self.tw.get('skill_dmg', '115_1'), {}, {}, effects), 100)
        self.assertEqual(mana_cost(self.tw.get('skill_dmg', '322_1'), {}, {}, effects), 67)

    def test_yunmeng_heal_uses_the_friendly_avatar_model_and_strict_boundary(self):
        skill = self.tw.get('skill', '324_1')
        caster = SimpleNamespace(body=SimpleNamespace(position=(0, 0, 0)))
        friend = SimpleNamespace(entity=SimpleNamespace(kind='Avatar'),
                                 body=SimpleNamespace(school=1, body_type=1))
        radius = collision_radius(self.tw, friend)
        self.assertEqual(radius, .3)
        distance = skill['attack_distance_horizontal']
        friend.body.position = (0, 0, distance + radius / 2)
        self.assertTrue(in_reach(self.tw, caster, friend, skill))
        friend.body.position = (0, 0, distance + radius)
        self.assertFalse(in_reach(self.tw, caster, friend, skill))
        self.assertTrue(in_reach(self.tw, caster, caster, skill))

    def test_ship_boost_is_capped_by_the_player_graph_and_does_not_reduce_boss_hp(self):
        ship = buffs.enter_scene({}, self.tw, 74, 1, dead=False)
        self.assertEqual(buffs.modifier(ship, 'RATE_UP_FINAL'), 100)
        self.assertEqual(buffs.fields(ship), buffs.fields({}))
        for no in (81022, 81023):
            template = self.tw.get('monsters', no)
            self.foe = monster_attrs(self.tw, template)
            self.assertEqual(self.foe['HP'], 600000)
            self.fighter = dict(self.tw.get('avatar_attrs', '1_1_0'))
            self.assertEqual(self.resolve(101, 10101, [.5] * 8).amount, 19)
            self.fighter = buffs.against(self.tw, self.fighter, ship, template)
            self.assertEqual(self.fighter['RATE_UP_FINAL'], 4)
            self.assertEqual(self.resolve(101, 10101, [.5] * 8).amount, 79)

    def test_scene_effects_follow_death_and_map_flags(self):
        ship = buffs.enter_scene({}, self.tw, 74, 1, dead=False)
        self.assertFalse(buffs.active(ship, 2, 74, battle=False, death=True))
        self.assertFalse(buffs.enter_scene({}, self.tw, 74, 2, dead=True))
        marker = buffs.enter_scene(ship, self.tw, 2104, 3, dead=False)
        self.assertEqual(set(marker), {30321})
        self.assertEqual(buffs.active(marker, 4, 2104, battle=False, death=True), marker)
        self.assertEqual(buffs.enter_scene({}, self.tw, 2104, 3, dead=True), marker)
        self.assertFalse(buffs.enter_scene(marker, self.tw, 5, 5, dead=False))
        self.assertEqual(buffs.adjust(self.fighter, marker, player_tw=self.tw)['RATE_UP_FINAL'], 0)

    def test_point_is_bound_to_the_actual_combo(self):
        cast = Cast(self.tw.get('skill', '102_1'), self.tw.get('skill_dmg', '101_1'),
                    101, 1, 1, b'', 0)
        p = _point(self.tw, cast, b'102_1_10201')
        self.assertIs(_point(self.tw, cast, 10201), p)
        self.assertEqual(p['damage_pct'], .5)
        for key in [10101, b'101_1_10101', b'102_2_10201', True, [], b'\xff']:
            self.assertIsNone(_point(self.tw, cast, key))

    def test_dream_replacement_keeps_its_own_wire_key_and_original_cue(self):
        pairs = self.tw.get('buffs', '3003_1')['skill_replace']
        for original, replacement in zip(pairs[::2], pairs[1::2]):
            row = self.tw.get('skill', f'{replacement}_1')
            self.assertEqual(row['skill_id'], original)
            cast = Cast(row, self.tw.get('skill_dmg', '301_1'), 301, 1, 1, b'', 0)
            cue = original * 100 + 1
            key = f'{replacement}_1_{cue}'.encode()
            expected = self.tw.get('hit_points', f'{original}_1_{cue}')
            self.assertIs(_point(self.tw, cast, key), expected)
            self.assertIs(_point(self.tw, cast, expected['sid'].encode()), expected)
            self.assertIs(_point(self.tw, cast, cue), expected)
            self.assertIsNone(_point(self.tw, cast, f'{replacement}_2_{cue}'.encode()))
            self.assertIsNone(_point(self.tw, cast, f'{replacement}_1_10101'.encode()))

    def test_first_page_direct_hits_and_field_only_skills(self):
        # The three 五岳为倾 stages share skill_dmg[133] but not their cues.
        for no, count in ((130, 3), (115, 6), (133, 3), (134, 5), (135, 1), (136, 6),
                          (320, 0), (321, 4), (322, 1), (323, 0)):
            with self.subTest(combo=no):
                skill = self.tw.get('skill', f'{no}_1')
                main = skill.get('main_skill', no)
                growth = self.tw.get('skill_dmg', f'{main}_1')
                cast = Cast(skill, growth, main, 1, 1, b'', 0)
                key = f"{skill['school']}_{skill['learn_level']}_0"
                attacker = self.tw.get('avatar_attrs', key)
                for index in range(1, count + 1):
                    cue = no * 100 + index
                    point = _point(self.tw, cast, cue)
                    self.assertIs(point, self.tw.get('hit_points', f'{no}_1_{cue}'))
                    if cue == 13303:
                        self.assertEqual(point['damage_pct'], 0)
                        continue
                    hit = calculate(self.tw, 'player', attacker, self.foe, skill, growth,
                                    point, random_float=lambda: .5)
                    self.assertGreater(hit.amount, 0)
                self.assertIsNone(_point(self.tw, cast, no * 100 + count + 1))

    def test_stun_immunity_lifetime_and_stacking(self):
        fx = {}
        apply = lambda number, **kw: buffs.apply(fx, self.tw, number, 1, 5, **kw)
        apply(1000001, duration=2, innate=[self.tw.get('buffs', '103_1')])
        self.assertFalse(fx)
        apply(1000001, duration=2)
        self.assertTrue(buffs.has(fx, 'fb_move'))
        self.assertTrue(buffs.has(fx, 'fb_skill'))
        self.assertEqual(buffs.fields(fx)['control'], 1)
        self.assertFalse(buffs.active(fx, 3, 5, battle=True))
        apply(11, duration=self.tw.get('dead_revive', 1)['i_invincible_time'])
        self.assertEqual(set(fx), {11})
        self.assertFalse(buffs.active(fx, 2, 5, battle=False, casting=True))
        fx.clear()
        apply(3003)
        apply(3004)
        self.assertEqual(set(fx), {3004})
        apply(3168196)
        self.assertNotIn(3168196, fx)
        for _ in range(12):
            apply(3168196, battle=True)
        self.assertEqual(buffs.modifier(fx, 'YM_MATK'), 10)
        self.assertEqual(buffs.fields(fx)['oc_buffs']['3168196']['charge_level'], 10)
        self.assertNotIn(3168196, buffs.active(fx, 2, 5, battle=False))
        self.assertNotIn(3168196, buffs.active(fx, 2, 5, battle=True, death=True))

    def test_authoritative_aggro_chase_return_and_no_dormant_hits(self):
        point = MonsterPoint.load(self.tw, 5, 10006, True)
        mob = point.create(SimpleNamespace(entity=lambda *a: SimpleNamespace(guid=1)))
        body = mob.body
        x, y, z = body.position
        hero = SimpleNamespace(entity=SimpleNamespace(wire_id=b'hero'), guid=2,
                               body=SimpleNamespace(position=(x, y, z + 10), spaceno=5))
        player = SimpleNamespace(actor=hero, pending=False, view=SimpleNamespace(members={1: mob}),
                                 combat=SimpleNamespace(dead=False, effects={}))
        world = SimpleNamespace(players={hero.guid: player})
        self.assertFalse(body.advance(world, player, mob, 0))
        skill = self.tw.get('skill', '101_1')
        body.provoke(hero, skill, 1, 0, world)
        body.attrs['HP'] -= 1
        self.assertFalse(body.advance(world, player, mob, 1))
        self.assertAlmostEqual(body.position[2] - z, point.template['run_move_speed'])
        buffs.apply(body.effects, self.tw, 1000001, 1, 5, duration=2)
        previous = body.position
        self.assertFalse(body.advance(world, player, mob, 2))
        self.assertEqual(previous, body.position)
        body.advance(world, player, mob, 3)
        self.assertTrue(body.advance(world, player, mob, 4))
        hero.body.position = (x, y, z + point.template['reservation_range'] + 1)
        self.assertFalse(body.advance(world, player, mob, 5))
        self.assertFalse(body.hate)
        self.assertFalse(body.target)
        body.advance(world, player, mob, 6)
        self.assertEqual((body.position, body.yaw), (point.location.position, point.location.yaw))
        self.assertEqual(body.attrs['HP'], point.attrs['HP_MAX'])
        self.assertEqual(mob.properties.snapshot(View.OBSERVER)['attr']['HP'], body.attrs['HP'])
