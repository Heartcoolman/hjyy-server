"""TW 63.1.1.79 server-only draft. Real TCP peers and disposable SQLite."""
import math
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import battle_fields
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as engine
from tests.integration.lv129_support import Loopback


class Combat(Loopback):
    cast = engine.Realtime.cast
    cue = engine.Realtime.cue
    end = engine.Realtime.end
    packet = engine.Realtime.packet
    damage = engine.Realtime.damage
    encounter = engine.Realtime.encounter
    records = engine.Realtime.records
    pause_ticks = engine.Realtime.pause_ticks

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'rpc_sync', 'rpc_dummy_stat_end'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5

    def assert_realtime(self, *expected):
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing']
        self.assertTrue(set(expected).issubset(r['rpc_name'] for r in rows))
        self.assertTrue(all(r['commit_ms'] == 0 for r in rows))
        self.assertFalse((self.config.runtime / 'logs/errors.log').read_text())

    async def test_doorway_to_damage_and_both_results_without_repositioning(self):
        row = self.tw.get('dummy_npcs', 8052)
        peer, p = await self.new_peer(0, school=row['school'], level=89)
        # Wave 1 P5500, the last confirmed position before both entries.
        await self.arrive(peer, p, row['scene'], (130.02418518066406, 33.93117141723633, 64.9254150390625))
        home, yaw = p.actor.body.position, p.actor.body.yaw
        peer.take('on_teleport_in')
        await peer.call('apply_enter_space', row['instance'], b'',
                        dict(call_from_client=True, not_has_map_change=True))
        await self.acknowledge_transfer([peer], [p])
        self.assertEqual(p.actor.body.spaceno, 811)
        self.assertLess(math.dist(peer.raw.xyz, home), .001)
        self.assertAlmostEqual(peer.raw.yaw, yaw, places=5)
        manager = self.world.p11_team
        room = manager.dummy.instance_for_player(p)
        mob, = room.monsters.values()
        self.assertEqual(mob.template, row['monster'])
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        now = manager.clock()
        manager.clock = lambda: now
        for seconds, mode, skill, point in ((60, 1, 401, 40101), (0, 0, 422, 42201)):
            self.assertEqual(await self.rpc(peer, 'rpc_dummy_stat_start', seconds, mode,
                                            back='rpc_dummy_stat_start'), [0, seconds])
            before = mob.body.attrs['HP']
            await self.damage(peer, p, mob, skill, point)
            await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[skill])
            await self.end(peer, p, skill)
            dealt = before - mob.body.attrs['HP']
            await peer.wait_for(lambda: peer.props['dummy_stat_data']['sum_damage'] == dealt)
            live = peer.props['dummy_stat_data']
            self.assertEqual(live['skill_data'][skill]['sum_damage'], dealt)
            self.assertEqual(live['cnt_hit'], 1)
            if seconds:
                now = room.stat['ts_end']
            else:
                await peer.call('rpc_dummy_stat_stop_manual')
            code, result = await self.read_event(peer, 'rpc_dummy_stat_end')
            self.assertEqual((code, result['sum_damage'], result['cnt_hit']), (0, dealt, 1))
            self.assertEqual(result['rank_damage'], 1 if seconds else -1)
        await peer.call('apply_quit_space')
        await self.acknowledge_transfer([peer], [p])
        self.assertEqual(p.actor.body.spaceno, row['scene'])
        self.assertLess(math.dist(peer.raw.xyz, home), .001)
        self.assertFalse(manager.dummy.rooms)
        self.assertNotIn(mob.guid, p.view.members)
        self.assert_realtime('combat_skill_begin', 'combat_hit')

    async def test_self_cue_motor_child_and_single_pulse(self):
        peer, p, mob = await self.encounter(0, 4)
        await self.pause_ticks(p)
        target = mob.entity.wire_id
        skill = self.tw.get('skill', '405_1')
        x, y, z = mob.body.position
        offset = (skill['find_distance_horizontal'] + skill['attack_distance_horizontal']) / 2
        await self.move_to(p, (x + offset, y, z))
        before = mob.body.attrs['HP']
        await self.cast(peer, p, 405, target)
        await self.cue(peer, p, 405, b'405_1_40501', target)
        await peer.wait_for(lambda: 40501 in p.combat.cast.points)
        self.assertIn(103, p.combat.effects)
        self.assertEqual(before, mob.body.attrs['HP'])
        await self.end(peer, p, 405)
        await self.cast(peer, p, 423, target)
        await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[423])
        await peer.call('combat_magic_field', [b'', 423001, 1, b'', b'', b'', b'', b'', target, b'',
                                              b'create_1', p.actor.body.yaw, list(p.actor.body.position), 423, b''])
        group = self.world.p11_team.fields.by_owner[p.actor.entity.wire_id]

        async def entity(number):
            def fields():
                return [(uid, props) for kind, uid, props in peer.scene_objects.values()
                        if kind == b'MagicFieldEntity' and props['No'] == number]
            await peer.wait_for(fields, desc=f'field {number}')
            return fields()[0]

        parent, _ = await entity(423001)
        self.assertEqual(group[parent].zone.center, p.actor.body.position)
        self.assertNotEqual(group[parent].zone.center, mob.body.position)
        number, = group[parent].zone.row['cs_no']
        child = [parent, number, 1, p.actor.entity.wire_id, parent, 0, list(mob.body.position),
                 b'', target, [], b'create_0', b'', b'', b'', b'']
        await peer.call('combat_magic_field', child)
        uid, props = await entity(number)
        self.assertEqual((props['creator_id'], props['target_id'], props['skill_id']), (parent, target, 423))
        zone = group[uid].zone
        now = zone.start + zone.timers[0] + .001
        self.world.p11_team.clock = lambda: now
        data = [uid, number, list(zone.center), zone.yaw, [[target]], {}]
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            await self.keyword_call(peer, 'mf_hit', a=b'hit_0', d=data)
            await peer.wait_for(lambda: group[uid].acknowledged == 1)
            after = mob.body.attrs['HP']
            self.assertLess(after, before)
            await peer.wait_for(lambda: peer.scene_objects[mob.guid][2]['attr']['HP'] == after)
            await self.keyword_call(peer, 'mf_hit', a=b'hit_1', d=data)
            await peer.call('mf_hit_none', uid, [])
            await peer.wait_for(lambda: len(self.rejections()) == 2)
        self.assertEqual(mob.body.attrs['HP'], after)
        self.assertEqual([r['reason'] for r in self.rejections()], ['duplicate_pulse'] * 2)
        self.assertTrue(all(r['field_no'] == number and r['skill'] == 423 for r in self.rejections()))
        self.assertFalse(any(r['event'] == 'combat_cue_rejected' for r in self.records('protocol')))
        self.assert_realtime('combat_hit', 'combat_magic_field', 'mf_hit', 'mf_hit_none')

    def rejections(self):
        return [r for r in self.records('protocol') if r['event'] == 'p12_combat_dungeon_rejected']

    async def test_late_hit_and_miss_consume_two_distinct_elapsed_timers(self):
        peer, p, mob = await self.encounter(0, 4)
        await self.pause_ticks(p)
        target = mob.entity.wire_id
        await self.cast(peer, p, 421, target)
        await peer.call('combat_magic_field', [b'', 421001, 1, b'', b'', b'', b'', b'', target, b'',
                                              b'create_1', p.actor.body.yaw, list(p.actor.body.position), 421, b''])
        await peer.wait_for(lambda: p.combat.fields)
        zone, = p.combat.fields
        group = self.world.p11_team.fields.by_owner[p.actor.entity.wire_id]
        uid, = group
        self.world.p11_team.clock = lambda: now
        before = mob.body.attrs['HP']
        async with p.lock:
            now = zone.start + zone.timers[0] + .001
            await battle_fields.tick(self.world, p, now)
            hp = mob.body.attrs['HP']
            self.assertLess(hp, before)
            data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[target]], {}]
            mob.body.position = self.tw.get('scene_info', 5)['entrance']
            now = zone.start + zone.timers[1] + .001
            await battle_fields.tick(self.world, p, now)
        await self.keyword_call(peer, 'mf_hit', a=b'hit_0', d=data)
        await peer.call('mf_hit_none', uid, [p.actor.entity.wire_id])
        await peer.wait_for(lambda: group[uid].acknowledged == 2)
        self.assertFalse(zone.receipts)
        self.assertEqual(mob.body.attrs['HP'], hp)
        self.assertFalse(self.rejections())
        self.assert_realtime('mf_hit', 'mf_hit_none')
