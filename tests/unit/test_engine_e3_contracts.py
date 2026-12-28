"""63.1.1.79 server-only draft. Exercise real TW button graphs and movie ownership."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import unittest

from hjyy.services import p8_renwuzhi as story, p9_jianghu as service, p9_jianghu_world as world
from hjyy.sync.p9_jianghu import JOURNAL, WORLD
from tests.unit import test_p9a_jianghu as data

CLICK = 'rpc_bigjianghu_button_click'
TW = data.TW


class DialogButtons(unittest.TestCase):
    def spawn(self, effect, trigger):
        scene_area, = TW.get(world.TRIGGERS, trigger)['scene_range_in']
        spawn = TW.get(world.EFFECTS, effect)
        npc, xyz = spawn['npc_local_create'], spawn['npc_coordinate']
        seen = data.OBS(scene_area[0], xyz, data.NOW, data.ENTITY, {data.WIRE: (npc, xyz)}, data.WIRE)
        plan = data.request(data.player(), 'rpc_bigjianghu_enter_region_in_space', scene_area, seen)
        self.assertEqual(plan.data[JOURNAL]['local_npcs'][npc]['function'], effect)
        return plan.data, seen

    def test_full_static_npc_join_and_restricted_grammar(self):
        count = 0
        default = TW.get(world.BASIC, 1)['button_cd']
        for no, row in TW.rows['npcs'].items():
            if 14 not in (row.get(f'button_{i}_function') for i in range(1, 6)):
                continue
            for number, (slot, delay) in world.dialog_buttons(TW, no).items():
                key, = row[f'button_{slot}_params']
                self.assertEqual(TW.get('goto_btn_config', key)['exec_func'],
                                 f'G.service.world_common.trigger_btn_event({number})')
                self.assertEqual(delay, default)
                self.assertIn(number, TW.rows[world.PROCESSES])
                count += 1
        self.assertEqual(count, 23)
        cmd = TW.get('goto_btn_config', 4117)['exec_func']
        for invalid in (cmd + '()', cmd + '\n', cmd + ';' + cmd, cmd.replace('471', 'True')):
            self.assertIsNone(world._BUTTON_CALL.fullmatch(invalid))

    def test_confirmed_cost_atomic_hidden_choice_and_no_spoof(self):
        state, seen = self.spawn(550, 200)
        npc = seen.target(seen.dialog_id)
        self.assertEqual(world.dialog_buttons(TW, npc), {471: (1, 10), 472: (2, 10)})
        before = deepcopy(state)
        with self.assertRaisesRegex(service.Rejected, 'world_button_gold'):
            data.request(state, CLICK, (471, 10), seen)
        self.assertEqual(state, before)
        token, amount = TW.get(world.EFFECTS, 551)['token_deduct']
        self.assertEqual((token, amount), (3, 10000))
        state['base']['gold'] = 2 * amount
        for args in ((171, 10), (470, 10), (551, 10), (471, 0), (471, True), (True, 10), (471, float('nan'))):
            with self.assertRaises(service.Rejected):
                data.request(state, CLICK, args, seen)
        for stale in (replace(seen, dialog_id=None), replace(seen, scene=5),
                      replace(seen, xyz=data.point(7, 303565)),
                      replace(seen, now=state[JOURNAL]['local_npcs'][npc]['expires'])):
            with self.assertRaises(service.Rejected):
                data.request(state, CLICK, (471, 10), stale)
        for process, effect in ((471, 551), (472, 552)):
            plan = data.request(state, CLICK, (process, 10), seen)
            row = TW.get(world.EFFECTS, effect)
            self.assertEqual(plan.data['base']['gold'], 2 * amount - row.get('token_deduct', (0, 0))[1])
            self.assertEqual(plan.data[WORLD]['attr'], {row['player_attribute'][0]: 1.0})
            self.assertEqual(plan.data[JOURNAL]['local_npcs'][npc]['button_effect'], effect)
            self.assertEqual([m[1]['event'] for m in plan.messages], ['npc_popo', 'npc_dialog'])
            self.assertEqual(plan.messages[-1][1]['data']['npc_dialog'], list(row['npc_dialog']))
            for other in (471, 472):
                with self.assertRaisesRegex(service.Rejected, 'hidden_world_button'):
                    data.request(plan.data, CLICK, (other, 10), replace(seen, now=seen.now + 11))
        self.assertEqual(state['base']['gold'], 2 * amount)

    def test_other_npc_and_watchmen_are_independent(self):
        state, seen = self.spawn(1675, 757)
        for process in (1703, 1704):
            plan = data.request(state, CLICK, (process, 10), seen)
            effect, = TW.get(world.PROCESSES, process)['function']
            aid = TW.get(world.EFFECTS, effect)['achievement']
            self.assertEqual(plan.data['achievement']['finish_achievements'], [aid])
            self.assertEqual(plan.data['achievement']['achievements'][str(aid)]['reward'], 0)
        for serial in range(282, 286):
            npc = TW.get('spaces.s7.npc', serial)['npc_no']
            number, = world.dialog_buttons(TW, npc)
            actor = data.witness(7, npc)
            plan = data.request(data.player(), CLICK, (number, 10), actor)
            self.assertEqual(plan.buffs, [112285])
            with self.assertRaises(service.Rejected):
                data.request(plan.data, CLICK, (number, 10), actor)

    def test_expired_process_cannot_be_invoked_from_a_valid_slot(self):
        spawn = TW.get(world.EFFECTS, 880)
        point = spawn['npc_coordinate']
        npc = spawn['npc_local_create']
        seen = data.OBS(5, point, data.NOW, data.ENTITY, {data.WIRE: (npc, point)}, data.WIRE)
        state = data.player()
        before = deepcopy(state)
        with self.assertRaises(service.Rejected) as rejected:
            data.request(state, CLICK, (954, 10), seen)
        self.assertEqual(rejected.exception.outcome, service.TriggerFailure.EXPIRED)
        self.assertEqual(state, before)


class Handoff(unittest.IsolatedAsyncioTestCase):
    async def test_movie_hint_cannot_authorize_stale_or_other_story(self):
        movie = TW.get('tasks', 42184)['animation_no']
        pending = story._SceneChange(1, movie)
        view = SimpleNamespace(epoch=1, persona_change=pending)
        session = SimpleNamespace(entity=SimpleNamespace(guid=1))
        player = SimpleNamespace(session=session, view=view)
        session.app = SimpleNamespace(world=SimpleNamespace(players={1: player}))
        for payload in (None, {}, {'cg_id': True}, {'cg_id': 42198}):
            story.movie_exit(session, payload)
        self.assertFalse(pending.exited.is_set())
        view.epoch += 1
        story.movie_exit(session, {'cg_id': movie[0]})
        self.assertFalse(pending.exited.is_set())
        view.epoch = pending.epoch
        story.movie_exit(session, {'cg_id': movie[0]})
        self.assertTrue(pending.exited.is_set())
