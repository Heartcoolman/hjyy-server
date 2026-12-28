"""TW packets over a temporary local session, including persistent death and revival."""
import asyncio
import time
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.monsters import refresh
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import apply_area_updates, read_area_fields, read_prop
from .world_case import WorldCase, transfer_for_test


class Battle(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def rpc(self, client, name, *args):
        await client.call(self.server.rpc_catalog.get(name).index, *args)

    async def event(self, client, name, number=None):
        before = []
        async with asyncio.timeout(4):
            while True:
                kind, msg = await client.receive({4: pb.EntityInfo, 8: pb.AoiInfo, 9: pb.AoiGuid,
                                                  10: pb.AoiProp, 11: pb.AreaMessage,
                                                  12: pb.AreaCreateEntityMsg})
                if kind == 11:
                    data = read_prop(msg.param)
                    if msg.method.md5 in (b'sync_by_id', b'rpc_sync'):
                        self.assertIsInstance(data[-1], list)
                        self.assertEqual(len(data[-1]), 1)
                        data[-1] = data[-1][0]  # SyncBase.__do_sync passes this to the worker.
                    if msg.method.md5 == name.encode() and (number is None or data[-2] == number):
                        return before, msg.id, data
                before.append((kind, msg))

    async def visit(self, client, command, scene, serial):
        await self.admin.execute(f'@{command} {scene} {serial}')
        if self.world.tw.get('scene_info', scene)['space_type'] == 1:
            await transfer_for_test(self.world, self.world.players[client.entity.guid], scene)
        else:
            await self.admin.execute(f'@map {scene}', guid=client.entity.guid)
        self.assertEqual(await client.transferred(), scene)
        await self.arrived(client)
        await self.admin.execute(f'@tp {command}:{serial}', guid=client.entity.guid)
        await client.correction()
        await client.expect(9, pb.AoiGuid)
        return await client.expect(12, pb.AreaCreateEntityMsg)

    async def begin(self, client, skill, tid, target):
        await self.rpc(client, 'combat_skill_begin',
                       [client.yaw, list(client.xyz), b'', 0, target, b'', 0, 1, skill, tid, [], b'', []])
        _, _, data = await self.event(client, 'rpc_combat_skill_begin_succ')
        self.assertEqual(data, [dict(skill_tid=tid)])

    async def hit(self, client, skill, tid, key, target):
        await self.rpc(client, 'combat_hit', tid + 1,
                       [skill, key, list(client.xyz), client.yaw, [[target]], target],
                       dict(client_hit_ts=0, discard_entities_data=[]))

    async def magic(self, client, skill, number, target):
        # MFCreateNetInfo.serialize fills omitted slots with an empty string.
        await self.rpc(client, 'combat_magic_field',
                       [b'', number, 1, b'', b'', b'', b'', b'', target, b'',
                        b'create_1', client.yaw, list(client.xyz), skill, b''])

    @staticmethod
    def has_hp(before, guid, amount):
        for kind, msg in before:
            if kind == 10 and msg.guid == guid:
                for item in msg.props:
                    if item.name.svalue == b'HP' and item.value.ivalue == amount:
                        return True
                    if item.name.svalue == b'attr' and read_area_fields([item])['attr']['HP'] == amount:
                        return True
        return False

    async def test_kill_with_verified_hitpoint_reject_replays_and_refresh(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            created = await self.visit(a, 'reservation', 5, 10006)
            mob = self.world.monsters[(5, -10006)]
            self.assertEqual(read_area_fields(created.props.props)['attr'], dict(HP=12, HP_MAX=12))
            await self.begin(a, 101, 1, created.id)
            await self.hit(a, 101, 2, 10101, created.id)  # foreign sequence
            await self.hit(a, 101, 1, 10201, created.id)  # another combo
            await self.hit(a, 101, 1, 10101, a.entity.id)  # PvE cannot damage the player
            await a.time_sync()
            self.assertEqual(mob.body.attrs['HP'], 12)
            with patch('hjyy.services.formula.random.random', return_value=.5):
                await self.hit(a, 101, 1, b'101_1_10101', created.id)
                before, source, data = await self.event(a, 'sync_by_id', 9)
            self.assertEqual(source, a.entity.id)
            self.assertTrue(self.has_hp(before, created.guid, 0))
            attacker, _, (attack, records) = data
            self.assertEqual(attacker, a.entity.id)
            self.assertEqual(attack[:3], [101, b'101_1_10101', attacker])
            (behit, arbiter), = records
            self.assertEqual((behit[0], arbiter), (created.id, [0, []]))
            self.assertGreaterEqual(behit[4], 12)
            _, source, data = await self.event(a, 'rpc_sync', 10)
            self.assertEqual((source, data), (created.id, [10, [attack, behit]]))
            self.assertIsNotNone(mob.body.died)
            await self.hit(a, 101, 1, 10101, created.id)
            await a.time_sync()
            self.assertEqual(player.combat.cast.points, {10101})
            async with player.lock:
                refresh(self.world, mob.body.died + mob.body.point.corpse_time)
            self.assertEqual((await a.expect(4, pb.EntityInfo)).id, created.id)
            self.assertEqual(list((await a.expect(9, pb.AoiGuid)).remove), [created.guid])
            async with player.lock:
                refresh(self.world, mob.body.died + mob.body.point.refresh)
            await a.expect(9, pb.AoiGuid)
            replacement = await a.expect(12, pb.AreaCreateEntityMsg)
            self.assertNotEqual(replacement.id, created.id)
            self.assertEqual(read_area_fields(replacement.props.props)['attr']['HP'], 12)

    async def die(self, a, tid, created):
        await self.begin(a, 101, tid, created.id)
        await self.hit(a, 101, tid, 10101, created.id)
        before, source, data = await self.event(a, 'sync_by_id', 10)
        self.assertTrue(self.has_hp(before, a.entity.guid, 0))
        # First defeat inserts a map. A subsequent defeat repopulates the
        # cleared map. Both deliver the display text before the Die event.
        wire = {'base': {'dead_client_info': {}}}
        for kind, msg in before:
            if kind == 10 and msg.guid == a.entity.guid:
                apply_area_updates(wire, [p for p in msg.props if p.path and p.path[0].svalue == b'base'])
        self.assertEqual(wire['base']['dead_client_info'], dict(
            is_monster=1, killer=self.world.tw.get('monsters_show', 3061)['name'].encode(),
            killer_id=created.id))
        self.assertEqual((source, data[:2]), (a.entity.id, [a.entity.id, 10]))
        (attack, behit), leave, fushen = data[2]
        self.assertEqual((attack[:3], behit[0], leave),
                         ([306101, b'306101_1_30610101', created.id], a.entity.id, 0))
        # FushenDeadInfo.create_from_list reads all three slots before OPEN_DEAD_UI.
        baby_id, pos, yaw = fushen
        self.assertEqual((baby_id, pos, yaw), (b'', b'', b''))
        owner = self.world.players[a.entity.guid]
        document = owner.actor.properties.snapshot(View.STORE)
        self.assertEqual(document['attr']['HP'], 0)
        self.assertEqual(document['base']['dead_client_info'],
                         dict(killer=3061, is_monster=1, killer_id=created.id))
        self.assertTrue(owner.combat.dead)

    async def test_monster_attack_death_inplace_consumes_once_and_nearest_after_relogin(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            created = await self.visit(a, 'monster', 2104, 1)
            await self.die(a, 1, created)
            self.assertEqual(set(player.combat.effects), {30321})
            await self.rpc(a, 'revive_inplace')
            _, _, error = await self.event(a, 'revive_error')
            self.assertEqual(error, [b'revive_inplace', 10301, {}])
            self.assertTrue(player.combat.dead)
            await self.admin.execute('@add 328001 1', guid=player.actor.guid)
            await self.rpc(a, 'revive_inplace')
            before, _, data = await self.event(a, 'sync_by_id', 11)
            document = player.actor.properties.snapshot(View.STORE)
            attr = document['attr']
            self.assertTrue(self.has_hp(before, a.entity.guid, attr['HP_MAX'] * 80 // 100))
            self.assertEqual(data[2], dict(pos=list(a.xyz), yaw=a.yaw))
            self.assertEqual(attr['MP'], attr['MP_MAX'] * 80 // 100)
            self.assertFalse(document['base']['dead_client_info'])
            self.assertFalse(list(item_entries(document[NORMAL_BAG])))
            self.assertEqual(player.combat.effects[11].duration, 8)
            self.assertIn(30321, player.combat.effects)
            await self.rpc(a, 'revive_inplace')
            await self.rpc(a, 'revive_nearest_place')
            # Leaving battle can also refresh JP recovery. Require the owner
            # update before its empty notification. No second revive is valid.
            sent = time.time()
            await a.call('time_sync', sent)
            pending, _, echo = await self.event(a, 'client_sync')
            jump_update = False
            for kind, msg in pending:
                if kind == 11:
                    self.assertTrue(jump_update)
                    self.assertEqual(msg.id, a.entity.id)
                    self.assertEqual(msg.method.md5, b'rpc_client_jump_on_syn_info')
                    self.assertEqual(msg.method.index, self.server.rpc_catalog.get('rpc_client_jump_on_syn_info').index)
                    self.assertEqual(read_prop(msg.param), [])
                    jump_update = False
                    continue
                self.assertEqual(kind, 10)
                self.assertIn(msg.guid, (a.entity.guid, created.guid))
                if msg.guid == a.entity.guid:
                    jump_update |= any(prop.path and prop.path[0].svalue == b'jump' for prop in msg.props)
            self.assertEqual(echo[0], 900001)
            self.assertEqual((echo[1]['s'], echo[1]['tz']), (sent, -28800))
            self.assertGreater(echo[1]['t'], 0)
            self.assertEqual(player.actor.properties.snapshot(View.STORE)['attr']['HP'], attr['HP'])
            self.assertFalse(player.combat.dead)
            # A real follow-up cast removes protection; allow the monster's
            # configured cooldown, independent of the client's hit timestamp.
            await asyncio.sleep(self.world.monsters[(2104, 1)].body.point.attack[3])
            await self.die(a, 2, created)
        await self.wait_empty()
        async with self.client() as again:
            player = await self.enter(again)
            self.assertTrue(player.combat.dead)
            self.assertEqual(again.properties['base']['dead_client_info']['killer'],
                             self.world.tw.get('monsters_show', 3061)['name'].encode())
            self.assertFalse(player.combat.effects)
            _, _, data = await self.event(again, 'sync_by_id', 10)
            self.assertEqual(data[2], [[], 0, [b'', b'', b'']])
            await self.rpc(again, 'revive_nearest_place')
            before, _, data = await self.event(again, 'sync_by_id', 11)
            document = player.actor.properties.snapshot(View.STORE)
            attr = document['attr']
            self.assertTrue(self.has_hp(before, again.entity.guid, attr['HP_MAX']))
            self.assertEqual(attr['MP'], attr['MP_MAX'])
            self.assertEqual(data[2]['pos'], list(self.world.scene['spawn']))
            self.assertFalse(player.combat.dead)

    async def test_hidden_entry_effects_follow_map_and_relogin_without_extra_packets(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            self.assertEqual(set(player.combat.effects), {31188})
            self.assertNotIn('buffs_data', a.properties)
            for dest, expected in ((2104, {30321}), (74, {31188}), (5, set())):
                if dest == 2104 or player.actor.body.spaceno == 2104:
                    await transfer_for_test(self.world, player, dest)
                else:
                    await self.admin.execute(f'@map {dest}', guid=a.entity.guid)
                self.assertEqual(await a.transferred(), dest)
                self.assertEqual(set(player.combat.effects), expected)
                await self.arrived(a)
                self.assertEqual(set(player.combat.effects), expected)
                self.assertEqual(player.actor.properties.snapshot(View.STORE)['attr']['RATE_UP_FINAL'], 0)
        await self.wait_empty()
        async with self.client() as again:
            player = await self.enter(again)
            self.assertEqual(player.actor.body.spaceno, 74)
            self.assertEqual(set(player.combat.effects), {31188})
            self.assertNotIn('buffs_data', again.properties)
            await again.time_sync()

    async def test_friendly_heal_cost_and_visible_critical_popup(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            with patch.dict(CHARACTER, school=3, body_type=0):
                caster = await self.enter(a)
            target = await self.enter(b, 2)
            await self.appears(a, b)
            await self.appears(b, a)
            no = 324
            level = self.world.tw.get('skill', '324_1')['learn_level']
            await self.admin.execute(f'@lv {level}', guid=caster.actor.guid)

            def wound(data):
                data['attr']['HP'] = data['attr']['HP_MAX'] // 2
                return b'wound'

            receipt = await self.world.change(target.actor.guid, 'wound', wound)
            await self.server.db.delivered(receipt)
            initial = target.actor.properties.snapshot(View.OWNER)['attr']['HP']
            # If injury and full recovery coalesce, the client quite correctly
            # observes no HP delta. Confirm the wounded state was delivered.
            async with target.lock:
                await self.world.flush_owner(target)
            before_mp = caster.actor.properties.snapshot_root('attr', View.OWNER)['MP']
            await self.begin(a, no, 1, b.entity.id)
            await self.magic(a, no, 324001, b.entity.id)
            with patch('hjyy.services.formula.random.random', return_value=0):
                await self.hit(a, no, 1, 32401, b.entity.id)
                _, _, own = await self.event(a, 'sync_by_id', 9)
                before, _, other = await self.event(b, 'sync_by_id', 9)
            self.assertEqual(own, other)
            self.assertEqual(caster.combat.cast.points, {32401, '324001_1'})
            self.assertFalse(caster.combat.fields)
            self.assertEqual(own[2][0][:2], [324, b'324_1_32401'])
            behit, _ = own[2][1][0]
            self.assertEqual((behit[0], behit[7] & (32 | 64)), (b.entity.id, 32 | 64))
            self.assertGreater(behit[4], 0)
            attr = target.actor.properties.snapshot(View.STORE)['attr']
            self.assertEqual(attr['HP'], min(initial + behit[4], attr['HP_MAX']))
            self.assertTrue(self.has_hp(before, b.entity.guid, attr['HP']))
            mana = caster.actor.properties.snapshot(View.STORE)['attr']
            self.assertEqual(before_mp - mana['MP'], self.world.tw.get('skill_dmg', '324_1')['MP'])
            self.assertIn(3034, caster.combat.effects)
            self.assertNotIn(3168196, caster.combat.effects)

    async def test_target_anchored_field_pulses_once_per_table_interval(self):
        await self.start()
        async with self.client() as client:
            with patch.dict(CHARACTER, school=3, body_type=0):
                caster = await self.enter(client)
            mob = await self.visit(client, 'monster', 5, 1)
            tw = self.world.tw
            await self.admin.execute(f"@lv {tw.get('skill', '320_1')['learn_level']}", guid=caster.actor.guid)
            await self.begin(client, 320, 1, mob.id)
            # MFCreateNetInfo: ignore both of the untrusted location samples.
            request = [b'', 320001, 1, b'', b'', 0, list(self.world.scene['spawn']), 0,
                       mob.id, [], b'create_1', 0, list(self.world.scene['spawn']), 320, []]
            with patch('hjyy.services.formula.random.random', return_value=.5):
                await self.rpc(client, 'combat_magic_field', request)
                await self.rpc(client, 'combat_magic_field', request)
                await self.rpc(client, 'rpc_combat_skill_end', [320, 0, 2])
                for _ in tw.get('magic_fields', '320001_1')['interval_list']:
                    _, _, data = await self.event(client, 'sync_by_id', 9)
                    self.assertEqual(data[2][0][:2], [320, b'320001_1'])
                    self.assertEqual(data[2][1][0][0][0], mob.id)
            async with caster.lock:
                self.assertFalse(caster.combat.fields)
                self.assertIsNone(caster.combat.cast)
                self.assertIn(320, caster.combat.deadlines)

    async def test_323_fixed_area_ticks_without_moving_with_its_owner(self):
        from hjyy.services import battle_fields

        await self.start()
        async with self.client() as client:
            with patch.dict(CHARACTER, school=3, body_type=0):
                caster = await self.enter(client)
            created = await self.visit(client, 'reservation', 5, 10002)
            mob = self.world.monsters[5, -10002]
            tw = self.world.tw
            level = tw.get('skill', '323_1')['learn_level']
            await self.admin.execute(f'@lv {level}', guid=caster.actor.guid)
            await self.begin(client, 323, 1, created.id)
            await self.magic(client, 323, 323004, created.id)
            await self.magic(client, 323, 323005, created.id)
            await self.magic(client, 323, 323006, created.id)
            request = [b'', 323001, 1, b'', b'', b'', list(self.world.scene['spawn']), 1,
                       created.id, b'', b'create_1', 1, list(self.world.scene['spawn']), 323, b'']
            with patch('hjyy.services.battle_hits.random.randrange', return_value=0):
                await self.rpc(client, 'combat_magic_field', request)
                await self.rpc(client, 'combat_magic_field', request)
                await self.rpc(client, 'rpc_combat_skill_end', [323, 0, 2])
                _, _, data = await self.event(client, 'sync_by_id', 9)
                attack, hits = data[2]
                self.assertEqual(attack[:2], [323, b'323001_1'])
                self.assertEqual(hits[0][0][0], created.id)
                self.assertEqual(self.server.gaps.counts[
                    'combat', 'combat_magic_field', 'unavailable_magic_replacement'], 2)
                combat = caster.combat
                async with caster.lock:
                    field, = combat.fields
                    self.assertEqual(field.cast.points, {'323001_1', '323004_1'})
                    self.assertEqual(field.timers, tuple(i * .5 for i in range(30)))
                    x, y, z = mob.body.point.location.position
                    self.assertEqual(client.yaw, 0)
                    self.assertEqual(field.center, (x, y + 2, z + 4))
                    self.assertIn(3020, mob.body.effects)
                    self.assertEqual(mob.body.effects[1000001].duration, 2)
                    self.assertFalse(combat.dead)
                    first = mob.body.attrs['HP']
                    caster.actor.body.position = tw.get('spaces.s5.monster', 1)['position']
                    await battle_fields.tick(self.world, caster, field.start + .5)
                    self.assertEqual(field.center, (x, y + 2, z + 4))
                    self.assertLess(mob.body.attrs['HP'], first)
                    self.assertEqual(field.index, 2)
                    hp = mob.body.attrs['HP']
                    await battle_fields.tick(self.world, caster, field.start + .5)
                    await battle_fields.tick(self.world, caster, field.start + field.row['lifetime'])
                    self.assertEqual(mob.body.attrs['HP'], hp)
                    self.assertFalse(combat.fields)

    async def test_323_self_areas_do_not_heal_or_refresh_after_leaving(self):
        from hjyy.services import battle_effects, battle_fields

        await self.start()
        async with self.client() as client:
            with patch.dict(CHARACTER, school=3, body_type=0):
                caster = await self.enter(client)
            level = self.world.tw.get('skill', '323_1')['learn_level']
            await self.admin.execute(f'@lv {level}', guid=caster.actor.guid)
            await self.begin(client, 323, 1, b'')
            attrs = caster.actor.properties.snapshot_root('attr', View.OWNER)
            for no in (323003, 323007):
                await self.magic(client, 323, no, b'')
            await client.call('time_sync', 1.)
            await self.event(client, 'client_sync')
            async with caster.lock:
                combat, body = caster.combat, caster.actor.body
                self.assertEqual(len(combat.fields), 2)
                start = max(field.start for field in combat.fields)
                await battle_fields.tick(self.world, caster, start + .1)
                first = [combat.effects[n] for n in (3046, 540231)]
                self.assertEqual([effect.duration for effect in first], [1., 1.])
                original = body.position
                body.position = self.world.tw.get('tasks', 15238)['special_monsters_pos'][0][0]
                await battle_fields.tick(self.world, caster, start + .6)
                self.assertEqual(first, [combat.effects[n] for n in (3046, 540231)])
                await battle_fields.tick(self.world, caster, start + 1.2)
                active = battle_effects.active(combat.effects, start + 1.2, body.spaceno, battle=False)
                self.assertFalse({3046, 540231}.intersection(active))
                body.position = original
                self.assertEqual(attrs, caster.actor.properties.snapshot_root('attr', View.OWNER))
                combat.dead = True
                await battle_fields.tick(self.world, caster, start + 1.3)
                self.assertFalse(combat.fields)
                combat.dead = False

    async def test_133_zero_damage_cue_applies_only_armour_break(self):
        await self.start()
        async with self.client() as client:
            caster = await self.enter(client)
            created = await self.visit(client, 'reservation', 5, 10002)
            mob = self.world.monsters[5, -10002]
            level = self.world.tw.get('skill', '133_1')['learn_level']
            await self.admin.execute(f'@lv {level}', guid=caster.actor.guid)
            await self.begin(client, 133, 1, created.id)
            hp = mob.body.attrs['HP']
            await self.hit(client, 133, 1, 13303, created.id)
            await client.call('time_sync', 1.)
            before, _, _ = await self.event(client, 'client_sync')
            self.assertFalse(any(kind == 11 and packet.method.md5 == b'sync_by_id' for kind, packet in before))
            self.assertEqual(mob.body.attrs['HP'], hp)
            self.assertEqual(mob.body.effects[1019].duration, 5)
            self.assertFalse(mob.body.hate)
            self.assertEqual(caster.combat.cast.points, {13303})

    async def test_real_stun_blocks_retaliation_and_cost_is_authoritative(self):
        await self.start()
        async with self.client() as client:
            with patch.dict(CHARACTER, school=3, body_type=0):
                caster = await self.enter(client)
            created = await self.visit(client, 'reservation', 5, 10002)
            mob = self.world.monsters[(5, -10002)]
            tw = self.world.tw
            await self.admin.execute(f"@lv {tw.get('skill', '322_1')['learn_level']}", guid=caster.actor.guid)

            def set_mana(data):
                data['attr']['MP'] = tw.get('skill_dmg', '322_1')['MP'] - 1
                return b'mana'

            receipt = await self.world.change(caster.actor.guid, 'mana', set_mana)
            await self.server.db.delivered(receipt)
            data = [client.yaw, list(client.xyz), b'', 0, created.id, b'', 0, 1, 322, 1, [], b'', []]
            await self.rpc(client, 'combat_skill_begin', data)
            await self.event(client, 'rpc_combat_skill_begin_error')
            self.assertFalse(caster.combat.effects)
            self.assertIsNone(caster.combat.cast)

            def add_one(data):
                data['attr']['MP'] += 1
                return b'mana'

            receipt = await self.world.change(caster.actor.guid, 'add-one', add_one)
            await self.server.db.delivered(receipt)
            await self.begin(client, 322, 2, created.id)
            await self.hit(client, 322, 2, 32201, created.id)
            await self.event(client, 'sync_by_id', 9)
            async with caster.lock:
                self.assertEqual(caster.actor.properties.snapshot(View.STORE)['attr']['MP'], 0)
                self.assertTrue(caster.combat.in_battle)
                self.assertEqual(mob.body.effects[1000001].duration, 2)
                state = mob.properties.snapshot(View.OBSERVER)['buffs_data']
                self.assertEqual(state['control'], 1)
                self.assertNotIn('oc_buffs', state)
                self.assertFalse(mob.body.advance(self.world, caster, mob, mob.body.effects[1000001].start + 1))
                self.assertFalse(caster.combat.dead)

    async def test_self_heal_is_capped_and_duplicate_hit_is_idempotent(self):
        await self.start()
        async with self.client() as client:
            with patch.dict(CHARACTER, school=3, body_type=0):
                player = await self.enter(client)
            level = self.world.tw.get('skill', '324_1')['learn_level']
            await self.admin.execute(f'@lv {level}', guid=player.actor.guid)
            await self.begin(client, 324, 1, client.entity.id)
            initial = player.actor.properties.snapshot(View.STORE)['attr']
            await self.hit(client, 324, 1, 32401, client.entity.id)
            before, _, data = await self.event(client, 'sync_by_id', 9)
            hp = min(initial['HP_MAX'], initial['HP'] + data[2][1][0][0][4])
            self.assertTrue(self.has_hp(before, client.entity.guid, hp))
            # P11/P12 publish combat statistics on the next owner tick. The
            # first heal's statistics must be committed before taking the
            # revision used to detect side effects of a duplicate hit.
            def totals():
                return player.actor.properties.snapshot_root('damage_stat_data', View.OWNER).get('xps', {})

            async with asyncio.timeout(4):
                while not totals().get('sum_heal'):
                    await asyncio.sleep(self.config.tick_seconds)
            restored = hp - initial['HP']
            self.assertEqual((totals()['sum_heal'], totals()['sum_taken_heal']), (restored, restored))
            revision = player.actor.properties.revision
            await self.magic(client, 324, 324001, client.entity.id)
            await self.magic(client, 324, 324001, client.entity.id)
            await self.magic(client, 324, 324002, client.entity.id)
            await self.magic(client, 324, 320001, client.entity.id)
            await self.magic(client, 320, 320001, client.entity.id)
            await self.magic(client, 324, b'invalid', client.entity.id)
            await self.hit(client, 324, 1, b'324_1_32401', client.entity.id)
            await client.time_sync()
            self.assertEqual(player.actor.properties.revision, revision)
            self.assertEqual(player.actor.properties.snapshot_root('attr', View.STORE)['HP'], hp)
            self.assertEqual((totals()['sum_heal'], totals()['sum_taken_heal']), (restored, restored))
            self.assertEqual(player.combat.cast.points, {32401, '324001_1'})
            self.assertFalse(player.combat.fields)
            for reason in ('duplicate_magic_field', 'unavailable_magic_replacement', 'unmatched_magic_field',
                           'invalid_magic_combo', 'invalid_magic_number'):
                self.assertEqual(self.server.gaps.counts['combat', 'combat_magic_field', reason], 1)

    async def test_nearby_observer_sees_public_death_and_revive_before_aoi_exit(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.enter(a)
            created = await self.visit(a, 'monster', 2104, 1)
            observer = await self.enter(b, 2)
            await transfer_for_test(self.world, observer, 2104)
            self.assertEqual(await b.transferred(), 2104)
            await self.arrived(b)
            await self.admin.execute('@tp monster:1', guid=observer.actor.guid)
            await b.correction()
            await b.expect(9, pb.AoiGuid)
            appearances = [await b.expect(12, pb.AreaCreateEntityMsg) for _ in range(2)]
            self.assertEqual({msg.guid for msg in appearances}, {player.actor.guid, created.guid})
            await self.appears(a, b)
            await self.die(a, 1, created)
            before, source, death = await self.event(b, 'sync_by_id', 10)
            self.assertEqual((source, death[0]), (b.entity.id, a.entity.id))
            self.assertEqual(death[2][1:], [0, [b'', b'', b'']])
            self.assertTrue(self.has_hp(before, a.entity.guid, 0))
            self.assertNotIn('dead_client_info', player.actor.properties.snapshot(View.OBSERVER)['base'])
            await self.rpc(a, 'revive_nearest_place')
            _, _, own = await self.event(a, 'sync_by_id', 11)
            before, _, other = await self.event(b, 'sync_by_id', 11)
            self.assertEqual(own, other)
            cap = a.properties['attr']['HP_MAX']
            self.assertTrue(self.has_hp(before, a.entity.guid, cap))
            self.assertEqual(list((await b.expect(9, pb.AoiGuid)).leave), [a.entity.guid])

    async def prologue_wave(self, client, number, level):
        from hjyy.services import chapter, chapter_rules, story_monsters
        player = await self.enter(client)
        await self.admin.execute(f'@lv {level}', guid=client.entity.guid)
        await client.expect(10, pb.AoiProp)

        # Supply only the legitimate preceding tasks in this disposable test.
        def prepare(state):
            chain = chapter_rules.route(self.world.tw, state['base']['school'])
            state[chapter.FINISHED] = dict.fromkeys(chain[:chain.index(number)], True)
            chapter._start(state[chapter.TASKS], number)
            return b'prepared'

        async with player.lock:
            await self.world.change_locked(player, 'test.battle', prepare)
            story_monsters.reconcile(self.world, player)
            await self.world.flush_owner(player)
        await client.expect(10, pb.AoiProp)
        tasks = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
        return player, tasks[chapter.CURRENT]

    async def test_115_area_uses_server_positions_and_the_locked_boss_direction(self):
        self.config = replace(self.config, auto_chapter=True)
        await self.start()
        async with self.client() as a:
            player, key = await self.prologue_wave(a, 15256, 39)
            xyz = (337.446533203125, 76.17986297607422, 417.9350280761719)
            async with player.lock:
                await self.world.transform_locked(player, xyz, -.4402867555618286, source='test')
            await a.correction()
            members = await a.expect(9, pb.AoiGuid)
            for _ in members.enter:
                await a.expect(12, pb.AreaCreateEntityMsg)
            mobs = {no: mob for (tid, no), mob in player.view.private_monsters.items() if tid == key}
            locked = mobs[81012].entity.wire_id
            await self.begin(a, 115, 1, locked)
            # The report faces the opposite way at another monster's position.
            # Only server geometry can place the area or authorize its targets.
            wrong = mobs[81020]
            before = wrong.body.attrs['HP']
            targets = [[mob.entity.wire_id] for mob in mobs.values()]
            await self.rpc(a, 'combat_hit', 2, [115, 11501, list(wrong.body.position),
                           wrong.body.yaw, targets, locked], {})
            _, _, data = await self.event(a, 'sync_by_id', 9)
            attack, hits = data[2]
            self.assertEqual(attack[3], list(xyz))
            self.assertAlmostEqual(attack[4], a.yaw, places=5)
            self.assertEqual({record[0] for record, _ in hits},
                             {mobs[n].entity.wire_id for n in (81012, 81017, 81018, 81019)})
            self.assertEqual(wrong.body.attrs['HP'], before)

    async def test_real_prologue_kill_counts_once_and_reentry_excludes_the_dead(self):
        from hjyy.services import chapter, chapter_rules

        self.config = replace(self.config, auto_chapter=True, level_cap=129)
        await self.start()
        async with self.client() as a:
            player, key = await self.prologue_wave(a, 15238, 129)
            guid = a.entity.guid
            mob = player.view.private_monsters[key, 81013]
            self.assertNotIn(mob.guid, self.world.candidates(74))
            # At another monster's location, pretending to stand on the target
            # in combat_skill_begin cannot authorize the attack.
            await self.admin.execute('@tp story:81015', guid=guid)
            await a.correction()
            members = await a.expect(9, pb.AoiGuid)
            for _ in members.enter:
                await a.expect(12, pb.AreaCreateEntityMsg)
            self.assertIn(mob.guid, player.view.members)
            await self.rpc(a, 'combat_skill_begin', [mob.body.yaw, list(mob.body.position),
                           b'', 0, mob.entity.wire_id, b'', 0, 1, 101, 1, [], b'', []])
            await self.event(a, 'rpc_combat_skill_begin_error')
            self.assertIsNone(player.combat.cast)
            self.assertEqual(self.server.gaps.counts['combat', 'combat_skill_begin', 'cast_out_of_reach'], 1)
            stopped = (396.6138610839844, 62.16825866699219, 385.2635803222656)
            async with player.lock:
                await self.world.transform_locked(player, stopped, a.yaw, source='test')
            await a.correction()
            await self.begin(a, 101, 1, mob.entity.wire_id)
            with patch('hjyy.services.formula.random.random', return_value=.5):
                await self.hit(a, 101, 1, 10101, mob.entity.wire_id)
                _, _, data = await self.event(a, 'task_event_from_server')
            self.assertEqual(data, [key.encode(), {'task_no': 15238}, 7970003,
                                    [b'kill_special_monsters_num']])
            await self.hit(a, 101, 1, 10101, mob.entity.wire_id)
            await self.rpc(a, 'finish_task', key.encode())
            _, _, data = await self.event(a, 'finish_task_back')
            self.assertEqual(data[:2], [0, 7])
            self.assertIsNotNone(mob.body.died)
            state = player.actor.properties.snapshot(View.STORE)
            self.assertEqual(state[chapter.TASKS][key][chapter_rules.KILLS], {81013: 1})
            self.assertNotIn(chapter.TASKS, player.actor.properties.snapshot(View.OBSERVER))
            await self.admin.execute('@tp home', guid=guid)
        await self.wait_empty()
        async with self.client() as a:
            player = await self.enter(a)
            self.assertEqual({n for _, n in player.view.private_monsters}, {81014, 81015, 81016})
            self.assertEqual(player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)[key]
                             [chapter_rules.KILLS], {81013: 1})
