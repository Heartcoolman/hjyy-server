"""TW 63.1.1.79, server-only draft. No generated game rows or character saves."""
from collections import ChainMap
from types import SimpleNamespace
import unittest

from hjyy.services import battle_effects as buffs, battle_hits as hits, boss_ai, dungeon, dungeon_cues
from hjyy.services import dungeon_flow as flow, p11_battlefield as pvp, p11_guild_bandit_pve
from hjyy.services import piaomiaolu, piaomiaolu_instance
from hjyy.services.battle_math import Hit
from hjyy.services.tw_data import TwData


class Engines(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_all_scene_entries_and_missing_level_one(self):
        references, supported, scenes = set(), set(), 0
        for scene, info in self.tw.rows['scene_info'].items():
            numbers = info.get('entre_add_buff')
            if not numbers:
                continue
            references.update(numbers)
            scenes += 1
            allowed = {n for n in numbers if (row := self.tw.rows['buffs'].get(f'{n}_1'))
                       and row.get('show') == 2 and row.get('change_space_delete') == 1
                       and row.get('rm_cond') == 3}
            supported.update(allowed)
            with self.subTest(scene=scene):
                active = buffs.enter_scene({}, self.tw, scene, 0., dead=False)
                self.assertEqual(set(active), allowed)
                self.assertEqual(buffs.fields(active)['oc_buffs'], {})
                self.assertTrue(all(fx.entry and not buffs.transferable(fx.row) for fx in active.values()))
                dead = buffs.enter_scene({}, self.tw, scene, 0., dead=True)
                self.assertEqual(set(dead), {n for n in allowed if not active[n].row.get('die_delete', 1)})
                self.assertFalse(buffs.enter_scene(active, self.tw, 5, 1., dead=False))
        self.assertEqual((scenes, len(references), len(supported)), (67, 23, 13))

    def test_member_immunity_partial_break_and_healing_block(self):
        scene = self.tw.get('arena_battle', next(iter(self.tw.rows['arena_battle'])))['battle_space_no']
        world = SimpleNamespace(tw=self.tw)
        room = SimpleNamespace(scene=scene, touch=lambda: None)
        attrs = self.tw.get('avatar_attrs', '1_1_0')
        hp = int(attrs['HP_MAX'])
        member = pvp.Member(b'', b'', None, {}, 1, (), attrs, 0, 0, b'', hp)
        effects = {}
        for no in (520131, 11):
            buffs.apply(effects, self.tw, no, 0., scene, battle=True)
        pvp._set_effects(member, effects)
        pool = member.suit_shields[520131]
        hit = Hit(int(pool), False, False, False)
        self.assertTrue(pvp._member_impact(world, room, member, hit, 0.).immune)
        self.assertEqual(member.suit_shields[520131], pool)
        immune_end = effects[11].duration
        partial = Hit(hit.amount // 2, False, False, False)
        self.assertFalse(pvp._member_impact(world, room, member, partial, immune_end).changed)
        self.assertEqual(member.suit_shields[520131], pool - partial.amount)
        result = pvp._member_impact(world, room, member, hit, immune_end)
        self.assertEqual(member.hp, hp - partial.amount)
        self.assertEqual(result.hit.amount, result.changed)
        self.assertFalse(member.effects or member.suit_shields)
        buffs.apply(member.effects, self.tw, 6, immune_end, scene, battle=True)
        heal = Hit(hp, False, False, True)
        self.assertFalse(pvp._member_impact(world, room, member, heal, immune_end).changed)
        self.assertEqual(member.hp, hp - partial.amount)

    def test_member_delayed_life_and_monster_shield_are_local(self):
        scene = next(iter(self.tw.rows['arena_battle'].values()))['battle_space_no']
        world = SimpleNamespace(tw=self.tw)
        room = SimpleNamespace(scene=scene, touch=lambda: None)
        attrs = self.tw.get('avatar_attrs', '1_1_0')
        hp = int(attrs['HP_MAX'])
        member = pvp.Member(b'', b'', None, {}, 1, (), attrs, 0, 0, b'', hp)
        effects = {}
        point = self.tw.get('hit_points', '804_1_80401')
        hits._apply(self.tw, effects, point, 2, 0, 0., scene, True)
        pvp._set_effects(member, effects)
        fatal = Hit(hp, False, False, False)
        self.assertEqual(pvp._member_impact(world, room, member, fatal, 1.).hp, 1)
        delay = effects[80001].row['revive_delay']
        pvp._restore_member(world, room, member, 1. + delay)
        self.assertEqual(member.hp, hp)
        self.assertFalse(member.recorded_life)
        effects = {}
        buffs.apply(effects, self.tw, 30057, 0., scene, battle=True)
        pvp._set_effects(member, effects)
        self.assertEqual(pvp._member_impact(world, room, member, fatal, 1.).hp, 1)

        # Use the same staged, immutable effect values as a live incarnation.
        template = self.tw.get('spaces.s7103.monster', 1)['monster_no']
        point = dungeon.dungeon_point(self.tw, 7103, 1, template, 61)
        body = SimpleNamespace(point=point, attrs=point.attrs)
        original = {}
        buffs.apply(original, self.tw, 520131, 0., point.scene, battle=True)
        pool = body.attrs['HP_MAX'] * original[520131].row['hp_per_shield']
        staged = original.copy()
        partial = Hit(int(pool / 2), False, False, False)
        self.assertFalse(hits.monster_impact(self.tw, body, partial, staged, 1.).changed)
        self.assertIsNone(original[520131].shield_remaining)
        self.assertEqual(staged[520131].shield_remaining, pool - partial.amount)
        self.assertGreater(hits.monster_impact(self.tw, body, Hit(int(pool), False, False, False),
                                               staged, 1.).changed, 0)
        self.assertFalse(staged)

    def test_record_hp_is_bound_to_the_exact_overlay(self):
        effects, records, owner = {}, {}, object()
        scene = self.tw.get('arena_battle', next(iter(self.tw.rows['arena_battle'])))['battle_space_no']
        hp = int(self.tw.get('avatar_attrs', '1_1_0')['HP_MAX'])
        buffs.apply(effects, self.tw, 80001, 0., scene, battle=True)
        hits.record_life(records, {}, effects, hp, owner)
        self.assertFalse(hits.protect_lethal(self.tw, records, effects, 1., scene, object()))
        self.assertIsNone(hits.life_due(self.tw, records, effects, effects[80001].duration, scene))
        self.assertFalse(records)

    def test_three_adapters_use_one_clock_and_gate_engine(self):
        for adapter in (flow.DungeonFlow, piaomiaolu_instance.SoloEvents, p11_guild_bandit_pve.Jinling):
            self.assertTrue(issubclass(adapter, flow.EventEngine))
            self.assertIs(adapter.run_due, flow.EventEngine.run_due)

        class Trace(flow.EventEngine):
            def _station(self, world, inst, serial):
                inst.append(serial)

            def _after_event(self, world, inst, number, row, now):
                completed.append(number)

        points, completed = [], []
        script = Trace(7116, self.tw.rows['spaces.s7116.event'], self.tw.rows['spaces.s7116.monster'])
        script.schedule_start(None, 0.)
        script.run_due(None, points, 0.)
        self.assertEqual(tuple(points), script.events[2]['monster_id_released'])
        script.killed.update(points)
        script.run_due(None, points, 1.)
        self.assertEqual(tuple(points[-2:]), (4, 5))
        due = 1. + script.events[3]['next_event_delay'][0]
        script.run_due(None, points, due - .001)
        self.assertNotIn(4, completed)
        script.run_due(None, points, due)
        script.run_due(None, points, due)
        self.assertEqual(completed.count(4), 1)
        self.assertEqual(script.events[4]['No'], flow.OVER)
        walls = Trace(2085, self.tw.rows['spaces.s2085.event'], self.tw.rows['spaces.s2085.monster'])
        for event in (7, 8):
            walls._schedule(event, due)
            walls.run_due(None, points, due)
            self.assertEqual(13 in walls.active_walls, event == 7)
        row = self.tw.get('spaces.s11000.monster', 999)
        maximum = int(self.tw.get('avatar_attrs', '1_1_0')['HP_MAX'])
        (threshold, event), = script.health_edges(row, maximum)
        script = Trace(11000, self.tw.rows['spaces.s11000.event'], self.tw.rows['spaces.s11000.monster'])
        script.trigger_health(row, threshold + 1, maximum, 0.)
        self.assertFalse(script.scheduled)
        script.trigger_health(row, threshold, maximum, 0.)
        script.trigger_health(row, 0, maximum, 0., dead=True)
        self.assertEqual([n for _, _, n in script.scheduled], [event])

    def test_four_chapters_follow_task_entrance_npc(self):
        routes = piaomiaolu.load_rules(self.tw).routes
        self.assertEqual((len(routes.chains), len(routes.scenes)), (4, 25))
        for chapter, chain in routes.chains.items():
            row = self.tw.get('piaomiaolu_boss', chapter)
            self.assertEqual(tuple(n for n, _ in chain), (*row['stage_list'], row['boss_instance_no']))
            for number, scene in chain:
                npc = self.tw.get('tasks', number)['task_entrance_npc_no']
                self.assertEqual(scene, self.tw.get('npcs', npc)['instance_id'])
                self.assertEqual(routes.scenes[scene], number)

    def test_warnings_and_enhanced_pairs_stay_in_their_phase(self):
        # The archive's 侠士 cast sequence includes two differently aimed
        # 鸩毒 attacks. Leave the unannounced area pulses in the last band.
        plan = dungeon.boss_plan(22123, self.tw)
        self.assertEqual(plan['unlock'][1], (190204, 190210))
        self.assertEqual(plan['unlock'][2], (190208, 190209))
        plan = dungeon.boss_plan(22007, self.tw)
        self.assertEqual(plan['unlock'][0], (300703, 300704))
        self.assertEqual(plan['unlock'][1][:2], (300702, 300710))

    def test_boss_catalog_is_generation_scoped_and_validates_cues(self):
        catalog = boss_ai.boss_catalog(self.tw)
        self.assertIs(catalog, boss_ai.boss_catalog(self.tw))
        self.assertEqual((len(catalog.plans), len(catalog.skills), len(catalog.fields)), (35, 192, 33))
        self.assertEqual(len(catalog.chained), 4)
        self.assertEqual(len({n for fields in catalog.fields.values() for n in fields}), 48)
        for boss, plan in catalog.plans.items():
            prototype = self.tw.get('monsters', boss)['prototype_id']
            actions = {*plan['basic'], *plan['transition'].values(),
                       *(no for group in plan['unlock'] for no in group)}
            self.assertLessEqual(actions, set(self.tw.get('proto_monsters', prototype)['posi_skill']))
        for no in catalog.fields:
            linked = dungeon.boss_fields(no, self.tw)
            self.assertTrue(linked)
            self.assertTrue(all(self.tw.get('magic_fields', f'{f}_1')['use_skill_num'] == no for f in linked))
        self.assertFalse(dungeon.boss_fields(103701, self.tw))  # unrelated bone-pile damage
        # A different encounter reuses the skill number, but the field is
        # unreachable from this boss clip or any of its launcher children.
        field = self.tw.get('magic_fields', '10321_1')
        skill = self.tw.get('skill', f"{field['use_skill_num']}_1")
        point = dict(field=field, skill_id=skill['id'], sid=field['id'], damage_pct=field['use_skill_num_per'])
        self.assertFalse(dungeon.verified_boss_hit(self.tw, skill, point))
        self.assertIn(300305, catalog.plans[28014]['unlock'][1])
        clip = dungeon_cues.monster_clip(self.tw, 28014, 300305, stage=2)
        self.assertEqual(catalog.fields[300305], tuple(int(f) for _, kind, f in clip['events']
                                                       if kind == dungeon_cues.MAGIC))
        # Remove a real row in a separate in-memory table generation only.
        skills = dict(self.tw.rows['skill'])
        del skills['300305_1']
        limited = TwData(ChainMap({'skill': skills}, self.tw.rows))
        self.assertNotIn(300305, boss_ai.boss_catalog(limited).skills)
        self.assertIn(300305, catalog.skills)


class BossLoop(unittest.IsolatedAsyncioTestCase):
    async def test_unresolved_loop_shield_does_not_become_a_timed_pool(self):
        from unittest.mock import patch
        from tests.unit import test_dungeon_boss_p3a as fixture
        tw = TwData.load()
        with patch.object(fixture, 'TW', tw, create=True):
            arena = fixture._Arena(28071, scene=2127)
            await arena.cast(104709)
            await arena.cue()
            self.assertEqual(arena.body.boss_state.animation.events[0][1:],
                             (dungeon_cues.HIT, '10470903'))
            self.assertNotIn(30442, arena.body.effects)
            await arena.cue(1)
            self.assertTrue(arena.packets())
