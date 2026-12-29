"""TW 63.1.1.79 server-only draft. Loopback peers, disposable SQLite, game clock.

Reuse the level-129 Yunmeng PvE loadout and animation cues of DungeonPlayer.
Targets, HP changes and scores come from Protobuf. No injected combat results.
"""
import asyncio
from collections import ChainMap
from contextlib import AsyncExitStack
from dataclasses import replace
from functools import partialmethod
import math
from random import Random
from unittest.mock import patch

from hjyy.app import Server
from hjyy.config import ROOT
from hjyy.services import (bandit_boss, chapter, day_play, equipment, growth, p11_dmj as dmj,
                           p11_schedule, piaomiaolu as pm, recovery, world_boss)
from hjyy.services.task_items import NORMAL_BAG
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import ExportRows
from tests.integration import test_dungeon_playable_all15 as driver
from tests.integration.dungeon_character import BASIC, HEAL, MANA, RENEW, SCHOOL, prepare_character
from tests.integration.dungeon_wire import Phone
from tests.integration import test_wave_p9_p10_p11 as prior
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import read_prop


class InterruptedByDeath(Exception):
    """The public boss interrupted a cast. It must be retried after revival."""


class Client(Phone):
    def _handle(self, method, msg):
        super()._handle(method, msg)
        if method in (11, 13):
            name = msg.method.md5.decode()
            if name.startswith(('rpc_equip_take_off', 'rpc_dummy_', 'piaomiaolu_', 'rpc_trial_', 'worldboss_',
                                'bandit_boss_', 'rpc_combat_get_boss_', 'rpc_start_fuben_vote',
                                'team_start_choose_level')):
                self.inbox.append((name, read_prop(msg.param) or []))

    async def ask(self, name, *args, back):
        await self.call(name, *args)
        return await self.wait_rpc(back)


class Encounters(driver.DungeonPlayer):
    edit = prior.Live.edit
    scalar = prior.Live.scalar
    found_guild = prior.Live.found_guild

    async def start(self):
        self.config = replace(self.config, users=tuple(f'test_user_{i:03d}' for i in range(1, 6)))
        self.stack = await self.enterAsyncContext(AsyncExitStack())
        self.server = await self.stack.enter_async_context(Server(self.config))
        return self.server

    async def asyncSetUp(self):
        with patch.object(driver, 'Phone', Client):
            await super().asyncSetUp()
        self.scene = self.peer.raw.map_no
        self.clock.epoch = dmj.week_start(self.tw, self.clock.time()) + 8 * 86400 + 3600
        self.world.piaomiaolu.clock = self.clock.time
        self.world.piaomiaolu.auto = False
        self.pve = self.world.p11_pve
        self.pve.rng = Random(129)
        self.enterContext(patch('hjyy.services.formula.random', Random(129)))
        self.pve.auto = False
        if self.pve._loop_task:
            self.pve._loop_task.cancel()
            await asyncio.gather(self.pve._loop_task, return_exceptions=True)
            self.pve._loop_task = None
        for manager in (self.pve, self.pve.public, self.world.world_boss, self.world.bandit_boss):
            manager.clock = self.clock.time
        await self.pve.tick()

    async def login(self, index=0, *, create=False, level=129):
        raw = await self.client().__aenter__()
        avatars = await raw.login(self.config.users[index])
        if create:
            with patch.dict(CHARACTER, school=SCHOOL, body_type=self.tw.get('school_show', SCHOOL)['bodytype'][0]):
                cid = await raw.create(f'追云少侠{index}')
        else:
            cid = avatars[0]['id']
        await raw.enter(cid)
        peer = Client(raw)
        self.addAsyncCleanup(peer.close)
        peer.now = lambda: self.clock.elapsed
        role = self.world.players[raw.entity.guid]
        if create:
            def prepare(state):
                if level == 129:
                    return prepare_character(state, self.world)
                state['base'].update(level=level, exp=self.tw.level_start(level))
                # Yunmeng level-100 weapon and off-hand, ordinary PvE armour.
                for number in (1013247, 102390, 103199, 104199, 105199, 106199, 107199, 108199):
                    key = equipment.grant(state, self.tw, number)
                    equipment.move(state, self.tw, key, remove=False)
                growth.recalculate(state, self.tw, initial=True)
                return b'entry_level'
            await self.world.change(role.actor.guid, 'loadout', prepare)
            await peer.wait_for(lambda: peer.props['base']['level'] == level)
        return peer, role

    async def relogin(self):
        await self.peer.close()
        await self.wait_empty()
        self.peer, self.viewer = await self.login()
        self.stamped = None

    async def travel(self, scene, xyz=None):
        async with self.viewer.lock:
            self.assertTrue(await chapter._teleport_locked(self.world, self.viewer, scene, xyz))
        self.scene = scene
        await self.arrive(scene)

    async def transfer(self, scene=None):
        p = self.peer
        await p.barrier()
        if scene is not None:
            self.assertEqual(p.raw.map_no, scene, (p.inbox[-3:], self.server.gaps.counts))
        self.scene = p.raw.map_no
        await self.arrive(self.scene)
        self.stamped = None

    async def visible(self, numbers):
        def targets():
            return [e for e in self.peer.entries.values()
                    if e.kind == 'Monster' and e.number in numbers and e.hp]
        await self.peer.wait_for(targets, desc=f'visible monsters {numbers}')
        return targets()[0]

    async def tick_stats(self):
        async with self.viewer.lock:
            await self.world.p11_team.tick_locked(self.viewer)
        await self.peer.barrier()

    async def step(self, seconds=0):
        if self.scene != 28:
            return await super().step(seconds)
        # Unlike the solo dungeon driver, allow a death on the public field.
        self.clock.elapsed += seconds
        async with self.viewer.lock:
            await self.viewer.combat.tick(self.viewer)
            await recovery.tick(self.world, self.viewer)
            await self.world.flush_owner(self.viewer)
        await self.peer.barrier()
        if not self.peer.props['attr']['HP']:
            raise InterruptedByDeath

    async def attack(self, target):
        p = self.peer
        if self.controlled():
            await self.step(.25)
            return
        if self.stamped != target.wire:
            await p.call('combat_change_target', target.wire)
            await p.barrier()
            self.assertEqual(p.props['combat']['target_id'], target.wire)
            self.stamped = target.wire
        reach = self.tw.get('skill', f'{BASIC}_1')['attack_distance_horizontal']
        if math.dist(p.raw.xyz, target.xyz) > reach or abs(p.raw.xyz[1] - target.xyz[1]) > 1.7:
            await self.walk(self.stand_off(p.raw.xyz, target.xyz, reach - .5))
            if self.controlled():
                return
        await self.step(max(0, self.cd.get(BASIC, 0) - self.clock.elapsed))
        if self.controlled() or target.guid not in p.entries or not target.hp:
            return
        yaw = math.atan2(target.xyz[0] - p.raw.xyz[0], target.xyz[2] - p.raw.xyz[2])
        await p.pose(p.raw.xyz, yaw, moving=False)
        before = target.hp
        sid = BASIC
        if '3003' in p.props.get('buffs_data', {}).get('oc_buffs', {}):
            sid = self.tw.get('buffs', '3003_1')['skill_replace'][1]
        self.reacted = len(p.hostile_casts)
        await self.cast(sid, [target.wire], opponent=target if self.pve.runs else None)
        await self.step(.1)
        if not self.controlled() and target.guid in p.entries:
            self.assertLess(target.hp, before, (target.number, self.where(), self.last_rejections()))
        return sid

    async def fight_to_end(self, mob, deadline):
        p = self.peer
        while mob.hp and mob.guid in p.entries and self.clock.time() < deadline:
            await self.sustain()
            attr = p.props['attr']
            if self.tid % 20 == 0:
                self.note('mob', mob.number, mob.hp, 'HP/MP', attr['HP'], attr['MP'], self.skills_used)
            if (self.pve.runs and not self.controlled() and self.clock.elapsed >= self.cd.get(RENEW, 0)
                    and attr['MP'] >= self.tw.get('skill_dmg', f'{RENEW}_129')['MP']):
                mode, number = self.tw.get('skill', f'{RENEW}_1')['skill_change_on_start']
                self.assertEqual(mode, 3)
                await self.cast(number, [p.raw.entity.id])
            elif (self.scene != 28 and not self.controlled()
                    and attr['HP'] < attr['HP_MAX'] * (.97 if self.pve.runs else .85)
                    and self.clock.elapsed >= self.cd.get(HEAL, 0)
                    and attr['MP'] >= self.tw.get('skill_dmg', f'{HEAL}_129')['MP']):
                await self.cast(HEAL, [p.raw.entity.id])
            else:
                await self.attack(mob)
            if self.pve.runs:
                await self.pve.tick()
        self.assertTrue(mob.wire in p.kills or mob.wire in p.gone,
                        (mob.number, mob.hp, self.where()))

    async def test_dummy_timed_manual_and_disconnect(self):
        p = self.peer
        npc = next(r for r in self.tw.rows['dummy_npcs'].values() if r['school'] == SCHOOL)
        scene = npc['scene']
        await self.travel(scene)
        entrance = self.tw.get(f'spaces.s{scene}.npc', npc['NPC_no'])['position']
        self.assertGreater(math.dist(p.raw.xyz, entrance), 3)
        self.assertTrue(await self.walk(entrance))
        self.assertLess(math.dist(self.viewer.actor.body.position, entrance), .01)
        await p.call('apply_enter_space', npc['instance'], b'', {})
        await self.transfer(npc['instance'])
        dummy = await self.visible({12149})
        self.assertEqual(dummy.number, npc['monster'])
        await self.walk(self.stand_off(p.raw.xyz, dummy.xyz, 5))
        total_damage = total_heal = 0
        for seconds in (30, 60):
            # Re-equipping HP gear opens a real healable deficit without editing HP.
            key = next(k for k, r in p.props[equipment.WORN].items()
                       if isinstance(r, dict) and r.get('No') == 104320)
            self.assertEqual(await p.ask('rpc_take_off_equip', key, back='rpc_equip_take_off'), [0])
            self.assertEqual(await p.ask('rpc_equip_stuff', key, back='rpc_stuff_operation_back'),
                             [3, 0, {}])
            self.assertEqual(await p.ask('rpc_dummy_stat_start', seconds, 1,
                                         back='rpc_dummy_stat_start'), [0, seconds])
            hp = p.props['attr']['HP']
            self.assertLess(hp, p.props['attr']['HP_MAX'])
            # The shorter no_move_transfer walk can put a natural recovery
            # tick inside this cast. Count its actual SyncCombatEffect packet
            # separately from the skill, without changing the game clock.
            recovered = []
            handle = p._handle

            def observe(method, msg):
                handle(method, msg)
                if method in (11, 13) and msg.method.md5 == b'sync_by_id':
                    source, event, data = read_prop(msg.param)
                    if source == p.raw.entity.id and event == driver.sync_event('CombatEffect'):
                        code, amount, _ = data[0]
                        if code == 1041:
                            recovered.append(amount)

            with patch.object(p, '_handle', observe):
                await self.cast(HEAL, [p.raw.entity.id])
            await self.tick_stats()
            healed = p.props['dummy_stat_data']['sum_heal']
            self.assertGreater(healed, 0)
            self.assertEqual(p.props['dummy_stat_data']['inst_heal'], healed)
            self.assertEqual(p.props['attr']['HP'] - hp, healed + sum(recovered))
            self.assertEqual(p.props['dummy_stat_data']['skill_data'][HEAL]['sum_heal'], healed)
            before = dummy.hp
            by_skill, last_skill, instant = {}, None, 0
            for n in range(1, 4):
                previous = dummy.hp
                # buffs[3003].skill_replace can change 301 to 301001 after healing.
                sid = await self.attack(dummy)
                self.assertIn(sid, self.tw.get('buffs', '3003_1')['skill_replace'][:2])
                loss = previous - dummy.hp
                by_skill[sid] = by_skill.get(sid, 0) + loss
                instant = instant + loss if sid == last_skill else loss
                last_skill = sid
                await self.tick_stats()
                stat = p.props['dummy_stat_data']
                damage = before - dummy.hp
                self.assertEqual(stat['cnt_hit'], n)
                self.assertEqual(stat['sum_damage'], damage)
                self.assertEqual((stat['inst_skill_id'], stat['inst_damage']), (sid, instant))
                self.assertEqual(stat['skill_data'][sid]['sum_damage'], by_skill[sid])
                self.assertEqual(stat['sum_heal'], healed)
            total_damage += damage
            total_heal += healed
            xps = p.props['damage_stat_data']['xps']
            self.assertEqual((xps['sum_damage'], xps['sum_heal']), (total_damage, total_heal))
            self.clock.elapsed += stat['ts_end'] - self.clock.time()
            await self.tick_stats()
            err, result = await p.wait_rpc('rpc_dummy_stat_end')
            self.assertEqual((err, result['time_limit'], result['sum_damage'], result['sum_heal']),
                             (0, seconds, damage, healed))
            self.assertEqual((result['rank_damage'], result['rank_heal']), (1, 1))
            self.assertEqual(await p.ask('rpc_dummy_stat_refresh_rank', 1, seconds, damage, healed,
                                         back='rpc_dummy_stat_refresh_rank'), [0, [1, 1]])
            self.assertFalse(p.take('rpc_dummy_stat_stop_manual'))
        await p.ask('rpc_dummy_stat_start', 0, 0, back='rpc_dummy_stat_start')
        await self.attack(dummy)
        self.assertEqual(await p.ask('rpc_dummy_stat_stop_manual', back='rpc_dummy_stat_stop_manual'), [0])
        self.assertEqual((await p.wait_rpc('rpc_dummy_stat_end'))[1]['rank_damage'], -1)
        await p.call('apply_quit_space')
        await self.transfer(scene)
        self.assertFalse(self.world.p11_team.dummy.rooms)
        await p.call('apply_enter_space', npc['instance'], b'', {})
        await self.transfer(npc['instance'])
        await p.ask('rpc_dummy_stat_start', 60, 1, back='rpc_dummy_stat_start')
        await p.close()
        await self.wait_empty()
        self.assertFalse(self.world.p11_team.dummy.rooms)

    async def floor(self, mode, level, *, reconnect=False, members=()):
        p = self.peer
        await p.call('rpc_trial_single_enter_space' if mode == dmj.SOLO else 'rpc_trial_select_level', level)
        if mode == dmj.TEAM and level == 1:
            await p.call('rpc_dmj_set_resume_reward_num', True)
            vote = await p.wait_rpc('rpc_start_fuben_vote')
            for peer, _ in members:
                self.assertEqual((await peer.wait_rpc('rpc_start_fuben_vote'))[0], vote[0])
                await peer.call('rpc_fuben_vote_result', vote[0], 'a')
                await peer.barrier()
            await p.call('rpc_fuben_vote_result', vote[0], 'a')
        await self.transfer()
        for peer, _ in members:
            await peer.wait_for(lambda: peer.raw.space_id == p.raw.space_id)
            await peer.pose(peer.raw.xyz, peer.raw.yaw, moving=False)
            await peer.barrier()
        tier = p.props[mode].get('duanwei', 0)
        row = dmj.floor_row(self.tw, mode, tier, level)
        self.assertIn(self.scene, row['random_scenes'])
        deadline = self.clock.time() + row['mijing_finish_time']
        boss = await self.visible(row['random_bosses'])
        self.assertEqual(boss.hp, boss.data['attr']['HP_MAX'])
        affixes = p.props[mode]['envs']
        self.assertTrue(affixes)
        for no in affixes:
            self.assertTrue(any(no in pool for pool in row['random_cizhui']))
            self.assertNotIn(boss.number, self.tw.get('trial_env', no).get('huchi_boss', ()))
        await self.sustain()
        await self.attack(boss)
        self.assertGreater(boss.hp, 0)
        self.assertLess(boss.hp, boss.data['attr']['HP_MAX'])
        if members:
            leader, leader_cd, leader_tid = self.viewer, self.cd, self.tid
            self.peer, self.viewer = members[0]
            self.assertEqual(self.peer.props['base']['level'], 109)
            self.reset_controls()
            member_target = await self.visible(row['random_bosses'])
            self.assertEqual(member_target.wire, boss.wire)
            await self.attack(member_target)
            self.assertGreater(self.peer.hits[boss.wire], 0)
            self.peer, self.viewer = p, leader
            self.reset_controls()
            self.tid, self.cd = leader_tid, leader_cd
            await self.step(1)
        if reconnect:
            old_space, health = p.raw.space_id, boss.hp
            await self.relogin()
            p = self.peer
            await p.wait_for(lambda: p.raw.space_id == old_space, desc='same live trial')
            await self.transfer(self.scene)
            boss = await self.visible(row['random_bosses'])
            self.assertEqual((boss.hp, p.props[mode]['join_week_cnt']), (health, 1))
            self.assertEqual(p.props[mode]['envs'], affixes)
            await self.step(self.tw.get('skill', f'{BASIC}_1')['cd'])
        await self.fight_to_end(boss, deadline)
        await self.pve.tick()
        await p.barrier()
        self.assertIn(boss.wire, p.kills)
        self.assertEqual(p.props[mode]['trial_week_max_level'], level)
        self.assertEqual(p.props[mode]['join_week_cnt'], 1)

    async def weekly(self, mode):
        p = self.peer
        if mode == dmj.SOLO:
            await p.call('rpc_trial_single_giveup')
            await p.barrier()
            await p.call('rpc_dmj_single_set_resume_reward_num', True)
        else:
            await p.call('rpc_trial_giveup')
        await self.transfer()
        self.assertEqual(p.props[mode]['reward_week_cnt'], 1)
        self.clock.elapsed += 7 * 86400
        await self.pve.tick()
        await self.pve.tick()
        await p.barrier()
        self.assertEqual(p.props[mode]['join_week_cnt'], 0)
        template = self.tw.get(dmj.PARAMS[mode], 1)['week_reward_mail']
        self.assertEqual(await self.scalar('SELECT count(*) FROM character_emails WHERE template_no=?',
                                           template), 1)

    async def test_solo_full_hp_rejoin_continue_and_week(self):
        self.pve.rng = Random(8)
        result, = await self.peer.ask('trial_single_decide_duanwei', back='rpc_trial_single_back')
        self.assertEqual(result['errcode'], 0)
        await self.floor(dmj.SOLO, 1, reconnect=True)
        # Use the actual 30s continue window for out-of-combat recovery.
        for _ in range(12):
            await self.step(2.01)
        self.pve.rng = Random(9)
        await self.floor(dmj.SOLO, 2)
        await self.weekly(dmj.SOLO)
        self.assertEqual(self.peer.props[dmj.SOLO]['last_week_max_level'], 2)

    async def test_team_full_hp_vote_continue_and_week(self):
        await self.peer.call('team_create', 5)
        await self.peer.ask('rpc_start_choose_level_by_leader', back='team_start_choose_level_by_leader_notify')
        await self.floor(dmj.TEAM, 1)
        await self.floor(dmj.TEAM, 2)
        await self.weekly(dmj.TEAM)

    async def test_five_real_voters_with_level_109_member(self):
        leader = self.peer
        await leader.call('team_create', 5)
        await leader.barrier()
        members = [await self.login(i, create=True, level=109) for i in range(1, 5)]
        for p, _ in members:
            await leader.call('team_invite', p.raw.entity.id, self.config.server_id)
            await leader.barrier()
            await p.call('team_deal_invite', leader.raw.entity.id, '0', {})
            await p.barrier()
        await leader.ask('rpc_start_choose_level_by_leader', back='team_start_choose_level_by_leader_notify')
        await self.floor(dmj.TEAM, 1, members=members)
        await leader.call('rpc_trial_giveup')
        await self.transfer()
        for p, _ in members:
            await p.wait_for(lambda: p.raw.map_no == self.scene)
            await p.pose(p.raw.xyz, p.raw.yaw, moving=False)
            await p.barrier()
            self.assertEqual(p.props[dmj.TEAM]['trial_max_level_data'][0], 1)

    async def piaomiao(self, action, *args):
        event, = await self.peer.ask('piaomiaolu_' + action, *args, back='piaomiaolu_do_event')
        self.assertEqual(event['errcode'], pm.ERR_OK, (action, args, event))
        return event

    async def play_stage(self, number, scene, *, full=False, repeat=False):
        p, manager = self.peer, self.world.piaomiaolu
        await p.call('apply_enter_space', scene, b'', {})
        await self.transfer(scene)
        sparse = self.tw.rows[f'spaces.s{scene}.monster']
        candidates = {r['monster_no'] for r in sparse.values()}
        if full:
            def fill(state):
                bag = state[NORMAL_BAG]
                used = sum(isinstance(item, dict) and 'No' in item for item in bag.values())
                items = self.world.normal_items
                items.grant(state, 201043, (bag['capacity'] - used) * items.limits(201043)[0])
            await self.edit(self.viewer, fill)
            await self.step()
            old = dict(p.props['piaomiaolu'])
        end = self.clock.time() + self.tw.get('scene_info', scene)['duration']
        killed = set()
        while self.clock.time() < end:
            await manager.tick()
            await self.step()
            if p.has_rpc('piaomiaolu_do_event'):
                break
            run = manager.instance_for_player(self.viewer)
            self.assertEqual(run.number, number)
            if run.finished:
                self.assertTrue(full and run.blocked, (scene, self.server.gaps.counts))
                self.assertEqual(p.props['piaomiaolu'], old)
                self.assertNotIn(old['task_ins'], old['ins_finish_before'])

                def free(state):
                    bag = state[NORMAL_BAG]
                    for key, item in list(bag.items()):
                        if isinstance(item, dict) and item.get('No') == 201043:
                            del bag[key]
                await self.edit(self.viewer, free)
                self.clock.elapsed += 6
                full = False
                continue
            mobs = [e for e in p.entries.values()
                    if e.kind == 'Monster' and e.number in candidates and e.hp]
            if mobs:
                mob = min(mobs, key=lambda e: math.dist(e.xyz, p.raw.xyz))
                self.assertEqual(mob.hp, mob.data['attr']['HP_MAX'])
                await self.fight_to_end(mob, end)
                self.assertIn(mob.wire, p.kills)
                killed.add(mob.serial)
            else:
                self.clock.elapsed += 1
        self.assertTrue(killed, (scene, self.where()))
        if scene == 7115:
            self.assertEqual(killed, {2, 3})
        if scene == 7116:
            self.assertTrue({1, 2, 3} <= killed)
        self.assertFalse(full)
        events = [r[0]['event'] for r in p.take('piaomiaolu_do_event')]
        expected = [pm.E_INS_RESULT] if repeat else [pm.E_REWARD, pm.E_INS_RESULT]
        self.assertEqual(events, [pm.E_BOSS_RESULT] if number in pm.BOSS_TASKS else expected,
                         (scene, self.server.gaps.counts))
        await p.call('apply_exit_space')
        await self.transfer()

    def load_chapters(self):
        # Only until the 42 separately reviewed exports are registered by the main branch.
        if not pm.scene_ready(self.tw, 7112):
            folder = ROOT / 'data/tw/supplements/tw-typed-wave3a1-piaomiaolu'
            extra = ExportRows(folder)
            self.assertEqual(len(extra), 42)
            self.assertTrue(extra.keys().isdisjoint(self.tw.rows))
            self.world.tw = self.tw = TwData(ChainMap(extra, self.tw.rows))

    async def test_all_reachable_chapters_inventory_retry_and_login(self):
        self.load_chapters()
        rules = pm.load_rules(self.tw)
        cleared = set()
        for no, chain in pm.CHAPTERS.items():
            for stage, (number, scene) in enumerate(chain[:-1]):
                root = self.peer.props['piaomiaolu']
                if len(root['ins_finish_today']) == rules.runs_per_week:
                    self.clock.elapsed += 7 * 86400
                    await self.piaomiao('get_ins')
                idx = no * 100 + stage
                self.assertEqual((await self.piaomiao('add_ins', idx))['data']['task_ins'], idx)
                await self.play_stage(number, scene, full=idx == 200)
                cleared.add(idx)
                if idx == 200:
                    await self.reboot()
                    self.load_chapters()
                root = self.peer.props['piaomiaolu']
                self.assertEqual(set(root['ins_finish_before']), cleared)
                self.assertEqual(root['fragment'], sum(rules.chapters[no].fragments[:stage + 1]))
            for _ in rules.chapters[no].chips:
                await self.piaomiao('exchange_chip')
            await self.piaomiao('challenge_boss')
            await self.play_stage(*chain[-1])
            root = self.peer.props['piaomiaolu']
            self.assertEqual((root['boss_idx'], root['chip'], root['fragment']), (no + 1, 0, 0))
            self.assertEqual(bool(root['all_boss_finished']), no == 4)
        await self.relogin()
        await self.piaomiao('get_ins')
        self.assertTrue(self.peer.props['piaomiaolu']['all_boss_finished'])
        self.assertEqual(len(self.peer.props['piaomiaolu']['ins_finish_before']), 21)

    async def test_piaomiaolu_repeat_real_hits_in_both_reward_modes(self):
        from hjyy.services import draft_rewards
        for index, enabled in enumerate((False, True), 1):
            self.server.config = replace(self.server.config, draft_kill_rewards=enabled)
            self.peer, self.viewer = await self.login(index, create=True, level=100)
            self.reset_controls()
            self.scene = self.peer.raw.map_no
            stamp = int(self.clock.time()) - 7 * 86400
            supplies = (*self.food, MANA)

            def prepare(data):
                data['piaomiaolu']['ins_finish_before'][100] = stamp
                for no in supplies:
                    self.world.normal_items.grant(data, no, 2)
            await self.edit(self.viewer, prepare)
            await self.piaomiao('add_ins', 100)
            before = self.peer.props['base']['exp']
            await self.play_stage(*pm.CHAPTERS[1][0], repeat=True)
            amount = draft_rewards.amount(self.server.config, 'exp_id', 47201, 100) or 0
            self.assertEqual(self.peer.props['base']['exp'] - before, amount)
            self.assertEqual(self.peer.props['piaomiaolu']['fragment'], 0)
            await self.peer.close()

    async def reboot(self, *other):
        await asyncio.gather(*(p.close() for p in (self.peer, *other)))
        await self.wait_empty()
        await self.stack.aclose()
        # Inject the same game date before the server reloads the SQLite encounter.
        init = partialmethod(dmj.Instances.__init__, auto=False, clock=self.clock.time)
        with patch.object(dmj.Instances, '__init__', init):
            await self.start()
        self.world = self.server.world
        self.pve = self.world.p11_pve
        self.world.p11_team.clock = self.clock.time
        self.world.piaomiaolu.clock = self.clock.time
        self.world.piaomiaolu.auto = False
        handler = self.server.avatar_members.current.by_name['combat_hit'].handler
        self.enterContext(patch.dict(handler.__globals__, time=self.clock))
        self.tw = self.world.tw
        self.peer, self.viewer = await self.login()
        self.reset_controls()
        self.scene = self.peer.raw.map_no

    async def test_world_boss_full_formula_and_real_damage(self):
        p = self.peer
        manager = self.world.world_boss
        self.clock.elapsed += manager.begin_ts - self.clock.time()
        await self.pve.tick()
        spawn = self.tw.get('spaces.s5.reservation', 1)
        await self.travel(5, spawn['position'])
        await p.call('rpc_world_boss_fetch_boss_info')
        eid, = await p.wait_rpc('worldboss_broadcast_boss_id')
        await p.wait_rpc('worldboss_sync_score_and_rank')
        mob = await self.visible({81052})
        self.assertEqual(mob.wire, eid)
        full = world_boss.base_health(self.tw, mob.number)
        self.assertEqual(mob.hp, full)
        await self.attack(mob)
        dealt = full - mob.hp
        self.note('world boss', mob.number, 'maximum', full, 'first attack', dealt)
        self.assertGreater(dealt, 0)
        await p.call('rpc_world_boss_fetch_boss_info')
        own, ranks, _, _, _, total, _ = await p.wait_rpc('worldboss_sync_score_and_rank')
        self.assertEqual((own, ranks[0]['score'], total), (dealt,) * 3)
        self.assertFalse(p.props['world_boss']['auction_allowed'])
        await self.reboot()
        self.assertEqual(self.world.world_boss.hp, full - dealt)
        self.assertFalse(self.world.world_boss.lots)

    async def test_solo_interrupted_server_refunds_once(self):
        p = self.peer
        await p.ask('trial_single_decide_duanwei', back='rpc_trial_single_back')
        await p.call('rpc_trial_single_enter_space', 1)
        await self.transfer()
        self.assertEqual(p.props[dmj.SOLO]['join_week_cnt'], 1)
        await self.reboot()
        await self.peer.wait_for(lambda: self.peer.props[dmj.SOLO]['join_week_cnt'] == 0)
        await self.relogin()
        self.assertEqual(self.peer.props[dmj.SOLO]['join_week_cnt'], 0)
        self.assertEqual(self.peer.props[dmj.SOLO]['reward_week_cnt'], 0)
        self.assertEqual(await self.scalar("SELECT count(*) FROM p11_pve_shared WHERE kind LIKE 'solo:%'"), 0)
        self.assertEqual(await self.scalar("SELECT count(*) FROM character_emails WHERE source='p11_pve'"), 0)

    async def bandits(self, action, *args):
        event, code, envelope = await self.peer.ask('bandit_boss_get_' + action, *args,
                                                   back='bandit_boss_do_event')
        self.assertEqual(code, 0)
        return envelope['data']

    async def bandit_location(self, info):
        scene = info['space_no']
        spawn = tuple(info['pos'])
        origin = self.tw.get('scene_info', scene)['entrance']
        # Stay inside enter=8.0 even if float32 wire rounding increases the distance.
        await self.travel(scene, self.stand_off(origin, spawn, 7.5))
        return await self.visible({info['boss_no']})

    async def test_bandits_two_teams_and_restart(self):
        second, other = await self.login(1, create=True)
        first, role = self.peer, self.viewer
        for index, (p, member) in enumerate(((first, role), (second, other)), 1):
            await self.found_guild([member], funds=0, seq=index)
            await p.call('team_create', 5)
            await p.barrier()
        self.assertNotEqual(first.props['team']['team_id'], second.props['team']['team_id'])
        day = day_play.game_day(self.tw, self.clock.time())
        opening, end = p11_schedule.windows(self.tw, 62, day)[0]
        self.clock.elapsed += opening - self.clock.time()
        await self.pve.tick()
        juniors = await self.bandits('boss_info')
        self.assertEqual(sorted(row['space_no'] for row in juniors), [5, 21, 24])
        for row in juniors:
            self.assertEqual((await self.bandits('current_state'))['stage'], bandit_boss.JUNIOR_ALREADY)
            mob = await self.bandit_location(row)
            self.assertEqual(mob.hp, mob.data['attr']['HP_MAX'])
            await self.fight_to_end(mob, end)
        self.assertEqual((await self.bandits('current_state'))['stage'], bandit_boss.SENIOR_ALREADY)
        senior, = await self.bandits('boss_info')
        self.assertEqual((senior['boss_no'], senior['space_no']), (28125, 28))
        boss = await self.bandit_location(senior)
        total = boss.hp
        await self.attack(boss)
        first_hit = total - boss.hp
        first_cooldowns = self.cd.copy()
        self.peer, self.viewer = second, other
        self.reset_controls()
        same = await self.bandit_location(senior)
        self.assertEqual(same.wire, boss.wire)
        await self.attack(same)
        second_hit = total - first_hit - same.hp
        self.assertGreater(min(first_hit, second_hit), 0)
        eid, owners = await second.ask('aggro_get_boss_first_hit_info', same.wire,
                                       back='rpc_combat_get_boss_first_hit_info')
        self.assertEqual(eid, boss.wire)
        leader = first.raw.entity.id.decode()
        self.assertEqual(set(owners), {leader})
        self.assertTrue(owners[leader]['is_leader'])
        ranks = await self.bandits('damage_info', same.wire)
        self.assertEqual([r['damage'] for r in ranks], sorted((first_hit, second_hit), reverse=True))
        self.assertEqual(len({r['guild_name'] for r in ranks}), 2)
        for entry in ranks:
            self.assertAlmostEqual(entry['percent'], entry['damage'] * 100 / total, places=4)
        await self.reboot(first)
        self.cd = first_cooldowns
        mob = await self.bandit_location(senior)
        self.assertEqual(mob.hp, total - first_hit - second_hit)
        self.assertEqual(await self.bandits('damage_info', mob.wire), ranks)
        _, saved = await self.peer.ask('aggro_get_boss_first_hit_info', mob.wire,
                                       back='rpc_combat_get_boss_first_hit_info')
        self.assertEqual(saved, owners)
        # 28125 has eightfold attack in monsters. Use actual dead_revive[1]
        # items for in-place revives if the first team cannot survive it.
        pill = self.tw.get('dead_revive', 1)['i_revive_item']
        await self.edit(self.viewer, lambda state: self.world.normal_items.grant(state, pill, 20))
        while mob.hp and mob.guid in self.peer.entries and self.clock.time() < end:
            try:
                await self.fight_to_end(mob, end)
            except InterruptedByDeath:
                await self.peer.call('revive_inplace')
                await self.peer.barrier()
                self.assertGreater(self.peer.props['attr']['HP'], 0)
                self.stamped = None
                await self.step(self.tw.get('skill', f'{BASIC}_1')['cd'] + 1)
        self.assertEqual(await self.bandits('boss_info'), [])
        sql = "SELECT count(*) FROM character_emails WHERE source='bandit_boss' AND idempotency_key LIKE ?"
        for row in (2, 4, 5):
            self.assertEqual(await self.scalar(sql, f'bandit:%:28125:{row}:%'), 2 if row == 2 else 1)
        await self.reboot()
        self.assertEqual(await self.bandits('boss_info'), [])
        self.assertEqual(await self.scalar(sql, 'bandit:%'), 7)
