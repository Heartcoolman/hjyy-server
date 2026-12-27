"""TW placement and entity contract checks, independent of playthroughs."""
from itertools import count
from types import SimpleNamespace
import unittest

from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import dungeon, dungeon_actors, dungeon_flow
from hjyy.services.tw_data import TwData
from hjyy.sync.schema import View


class DungeonActors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        ids, codec = count(1), IdCodec('base64')
        app = SimpleNamespace(codec=codec, entity=lambda kind, raw: Entity(kind, codec.wire(raw), next(ids)))
        self.world = SimpleNamespace(tw=self.tw, app=app, players={})
        self.manager = dungeon.DungeonManager(self.world)

    def instance(self, scene):
        row = self.tw.get('scene_info', scene)
        reward = self.tw.get('fuben_rewards', scene)
        inst = dungeon.DungeonInstance(
            self.world.app.codec.wire(new_id()), scene, new_id(), 'team', 0, row['duration'],
            row['entrance'], row.get('orientation', 0), reward['boss_no'],
            reward['boss_bonus_individual'], reward['boss_bonus_team'], reward.get('one_time_bonus', 0),
            self.tw.get('instance_guide', scene)['hard_level'], dungeon.period_limit(row),
            row['monster_level_min_max'][0])
        inst.flow = dungeon_flow.DungeonFlow.for_instance(self.world, inst)
        return inst

    def test_all_initial_npcs_respect_client_local_ownership_and_pinned_poses(self):
        initial = owned = created = 0
        for scene in sorted(dungeon.SUPPORTED_SPACENOS):
            with self.subTest(scene=scene):
                inst = self.instance(scene)
                points = inst.flow.npcs
                first = list(inst.objects.parent(self.world, inst.flow))
                again = list(inst.objects.parent(self.world, inst.flow))
                self.assertEqual([a.guid for a in first], [a.guid for a in again])
                for serial, row in points.items():
                    actor = inst.objects.npcs.get(serial)
                    if not row['is_loaded']:
                        self.assertIsNone(actor)
                        continue
                    initial += 1
                    if dungeon_actors.client_owns_npc(self.tw, row):
                        self.assertIsNone(actor)
                        owned += 1
                        continue
                    created += 1
                    npc = self.tw.get('npcs', row['npc_no'])
                    self.assertEqual(actor.entity.kind,
                                     'BattleNpc' if npc.get('is_battle_type') == 1 else 'Npc')
                    props = actor.properties.snapshot(View.OBSERVER)
                    self.assertEqual((props['No'], props['serial_id']), (row['npc_no'], serial))
                    self.assertEqual(actor.pose, (*row['position'], row['orientation']))
        self.assertEqual((initial, owned, created), (238, 25, 213))

    def test_all_parent_put_remove_and_effect_only_traps(self):
        put_count = 0
        for scene in sorted(dungeon.SUPPORTED_SPACENOS):
            inst = self.instance(scene)
            flow = inst.flow
            tuple(inst.objects.parent(self.world, flow))
            for event, row in flow.events.items():
                kind = row['No']
                if row.get('effective_scene') or kind not in (dungeon_flow.NPC_PUT, dungeon_flow.NPC_REMOVE):
                    continue
                with self.subTest(scene=scene, event=event):
                    flow._apply_action(self.world, inst, event, row, kind, 0.)
                    tuple(inst.objects.parent(self.world, flow))
                    for serial in row.get('npc_put', ()):
                        put_count += 1
                        self.assertEqual(inst.objects.npcs[serial].template, flow.npcs[serial]['npc_no'])
                    for serial in row.get('npc_removed', ()):
                        self.assertNotIn(serial, inst.objects.npcs)
            self.assertEqual(set(inst.objects.traps),
                             {n for n in flow._active_trap_serials() if flow.traps[n].get('effect_id')
                              or flow.traps[n].get('chuansong_effect')})
            for serial, actor in inst.objects.traps.items():
                self.assertEqual(actor.entity.kind, 'HeightTrapEntity')
                self.assertEqual(actor.properties.snapshot(View.OBSERVER), {'No': serial})
                self.assertEqual(actor.body.position, flow.traps[serial]['position'])
        self.assertEqual(put_count, 81)

    def test_event_remove_stops_aggro_and_does_not_credit_a_death(self):
        inst = self.instance(2085)
        flow = inst.flow
        event = next(k for k, v in flow.events.items() if v['No'] == dungeon_flow.MONSTER_REMOVE)
        row = flow.events[event]
        serial = row['monster_id_removed'][0]
        actor = flow._station(self.world, inst, serial)
        flow._apply_action(self.world, inst, event, row, row['No'], 0.)
        self.assertNotIn(actor, self.manager.private_monster_pool(inst))
        self.assertTrue(actor.body.retired)
        self.assertIsNone(actor.body.died)
        self.assertNotIn(serial, flow.killed)

    def test_unregistered_or_live_actor_cannot_win_an_encounter(self):
        inst = self.instance(2127)
        for serial in (2, 3):
            with self.subTest(serial=serial):
                boss, siblings = dungeon_flow.boss_encounter(inst.flow, serial)
                self.assertEqual(boss, inst.flow.events[68]['corresponding_boss_id'])
                self.assertEqual(set(siblings), set(inst.flow.events[81]['monsters_id_detected']) - {serial})
                actor = inst.flow._station(self.world, inst, serial)
                self.manager.notify_monster_dead(inst, actor)
                self.assertNotIn(serial, inst.flow.killed)
        self.assertFalse(inst.settled_bosses)

    def test_shared_summon_uses_the_same_hit_point_in_all_difficulties(self):
        point = self.tw.get('hit_points', '307110_1_30711001')
        for scene in (2050, 2060, 2070):
            with self.subTest(scene=scene):
                inst = self.instance(scene)
                boss = inst.flow._station(self.world, inst, 1)
                avatar = self.world.app.entity('Avatar', new_id())
                target = SimpleNamespace(actor=SimpleNamespace(body=boss.body, guid=avatar.guid))
                adds = dungeon.summon_boss_wave(self.world, inst, boss, point, target)
                self.assertEqual([m.template for m in adds], [point['csw_no']] * point['csw_number'])
                self.assertTrue(all(m.placement not in inst.by_serial for m in adds))
                self.assertFalse(dungeon.summon_boss_wave(self.world, inst, boss, point, target))
