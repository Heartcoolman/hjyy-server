"""TW 63.1.1.79. TCP loopback and per-test SQLite only. server-only draft."""
from dataclasses import replace
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b1_equip_combat, battle_hits, battle_math, equipment, growth, item_routing, mounts
from hjyy.services import p11_battlefield as arena, p11_fair_lunjian as fair, qinggong
from hjyy.services.task_items import NormalItems
from tests.integration import test_dungeon_coop as coop, test_wave2a_combat as wire
from tests.integration import test_wave3b_pvp as pvp, test_wave3d1_roles as roles, test_wave3d2_bounty_jail as red
from tests.integration.lv129_support import Loopback
from tests.unit.test_wave7e_growth_combat import wear
from tests.unit.test_wave6d_growth_stats import PURE


class GrowthWire(Loopback):
    async def test_ride_talent_applies_once_on_mount_navigation_and_login(self):
        self.config = replace(self.config, spaceno=2001)
        await self.restart()
        peer, player = await self.new_peer(0, level=129)
        ride = self.tw.get('ride_data', 87)
        base = peer.props['attr']['SPD_RIDE_FAST']
        normal = base * (1 + ride['speedup'])

        def prepare(state):
            state['mounts_data']['has_mounts'][87] = -1
            state['character']['character_values'].update(self.tw.get('character_talent', 119)['equip_param'])

        await self.edit(player, prepare)
        for name, args in (('character_unlock_talent', (119,)), ('character_equip_talent', (1, 119))):
            reply, = await self.rpc(peer, name, *args, back='rpc_character_event')
            self.assertEqual(reply['error_code'], 0)
        self.assertEqual(peer.props['attr']['SPD_RIDE_FAST'], base)
        await peer.call('rpc_dress_mount_by_No', 87, 1)
        await peer.call('rpc_mount_ride')
        await peer.wait_for(lambda: peer.props['mount']['is_riding'])
        self.assertAlmostEqual(peer.props['attr']['SPD_RIDE_FAST'], normal * 1.1, places=4)
        await peer.call('rpc_check_change_move_speed', True)
        navigating = normal * 1.1 * ride['navigate_speed_key']
        await peer.wait_for(lambda: abs(peer.props['attr']['SPD_RIDE_FAST'] - navigating) < .0001)
        # _speed flushes the owner delta before setting the navigation flag.
        # Read the limit under the same lock as the next movement packet.
        async with player.lock:
            limit = mounts.motion_limit(player, time.monotonic(), player.actor.body.position)
        self.assertAlmostEqual(limit, navigating / base * self.tw.get('move_speed', 1)['riding_run'])
        await self.restart()
        peer, player = await self.resume(0)
        self.assertTrue(peer.props['mount']['is_riding'])
        self.assertAlmostEqual(peer.props['attr']['SPD_RIDE_FAST'], normal * 1.1, places=4)
        await peer.call('character_equip_talent', 1, -1)
        await peer.wait_for(lambda: abs(peer.props['attr']['SPD_RIDE_FAST'] - normal) < .0001)

    async def test_poker_refusal_cultivation_sheet_refund_and_restart(self):
        peer, player = await self.new_peer(0, level=43)
        tip, = await self.rpc(peer, 'common_play_do_event', peer.raw.entity.id,
                              b'e_extract', {b'extract_num': 1}, back='rpc_show_client_tip')
        self.assertEqual(tip['text_id'], fair.INVALID)
        fee = self.tw.get('identity_attr_base', 1)
        cost = dict(gold=3 * fee['fee'], yueli=3 * fee['yueli_fee'])
        await self.edit(player, lambda s: s['base'].update(cost))

        async def identity(name, *args, code=1):
            result, = await self.rpc(peer, name, *args, back='identity_do_event')
            self.assertEqual(result['errcode'], code, result)
            return result['event']

        self.assertEqual(await identity('identity_confirm_identity', 3), 2)
        fields = [b'HP_MAX', b'P_ATK_MAX', b'STEADY_HP_MAX', b'STEADY_P_ATK_MAX', b'XIUWEI']
        before, = await self.rpc(peer, 'rpc_get_attr', fields, back='rpc_get_attr_back')
        for key in ('attr_hp_max', 'attr_atk'):
            self.assertEqual(await identity('identity_upgrade', key.encode(), 1), 1)
            after, = await self.read_event(peer, 'rpc_get_attr_back')
        for key in before:
            self.assertGreater(after[key], before[key], key)
        self.assertEqual(after['HP_MAX'] - before['HP_MAX'], self.tw.get('identity_attr_hp_max_sf', 1)['ACC'])
        self.assertEqual(after['P_ATK_MAX'] - before['P_ATK_MAX'], self.tw.get('identity_attr_atk_sf', 1)['ACC'])
        # Partial next level changes cost only and must also be refunded.
        await identity('identity_upgrade', b'attr_atk', 1)
        self.assertEqual((self.base(player)['gold'], self.base(player)['yueli']), (0, 0))
        await self.restart()
        peer, player = await self.resume(0)
        restored, = await self.rpc(peer, 'rpc_get_attr', fields, back='rpc_get_attr_back')
        self.assertEqual(restored, after)
        self.assertEqual(await identity('identity_reset_cultivate_level'), 9)
        self.assertEqual(await self.read_event(peer, 'rpc_get_attr_back'), [before])
        for key in cost:
            self.assertEqual(self.base(player)[key], cost[key])
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(await identity('identity_reset_cultivate_level', code=19), 9)
        self.assertFalse(self.snapshot(player)['identity']['attr_cultivate_level'])
        self.assertEqual(await self.rpc(peer, 'rpc_get_attr', fields, back='rpc_get_attr_back'), [before])
        for key in cost:
            self.assertEqual(self.base(player)[key], cost[key])

    async def test_talent_collection_and_learned_guild_levels_reload(self):
        self.config = replace(self.config, draft_kill_rewards=True)
        await self.restart()
        peer, player = await self.new_peer(0, level=129)
        before = self.snapshot(player)['attr']
        def learned(data):
            data['character']['faces'][1] = dict(ID=1, passive_skill_id='')
            data['character']['talent'] = {1: 146, 2: 119}
            data['guild']['guild_skill_level'] = dict.fromkeys(range(14, 21), 1)
        await self.edit(player, learned)
        snap = self.snapshot(player)
        self.assertEqual(snap['attr']['QP_RECOVERY_RATE'], .12)
        self.assertAlmostEqual(snap['attr']['P_ATK_MAX'] - before['P_ATK_MAX'], 9)
        self.assertEqual(snap['attr']['PRO_ATK_C'] - before['PRO_ATK_C'], 3)
        speed = qinggong.resume_speed(self.tw, 1, snap['attr'], 0, False)
        await peer.wait_for(lambda: self.snapshot(player)['jump']['JP_resume_speed'] == speed)
        await self.restart()
        peer, player = await self.resume(0)
        restored = self.snapshot(player)
        self.assertEqual(restored['attr']['QP_RECOVERY_RATE'], .12)
        self.assertAlmostEqual(restored['jump']['JP_resume_speed'], speed)
        self.assertEqual(restored['attr']['XIUWEI'], snap['attr']['XIUWEI'])
        self.assertEqual(growth.ride_talent_multiplier(restored['character'], self.tw), 1.1)
        self.config = replace(self.config, draft_kill_rewards=False)
        await self.restart()
        peer, player = await self.resume(0)
        pure = self.snapshot(player)['attr']
        self.assertEqual(pure['PRO_ATK_C'], before['PRO_ATK_C'])
        self.assertAlmostEqual(pure['P_ATK_MAX'] - before['P_ATK_MAX'], 5)

    async def test_verified_cast_starts_timed_suit_before_first_hit(self):
        peer, player = await self.new_peer(0, school=4, level=129)
        other, ally = await self.new_peer(1, school=1, level=129)
        await self.edit(player, lambda s: wear(s, self.tw, stages=7))
        self.assertNotIn(8111, player.combat.effects)
        mob = await self.world.spawn_monster(5, 10032, reservation=True)
        await self.arrive(peer, player, 5, mob.body.position)
        await self.arrive(other, ally, 5, mob.body.position)
        await roles.Roles.team(self, [(peer, player), (other, ally)])
        await peer.wait_for(lambda: ally.actor.guid in peer.nearby)
        await self.approach(peer, player, mob)
        await wire.CombatWire.cast(self, peer, player, 420, mob.entity.wire_id)
        effect = player.combat.effects[8111]
        self.assertEqual((effect.duration, effect.row['RATE_UP_FINAL']), (15, .2))
        self.assertEqual(player.combat.suit_cooldowns[8111], effect.start + 30)
        self.assertNotIn(8112, player.combat.effects)
        self.assertEqual(self.snapshot(player)['attr']['RATE_UP_FINAL'], 0)
        await other.wait_for(lambda: 8112 in ally.combat.effects, desc='teammate suit effect')
        teammate = ally.combat.effects[8112]
        self.assertEqual((teammate.duration, teammate.row['RATE_UP_FINAL']), (7, .07))
        self.assertNotIn(8111, ally.combat.effects)


class ArmedRooms(Loopback):
    swing = pvp.Battles.swing
    bounty = red.Encounters.bounty
    create_order = red.Encounters.create_order

    async def asyncSetUp(self):
        self.config = replace(self.config, draft_kill_rewards=True)
        await super().asyncSetUp()
        coop.IDX_MAP[calculate_rpc_index('sync_by_id')] = 'sync_by_id'

    def arm(self, state):
        tw = self.tw
        for item in wear(state, tw).values():
            row = tw.get('equips', item['No'])
            if row['subtype'] in (7, 8):
                gem = tw.get('jewel_type_level', f"15_{row['gem_level_max']}")['jewel_no']
                item['diamond_info'] = {3: gem, 4: gem}
        equipment.validate(state, tw)
        book = tw.get('bingqiku_weapons', 101)
        NormalItems.load(tw).grant(state, *book['unlock_cost1'])
        b1_equip_combat.armory(state, tw, 'rpc_bqk_unlock_jianpu', (1, 101, 0))
        for point in book['c1_points_data']:
            item_routing.grant_stacks(state, tw, tw.get('bingqiku_points', point)['cost'], bind=1)
            b1_equip_combat.armory(state, tw, 'rpc_bqk_unlock_point', (1, 101, 1, point))

    async def new_peer(self, index, *, level=129, school=None):
        peer, player = await super().new_peer(index, level=129, school=1)
        await self.edit(player, self.arm)
        return peer, player

    def expected(self, actor, target, *, monster=False):
        tw = self.tw
        attrs = battle_math.player_attrs(actor)
        self.assertGreater(attrs['PRO_ATK_C'], 0)
        full = battle_hits._combat_attrs(actor, tw, pvp=not monster, config=self.config)
        self.assertEqual(full['P_DMG_RATE_UP'], .24)
        if monster:
            self.assertNotIn('PVP_DMG_RATE_UP', full)
            self.assertNotIn('SCHOOL_1_DMG_UP', full)
            victim = target.body.attrs
        else:
            self.assertEqual(full['PVP_DMG_RATE_UP'], .18)
            self.assertEqual(full['SCHOOL_1_DMG_UP'], .002)
            victim = battle_hits._combat_attrs(target, tw, pvp=True, config=self.config)
        def amount(attacker, config):
            return battle_math.calculate(tw, 'player', attacker, victim, tw.get('skill', '101_1'),
                                         tw.get('skill_dmg', '101_1'), tw.get('hit_points', '101_1_10101'),
                                         pvp=not monster, config=config, random_float=lambda: .5).amount
        result = amount(full, self.config)
        self.assertGreater(result, amount(full, PURE))
        self.assertGreater(result, amount(attrs, self.config))
        return result

    async def test_red_bounty_real_damage(self):
        _, (client, hunter), (_, target) = await self.create_order()
        await self.bounty(client, 'pickup_task', 20, self.tid, 0)
        await self.approach(client, hunter, target.actor)
        await self.bounty(client, 'enter_pvp', self.victim)
        expected = self.expected(hunter.actor, target.actor)
        hp = self.snapshot(target)['attr']['HP']
        await self.swing(client, hunter, target)
        self.assertEqual(hp - self.snapshot(target)['attr']['HP'], expected)

    async def test_zhulu_rejects_positional_even_with_live_eid_and_hits_monster(self):
        room = await self.arena_entry(arena.MOBA)
        peer = self.peers[0]
        member, foe = self.members
        await peer.wait_for(lambda: member.common.guid in peer.scene_objects,
                            desc='Zhulu CommonPlay subscription')
        self.assertEqual(peer.scene_objects[member.common.guid][0], b'CommonPlay')
        args = dict(eid=member.common.entity.wire_id, event=b'e_request_map', data={b'avatar_id': member.wire})
        refused, = await self.rpc(peer, 'common_play_do_event', *args.values(), back='rpc_show_client_tip')
        self.assertEqual(refused['text_id'], fair.INVALID)
        coop.IDX_MAP[calculate_rpc_index('rpc_common_play_do_event')] = 'rpc_common_play_do_event'
        await self.keyword_call(peer, 'common_play_do_event', **args)
        await peer.wait_rpc('rpc_common_play_do_event', lambda d: d[0] == b'27')
        line = self.tw.get('zhulu_soldier_line', 1)
        await self.pvp_tick(room.starts - self.now + line['time_soldier1'])
        soldier = next(u.actor for u in room.units.values() if u.line and u.camp == foe.camp)
        await peer.wait_for(lambda: soldier.guid in peer.scene_objects)
        expected = self.expected(member.player.actor, soldier, monster=True)
        hp = soldier.body.attrs['HP']
        await self.swing(peer, member.player, soldier)
        self.assertEqual(hp - soldier.body.attrs['HP'], min(hp, expected))

    async def test_ordinary_battle_snapshot_against_player(self):
        room = await self.arena_entry(arena.OLD)
        source, dest = self.members
        await self.pvp_tick(room.starts - self.now)
        expected = self.expected(source.player.actor, dest.player.actor)
        self.assertEqual(source.rates['SCHOOL_1_DMG_UP'], .002)
        self.assertTrue(source.suit_skills)
        # Wear and armory are frozen on admission. Close to the threshold,
        # the crossing hit is unreduced and the following hit is mitigated.
        low, = [s for s in dest.suit_skills if s['condition'] == 34]
        hp = dest.hp = int(dest.maximum * low['condition_para'][0]) + 1
        self.assertNotIn(8118, dest.effects)
        await self.swing(self.peers[0], source.player, dest.player)
        self.assertEqual(hp - dest.hp, expected)
        self.assertGreater(dest.hp, 0)
        self.assertEqual(dest.effects[8118].row['RATE_RE_FINAL'], .15)
        hp = dest.hp
        await self.swing(self.peers[0], source.player, dest.player)
        self.assertTrue(0 < hp - dest.hp < expected)
        self.assertNotIn(8118, dest.player.combat.effects)
        await self.pvp_tick(dest.effects[8118].duration)
        self.assertNotIn(8118, dest.effects)

    async def test_pure_keeps_real_rates_without_school_or_elemental_draft(self):
        self.config = replace(self.config, draft_kill_rewards=False)
        await self.restart()
        room = await self.arena_entry(arena.OLD)
        source, dest = self.members
        await self.pvp_tick(room.starts - self.now)
        self.assertNotIn('SCHOOL_1_DMG_UP', source.rates)
        self.assertEqual(source.rates['PVP_DMG_RATE_UP'], .18)
        pair = [battle_hits._combat_attrs(m.player.actor, self.tw, pvp=True, config=PURE)
                for m in (source, dest)]
        self.assertGreater(pair[0]['PRO_ATK_C'], 0)
        expected = battle_math.calculate(self.tw, 'player', *pair, self.tw.get('skill', '101_1'),
                                         self.tw.get('skill_dmg', '101_1'),
                                         self.tw.get('hit_points', '101_1_10101'),
                                         pvp=True, config=PURE, random_float=lambda: .5)
        hp = dest.hp
        await self.swing(self.peers[0], source.player, dest.player)
        self.assertEqual(hp - dest.hp, expected.amount)

    async def test_fair_skips_all_private_modifiers(self):
        with patch.object(battle_hits, 'combat_rates', side_effect=AssertionError('private rates')):
            await self.arena_entry(fair.SINGLE)
            for member in self.members:
                self.assertFalse(member.rates)
                self.assertFalse(member.suit_skills)
                self.assertNotIn('SCHOOL_1_DMG_UP', member.attrs)

    async def test_jianzhong_skips_private_gear_and_armory(self):
        await self.arena_entry(arena.CHIJI)
        for member in self.members:
            self.assertFalse(member.rates)
            self.assertFalse(member.suit_skills)
            self.assertFalse(member.worn)
            self.assertNotIn('SCHOOL_1_DMG_UP', member.attrs)
            self.assertGreater(self.snapshot(member.player)['attr']['PRO_ATK_C'], member.attrs['PRO_ATK_C'])
