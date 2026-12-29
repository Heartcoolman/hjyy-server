"""S4/S5 • 63.1.1.79. Disposable teams, encounter positions, clocks and HP.
Scene gates: scene_info.level_min / instance_guide.member_limit / fuben_rewards.boss_no.
Client calls: imp_space:321, instance_service:203–259, dungeon_rescue_service:94–299,
skill_helper:139–283, imp_team:63–72, imp_bandit_boss:9, treasure_player_float:57–64.
All player actions including kills and claims cross the socket.
"""
import asyncio
import json
import time
from random import Random
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import bandit_boss, battle_effects, battle_range, dungeon, mail, p11_dmj as dmj
from hjyy.services import p12_combat_dungeon_gaps as controls
from hjyy.storage import guild as guild_store
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.unit import test_p10b_dungeons_129 as raid

FIVE, TEN = raid.FIVE, raid.TEN


class Raids(Loopback):
    group = raid.RaidSockets.group
    enter = raid.RaidSockets.enter

    async def asyncSetUp(self):
        # Keep the ten socket readers running without per-frame traceback collection.
        asyncio.get_running_loop().set_debug(False)
        await super().asyncSetUp()
        self.world.p11_pve.rng = Random(129)
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5
        self.cast_errors = {}
        self.issued = {}
        def observe(record):
            # The wire error is an empty dict. Correlate a refused cast with
            # its own connection's diagnostic, never a teammate's failure.
            message = record.getMessage()
            if 'combat_cue_rejected' in message:
                entry = json.loads(message)
                if entry.get('event') == 'combat_cue_rejected' and entry['rpc_name'] == 'combat_skill_begin':
                    self.cast_errors[entry['session_id']] = entry['reason']
            return True
        journal = self.server.logs.handlers['protocol']
        journal.addFilter(observe)
        self.addCleanup(journal.removeFilter, observe)

    def listen(self, *names):
        for name in names:
            coop.IDX_MAP[calculate_rpc_index(name)] = name

    async def stage_level(self, role, level):
        await self.edit(role, lambda d: d['base'].update(level=level, exp=self.tw.level_start(level)))

    async def reject(self, scene, code):
        peer = self.peers[0]
        before = set(self.mgr.instances)
        peer.take('rpc_enter_space_back')
        self.assertEqual(await self.rpc(peer, 'apply_enter_space', scene, b'', {},
                                        back='rpc_enter_space_back'), [scene, code, {}])
        self.assertFalse(self.mgr.pending_votes)
        self.assertEqual(set(self.mgr.instances), before)

    async def test_s4_practice_and_formal_gates(self):
        await self.group(1, 5)
        practice = (*range(2146, 2157), 2159, 2160, 2193)
        for scene in practice:
            await self.reject(scene, dungeon.ERR_ENTER_SPACE_OF_INVALID_SPACENO)
        self.assertFalse(self.peers[0].props.get('space_data', {}).get('fuben_info'))
        for scene in TEN:
            await self.reject(scene, dungeon.ERR_ENTER_SPACE_TEAM_TYPE_ERROR_TUAN)
        for scene in (2040, 2041, 2050, *FIVE):
            inst = await self.admit(scene)
            await self.peers[0].call('apply_exit_space')
            await self.acknowledge_transfer(self.peers, self.players)
            self.assertFalse(inst.members_in_space)

    async def admit(self, scene):
        guide = self.tw.get('instance_guide', scene)
        info = self.tw.get('scene_info', scene)
        level = max(info['level_min'], guide['level_limit'])
        self.assertEqual(guide['member_limit'], len(self.team.slots))
        await self.stage_level(self.players[0], level - 1)
        await self.reject(scene, dungeon.ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT)
        await self.stage_level(self.players[0], level)
        inst = await self.enter(scene)
        self.assertEqual(inst.boss_numbers, self.tw.get('fuben_rewards', scene)['boss_no'])
        self.assertEqual(inst.entrance, tuple(info['entrance']))
        self.assertTrue(inst.flow.started and inst.flow.fired)
        await self.peers[0].wait_for(lambda: self.peers[0].space.get('quest_no') == inst.flow.quest,
                                     desc=f'{scene} quest from SpaceData')
        return inst

    async def test_s4_team_specs(self):
        await self.group(1, 10)
        for scene in (2040, 2041, 2050, *FIVE):
            await self.reject(scene, dungeon.ERR_ENTER_SPACE_TEAM_TYPE_ERROR_XIAODUI)
        for scene in TEN:
            await self.admit(scene)
            await self.peers[0].call('apply_exit_space')
            await self.acknowledge_transfer(self.peers, self.players)

    async def ready(self, i):
        """Private waves now fight back even before a last-hit fixture starts."""
        peer, player = self.peers[i], self.players[i]
        if player.combat.dead:
            await peer.call('revive_nearest_place')
            await peer.wait_for(lambda: not player.combat.dead, desc='revival at the checkpoint')
        await peer.wait_for(lambda: not any(battle_effects.has(player.combat.effects, k)
                                            for k in ('fb_skill', 'control')),
                            desc='end of crowd control', timeout=10)

    async def strike(self, actor, i=0, *, lethal=True):
        # A moving target may leave a melee area after an accepted cast.
        # Only retry when the target moved or the player was interrupted.
        for _ in range(3):
            if await self.swing(actor, i, lethal):
                return
        self.fail(f'could not land a hit on moving monster {actor.template}')

    async def begin_swing(self, peer, player, actor, xyz, yaw, target_position):
        # imp_combat:21–31, skill_service:620,661. Both success and
        # refusal complete the request. A rejected start cannot report a hit.
        success = 'rpc_combat_skill_begin_succ'
        error = 'rpc_combat_skill_begin_error'
        in_cd = 'rpc_combat_skill_begin_report_in_cd'
        self.listen(success, error, in_cd)
        sid = player.session.session_id
        tid = max(player.combat.last_tid, self.issued.get(sid, 0)) + 1
        self.issued[sid] = tid
        self.assertNotIn(sid, self.cast_errors)
        self.assertFalse(any(peer.has_rpc(name) for name in (success, error, in_cd)))
        method = 'combat_skill_begin'
        self.assertEqual(self.routes.by_index[calculate_rpc_index(method)], method)
        self.routes.by_name[method].match_keywords(1, {})
        await peer.call(method, [yaw, xyz, b'', 0, actor.entity.wire_id, b'', 0, 1, 101, tid, [], b'', []])
        await peer.wait_for(lambda: any(peer.has_rpc(name) for name in (success, error, in_cd)),
                            desc='cast result')
        self.assertFalse(peer.has_rpc(in_cd), peer.seen(in_cd))
        if peer.has_rpc(error):
            self.assertEqual(peer.expect_rpc(error), [{}])
            self.assertFalse(peer.has_rpc(success))
            self.assertLess(player.combat.last_tid, tid)
            await peer.wait_for(lambda: sid in self.cast_errors, desc='reason for rejected cast')
            reason = self.cast_errors.pop(sid)
            if reason == 'cast_out_of_reach':
                self.assertNotEqual((tuple(xyz), target_position),
                                    (player.actor.body.position, actor.body.position))
            else:
                self.assertEqual(reason, 'disabled_cast')
                self.assertTrue(player.combat.dead or any(battle_effects.has(player.combat.effects, k)
                                                          for k in ('fb_skill', 'control')))
            return None
        self.assertEqual(peer.expect_rpc(success), [{'skill_tid': tid}])
        return tid

    async def swing(self, actor, i, lethal):
        peer, player = self.peers[i], self.players[i]
        await peer.wait_for(lambda: player.combat.pending_cd is None and
                            time.time() >= player.combat.deadlines.get(101, 0), desc='skill cooldown')
        await peer.wait_for(lambda: not actor.body.returning and not actor.body.resolving,
                            desc='target ready after pursuit')
        await self.ready(i)
        await self.approach(peer, player, actor)
        eid = actor.entity.wire_id
        await peer.call('combat_change_target', eid)
        await peer.wait_for(lambda: player.combat.target == eid or player.combat.dead,
                            desc='selected target')
        await self.ready(i)
        target_position = actor.body.position
        if target_position != player.actor.body.position:
            await self.approach(peer, player, actor)
        xyz, yaw = list(player.actor.body.position), player.actor.body.yaw
        tid = await self.begin_swing(peer, player, actor, xyz, yaw, target_position)
        if tid is None:
            return False
        await peer.wait_for(lambda: not actor.body.resolving, desc='target attack resolved')
        if player.combat.dead or battle_effects.has(player.combat.effects, 'fb_skill'):
            return False
        if lethal:
            # AI pursuit can end and restore HP during the previous cooldown.
            # Keep the last-hit fixture local to this accepted swing.
            actor.body.attrs['HP'] = 1
        before = actor.body.attrs['HP']
        cue = [101, 10101, xyz, yaw, [[eid]], eid]
        await peer.call('combat_hit', tid + 1, cue, dict(client_hit_ts=0, discard_entities_data=[]))
        await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[101])
        await peer.call('rpc_combat_skill_end', [101, 0, tid + 1])
        await peer.wait_for(lambda: actor.body.attrs['HP'] < before or (
            player.combat.last_ended and player.combat.last_ended[-1] == tid),
            desc=f'hit {actor.template}')
        if (actor.body.attrs['HP'] >= before and (actor.body.position != target_position
                or player.combat.dead or battle_effects.has(player.combat.effects, 'fb_skill'))):
            return False
        self.assertLess(actor.body.attrs['HP'], before)
        if lethal:
            self.assertIsNotNone(actor.body.died)
        return True

    async def test_s4_range_change_between_selection_and_cast_requires_fresh_approach(self):
        peer = await self.group(1, 10)
        inst = await self.enter(2126)
        player, target = self.players[0], inst.by_serial[6]
        skill = self.tw.get('skill', '101_1')
        await self.approach(peer, player, target)
        await peer.call('combat_change_target', target.entity.wire_id)
        await peer.wait_for(lambda: player.combat.target == target.entity.wire_id, desc='selected target')
        self.assertTrue(battle_range.in_reach(self.tw, player.actor, target, skill))
        xyz, yaw = list(player.actor.body.position), player.actor.body.yaw
        pos, hp = target.body.position, target.body.attrs['HP']
        # A previously valid client pose must not authorize a remote strike.
        await self.move_to(player, inst.entrance)
        self.assertFalse(battle_range.in_reach(self.tw, player.actor, target, skill))
        self.assertIsNone(await self.begin_swing(peer, player, target, xyz, yaw, pos))
        self.assertEqual(self.server.gaps.counts['combat', 'combat_skill_begin', 'cast_out_of_reach'], 1)
        self.assertIsNone(player.combat.cast)
        self.assertEqual(target.body.attrs['HP'], hp)
        await self.strike(target, lethal=False)
        self.assertLess(target.body.attrs['HP'], hp)
        self.assertGreater(target.body.attrs['HP'], 0)

    async def test_s5_solo_and_team_weekly(self):
        await self.private_clock()
        peer, role = await self.new_peer(5, level=108)
        self.peers, self.players = [peer], [role]
        reply = await self.rpc(peer, 'rpc_trial_single_enter_space', 1, back='rpc_enter_space_back')
        self.assertEqual(reply[1], dmj.ERR_LEVEL)
        await self.level(role, 109)
        result, = await self.rpc(peer, 'trial_single_decide_duanwei', back='rpc_trial_single_back')
        self.assertEqual(result['errcode'], 0)
        await peer.call('rpc_trial_single_enter_space', 1)
        await self.acknowledge_transfer(self.peers, self.players)
        run = self.pve.instance_for_player(role)
        self.assertEqual(run.level, 1)
        self.now += 7
        await self.strike(next(m for m in run.monsters.values() if m.template in run.bosses))
        await peer.wait_for(lambda: run.phase == dmj.PASS, desc='solo pass')
        await self.pve.tick()
        await peer.call('rpc_trial_single_giveup')
        await peer.wait_for(lambda: run.phase == dmj.GIVEUP)
        await peer.call('rpc_dmj_single_set_resume_reward_num', True)
        await self.acknowledge_transfer(self.peers, self.players)
        self.assertEqual(self.snapshot(role)[dmj.SOLO]['_earned_level'], 1)

        leader = await self.group(5, 5)
        for p in self.players:
            await self.stage_level(p, 109)
        await self.rpc(leader, 'rpc_start_choose_level_by_leader', back='team_start_choose_level_by_leader_notify')
        await leader.call('rpc_trial_select_level', 1)
        await leader.call('rpc_dmj_set_resume_reward_num', True)
        team = await self.pve_ballot(include_leader=True)
        self.assertEqual(team.level, 1)
        self.assertTrue(team.envs)
        for p in self.peers:
            await p.wait_for(lambda: p.props[dmj.TEAM]['envs'] == list(team.envs))
        self.now += 18
        await self.strike(next(m for m in team.monsters.values() if m.template in team.bosses))
        await leader.wait_for(lambda: team.phase == dmj.PASS, desc='team pass')
        await self.pve.tick()
        await leader.call('rpc_trial_giveup')
        await self.acknowledge_transfer(self.peers, self.players)
        for p in self.players:
            self.assertEqual(self.snapshot(p)[dmj.TEAM]['trial_max_level_data'], [1, 18])
        self.now = self.monday + 7 * 86400
        await self.pve.tick()
        for index, old, player, root, template, count in (
                (5, peer, role, dmj.SOLO, 2713, 1), (0, leader, self.players[0], dmj.TEAM, 1345, 5)):
            sql = 'SELECT count(*) FROM character_emails WHERE template_no=?'
            self.assertEqual(await self.scalar(sql, template), count)
            fresh, current = await self.reconnect(old, player, index)
            await fresh.call('rpc_dmj_single_set_resume_reward_num' if index else 'rpc_dmj_set_resume_reward_num', True)
            await self.rpc(fresh, 'bandit_boss_get_current_state', back='bandit_boss_do_event')
            await self.pve.tick()
            self.assertEqual(await self.scalar(sql, template), count)
            self.assertIn(root, self.snapshot(current))
            claim = 'rpc_email_receive_email_reward'
            eid = await self.scalar('SELECT eid FROM character_emails WHERE template_no=? AND character_id=?',
                                    template, current.session.char.id.hex())
            for code in (0, mail.ERR_EMAIL_RECEIVE_AGAIN):
                result = await self.rpc(fresh, claim, mail.SYS_EMAIL, eid, back=claim + '_back')
                self.assertEqual(result[0], code)
                if code == 0:
                    claimed = self.snapshot(current)
                else:
                    self.assertEqual(self.snapshot(current), claimed)

    async def advance(self, inst):
        # Drive the normal timer with the encounter's real trap/interactive point positions.
        # Let the server handle mouse prompts, event dependencies and monster creation.
        leader = self.peers[0]
        flow = inst.flow

        async def tick(position=None):
            if position:
                await self.ready(0)
                await self.move_to(self.players[0], position)
            self.clock += 15
            await self.mgr._advance_flow(inst, self.clock, time.time())
            self.assertFalse(flow.gaps, (inst.spaceno, flow.gaps))

        await tick()
        for point in sorted(flow.interactive - flow.used_points):
            if not flow.point_event(self.world, point):
                continue
            row = flow.interact_points[point]
            await tick(row['position'])
            key = f"{row['No']}_{row['state']}"
            wire, fields = await raid.RaidSockets.interact_actor(self, leader, key, point)
            change = self.tw.get('com_change', key)
            self.assertNotIn(point, flow.used_points)
            result = await self.rpc(leader, 'rpc_interactcom_change_state', wire,
                                    change['change_state_id'][0],
                                    {'way_id': change['change_way_1'][0][0], 'stuff_id': 0},
                                    back='rpc_interactcom_change_state_back')
            self.assertEqual(result, [0])
            await tick()
            self.assertIn(point, flow.used_points)
            await leader.wait_for(lambda: fields['No'] == f"{row['No']}_{change['change_state_id'][0]}".encode())
        for serial in flow._active_trap_serials():
            row = flow.traps[serial]
            if row.get('type') not in (0, None, 1) or serial in flow.triggered_traps:
                continue
            await tick(row['position'])
            if row.get('type') == 1:
                uid, _ = await leader.wait_rpc('rpc_trigger_interactive_trap',
                    lambda a: a[1] == str(serial).encode())
                await tick()  # allow the table-defined channel to finish
                await leader.call('rpc_instance_press_interactive_trap', uid)
                await leader.wait_rpc('rpc_leave_interactive_trap', lambda a: a[0] == uid)
                await tick()
        adds = [actor for serial, actor in inst.by_serial.items()
                if inst.boss_actors.get(actor.template) is not actor
                and actor.body.point.template.get('is_able_choosed') != 0
                and serial not in flow.killed and not actor.body.retired]
        size = len(self.peers)
        for start in range(0, len(adds), size):
            wave = adds[start:start + size]
            await asyncio.gather(*(self.approach(self.peers[i], self.players[i], mob)
                                   for i, mob in enumerate(wave)))
            # Moving the party can put an earlier target outside its leash.
            # Let the server finish the return (which restores the mob's HP)
            # before preparing simultaneous last hits.
            def settled(body):
                return not body.returning and (not body.target or any(
                    body.target == p.session.entity.wire_id and body._eligible(p) for p in self.players))
            await leader.wait_for(lambda: all(settled(m.body) for m in wave),
                                  desc='pursuit after party movement', timeout=15)
            await asyncio.gather(*(self.strike(mob, i) for i, mob in enumerate(wave)))

    async def clear(self, inst):
        for i, number in enumerate(inst.boss_numbers):
            for _ in range(40):
                if number in inst.boss_actors:
                    break
                await self.advance(inst)
            self.assertIn(number, inst.boss_actors, (inst.spaceno, inst.flow.quest))
            await self.strike(inst.boss_actors[number], i)
            await self.peers[i].wait_for(lambda: number in inst.settled_bosses,
                                         desc=f'settlement {number}', timeout=10)
            self.assertEqual(inst.killed_bosses, list(inst.boss_numbers[:i + 1]))
            if inst.spaceno == 2084 and i == 0:
                await self.mgr._advance_flow(inst, self.clock, time.time())
                await self.roll_rejoin(inst)
        for _ in range(40):
            if inst.finish_at is not None:
                break
            await self.advance(inst)
        self.assertTrue(inst.flow.ready_for_clear())
        self.assertEqual(inst.rewarded_once, set(self.ids))
        self.assertEqual(inst.settled_bosses, set(inst.boss_numbers))

    async def roll_rejoin(self, inst):
        roll = next(iter(inst.active_rolls.values()))
        checkpoint = inst.flow.checkpoint.copy()
        for index in (8, 0):
            await raid.RaidSockets.rejoin(self, inst, index)
            self.assertEqual(inst.flow.checkpoint, checkpoint)
            self.assertEqual(inst.killed_bosses, [inst.boss_numbers[0]])
        await asyncio.gather(*(p.call('rpc_roll_vote_result', roll.vote_id, 'g' if i == 8 else 'b')
                               for i, p in enumerate(self.peers)))
        replies = await asyncio.gather(*(p.wait_rpc('rpc_notify_vote_result',
            lambda a: a[0][1] == roll.vote_id, timeout=10) for p in self.peers))
        self.assertEqual({r[0][0] for r in replies}, {self.ids[8]})
        self.assertTrue(roll.settled)

    async def test_s4_ten(self):
        leader = await self.group(10, 10)
        # advance() drives all five encounters. Entry and exit otherwise start
        # a timer that enter() can cancel mid-delivery, aborting a peer's socket.
        self.enterContext(patch.object(self.mgr, 'ensure_loop'))
        # group() checks server membership before the last roster update
        # reaches the client. Observe that separate event before timing the
        # reward-mode RPC. Keep the original RPC deadline and assertions.
        await leader.wait_for(lambda: leader.props['team']['members'] == self.ids,
                              timeout=10, desc='ten-player roster delivered')
        self.listen('team_start_auction_notify', 'auction_rpc_event')
        self.mgr.rng = Random(31)  # Reproducible successful 2% lot draw, fuben_rewards[2127].
        for scene in TEN:
            if scene in (2081, 2084):
                mode = 2 if scene == 2081 else 1
                self.assertEqual((await self.rpc(leader, 'rpc_instance_set_team_reward_mode',
                                                mode, scene, [], back=controls._MODE))[1], 0)
                if mode == 2:
                    chosen = self.ids[1:4]
                    result = await self.rpc(leader, 'rpc_instance_set_team_daixin_pids',
                                            scene, chosen, back=controls._MODE)
                    self.assertEqual(result, [b'change_pids', 0, dict(mode=mode, spaceno=scene, pids=chosen)])
            inst = await self.enter(scene)
            self.assertEqual(inst.slots, tuple(self.ids))
            await self.clear(inst)
            if scene == 2127:
                lots, = await self.peers[0].wait_rpc('team_start_auction_notify')
                lot, = lots
                self.assertEqual(lot['serial_id'], 2010)
                for n, p in enumerate(self.peers, 1):
                    await p.call('auction_fuben_give_up', lot['id'])
                    err, event = await p.wait_rpc('auction_rpc_event', lambda r: r[1]['event'] == 11)
                    self.assertEqual(err, 0)
                    current, = event['data']['auctions']
                    self.assertEqual(current['id'], lot['id'])
                    self.assertEqual(len(current['give_up_info']), n)
                    self.assertEqual(current['finish_bid'], n == len(self.peers))
                _, observed = await self.peers[0].wait_rpc('auction_rpc_event',
                    lambda r: r[1]['event'] == 13 and r[1]['data']['finish_bid'])
                self.assertEqual(observed['data'], current)
            await asyncio.gather(*(p.call('apply_exit_space') for p in self.peers))
            await self.acknowledge_transfer(self.peers, self.players)

    async def test_s4_five(self):
        await self.group(5, 5)
        inst = await self.enter(2085)
        await self.clear(inst)

    async def test_s5_guild(self):
        await self.private_clock()
        leader = await self.group(3, 10)
        rows = self.tw.rows['guild_fuben_data']
        fee = sum(rows[n]['open_fee'] for n in (2044, 2071, 2083))
        gid = await self.found_guild(self.players, funds=fee, level=rows[2105]['open_guild_level'])
        for scene in (2105, 2044, 2071, 2083):
            result = await self.rpc(leader, 'rpc_guild_open_fuben', scene, back='rpc_guild_open_fuben_back')
            if scene == 2105:
                self.assertEqual(result[0], 109281)
                self.assertFalse(self.pve.runs)
            else:
                self.assertEqual(result[0], 0)
                fee -= rows[scene]['open_fee']
                await leader.call('rpc_start_guild_fuben', scene, 'a')
                run = await self.pve_ballot()
                self.assertEqual(run.scene, scene)
                for i, number in enumerate(self.tw.get('fuben_rewards', scene)['boss_no']):
                    await self.strike(next(m for m in run.monsters.values() if m.template == number), i)
                    await leader.wait_for(lambda: number in run.defeated, desc='trial boss progression')
                await self.pve.tick()
                await self.acknowledge_transfer(self.peers, self.players)
                self.assertFalse(self.pve.runs)
            self.assertEqual((await self.server.db.chat(guild_store.assets, gid))[0], fee)

    async def test_s5_bandits(self):
        # play_index[62] public bandit rankings are distinct from task 9999 in scene 11000.
        from hjyy.services import p11_schedule
        await self.private_clock()
        self.now = p11_schedule.next_open(self.tw, 62, self.now)
        leader = await self.group(3, 5)
        await self.found_guild(self.players, funds=0)
        self.pve.public.bandits.clock = self.pve.clock

        async def query(which, event, *args):
            out = await self.rpc(leader, 'bandit_boss_get_' + which, *args, back='bandit_boss_do_event')
            self.assertEqual(out[:2], [event.encode(), 0])
            return out[2]['data']

        stage = await query('current_state', bandit_boss.E_STAGE)
        self.assertEqual(stage['stage'], bandit_boss.JUNIOR_ALREADY)
        bosses = await query('boss_info', bandit_boss.E_BOSSES)
        boss = bosses[0]
        for p, role in zip(self.peers, self.players):
            await self.arrive(p, role, boss['space_no'], boss['pos'])
            p.inbox.clear()
        actor = next(a for a in self.pve.public.actors.values() if a.template == boss['boss_no'])
        initial = actor.body.attrs['HP']
        await self.strike(actor, lethal=False)
        eid = actor.entity.wire_id
        first, data = await self.rpc(leader, 'aggro_get_boss_first_hit_info', eid,
                                    back='rpc_combat_get_boss_first_hit_info')
        self.assertEqual(first, eid)
        self.assertEqual({r['entity_id'] for r in data.values()}, set(self.ids))
        rank, = await query('damage_info', bandit_boss.E_DAMAGE, eid)
        self.assertEqual(rank['damage'], initial - actor.body.attrs['HP'])
        self.assertGreater(rank['damage'], 0)

    async def test_s5_jinling(self):
        await self.private_clock()
        leader = await self.group(3, 5)
        task = self.tw.get('tasks', 9999)
        for p, role in zip(self.peers, self.players):
            await self.arrive(p, role, task['task_npc_world'], task['task_npc_pos'])
            p.inbox.clear()
        await leader.call('apply_enter_space', 11000, b'', {})
        run = await self.pve_ballot()
        await self.pve.tick()
        state = run.jinling
        self.assertEqual(self.active(self.players[0], 9999), state.task_id)

        async def strike(serial, i, remaining=1):
            actor = next(m for m in run.monsters.values() if m.placement == serial)
            state.alive[serial] = actor.body.attrs['HP'] = remaining
            await self.strike(actor, i % 3, lethal=remaining == 1)
            if remaining == 1:
                await leader.wait_for(lambda: serial in state.killed, desc=f'kill {serial}')

        for i, serial in enumerate(self.tw.get('spaces.s11000.event', 6)['monsters_id_detected']):
            await strike(serial, i)
        boss = next(m for m in run.monsters.values() if m.placement == 999)
        threshold = state.trigger_hp(self.tw, boss)
        await strike(999, 0, threshold + 1)
        await leader.wait_for(lambda: len(state.caches) == 5)
        self.assertEqual(boss.body.attrs['HP'], threshold)
        self.assertEqual(set(state.first[999]), {pid.hex() for pid in self.ids})
        for i, serial in enumerate(state.caches, 1):
            await strike(serial, i)
        await strike(999, 0)
        self.now = state.events_due[101]
        await self.pve.tick()
        await self.acknowledge_transfer(self.peers, self.players)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_pve_completion WHERE play=28 AND credited=1'), 3)

    async def test_s4_rescue_once(self):
        from tests.unit import test_p12_combat_dungeon as battle
        caller = await self.group(2, 5)
        self.listen(controls._RESCUE)
        inst = await self.enter(2085)
        helper = self.peers[1]
        role = self.players[0]
        for _ in range(40):
            if inst.boss_actors:
                break
            await self.advance(inst)
        self.assertTrue(inst.boss_actors)
        boss = next(iter(inst.boss_actors.values()))
        await self.move_to(self.players[1], role.actor.body.position)
        self.mgr.rng = Random(1)
        self.now = time.time()
        self.world.p11_team.clock = self.mgr.clock = lambda: self.now
        await battle.Case.kill_member(self, role, boss)  # only the initial defeated character
        self.assertEqual(await caller.wait_rpc(controls._RESCUE), [b'check_confirm', 0, {}])
        await caller.call('instance_rescue_confirm', 1)
        self.assertEqual(await helper.wait_rpc(controls._RESCUE), [b'rescuer_confirm', 0, {}])
        await helper.call('instance_rescue_rescuer_confirm', 1)
        await caller.wait_rpc(controls._RESCUE, lambda a: a[0] == b'rescuer_reply' and a[1] == 0)
        rule = self.tw.get('instance_rescue', 1)
        self.now += rule['delay_time'] + rule['time_of_duration']
        action = 'instance_rescue_success'
        await asyncio.gather(*(p.call(action, i, b'') for i, p in enumerate(self.peers)))
        for i, p in enumerate(self.peers):
            await p.wait_rpc(controls._RESCUE, lambda a: a == [b'rescue_success', 0, {}])
            await p.call(action, i, b'')
            await self.rpc(p, 'bandit_boss_get_current_state', back='bandit_boss_do_event')
            self.assertNotIn([b'rescue_success', 0, {}], p.seen(controls._RESCUE))
        self.assertFalse(role.combat.dead)
        self.assertGreater(self.snapshot(role)['attr']['HP'], 0)
        week = dungeon.weekly_reset_ts(self.now)
        self.assertEqual(self.snapshot(role)['instance_data']['rescued_week'], week)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertGreater(peer.props['attr']['HP'], 0)
        self.assertEqual(self.snapshot(role)['instance_data']['rescued_week'], week)

    async def test_s4_pause_and_assist(self):
        leader = await self.group(2, 5)
        await self.enter(2042)
        peer = self.peers[1]
        event = controls._MODE
        result = await self.rpc(peer, 'instance_team_get_teammate_boss_reward_assist_num', back=event)
        self.assertEqual(result[:2], [b'assist_num', 0])
        for counters in result[2].values():
            self.assertEqual(counters, dict.fromkeys(self.tw.get('fuben_rewards', 2042)['boss_no'], 0))
        self.assertEqual(len(result[2]), 2)
        self.assertEqual(await self.rpc(leader, 'bot_leader_start', back='bot_leader_enter'), [b'navigate'])
        self.mgr.monotonic = lambda: self.clock
        await leader.call('bot_leader_enter_in_pause')
        await peer.call('bot_fellow_enter_in_pause')
        await leader.wait_for(lambda: set(self.mgr.pauses) == set(self.ids))
        self.clock += self.tw.get('dungeon_bot_config', 1)['zhandouhuifu_shijian']
        self.assertEqual(await self.rpc(leader, 'bot_leader_leave_from_pause', back='bot_leader_enter'),
                         [b'navigate'])
        self.assertEqual(await self.rpc(peer, 'bot_fellow_leave_from_pause', back='bot_fellow_enter'), [b'stop'])
        self.assertFalse(self.mgr.pauses)

    async def test_s5_treasure_follow_and_vote(self):
        wars = await self.war_clock()
        leader = await self.group(3, 5)
        role = self.players[0]
        scene = self.tw.get('treasure_hunting', 0)['gameplay_space_no']
        for p, member in zip(self.peers, self.players):
            await self.arrive(p, member, scene)
            p.inbox.clear()
        key = await self.grant(role, 301003)
        await self.grant(role, 301004)
        await self.grant(role, 357001, 2)
        with patch.object(wars.RANDOM, 'random', return_value=0.):
            use = await self.rpc(leader, 'rpc_use_stuff', key, back='treasure_event')
        self.assertEqual(use[:2], [b'use_campus', 0])
        await self.move_to(role, use[2]['pos'])
        for p, member in zip(self.peers[1:], self.players[1:]):
            route = await self.rpc(p, 'team_attend_to', self.ids[0], back='rpc_team_attend_to')
            self.assertEqual(route[:3], [0, self.ids[0], scene])
            self.assertEqual(route[-1], use[2]['pos'])
            await self.move_to(member, route[-1])
        await leader.call('treasure_location_check', key)
        found = await leader.wait_rpc('treasure_event', lambda a: a[0] == b'location_check_back')
        uid = found[2]['id']
        hunt = wars._hub(self.world).hunts[self.team.tid]
        await leader.call('treasure_mining_prepare_check', uid)
        await leader.wait_for(lambda: hunt.phase == 'vote')
        await asyncio.gather(*(p.call('treasure_vote_vote', True) for p in self.peers[1:]))
        await leader.wait_for(lambda: hunt.phase == 'approved')
        self.now = hunt.deadline
        await leader.call('treasure_mining_start', uid)
        await leader.wait_for(lambda: hunt.phase == 'dig')
        self.now = hunt.deadline
        await wars.tick(self.world, self.now)
        await self.acknowledge_transfer(self.peers, self.players)
        self.assertEqual(len({p.space_id for p in self.players}), 3)
        self.assertEqual(self.item_count(role, 301004), 0)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_hunt_claims WHERE claimed=1'), 3)
        npc = next(iter(self.snapshot(role)[wars.LEDGER]))
        sacrifice, search = 'rpc_treasure_cave_sacrifice', 'rpc_treasure_cave_frisk'
        self.assertEqual((await self.rpc(leader, sacrifice, npc, False, back=sacrifice))[0], 0)
        self.assertEqual((await self.rpc(leader, search, npc, back=search))[0], 0)
        inventory = self.snapshot(role)['normal_stuffs_data']
        self.assertNotEqual((await self.rpc(leader, search, npc, back=search))[0], 0)
        self.assertEqual(self.snapshot(role)['normal_stuffs_data'], inventory)
