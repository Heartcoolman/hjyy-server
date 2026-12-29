"""S6. TW 63.1.1.79. Time, positioning, guild fixtures and pre-hit HP are controlled.

fair_lunjian_service:187 and ArenaService:212 give the request/result pair.
battle_moba_service:639 confirms replacement. misc_service:121 spells gauanzhan.
guild_bank_handler:77-106, guild_declare_service:329-409 and the revival
chooser:35 supply the guild calls. No match outcome is submitted by a peer.
"""
import asyncio
import json
import math
from random import Random
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import mail, p10_scene, p11_battlefield as pvp, p11_fair_lunjian as fair
from hjyy.services import p11_spar, p12_pvp_guild_gaps as gaps, recovery
from hjyy.storage import guild as store
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class Battles(Loopback):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('arena_do_event', 'chiji_do_event', 'battlefield_moba_do_event',
                     'rpc_show_client_tip', 'rpc_notify_guild_declare_war_alliance_invite_war'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name

    async def battle_event(self, peer, name, event):
        result, = await peer.wait_rpc(name + '_do_event', lambda x: x[0]['event'] == event)
        return result

    async def verdicts(self, room):
        rows = await self.server.db.chat(lambda db: list(db.execute(
            'SELECT pid,verdict,settled FROM p11_results WHERE battle=?', (room.raw.hex(),))))
        self.assertEqual(len(rows), len(room.members))
        self.assertEqual({pid for pid, _, ok in rows if ok}, set(room.members))
        for pid, raw, _ in rows:
            verdict = json.loads(raw)
            self.assertEqual(verdict['result'], 1 if room.members[pid].camp == room.winner else -1)
            self.assertEqual(verdict['after'], room.results[pid]['after'])

    async def check_fair(self, room, peers, roles):
        cut = len(roles) // 2
        await self.pvp_tick(room.starts - self.now)
        self.assertEqual(room.phase, pvp.FIGHT)
        # The eventual losing side disconnects before the terminal hit.
        member = room.members[roles[-1].session.char.id]
        member.hp = 1
        peers[-1], roles[-1] = await self.reconnect(peers[-1], roles[-1], len(peers) - 1)
        await self.acknowledge_transfer(peers[-1:], roles[-1:])
        self.assertIs(member.player, roles[-1])
        self.assertEqual((member.hp, roles[-1].space_id), (1, room.raw))
        for role in roles[cut:-1]:
            room.members[role.session.char.id].hp = 1
            await self.move_to(role, roles[-1].actor.body.position)
        await self.hit(peers[0], roles[0], *(role.actor for role in roles[cut:]))
        await peers[0].wait_for(lambda: room.phase == pvp.ENDED, desc='terminal blow')
        await self.pvp_tick()
        self.assertEqual(room.phase, pvp.DONE)
        results = await asyncio.gather(*(self.battle_event(peer, 'arena', 4) for peer in peers))
        self.assertEqual(results, [results[0]] * len(peers))
        data = results[0]['data']
        self.assertFalse(data['tie'])
        for key, side in (('win', roles[:cut]), ('lose', roles[cut:])):
            self.assertCountEqual([v['pid'] for v in data[key]], [r.session.entity.wire_id for r in side])
            for role in side:
                score = next(v['after_arena_score'] for v in data[key] if v['pid'] == role.session.entity.wire_id)
                self.assertEqual(self.snapshot(role)['p11_pvp'][room.key]['score'], score)
        await self.verdicts(room)
        saved = [self.snapshot(r)['p11_pvp'][room.key] for r in roles]
        await self.pvp_tick(self.tw.get('lunjian', 1)['back_time'])
        await self.acknowledge_transfer(peers, roles)
        await self.restart()
        for index, expected in enumerate(saved):
            peer, role = await self.resume(index)
            self.assertEqual(self.snapshot(role)['p11_pvp'][room.key], expected)
            self.assertEqual(peer.props[fair.ROOT]['score'], expected['score'])
        await self.verdicts(room)

    async def test_s6_duel_rebind_and_restart(self):
        room = await self.arena_entry(fair.SINGLE)
        await self.check_fair(room, self.peers, self.players)

    async def test_s6_six_players_one_result_across_reconnect(self):
        self.arena_clock(fair.TEAM)
        players = await self.create_squad(0) + await self.create_squad(3)
        peers, roles = map(list, zip(*players))
        for leader in (peers[0], peers[3]):
            result, = await self.rpc(leader, 'fair_lunjian_match', fair.TEAM, back='fair_lunjian_do_event')
            self.assertEqual(result['errcode'], 0)
        await self.pvp_tick()
        room = pvp.battle_for(self.world, roles[0])
        await self.acknowledge_transfer(peers, roles)
        await self.pvp_tick()
        await self.check_fair(room, peers, roles)

    async def guild_rpc(self, peer, name, *args, code=0):
        reply = await self.rpc(peer, name, *args, back=name + '_back')
        self.assertEqual(reply[0], code, (name, reply))
        return reply[-1]

    async def test_s6_shared_deposit_capacity_access_restart_and_return(self):
        a, leader = await self.new_peer(0, level=129)
        b, member = await self.new_peer(1, level=129)
        conf = self.tw.get('guild_bank_conf', 1)
        cost = conf['explore_cost'][0]
        gid = await self.found_guild([leader, member], funds=cost)
        number = self.tw.get('guild_bank_type_stuffs', 1)['item_number'][0]
        key = await self.grant(member, number, 2)
        expand = 'rpc_guild_bank_expand_capacity'
        power = self.tw.get('guild_op_permission', 6)['cangku_power']
        await self.guild_rpc(b, expand, 1, code=gaps.NO_SET)
        self.assertEqual((await self.server.db.chat(store.assets, gid))[0], cost)
        await asyncio.gather(self.guild_rpc(a, expand, 1),
                             self.guild_rpc(b, 'rpc_guild_add_stuff_to_bank', key, 2))
        self.assertEqual((await self.server.db.chat(store.assets, gid))[0], 0)
        await self.guild_rpc(a, expand, 1, code=gaps.SHORT_FUNDS)
        await self.guild_rpc(a, 'rpc_guild_bank_set_authority', 1, power, 1)
        self.assertEqual(self.item_count(member, number), 0)
        await self.restart()
        a, leader = await self.resume(0)
        b, member = await self.resume(1)
        get = 'rpc_get_guild_bank_stuffs_data'
        info = (await self.guild_rpc(a, get, [1]))['__cc_par_bank__'][1]
        self.assertEqual((info['capacity'], info['fetch_level'], info['dkp']),
                         (conf['origh_number'] + 5, power, 1))
        slot, = info['bag']
        self.assertEqual(info['bag'][slot], {'No': number, 'c': 2, 'o': member.session.entity.wire_id})
        if isinstance(slot, str):
            slot = slot.encode()
        give = 'rpc_guild_bank_give_back_stuff'
        await self.guild_rpc(b, give, slot, 2, 1, code=gaps.NO_SET)
        await self.guild_rpc(a, give, slot, 2, 1)
        await self.guild_rpc(a, give, slot, 2, 1, code=gaps.MISSING)
        self.assertFalse((await self.guild_rpc(b, get, [1]))['__cc_par_bank__'][1]['bag'])
        query = " FROM character_emails WHERE source='p12_guild_bank'"
        self.assertEqual(await self.scalar('SELECT count(*)' + query), 1)
        self.assertEqual(await self.scalar('SELECT character_id' + query), member.session.char.id.hex())
        eid = await self.scalar('SELECT eid' + query)
        await self.guild_rpc(b, 'rpc_email_receive_email_reward', mail.GUILD_EMAIL, eid)
        self.assertEqual(self.item_count(member, number), 2)
        self.assertEqual(self.item_count(leader, number), 0)

    async def test_s6_alliance_declaration_revival_and_avoidance(self):
        wars = await self.war_clock()
        self.enterContext(patch.object(gaps, 'time', wars.time))
        # The guild clock is controlled separately. Keep the 1 HP fixture stable until the hit.
        self.enterContext(patch.object(recovery, 'wall_ms', return_value=recovery.wall_ms()))
        rules = self.tw.get('guild_declare_war', 1)
        money = rules['war_fee_normal'] * 2
        pairs = [await self.new_peer(i, level=129) for i in range(3)]
        (a, host), (b, rival), (c, ally) = pairs
        gids = [await self.found_guild([r], seq=i + 1, level=4, force=force, funds=money)
                for i, ((_, r), force) in enumerate(zip(pairs, (4, 5, 6)))]
        source, target, friend = map(self.server.codec.wire, gids)
        prefix = gaps.WAR_PREFIX
        await self.guild_rpc(a, prefix + 'apply_alliance', friend)
        await self.guild_rpc(c, prefix + 'reply_alliance_application', source, True)
        await self.guild_rpc(c, prefix + 'cancel_alliance', source, code=233289)
        declare = prefix + 'to_other_guild'
        await self.guild_rpc(a, declare, target, 0, 0)
        await self.guild_rpc(a, declare, target, 0, 0, code=wars.DUPLICATE)
        self.assertEqual((await self.server.db.chat(store.assets, gids[0]))[0], money - rules['war_fee_normal'])
        await self.guild_rpc(a, prefix + 'invite_alliance_to_war', target)
        invitation = await c.wait_rpc('rpc_notify_guild_declare_war_alliance_invite_war')
        self.assertEqual(invitation[-1]['opponent_gid'], target)
        for code in (0, 233321):
            reply = await self.rpc(c, gaps.ENTER, source, target, back=prefix + 'enter_alliance_battle_back')
            self.assertEqual(reply[0], code)
        self.assertEqual((await self.server.db.chat(store.assets, gids[2]))[0], money - rules['ally_war_fee'])
        scene = rules['war_map'][0]
        rows = self.tw.rows[f'spaces.s{scene}.navipoint'].values()
        point = next(p['position'] for p in rows if p.get('position') and p.get('No') != 11
                     and not p11_spar.locate(self.tw, scene, p['position']).safe)
        revive = next(p['position'] for p in rows if p.get('No') == 11)
        for peer, role in pairs:
            await self.arrive(peer, role, scene, point)
        self.now += max(self.tw.get('safe_area_config', 1)[k] for k in ('protect_time', 'protect_time_scene')) + 1
        await self.edit(rival, lambda d: d['attr'].update(HP=1))
        await self.hit(a, host, rival.actor)
        await b.wait_for(lambda: rival.combat.dead, desc='guild war death')
        self.assertEqual(await self.scalar('SELECT host_score FROM guild_conflicts'), rules['kill_score'])
        choose = prefix + 'choose_revive_place'
        await b.call(choose, list(point))
        await b.wait_rpc('rpc_show_client_tip', lambda args: args[0]['text_id'] == wars.WRONG_SPACE)
        self.assertTrue(rival.combat.dead)
        self.now += rules['revive_time']
        await b.call(choose, list(revive))
        await b.wait_for(lambda: not rival.combat.dead, desc='chosen revival point')
        self.assertEqual(tuple(rival.actor.body.position), revive)
        no = rules['avoid_war_item']
        await self.grant(rival, no, 2)
        avoid = prefix + 'use_avoid_war_stuff'
        await b.call(avoid)
        await b.wait_rpc('rpc_show_client_tip', lambda args: args[0]['text_id'] == 233194)
        self.assertEqual(self.item_count(rival, no), 2)
        self.now = await self.scalar('SELECT ends FROM guild_conflicts')
        await wars.tick(self.world, self.now)
        self.assertEqual(await self.scalar('SELECT winner FROM guild_conflicts WHERE closed=1'), gids[0])
        await b.call(avoid)
        await b.call(avoid)
        await b.wait_rpc('rpc_show_client_tip', lambda args: args[0]['text_id'] == 233195)
        self.assertEqual(self.item_count(rival, no), 1)
        self.assertEqual(await self.scalar('SELECT gid FROM p12_guild_avoid'), gids[1])

    async def test_s6_force_flag_credit_offline_opponent(self):
        wars = await self.war_clock(3, 19, 45)
        a, host = await self.new_peer(0, level=129)
        b, rival = await self.new_peer(1, level=129)
        guild = await self.found_guild([host], level=4, funds=90_000_000, force=4)
        await self.found_guild([rival], level=4, funds=90_000_000, seq=2, force=5)
        for peer in (a, b):
            await self.guild_rpc(peer, 'rpc_guild_enter_force_battle_space')
        await self.acknowledge_transfer([a, b], [host, rival])
        self.assertEqual(host.space_id, rival.space_id)
        cfg = self.tw.get('guild_force_battle_base', 1)
        war, = await self.server.db.chat(wars.current_wars, guild, self.now, 'force')
        self.now = war['ends'] - cfg['last_time'] * 60
        point, row = next(wars.force_points(self.tw, war, self.now))
        x, y, z = row['point_position']
        await self.move_to(host, (x, y - row['hight'], z))
        flag = 'guild_force_battle_build_flag'
        result, = await self.rpc(a, flag, back=flag + '_back')
        self.assertEqual(result['errcode'], 0)
        self.now += cfg['unlock_time']
        await wars.tick(self.world, self.now)
        self.assertEqual(await self.scalar('SELECT point FROM guild_force_points'), point)
        pid = rival.session.char.id
        await b.close()
        self.open_peers.remove(b)
        await a.wait_for(lambda: pid not in self.server.space.occupants, desc='rival logout')
        self.now = war['ends']
        await wars.tick(self.world, self.now)
        await self.acknowledge_transfer([a], [host])
        self.assertEqual(await self.scalar('SELECT winner FROM guild_conflicts'), guild)
        query = 'SELECT count(*) FROM guild_conflict_members WHERE credited=1'
        self.assertEqual(await self.scalar(query), 1)
        b, rival = await self.resume(1)
        await b.wait_for(lambda: b.props['day_play']['play_times'].get(14) == 1, desc='offline force credit')
        await wars.tick(self.world, self.now + 1)
        self.assertEqual(await self.scalar(query), 2)
        for role in (host, rival):
            self.assertEqual(self.snapshot(role)['day_play']['play_times'][14], 1)

    async def queue_peers(self, mode, size):
        self.arena_clock(mode)
        self.enterContext(patch.object(gaps, 'time', pvp.time))
        pairs = [await self.new_peer(i, level=80) for i in range(size)]
        for peer, role in pairs:
            await self.arrive(peer, role, 5)
            peer.inbox.clear()
        self.peers, self.players = map(list, zip(*pairs))

    async def open_room(self, wait):
        await self.pvp_tick(wait)
        room = pvp.battle_for(self.world, self.players[0])
        self.assertEqual(len(room.members), len(self.peers))
        await self.acknowledge_transfer(self.peers, self.players)
        await self.pvp_tick()
        await self.pvp_tick(room.starts - self.now)
        self.assertEqual(room.phase, pvp.FIGHT)
        return room

    async def test_s6_zhulu_tactic_reports_idle_substitution_and_score(self):
        await self.queue_peers(pvp.MOBA, 4)
        field = pvp.MOBA
        cfg = self.tw.get('zhulu_reborn_param', 1)

        async def queue(peer):
            result, = await self.rpc(peer, field + '_match', back=field + '_do_event')
            self.assertEqual(result['errcode'], 0)

        for peer in self.peers:
            await queue(peer)
        room = await self.open_room(self.tw.get('battlefield_map', pvp.MAP[field])['pool_1_wait_time'])
        a, host = self.peers[0], self.players[0]
        me = room.members[host.session.char.id]
        ally, = [m for m in room.side(me.camp) if m != me]
        enemy = next(m for m in room.members.values() if m.camp != me.camp)
        point = self.tw.get('spaces.s24001.interactPointStuff', 1)
        self.assertEqual(room.points[1].body.position, point['position'])
        await self.move_to(host, point['position'])
        await self.pvp_tick()
        self.assertNotIn(1, room.points)
        component = self.tw.get('components', f"{point['No']}_{point['state']}")
        self.assertTrue(set(component['buff']) <= me.effects.keys())
        await self.pvp_tick(cfg['guaji_delay'] + 5)
        await a.call('battlefield_moba_add_hangup_time', 50, False)
        await self.battle_event(a, field, 33)
        self.assertEqual(me.hangup_seconds, 5)
        await a.call('battlefield_moba_end_hangup')
        await a.call('battlefield_moba_report', ally.wire)
        self.assertEqual((await self.battle_event(a, field, 19))['errcode'], 108894)
        self.assertFalse(me.hung_up)
        for target, code in ((ally, 108895), (enemy, 108896)):
            await a.call('battlefield_moba_report', target.wire)
            await a.wait_rpc('rpc_show_client_tip', lambda v: v[0]['text_id'] == code)
        index = self.players.index(ally.player)
        old = self.peers[index]
        await old.close()
        self.open_peers.remove(old)
        await a.wait_for(lambda: ally.player is None, desc='offline teammate')
        await self.pvp_tick()
        c, extra = await self.new_peer(4, level=80)
        await self.arrive(c, extra, 5)
        c.inbox.clear()
        await queue(c)
        await self.pvp_tick(cfg['start_kick_time'])
        invite, = await c.wait_rpc(field + '_do_event', lambda r: r[0]['errcode'] == 129303)
        self.assertEqual(invite['data']['group_id'], me.camp)
        await c.call(gaps.SUPPLEMENT, True, invite['data']['tid'], me.camp)
        await self.acknowledge_transfer([c], [extra])
        await self.battle_event(c, field, 34)
        self.assertNotIn(ally.raw, room.members)
        self.assertEqual(c.props[field]['is_supplement'], 1)
        self.peers[index], self.players[index] = c, extra
        enemy.hp = 1
        await self.hit(a, host, enemy.player.actor)
        await a.wait_for(lambda: enemy.hp == 0, desc='zhulu lethal hit')
        await self.pvp_tick(room.deadline - self.now)
        self.assertEqual(room.winner, me.camp)
        scores = await asyncio.gather(*(self.battle_event(peer, field, 28) for peer in self.peers))
        self.assertEqual(scores, [scores[0]] * len(self.peers))
        self.assertEqual({s['id'] for s in scores[0]['data']}, {m.wire for m in room.members.values()})
        await self.verdicts(room)
        await self.restart()
        for i in range(5):
            peer, role = await self.resume(i)
            if i == index:
                self.assertNotIn(role.session.char.id, room.results)
            else:
                self.assertEqual(peer.props[field]['season_score'], room.results[role.session.char.id]['after'])

    async def test_s6_sword_tomb_fake_death_circle_spectate_and_restart(self):
        await self.queue_peers(pvp.CHIJI, 3)
        a, b, c = self.peers
        viewer, buddy, enemy = self.players
        src, dst = viewer.session.entity.wire_id, buddy.session.entity.wire_id
        teams = self.world.teams
        await a.call('team_create', 5)
        await a.wait_for(lambda: src in teams.by_member)
        await a.call('team_invite', dst, self.config.server_id)
        await b.wait_for(lambda: (src, dst) in teams.invitations)
        await b.call('team_deal_invite', src, '0', {})
        await a.wait_for(lambda: dst in teams.by_member[src].profiles)
        cfg = self.tw.get(pvp.GROUND, 1)
        for peer in (a, c):
            ack = await self.rpc(peer, 'match_match', cfg['match_id'], back='match_rpc_event')
            self.assertEqual(ack[0], 0)
        # Reproducible location of the armor chest, actual TW reward draw.
        self.enterContext(patch.object(fair, 'RANDOM', Random(37)))
        room = await self.open_room(self.tw.get('match_param', cfg['match_id'])['time_node'])
        me, ally, foe = (room.members[p.session.char.id] for p in self.players)
        self.assertEqual(me.camp, ally.camp)
        self.assertNotEqual(foe.camp, me.camp)
        spawn = list(pvp._aircraft(self.tw, room, 0))
        for peer in self.peers:
            await peer.call('chiji_leave_feiting', spawn)
        await a.wait_for(lambda: not any(m.flying for m in room.members.values()))
        await self.approach(a, viewer, enemy.actor)
        await c.call('emotion_begin', cfg['zhuangsi'][0])
        await c.wait_for(lambda: p10_scene.local(self.world, enemy).emotion, desc='accepted emotion')
        await self.pvp_tick()
        # Regression: the initial observer snapshot has no private emotion
        # parent. The first update must create only the public projection.
        await a.wait_for(lambda: a.nearby.get(enemy.actor.guid, {}).get('emotion') == {'fake_dead': True},
                         desc='observer emotion')
        await a.call('chiji_add_fake_dead_buff', foe.wire)
        await a.wait_for(lambda: cfg['fake_dead_buff'] in me.effects, desc='pretending stun')
        self.assertGreater(foe.hp, 0)
        await self.pvp_tick()
        await a.wait_for(lambda: a.nearby[enemy.actor.guid]['emotion'] == {'fake_dead': False})
        # An alive player cannot inspect even a teammate's equipment.
        query = 'rpc_chiji_gauanzhan_equips'
        back = 'rpc_chiji_get_avatar_equips_back'
        self.assertEqual(await self.rpc(a, query, dst, back=back), [{}])
        await a.wait_rpc('rpc_show_client_tip', lambda x: x[0]['text_id'] == 127151)
        no, pos, reward = next(row for row in room.loot.values() if row[2] == 68077)
        await self.move_to(buddy, pos)
        await b.wait_for(lambda: any(o.template == no and o.body.position == pos for o in room.boxes.values()))
        box = next(o for o in room.boxes.values() if o.template == no and o.body.position == pos)
        await self.approach(b, buddy, box)
        choose = next(k for k in box.properties.snapshot_root('chiji_stuffs', View.OWNER)
                      if k in self.tw.rows['equips'])
        self.assertIn(choose, [n for n, _, _ in self.tw.get('rewards', reward)['random_stuff_list'][0]])
        operation = 'chiji_stuff_operation_back'
        reply = await self.rpc(b, 'rpc_pick_up_chiji_stuff', box.entity.wire_id, choose, back=operation)
        self.assertEqual(reply[1], 0)
        key = next(iter(ally.spare))
        self.assertEqual((await self.rpc(b, 'rpc_equip_chiji_stuff', key, back=operation))[1], 0)
        areas = self.tw.rows['spaces.s4006.interactAreaStuff']
        center = areas[82]['center_coordinate']
        edge = max((v['center_coordinate'] for v in areas.values()), key=lambda v: math.dist(v, center))
        for role, point in ((viewer, edge), (buddy, center), (enemy, center)):
            await self.move_to(role, point)
        first, second = cfg['circle_time'][:2]
        await self.pvp_tick(first[0])
        self.assertEqual(me.hp, me.maximum)
        await self.pvp_tick(second[0] - first[0] - 1)
        self.assertEqual((me.hp, room.phase), (0, pvp.FIGHT))
        await a.call('rpc_chiji_guanzhan_avatar', foe.wire)
        await a.wait_rpc('rpc_show_client_tip', lambda x: x[0]['text_id'] == 127151)
        await a.call('rpc_chiji_guanzhan_avatar', dst)
        await a.wait_for(lambda: getattr(me, 'watching', None) == ally.raw)
        gear, = await self.rpc(a, query, dst, back=back)
        self.assertEqual(set(gear), {key})
        self.assertEqual(gear[key]['No'], choose)
        self.assertNotIn('BASE_ATTR_RATE', gear[key])
        self.assertEqual(await self.rpc(a, query, foe.wire, back=back), [{}])
        await self.move_to(enemy, edge)
        await self.pvp_tick(cfg['circle_time'][2][0] - second[0])
        self.assertEqual((room.phase, room.winner), (pvp.DONE, ally.camp))
        await self.verdicts(room)
        await self.restart()
        for i in range(3):
            peer, role = await self.resume(i)
            result = room.results[role.session.char.id]
            self.assertEqual(peer.props[pvp.CHIJI]['season_score'], result['after'])
            self.assertFalse(peer.props[pvp.CHIJI]['chiji_stuffs_data'])
