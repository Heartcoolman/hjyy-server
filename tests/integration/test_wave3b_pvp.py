"""TW 63.1.1.79, server-only draft. Disposable TCP clients and SQLite."""
from collections import ChainMap
from random import Random
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.config import ROOT
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b2_guild_force, day_play, secret_book
from hjyy.services import lunjian_battle as duel, lunjian_match as queue
from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair, p11_spar as spar
from hjyy.services import p11_treasure_guild_war as wars, p12_pvp_guild_gaps as gaps
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class Battles(Loopback):
    def extra_tables(self):
        # A local export is needed only until the reviewed supplement is merged.
        if 'spaces.s10005.npc' in self.tw.rows and 'spaces.s24001.patrol' in self.tw.rows:
            return
        root = ROOT / 'data/tw/supplements/tw-typed-wave3b-battlefields'
        if not root.is_dir():
            self.skipTest('Requires the TW 10005 and 24001 patrol export')
        extra = TwData.load(root=root)
        self.world.tw = self.tw = TwData(ChainMap(extra.rows, self.tw.rows))

    async def swing(self, a, source, target):
        # Registry loads a private module generation. Advance only its cast
        # clock, leaving deadlines, skill validation and the room clock intact.
        if not hasattr(self, 'cast_time'):
            self.cast_time = time.time()
            ns = self.routes.by_name['combat_skill_begin'].handler.__globals__
            self.enterContext(patch.dict(ns, time=SimpleNamespace(time=lambda: self.cast_time)))
        await a.wait_for(lambda: source.combat.pending_cd is None, desc='previous attack ended')
        actor = getattr(target, 'actor', target)
        await self.approach(a, source, actor)
        # Combat.tick expires stale casts on the wall clock. The defender's
        # first attack has no previous cooldown and follows a TCP round trip.
        self.cast_time = max(time.time(), self.cast_time, source.combat.deadlines.get(101, 0))
        eid = actor.entity.wire_id
        tid = source.combat.last_tid + 1
        xyz, yaw = list(source.actor.body.position), source.actor.body.yaw
        with patch('hjyy.services.formula.random.random', return_value=.5):
            result = await self.rpc(a, 'combat_skill_begin',
                                    [yaw, xyz, b'', 0, eid, b'', 0, 1, 101, tid, [], b'', []],
                                    back='rpc_combat_skill_begin_succ')
            self.assertEqual(result, [{'skill_tid': tid}])
            await a.call('combat_hit', tid + 1, [101, 10101, xyz, yaw, [[eid]], eid], {})
            await self.keyword_call(a, 'combat_skill_start_cd', skill_id=[101])
            await a.call('rpc_combat_skill_end', [101, 0, tid + 1])
            await a.wait_for(lambda: source.combat.last_ended and source.combat.last_ended[-1] == tid)

    async def exchange(self, a, left, b, right):
        for source, attacker, victim, role in ((a, left, b, right), (b, right, a, left)):
            guid = role.actor.guid
            maximum = victim.props['attr']['HP_MAX']
            self.assertEqual(victim.props['attr']['HP'], maximum)
            await self.swing(source, attacker, role)
            await victim.wait_for(lambda: 0 < victim.props['attr']['HP'] < maximum, desc='owner HP')
            await source.wait_for(lambda: source.nearby[guid]['attr']['HP'] ==
                                  victim.props['attr']['HP'], desc='opponent HP')
            self.assertEqual(self.snapshot(role)['attr']['HP'], maximum)

    async def test_all_tiers_match_and_recheck(self):
        a, role = await self.new_peer(0, level=19)
        await self.arrive(a, role, 5)
        self.enterContext(patch.object(duel.State, 'ensure_loop', autospec=True))
        for tier in range(1, 5):
            level = self.tw.get('lunjian_map', tier)['max_level']
            await self.level(role, level)
            event, = await self.rpc(a, 'lunjian_match', back='lunjian_do_event')
            self.assertEqual((event['event'], event['errcode']), (2, 1))
            entry = duel.state(self.world).queue[role.actor.guid]
            self.assertEqual(entry.tier, tier)
            await queue.tick(self.world, entry.joined + self.tw.get('lunjian', 1)['map_time_next_level'])
            self.assertEqual(entry.asked_map, tier < 4)
            self.assertTrue(entry.asked_wei)
            await queue.tick(self.world, entry.joined + self.tw.get('lunjian', 1)['no_map_time'])
            await a.wait_rpc('lunjian_do_event', lambda d: d[0]['event'] == 1)
            self.assertFalse(duel.state(self.world).queue)

    async def open_duel(self, level):
        a, left = await self.new_peer(0, level=level)
        b, right = await self.new_peer(1, level=level)
        for peer, role in ((a, left), (b, right)):
            await self.arrive(peer, role, 5)
            peer.inbox.clear()
            result, = await self.rpc(peer, 'lunjian_match', back='lunjian_do_event')
            self.assertEqual(result['errcode'], 1)
        await self.acknowledge_transfer([a, b], [left, right])
        battle = duel.battle_for(self.world, left)
        for peer in (a, b):
            await peer.call('arena_prepare')
        await a.wait_for(lambda: battle.state == duel.FIGHTING)
        await self.exchange(a, left, b, right)
        return a, left, b, right, battle

    async def test_duel_full_health_to_verdict(self):
        a, left, b, right, battle = await self.open_duel(19)
        while battle.state == duel.FIGHTING:
            before = b.props['attr']['HP']
            await self.swing(a, left, right)
            await b.wait_for(lambda: battle.state != duel.FIGHTING or b.props['attr']['HP'] < before)
        await b.wait_for(lambda: battle.state == duel.SETTLED)
        self.assertEqual(battle.winner, left.actor.guid)
        for peer, role in ((a, left), (b, right)):
            await peer.wait_for(lambda: peer.props['attr']['HP'] == peer.props['attr']['HP_MAX'])
            self.assertFalse(role.combat.dead)

    async def test_duel_upper_tier_concede_and_return(self):
        a, left, b, right, battle = await self.open_duel(129)
        await a.call('arena_battle_end')
        await b.wait_for(lambda: battle.state == duel.SETTLED)
        self.assertEqual((battle.winner, battle.reason), (right.actor.guid, 'concede'))
        for peer in (a, b):
            await peer.call('arena_leave_battle_space')
        await self.acknowledge_transfer([a, b], [left, right])
        self.assertEqual(left.actor.body.spaceno, 5)
        for peer in (a, b):
            self.assertEqual(peer.props['attr']['HP'], peer.props['attr']['HP_MAX'])

    async def test_duel_disconnect_clears_surviving_and_rejoining_health(self):
        a, left, b, right, battle = await self.open_duel(90)
        await b.close()
        self.open_peers.remove(b)
        await a.wait_for(lambda: right.session.char.id not in self.server.space.occupants)
        await a.wait_for(lambda: a.props['attr']['HP'] == a.props['attr']['HP_MAX'])
        b, right = await self.resume(1)
        self.assertEqual(b.props['attr']['HP'], b.props['attr']['HP_MAX'])
        self.assertIsNone(duel.battle_for(self.world, right))
        self.assertNotEqual(battle.state, duel.FIGHTING)

    async def open_spar(self):
        (a, left), (b, right), (c, other) = pairs = [await self.new_peer(i, level=19) for i in range(3)]
        scene = self.tw.get('guild_declare_war', 1)['war_map'][0]
        point = next(r['position'] for r in self.tw.rows[f'spaces.s{scene}.navipoint'].values()
                     if r.get('position') and not spar.locate(self.tw, scene, r['position']).safe)
        for peer, role in pairs:
            await self.arrive(peer, role, scene, point)
            peer.inbox.clear()
        await c.wait_for(lambda: len(c.nearby) == 2)
        coop.IDX_MAP[calculate_rpc_index('arena_do_event')] = 'arena_do_event'
        await a.call('qiecuo_invite', right.session.entity.wire_id)
        await b.wait_rpc('arena_do_event', lambda d: d[0]['event'] == 27)
        await b.call('qiecuo_reply', True)
        await a.wait_for(lambda: a.props['qiecuo']['is_in_qiecuo'])
        await self.exchange(a, left, b, right)
        for role in (left, right):
            self.assertEqual(c.nearby[role.actor.guid]['attr']['HP'], self.snapshot(role)['attr']['HP'])
        return pairs

    async def test_spar_exit_restores_the_pair(self):
        (a, left), (b, right), _ = await self.open_spar()
        await self.arrive(b, right, 7)
        for peer in (a, b):
            await peer.wait_for(lambda: not peer.props['qiecuo']['is_in_qiecuo'])
            await peer.wait_for(lambda: peer.props['attr']['HP'] == peer.props['attr']['HP_MAX'])

    async def test_spar_visible_to_pair_only_and_concede(self):
        pairs = await self.open_spar()
        (a, left), (b, right), _ = pairs
        await b.call('arena_battle_end')
        for peer, role in pairs[:2]:
            result, = await peer.wait_rpc('arena_do_event', lambda d: d[0]['event'] == 29)
            self.assertEqual(result['data']['win'][0]['pid'], left.session.entity.wire_id)
            await peer.wait_for(lambda: not peer.props['qiecuo']['is_in_qiecuo'])
            self.assertEqual(peer.props['attr']['HP'], peer.props['attr']['HP_MAX'])

    async def test_spar_lethal_skill_restores_both_health_bars(self):
        (a, left), (b, right), _ = await self.open_spar()
        while spar.battle_for(self.world, left):
            before = b.props['attr']['HP']
            await self.swing(a, left, right)
            await b.wait_for(lambda: not spar.battle_for(self.world, left) or b.props['attr']['HP'] < before)
        for peer, role in ((a, left), (b, right)):
            result, = await peer.wait_rpc('arena_do_event', lambda d: d[0]['event'] == 29)
            self.assertEqual(result['data']['lose'][0]['pid'], right.session.entity.wire_id)
            await peer.wait_for(lambda: peer.props['attr']['HP'] == peer.props['attr']['HP_MAX'])
            self.assertFalse(role.combat.dead)

    async def test_fair_spectator_private_room_and_exit(self):
        room = await self.arena_entry(fair.SINGLE)
        c, observer = await self.new_peer(2, level=80)
        await self.arrive(c, observer, 5)
        c.inbox.clear()
        one, two = [m.wire for m in self.members]
        args = [room.scene, self.server.codec.wire(room.raw), [], b'', [], [one], [two],
                [self.config.server_id] * 2]
        back = 'battle_watching_do_event'
        event, = await self.rpc(c, 'battle_watching_enter', *args, back=back)
        self.assertEqual(event['errcode'], 1)
        await self.pvp_tick(room.starts - self.now)
        await self.acknowledge_transfer([c], [observer])
        await c.wait_for(lambda: len(c.nearby) == 2)
        a, b = self.peers
        left, right = self.players
        self.assertEqual(observer.space_id, room.raw)
        self.assertNotIn(observer.actor.guid, a.nearby)
        self.assertNotIn(observer.actor.guid, b.nearby)
        coop.IDX_MAP[calculate_rpc_index('sync_by_id')] = 'sync_by_id'
        await c.call('combat_skill_begin', [0., list(observer.actor.body.position),
                     b'', 0, one, b'', 0, 1, 101, 1, [], b'', []])
        await self.swing(a, left, right)
        victim = right.actor.guid
        await c.wait_for(lambda: 0 < c.nearby[victim]['attr']['HP'] < self.members[1].maximum)
        await c.wait_rpc('sync_by_id', lambda d: d[:2] == [one, sync_event('BehitPacked')])
        self.assertEqual(observer.combat.last_tid, 0)
        self.assertNotIn('equip_stuffs_data', c.nearby[victim])
        await self.rpc(c, 'battle_watching_leave', back=back)
        await self.acknowledge_transfer([c], [observer])
        self.assertEqual(observer.actor.body.spaceno, 5)
        self.assertFalse(pvp.busy(self.world, observer))
        # Re-subscribe, then disconnect a fighter. The invalidated room
        # must release the spectator without requiring a manual leave.
        await self.rpc(c, 'battle_watching_enter', *args, back=back)
        await self.pvp_tick()
        await self.acknowledge_transfer([c], [observer])
        await b.close()
        self.open_peers.remove(b)
        await self.acknowledge_transfer([c], [observer])
        self.assertEqual(observer.actor.body.spaceno, 5)
        self.assertFalse(pvp.busy(self.world, observer))
        await c.wait_for(lambda: not c.props['battle_watching'], desc='spectator state cleared')
        self.assertFalse(c.props['battle_watching'])

    async def test_new_guild_battle_enters_flags_gathers_and_settles(self):
        self.extra_tables()
        await self.war_clock(1, 19, 45)  # Tuesday, guild_battle2_base.open_day
        self.enterContext(patch.object(gaps, 'time', wars.time))
        a, host = await self.new_peer(0, level=129)
        b, guest = await self.new_peer(1, level=129)
        first = await self.found_guild([host], level=4, funds=0, force=4)
        await self.found_guild([guest], seq=2, level=4, funds=0, force=5)
        sync = 'rpc_notify_guild_syn_data'
        coop.IDX_MAP[calculate_rpc_index(sync)] = sync
        await wars.tick(self.world, self.now)
        self.assertEqual(await self.scalar('SELECT count(*) FROM guild_conflict_members'), 0)
        for peer in (a, b):
            info = (await peer.wait_rpc(sync))[-1]['__cc_guild__']
            self.assertTrue(info['force_battle_2']['match'])
            self.assertFalse(info['force_battle'])
        back = 'rpc_guild_enter_force_battle2_space_back'
        for client in (a, b):
            result = await self.rpc(client, 'rpc_guild_enter_force_battle_space', back=back)
            self.assertEqual(result[0], 0)
        await self.acknowledge_transfer([a, b], [host, guest])
        self.assertEqual((host.actor.body.spaceno, guest.actor.body.spaceno), (10005, 10005))
        self.assertEqual(host.space_id, guest.space_id)
        war, = await self.server.db.chat(wars.current_wars, first, self.now, 'force')
        view = await self.server.db.chat(wars.guild_projection, self.server.codec, self.tw, first, self.now)
        self.assertTrue(view['force_battle_2']['match'])
        self.assertFalse(view['force_battle'])
        rules = self.tw.get('guild_battle2_base', 1)
        self.enterContext(patch.object(wars, 'RANDOM', Random(1)))
        self.now += rules['prep_time'] * 60
        await wars.tick(self.world, self.now)
        number, point = next((i, r) for i, r in wars.force_points(self.tw, war, self.now)
                             if not r.get('default_point'))
        x, y, z = point['point_position']
        await self.move_to(host, (x, y - point['hight'], z))
        await a.wait_for(lambda: any(v[0] == b'BattleNpc' for v in a.scene_objects.values()))
        action = 'guild_force_battle_build_flag'
        result, = await self.rpc(a, action, back=action + '_back')
        self.assertEqual(result['errcode'], 0)
        self.now += rules['unlock_time']
        await wars.tick(self.world, self.now)
        self.assertEqual(await self.scalar('SELECT point FROM guild_force_points'), number)
        self.assertEqual(await self.scalar('SELECT host_score FROM guild_conflicts'), rules['occupy_team_score'])
        # Build item 4 directly using what these two resource fields pay.
        # No material stacks are seeded. Gather until each real cost is met.
        item = self.tw.get('guild_battle2_shop', 4)
        self.assertEqual(item['button_type'], 3)
        for token, cost in item['cost']:
            deposits = wars._hub(self.world).chests[war['id']]
            while True:
                state = await self.server.db.chat(gaps._force_data, war, first)
                if state['resource'].get(token, 0) >= cost:
                    break
                obj = next(o for o in deposits.values() if any(
                    code == token and chance == 1 for code, _, chance in
                    self.tw.get('guild_battle2_interact', f'{o.template}_1').get('profit', ())))
                await self.approach(a, host, obj)
                await a.wait_for(lambda: obj.guid in a.scene_objects)
                wire = a.scene_objects[obj.guid][1]
                self.assertEqual(await self.rpc(a, 'rpc_interactcom_collect', wire, b'',
                                               back='rpc_interactcom_collect_back'), [0])
                self.now += self.tw.get('collection_stuffs', 100065)['duration']
                await wars.tick(self.world, self.now)
                self.assertNotIn(obj.placement, deposits)
        await a.drain()
        coop.IDX_MAP[calculate_rpc_index('rpc_guild_force_battle_service')] = 'rpc_guild_force_battle_service'
        await a.call('guild_force_battle_use_material', item['item_id'], number)
        response, = await a.wait_rpc('rpc_guild_force_battle_service')
        for token, cost in item['cost']:
            self.assertEqual(response['resource'][token], state['resource'][token] - cost)
        self.assertFalse(response['material'])
        saved = await self.server.db.chat(gaps._force_data, war, first)
        self.assertEqual(saved['builds'][number][item['item_id']], 1)
        for i, row in wars.force_points(self.tw, war, self.now):
            if row.get('default_point') == 1 or i == number:
                continue
            x, y, z = row['point_position']
            await self.move_to(host, (x, y - row['hight'], z))
            result, = await self.rpc(a, action, back=action + '_back')
            self.assertEqual(result['errcode'], 0)
            self.now += rules['unlock_time']
            await wars.tick(self.world, self.now)
        self.assertLess(self.now, war['ends'])
        await self.acknowledge_transfer([a, b], [host, guest])
        self.assertEqual(await self.scalar('SELECT winner FROM guild_conflicts'), first)
        self.assertGreater(await self.scalar('SELECT count(*) FROM guild_force_vault'), 0)

    async def test_zhulu_moving_soldier_general_and_cart(self):
        self.extra_tables()
        room = await self.arena_entry(pvp.MOBA)
        a, b = self.peers
        left, right = self.players
        me, foe = self.members
        coop.IDX_MAP[calculate_rpc_index('rpc_common_play_do_event')] = 'rpc_common_play_do_event'
        line = self.tw.get('zhulu_soldier_line', 1)
        await self.pvp_tick(room.starts - self.now + line['time_soldier1'])
        unit = next(u for u in room.units.values() if u.line and u.camp == foe.camp)
        soldier = unit.actor
        start = soldier.body.position
        for peer in (a, b):
            await peer.wait_for(lambda: soldier.guid in peer.scene_objects)
        await self.pvp_tick(1)
        self.assertNotEqual(soldier.body.position, start)
        self.assertFalse(pvp.valid_party(right, soldier, self.tw.get('skill', '101_1')))
        await self.approach(a, left, soldier)
        wire = a.scene_objects[soldier.guid][1]
        await a.call('combat_change_target', wire)
        await a.wait_for(lambda: left.combat.target == wire)
        before = soldier.body.attrs['HP_MAX']
        self.assertEqual(before, soldier.body.attrs['HP'])
        await self.swing(a, left, soldier)
        for peer in (a, b):
            await peer.wait_for(lambda: peer.scene_objects[soldier.guid][2]['attr']['HP'] < before)
        general = next(u.actor for u in room.units.values() if u.general == 1)
        for obj in (general, room.engines[foe.camp]):
            self.assertEqual(obj.body.attrs['HP'], obj.body.attrs['HP_MAX'])
            while obj.guid in room.units:
                before = obj.body.attrs['HP']
                await self.swing(a, left, obj)
                self.assertLess(obj.body.attrs['HP'], before)
            await self.pvp_tick()
            if obj is general:
                for peer in (a, b):
                    _, data = await peer.wait_rpc('rpc_common_play_do_event', lambda d: d[0] == b'21')
                    self.assertEqual((data['point'], data['killer_camp']), (1, 3000 + me.camp))
                self.assertEqual(room.barracks[1], 3000 + me.camp)
                await self.pvp_tick(line['interval_soldier9'])
                reinforcements = [u for u in room.units.values() if u.line in (9, 10)]
                self.assertEqual([u.camp for u in reinforcements], [me.camp])
                self.assertEqual(reinforcements[0].actor.entity.kind, 'BattleNpc')
        self.assertEqual((room.winner, room.phase), (me.camp, pvp.DONE))
        self.assertEqual(me.capture, 1)
        self.assertEqual(me.siege, room.engines[foe.camp].body.attrs['HP_MAX'])
        self.assertLess(self.now, room.deadline)

    async def test_fair_selected_book_affects_only_owner_room_snapshot(self):
        self.arena_clock(fair.SINGLE)
        a, left = await self.new_peer(0, level=80)
        b, right = await self.new_peer(1, level=80)
        for peer, role in ((a, left), (b, right)):
            await self.arrive(peer, role, 5)
            peer.inbox.clear()
        def learn(data):
            secret_book.SecretBookBag.load(self.tw).grant(data, 320001, 1)
            self.assertEqual(secret_book.activate(data, self.tw, 320001), 0)
        await self.edit(left, learn)
        before = self.snapshot(left)['secret_book']
        key, = (k for k, book in before.items() if isinstance(book, dict) and book.get('No') == 320001)
        name = 'rpc_secret_book_fair_lunjian_equip'
        self.assertEqual(await self.rpc(a, name, {key: 1}, back=name + '_back'), [0])
        for peer in (a, b):
            await self.rpc(peer, 'fair_lunjian_match', fair.SINGLE, back='fair_lunjian_do_event')
        await self.pvp_tick()
        await self.acknowledge_transfer([a, b], [left, right])
        await self.pvp_tick()
        room = pvp.battle_for(self.world, left)
        mine, theirs = (room.members[p.session.char.id] for p in (left, right))
        self.assertEqual(mine.maximum - theirs.maximum, self.tw.get('secret_book', 320001)['HP_MAX'])
        await b.wait_for(lambda: b.nearby[left.actor.guid]['attr']['HP_MAX'] == mine.maximum)
        self.assertEqual(self.snapshot(left)['secret_book'], before)
        self.assertNotIn('secret_book', b.nearby[left.actor.guid])

    async def test_force_daily_panel_today_only(self):
        a, player = await self.new_peer(0, level=80)
        row = self.tw.get('force_richang_task', 1)
        force, = row['forces']
        now = int(time.time())
        def turn_in(data):
            b2_guild_force.begin_cycle(data, self.tw, force, row['id'], now)
            tid = str(row['task'])
            task = self.tw.get('tasks', data['tasks_data'][tid]['No'])
            data['tasks_data'][tid]['kill_special_monsters_num'] = dict(zip(
                task['kill_special_monsters_no'], task['kill_special_monsters_num']))
            b2_guild_force.finish_cycle(data, self.tw, tid, player.actor.body, now)
        await self.edit(player, turn_in)
        panel, = await self.rpc(a, 'get_force_data', force, back='get_force_data')
        self.assertEqual(panel['force_task'][row['id']], 1)
        await self.edit(player, lambda data: data['cycled_tasks_data'][str(row['task'])].update(
            game_day=day_play.game_day(self.tw, now).toordinal() - 1))
        panel, = await self.rpc(a, 'get_force_data', force, back='get_force_data')
        self.assertEqual(panel['force_task'][row['id']], 0)
