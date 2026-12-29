"""TW 63.1.1.79 server-only draft. TCP loopback, real packets and disposable SQLite."""
import math
import random

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import battle_hits, chapter, p8_renwuzhi as persona, p9_jianghu_world as events
from hjyy.services import p11_dmj as dmj
from hjyy.services.tw_contracts import sync_event
from hjyy.sync.p9_jianghu import JOURNAL, WORLD
from tests.integration import test_dungeon_coop as coop, test_wave10a_story_motion as prior
from tests.integration.dungeon_character import HUASHAN
from tests.integration.lv129_support import Loopback

CLICK = 'rpc_bigjianghu_button_click'
RESULT = 'world_common_result_client'
NOTICE = 'rpc_notice_pop'


class EngineE3(Loopback):
    talk = prior.Stories.talk
    enter = prior.Stories.enter
    land = prior.Stories.land
    advance = prior.Stories.advance
    walk = prior.Stories.walk
    animation = prior.Stories.animation

    def watch(self, *names):
        for name in names:
            coop.IDX_MAP[calculate_rpc_index(name)] = name

    async def complete_movie(self):
        peer, role = await self.new_peer(0, level=129, school=HUASHAN)
        self.watch('task_event_from_server', 'finish_task_back')
        self.assertEqual(await self.rpc(peer, 'renwuzhi_task_start', 1,
                                        back='renwuzhi_task_start_back'), [0, {}])
        no = self.tw.get('renwuzhi_task_story', 1)['show_task'][0]
        await self.enter(peer, role, no, no)
        for successor in (42261, 42182, 42184):
            no = await self.advance(peer, role, no)
            self.assertEqual(no, successor)
        self.assertEqual(peer.raw.map_no, 21054)
        old = self.active(role, no)
        peer.inbox.clear()
        await self.animation(peer, old, no)
        tid = self.active(role, 42185)
        await peer.wait_rpc('task_event_from_server', lambda a: a[0] == tid.encode() and a[2] == chapter.INSERT)
        self.assertEqual(peer.props[persona.TASK_ROOT]['stories'][1]['continue_task_no'], 42185)
        # INSERT is sent before the receipt is acknowledged and the pending
        # transfer is registered. Inspect both only after the handler finishes.
        async with role.lock:
            self.assertFalse(peer.seen('on_teleport_out'))
            change = role.view.persona_change
            self.assertFalse(change.exited.is_set())
        return peer, role, no, old, tid, change

    async def test_mowen_cutscene_exit_then_private_transfer_and_cold_continue(self):
        peer, role, no, old, tid, change = await self.complete_movie()
        source_id, epoch = peer.raw.space_id, role.view.epoch
        await peer.call('sa_logger_cg_action', dict(cg_id=42198))
        await peer.call('try_transfer_to_task_inst', tid)
        await peer.call('finish_task_animation', old)
        await self.rpc(peer, 'message_board_get_msg', b'', back='rpc_message_board_event')
        self.assertFalse(peer.seen('finish_task_back'))
        self.assertFalse(change.exited.is_set())
        self.assertFalse(peer.seen('on_teleport_out'))
        await peer.call('sa_logger_cg_action', dict(cg_id=no))
        await peer.wait_for(change.exited.is_set)
        await peer.call('sa_logger_cg_action', dict(cg_id=no))
        await peer.wait_rpc('on_teleport_in')
        self.assertEqual(peer.take('on_teleport_out'), [[21045]])
        self.assertFalse(peer.seen('on_teleport_in'))
        self.assertTrue(role.pending)
        self.assertGreater(role.view.epoch, epoch)
        self.assertFalse(role.view.members)
        self.assertFalse(peer.scene_objects)
        room_id = peer.raw.space_id
        self.assertNotEqual(room_id, source_id)
        room = self.tw.get('scene_info', 21045)
        self.assertEqual(peer.raw.map_no, 21045)
        self.assertLess(math.dist(peer.raw.xyz, room['entrance']), .01)
        self.assertAlmostEqual(peer.raw.yaw, room['orientation'], places=5)
        await peer.confirm_arrival()
        await peer.wait_for(lambda: not role.pending)
        flags = dict(call_from_client=True, not_has_map_change=True)
        await peer.call('apply_enter_space', room['out_space_no_online'], b'', flags)
        await self.land(peer, role, room['out_space_no_online'])
        await self.restart()
        peer, role = await self.resume(0)
        await self.enter(peer, role, 0, 42185)
        self.assertEqual(self.active(role, 42185), tid)
        self.assertNotEqual(peer.raw.space_id, room_id)
        self.assertLess(math.dist(peer.raw.xyz, room['entrance']), .01)
        self.assertEqual(await self.advance(peer, role, 42185), 42186)

    async def test_exit_during_movie_wait_cancels_old_trip_and_allows_world_reentry(self):
        peer, role, no, _, tid, change = await self.complete_movie()
        flags = dict(call_from_client=True, not_has_map_change=True)
        outside = self.tw.get('scene_info', peer.raw.map_no)['out_space_no_online']
        await peer.call('apply_enter_space', outside, b'', flags)
        await self.land(peer, role, outside)
        await peer.call('sa_logger_cg_action', dict(cg_id=no))
        await change.task
        self.assertFalse(change.exited.is_set())
        self.assertEqual(peer.raw.map_no, outside)
        self.assertFalse(role.pending)
        self.assertFalse(peer.seen('on_teleport_in'))
        await peer.call('apply_enter_space', 21045, b'', flags)
        await self.land(peer, role, 21045)
        self.assertEqual(self.active(role, 42185), tid)
        self.assertLess(math.dist(peer.raw.xyz, self.tw.get('scene_info', 21045)['entrance']), .01)

    async def spawn(self, peer, role, effect, trigger):
        scene_area, = self.tw.get(events.TRIGGERS, trigger)['scene_range_in']
        row = self.tw.get(events.EFFECTS, effect)
        await self.arrive(peer, role, scene_area[0], row['npc_coordinate'])
        await peer.call('rpc_bigjianghu_enter_region_in_space', *scene_area)
        return await self.visible(peer, role, row['npc_local_create'])

    async def visible(self, peer, role, npc):
        def actor():
            return next((m.actor for m in role.view.members.values()
                         if m.actor.template == npc and m.actor.guid in peer.scene_objects), None)
        await peer.wait_for(actor, desc=f'NPC {npc}')
        return actor()

    async def close_dialog(self, peer, role, npc):
        args = dict(npc_no=npc.template, npc_id=npc.entity.wire_id)
        await peer.call('chat_with_npc_begin', args)
        await peer.wait_for(lambda: role.view.dialog_npc is npc)
        await peer.call('chat_with_npc_end', args)
        await peer.wait_for(lambda: role.view.dialog_npc is None)

    async def test_jinling_close_then_choice_cost_hide_and_restart(self):
        peer, role = await self.new_peer(0, level=80)
        npc = await self.spawn(peer, role, 550, 200)
        self.assertEqual(npc.template, 102021)
        cost = self.tw.get(events.EFFECTS, 551)['token_deduct'][1]
        await self.edit(role, lambda state: state['base'].update(gold=cost * 2))
        self.watch(RESULT, NOTICE)
        await self.close_dialog(peer, role, npc)
        await peer.call(CLICK, 171, 10)
        await peer.wait_rpc(NOTICE)
        await peer.call(CLICK, 471, 10)
        await peer.wait_rpc(NOTICE)
        self.assertEqual(self.base(role)['gold'], 2 * cost)
        await self.close_dialog(peer, role, npc)
        await peer.call(CLICK, 471, 10)
        for kind in ('npc_popo', 'npc_dialog'):
            event, = await peer.wait_rpc(RESULT)
            self.assertEqual(event['event'], kind.encode())
            self.assertEqual(event['data']['npc_id'], npc.entity.wire_id)
        self.assertEqual(peer.props['base']['gold'], cost)
        self.assertEqual(peer.props[WORLD]['attr']['djh_dutu_jieqian'], 1.0)
        self.assertEqual(peer.scene_objects[npc.guid][2][WORLD]['attr']['npc_button_hide'], [1, 2])
        self.assertNotIn(JOURNAL, peer.props)
        await self.restart()
        peer, role = await self.resume(0)
        await self.arrive(peer, role, 7, self.tw.get(events.EFFECTS, 550)['npc_coordinate'])
        restored = await self.visible(peer, role, npc.template)
        self.assertEqual(peer.scene_objects[restored.guid][2][WORLD]['attr']['npc_button_hide'], [1, 2])
        await self.close_dialog(peer, role, restored)
        await peer.call(CLICK, 472, 10)
        await peer.wait_rpc(NOTICE)
        self.assertEqual(self.base(role)['gold'], cost)
        self.assertNotIn('djh_dutu_quanshuo', peer.props[WORLD]['attr'])
        self.assertFalse(peer.seen(RESULT))

    async def test_advice_other_npc_and_watchman(self):
        peer, role = await self.new_peer(0, level=80)
        self.watch(RESULT)
        npc = await self.spawn(peer, role, 550, 200)
        balance = self.base(role).get('gold', 0)
        await self.close_dialog(peer, role, npc)
        await peer.call(CLICK, 472, 10)
        await peer.wait_rpc(RESULT)
        await peer.wait_rpc(RESULT)
        self.assertEqual(self.base(role).get('gold', 0), balance)
        self.assertEqual(peer.props[WORLD]['attr']['djh_dutu_quanshuo'], 1.0)
        watch = self.tw.get('spaces.s7.npc', 282)
        await self.move_to(role, watch['position'])
        npc = await self.visible(peer, role, watch['npc_no'])
        await self.close_dialog(peer, role, npc)
        await peer.call(CLICK, 171, 10)
        await peer.wait_for(lambda: 112285 in role.combat.effects)
        npc = await self.spawn(peer, role, 1675, 757)
        await self.close_dialog(peer, role, npc)
        await peer.call(CLICK, 1703, 10)
        event, = await peer.wait_rpc(RESULT)
        self.assertEqual(event['data']['npc_id'], npc.entity.wire_id)
        aid = self.tw.get(events.EFFECTS, 1673)['achievement']
        self.assertIn(aid, peer.props['achievement']['finish_achievements'])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertIn(aid, peer.props['achievement']['finish_achievements'])
        self.assertEqual(peer.props[WORLD]['attr']['djh_dutu_quanshuo'], 1.0)

    async def test_trial_death_owner_event_after_revive_no_clear_and_timed_return(self):
        await self.private_clock()
        peer, role = await self.new_peer(0, level=129, school=HUASHAN)
        await self.rpc(peer, 'trial_single_decide_duanwei', back='rpc_trial_single_back')
        await self.talk(peer, role, 21, 904)
        peer.inbox.clear()
        self.pve.rng = random.Random(19)
        await peer.call('rpc_trial_single_enter_space', 1)
        await self.acknowledge_transfer([peer], [role])
        run = self.pve.instance_for_player(role)
        self.assertEqual(run.scene, 9030)
        self.now = run.minions[0][0]
        await self.pve.tick()
        mob, = (m for m in run.monsters.values() if m.template == 70114)
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        self.watch(NOTICE, 'rpc_dmj_single_failed', 'sync_by_id')
        changes = []
        handle = peer._handle

        def observe(method, msg):
            handle(method, msg)
            if method == 10 and msg.guid == peer.raw.entity.guid:
                for prop in msg.props:
                    if prop.name.svalue == b'trial_state':
                        trial = peer.props[dmj.SOLO]
                        revived = any(a[:2] == [peer.raw.entity.id, sync_event('Revive')]
                                      for a in peer.seen('sync_by_id'))
                        changes.append((trial['trial_state'], trial['pre_level'], peer.props['attr']['HP'],
                                        mob.guid in peer.scene_objects, revived))
        peer._handle = observe
        async with role.lock:
            for _ in range(100):
                await battle_hits.monster_strike(self.world, role, mob, self.now)
                if role.combat.dead:
                    break
                self.now += mob.body.point.attack[-1]
        self.assertTrue(role.combat.dead)
        await self.pve.tick()
        seconds = self.tw.get('dmj_single_param', 1)['gameover_countdown']
        _, args = await peer.wait_rpc(NOTICE, lambda d: d[0] == 152216)
        self.assertIn(str(seconds).encode(), args[0])
        self.assertEqual(changes, [(dmj.FAIL.encode(), run.level, peer.props['attr']['HP_MAX'], False, True)])
        self.assertFalse(peer.seen('rpc_dmj_single_failed'))
        self.assertEqual(peer.props[dmj.SOLO]['pre_level'], 0)
        self.assertEqual(await self.rpc(peer, 'rpc_dmj_single_level', back='rpc_trial_single_cur_level_back'),
                         [{'level': run.level}])
        await peer.call('rpc_dmj_single_failed')
        await peer.call('rpc_dmj_single_update_state')
        self.now += seconds - .01
        await self.pve.tick()
        self.assertFalse(role.pending)
        self.assertEqual(role.actor.body.spaceno, 9030)
        self.now = run.death_return_at
        await self.pve.tick()
        await self.acknowledge_transfer([peer], [role])
        self.assertEqual(peer.raw.map_no, 21)
        self.assertEqual(len(changes), 1)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertFalse(self.base(role)['dead_client_info'])
        self.assertEqual(peer.props['attr']['HP'], peer.props['attr']['HP_MAX'])
        self.assertEqual(peer.props[dmj.SOLO]['reward_week_cnt'], 0)
        self.assertEqual(peer.props[dmj.SOLO]['pre_level'], 0)
        self.assertFalse(peer.props[dmj.SOLO]['trial_max_level_data'])

    async def test_jiangnan_invite_only_one_notice(self):
        a, left = await self.new_peer(0, level=19)
        b, right = await self.new_peer(1, level=19)
        self.watch('chaqi_do_event', NOTICE)
        scene = 5
        point = self.tw.get('scene_info', scene)['entrance']
        for peer, player in ((a, left), (b, right)):
            await self.arrive(peer, player, scene, point)
        await a.wait_for(lambda: right.actor.guid in a.nearby)
        a.inbox.clear()
        await a.call('chaqi_invite', b.raw.entity.id, a.raw.space_id, scene, list(point))
        await self.rpc(a, 'message_board_get_msg', b'', back='rpc_message_board_event')
        self.assertEqual(a.seen(NOTICE), [[152216, ['本機尚未開放插旗切磋，可前往金陵擂台比武。'.encode()]]])
        self.assertFalse(a.seen('chaqi_do_event'))
        self.assertFalse(b.seen('chaqi_do_event'))
        self.assertFalse(self.world.p11_team.spar.offers)
        await self.restart()
        a, _ = await self.resume(0)
        self.assertFalse(a.seen('chaqi_do_event'))
        self.assertFalse(self.world.p11_team.spar.offers)
