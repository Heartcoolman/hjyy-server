"""Public populations, their timers and reward routing. TW 63.1.1.79 server-only draft."""
import asyncio
from collections import Counter
from dataclasses import replace
import json
import math
from random import Random
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import battle_hits, day_play, kill_rewards, monsters, world_traps
from hjyy.services.combat import Cast
from hjyy.services.movement import MoveError
from hjyy.services.tables import TableError
from hjyy.sync.p10_inventory import TEMP
from hjyy.sync.schema import View
from tests.e2e.world_case import transfer_for_test
from tests.unit import test_p5_combat as p5


class Placements(unittest.TestCase):
    def test_all_locked_open_world_tables(self):
        tw = p5.TW
        space = new_id()
        maps = [s for s, info in tw.rows['scene_info'].items() if info.get('space_type') == 0]
        self.assertEqual(len(maps), 52)
        populations = {s: points for s in maps if (points := monsters.world_points(tw, s, space))}
        self.assertEqual(set(populations), {5, 47})
        jiangnan = populations[5]
        self.assertEqual((len(jiangnan), len({p.key for p in jiangnan})), (80, 80))
        wolf, = (p for p in jiangnan if p.refresh is None)
        self.assertEqual((wolf.key, wolf.number), ((5, 1), 10101))
        regions = {r['serial_id']: r for r in world_traps.load_world_reservations(tw, 5)}
        self.assertNotIn('refresh_time', regions[10010])
        self.assertEqual(Counter(p.serial for p in jiangnan if p.refresh),
                         {n: r['monster_num'][0] for n, r in regions.items() if r.get('refresh_time')})
        for n, row in regions.items():
            points = [p for p in jiangnan if p.serial == n]
            self.assertEqual(len(points), len({p.location.position for p in points}))
            for p in points:
                self.assertEqual((p.number, p.refresh, p.location.yaw),
                                 (row['monsters_No'][0], row['refresh_time'], row['orientation'][0]))
                self.assertLessEqual(math.dist(p.location.position, row['position']), row['refresh_radius'])
                self.assertEqual(p.location.position[1], row['position'][1])
        self.assertFalse({72001, 72002, 44003, 20007} & {p.number for p in jiangnan})
        soldiers = populations[47]
        self.assertEqual({p.serial for p in soldiers}, set(range(2, 29)))
        self.assertEqual(len(soldiers), 27)
        for p in soldiers:
            self.assertEqual((p.number, p.attrs['HP_MAX'], p.refresh), (81053, 1, 15))
            self.assertTrue(p.watch and p.attack)

    def test_copies_weather_and_ambient_entities_are_not_public_spawns(self):
        for scene in (101, 220117, 230019, 2096, 4902):
            self.assertFalse(monsters.public_map(p5.TW, scene))
            self.assertEqual(monsters.world_points(p5.TW, scene, new_id()), ())
        self.assertEqual([r['monster_no'] for r in world_traps.load_world_monsters(p5.TW, 35)],
                         [20007] * 4)
        self.assertEqual(monsters.world_points(p5.TW, 35, new_id()), ())
        for n in (10032, 10035):
            self.assertEqual(p5.TW.get('spaces.s5.reservation', n)['weather_id'], (74,))
            self.assertNotIn(n, {r['serial_id'] for r in world_traps.load_world_reservations(p5.TW, 5)})


class Population(p5.Arena):
    async def test_world_boss_and_ordinary_spawns_share_the_gm_scene_list(self):
        from hjyy.gm.catalog import GmCatalog
        from hjyy.gm.service import GmService
        from hjyy.services.console import Console
        from hjyy.services.p11_guild_bandit_pve import PublicBosses

        world = self.world
        now = time.time()
        events = PublicBosses(world, lambda: now)
        events.manager._roll()
        now = events.manager.begin_ts
        await events.refresh()
        await world._load_world_monsters(self.a)
        service = GmService(app=self.app, console=Console(world),
                            catalog=GmCatalog(tw=world.tw, load_rpc=False))
        listing = (await service.scene_state(5))['monsters']
        self.assertEqual(len(listing), 81)
        self.assertEqual({m['guid'] for m in listing}, {m.guid for m in world.monsters.values()})
        boss, = (m for m in listing if m['template'] == events.manager.boss_no)
        self.assertTrue(boss['serial'].startswith('world:'))

    async def test_two_arrivals_leave_return_and_reload_preserve_incarnations(self):
        b = await self.login('二')
        await self.visit(b)
        world = self.world
        await asyncio.gather(*(world._load_world_monsters(p) for p in (self.a, b)))
        initial = dict(world.monsters)
        self.assertEqual(len(initial), 80)
        self.assertEqual(len({m.entity.wire_id for m in initial.values()}), 80)
        self.assertEqual({k for k, m in initial.items() if m.body.point.slot == 0 and m.placement == 11},
                         {(5, -11)})
        for key, actor in initial.items():
            self.assertEqual(actor.body.point.key, key)
            self.assertEqual(kill_rewards._source(world, actor), ())
        await self.visit(b, 74)
        await self.visit(self.a, 74)
        await self.visit(self.a)
        await world._load_world_monsters(self.a)
        await world.refresh_tables()
        self.assertEqual(world.monsters, initial)
        candidate = world._read_tables(self.app.config, 74)
        changed = replace(candidate, tw=SimpleNamespace(rows=SimpleNamespace(entries={})))
        with self.assertRaisesRegex(TableError, 'remove_before_reload'):
            world._install_tables(changed)
        self.assertEqual(world.monsters, initial)

    async def test_corpse_and_refresh_bounds_static_removal_and_no_late_join_corpse(self):
        w = self.world
        await w._load_world_monsters(self.a)
        static, slow, fast = (w.monsters[5, key] for key in (1, -10006, -10002))
        self.assertEqual([(m.body.point.corpse_time, m.body.point.refresh) for m in (slow, fast)],
                         [(1, 10), (2, 1)])
        for mob in (static, slow, fast):
            mob.body.died = 0
            self.assertNotIn(mob.guid, w.candidates(5, viewer=self.a))
        monsters.refresh(w, 1)
        self.assertTrue(slow.body.retired)
        self.assertFalse(fast.body.retired)
        self.assertIs(w.monsters[fast.body.point.key], fast)
        monsters.refresh(w, 2)
        self.assertNotEqual(w.monsters[fast.body.point.key].entity.wire_id, fast.entity.wire_id)
        monsters.refresh(w, 9)
        self.assertIs(w.monsters[slow.body.point.key], slow)
        await w._load_world_monsters(self.a)
        self.assertNotIn(static.body.point.key, w.monsters)
        slow.body.resolving = True
        monsters.refresh(w, 10)
        self.assertIs(w.monsters[slow.body.point.key], slow)
        slow.body.resolving = False
        monsters.refresh(w, 10)
        fresh = w.monsters[slow.body.point.key]
        self.assertNotEqual(fresh.entity.wire_id, slow.entity.wire_id)
        self.assertEqual(fresh.body.attrs['HP'], fresh.body.attrs['HP_MAX'])
        self.assertIsNone(kill_rewards._source(w, slow))
        self.assertEqual(kill_rewards._source(w, fresh), ())

    async def test_private_copy_cannot_see_aggro_or_replace_public_map(self):
        w, a = self.world, self.a
        await w._load_world_monsters(a)
        mob = w.monsters[5, -11]
        self.assertIs(w.candidates(5, viewer=a)[mob.guid], mob)
        a.space_id = new_id()
        await w._load_world_monsters(a)
        self.assertNotIn(mob.guid, w.candidates(5, viewer=a))
        self.assertIs(w.monsters[mob.body.point.key], mob)
        a.actor.body.position = mob.body.position
        self.assertFalse(mob.body._eligible(a))
        w.visits.instances[5] = a.space_id
        await w._load_world_monsters(a)
        self.assertTrue(mob.body.retired)
        self.assertIsNot(w.monsters[mob.body.point.key], mob)
        self.assertEqual(len(w.monsters), 80)

    async def strike(self, mob, tid):
        a, w = self.a, self.world
        cast = Cast(w.tw.get('skill', '101_1'), w.tw.get('skill_dmg', '101_1'), 101, tid,
                    a.view.epoch, mob.entity.wire_id, 0)
        async with a.lock:
            result = await battle_hits.strike(w, a, [mob], cast,
                                              w.tw.get('hit_points', '101_1_10101'), time.time())
        self.assertIsNone(result)

    async def test_slow_observer_receives_final_death_before_replacement(self):
        w = self.world
        spectator = await self.login('二')
        await self.visit(spectator)
        await w._load_world_monsters(self.a)
        mob = w.monsters[5, -11]
        for player in (self.a, spectator):
            player.actor.body.position = mob.body.position
            async with player.lock:
                await w.flush_owner(player)
        for tid in range(1, 8):
            await self.strike(mob, tid)
            if mob.body.died is not None:
                break
        self.assertIsNotNone(mob.body.died)
        monsters.refresh(w, mob.body.died + mob.body.point.refresh)
        new = w.monsters[mob.body.point.key]
        self.assertIsNot(mob, new)
        async with spectator.lock:
            await w.flush_owner(spectator)
            self.assertEqual(spectator.view.members[mob.guid].sync_cursor, mob.stream.cursor)
            self.assertNotIn(new.guid, spectator.view.members)
            await w.flush_owner(spectator)
            self.assertNotIn(mob.guid, spectator.view.members)
            self.assertIn(new.guid, spectator.view.members)

    async def test_last_fighter_leaving_map_releases_hate_and_restores_health(self):
        w, a = self.world, self.a
        await w._load_world_monsters(a)
        mob = w.monsters[5, -10002]
        a.actor.body.position = mob.body.position
        await self.strike(mob, 1)
        self.assertTrue(mob.body.hate)
        self.assertLess(mob.body.attrs['HP'], mob.body.attrs['HP_MAX'])
        # A console trip cannot interrupt combat. An internal transfer still
        # has to release the last fighter's aggro in the previous scene.
        with self.assertRaisesRegex(MoveError, 'visits_unavailable'):
            await self.visit(a, w.visits.home)
        self.assertTrue(mob.body.hate)
        await transfer_for_test(w, a, w.visits.home)
        async with a.lock:
            w.visits.landed(a)
            await a.combat.tick(a)
        self.assertFalse(mob.body.hate or mob.body.target)
        self.assertEqual(mob.body.attrs['HP'], mob.body.attrs['HP_MAX'])

    async def test_northern_soldier_notices_chases_and_releases_at_leash(self):
        w, a = self.world, self.a
        async with a.lock:
            await w.visits.story_transfer(a, 47, w.tw.get('scene_info', 47)['entrance'],
                                          w.tw.get('scene_info', 47)['orientation'], 'coach')
            w.visits.landed(a)
            await w._load_world_monsters(a)
        mob = w.monsters[47, -2]
        body = mob.body
        row = body.point.template
        x, y, z = body.position
        a.actor.body.position = x, y, z + w.scene['enter'] - 1
        body.notice(a, mob, 0)
        self.assertFalse(body.hate)
        async with a.lock:
            await w.flush_owner(a)
        body.notice(a, mob, 0)
        self.assertEqual(body.hate, {a.actor.guid: 0})
        self.assertFalse(body.advance(w, a, mob, .5))
        self.assertEqual(body.target, a.actor.entity.wire_id)
        self.assertAlmostEqual(body.position[2] - z, row['run_move_speed'] / 2)
        a.actor.body.position = x, y, z + row['reservation_range'] + 1
        self.assertFalse(body.advance(w, a, mob, 1))
        self.assertEqual(body.position, body.point.location.position)
        self.assertFalse(body.hate or body.target)
        self.assertFalse(mob.properties.snapshot(View.OBSERVER)['combat']['in_battle'])

    async def test_unloaded_guard_without_a_drop_never_qualifies_for_the_draft(self):
        # s21.monster[1] 持刀侍卫. Even a diagnostic incarnation would have
        # no entitlement. Check reward routing separately from natural entry.
        point = monsters.MonsterPoint.load(self.world.tw, 21, 1)
        self.assertEqual(point.number, 59013)
        self.assertFalse(point.watch)
        self.assertNotIn('related_drop_num', point.template)
        actor = point.create(self.app)
        registry = SimpleNamespace(tw=self.world.tw, app=self.app, monsters={point.key: actor})
        self.assertTrue(self.app.config.draft_kill_rewards)
        self.assertIsNone(kill_rewards.prepare(registry, self.a, [actor]))

    async def test_pure_plan_uses_archived_weather_drop_and_protects_overflow(self):
        # A detached reward plan only. The weather scheduler is not enabled.
        world, player = self.world, self.a
        self.app.config = replace(self.app.config, draft_kill_rewards=False)
        row = world.tw.get('spaces.s5.reservation', 10035)
        point = monsters.MonsterPoint.template_at(world.tw, 5, row['serial_id'], row['monsters_No'][0],
                                                  row['position'], row['orientation'][0])
        numbers = point.template['related_drop_num']
        self.assertEqual(numbers, (90021,))
        await p5.TableKills.fill_bags(self, player, temp=True)
        before = self.money(player)
        actor = point.create(self.app)
        operation = actor.entity.wire_id.hex()
        with patch.object(day_play, 'RANDOM', Random(7)):
            plan = kill_rewards._plan(world, player, [(actor, numbers)], operation)
        self.assertFalse(plan.full)
        self.assertEqual(plan.awards[0].drop.gold, 120000)
        self.assertTrue(plan.awards[0].drop.items)

        def grant(state):
            plan.apply(state)
            return b'kill'

        async with player.lock:
            await world.change_locked(player, 'kill:' + operation, grant, extra_commit=plan.commit)
        self.assertEqual(self.money(player), (before[0] + 120000, before[1]))
        self.assertEqual(self.state(player)[TEMP]['count'], p5.TEMP_CAP)
        (owner, reward), = await p5.TableKills.overflow_letters(self)
        self.assertEqual(owner, player.session.char.id.hex())
        self.assertEqual(dict(json.loads(reward)['stuffs']), plan.awards[0].drop.items)
        self.assertFalse(world.monsters)


class TrapLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_direct_prompt_then_step_deduplicates_and_disarm_withdraws(self):
        row = p5.TW.get('spaces.s2040.trap', 5)
        world = SimpleNamespace(tw=p5.TW)
        player = SimpleNamespace(session=SimpleNamespace(state='IN_GAME', reply=AsyncMock()),
                                 actor=SimpleNamespace(body=SimpleNamespace(spaceno=2040,
                                                                            position=row['position'])),
                                 combat=SimpleNamespace(dead=False), pending=False,
                                 view=SimpleNamespace(epoch=1))
        token = await world_traps.enter_interactive(world, player, 5, now=0)
        await world_traps.step_traps_locked(world, player, armed={5})
        self.assertEqual(player.session.reply.await_count, 1)
        self.assertEqual(list(player.session.trap_memory.prompts), [token])
        await world_traps.step_traps_locked(world, player)
        self.assertFalse(player.session.trap_memory.prompts or player.session.trap_memory.ready_at)
        self.assertIsNone(await world_traps.press_interactive(world, player, token))
