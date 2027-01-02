"""TW 63.1.1.79 server-only draft. Wave 9 Android requests on loopback, disposable SQLite."""
from dataclasses import replace
from itertools import count
import math
import random
import time
from types import SimpleNamespace
from unittest.mock import patch

from tests.movement_clock import movement_clock
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import battle_hits, beginner_treasury as treasury, chapter, chapter_rules as rules
from hjyy.services import dungeon, lunjian_battle as duel, p8_renwuzhi as persona, p11_dmj as dmj
from hjyy.services import story_monsters, tasks
from tests.integration import test_dungeon_coop as coop, test_wave9a_guides as guides
from tests.integration import test_wave9a_social as social, test_wave9b_motion as motion
from tests.integration.dungeon_character import HUASHAN, prepare_character
from tests.integration.lv129_support import Loopback


class Stories(Loopback):
    talk = guides.Guides.talk
    guide = guides.Guides.guide
    fetch = guides.Guides.fetch
    do_task = guides.Guides.do_task
    enter = guides.Guides.enter
    land = guides.Guides.land
    advance = guides.Guides.advance
    walk = guides.Guides.walk
    battle = guides.Guides.battle

    async def animation(self, peer, tid, no):
        # imp_tasks:368, TaskService._finish_cut_scene_cb:1318. The only
        # finish_task is BEFORE the callback. Do not mask a stall by retrying.
        self.assertEqual(await self.rpc(peer, 'finish_task', tid, back='task_play_finish_animation'),
                         [{'task_no': no}])
        movie, = self.tw.get('tasks', no)['animation_no']
        params = dict(cutscene_no=movie, cutscene_id=peer.raw.entity.id)
        await self.keyword_call(peer, 'rpc_start_cutscene', **params, skill_id_interrupted=0)
        await self.keyword_call(peer, 'rpc_stop_cutscene', **params, skip=False, save=True)
        coop.IDX_MAP[calculate_rpc_index('finish_task_back')] = 'finish_task_back'
        await peer.call('finish_task_animation', tid)
        reply = await peer.wait_rpc('finish_task_back', lambda d: d[-1] == tid.encode())
        self.assertEqual(reply[:3], [1, 0, {'task_no': no}])
        await peer.wait_for(lambda: no in peer.props[chapter.FINISHED])

    async def test_ziwei_animation_receipt_advances_once_then_interface_and_restart(self):
        peer, role = await self.new_peer(0, level=40, school=3)
        await self.fetch(peer, role, 19)
        await self.do_task(peer, role, 31456, [rules.DIALOG])
        tid = self.active(role, 31457)
        row = self.tw.get('tasks', 31457)
        await self.arrive(peer, role, row['target_space'], row['target_position'])
        await self.objective(peer, tid, 'finish_task_position', rules.DESTINATION)
        await peer.call('finish_npc_dialog', tid)
        await self.animation(peer, tid, 31457)
        self.assertNotIn(('task', 'finish_npc_dialog', 'task_conditions'), self.server.gaps.counts)
        self.assertLess(math.dist(role.actor.body.position, row['finish_space_position']), .01)
        successor = self.active(role, 31458)
        await peer.call('finish_task_animation', tid)
        await peer.call('finish_task', tid)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, 31458), successor)
        for no in (31458, 31459):
            await self.do_task(peer, role, no, [rules.DIALOG])
        self.assertEqual(self.item_count(role, 3118022), 3)
        await self.do_task(peer, role, 31460, [tasks.ACCESS])
        self.assertEqual((await self.guide(peer, 19, 'get_reward'))[:2], [1, 0])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertTrue(set(treasury.chains(self.tw)[19]) <= peer.props[chapter.FINISHED].keys())
        self.assertEqual((await self.guide(peer, 19, 'get_reward'))[1], treasury.ERR_HAS_GET)

    async def test_mowen_room_exit_resume_and_ending_unlock(self):
        peer, role = await self.new_peer(0, level=129, school=HUASHAN)
        await self.edit(role, lambda s: prepare_character(s, self.world, school=HUASHAN))
        await self.fetch(peer, role, 18)
        for no in (50400, 50401):
            await self.do_task(peer, role, no, [rules.DIALOG])
        self.assertEqual(await self.rpc(peer, 'renwuzhi_task_start', 1, back='renwuzhi_task_start_back'),
                         [0, {}])
        self.combat_time = time.time()
        self.enterContext(patch.object(story_monsters, 'time', SimpleNamespace(
            time=lambda: max(time.time(), self.combat_time))))
        ticks = count(time.monotonic() + 1, .5)
        self.enterContext(movement_clock(SimpleNamespace(
            monotonic=lambda: next(ticks), time=time.time)))
        no = self.tw.get('renwuzhi_task_story', 1)['show_task'][0]
        peer.inbox.clear()
        await self.enter(peer, role, no, no)
        while no != 42185:
            no = await self.advance(peer, role, no)
        room = self.tw.get('scene_info', 21045)
        tid = self.active(role, no)
        self.assertLess(math.dist(peer.raw.xyz, room['entrance']), .01)
        self.assertNotIn(50402, peer.props[chapter.FINISHED])
        flags = dict(call_from_client=True, not_has_map_change=True)
        dest = room['out_space_no_online']
        bad = dict(flags, position=list(room['entrance']))
        rejected = await self.rpc(peer, 'apply_enter_space', dest, b'', bad, back='rpc_enter_space_back')
        self.assertEqual(rejected[1], dungeon.ERR_ENTER_SPACE_OF_INVALID_SPACENO)
        self.assertEqual(role.actor.body.spaceno, 21045)
        await peer.call('apply_enter_space', dest, b'', flags)
        await self.land(peer, role, dest)
        self.assertLess(math.dist(peer.raw.xyz, room['out_point']), .01)
        await self.restart()
        peer, role = await self.resume(0)
        await self.enter(peer, role, 0, no)
        self.assertEqual(self.active(role, no), tid)
        self.assertLess(math.dist(peer.raw.xyz, room['entrance']), .01)
        while no != 42217:
            no = await self.advance(peer, role, no)
        self.assertNotIn(50402, peer.props[chapter.FINISHED])
        await self.animation(peer, self.active(role, no), no)
        await peer.wait_for(lambda: 50402 in peer.props[chapter.FINISHED])
        self.assertTrue(self.active(role, 50403))
        await peer.call('apply_enter_space', dest, b'', flags)
        await self.land(peer, role, dest)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertTrue(treasury.mowen_complete(self.tw, peer.props[persona.TASK_ROOT]))
        self.assertTrue({42185, 42217, 50402} <= peer.props[chapter.FINISHED].keys())

    async def test_solo_fatal_strike_revives_before_timed_return(self):
        await self.private_clock()
        peer, role = await self.new_peer(0, level=129, school=HUASHAN)
        await self.rpc(peer, 'trial_single_decide_duanwei', back='rpc_trial_single_back')
        npc = await self.talk(peer, role, 21, 904)
        home = role.actor.body.position
        peer.inbox.clear()
        # dmj_single_level.random_scenes and school 1's first random_minion.
        self.pve.rng = random.Random(19)
        await peer.call('rpc_trial_single_enter_space', 1)
        await self.acknowledge_transfer([peer], [role])
        run = self.pve.instance_for_player(role)
        self.assertEqual(run.scene, 9030)
        self.now = run.minions[0][0]
        await self.pve.tick()
        mob, = (m for m in run.monsters.values() if m.template == 70114)
        async with role.lock:
            for _ in range(100):
                await battle_hits.monster_strike(self.world, role, mob, self.now)
                if role.combat.dead:
                    break
                self.now += mob.body.point.attack[-1]
        self.assertTrue(role.combat.dead)
        self.assertEqual(self.base(role)['dead_client_info']['killer'], mob.template)
        await self.pve.tick()
        await peer.wait_for(lambda: peer.props[dmj.SOLO]['trial_state'] == dmj.FAIL.encode()
                            and peer.props['attr']['HP'] == peer.props['attr']['HP_MAX'])
        self.assertFalse(role.combat.dead)
        self.assertFalse(self.base(role)['dead_client_info'])
        self.assertFalse(self.pve.private_monster_pool(run))
        self.assertNotIn(npc.guid, peer.scene_objects)
        self.assertEqual(run.death_return_at, self.now + self.tw.get('dmj_single_param', 1)['gameover_countdown'])
        await peer.call('rpc_dmj_single_failed')
        await peer.call('rpc_dmj_single_update_state')
        await self.rpc(peer, 'rpc_dmj_single_level', back='rpc_trial_single_cur_level_back')
        self.now = run.death_return_at - .01
        await self.pve.tick()
        self.assertEqual(role.actor.body.spaceno, 9030)
        self.assertFalse(role.pending)
        self.now = run.death_return_at
        await self.pve.tick()
        await self.acknowledge_transfer([peer], [role])
        self.assertEqual(peer.raw.map_no, 21)
        self.assertLess(math.dist(home, peer.raw.xyz), .01)
        await peer.wait_for(lambda: npc.guid in peer.scene_objects)
        self.assertEqual(peer.scene_objects[npc.guid][2]['No'], 417003)
        self.assertNotIn(mob.guid, peer.scene_objects)
        self.assertFalse(self.pve.runs)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertFalse(role.combat.dead)
        self.assertEqual(peer.props['attr']['HP'], peer.props['attr']['HP_MAX'])
        self.assertFalse(self.base(role)['dead_client_info'])
        self.assertEqual(peer.props[dmj.SOLO]['join_week_cnt'], 1)
        self.assertEqual(peer.props[dmj.SOLO]['reward_week_cnt'], 0)


class Arena(Loopback):
    match = social.Social.match
    arena = social.Social.arena

    async def test_result_click_only_returns_owner_then_other_times_out(self):
        a, left, b, right, battle = await self.match()
        await a.call('arena_leave_battle_space')
        for peer in (a, b):
            await peer.call('arena_prepare')
        await a.wait_for(lambda: battle.state == duel.FIGHTING)
        before = time.monotonic()
        await a.call('arena_battle_end')
        await self.arena(a, 4)
        await self.arena(b, 4)
        await a.wait_for(lambda: battle.state == duel.SETTLED)
        self.assertGreaterEqual(battle.return_at, before + duel.RESULT_SECONDS)
        await duel.tick_battles(self.world, before + self.tw.get('lunjian', 1)['back_time'])
        self.assertEqual(left.actor.body.spaceno, battle.arena)
        await a.call('arena_leave_battle_space')
        await a.call('arena_leave_battle_space')
        await self.acknowledge_transfer([a], [left])
        self.assertEqual(a.raw.map_no, 5)
        self.assertIsNone(duel.battle_for(self.world, left))
        await duel.tick_battles(self.world, battle.return_at - .01)
        self.assertEqual(right.actor.body.spaceno, battle.arena)
        self.assertFalse(right.pending)
        await duel.tick_battles(self.world, battle.return_at)
        await self.acknowledge_transfer([b], [right])
        self.assertEqual(b.raw.map_no, 5)
        self.assertEqual(battle.state, duel.CLOSED)
        await self.restart()
        for idx in (0, 1):
            peer, _ = await self.resume(idx)
            self.assertEqual(peer.props['lunjian']['day_finish_num'], 1)
            self.assertEqual(peer.props['lunjian']['is_win'], idx == 1)
            self.assertFalse(peer.props['lunjian']['is_in_lunjian'])


class Jump(Loopback):
    checkpoint = motion.Ship.checkpoint
    start_clock = motion.Motion.start_clock
    pose = motion.Motion.pose
    barrier = motion.Motion.barrier

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def test_section_12_stops_midair_then_lands_without_distance_correction(self):
        peer, role = await self.checkpoint(6, 50606, 1)
        tid = self.active(role, 50606)
        # Wave 9 pure P2929,2951,2962,2988–2996. Player input pauses for
        # guides 21–23. Only the position after stop_local_move can persist.
        start = (123.31714630126953, -15.60827922821045, 150.55682373046875)
        await self.move_to(role, start)
        self.start_clock()
        await peer.call('guide_start', 12)
        for n in (17, 18):
            await peer.call('guide_process_step', 12, n, 1)
            await peer.call('guide_process_step', 12, n, 0)
        await peer.call('jump_change_land_state', 0)
        await peer.call('guide_process_step', 12, 19, 1)
        await self.keyword_call(peer, 'start_local_move', space_id=peer.raw.space_id)
        await self.pose(peer, 100, start)
        self.assertTrue(role.travel.local_moving)
        for n in (19, 20, 21):
            await peer.call('guide_process_step', 12, n, 0)
            await peer.call('guide_process_step', 12, n + 1, 1)
        await self.pose(peer, 25144, (91.3765, 4.0688, 90.2932))
        await peer.call('guide_process_step', 12, 22, 0)
        await peer.call('guide_process_step', 12, 23, 1)
        self.assertEqual(await self.rpc(peer, 'guide_finish', 12, back='guide_finish_back'), [12])
        await peer.call('guide_process_step', 12, 23, 0)
        await self.pose(peer, 33270, (90.8512, 4.2367, 89.2891))
        end = self.tw.get('tasks', 50606)['target_position']
        await self.pose(peer, 35039, end)
        self.assertEqual(tuple(round(v, 4) for v in role.actor.body.position),
                         tuple(round(v, 4) for v in end))
        self.tick = 36600
        await self.keyword_call(peer, 'stop_local_move', pos=end, b=True)
        await self.barrier(peer)
        self.assertLess(math.dist(role.actor.body.position, end), .001)
        await self.pose(peer, 36685, (87.22, -7.7158, 82.46))
        await peer.call('jump_change_land_state', 1)
        await self.objective(peer, tid, 'finish_task_position', rules.DESTINATION)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(await self.rpc(peer, 'finish_task', tid, back='task_play_finish_animation'),
                         [{'task_no': 50606}])
        await self.objective(peer, tid, 'finish_task_animation', rules.CUTSCENE)
        await self.finish(peer, tid)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertTrue(peer.props[chapter.FINISHED][50606])
        self.assertTrue(self.active(role, 50607))
