"""TW pressure-mark, linked-monster and control lifecycle checks."""
from itertools import count
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.base import Entity
from hjyy.services import battle_hits, boss_ai, dungeon_cues, dungeon_flow, dungeon_mechanics, qinggong
from hjyy.services.tw_data import TwData
from tests.unit import test_dungeon_boss_p3a as fixture


class LinkedControls(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.enterClassContext(patch.object(fixture, 'TW', cls.tw, create=True))

    def arena(self, *offsets, boss=22125, scene=2126):
        arena = fixture._Arena(boss, *offsets, scene=scene)
        arena.inst.flow = dungeon_flow.DungeonFlow.for_instance(arena.world, arena.inst)
        ids = count(9100)
        arena.world.app.entity = lambda kind, raw: Entity(kind, raw, next(ids))
        for player in arena.players:
            qinggong.initialize(player.state, self.tw, arena.now)
            player.state['skills'] = player.combat.skills(self.tw, player.state['base'])
        arena.body.boss_state = boss_ai.BossState()
        return arena

    def mark(self, arena, *targets):
        skill = self.tw.get('skill', '190407_1')
        clip = dungeon_cues.monster_clip(self.tw, arena.mob.template, skill['id'])
        (offset, kind, field), = clip['events']
        self.assertEqual((kind, field), (5, '10164'))
        entry = self.tw.get('magic_fields', f'{field}_1')
        self.assertEqual(entry['cf_create_type'], 2)
        arena.now += offset
        dungeon_mechanics.spawn(self.tw, arena.body.boss_state, skill, arena.mob,
                                arena.now, arena.players[0], targets or arena.players, entry)

    async def advance(self, arena, elapsed):
        await dungeon_mechanics.tick(arena.world, arena.inst, arena.mob, arena.now + elapsed)

    async def cast(self, arena, number, elapsed):
        player = arena.players[0]
        body = player.actor.body
        data = [body.yaw, list(body.position), b'', 0, b'', b'', 0, 0, number, 1, [], b'', []]
        async with player.lock:
            return await player.combat.begin(arena.world, player, data, arena.now + elapsed)

    async def test_warning_then_control_then_one_real_ice_and_max_hp_drain(self):
        arena = self.arena()
        player = arena.players[0]
        self.mark(arena, player, player, player)
        state = arena.body.boss_state
        self.assertEqual(len(state.mechanics), 1)
        await self.advance(arena, -.01)
        self.assertNotIn(30063, player.combat.effects)
        await self.advance(arena, 0.)
        self.assertIn(30063, player.combat.effects)
        self.assertEqual(player.state['jump']['JP'], 0.)
        self.assertFalse(player.combat.forbid_move)
        await self.advance(arena, 6.499)
        self.assertFalse(state.active_fields or arena.inst.summons)
        await self.advance(arena, 6.5)
        self.assertIn(30064, player.combat.effects)
        self.assertTrue(player.combat.forbid_move)
        self.assertFalse(arena.inst.summons)
        self.assertEqual(len(state.active_fields), 1)
        await self.advance(arena, 7.)
        self.assertNotIn(30063, player.combat.effects)
        (ice,), = arena.inst.summons.values()
        self.assertEqual(ice.template, 22118)
        self.assertIs(arena.inst.monsters[ice.guid], ice)
        self.assertIsNone(ice.body.point.attack)
        self.assertNotIn(ice.placement, arena.inst.by_serial)
        self.assertEqual(ice.body.position, player.actor.body.position)
        self.assertEqual(arena.lost(player), 0)
        await self.advance(arena, 7.5)
        self.assertEqual(arena.lost(player), fixture.HP // 40)
        await self.advance(arena, 9.5)
        await self.advance(arena, 9.5)
        self.assertEqual(arena.lost(player), 3 * fixture.HP // 40)
        self.assertEqual(len(arena.inst.summons), 1)
        # Observe a completed break, without awarding a player a staged kill.
        with patch.object(ice.body, 'died', arena.now + 10):
            await self.advance(arena, 10.)
        self.assertNotIn(ice.guid, arena.inst.monsters)
        self.assertFalse(player.combat.forbid_move or arena.inst.summons or state.mechanics)
        await self.advance(arena, 20.)
        self.assertEqual(arena.lost(player), 3 * fixture.HP // 40)

    async def test_blast_excludes_marked_player_and_obeys_actual_radius(self):
        arena = self.arena((0, 3), (5, 3), (14, 3))
        marked, nearby, far = arena.players
        self.mark(arena, marked)
        await self.advance(arena, 0.)
        await self.advance(arena, 6.5)
        field, = arena.body.boss_state.active_fields
        self.assertEqual(field.row['no'], 10165)
        self.assertEqual(field.target, marked.session.entity.wire_id)
        when = arena.now + 6.5 + field.timers[0]
        boss_ai._advance_fields(arena.world, arena.inst, arena.mob, when)
        await boss_ai.resolve(arena.world, arena.inst, arena.mob, when)
        self.assertEqual(arena.lost(marked), 0)
        self.assertEqual(arena.lost(far), 0)
        self.assertGreater(arena.lost(nearby), 0)
        self.assertEqual(len(arena.packets()), 1)

    async def test_solo_actual_decontrol_removes_warning_or_ice_without_fake_kill(self):
        for elapsed in (1., 7.):
            with self.subTest(elapsed=elapsed):
                arena = self.arena()
                player = arena.players[0]
                self.mark(arena)
                await self.advance(arena, 0.)
                if elapsed > 6.5:
                    await self.advance(arena, 6.5)
                    await self.advance(arena, elapsed)
                    self.assertTrue(arena.inst.summons)
                    self.assertEqual(await self.cast(arena, 301, elapsed), 'disabled_cast')
                self.assertIsNone(await self.cast(arena, 325, elapsed))
                self.assertIn(3027, player.combat.effects)
                await self.advance(arena, elapsed)
                await self.advance(arena, 12.)
                self.assertFalse(arena.inst.summons or arena.body.boss_state.mechanics)
                self.assertNotIn(30064, player.combat.effects)
                self.assertFalse(player.combat.forbid_move)
                self.assertFalse(arena.inst.flow.killed or arena.inst.killed_bosses)

    async def test_distinct_targets_and_cleanup_on_death_departure_and_reset(self):
        arena = self.arena((0, 3), (1, 3), (2, 3), (3, 3))
        self.mark(arena)
        await self.advance(arena, 0.)
        await self.advance(arena, 7.)
        self.assertEqual(len(arena.inst.summons), 3)
        one, two, three, four = arena.players
        self.assertFalse(four.combat.forbid_move)
        one.combat.dead = True
        two.actor.body.spaceno = 5
        await self.advance(arena, 7.1)
        self.assertEqual(len(arena.inst.summons), 1)
        self.assertNotIn(30064, one.combat.effects)
        self.assertNotIn(30064, two.combat.effects)
        self.assertTrue(three.combat.forbid_move)
        arena.body.returning = True
        await self.advance(arena, 7.2)
        self.assertFalse(three.combat.forbid_move or arena.inst.summons)
        for mob in (arena.mob, SimpleNamespace(), SimpleNamespace(body=SimpleNamespace(boss_state=None))):
            await dungeon_mechanics.clear(arena.world, arena.inst, mob)

    async def test_clear_before_wipe_is_idempotent_and_cancels_queued_damage(self):
        arena = self.arena()
        player = arena.players[0]
        self.mark(arena)
        async with player.lock:
            await self.advance(arena, 0.)
            self.assertNotIn(30063, player.combat.effects)
        await self.advance(arena, .1)
        await self.advance(arena, 7.)
        for _ in range(2):
            await dungeon_mechanics.clear(arena.world, arena.inst, arena.mob)
        arena.body.boss_state.reset()
        await self.advance(arena, 20.)
        self.assertFalse(player.combat.forbid_move or arena.inst.summons)
        self.assertEqual(arena.lost(player), 0)
        self.assertEqual(set(arena.inst.monsters), {arena.mob.guid})

    async def test_real_launcher_uses_its_thirty_second_web_at_all_three_difficulties(self):
        for scene in (2090, 2091, 2092):
            with self.subTest(scene=scene):
                arena = self.arena((0, 8), (0, 6), boss=19337, scene=scene)
                player, helper = arena.players
                state = arena.body.boss_state
                skill = self.tw.get('skill', '307302_1')
                clip = dungeon_cues.monster_clip(self.tw, arena.mob.template, skill['id'])
                (offset, _, field), = clip['events']
                arena.now += offset
                boss_ai._spawn_fields(self.tw, state, skill, arena.mob, arena.now, player, [player],
                                      trigger=int(field))
                self.assertFalse(state.mechanics)
                arena.now += 1.
                boss_ai._advance_fields(arena.world, arena.inst, arena.mob, arena.now)
                hit, = state.pending_hits
                async with player.lock:
                    await boss_ai.resolve(arena.world, arena.inst, arena.mob, arena.now, holder=player)
                    dungeon_mechanics.linked_effect(state, arena.mob, player, hit.point, arena.now)
                self.assertEqual(player.combat.effects[30534].duration, 30.)
                await self.advance(arena, .099)
                self.assertFalse(arena.inst.summons)
                await self.advance(arena, .1)
                (web,), = arena.inst.summons.values()
                self.assertEqual((web.template, web.body.attrs['level']), (19399, 1))
                self.assertTrue(player.combat.forbid_move)
                if scene == 2090:
                    self.assertIsNone(await self.cast(arena, 325, 1.))
                    await self.advance(arena, 1.)
                elif scene == 2091:
                    # The linked web has its own authored level, low enough
                    # to break with a single ordinary ally hit.
                    self.assertIn(web.guid, arena.world.dungeons.candidates_for(helper))
                    helper.view.members[web.guid] = SimpleNamespace(actor=web)
                    target = web.entity.wire_id
                    data = [0., list(helper.actor.body.position), b'', 0, target,
                            b'', 0, 0, 301, 1, [], b'', []]
                    async with helper.lock:
                        self.assertIsNone(await helper.combat.begin(arena.world, helper, data, arena.now + 1))
                        cue = [2, [301, 30101, [], 0, [[target]], target], {}]
                        self.assertIsNone(await battle_hits.report(arena.world, helper, cue, arena.now + 1.4))
                    self.assertIsNotNone(web.body.died)
                    await self.advance(arena, 2.)
                    self.assertFalse(arena.inst.flow.killed)
                else:
                    await self.advance(arena, 29.99)
                    self.assertTrue(player.combat.forbid_move)
                    await self.advance(arena, 30.)
                self.assertFalse(player.combat.forbid_move or state.mechanics or arena.inst.summons)
                self.assertNotIn(web.guid, arena.inst.monsters)

    async def test_active_immunity_rejects_the_entire_chain(self):
        arena = self.arena()
        self.assertIsNone(await self.cast(arena, 325, 0.))
        self.mark(arena)
        await self.advance(arena, 0.)
        self.assertNotIn(30063, arena.players[0].combat.effects)
        await self.advance(arena, 7.)
        self.assertFalse(arena.body.boss_state.mechanics or arena.inst.summons)

    async def test_periodic_drain_cannot_kill_and_boss_death_releases_survivor(self):
        arena = self.arena()
        self.mark(arena)
        await self.advance(arena, 0.)
        await self.advance(arena, 7.)
        await self.advance(arena, 48.)
        player = arena.players[0]
        self.assertEqual(player.state['attr']['HP'], 1)
        self.assertTrue(player.combat.forbid_move)
        self.assertFalse(player.combat.dead)
        with patch.object(arena.body, 'died', arena.now + 49):
            await self.advance(arena, 49.)
        self.assertFalse(player.combat.forbid_move or arena.inst.summons)
        self.assertNotIn(30064, player.combat.effects)
