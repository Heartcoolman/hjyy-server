"""TW 63.1.1.79 server-only draft. Catalog geometry and owner-bound pulses."""
import math
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.services import battle_effects, battle_fields, battle_hits, battle_range
from hjyy.sync.schema import View
from tests.unit import test_p12_combat_dungeon as harness


def setUpModule():
    harness.setUpModule()


class Contracts(harness.Case):
    cast_field = harness.Magic.cast_field

    async def test_every_school_keeps_the_door_pose_inside_the_client_walls(self):
        tw = harness.TW
        rows = tw.rows['dummy_npcs'].values()
        self.assertEqual({row['instance'] for row in rows}, set(tw.get('dummy_stat_spaces', 1)['spaces']))
        for row in rows:
            with self.subTest(school=row['school']):
                player = await self.make(row['school'], row['school'])
                door = tw.get(f"spaces.s{row['scene']}.npc", row['NPC_no'])
                body = player.actor.body
                body.spaceno, body.position, body.yaw = row['scene'], door['position'], door['orientation']
                scene = row['instance']
                self.assertEqual(tw.get('scene_info', scene)['no_move_transfer'], 1)
                self.assertTrue(await self.manager.dummy.intercept(
                    player.session, 'apply_enter_space', (scene, b'', {})))
                room = self.manager.dummy.instance_for_player(player)
                self.assertIsNotNone(room)
                self.assertEqual((body.position, body.yaw), (door['position'], door['orientation']))
                mob, = room.monsters.values()
                self.assertEqual(mob.template, row['monster'])
                self.assertLess(math.dist(body.position, mob.body.position), 15)  # DummyStatService:44
                self.assertEqual(mob.body.position, tw.get(f'spaces.s{scene}.monster', 1)['position'])

    async def test_only_caster_effects_can_ignore_the_attack_radius(self):
        p, peer = await self.roster(school=4)
        mob = self.boss(self.instance((p, peer), 2040))
        cast = await self.begin(p, mob, 405)
        tw, target = harness.TW, mob.entity.wire_id
        point = tw.get('hit_points', '405_1_40501')
        x, y, z = mob.body.position
        distance = (cast.row['attack_distance_horizontal'] + cast.row['find_distance_horizontal']) / 2
        p.actor.body.position = x + distance, y, z
        self.assertFalse(battle_range.in_reach(tw, p.actor, mob, cast.row))
        self.assertTrue(battle_range.self_buff_point(cast.row, point))
        for skill in (504, 511):
            self.assertTrue(battle_range.self_buff_point(tw.get('skill', f'{skill}_1'),
                                                         tw.get('hit_points', f'{skill}_1_{skill}01')))
        hostile = tw.get('hit_points', '133_1_13303')
        self.assertFalse(battle_range.self_buff_point(cast.row, hostile))
        self.assertFalse(battle_range.self_buff_point(cast.row, tw.get('hit_points', '401_1_40101')))
        packet = (cast.tid + 1, [405, point['sid'].encode(), list(mob.body.position), cast.yaw,
                                 [[target]], target], {})
        hp, effects = mob.body.attrs['HP'], mob.body.effects.copy()
        async with p.lock:
            p.actor.body.position = x + cast.row['find_distance_horizontal'], y, z
            self.assertEqual(await battle_hits.report(self.world, p, packet, self.world.now), 'hit_out_of_reach')
            p.actor.body.position = x + distance, y, z
            self.assertIsNone(await battle_hits.report(self.world, p, packet, self.world.now))
            self.assertEqual(await battle_hits.report(self.world, p, packet, self.world.now), 'invalid_hit_point')
        self.assertIn(103, p.combat.effects)
        self.assertEqual((mob.body.attrs['HP'], mob.body.effects), (hp, effects))

    async def test_shockwave_uses_its_own_sphere_not_the_selection(self):
        p, peer = await self.roster(school=1)
        inst = self.instance((p, peer), 2040)
        mob = self.boss(inst)
        cast = await self.begin(p, mob, 131)
        point = harness.TW.get('hit_points', '131_1_13101')
        self.assertFalse(battle_range.self_buff_point(cast.row, point))
        radius = point['radius'] + battle_range.collision_radius(harness.TW, p.actor)
        x, y, z = p.actor.body.position
        self.nearby(p, peer)
        eid = harness.pid(peer)
        for offset, expected in ((radius / 2, [peer.actor]), (2 * radius, 'hit_outside_area')):
            peer.actor.body.position = x + offset, y, z
            self.assertEqual(battle_hits._targets(self.world, p, cast, point, [[eid]], eid), expected)

    def create(self, player, data):
        return battle_fields.create(self.world, player, data, self.world.now)

    def child(self, player, uid, target, trail):
        zone = self.manager.fields.by_owner[harness.pid(player)][uid].zone
        return [uid, zone.row['cs_no'][0], 1, harness.pid(player), uid, 0, list(zone.center),
                b'', target, trail, b'create_0', b'', b'', b'', b'']

    async def launch(self, school, skill, number):
        player, peer = await self.roster(school=school)
        inst = self.instance((player, peer), 2040)
        mob, neighbor = (inst.flow._station(self.world, inst, i) for i in (31, 30))
        cast = await self.begin(player, mob, skill)
        player.view.members[neighbor.guid] = SimpleNamespace(actor=neighbor)
        data = [b'', number, 1, b'', b'', b'', b'', b'', cast.target, b'',
                b'create_1', cast.yaw, list(player.actor.body.position), skill, b'']
        self.assertIsNone(self.create(player, data))
        self.assertFalse(player.combat.fields)
        group = self.manager.fields.by_owner[harness.pid(player)]
        uid, = group
        return player, peer, mob, neighbor, group, uid

    async def test_child_requires_owner_parent_target_and_unused_creation(self):
        p, peer, mob, other, group, uid = await self.launch(4, 423, 423001)
        data = self.child(p, uid, mob.entity.wire_id, [])
        self.assertEqual(self.create(peer, data), 'invalid_magic_parent')
        for index, replacement in ((0, harness.pid(p)), (3, harness.pid(peer)), (4, mob.entity.wire_id),
                                   (8, other.entity.wire_id), (9, [mob.entity.wire_id]),
                                   (10, b'hit_0'), (13, 423)):
            with self.subTest(index=index):
                forged = data.copy()
                forged[index] = replacement
                self.assertIsNotNone(self.create(p, forged))
                self.assertFalse(p.combat.fields)
        self.assertIsNone(self.create(p, data))
        data[10] = b'create_1'
        self.assertEqual(self.create(p, data), 'duplicate_magic_field')
        zone, = p.combat.fields
        self.assertEqual(zone.row['use_skill_num'], 408)
        self.assertEqual(zone.cast.row['id'], 423)
        self.assertEqual(zone.target_id, mob.entity.wire_id)
        self.assertEqual(len(group), 2)
        p.view.epoch += 1
        self.assertEqual(self.create(p, data), 'inactive_magic_parent')

    async def test_unmarked_wudang_target_cannot_bounce(self):
        p, _, mob, other, group, uid = await self.launch(4, 423, 423001)
        self.assertIsNone(self.create(p, self.child(p, uid, mob.entity.wire_id, [])))
        zone, = p.combat.fields
        child = next(eid for eid in group if eid != uid)
        self.world.now += zone.timers[0] + .001
        async with p.lock:
            await battle_fields.tick(self.world, p, self.world.now)
        data = self.child(p, child, other.entity.wire_id, [mob.entity.wire_id])
        self.assertEqual(self.create(p, data), 'invalid_magic_target')
        marker = zone.row['buff_status'][0]
        battle_effects.apply(mob.body.effects, harness.TW, marker, self.world.now,
                             mob.body.point.scene, battle=True)
        self.assertIsNone(self.create(p, data))

    async def test_second_school_chain_tracks_actual_hits_and_never_splashes(self):
        p, _, mob, other, group, uid = await self.launch(6, 604, 604001)
        target, next_target = mob.entity.wire_id, other.entity.wire_id
        before = mob.body.attrs['HP'], other.body.attrs['HP']
        self.assertIsNone(self.create(p, self.child(p, uid, target, [])))
        child = next(eid for eid in group if eid != uid)
        bounce = self.child(p, child, next_target, [target])
        self.assertEqual(self.create(p, bounce), 'invalid_magic_target')
        self.world.now += group[child].zone.timers[0] + .001
        async with p.lock:
            await battle_fields.tick(self.world, p, self.world.now)
        self.assertLess(mob.body.attrs['HP'], before[0])
        self.assertEqual(other.body.attrs['HP'], before[1])
        self.assertEqual(self.create(p, self.child(p, child, target, [target])), 'invalid_magic_target')
        self.assertIsNone(self.create(p, bounce))
        motor = next(eid for eid in group if eid not in (uid, child))
        props = group[motor].entity.properties.snapshot(View.OWNER)
        self.assertEqual((props['circle_ids'], props['creator_id']), ([target], child))
        self.assertEqual(self.create(p, self.child(p, motor, next_target, [])), 'invalid_magic_target')
        self.assertIsNone(self.create(p, self.child(p, motor, next_target, [target])))
        hp = mob.body.attrs['HP']
        self.world.now += group[child].zone.timers[0] + .001
        async with p.lock:
            await battle_fields.tick(self.world, p, self.world.now)
        self.assertEqual(mob.body.attrs['HP'], hp)
        self.assertLess(other.body.attrs['HP'], before[1])

    async def test_field_change_uses_the_same_identity_exactly_twice(self):
        p, _, mob, zone, uid = await self.cast_field(4, 424, 424001)
        delay, number = zone.row['self_change_no']
        row = harness.TW.get('magic_fields', f'{number}_1')
        self.assertEqual(zone.timers, (zone.row['interval_list'][0], delay + row['interval_list'][0]))
        data = [uid, number, list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        self.world.now = zone.start + zone.timers[0] + .001
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_0', data))
        self.assertEqual(zone.index, 0)
        before = mob.body.attrs['HP']
        self.world.now = zone.start + zone.timers[-1] + .001
        async with p.lock:
            await battle_fields.tick(self.world, p, self.world.now)
        after = mob.body.attrs['HP']
        self.assertLess(after, before)
        self.assertEqual(len(zone.receipts), 2)
        self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_0', [uid, zone.row['no'], *data[2:]]))
        self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_1', data))
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_2', data))
        self.assertEqual(mob.body.attrs['HP'], after)

    async def test_one_report_cannot_fire_every_overdue_timer(self):
        p, _, mob, zone, uid = await self.cast_field(4, 421, 421001)
        x, y, z = zone.center
        reach = zone.row['radius'] + battle_range.collision_radius(harness.TW, mob)
        # MFCore passes type=5 into Target.find_hit_entities. Height alone
        # can put a target outside the sphere despite zero XZ separation.
        mob.body.position = x, y + reach + .1, z
        self.assertFalse(battle_fields._inside(self.world, zone, mob))
        mob.body.position = zone.center
        self.world.now = zone.start + zone.timers[2] + .001
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_0', data))
        self.assertEqual(zone.index, 1)
        hp = mob.body.attrs['HP']
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_0', data))
        self.assertEqual(mob.body.attrs['HP'], hp)
        async with p.lock:
            await battle_fields.tick(self.world, p, self.world.now)
        self.assertEqual((zone.index, len(zone.receipts)), (3, 2))
        hp = mob.body.attrs['HP']
        for token in (b'hit_1', b'hit_2'):
            self.assertTrue(await self.rpc(p, 'mf_hit', token, data))
        self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_3', data))
        self.assertEqual(mob.body.attrs['HP'], hp)

    async def test_rejection_logs_distinguish_timing_forgery_expiry_and_replay(self):
        p, _, mob, zone, uid = await self.cast_field(3, 320, 320001)
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        with patch.object(p.session, 'log') as log:
            self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_0', data))
            self.assertFalse(await self.rpc(p, 'mf_hit', b'finish_0', data))
            self.world.now += zone.timers[0] + .001
            self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
            self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_0', data))
            self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_0', data))
            self.assertFalse(await self.rpc(p, 'mf_hit', b'hit_1', data))
            self.world.now = zone.start + zone.row['lifetime']
            self.manager.field_candidates(p)
            self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
            self.assertFalse(await self.rpc(p, 'mf_finish', [b'private', b'finish_0', list(zone.center)]))
        errors = [c.kwargs for c in log.call_args_list if c.kwargs.get('event') == 'p12_combat_dungeon_rejected']
        self.assertEqual([r['reason'] for r in errors],
                         ['pulse_not_due', 'invalid_hit_sequence', 'nonempty_pulse', 'replayed_hit_sequence',
                          'duplicate_pulse', 'expired_field', 'unknown_field'])
        self.assertTrue(all(r['field_no'] == zone.row['no'] for r in errors[:-1]))
        self.assertNotIn('field_no', errors[-1])
        self.assertTrue(all(isinstance(v, (str, int)) for r in errors for v in r.values()))
        self.assertNotIn('private', repr(errors))
