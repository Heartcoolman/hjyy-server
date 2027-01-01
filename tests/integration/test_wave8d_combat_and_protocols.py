"""TW 63.1.1.79, server-only draft. Local TCP/Protobuf and disposable SQLite."""
import json
from types import SimpleNamespace
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import battle_effects as buffs, battle_hits, battle_math, combat, dungeon
from hjyy.services import item_routing, lunjian_battle, p11_spar, p13_frozen_fallback
from hjyy.services.task_items import item_entries
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop, test_wave2a_combat as wire
from tests.integration import test_wave3d1_roles as roles
from tests.integration.lv129_support import Loopback
from tests.unit.test_wave7e_growth_combat import wear
from tests.unit.test_wave8d_combat_and_protocols import equip


class CombatAndProtocols(Loopback):
    cast = wire.CombatWire.cast
    cue = wire.CombatWire.cue
    packet = wire.CombatWire.packet

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'arena_do_event', 'rpc_notice_pop', 'on_transform_updated'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name

    async def test_short_forms_terminal_panels_and_activity_clock_share_a_connection(self):
        peer, player = await self.new_peer(0, level=129)
        unknown = self.server.counters['unknown_rpc']
        before, position = self.snapshot(player), player.actor.body.position
        result = await self.rpc(peer, 'rpc_shop_buy', 15, [301012, 1, 0], back='rpc_shop_buy')
        self.assertNotEqual(result[0], 0)
        self.assertEqual(result[1:], [15, []])
        await peer.call('navigate_set_to_pos')
        await peer.call('team_apply', peer.raw.entity.id, b'0')
        self.assertEqual(await peer.wait_rpc('team_event', lambda r: r[0] == 7), [7, 21, {}])
        self.assertEqual(player.actor.body.position, position)
        self.assertEqual(await self.rpc(peer, 'rpc_formation_activate', 1,
                                        back='rpc_formation_operation_back'), [5, 121706, {}])
        result, = await self.rpc(peer, 'rpc_fetch_received_deal_info', peer.raw.entity.id,
                                 back='rpc_face_deal_back')
        self.assertEqual(result, dict(event=b'e_rpc_try_fetch_received_face_deal',
                                      errcode=p13_frozen_fallback.CLOSED, is_other=0))
        self.assertEqual(await self.rpc(peer, 'rpc_competition_recommend', b'',
                                        back='rpc_competition_recommend_back'), [109097, []])
        self.assertEqual(await peer.wait_rpc('rpc_notice_pop'), [109097, []])
        start = int(time.time())
        event, data = await self.rpc(peer, 'client_get_server_time_for_activity', back='do_green_hand_event')
        self.assertEqual(event, b'e_client_sync_server_time')
        self.assertTrue(start <= data['server_time'] <= int(time.time()))
        self.assertFalse(peer.has_rpc('rpc_notice_pop'))
        self.assertEqual(self.snapshot(player), before)
        self.assertEqual(self.server.counters['unknown_rpc'], unknown)

    async def test_unwearable_upgrade_and_exact_fragments_survive_restart(self):
        peer, player = await self.new_peer(0, level=129)
        back = 'rpc_stuff_operation_back'
        for source in (201213, 202213):
            key = await self.grant(player, source)
            catalyst, count = self.tw.get('stuff_items', source)['catalyst_no'][0]
            await self.grant(player, catalyst, count)
            before = self.snapshot(player)
            action, code, _ = await self.rpc(peer, 'rpc_upgrade_stuff', key, back=back)
            self.assertEqual(action, 16)
            self.assertNotEqual(code, 0)
            self.assertEqual(self.snapshot(player), before)
        for target in (301711, 356008, 367051, 367055, 367057):
            costs = self.tw.get('stuff_items', target)['synthesis']
            await self.edit(player, lambda state: item_routing.grant_stacks(state, self.tw, costs, bind=1))
            self.assertEqual(await self.rpc(peer, 'rpc_compound_stuff', target, 1, back=back),
                             [10, 0, {'No': target}])
            failed = await self.rpc(peer, 'rpc_compound_stuff', target, 1, back=back)
            self.assertNotEqual(failed[1], 0)
        await self.restart()
        _, player = await self.resume(0)
        state = self.snapshot(player)
        for target in (301711, 356008, 367051, 367055, 367057):
            entries = item_entries(state[item_routing.destination(self.tw, target)])
            self.assertEqual([(v['wrap_count'], v['bind']) for _, v in entries if v['No'] == target],
                             [(1, 1)])

    async def test_flight_exit_and_two_suit_deadlines_across_sqlite_restart(self):
        peer, player = await self.new_peer(0, school=4, level=129)

        def prepare(state):
            pieces = wear(state, self.tw, stages=7)
            next(iter(pieces.values()))['passive_skill'] = 87

        await self.edit(player, prepare)
        tid = await self.cast(peer, player, 4201)
        self.assertNotIn(11569, player.combat.effects)
        await peer.call('rpc_combat_skill_end', [4201, 0, tid + 1])
        await peer.wait_for(lambda: 11569 in player.combat.effects)
        fx = player.combat.effects[11569]
        self.assertEqual((fx.row['level'], fx.duration), (129, 15))
        attrs = battle_math.player_attrs(player.actor)
        changed = buffs.adjust(attrs, player.combat.effects, player_tw=self.tw)
        for key in ('P_ATK_MIN', 'M_ATK_MIN', 'P_ATK_MAX', 'M_ATK_MAX'):
            self.assertEqual(changed[key] - attrs[key], fx.row[key])
        await self.cast(peer, player, 420)
        state = player.combat
        async with player.lock:
            # Same crossing as a damaging hit. Check the debit revision
            # itself, before an idle tick or logout could save a second time.
            maximum = attrs['HP_MAX']
            effects = state.effects.copy()
            now = time.time()
            battle_hits.suit_event(self.tw, battle_hits.suit_skills(player.actor, self.tw),
                                   effects, state.suit_cooldowns, now, player.actor.body.spaceno,
                                   before=maximum, hp=maximum // 3, maximum=maximum)
            receipt = await state.commit(self.world, player, now=now, effects=effects)
            await combat.finish(self.world, player, receipt)
            saved = player.actor.properties.snapshot_root('base', View.STORE)[combat.TIMERS]
            deadlines = {int(k): v['expires_at'] for k, v in json.loads(saved)['suit_cooldowns'].items()}
            self.assertEqual(deadlines, {8111: state.effects[8111].start + 30, 8138: now + 90})
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(player.combat.suit_cooldowns, deadlines)
        self.assertNotIn(11569, player.combat.effects)
        self.assertNotIn(combat.TIMERS, peer.props['base'])
        additions = {}
        battle_hits.cast_suits(self.world, player, None, {}, additions, time.time(), 424)
        self.assertNotIn(8111, additions)

    async def test_world_boss_skill_bonus(self):
        peer, player = await self.new_peer(0, school=1, level=129)
        public = self.world.p11_pve.public
        manager = public.manager
        manager._roll()
        manager.clock = lambda: manager.begin_ts
        await public.refresh()
        mob = next(m for m in public.actors.values() if m.template == 81052)
        await self.arrive(peer, player, 5, mob.body.position)
        await self.approach(peer, player, mob)
        eid = mob.entity.wire_id
        initial = mob.body.attrs['HP']
        with patch('hjyy.services.formula.random.random', return_value=.5):
            await self.cast(peer, player, 115, eid)
            cast = player.combat.cast
            point = self.tw.get('hit_points', '115_1_11502')
            args = (self.tw, 'player', battle_hits._combat_attrs(player.actor, self.tw),
                    mob.body.attrs, cast.row, cast.growth, point)
            normal = battle_math.calculate(*args, boss=False, config=self.config)
            expected = battle_math.calculate(*args, boss=True, config=self.config)
            self.assertGreater(expected.amount, normal.amount)
            await self.cue(peer, player, 115, 11502, eid)
            hit = await self.packet(peer, 115, 11502, eid)
            self.assertEqual(hit[4], expected.amount)
            self.assertEqual(initial - mob.body.attrs['HP'], expected.amount)
            await peer.call('rpc_combat_skill_end', [115, 0, cast.tid + 1])
    async def test_propagated_teammate_stun_once(self):
        # Two damage cues of one cast. 2104/107 lacks the control
        # immunity of the bats in Jiangnan's reservation 10032.
        peer, player = await self.new_peer(0, school=3, level=129)
        other, owner = await self.new_peer(1, school=1, level=129)
        await roles.Roles.team(self, [(peer, player), (other, owner)])
        target = await self.world.spawn_monster(2104, 107)
        await self.arrive(peer, player, 2104, target.body.position)
        await self.arrive(other, owner, 2104, target.body.position)
        await self.approach(other, owner, target)
        await peer.wait_for(lambda: owner.actor.guid in player.view.members)
        async with player.lock:
            effects, now = {}, time.time()
            buffs.apply(effects, self.tw, 16022, now, 2104, battle=True)
            change = battle_hits.next_attack(self.tw, effects, [], now, 2104)
            battle_hits.publish_suits(self.world, player, change, now)
        await other.wait_for(lambda: 16023 in owner.combat.effects)
        self.assertEqual(owner.combat.effects[16023].source_guid, player.actor.guid)
        eid = target.entity.wire_id
        with patch('hjyy.services.formula.random.random', return_value=.5):
            await self.cast(other, owner, 115, eid)
            await self.cue(other, owner, 115, 11502, eid)
            first = await self.packet(other, 115, 11502, eid)
            self.assertNotIn(16023, owner.combat.effects)
            stun = target.body.effects[1]
            self.assertEqual(stun.duration, 1)
            await self.cue(other, owner, 115, 11503, eid)
            second = await self.packet(other, 115, 11503, eid)
            self.assertGreater(first[4], second[4])
            self.assertEqual(target.body.effects[1].start, stun.start)

    async def duel_heal(self, mode):
        peer, healer = await self.new_peer(0, school=3, level=129)
        other, rival = await self.new_peer(1, school=1, level=129)
        await self.edit(healer, lambda state: equip(self.tw, state, 102320, 4))
        pid = healer.actor.entity.wire_id
        if mode is p11_spar:
            scene = self.tw.get('guild_declare_war', 1)['war_map'][0]
            point = next(r['position'] for r in self.tw.rows[f'spaces.s{scene}.navipoint'].values()
                         if r.get('position') and not mode.locate(self.tw, scene, r['position']).safe)
            for client, role in ((peer, healer), (other, rival)):
                await self.arrive(client, role, scene, point)
            await peer.wait_for(lambda: rival.actor.guid in peer.nearby)
            await other.wait_for(lambda: healer.actor.guid in other.nearby)
            await other.call('qiecuo_invite', pid)
            await peer.wait_rpc('arena_do_event', lambda d: d[0]['event'] == 27)
            await peer.call('qiecuo_reply', True)
            await peer.wait_for(lambda: peer.props['qiecuo']['is_in_qiecuo'])
        else:
            for client, role in ((peer, healer), (other, rival)):
                await self.arrive(client, role, 5)
                client.inbox.clear()
                result, = await self.rpc(client, 'lunjian_match', back='lunjian_do_event')
                self.assertEqual(result['errcode'], 1)
            await self.acknowledge_transfer([peer, other], [healer, rival])
            for client in (peer, other):
                await client.call('arena_prepare')
            await peer.wait_for(lambda: mode.battle_for(self.world, healer).state == mode.FIGHTING)
        battle = mode.battle_for(self.world, healer)
        original = self.snapshot(healer)['attr']['HP']
        hp, maximum = battle.vitals(healer)
        self.assertEqual(hp, maximum)
        async with healer.lock, rival.lock:
            low = maximum // 4
            self.assertEqual(mode.apply_damage(self.world, rival, healer, hp - low)['hp'], low)
        await peer.wait_for(lambda: peer.props['attr']['HP'] == low)
        await self.approach(other, rival, healer.actor)
        tid = await self.cast(peer, healer, 325, pid)
        self.assertIn(520130, healer.combat.effects)
        await peer.call('rpc_combat_skill_end', [325, 0, tid + 1])
        await self.cast(peer, healer, 324, pid)
        await self.cue(peer, healer, 324, 32401, pid)
        hit = await self.packet(peer, 324, 32401, pid)
        expected = min(maximum, low + hit[4])
        self.assertGreater(expected, low)
        await peer.wait_for(lambda: peer.props['attr']['HP'] == expected)
        await other.wait_for(lambda: other.nearby[healer.actor.guid]['attr']['HP'] == expected)
        self.assertEqual(battle.vitals(healer), (expected, maximum))
        self.assertEqual(self.snapshot(healer)['attr']['HP'], original)
        await other.call('arena_battle_end')
        if mode is p11_spar:
            await peer.wait_for(lambda: not peer.props['qiecuo']['is_in_qiecuo'])
        else:
            await peer.wait_for(lambda: battle.state == mode.SETTLED)
        await peer.wait_for(lambda: peer.props['attr']['HP'] == original)

    async def test_spar_cast_threshold_and_self_heal(self):
        await self.duel_heal(p11_spar)

    async def test_lunjian_cast_threshold_and_self_heal(self):
        self.use_lunjian_window()
        await self.duel_heal(lunjian_battle)

    async def test_airwall_owner_scene_copy_and_identity(self):
        peer, player = await self.new_peer(0, level=129)
        await roles.Roles.team(self, [(peer, player)])
        pid = player.actor.entity.wire_id
        spawn = self.tw.get('spaces.s2104.monster', 3)
        await self.arrive(peer, player, 2104, spawn['position'])
        boss = dungeon.dungeon_point(self.tw, 2104, 3, spawn['monster_no'],
                                     self.tw.get('scene_info', 2104)['level_min']).create(self.server)
        boss.body.hate[player.actor.guid] = 1
        # 2104 is Lv160. Attach an isolated instance lookup without lifting
        # the live 129 entry cap or changing any game table.
        self.assertFalse(self.mgr.supported(2104))
        inst = SimpleNamespace(spaceno=2104, space_id=self.server.codec.wire(player.space_id),
                               team_id=self.world.teams.by_member[pid].tid, member_online={pid: True},
                               members_in_space={pid}, boss_actors={boss.template: boss},
                               monsters={boss.guid: boss}, expires_at=self.mgr.clock() +
                               self.tw.get('scene_info', 2104)['duration'], destroyed=False,
                               wipe_in_progress=False, boss_in_combat=True)
        async def reset(mid, target):
            await self.keyword_call(peer, 'wanfa_do_event', mid=mid, event='reset_player_pos',
                                    data={'target_id': target})

        before = player.actor.body.position
        eid = boss.entity.wire_id
        await reset(eid, pid)
        await peer.wait_rpc('rpc_notice_pop')
        with patch.object(self.mgr, 'instance_for_player', return_value=inst):
            for mid, target in ((pid, pid), (eid, eid)):
                await reset(mid, target)
                await peer.wait_rpc('rpc_notice_pop')
                self.assertEqual(player.actor.body.position, before)
            await reset(eid, pid)
            point = self.tw.get('spaces.s2104.event', 48)
            await peer.wait_for(lambda: player.actor.body.position == point['tele_des'])
            self.assertEqual(player.actor.body.yaw, point['tele_face'])
