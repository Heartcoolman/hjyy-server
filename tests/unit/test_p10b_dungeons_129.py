"""TW 63.1.1.79 private test avatars. Real loopback transport, manual movement and combat."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from itertools import count
import random
import sqlite3
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from hjyy.entities.base import Entity
from hjyy.entities.avatar_members import imp_p10_fuben_shop as shop_rpc
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.protocol.prop_codec import decode
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (boss_ai, day_play, dungeon, dungeon_interactions, kill_rewards,
                           p10_fuben_shop as shop)
from hjyy.services.dungeon_flow import DungeonFlow
from hjyy.services.item_routing import destination
from hjyy.sync.p10_shenbing import entries
from hjyy.services.tw_data import TwData
from hjyy.sync import p10_fuben_shop as shop_sync
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from tests.e2e.support import OfflineTest
from tests.integration import test_dungeon_coop as coop
from tests.unit import test_dungeon_boss_p3a as battle_fixture


FIVE = (2042, 2060, 2070, 2090, 2091, 2092, 2085)
TEN = (2081, 2082, 2084, 2126, 2127)


class FormalFlows(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        ids = count(1)
        app = SimpleNamespace(entity=lambda name, raw: Entity(name, raw, next(ids)), codec=IdCodec('base64'))
        self.world = SimpleNamespace(tw=self.tw, app=app, players={})
        self.manager = dungeon.DungeonManager(self.world)

    def test_only_formal_five_and_ten_person_difficulties_are_open(self):
        rows = self.tw.rows['instance_guide']
        self.assertEqual({n for n in rows if self.manager.supported(n)}, set(FIVE + TEN + (2040, 2041, 2050)))
        for n, row in rows.items():
            if row.get('member_limit') in (15, 20) or '修习一' in row.get('instance_name', ''):
                self.assertFalse(self.manager.supported(n))
        for n in (True, '2084', b'2084', None, [], 99999):
            self.assertFalse(self.manager.supported(n))

    def test_independent_pools_bound_need_and_difficulty_counters(self):
        rewards = self.tw.get('rewards', 3083)
        drops = dungeon.draw_team_items(self.tw, rewards, random.Random(1226))
        self.assertGreater(sum(count for _, count in drops), 20)
        self.assertTrue(all(self.manager._is_rollable(no) for no, _ in drops))
        self.assertTrue(dungeon.can_need_item(self.tw, 10364061, 1))
        self.assertFalse(dungeon.can_need_item(self.tw, 10364061, 2))
        keys = [self.manager._counter_key(self.build(n), 28014) for n in (2081, 2082, 2084)]
        self.assertEqual(keys, [208101, 208201, 208401])
        self.assertIn([501064, 1], self.manager._reward_payload(3079, 120)['stuffs'])
        self.assertNotIn([501064, 1], self.manager._reward_payload(3079, 119)['stuffs'])
        self.assertIn([10301641, 1], self.manager._reward_payload(65640, 129)['stuffs'])

    def test_newbie_weekly_across_daily_reset_and_legacy_stamps(self):
        monday = dungeon.weekly_reset_ts(time.time())
        for scene in FIVE + TEN + (2040, 2041, 2050):
            self.assertEqual(dungeon.period_kind(self.tw, scene), 1)
        for scene, boss in ((2040, 18017), (2050, 18027), (2090, 19334), (2085, 28035)):
            key = dungeon.counter_key(self.tw, scene, boss)
            entry = {'num_map': {key: 1, -key: monday + 86400, 777: 1}}
            state = {'base': {'level': 129}, 'drop_ascrip_data': entry}
            self.assertTrue(self.manager.consume_boss(state, scene, boss, monday + 2 * 86400))
            self.assertFalse(self.manager.consume_boss(state, scene, boss, monday + 7 * 86400 - 1))
            display = dungeon.fuben_times(self.tw, entry, monday + 7 * 86400 - 1)
            self.assertEqual(set(display), {scene})
            self.assertEqual(display[scene][boss], 2)
            self.assertEqual(display[scene]['fuben_times'], 0)
            self.assertNotIn(777, display[scene])
            self.assertEqual(dungeon.fuben_times(self.tw, entry, monday + 7 * 86400), {})
            self.assertTrue(self.manager.consume_boss(state, scene, boss, monday + 7 * 86400))
            self.assertEqual(entry['num_map'][key], 1)

    def test_zongshi_only_shares_after_full_clear_with_eligible_scenes(self):
        now = time.time()
        for level, eligible in ((79, {2042}), (80, {2042, 2070}), (100, {2042, 2070, 2092})):
            entry = {'num_map': {}}
            state = {'base': {'level': level}, 'drop_ascrip_data': entry}
            self.assertTrue(self.manager.consume_boss(state, 2042, 18501, now))
            self.assertEqual(set(dungeon.fuben_times(self.tw, entry, now)), {2042})
            self.assertTrue(self.manager.consume_boss(state, 2042, 18500, now))
            visible = dungeon.fuben_times(self.tw, entry, now)
            self.assertEqual(set(visible), eligible)
            for scene in eligible:
                bosses = self.tw.get('fuben_rewards', scene)['boss_no']
                self.assertEqual(visible[scene]['fuben_times'], 1)
                self.assertEqual(visible[scene]['zhuzhan_times'], dict.fromkeys(bosses, 0))
                for boss in bosses:
                    self.assertEqual(visible[scene][boss], 1)
                    self.assertFalse(self.manager.consume_boss(state, scene, boss, now))
            self.assertFalse(state['instance_data']['finished_inst_no'])
        for scene in (2082, 2084):
            for boss in self.tw.get('fuben_rewards', scene)['boss_no']:
                self.assertTrue(self.manager.consume_boss(state, scene, boss, now))
        self.assertEqual(set(dungeon.fuben_times(self.tw, entry, now)), eligible | {2082, 2084})

    def test_linked_half_hp_wolf_pack_is_local_and_only_summoned_once(self):
        for scene in (2081, 2082, 2084):
            inst = self.build(scene)
            flow = inst.flow
            wolf = flow._station(self.world, inst, 2)
            wolf.body.attrs['HP'] = wolf.body.attrs['HP_MAX'] // 2 + 1
            flow.pump(self.world, inst, 1.)
            self.assertTrue(flow.fired.isdisjoint({10, 38, 44}))
            wolf.body.attrs['HP'] -= 1
            flow.pump(self.world, inst, 2.)
            flow.pump(self.world, inst, 3.)
            self.assertEqual(flow.fired & {10, 38, 44}, {38})
            self.assertEqual(flow.fired_order.count(38), 1)
            self.assertTrue({36, 37, 38, 39} <= set(inst.by_serial))

    def test_2127_missing_quest_row_is_never_sent_to_is_critical_quest(self):
        inst = self.build(2127)
        flow = inst.flow
        self.assertEqual(flow.events[34]['is_quest_updated'], 15)
        self.assertNotIn(15, flow.quests)
        prior = flow.quest
        flow._fire_event(self.world, inst, 34, 1.)
        self.assertIn(('spaces.s2127.quest.15', 'missing_quest'), flow.gaps)
        self.assertEqual(flow.quest, prior)
        for op in flow.outbox + flow.snapshot_ops(inst):
            if op[:2] == ('space', 'quest_no'):
                self.assertIn(op[2], flow.quests)

    def test_2040_active_revive_event_replaces_the_entrance_for_a_wipe(self):
        inst = self.build(2040)
        self.assertEqual(self.manager._wipe_spawn_point(inst), (inst.entrance, inst.orientation))
        inst.flow._fire_event(self.world, inst, 136, 1.)
        self.assertEqual(inst.flow.revive_points, {52})
        point = self.tw.get('spaces.s2040.navipoint', 52)
        self.assertEqual(self.manager._wipe_spawn_point(inst)[0], tuple(point['position']))

    def test_summon_uses_true_templates_inside_walls_without_quest_credit(self):
        inst = self.build(2127)
        flow = inst.flow
        serial = next(n for n, row in flow.monsters.items() if row['monster_no'] == 28057)
        boss = flow._station(self.world, inst, serial)
        self.assertNotIn('reservation_range', self.tw.get('monsters', 28057))
        self.assertEqual(boss.body.point.template['reservation_range'], 300)
        boss.body.target = b'player'
        flow._sync_boss_battle(self.world, inst)
        self.assertEqual(flow.boss_walls, {3, 4, 5, 6, 7, 8})
        target = SimpleNamespace(actor=SimpleNamespace(guid=1000, body=boss.body))
        waves = []
        for point in boss_ai.skill_points(self.tw, 104109):
            waves.extend(dungeon.summon_boss_wave(self.world, inst, boss, point, target))
            self.assertFalse(dungeon.summon_boss_wave(self.world, inst, boss, point, target))
        self.assertCountEqual([m.template for m in waves], [28058] * 3 + [28059] * 3)
        self.assertEqual(len({m.placement for m in waves}), 6)
        for actor in waves:
            self.assertIs(inst.monsters[actor.guid], actor)
            self.assertTrue(boss_ai.in_boss_area(self.tw, 2127, 28057, actor.body.position))
            actor.body.died = 1.
            self.assertFalse(flow.record_kill(self.world, inst, actor))
        flow.quit_boss_battle(28057)
        self.assertFalse(flow.boss_walls)

    async def test_every_boss_casts_real_skills_at_each_stage(self):
        # In a module-only checkout the shared boss_ai wiring is added by
        # integration. Exercise the same fallback, without changing its table.
        separate_branch = boss_ai._plan(28014) is None
        if separate_branch:
            original = boss_ai._plan
            self.enterContext(mock.patch.object(boss_ai, '_plan',
                                                 lambda n: original(n) or dungeon.boss_plan(n)))
            self.enterContext(mock.patch.dict(boss_ai.SKILL_MAGIC_FIELDS, dungeon._BOSS_FIELDS))
        self.enterContext(mock.patch.object(battle_fixture, 'TW', self.tw, create=True))
        reviewed = set()
        for scene in FIVE + TEN:
            roster = self.tw.get('fuben_rewards', scene)['boss_no']
            for n in roster + ((28061,) if scene == 2127 else ()):
                with self.subTest(scene=scene, boss=n):
                    plan = dungeon.boss_plan(n)
                    self.assertTrue(plan)
                    proto = self.tw.get('proto_monsters', self.tw.get('monsters', n)['prototype_id'])
                    actions = {*plan['basic'], *plan.get('transition', {}).values(),
                               *(a for group in plan['unlock'] for a in group)}
                    self.assertLessEqual(actions, set(proto['posi_skill']))
                    self.assertEqual(len(plan['unlock']), 1 + len(plan['thresholds']))
                    with mock.patch.dict(battle_fixture.BOSSES, {n: scene}):
                        arena = battle_fixture._Arena(n)
                    self.assertIn(arena.body.point.attack[0]['id'], plan['basic'])
                    for stage, hp_fraction in enumerate((1., *plan['thresholds']), 1):
                        arena.body.attrs['HP'] = int(arena.body.attrs['HP_MAX'] * hp_fraction)
                        notice = boss_ai.stage_announcement(self.tw, arena.mob)
                        self.assertEqual(arena.body.boss_state.stage, stage)
                        if stage > 1 and n in self.tw.rows['boss_stage_change_tips_info']:
                            self.assertEqual(notice, stage)
                            self.assertIsNone(boss_ai.stage_announcement(self.tw, arena.mob))
                        skill = boss_ai.choose_skill(self.tw, arena.mob, arena.now)
                        self.assertIn(skill, actions)
                    if n in reviewed:
                        continue
                    reviewed.add(n)
                    for skill_id in sorted(actions):
                        with self.subTest(skill=skill_id):
                            boss_ai.reset(arena.body)
                            skill = self.tw.get('skill', f'{skill_id}_1')
                            high = [pt for pt in boss_ai.skill_points(self.tw, skill_id)
                                    if pt.get('damage_pct', 0) > 1]
                            for point in high:
                                self.assertTrue(dungeon.verified_boss_hit(self.tw, skill, point))
                                self.assertFalse(dungeon.verified_boss_hit(self.tw, dict(skill), point))
                                self.assertFalse(dungeon.verified_boss_hit(self.tw, skill, dict(point)))
                                self.assertFalse(dungeon.verified_boss_hit(self.tw, skill,
                                                                          dict(point, damage_pct=999)))
                            # battle_math's default guard is replaced only by
                            # the merger. Validate the exact rows above now,
                            # then exercise actual >1 damage on its wired tree.
                            if separate_branch and high:
                                continue
                            for field in dungeon.boss_fields(skill_id):
                                self.assertEqual(self.tw.get('magic_fields', f'{field}_1')['use_skill_num'],
                                                 skill_id)
                            await arena.cast(skill_id, after=5)
                            self.assertEqual(arena.casts()[-1], skill_id)
                            await arena.tick(3.)
                            arena.heal()
        self.assertEqual(len(reviewed), 28)

    def build(self, scene):
        rewards = self.tw.get('fuben_rewards', scene)
        guide = self.tw.get('instance_guide', scene)
        info = self.tw.get('scene_info', scene)
        inst = dungeon.DungeonInstance(
            self.world.app.codec.wire(new_id()), scene, b'team', 'test', 0., 7200., info['entrance'], 0.,
            tuple(rewards['boss_no']), tuple(rewards['boss_bonus_individual']),
            tuple(rewards['boss_bonus_team']), rewards.get('one_time_bonus', 0),
            guide.get('hard_level', 0), dungeon.period_limit(info), 129,
        )
        inst.flow = DungeonFlow.for_instance(self.world, inst)
        inst.flow.start(self.world, inst, 0.)
        self.manager._build_monsters(inst)
        return inst

    def test_rooms_use_all_five_real_death_sets_and_hold_disconnected_slots(self):
        inst = self.build(2050)
        flow = inst.flow
        members = (b'one', b'two', b'three', b'four', b'five')
        inst.members_in_space.update(members)
        flow.trigger_trap(self.world, inst, 1, now=0.)
        flow.pump(self.world, inst, 0.)
        flow.pump(self.world, inst, 5.)
        boss = inst.boss_actors[18027]
        boss.body.died = 5.
        boss.body.attrs['HP'] = 0
        flow.record_kill(self.world, inst, boss)
        flow.pump(self.world, inst, 6.)
        self.assertTrue(flow.gameplay_checks)
        inst.members_in_space.discard(members[-1])
        opts = self.tw.get('subspace_options', 1)
        for index, pid in enumerate(members, 1):
            if index == 5:
                self.assertFalse(flow.gameplay_done)
                inst.members_in_space.add(pid)
            self.assertTrue(flow.select_room(self.world, inst, pid, index, 7. + index))
            scene = opts[f'room{index}_no']
            for k, serial in enumerate(sorted(flow.room_targets[index]), 1):
                actor = inst.by_serial[serial]
                entry = self.tw.get(f'spaces.s{scene}.monster', k)
                self.assertEqual(actor.template, entry['monster_no'])
                self.assertEqual((actor.body.point.scene, actor.body.point.serial), (scene, k))
                self.assertEqual(actor.body.position, entry['position'])
                self.assertEqual(flow.room_scene(pid), scene)
                actor.body.attrs['HP'] = 0
                actor.body.died = 7. + index
                self.assertTrue(flow.record_kill(self.world, inst, actor))
                self.assertFalse(flow.record_kill(self.world, inst, actor))
            flow.pump(self.world, inst, 7. + index)
            self.assertEqual(flow.room_status()[index], [4, [pid]])
            self.assertEqual(flow.room_exits[index], (self.tw.get(f'spaces.s{scene}.npc', 1),))
        self.assertEqual(flow.gameplay_done, {1})
        self.assertTrue(set(range(20, 30)) <= flow.fired)

    async def clear(self, scene):
        inst = self.build(scene)
        flow = inst.flow
        for step in range(160):
            now = step * 15.
            flow.pump(self.world, inst, now)
            if flow.ended:
                break
            self.assertIsNone(inst.finish_at)
            if flow.gameplay_checks and not flow.room_targets:
                self.assertEqual(flow.quest, 3)
                self.assertNotIn(2, flow.created_traps)
                inst.members_in_space.add(b'player')
                self.assertFalse(flow.select_room(self.world, inst, b'player', True, now))
                self.assertFalse(flow.select_room(self.world, inst, b'other', 1, now))
                self.assertTrue(flow.select_room(self.world, inst, b'player', 1, now))
                self.assertFalse(flow.select_room(self.world, inst, b'player', 2, now))
                self.assertEqual(flow.room_status()[1], [2, [b'player']])
                self.assertEqual(flow.monster_target, {18038: [0, 5]})
            for point in sorted(flow.interactive - flow.used_points):
                if flow.point_event(self.world, point):
                    self.assertTrue(flow.complete_point(self.world, point, now))
            for serial in flow._active_trap_serials():
                if flow.traps[serial].get('type') in (0, 1, None):
                    flow.trigger_trap(self.world, inst, serial, now=now)
            for serial, actor in list(inst.by_serial.items()):
                if serial in flow.killed or actor.body.retired:
                    continue
                actor.body.died = now + 1.
                actor.body.attrs['HP'] = 0
                self.assertTrue(flow.record_kill(self.world, inst, actor))
                await self.manager._settle_boss_death(inst, actor)
                self.assertFalse(flow.record_kill(self.world, inst, actor))
        self.assertTrue(flow.ended, (scene, flow.quest, flow.gaps))
        self.assertFalse(flow.gaps or flow.armed or flow.trap_checks or flow.gameplay_checks
                         or flow.monster_checks or flow.blocked, (scene, flow.gaps))
        self.assertEqual(inst.settled_bosses, set(inst.boss_numbers))
        self.assertEqual(inst.killed_bosses, list(inst.boss_numbers))
        self.assertEqual(flow.events[flow.over_event]['No'], 2)
        self.assertIsNone(inst.finish_at)
        await self.manager.on_flow_over(inst)
        stamp = inst.finish_at
        self.assertIsNotNone(stamp)
        await self.manager.on_flow_over(inst)
        self.assertEqual(inst.finish_at, stamp)
        return inst

    async def test_formal_difficulties_require_real_event_chain_and_all_bosses(self):
        for scene in FIVE + TEN:
            with self.subTest(scene=scene):
                inst = await self.clear(scene)
                flow = inst.flow
                if scene in (2060, 2070):
                    self.assertEqual(flow.gameplay_done, {1})
                    self.assertEqual(flow.room_status()[1][0], 4)
                if scene in (2081, 2082, 2084):
                    self.assertEqual(flow.used_points, {1, 2, 3, 4, 5})
                    self.assertTrue({57, 58, 59, 60, 61, 63, 65} <= flow.fired)
                    self.assertLess(flow.fired_order.index(61), flow.fired_order.index(45))
                if scene == 2126:
                    self.assertTrue({66, 67, 68, 69, 70, 71} <= flow.fired)
                    self.assertFalse({72, 73, 74} & flow.active_walls)
                if scene == 2127:
                    self.assertTrue(set(range(17, 25)) <= flow.killed)
                if scene == 2042:
                    self.assertIn(51, flow.deleted_traps)
                    self.assertNotIn(51, flow.created_traps)
                    self.assertFalse(flow.trigger_trap(self.world, inst, 51, now=5000.))
                if scene == 2085:
                    self.assertTrue({7, 8, 9, 10, 11, 60, 61} <= flow.fired)
                    self.assertNotIn(9, inst.by_serial)

    async def test_either_twin_completes_the_same_encounter_once(self):
        for serial in (2, 3):
            with self.subTest(serial=serial):
                inst = self.build(2127)
                flow = inst.flow
                flow._fire_event(self.world, inst, 80, 0.)
                flow.pump(self.world, inst, 0.)
                self.assertIn(81, flow.armed)
                actor, twin = inst.by_serial[serial], inst.by_serial[5 - serial]
                for mob in (actor, twin):
                    mob.body.target = b'player'
                flow._sync_boss_battle(self.world, inst)
                self.assertEqual(set(flow.boss_battle_keys), {28060, 28061})
                actor.body.died = 1.
                actor.body.attrs['HP'] = 0
                await asyncio.gather(*(self.manager._settle_boss_death(inst, actor) for _ in range(4)))
                flow.pump(self.world, inst, 1.)
                flow.pump(self.world, inst, 2.)
                self.assertIn(68, flow.fired)
                self.assertIn(serial, flow.killed)
                self.assertNotIn(5 - serial, flow.killed)
                self.assertTrue(twin.body.retired)
                self.assertFalse(flow.boss_battle_keys)
                self.assertEqual(inst.killed_bosses, [28060])
                self.assertEqual(inst.settled_bosses, {28060})

    def test_monster_gameplay_requires_actual_actor_and_delay(self):
        inst = self.build(2126)
        f = inst.flow
        f._fire_event(self.world, inst, 6, 0.)
        f.pump(self.world, inst, 1.)
        self.assertIn(7, f.monster_checks)
        self.assertFalse(f.record_kill(self.world, inst, SimpleNamespace(placement=1)))
        f.pump(self.world, inst, 50.)
        self.assertNotIn(69, f.fired)
        boss = inst.by_serial[1]
        boss.body.died = 51.
        f.record_kill(self.world, inst, boss)
        f.pump(self.world, inst, 51.)
        f.pump(self.world, inst, 52.99)
        self.assertNotIn(69, f.fired)
        f.pump(self.world, inst, 53.)
        self.assertIn(69, f.fired)

    def test_title_placement_trigger_and_removal_are_distinct(self):
        inst = self.build(2081)
        flow = inst.flow
        flow._fire_event(self.world, inst, 3, 0.)
        self.assertIn((3, 3), flow.emitted_events)
        self.assertIn(('rpc', 'rpc_instance_create_effect', flow.events[3]['instance_name_anim']),
                      flow.outbox)
        self.assertFalse(flow.complete_point(self.world, 1, 1.))
        self.assertFalse(flow.used_points)
        flow._fire_event(self.world, inst, 71, 1.)
        self.assertFalse(flow.complete_point(self.world, 2, 1.))
        self.assertFalse(flow.used_points)
        self.assertTrue(flow.complete_point(self.world, 1, 1.))
        self.assertFalse(flow.complete_point(self.world, 1, 1.))
        flow.pump(self.world, inst, 1.)
        self.assertIn(23, flow.triggered_traps)
        inst = self.build(2085)
        flow = inst.flow
        actor = flow._station(self.world, inst, 9)
        flow._fire_event(self.world, inst, 61, 0.)
        self.assertNotIn(9, flow.killed)
        self.assertNotIn(actor.guid, inst.monsters)
        self.assertFalse(flow.record_kill(self.world, inst, actor))

    def test_unrecognized_events_do_not_release_successors(self):
        for row in ({'No': 999}, {'No': 42, 'detect_gameplay_id': 198},
                    {'No': 23, 'monsters_id_detected': ()}, {'No': 45, 'check_trap_id': (2,)},
                    {'No': 59, 'monsters_id_detected': ()}, {'No': 45, 'check_trap_id': ()}):
            with self.subTest(row=row):
                events = {1: {'No': 1, 'next_event': (2,)}, 2: dict(row, next_event=(3,)), 3: {'No': 2}}
                f = DungeonFlow(1, events, {}, {}, {}, {}, {}, {}, {}, (), 50, (1, 129))
                inst = SimpleNamespace(space_id=new_id())
                f.start(self.world, inst, 0.)
                f.pump(self.world, inst, 10000.)
                self.assertFalse(f.ended)
                self.assertNotIn(3, f.fired)
                self.assertTrue(f.gaps)
                events[1] = {'No': 1, 'next_event': (3, 2), 'next_event_delay': (1., 2.)}
                f = DungeonFlow(1, events, {}, {}, {}, {}, {}, {}, {}, (), 50, (1, 129))
                inst = SimpleNamespace(space_id=new_id())
                f.start(self.world, inst, 0.)
                self.assertFalse(f.ready_for_clear())
                f.pump(self.world, inst, 10000.)
                self.assertFalse(f.ended)
                self.assertFalse(f.ready_for_clear())


class DungeonShop(unittest.TestCase):
    now = 1798000000

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.state = {'base': {'level': 129}, 'instance_data': {'finished_inst_no': {}, 'save_points': {}}}
        shop_sync.restore(self.state)
        shop.refresh(self.state, self.tw, self.now)
        self.bag = self.state[shop.ROOT]
        self.base = self.state['base']

    def purchase(self, item, count=1):
        return shop.buy(self.state, self.tw, item, count, self.now)

    def test_all_products_and_level_160_refusals_even_on_old_high_level_save(self):
        products = self.tw.rows['fuben_shops_items']
        self.assertEqual(len(products), 204)
        blocked = [n for n, row in products.items() if row.get('level_limit') == 160]
        self.assertEqual(len(blocked), 9)
        self.base.update(fuben_low=100000, fuben_high=100000, fuben_share=100000)
        for item_id in products:
            state = deepcopy(self.state)
            state['base']['fuben_market'] = [item_id]
            if item_id in blocked:
                state['base']['level'] = 160
            before = deepcopy(state)
            err = shop.buy(state, self.tw, item_id, 1, self.now)
            if item_id in blocked:
                self.assertEqual(err, shop.LACK_LEVEL)
            else:
                self.assertIn(err, (shop.OK, shop.LOCKED), item_id)
            if err:
                self.assertEqual(state, before)
            else:
                row = products[item_id]
                wallet = shop_sync.WALLETS[row['currency_no']]
                self.assertEqual(state['base'][wallet], 100000 - row['price'])
                self.assertEqual(state[shop.ROOT][item_id], {'ID': item_id, 'count': 1})
                real, bind = day_play.split_bound(row['stuff_no'], self.tw)
                (_, item), = entries(state[destination(self.tw, real)])
                self.assertEqual((item['No'], item.get('bind', 0), item['wrap_count']), (real, bind, 1))

    def test_cost_limit_weekly_refresh_private_store_and_full_bag(self):
        self.assertEqual(self.purchase(1), shop.LACK_MONEY)
        for arg in (0, -1, True, 0.5, '2'):
            self.assertEqual(self.purchase(1, arg), shop.INVALID)
        self.base['fuben_low'] = 500
        self.state['normal_stuffs_data'] = {'capacity': 0}
        self.assertEqual(self.purchase(1), shop.BAG_FULL)
        self.assertEqual(self.base['fuben_low'], 500)
        self.assertNotIn(1, self.bag)
        del self.state['normal_stuffs_data']
        self.assertEqual(self.purchase(1, 4), shop.OK)
        self.assertEqual(self.purchase(1), shop.LIMIT)
        self.assertEqual(self.base['fuben_low'], 100)
        shop_sync.restore(self.state)
        shop.refresh(self.state, self.tw, self.now + 86400)
        self.assertEqual(self.bag[1]['count'], 4)
        shop.refresh(self.state, self.tw, self.now + 7 * 86400)
        self.assertNotIn(1, self.bag)
        for name, rule in {**shop_sync.ROOTS, **shop_sync.BASE_FIELDS}.items():
            self.assertTrue(rule.allows(View.STORE) and rule.allows(View.OWNER), name)
            self.assertFalse(rule.allows(View.OBSERVER), name)

    def test_recent_completion_adds_quota_and_trial_requires_actual_progress(self):
        row = self.tw.get('fuben_shops_items', 278)
        self.assertEqual(self.bag['level_refresh_week'], 129)
        # Legacy 160+ snapshot uses unlock_* (conditions 2 and 8).
        self.bag['level_refresh_week'] = 160
        finished = self.state['instance_data']['finished_inst_no']
        for stamp in (1, self.now - 7 * 86400, self.now + 1):
            finished[2084] = stamp
            self.assertEqual(shop.quota(self.state, self.tw, row, self.now), 1)
        finished[2084] = self.now - 7 * 86400 + 1
        self.assertEqual(shop.quota(self.state, self.tw, row, self.now), 7)
        self.base['fuben_share'] = 280
        self.assertEqual(self.purchase(278, 7), shop.OK)
        self.assertEqual(self.base['fuben_share'], 0)
        self.assertEqual(self.purchase(278), shop.LIMIT)
        self.base['fuben_low'] = 5000
        self.assertEqual(self.purchase(269), shop.LOCKED)
        self.state['trial'] = {'trial_max_level_data': {0: 99}}
        self.assertEqual(self.purchase(269), shop.LOCKED)
        self.state['trial']['trial_max_level_data'][0] += 1
        self.assertEqual(self.purchase(269), shop.OK)
        shop.refresh(self.state, self.tw, self.now + 7 * 86400)
        self.assertEqual(self.bag['level_refresh_week'], 129)
        self.assertEqual(self.purchase(269), shop.LOCKED)
        self.assertEqual(shop.quota(self.state, self.tw, row, self.now), 1)
        self.bag['jf_level_up_time'] = self.now
        self.state['trial_single'] = {'duanwei': 4, 'trial_week_max_level': 70}
        self.assertEqual(shop.quota(self.state, self.tw, row, self.now), 7)
        self.state['trial_single']['duanwei'] = 9
        self.base['fuben_low'] = 5000
        self.assertEqual(self.purchase(269), shop.OK)

    def test_focus_black_market_and_self_reliant_rewards(self):
        self.assertEqual(shop.attention(self.state, self.tw, [1, 1, 2], 1), shop.OK)
        self.assertEqual(self.bag['focus_items'], {1: 1, 2: 1})
        self.assertEqual(shop.attention(self.state, self.tw, [2], 0), shop.OK)
        self.assertEqual(shop.attention(self.state, self.tw, [121], 1), shop.CANNOT_FOCUS)
        ids = list(self.tw.get('fuben_shops_items_by_type', 2)['items_no'])
        self.assertEqual(shop.attention(self.state, self.tw, ids[:51], 1), shop.FOCUS_LIMIT)
        self.assertEqual(self.bag['focus_items'], {1: 1})
        self.assertEqual(self.purchase(121), shop.LOCKED)
        self.assertEqual(shop.refresh_market(self.state, self.tw, self.now), shop.REFRESH_LACK)
        for scene in (2084, 2082):
            for boss in range(3):
                shop.credit_boss(self.state, self.tw, scene, boss, self.now)
        self.assertEqual((self.base['fuben_low'], self.base['fuben_high']), (1000, 700))
        self.assertEqual(self.state['money_limit_data']['bag'], {56: 700})
        self.assertEqual(shop.refresh_market(self.state, self.tw, self.now, random.Random(42)), shop.OK)
        self.assertEqual(self.base['fuben_low'], 500)
        self.assertEqual(len(set(self.base['fuben_market'])), 8)
        self.assertTrue(all(self.tw.get('fuben_shops_items', n)['shop'] == 3
                            for n in self.base['fuben_market']))
        self.assertEqual(shop.claim(self.state, self.tw, 1300), shop.NEED_TOKEN)
        self.assertEqual(shop.claim(self.state, self.tw, 600), shop.OK)
        self.assertEqual(shop.claim(self.state, self.tw, 600), shop.ALREADY_GET)
        self.assertEqual(self.base['fuben_token_rewards'], [600])
        shop.refresh(self.state, self.tw, self.now + 7 * 86400)
        self.assertEqual(self.base['fuben_token_rewards'], [])
        self.assertEqual(self.state['money_limit_data']['bag'], {})
        self.assertEqual(self.base['fuben_high'], 700)


class ShopTransactions(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_buy_commits_once_flushes_before_reply_and_keeps_bind(self):
        # Compose this branch's fields without mutating the shared schema.
        base = CATALOG.children['base']
        schema = replace(CATALOG, children={
            **CATALOG.children, **shop_sync.ROOTS,
            'base': replace(base, children={**base.children, **shop_sync.BASE_FIELDS})})
        state = {'base': {'level': 129, 'fuben_low': 100}, 'instance_data': {'finished_inst_no': {}}}
        shop_sync.restore(state)
        props = Properties(1, schema, 1, state)
        actor = SimpleNamespace(guid=1, properties=props)
        session = SimpleNamespace(entity=actor, state='IN_GAME')
        owner = SimpleNamespace(actor=actor, session=session, pending=None, lock=asyncio.Lock())
        events = []

        async def change_locked(player, key, mutation):
            self.assertIs(player, owner)
            self.assertTrue(owner.lock.locked())
            await asyncio.sleep(0)
            with props.edit() as draft:
                return mutation(draft)

        async def flush(player):
            events.append(('flush', props.snapshot_root('base', View.OWNER)['fuben_low']))

        async def reply(*args):
            self.assertEqual(events[-1][0], 'flush')
            events.append(args)

        world = SimpleNamespace(players={1: owner}, tw=TwData.load(), change_locked=change_locked,
                                flush_owner=flush)
        db = SimpleNamespace(delivered=mock.AsyncMock())
        session.app = SimpleNamespace(world=world, db=db)
        session.reply = reply
        await asyncio.gather(*(shop_rpc.buy(session, 'rpc_shop_buy', (16, 41, 1)) for _ in range(2)))
        self.assertEqual(events, [('flush', 0), ('rpc_shop_buy', 0, 16, [[41, 1]]),
                                  ('flush', 0), ('rpc_shop_buy', shop.LACK_MONEY, 16, [])])
        stored = props.snapshot(View.STORE)
        self.assertEqual(stored[shop.ROOT][41], {'ID': 41, 'count': 1})
        item, = stored['normal_stuffs_data'].values()
        self.assertEqual((item['No'], item['bind'], item['wrap_count']), (503064, 1, 1))
        self.assertNotIn(shop.ROOT, props.snapshot(View.OBSERVER))
        self.assertNotIn('fuben_low', props.snapshot(View.OBSERVER)['base'])
        await shop_rpc.handle(session, 'rpc_fuben_shop_attention_item', ([1], 1, 1))
        self.assertEqual(events[-1], ('rpc_fuben_shop_attention_item_back', 0, True))
        self.assertEqual(props.snapshot_root(shop.ROOT, View.OWNER)['focus_items'], {1: 1})
        await shop_rpc.handle(session, 'rpc_fuben_shop_try_refresh', ())
        self.assertEqual(events[-1], ('fuben_shop_rpc_back', 'try_refresh', shop.REFRESH_LACK, []))
        await shop_rpc.handle(session, 'fuben_shop_get_fuben_token_reward', (600,))
        self.assertEqual(events[-1], ('fuben_shop_rpc_back', 'get_reward', shop.NEED_TOKEN, []))
        self.assertEqual(db.delivered.await_count, 5)


class RaidPeer(coop.Peer):
    def __init__(self, *args):
        self.space = {}
        super().__init__(*args)

    def _handle(self, method, msg):
        if method == 14:
            key = decode(msg.key)
            key = key.decode() if isinstance(key, bytes) else key
            if msg.HasField('value'):
                self.space[key] = decode(msg.value)
            else:
                self.space.pop(key, None)
        else:
            super()._handle(method, msg)


class RaidProgress:
    """Timer and encounter fixtures shared by both socket regression suites."""

    async def step(self, delay=0):
        self.clock += delay
        await self.mgr.tick(self.clock, time.time())

    @staticmethod
    def kill(actor):
        actor.body.attrs['HP'] = 0
        actor.body.died = time.time()

    async def light_fire(self, inst, serial):
        """Use the actual actor and wait for the channel before the graph can change."""
        player, peer, flow = self.players[0], self.peers[0], inst.flow
        point = flow.interact_points[serial]
        await self.step()  # flush warps queued by the previous fixture pump
        player.actor.body.position = point['position']
        await self.step()
        self.assertEqual(tuple(player.actor.body.position), tuple(point['position']))
        key = f"{point['No']}_{point['state']}"
        change = self.world.tw.get('com_change', key)
        wire, data = await self.interact_actor(peer, key, serial)
        self.assertNotIn(serial, flow.used_points)
        await peer.call('rpc_interactcom_change_state', wire, change['change_state_id'][0],
                        {'way_id': change['change_way_1'][0][0], 'stuff_id': 0})
        self.assertEqual(await peer.wait_rpc('rpc_interactcom_change_state_back'), [0])
        await self.step(change['change_wait_time_1'][0][0])
        self.assertIn(serial, flow.used_points)
        await peer.wait_for(lambda: data['No'] == f"{point['No']}_{change['change_state_id'][0]}".encode())

    async def interact_actor(self, peer, key, serial):
        def found():
            return next(((wire, fields) for kind, wire, fields in peer.scene_objects.values()
                         if kind == b'InteractComEntity' and fields['com_serial_id'] == serial
                         and fields['No'] == key.encode()), None)
        await peer.wait_for(found, desc=f'InteractComEntity {key}/{serial}')
        return found()

    async def reach_boss(self, inst, number):
        """Walk actual placed triggers and defeat preceding waves, never set a quest."""
        flow = inst.flow
        for _ in range(80):
            self.clock += 15
            flow.pump(self.world, inst, self.clock)
            if number in inst.boss_actors:
                return inst.boss_actors[number]
            for point in sorted(flow.interactive - flow.used_points):
                if flow.point_event(self.world, point):
                    await self.light_fire(inst, point)
            for serial in flow._active_trap_serials():
                if flow.traps[serial].get('type') in (0, 1, None):
                    flow.trigger_trap(self.world, inst, serial, now=self.clock)
            for serial, actor in list(inst.by_serial.items()):
                if actor.template not in inst.boss_numbers and serial not in flow.killed:
                    self.kill(actor)
                    flow.record_kill(self.world, inst, actor)
        self.fail((number, flow.quest, flow.gaps))


class RaidSockets(RaidProgress, OfflineTest):
    """Real server, auth, RPC routing and receipts; the clock and HP are controlled."""
    open_peers = coop.DungeonCoop.open_peers
    asyncTearDown = coop.DungeonCoop.asyncTearDown
    stop_loop = coop.DungeonCoop._stop_dungeon_loop
    item_count = coop.DungeonCoop._count_item
    _equip_bag_free = coop.DungeonCoop._equip_bag_free
    _fill_equip_bag = coop.DungeonCoop._fill_equip_bag

    async def asyncSetUp(self):
        names = ('rpc_instance_yesu_wanfa_init', 'rpc_space_wanfa_yesu_get_house_status_back',
                 'rpc_space_wanfa_yesu_enter_house_back', 'rpc_shop_buy',
                 'rpc_interactcom_collect_back',
                 'rpc_interactcom_finish_collect_back', 'rpc_interactcom_get_spaceid_pos_multi_back',
                 'rpc_interactcom_pick_up_back', 'rpc_interactcom_put_down_back',
                 'rpc_interactcom_initiative_operation_back', 'bot_leader_enter',
                 'bot_leader_operation')
        self.enterContext(mock.patch.dict(coop.IDX_MAP, {calculate_rpc_index(n): n for n in names}))
        self.config = replace(self.config, framework=True, catalog_items=True, spaceno=74,
                              share_avatars=True, tick_seconds=0.02, level_cap=None,
                              users=tuple(f'test_user_{i:03d}' for i in range(1, 11)))
        await self.start()
        self.world = self.server.world
        self.mgr = self.world.dungeons

    async def group(self, size, capacity):
        with mock.patch.object(coop, 'Peer', RaidPeer):
            pairs = [await coop.DungeonCoop.new_peer(self, i, level=129)
                     for i in range(size)]
        self.peers, self.players = (list(v) for v in zip(*pairs))
        self.ids = [p.session.entity.wire_id for p in self.players]
        leader = self.peers[0]
        book = self.world.teams
        await leader.call('team_create', capacity)
        await leader.wait_for(lambda: self.ids[0] in book.by_member, desc='team creation')
        self.team = book.by_member[self.ids[0]]
        for peer, pid in zip(self.peers[1:], self.ids[1:]):
            await leader.call('team_invite', pid, self.config.server_id)
            await peer.wait_for(lambda: (self.ids[0], pid) in book.invitations, desc='invitation')
            await peer.call('team_deal_invite', self.ids[0], '0', {})
            await leader.wait_for(lambda: pid in self.team.profiles, desc='new squad member')
        self.assertEqual(self.team.slots[:size], self.ids)
        return leader

    async def enter(self, scene):
        leader = self.peers[0]
        await leader.call('apply_enter_space', scene, b'', {})
        if len(self.peers) > 1:
            await leader.call('apply_enter_space', scene, b'', {})
            votes = await asyncio.gather(*(peer.wait_rpc('rpc_start_fuben_vote', timeout=10)
                                          for peer in self.peers))
            vid = votes[0][0]
            self.assertEqual({v[0] for v in votes}, {vid})
            await asyncio.gather(*(peer.call('rpc_fuben_vote_result', vid, 'a') for peer in self.peers))
            await leader.call('rpc_fuben_vote_result', vid, 'a')
            # Each vote is mirrored to every member before transfers start.
            # Bound that phase by the same TW confirmation window as the server.
            window = self.world.tw.get('fuben_confirm_data', 1)['queren_zhuangtai_chixu_shijian']
            ends = await asyncio.gather(*(peer.wait_rpc('rpc_end_fuben_vote', timeout=window)
                                          for peer in self.peers))
            self.assertEqual(ends, [[vid]] * len(self.peers))
        arrivals = await asyncio.gather(*(peer.wait_rpc('on_teleport_in', timeout=20)
                                          for peer in self.peers))
        self.assertEqual({a[0] for a in arrivals}, {scene})
        await asyncio.gather(*(peer.confirm_arrival() for peer in self.peers))
        await leader.wait_for(lambda: all(not p.pending for p in self.players), timeout=5,
                              desc='all transfers acknowledged')
        await self.stop_loop()
        inst = self.mgr.instance_for_player(self.players[0])
        self.assertIsNotNone(inst)
        self.assertEqual({a[1] for a in arrivals}, {inst.space_id})
        self.assertEqual(self.mgr._present_members(inst), set(self.ids))
        self.assertFalse(self.mgr.pending_votes or self.mgr._player_votes)
        self.assertTrue(all(not p.actor.properties.snapshot_root('votes', View.OWNER)
                            for p in self.players))
        self.clock = time.monotonic()
        return inst

    async def test_2050_query_select_await_each_room_through_real_rpcs(self):
        first = await self.group(2, 5)
        second = self.peers[1]
        await first.call('apply_enter_space', 2084, b'', {})
        self.assertIn(dungeon.ERR_ENTER_SPACE_TEAM_TYPE_ERROR_TUAN,
                      await first.wait_rpc('rpc_enter_space_back'))
        inst = await self.enter(2050)
        flow = inst.flow
        self.players[0].actor.body.position = flow.traps[1]['position']
        await self.step()
        await self.step(4.1)
        self.kill(inst.boss_actors[18027])
        await self.step()
        for peer in self.peers:
            await peer.wait_rpc('rpc_instance_yesu_wanfa_init')
        self.assertEqual(flow.quest, 3)
        self.assertTrue(flow.gameplay_checks)
        await self.step(400)
        self.assertNotIn(2, flow.created_traps)
        chooser = flow.room_chooser()
        await first.call('space_wanfa_yesu_try_enter_house', 1)
        self.assertFalse((await first.wait_rpc('rpc_space_wanfa_yesu_enter_house_back'))[0])
        self.assertFalse(flow.room_members)
        for p in self.players:
            p.actor.body.position = chooser['position']
        await self.step()
        await first.call('space_wanfa_yesu_get_house_status')
        ok, status = await first.wait_rpc('rpc_space_wanfa_yesu_get_house_status_back')
        self.assertTrue(ok)
        self.assertEqual(status, {room: [1, []] for room in range(1, 6)})

        async def choose(peer, room, expected):
            await peer.call('space_wanfa_yesu_try_enter_house', room)
            success, state = await peer.wait_rpc('rpc_space_wanfa_yesu_enter_house_back')
            self.assertEqual(success, expected)
            return state

        await choose(first, 6, False)
        await choose(first, [], False)
        self.assertEqual((await choose(first, 1, True))[1], [2, [self.ids[0]]])
        await self.confirm_room(inst, 0, 1)
        self.assertIsNone(flow.room_scene(self.ids[1]))
        self.assertEqual(second.space['quest_no'], flow.room_chooser_quest())
        self.assertEqual(second.space['monster_target'], {})
        self.assertNotIn('space_events_18', second.space)
        self.assertEqual(first.space['monster_target'], {18038: [0, 5]})
        self.assertEqual(second.space['yesu_select_house_key_ex'][1], [2, [self.ids[0]]])
        await first.call('subspace_back_parent_space')
        room_one = set(flow.room_targets[1])
        self.assertEqual(len(room_one), 5)
        mobs = [inst.by_serial[n] for n in sorted(room_one)]
        self.assertEqual([mob.template for mob in mobs],
                         [v['monster_no'] for v in self.world.tw.rows['spaces.s2051.monster'].values()])
        self.assertEqual(len({tuple(mob.body.position) for mob in mobs}), len(mobs))
        for mob in mobs:
            self.assertIn(mob.guid, self.world.dungeons.candidates_for(self.players[0]))
            self.assertNotIn(mob.guid, self.world.dungeons.candidates_for(self.players[1]))
        await choose(first, 1, True)
        self.assertEqual(self.players[0].actor.body.spaceno, flow.room_options['room1_no'])
        self.assertEqual(flow.room_targets[1], room_one)
        await choose(first, 2, False)
        await choose(second, 1, False)
        for serial in room_one:
            self.kill(inst.by_serial[serial])
        await self.step()
        self.assertNotIn(2, flow.created_traps)  # second player has not chosen
        self.assertEqual(flow.room_exits[1][0]['npc_no'], 407018)
        self.assertTrue({20, 25} <= flow.fired)
        self.assertNotIn(26, flow.fired)
        # A party member uses the NPC locally and can enter their own room,
        # including when a leader request was declined in the parent scene.
        await second.call('bot_leader_start')
        self.assertEqual(await second.wait_rpc('bot_leader_enter'), [b'stop'])
        status = await choose(second, 2, True)
        self.assertEqual(status[1], [4, [self.ids[0]]])
        self.assertEqual(status[2], [2, [self.ids[1]]])
        await self.confirm_room(inst, 1, 2)
        await second.call('bot_leader_start')
        self.assertEqual(await second.wait_rpc('bot_leader_enter'), [b'stop'])
        self.assertFalse(second.seen('bot_leader_operation'))
        room_two = sorted(flow.room_targets[2])
        for serial in room_two[:-1]:
            self.kill(inst.by_serial[serial])
        await self.step(400)
        self.assertNotIn(2, flow.created_traps)
        self.assertEqual(flow.monster_target[18039], [4, 5])
        self.kill(inst.by_serial[room_two[-1]])
        await self.step()
        self.assertEqual(flow.gameplay_done, {1})
        self.assertEqual(set(flow.room_exits), {1, 2})
        self.assertTrue({21, 26} <= flow.fired)
        self.assertFalse({22, 23, 24, 27, 28, 29} & flow.fired)
        self.assertEqual(flow.quest, 5)
        self.assertIn(2, flow.created_traps)
        for peer in self.peers:
            await peer.wait_for(lambda: peer.space.get('quest_no') == 5, desc='night quest completion')
        for i, peer in enumerate(self.peers):
            child = self.players[i].actor.body.spaceno
            await peer.call('subspace_back_parent_space')
            await peer.drain(.05)
            self.assertEqual(self.players[i].actor.body.spaceno, child)  # too far from exit
            self.players[i].actor.body.position = flow.room_exits[i+1][0]['position']
            await peer.call('subspace_back_parent_space')
            dest = await peer.wait_rpc('on_teleport_in')
            self.assertEqual(dest[:3], [inst.spaceno, inst.space_id, list(chooser['position'])])
            await peer.confirm_arrival()
            self.assertIsNone(flow.room_scene(self.ids[i]))
            self.assertEqual(self.players[i].actor.body.spaceno, inst.spaceno)

    async def confirm_room(self, inst, player_index, room):
        peer = self.peers[player_index]
        scene = inst.flow.room_options[f'room{room}_no']
        dest = await peer.wait_rpc('on_teleport_in')
        self.assertEqual(dest[:2], [scene, inst.space_id])
        self.assertEqual(dest[2], list(self.world.tw.get('scene_info', scene)['entrance']))
        await peer.confirm_arrival()
        await self.step()
        self.assertIs(self.mgr.instance_for_player(self.players[player_index]), inst)
        self.assertEqual(peer.space['space_events_18']['No'], inst.flow.events[18]['anim_id'])
        self.assertEqual(peer.space['space_events_101'], 101)
        expected = self.world.tw.rows[f'spaces.s{scene}.monster']
        await peer.wait_for(lambda: len([1 for kind, _, _ in peer.scene_objects.values()
                                        if kind == b'Monster']) == len(expected))
        self.assertEqual({fields['serial_id']: fields['No']
                          for kind, _, fields in peer.scene_objects.values() if kind == b'Monster'},
                         {n: row['monster_no'] for n, row in expected.items()})

    async def test_night_room_reconnect_private_chest_revive_and_explicit_departure(self):
        first = await self.group(2, 5)
        second = self.peers[1]
        inst = await self.enter(2060)
        flow = inst.flow
        self.players[0].actor.body.position = flow.traps[1]['position']
        await self.step()
        await self.step(5)
        self.kill(inst.boss_actors[inst.boss_numbers[0]])
        await self.step()
        for role in self.players:
            role.actor.body.position = flow.room_chooser()['position']
        await self.step()
        for i, peer in enumerate(self.peers):
            await peer.call('space_wanfa_yesu_try_enter_house', i + 1)
            self.assertTrue((await peer.wait_rpc('rpc_space_wanfa_yesu_enter_house_back'))[0])
            await self.confirm_room(inst, i, i + 1)
        room = flow.room_scene(self.ids[0])
        first = await self.rejoin(inst, 0, room=room)
        self.assertNotIn('space_events_18', first.space)
        self.assertNotIn('space_events_101', first.space)
        role = self.players[0]
        self.assertEqual(role.actor.body.spaceno, room)
        self.assertEqual(flow.room_members[1], self.ids[0])
        self.assertFalse(self.mgr._in_copy(inst, SimpleNamespace(
            space_id=None, session=role.session, actor=role.actor)))
        self.assertFalse(self.mgr._in_copy(inst, SimpleNamespace(
            space_id=role.space_id, session=self.players[1].session, actor=role.actor)))
        self.assertEqual(await self.positions(second, room, '89_1'), {'89_1': {}})
        wire, _ = await self.interact_actor(first, '89_1', 1)
        row = self.world.tw.get(f'spaces.s{room}.interactPointStuff', 1)
        role.actor.body.position = row['position']
        await self.step(10)
        await second.call('rpc_interactcom_collect', wire, b'-1')
        self.assertEqual(await second.wait_rpc('rpc_interactcom_collect_back'), [108146])
        before = self.item_count(role, 301738)
        await first.call('rpc_interactcom_collect', wire, b'-1')
        self.assertEqual(await first.wait_rpc('rpc_interactcom_collect_back'), [0])
        await self.step(5)
        self.assertEqual(await first.wait_rpc('rpc_interactcom_finish_collect_back'), [0])
        self.assertEqual(self.item_count(role, 301738), before + 1)

        monster = inst.by_serial[min(flow.room_targets[1])]
        def die(data):
            data['attr']['HP'] = 0
            data['base']['dead_client_info'] = dict(
                is_monster=1, killer=monster.template, killer_id=monster.entity.wire_id)
            return b'die'
        async with role.lock:
            await self.world.change_locked(role, 'night_room_death', die)
            role.combat.dead = True
        await first.call('subspace_back_parent_space')
        await first.call('revive_nearest_place')
        await first.wait_for(lambda: not role.combat.dead, desc='child-room revival')
        self.assertEqual(role.actor.body.spaceno, room)
        self.assertEqual(tuple(role.actor.body.position),
                         tuple(self.world.tw.get('scene_info', room)['entrance']))
        for serial in flow.room_targets[1]:
            self.kill(inst.by_serial[serial])
        await self.step()
        self.assertFalse(flow.gameplay_done)
        # enter() stopped the real clock. Keep the manual tick below as the only
        # maintenance pass: cancelling a restarted loop mid-send aborts the first peer.
        with mock.patch.object(self.mgr, 'ensure_loop'):
            await second.call('apply_quit_space')
            await second.wait_rpc('on_teleport_in', lambda a: a[0] == self.config.spaceno)
            await second.confirm_arrival()
        await self.step()
        self.assertEqual(flow.gameplay_done, {1})
        self.assertTrue(all(inst.by_serial[n].body.retired for n in flow.room_targets[2]))
        self.assertFalse(flow.room_targets[2] & flow.killed)
        await second.call('apply_back_to_fuben_space', inst.spaceno)
        self.assertEqual((await second.wait_rpc('on_teleport_in'))[:2], [inst.spaceno, inst.space_id])
        await second.confirm_arrival()
        self.assertIsNone(flow.room_scene(self.ids[1]))
        role.actor.body.position = flow.room_exits[1][0]['position']
        await first.call('subspace_back_parent_space')
        self.assertEqual((await first.wait_rpc('on_teleport_in'))[:2], [inst.spaceno, inst.space_id])
        await first.confirm_arrival()
        self.assertEqual(role.actor.body.spaceno, inst.spaceno)

    async def positions(self, peer, scene, *keys):
        await peer.call('rpc_interactcom_get_spaceid_pos_multi', scene, list(keys))
        error, info = await peer.wait_rpc('rpc_interactcom_get_spaceid_pos_multi_back')
        self.assertEqual(error, 0)
        return info['data']

    async def test_fire_requires_real_button_owner_and_uninterrupted_channel(self):
        first = await self.group(2, 10)
        second = self.peers[1]
        inst = await self.enter(2081)
        flow = inst.flow
        # Stage the preceding fight in this fixture. Every interaction below
        # uses the receipt and entity streamed to that specific TCP peer.
        boss = await self.reach_boss(inst, inst.boss_numbers[0])
        self.kill(boss)
        await self.step()
        await self.step(3)
        self.assertIn(17, flow.created_traps)
        self.players[0].actor.body.position = flow.traps[17]['position']
        await self.step()
        row = flow.interact_points[1]
        key = f"{row['No']}_{row['state']}"
        actor_id, first_fields = await self.interact_actor(first, key, 1)
        other_id, second_fields = await self.interact_actor(second, key, 1)
        self.assertEqual(actor_id, other_id)
        action = flow.point_event(self.world, 1)
        self.assertEqual(action, row['ai_para'][0])
        target, = flow.events[action]['trigger_trap_id']
        transition = self.world.tw.get('com_change', key)
        state = transition['change_state_id'][0]
        way = transition['change_way_1'][0][0]
        delay = transition['change_wait_time_1'][0][0]

        async def change(peer, code, *, wire=actor_id, stuff=0):
            await peer.call('rpc_interactcom_change_state', wire, state,
                            {'way_id': way, 'stuff_id': stuff})
            self.assertEqual(await peer.wait_rpc('rpc_interactcom_change_state_back'), [code])

        await change(first, 108146)
        for player in self.players:
            player.actor.body.position = row['position']
        await self.step(5)
        self.assertNotIn(target, flow.triggered_traps)
        self.assertFalse(flow.used_points)
        await change(first, 108146, wire=b'wrong')
        await change(first, 123093, stuff=1)
        await change(first, 0)
        await change(second, 123094)
        await second.call('rpc_ic_abandon_change_ent', other_id)
        await change(second, 123094)
        await first.call('rpc_ic_abandon_change_ent', actor_id)
        await self.positions(first, inst.spaceno, key)
        await self.step(delay)
        self.assertFalse(flow.used_points)
        await change(first, 0)
        self.players[0].actor.body.position = flow.traps[17]['position']
        await self.step(delay)
        self.assertFalse(flow.used_points)
        self.players[0].actor.body.position = row['position']
        await change(second, 0)
        await self.step(delay / 2)
        self.assertNotIn(action, flow.fired)
        self.assertNotIn(target, flow.triggered_traps)
        await self.step(delay / 2)
        self.assertIn(action, flow.fired)
        self.assertIn(target, flow.triggered_traps)
        self.assertEqual(flow.used_points, {1})
        lit = f"{row['No']}_{state}"
        for peer, fields in ((first, first_fields), (second, second_fields)):
            await peer.wait_for(lambda: fields['No'] == lit.encode(), desc='lit fire')
        await change(first, 108146)
        await self.step(1)
        self.assertEqual(flow.fired_order.count(action), 1)
        self.assertIn(62, flow.fired)
        self.assertIn(65, flow.trap_checks)
        buff, = self.world.tw.get('components', lit)['buff']
        for player in self.players:
            self.assertIn(buff, player.combat.effects)
            player.actor.body.position = flow.traps[17]['position']
        await self.step()
        self.assertTrue(all(buff not in p.combat.effects for p in self.players))

    async def test_toxic_mist_only_hurts_players_in_the_active_area(self):
        peer = await self.group(2, 5)
        inst = await self.enter(2085)
        flow = inst.flow
        row = flow.interact_points[3]
        key = f"{row['No']}_{row['state']}"
        role, other = self.players
        role.actor.body.position = row['position']
        await self.step(5)
        self.assertEqual(await self.positions(peer, inst.spaceno, key), {key: {}})
        # Unit fixture for the authored INTER_PUT. Time, movement and damage
        # follow the same per-player tick used by the full encounter.
        self.assertTrue(flow._fire_event(self.world, inst, 41, self.clock))
        await self.step()
        source, _ = await self.interact_actor(peer, key, 3)
        await self.step()
        buff, = self.world.tw.get('components', key)['buff']
        self.assertIn(buff, role.combat.effects)
        self.assertNotIn(buff, other.combat.effects)
        effect = self.world.tw.get('buffs', f'{buff}_1')
        duration, delta = effect['timer_add_HP']

        def hp():
            return role.actor.properties.snapshot_root('attr', View.OWNER)['HP']

        before = hp()
        await self.step(duration / 2)
        self.assertEqual(hp(), before)
        await self.step(duration / 2)
        self.assertEqual(hp(), before + delta)
        role.actor.body.position = inst.entrance
        await self.step(duration)
        self.assertNotIn(buff, role.combat.effects)
        self.assertEqual(hp(), before + delta)
        # Keep the lethal pulse isolated from nearby spider attacks.
        self.assertEqual(effect['can_cause_death'], 1)
        async with role.lock:
            def vulnerable(state):
                state['attr']['HP'] = -delta
                return b'one_pulse_remaining'
            receipt = await self.world.change_locked(role, 'mist_fixture', vulnerable)
            await self.world.app.db.delivered(receipt)
            role.actor.body.position = row['position']
            await dungeon_interactions.tick_locked(self.world, inst, role, self.clock)
            await dungeon_interactions.tick_locked(self.world, inst, role, self.clock + duration)
        self.assertTrue(role.combat.dead)
        self.assertEqual(hp(), 0)
        death = role.actor.properties.snapshot_root('base', View.STORE)['dead_client_info']
        self.assertEqual(death['killer_id'], source)
        self.assertEqual(death['player_name'], self.world.tw.get('components', key)['state_name'])
        self.assertNotIn('killer', death)
        await peer.call('revive_nearest_place')
        await peer.wait_for(lambda: not role.combat.dead, desc='revive after toxic mist')
        self.assertGreater(hp(), 0)

    async def test_chest_has_one_channel_one_winner_and_durable_drop(self):
        first = await self.group(2, 5)
        second = self.peers[1]
        inst = await self.enter(2085)
        flow = inst.flow
        row = flow.interact_points[1]
        key = f"{row['No']}_{row['state']}"
        number = self.world.tw.get('components', key)['reward_no'][0]
        group, limit = kill_rewards.daily_group(self.world.tw, number)
        reward = self.world.tw.get('rewards', number)['random_stuff_list'][0]
        self.assertEqual(limit, 2)
        actor_id, _ = await self.interact_actor(first, key, 1)
        self.assertEqual((await self.interact_actor(second, key, 1))[0], actor_id)
        positions = await self.positions(first, inst.spaceno, key, '15502_1', '101_1')
        self.assertEqual(positions['101_1'], {})
        self.assertEqual(list(positions[key].values()), [[list(row['position'])]])
        self.assertEqual(await self.positions(first, 2051, key), {key: {}})

        async def collect(peer, code, tool=b'-1'):
            await peer.call('rpc_interactcom_collect', actor_id, tool)
            self.assertEqual(await peer.wait_rpc('rpc_interactcom_collect_back'), [code])

        def count(player):
            saved = player.actor.properties.snapshot_root(kill_rewards.ROOT, View.STORE)
            return saved['num_map'].get(kill_rewards.COUNTERS + group, 0)

        await collect(first, 108146)  # visible at the entrance, too far away
        for player in self.players:
            player.actor.body.position = row['position']
        await self.step(10)
        await collect(first, 109306, b'invalid')
        await collect(first, 0)
        await first.call('rpc_abandon_collect')
        await self.positions(first, inst.spaceno, key)  # drain earlier commands
        await self.step(6)
        self.assertFalse(flow.point_actions)
        self.assertEqual(count(self.players[0]), 0)
        before = {n: self.item_count(self.players[0], n) for n, _, _ in reward}
        await collect(first, 0)
        await collect(second, 109304)
        await first.call('rpc_ahead_finish_collect', actor_id)
        self.assertEqual(await first.wait_rpc('rpc_interactcom_finish_collect_back'), [109306])
        await self.step(4)
        self.assertEqual(count(self.players[0]), 0)
        await self.step(1)
        self.assertEqual(await first.wait_rpc('rpc_interactcom_finish_collect_back'), [0])
        self.assertEqual([count(p) for p in self.players], [1, 0])
        self.assertEqual(sum(self.item_count(self.players[0], n) - before[n] == amount
                             for n, amount, _ in reward), 1)
        await collect(second, 108146)
        await collect(first, 108146)
        for peer in self.peers:
            await peer.wait_for(lambda: all(wire != actor_id for _, wire, _ in peer.scene_objects.values()),
                                desc='shared chest removed')
            self.assertEqual(await self.positions(peer, inst.spaceno, key), {key: {}})
        self.assertEqual([count(p) for p in self.players], [1, 0])

    async def test_toy_pick_up_drop_cancel_and_use_are_owner_scoped(self):
        first = await self.group(2, 5)
        second = self.peers[1]
        inst = await self.enter(2050)
        row = inst.flow.interact_points[1]
        key = f"{row['No']}_{row['state']}"
        way, = self.world.tw.get('components', key)['operation_index']
        for player in self.players:
            player.actor.body.position = row['position']
        await self.step(5)
        wire, _ = await self.interact_actor(first, key, 1)

        async def pickup(peer, code):
            await peer.call('rpc_interactcom_pick_up', wire)
            self.assertEqual(await peer.wait_rpc('rpc_interactcom_pick_up_back'), [code])

        async def use(peer, code):
            await peer.call('rpc_interactcom_farm_initiative_operation', wire, way, 0)
            self.assertEqual(await peer.wait_rpc('rpc_interactcom_initiative_operation_back'),
                             [code, {'way_id': way}])

        await use(first, 123093)
        await pickup(first, 0)
        self.assertEqual(first.props['interactcom']['pick_up_id'], wire)
        await pickup(second, 108148)
        await use(second, 123093)
        await first.call('rpc_interactcom_put_down', list(row['position']), 0., 0, 0)
        self.assertEqual(await first.wait_rpc('rpc_interactcom_put_down_back'), [0])
        self.assertFalse(first.props['interactcom']['pick_up_id'])
        await self.step()
        await self.interact_actor(second, key, 1)
        await pickup(second, 0)
        await use(second, 0)
        await second.call('rpc_interactcom_farm_abandon_initiative_operation', wire)
        await self.positions(second, inst.spaceno, key)
        await self.step(9)
        self.assertFalse(inst.flow.point_actions)
        self.assertEqual(second.props['interactcom']['pick_up_id'], wire)
        await use(second, 0)
        await second.call('rpc_interactcom_add_interact_finish_buff', way)
        await self.positions(second, inst.spaceno, key)
        await self.step(7)
        self.assertTrue(inst.flow.point_actions)
        await self.step(1)
        await second.wait_for(lambda: not second.props['interactcom']['pick_up_id'])
        self.assertFalse(inst.flow.point_holds)
        self.assertEqual(await self.positions(second, inst.spaceno, key), {key: {}})
        self.assertFalse(second.has_rpc('rpc_interactcom_initiative_operation_back'))

    async def rejoin(self, inst, index, *, room=None):
        peer, old = self.peers[index], self.players[index]
        # Server._serve finishes logout and the home-position save after the
        # socket closes. Wait for that task without cancelling it on timeout.
        session_task = self.server._sessions[old.session]
        await peer.close()
        self.open_peers.remove(peer)
        await asyncio.wait_for(asyncio.shield(session_task), timeout=10)
        self.assertNotIn(old.actor.guid, self.world.players)
        self.assertNotIn(old.session, self.server._sessions)
        self.assertNotIn(old.session.char.id, self.server.space.occupants)
        raw = await self.client().__aenter__()
        avatars = await raw.login(self.config.users[index])
        await raw.enter(avatars[0]['id'])
        peer = RaidPeer(raw, raw.properties)
        self.open_peers.append(peer)
        self.peers[index] = peer
        player = self.players[index] = self.world.players[raw.entity.guid]
        self.assertNotEqual(player.actor.guid, old.actor.guid)
        await peer.wait_for(lambda: inst.spaceno in peer.props.get('space_data', {}).get('fuben_info', {}),
                            desc='return panel at login')
        self.assertNotIn('quest_no', peer.space)
        self.assertEqual(player.actor.body.spaceno, self.config.spaceno)
        self.assertEqual(inst.member_guids[self.ids[index]], player.actor.guid)
        await peer.call('apply_back_to_fuben_space', inst.space_id)
        transfer = await peer.wait_rpc('on_teleport_in')
        self.assertEqual(transfer[:2], [room or inst.spaceno, inst.space_id])
        await peer.confirm_arrival()
        await peer.wait_for(lambda: peer.space.get('quest_no') == inst.flow.quest and not player.pending,
                            desc='quest snapshot upon return')
        self.assertIs(self.mgr.instance_for_player(player), inst)
        if room:
            self.assertEqual(transfer[2], list(self.world.tw.get('scene_info', room)['entrance']))
            self.assertTrue(peer.space['monster_target'])
            return peer
        self.assertEqual(peer.space['monster_target'], inst.flow.monster_target)
        self.assertEqual(peer.space['trap_target'], inst.flow.trap_target)
        self.assertIn(67, inst.flow.fired)
        self.assertNotIn('space_events_67', peer.space)  # never replay boss rewards
        self.assertEqual(tuple(inst.flow.checkpoint['pos']), tuple(peer.teleports[-1][2]))
        return peer

    async def test_ten_player_voting_squad_order_leader_checkpoint_reconnect_and_roll(self):
        leader = await self.group(10, 10)
        await leader.call('apply_enter_space', 2042, b'', {})
        self.assertIn(dungeon.ERR_ENTER_SPACE_TEAM_TYPE_ERROR_XIAODUI,
                      await leader.wait_rpc('rpc_enter_space_back'))
        await self.peers[1].call('rpc_instance_set_team_reward_mode', 1, 2084, [])
        self.assertEqual((await self.peers[1].wait_rpc('rpc_instance_team_reward_mode_notify'))[1], 104632)
        await leader.call('rpc_instance_set_team_reward_mode', 1, 2084, [])
        self.assertEqual(await leader.wait_rpc('rpc_instance_team_reward_mode_notify'),
                         [b'set_mode', 0, {'mode': 1, 'spaceno': 2084, 'pids': []}])
        inst = await self.enter(2084)
        self.assertEqual(len(self.mgr.instances), 1)
        self.assertEqual(inst.slots, tuple(self.ids))
        # Each roster change checkpoints the team projection before its wire
        # acknowledgement. Wait for both operations, like the roster sync below.
        from hjyy.services.team_contract import EVENT, OK, Event
        await leader.call('team_change_member_pos', 1, 7)
        swapped = await leader.wait_rpc(EVENT, lambda a: a[0] == Event.SWAP, timeout=10)
        self.assertEqual(swapped[1], OK)
        await leader.call('team_change_leader', self.ids[6])
        changed = await leader.wait_rpc(EVENT, lambda a: a[0] == Event.LEADER, timeout=10)
        self.assertEqual(changed[1:], [OK, {'pid': self.ids[6]}])
        self.assertEqual(self.team.leader, self.ids[6])
        await self.step()
        self.assertEqual(inst.leader_pid, self.ids[6])
        self.assertEqual((inst.slots[1], inst.slots[7]), (self.ids[7], self.ids[1]))

        def synchronized():
            for player in self.players:
                team = player.actor.properties.snapshot_root('team', View.OWNER)
                if team['leader_id'] != inst.leader_pid or team['members'] != list(inst.slots):
                    return False
            return True

        await leader.wait_for(synchronized, timeout=10, desc='both squads synchronized')
        boss = await self.reach_boss(inst, 28014)
        self.kill(boss)
        await asyncio.gather(*(self.mgr._settle_boss_death(inst, boss) for _ in range(10)))
        await self.mgr._advance_flow(inst, self.clock, time.time())
        self.assertEqual(inst.killed_bosses, [28014])
        self.assertEqual(inst.flow.checkpoint['save_point_no'], 10)
        self.assertEqual(inst.flow.checkpoint['pos'], list(self.world.tw.get('spaces.s2084.navipoint', 72)['position']))
        for player in self.players:
            state = player.actor.properties
            self.assertEqual(state.snapshot_root('drop_ascrip_data', View.STORE)['num_map'][208401], 1)
            if shop.ROOT in state.schema.children:
                self.assertEqual(state.snapshot_root('base', View.OWNER)['fuben_high'], 125)
            save = state.snapshot_root('instance_data', View.OWNER)['save_points'][2084]
            self.assertEqual(save, inst.flow.checkpoint)
            self.assertEqual(self.item_count(player, 302003), 3)
            self.assertNotIn(37, state.snapshot_root('day_play', View.OWNER)['play_times'])
        self.assertGreater(len(inst.active_rolls), 8)
        roll = next(r for r in inst.active_rolls.values() if r.stuff_no == 359001)
        other = next(r for r in inst.active_rolls.values() if r is not roll)
        self.assertCountEqual(roll.vote_pids, self.ids)
        for peer in self.peers:
            await peer.wait_rpc('rpc_start_roll_stuff', lambda args: args == [roll.vote_id])
        await self.peers[-1].call('rpc_roll_vote_result', other.vote_id, 'b')
        await self.peers[-1].wait_rpc('rpc_roll_stuff_point', lambda a: a[0] == other.vote_id)
        rejoined = await self.rejoin(inst, 9)
        await rejoined.wait_rpc('rpc_start_roll_stuff', lambda a: a == [roll.vote_id])
        for peer in (leader, rejoined):
            times = peer.props['space_data']['fuben_times'][2084]
            self.assertEqual((times[28014], times[28015], times['fuben_times']), (1, 0, 0))
            self.assertNotIn(208401, times)
        self.assertFalse(rejoined.has_rpc('rpc_start_roll_stuff', lambda a: a == [other.vote_id]))
        offers = self.players[-1].actor.properties.snapshot_root('roll_votes', View.OWNER)
        self.assertEqual(offers[other.vote_id]['votes'][self.ids[-1]]['vote_type'], 'b')
        self.assertEqual(offers[roll.vote_id]['ts'], int(roll.started_at))
        before = [self.item_count(p, roll.stuff_no) for p in self.players]
        await asyncio.gather(*(peer.call('rpc_roll_vote_result', roll.vote_id, 'g' if i == 9 else 'b')
                               for i, peer in enumerate(self.peers)))
        await rejoined.call('rpc_roll_vote_result', roll.vote_id, 'b')
        results = await asyncio.gather(*(p.wait_rpc('rpc_notify_vote_result',
                                                    lambda a: a[0][1] == roll.vote_id, timeout=10)
                                         for p in self.peers))
        self.assertEqual({r[0][0] for r in results}, {self.ids[9]})
        self.assertTrue(all(r == results[0] for r in results))
        self.assertGreaterEqual(results[0][0][2], 1)
        await asyncio.gather(*(self.mgr._settle_roll(inst, roll, timeout=True) for _ in range(4)))
        self.assertEqual([self.item_count(p, roll.stuff_no) - n for p, n in zip(self.players, before)],
                         [0] * 9 + [roll.count])
        self.assertNotIn(roll.vote_id, inst.active_rolls)
        for player in self.players:
            self.assertNotIn(roll.vote_id, player.actor.properties.snapshot_root('roll_votes', View.OWNER))

        # Simultaneous timeouts and duplicate callbacks for the remaining
        # stacks must take exactly one property commit per squad member.
        pending = list(inst.active_rolls.values())
        self.assertGreater(len(pending), 1)
        with mock.patch.object(self.mgr, '_mutate_locked', wraps=self.mgr._mutate_locked) as writes:
            await asyncio.gather(*(self.mgr._settle_rolls(inst, pending, timeout=True) for _ in range(3)))
        self.assertEqual(writes.await_count, 10)
        self.assertFalse(inst.active_rolls)
        for player, peer in zip(self.players, self.peers):
            self.assertFalse(player.actor.properties.snapshot_root('roll_votes', View.OWNER))
            await peer.wait_rpc('rpc_roll_stuff_timeout', lambda a: a[0] == other.vote_id)
            await peer.wait_rpc('rpc_notify_vote_result', lambda a: a == [[b'', other.vote_id, 0]])

        # Actual server-side revive and clear for all ten, including an old
        # lifetime marker and someone already at today's activity cap.
        for player in self.players:
            async with player.lock:
                def die(state):
                    state['attr']['HP'] = 0
                    state['base']['dead_client_info'] = {
                        'is_monster': 1, 'killer': boss.template, 'killer_id': boss.entity.wire_id}
                    return b'die'
                await self.world.change_locked(player, 'die_after_28014', die)
                player.combat.dead = True
        await self.mgr._reset_wipe(inst)
        for player in self.players:
            self.assertFalse(player.combat.dead)
            self.assertEqual(player.actor.body.position, tuple(inst.flow.checkpoint['pos']))
            self.assertEqual(player.actor.properties.snapshot_root('instance_data', View.STORE)['deaths'], 1)

        async with self.players[1].lock:
            def previous(state):
                state['instance_data']['finished_inst_no'][2084] = 1
                for _ in range(3):
                    day_play.credit(state, self.world.tw, 37, time.time())
                return b'previous'
            await self.world.change_locked(self.players[1], 'legacy_clear', previous)
        await self.clear_remaining(inst, 505041, previous=1)

    async def clear_remaining(self, inst, first_item, *, previous=None):
        before = int(time.time())
        for number in inst.boss_numbers:
            if number in inst.settled_bosses:
                continue
            boss = await self.reach_boss(inst, number)
            self.kill(boss)
            await asyncio.gather(self.mgr._settle_boss_death(inst, boss),
                                 self.mgr._settle_boss_death(inst, boss))
            await self.mgr._advance_flow(inst, self.clock, time.time())
        for _ in range(60):
            if inst.finish_at is not None:
                break
            self.clock += 15
            await self.mgr._advance_flow(inst, self.clock, time.time())
        self.assertTrue(inst.flow.ready_for_clear(), (inst.flow.quest, inst.flow.gaps))
        self.assertIsNotNone(inst.finish_at)
        self.assertEqual(inst.killed_bosses, list(inst.boss_numbers))
        await asyncio.gather(*(self.mgr._finish_dungeon(inst) for _ in range(3)))
        after = int(time.time())
        for index, (peer, player) in enumerate(zip(self.peers, self.players)):
            await peer.wait_rpc('rpc_instance_get_email_reward', lambda a: a == [inst.spaceno])
            self.assertFalse(peer.has_rpc('rpc_instance_get_email_reward'))
            props = player.actor.properties
            finished = props.snapshot_root('instance_data', View.STORE)['finished_inst_no']
            self.assertLessEqual(before, finished[inst.spaceno])
            self.assertLessEqual(finished[inst.spaceno], after)
            self.assertEqual(self.item_count(player, first_item), 0 if index == previous else 1)
            day = props.snapshot_root('day_play', View.STORE)
            self.assertEqual(day['play_liveness'][37], 60 if index == previous else 20)
            for name in ('play_times', 'play_times_weekly', 'total_play_times'):
                self.assertEqual(day[name][37], 4 if index == previous else 1)
        self.assertFalse(inst.clear_pending)
        self.assertEqual(inst.rewarded_once, set(self.ids))

    async def test_five_man_clear_drives_activity_and_first_bonus(self):
        await self.group(5, 5)
        inst = await self.enter(2085)
        await self.mgr._finish_dungeon(inst)
        self.assertIsNone(inst.finish_at)
        await self.clear_remaining(inst, 505103)
        props = self.players[0].actor.properties
        # Also run through the shared mall route when merged with live.py.
        if shop.ROOT in props.schema.children:
            self.assertEqual(props.snapshot_root('base', View.OWNER)['fuben_low'], 875)
            await self.peers[0].call('rpc_shop_buy', 16, 41, 1)
            self.assertEqual(await self.peers[0].wait_rpc('rpc_shop_buy'), [0, 16, [[41, 1]]])
            self.assertEqual(props.snapshot_root('base', View.STORE)['fuben_low'], 775)
            self.assertEqual(props.snapshot_root(shop.ROOT, View.STORE)[41]['count'], 1)
            self.assertEqual(self.item_count(self.players[0], 503064), 1)

    async def test_personal_mail_failure_rolls_back_drop_counter_and_reuses_draw(self):
        await self.group(1, 5)
        inst = await self.enter(2040)
        player = self.players[0]
        await self._fill_equip_bag(player)
        boss = await self.reach_boss(inst, 18017)
        self.kill(boss)
        key = f'dungeon:{inst.space_id.hex()}:{player.session.char.id.hex()}:drop_18017'
        def mail_count(db):
            return db.execute('SELECT count(*) FROM character_emails WHERE idempotency_key=?',
                              (key,)).fetchone()[0]
        def count():
            return player.actor.properties.snapshot_root('drop_ascrip_data', View.STORE)[
                'num_map'].get(18017, 0)
        before = count()
        with mock.patch.object(self.mgr, '_reward_payload',
                               return_value={'stuffs': [[101170, 1]]}) as draw, \
                mock.patch.object(dungeon, 'draw_team_items', return_value=[]):
            with mock.patch('hjyy.services.piaomiaolu.post_mail',
                            side_effect=sqlite3.OperationalError('test mail unavailable')):
                with self.assertRaises(sqlite3.OperationalError):
                    await self.mgr._settle_boss_death(inst, boss)
            self.assertEqual(count(), before)
            self.assertEqual(await self.server.db.chat(mail_count), 0)
            self.assertNotIn(18017, inst.settled_bosses)
            await asyncio.gather(*(self.mgr._settle_boss_death(inst, boss) for _ in range(3)))
            draw.assert_called_once()
        self.assertEqual(await self.server.db.chat(mail_count), 1)
        self.assertEqual(count(), before + 1)
        self.assertFalse(inst.payouts)
        self.assertEqual(inst.killed_bosses, [18017])

    async def test_failed_raid_roll_retry_holds_choices_and_cannot_pay_twice(self):
        await self.group(2, 5)
        inst = await self.enter(2040)
        winner = self.players[0]
        rs = await self.mgr.start_roll(inst, 18017, 302003, 1, self.ids)
        rs.choices.update({self.ids[0]: ('n', 61), self.ids[1]: ('g', 90)})
        before = self.item_count(winner, 302003)
        grant = self.mgr._grant_with_mail
        async def cancel_after_commit(*args, **kwargs):
            await grant(*args, **kwargs)
            raise asyncio.CancelledError
        with mock.patch.object(self.mgr, '_grant_with_mail', cancel_after_commit):
            with self.assertRaises(asyncio.CancelledError):
                await self.mgr._settle_roll(inst, rs)
        self.assertFalse(rs.settled)
        self.assertEqual(rs.choices[self.ids[0]], ('n', 61))
        self.assertEqual(self.item_count(winner, 302003), before + 1)
        with mock.patch.object(self.mgr, '_online_player', return_value=None), \
                mock.patch.object(self.mgr, '_send_dungeon_mail') as post:
            await self.mgr._settle_roll(inst, rs, timeout=True)
            post.assert_not_called()
        self.assertNotIn(rs.vote_id, inst.active_rolls)
        self.assertEqual(self.item_count(winner, 302003), before + 1)

    async def test_delayed_vote_cannot_move_another_group_or_take_over_a_copy(self):
        leader = await self.group(2, 5)
        member = self.peers[1]
        await leader.call('apply_enter_space', 2042, b'foreign', {})
        self.assertEqual((await leader.wait_rpc('rpc_enter_space_back'))[:2], [2042, 10400])
        for scene in (2042, 2085):
            await leader.call('apply_enter_space', scene, b'', {})
            vid, = await leader.wait_rpc('rpc_start_fuben_vote')
            self.assertEqual(await member.wait_rpc('rpc_start_fuben_vote'), [vid])
            if scene == 2042:
                old = vid
        await member.call('rpc_fuben_vote_result', vid, 'a')
        for peer in self.peers:
            await peer.wait_rpc('on_teleport_in')
            await peer.confirm_arrival()
        inst = self.mgr.instance_for_player(self.players[1])
        await leader.call('apply_quit_space')
        await leader.wait_rpc('on_teleport_in')
        await leader.confirm_arrival()
        await member.call('rpc_fuben_vote_result', old, 'a')
        self.assertEqual((await leader.wait_rpc('rpc_enter_space_back'))[:2], [2042, 10426])
        self.assertEqual(len(self.mgr.instances), 1)
        self.assertIs(self.mgr.instance_for_player(self.players[1]), inst)
        self.assertIsNone(self.mgr.instance_for_player(self.players[0]))
        self.assertFalse(self.mgr.pending_votes or self.mgr._player_votes)

    async def test_temporary_exit_return_then_permanent_exit_transfers_leadership(self):
        leader = await self.group(2, 5)
        inst = await self.enter(2042)
        await leader.call('apply_quit_space')
        await leader.wait_rpc('on_teleport_in', lambda a: a[0] == 74)
        await leader.confirm_arrival()
        await leader.wait_for(lambda: 2042 in leader.props.get('space_data', {}).get('fuben_info', {}),
                              desc='temporary return panel')
        self.assertEqual(self.team.leader, self.ids[0])
        self.assertIn(self.ids[0], inst.departed)
        await leader.call('apply_back_to_fuben_space', 2042)
        await leader.wait_rpc('on_teleport_in', lambda a: a[1] == inst.space_id)
        await leader.confirm_arrival()
        self.assertIs(self.mgr.instance_for_player(self.players[0]), inst)
        await leader.call('apply_exit_from_team_dungeon')
        await leader.wait_rpc('on_teleport_in', lambda a: a[0] == 74)
        await leader.confirm_arrival()
        await leader.wait_for(lambda: self.ids[0] not in self.world.teams.by_member,
                              desc='permanent exit removes membership')
        self.assertNotIn(self.ids[0], inst.members)
        self.assertEqual(inst.leader_pid, self.ids[1])
        self.assertNotIn(2042, leader.props.get('space_data', {}).get('fuben_info', {}))
        await leader.call('apply_back_to_fuben_space', inst.space_id)
        await leader.call('apply_enter_space', 2042, b'', {})
        self.assertIn(dungeon.ERR_ENTER_SPACE_OF_NOT_IN_TEAM, await leader.wait_rpc('rpc_enter_space_back'))
        self.assertEqual(self.players[0].actor.body.spaceno, 74)
        self.assertIs(self.mgr.instance_for_player(self.players[1]), inst)
