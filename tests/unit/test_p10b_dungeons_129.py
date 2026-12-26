"""TW 63.1.1.79 formal difficulty acceptance. Private synthetic players only."""
from itertools import count
from types import SimpleNamespace
import unittest

from hjyy.entities.base import Entity
from hjyy.services import dungeon
from hjyy.services.dungeon_flow import DungeonFlow
from hjyy.services.tw_data import TwData


FIVE = (2042, 2060, 2070, 2090, 2091, 2092, 2085)
TEN = (2081, 2082, 2084, 2126, 2127)


class FormalFlows(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        ids = count(1)
        app = SimpleNamespace(entity=lambda name, raw: Entity(name, raw, next(ids)))
        self.world = SimpleNamespace(tw=self.tw, app=app, players={})
        self.manager = dungeon.DungeonManager(self.world)

    def build(self, scene):
        rewards = self.tw.get('fuben_rewards', scene)
        guide = self.tw.get('instance_guide', scene)
        info = self.tw.get('scene_info', scene)
        inst = dungeon.DungeonInstance(
            b'private', scene, b'team', 'test', 0., 7200., info['entrance'], 0.,
            tuple(rewards['boss_no']), tuple(rewards['boss_bonus_individual']),
            tuple(rewards['boss_bonus_team']), rewards.get('one_time_bonus', 0),
            guide.get('hard_level', 0), dungeon.period_limit(info), 129,
        )
        inst.flow = DungeonFlow.for_instance(self.world, inst)
        inst.flow.start(self.world, inst, 0.)
        self.manager._build_monsters(inst)
        return inst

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
                flow.use_points(flow.interact_points[point]['position'], now)
            for serial in flow._active_trap_serials():
                if flow.traps[serial].get('type') in (0, 1, None):
                    flow.trigger_trap(self.world, inst, serial, now=now)
            for serial, actor in list(inst.by_serial.items()):
                if serial in flow.killed:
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
        pos = flow.interact_points[1]['position']
        flow.use_points(pos, 1.)
        self.assertFalse(flow.used_points)
        flow._fire_event(self.world, inst, 71, 1.)
        flow.use_points(inst.entrance, 1.)
        self.assertFalse(flow.used_points)
        flow.use_points(pos, 1.)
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
                    {'No': 23, 'monsters_id_detected': ()}, {'No': 45, 'check_trap_id': (2,)}):
            with self.subTest(row=row):
                events = {1: {'No': 1, 'next_event': (2,)}, 2: dict(row, next_event=(3,)), 3: {'No': 2}}
                f = DungeonFlow(1, events, {}, {}, {}, {}, {}, {}, {}, (), 50, (1, 129))
                f.start(self.world, SimpleNamespace(), 0.)
                f.pump(self.world, SimpleNamespace(), 10000.)
                self.assertFalse(f.ended)
                self.assertNotIn(3, f.fired)
                self.assertTrue(f.gaps)
