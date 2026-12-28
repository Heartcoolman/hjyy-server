"""TW 63.1.1.79 server-only draft. Loopback TCP with temporary SQLite."""
from itertools import count
from types import SimpleNamespace
import time
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import beginner_treasury as treasury, chapter, chapter_rules as rules
from hjyy.services import p8_renwuzhi as cards, p9_guanshan as gs, story_monsters, tasks
from tests.integration import lv129_growth, test_dungeon_coop as coop, test_wave2d2_renwuzhi as persona
from tests.integration.dungeon_character import HUASHAN, prepare_character
from tests.integration.lv129_support import Loopback


class Guides(Loopback):
    do_task = lv129_growth.Growth.do_task
    enter = persona.Persona.enter
    land = persona.Persona.land
    advance = persona.Persona.advance
    walk = persona.Persona.walk
    battle = persona.Persona.battle

    async def talk(self, peer, role, scene, serial):
        point = self.tw.get(f'spaces.s{scene}.npc', serial)
        await self.arrive(peer, role, scene, point['position'])
        actor, = (npc for npc in self.world.entrance_npcs[scene].values() if npc.placement == serial)
        await peer.wait_for(lambda: actor.guid in peer.scene_objects, desc=point['notes'])
        self.assertEqual(peer.scene_objects[actor.guid][2]['No'], point['npc_no'])
        await peer.call('chat_with_npc_begin', dict(npc_id=actor.entity.wire_id, npc_no=actor.template))
        await peer.wait_for(lambda: role.view.dialog_npc is actor, desc='server dialog')
        return actor

    async def guide(self, peer, idx, action='fetch_task'):
        return await self.rpc(peer, 'rpc_beginner_treasury_' + action, idx,
                              back='rpc_beginner_treasury_do_event')

    async def fetch(self, peer, role, idx):
        first = self.tw.get('beginner_treasury_task', idx)['initiating_task']
        event = 'task_event_from_server'
        coop.IDX_MAP[calculate_rpc_index(event)] = event
        self.assertEqual(await self.guide(peer, idx), [4, 0, {'idx': idx, 'task_no': first}])
        tid = self.active(role, first)
        self.assertEqual((await peer.wait_rpc(event, lambda d: d[0] == tid.encode()))[1:],
                         [{'task_no': first}, chapter.INSERT, []])
        self.assertEqual((await self.guide(peer, idx))[1], treasury.ERR_TASK_HAS_BEEN_FETCH)
        self.assertEqual((await self.guide(peer, idx, 'get_reward'))[1], treasury.ERR_NOT_FINISH_TASK)
        return tid

    async def test_ziwei_old_intent_and_simultaneous_star_guide(self):
        peer, role = await self.new_peer(0, level=39)
        for idx in (18, 19):
            self.assertEqual((await self.guide(peer, idx))[1], treasury.ERR_NOT_XIN_SHOU_TASK)
        await self.level(role, 40)
        await self.edit(role, lambda s: s[treasury.TREASURY]['tasks'].update({18: 1, 19: 1}))
        await self.restart()
        peer, role = await self.resume(0)
        star = await self.fetch(peer, role, 18)
        await self.fetch(peer, role, 19)
        await self.talk(peer, role, 7, 198)
        await self.do_task(peer, role, 31456, [rules.DIALOG])
        await self.do_task(peer, role, 31457, [rules.DESTINATION, rules.CUTSCENE])
        for number in (31458, 31459):
            await self.do_task(peer, role, number, [rules.DIALOG])
        self.assertEqual(self.item_count(role, 3118022), 3)
        tid = self.active(role, 31460)
        self.assertFalse((await self.rpc(peer, 'finish_task', tid, back='finish_task_back'))[0])
        await self.do_task(peer, role, 31460, [tasks.ACCESS])
        self.assertEqual((await self.guide(peer, 19, 'get_reward'))[:2], [1, 0])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, 50400), star)
        self.assertTrue(set(treasury.chains(self.tw)[19]) <= peer.props[chapter.FINISHED].keys())
        self.assertEqual((await self.guide(peer, 19, 'get_reward'))[1], treasury.ERR_HAS_GET)

    async def test_star_guide_uses_actual_mowen_ending_and_pays_once(self):
        peer, role = await self.new_peer(0, level=129, school=HUASHAN)
        await self.edit(role, lambda s: prepare_character(s, self.world, school=HUASHAN))
        await self.fetch(peer, role, 18)
        await self.talk(peer, role, 7, 167)
        for no in (50400, 50401):
            await self.do_task(peer, role, no, [rules.DIALOG])
        tid = self.active(role, 50402)
        self.assertFalse((await self.rpc(peer, 'finish_task', tid, back='finish_task_back'))[0])
        # Same private combat clock as the persona integration suite. No
        # chapter history, story ending or card reward is injected.
        self.combat_time = time.time()
        self.enterContext(patch.object(story_monsters, 'time', SimpleNamespace(
            time=lambda: max(time.time(), self.combat_time))))
        ticks = count(time.monotonic() + 1, .5)
        self.enterContext(patch.object(player_avatar, 'time', SimpleNamespace(
            monotonic=lambda: next(ticks), time=time.time)))
        self.assertEqual(await self.rpc(peer, 'renwuzhi_task_start', 1, back='renwuzhi_task_start_back'),
                         [0, {}])
        number = self.tw.get('renwuzhi_task_story', 1)['show_task'][0]
        peer.inbox.clear()
        await self.enter(peer, role, number, number)
        while number:
            number = await self.advance(peer, role, number)
        await peer.wait_for(lambda: 50402 in peer.props[chapter.FINISHED], desc='莫问结局')
        self.assertTrue(treasury.mowen_complete(self.tw, peer.props[cards.TASK_ROOT]))
        await peer.call('apply_enter_space', 5, '', {})
        await self.land(peer, role, 5)
        await self.restart()
        peer, role = await self.resume(0)
        for no in range(50403, 50408):
            if no == 50405:
                await self.talk(peer, role, 7, 1394)
            await self.do_task(peer, role, no, [rules.DIALOG])
        box, = self.tw.get('tasks', 50403)['reward_stuff_by_school_no'][HUASHAN - 1]
        self.assertEqual(self.item_count(role, box), 1)
        for no, amount, _ in self.tw.get('rewards', 52060)['fixed_stuff']:
            self.assertGreaterEqual(cards._bag_count(self.snapshot(role), no), amount)
        self.assertEqual((await self.guide(peer, 18, 'get_reward'))[:2], [1, 0])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertTrue(set(treasury.chains(self.tw)[18]) <= peer.props[chapter.FINISHED].keys())
        self.assertEqual((await self.guide(peer, 18))[1], treasury.ERR_HAS_GET)

    async def test_guanshan_guard_and_local_dialogues(self):
        peer, role = await self.new_peer(0, level=40)
        self.assertEqual(await self.rpc(peer, gs.SOLO, 10, back='rpc_' + gs.SOLO + '_back'), [0])
        tid = self.active(role, 87423)
        self.assertFalse((await self.rpc(peer, 'finish_task', tid, back='finish_task_back'))[0])
        await self.talk(peer, role, 46, 32)
        await self.do_task(peer, role, 87423, [rules.DIALOG])
        next_id = self.active(role, 87424)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, 87424), next_id)
        await self.do_task(peer, role, 87424, [rules.DIALOG])
        await self.do_task(peer, role, 87425, [tasks.ACCESS])
        reply, = await self.rpc(peer, gs.UNLOCK, 10, 1, back='rpc_second_school_enhance_back')
        self.assertEqual(reply['errcode'], 0)
        await self.do_task(peer, role, 87426, [rules.DIALOG])
        await self.talk(peer, role, 46, 73)
        await self.do_task(peer, role, 87427, [rules.DIALOG])
        self.assertEqual(self.base(role)['second_school'], 10)
        self.assertEqual(await self.rpc(peer, gs.JOIN, 10, back='rpc_' + gs.JOIN + '_back'), [gs.TASK_LEVEL])

    async def test_zhongyuan_buttons_and_solo_entrance(self):
        peer, role = await self.new_peer(0, level=129)
        npc = await self.talk(peer, role, 21, 646)
        self.assertEqual(role.actor.body.spaceno, 21)
        scene, = self.tw.get('npcs', npc.template)['button_1_params']
        await self.rpc(peer, 'team_create', self.tw.get('instance_guide', scene)['member_limit'],
                       back='team_event')
        peer.inbox.clear()
        await peer.call('apply_enter_space', scene, '', {})
        await self.acknowledge_transfer([peer], [role])
        self.assertEqual(role.actor.body.spaceno, scene)
        await peer.call('apply_exit_space')
        await self.acknowledge_transfer([peer], [role])
        await self.restart()
        peer, role = await self.resume(0)
        result, = await self.rpc(peer, 'trial_single_decide_duanwei', back='rpc_trial_single_back')
        self.assertEqual(result['errcode'], 0)
        await self.talk(peer, role, 21, 904)
        self.assertEqual(role.actor.body.spaceno, 21)
        peer.inbox.clear()
        await peer.call('rpc_trial_single_enter_space', 1)
        await self.acknowledge_transfer([peer], [role])
        self.assertEqual(self.world.p11_pve.instance_for_player(role).level, 1)
