"""TW packets over a temporary local session, including persistent death and revival."""
import asyncio
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.monsters import refresh
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import read_area_fields, read_prop
from .world_case import WorldCase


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
                    if msg.method.md5 == name.encode() and (number is None or data[-2] == number):
                        return before, msg.id, data
                before.append((kind, msg))

    async def visit(self, client, command, scene, serial):
        await self.admin.execute(f'@{command} {scene} {serial}')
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
            self.assertEqual(player.combat.cast.points, {'101_1_10101'})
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
        self.assertEqual((source, data[:2]), (a.entity.id, [a.entity.id, 10]))
        (attack, behit), leave, fushen = data[2]
        self.assertEqual((attack[:3], behit[0], leave, fushen),
                         ([306101, b'306101_1_30610101', created.id], a.entity.id, 0, []))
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
            await self.rpc(a, 'revive_inplace')
            await self.rpc(a, 'revive_nearest_place')
            await a.time_sync()
            self.assertFalse(player.combat.dead)
            # A real follow-up cast removes protection; allow the monster's
            # configured cooldown, independent of the client's hit timestamp.
            await asyncio.sleep(self.world.monsters[(2104, 1)].body.point.attack[3])
            await self.die(a, 2, created)
        await self.wait_empty()
        async with self.client() as again:
            player = await self.enter(again)
            self.assertTrue(player.combat.dead)
            _, _, data = await self.event(again, 'sync_by_id', 10)
            self.assertEqual(data[2], [None, 0, []])
            await self.rpc(again, 'revive_nearest_place')
            before, _, data = await self.event(again, 'sync_by_id', 11)
            document = player.actor.properties.snapshot(View.STORE)
            attr = document['attr']
            self.assertTrue(self.has_hp(before, again.entity.guid, attr['HP_MAX']))
            self.assertEqual(attr['MP'], attr['MP_MAX'])
            self.assertEqual(data[2]['pos'], list(self.world.scene['spawn']))
            self.assertFalse(player.combat.dead)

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
            with patch('hjyy.services.formula.random.random', return_value=0):
                await self.hit(a, no, 1, 32401, b.entity.id)
                _, _, own = await self.event(a, 'sync_by_id', 9)
                before, _, other = await self.event(b, 'sync_by_id', 9)
            self.assertEqual(own, other)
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
