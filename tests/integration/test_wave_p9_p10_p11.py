"""TW 63.1.1.79, disposable SQLite stores and loopback RPCs. server-only draft.

Only setup resources, time and encounters are controlled. The actual catalog,
property validation, session dispatch, reward transactions and login loader run.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import chapter, day_play, equipment, growth, level_cap
from hjyy.services import p9_equip_deep, p9_guanshan as gs, p9_zongpai as zp
from hjyy.services import p8_renwuzhi as cards, p10_fuben_shop as shop
from hjyy.services import tasks, p9_branch_quest as yiwen
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import p10_shenbing as artifacts
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.live import CATALOG, LIVE_VERSION, FieldError, restore_p8, restore_p9p11
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.e2e.support import OfflineTest
from tests.integration import test_dungeon_coop as coop
from tests.unit import test_p10b_dungeons_129 as raid


def upgrade(data):
    restore_p8(data)
    restore_p9p11(data)


class Checkpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_legacy_restore_is_idempotent_and_keeps_the_p8_bag(self):
        cid = new_id()
        old = dict(base=dict(level=69, school=1, exp=self.tw.level_start(69), gold=931),
                   attr=dict(HP=100, HP_MAX=100), book_stuffs_got={830400: 1},
                   dragon_diamond_stuffs_data={'is_send_email_new_prop': 1},
                   activity_info={'small_gift': {10086: {'free_gift_ts': 123}}})
        equipment.initialize(old, self.tw)
        growth.initialize(old, self.tw)
        before = growth.formula_inputs(old, self.tw)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'legacy.sqlite'
            with Checkpoints(path) as db:
                props = db.load(cid, 1, CATALOG, LIVE_VERSION, old)
                db.execute(cid, props, 'p8', lambda _: b'p8')
            with Checkpoints(path) as db:
                props = db.load(cid, 2, CATALOG, LIVE_VERSION, {}, post_restore=upgrade)
                owner = props.snapshot(View.OWNER)
                self.assertEqual(owner['base']['gold'], 931)
                self.assertEqual(owner[artifacts.DIAMONDS]['is_send_email_new_prop'], 1)
                self.assertEqual(owner[artifacts.DIAMONDS]['capacity'], 50)
                self.assertEqual(owner['activity_info']['small_gift'], old['activity_info']['small_gift'])
                self.assertEqual(owner['book_stuffs_got'], old['book_stuffs_got'])
                self.assertNotIn('zongpai', props.snapshot(View.OBSERVER))
                db.execute(cid, props, 'upgrade', lambda _: b'upgraded')
                stored = props.snapshot(View.STORE)
            with Checkpoints(path) as db:
                props = db.load(cid, 3, CATALOG, LIVE_VERSION, {}, post_restore=upgrade)
                self.assertEqual(props.snapshot(View.STORE), stored)
            upgrade(old)
            growth.recalculate(old, self.tw)
            self.assertEqual(growth.formula_inputs(old, self.tw), before)
            twice = deepcopy(old)
            upgrade(twice)
            self.assertEqual(twice, old)


class Live(OfflineTest):
    open_peers = coop.DungeonCoop.open_peers
    new_peer = coop.DungeonCoop.new_peer
    make_team = coop.DungeonCoop.make_team
    asyncTearDown = coop.DungeonCoop.asyncTearDown

    async def asyncSetUp(self):
        self.config = replace(self.config, framework=True, catalog_items=True, spaceno=74, travel_checks=True,
                              share_avatars=True, tick_seconds=0.02, level_cap=129,
                              users=tuple(f'test_user_{i:03d}' for i in range(1, 11)))
        await self.start()
        self.world = self.server.world
        self.tw = self.world.tw
        self.mgr = self.world.dungeons
        self.routes = self.server.avatar_members.current
        self.enterContext(patch.dict(coop.IDX_MAP, {}))

    async def rpc(self, peer, name, *args, back):
        self.assertEqual(self.routes.by_index[calculate_rpc_index(name)], name)
        self.routes.by_name[name].match_keywords(len(args), {})
        coop.IDX_MAP[calculate_rpc_index(back)] = back
        await peer.call(name, *args)
        return await self.read_event(peer, back)

    async def read_event(self, peer, back, timeout=3):
        try:
            return await peer.wait_rpc(back, timeout=timeout)
        except AssertionError as exc:
            last = [(n, args[:2] if n == 'rpc_enter_space_back' else None)
                    for n, args in peer.inbox if not n.startswith('idx_')][-6:]
            self.fail(f'{exc}, reader done={peer._task.done()}, last={last}, gaps={self.server.gaps.counts}')

    async def edit(self, player, fn):
        def apply(data):
            fn(data)
            return b'setup'
        return await self.world.change(player.actor.guid, uuid4().hex, apply)

    def base(self, player):
        return player.actor.properties.snapshot_root('base', View.OWNER)

    async def reconnect(self, peer, player, index=0):
        uid = player.session.entity.wire_id
        pid = player.session.char.id
        await peer.close()
        self.open_peers.remove(peer)
        # Session releases its reservation only after logout writes complete.
        # The world stops advertising the old actor earlier than that.
        await peer.wait_for(lambda: pid not in self.server.space.occupants, desc='old role released')
        raw = await self.client().__aenter__()
        try:
            avatars = await raw.login(self.config.users[index])
            await raw.enter(avatars[0]['id'])
        except BaseException:
            await raw.__aexit__(None, None, None)
            raise
        new = coop.Peer(raw, raw.properties)
        self.open_peers.append(new)
        current = self.world.players[raw.entity.guid]
        self.assertEqual(current.session.entity.wire_id, uid)
        return new, current

    async def level(self, player, level):
        def gain(data):
            base = data['base']
            level_cap.grant_exp_capped(self.tw, base, self.tw.level_start(level) - base['exp'], 129)
        await self.edit(player, gain)

    async def test_real_experience_unlocks_claim_once_then_seal_preserves_remainder(self):
        peer, role = await self.new_peer(0, level=9)
        for level, aid, gold in ((10, 1010101, 5000), (90, 1010109, 20000)):
            await self.level(role, level)
            self.assertEqual(self.base(role)['level'], level)
            start = self.base(role).get('gold', 0)
            for success in (True, False):
                event, = await self.rpc(peer, 'achievement_get_reward', aid, back='achievement_do_event')
                self.assertEqual(event['errcode'] == 0, success)
                self.assertEqual(self.base(role)['gold'], start + gold)
        await self.level(role, 128)
        await self.level(role, 129)
        await self.edit(role, lambda d: level_cap.grant_exp_capped(self.tw, d['base'], 17, 129))
        sealed = self.base(role)['exp']
        self.assertEqual(sealed, self.tw.level_start(129) + 17)
        with self.assertRaisesRegex(FieldError, 'level_cap'):
            await self.edit(role, lambda d: d['base'].update(level=130, exp=self.tw.level_start(130)))
        peer, role = await self.reconnect(peer, role)
        self.assertEqual((self.base(role)['level'], self.base(role)['exp']), (129, sealed))
        self.assertEqual(role.actor.body.level, 129)
        for aid in ('1010101', '1010109'):
            self.assertTrue(role.actor.properties.snapshot_root(
                'achievement', View.OWNER)['achievements'][aid]['reward'])

    async def test_recruitment_is_dispatched_and_filtered_on_the_live_registry(self):
        teacher, master = await self.new_peer(0, level=62)
        student, _ = await self.new_peer(1, level=10)
        await self.new_peer(2, level=73)
        info, = await self.rpc(teacher, 'master_post_recruitment', '收徒', back='mentor_do_event')
        self.assertEqual(info['errcode'], 0)
        info, = await self.rpc(student, 'mentor_pull_recruitment', {'school': 0}, back='mentor_do_event')
        self.assertEqual(info['errcode'], 0)
        row, = info['data'].values()
        key, = info['data']
        self.assertEqual(key.encode() if isinstance(key, str) else key, row['id'])
        self.assertEqual(row['id'], master.session.entity.wire_id)
        self.assertEqual(row['msg'], '收徒'.encode())
        info, = await self.rpc(student, 'mentor_pull_recruitment', {'nickname': '不存在'}, back='mentor_do_event')
        self.assertEqual(info['data'], {})

    async def test_purification_inlay_inheritance_and_shenbing_survive_a_real_login(self):
        peer, role = await self.new_peer(0, level=99, school=1)
        keys = []
        def setup(data):
            data['base'].update(gold=100_000_000, silver=10_000_000)
            for no in (101107, 103107, 101144):
                key = equipment.grant(data, self.tw, no)
                keys.append(key)
            for no, count in ((322002, 1), (310002, 100), (3165003, 1), (3167001, 1),
                              (3168001, 3), (3168002, 1), *self.tw.get('equips', 101144)['cs_cost']):
                self.world.normal_items.grant(data, no, count)
            keys.append(next(k for k, s in item_entries(data[NORMAL_BAG]) if s['No'] == 3165003))
        await self.edit(role, setup)
        weapon, armor, old, gem = keys
        async def purify():
            return await self.rpc(peer, 'rpc_purify_equip', weapon.encode(), back='rpc_purify_equip_back')
        self.assertNotEqual((await purify())[1], 0)
        await self.level(role, 100)
        for key in (weapon, armor):
            self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', key.encode(),
                                            back='rpc_stuff_operation_back'), [3, 0, {}])
        self.assertEqual((await purify())[1], 0)
        self.assertNotEqual((await purify())[1], 0)
        for name, args in (('unlock_slot', (armor.encode(),)), ('take_on', (armor.encode(), gem.encode()))):
            method = 'rpc_equip_mingzhui_' + name
            self.assertEqual(await self.rpc(peer, method, *args, back=method + '_back'), [112026])
        response = await self.rpc(peer, 'rpc_cs_equip', old.encode(), back='rpc_cs_equip_back')
        self.assertEqual(response[1], 0)
        await self.level(role, 108)
        async def build():
            event, = await self.rpc(peer, 'rpc_shenbing_build', 3167001, 1, 0, back='shenbing_do_event')
            return event
        self.assertEqual((await build())['errcode'], 150184)
        await self.level(role, 109)
        artifact = await build()
        self.assertEqual(artifact['errcode'], 0)
        stone, = await self.rpc(peer, 'rpc_dragon_diamond_build', 3168002, 3168001, back='shenbing_do_event')
        self.assertEqual(stone['errcode'], 0)
        _, role = await self.reconnect(peer, role)
        state = role.actor.properties.snapshot(View.STORE)
        self.assertEqual(state[WORN][weapon]['purify_level'], 1)
        self.assertEqual(state[WORN][armor]['mingzhui_slot'], 3165003)
        self.assertEqual(state[BAG][old]['No'], 1011106)
        self.assertIn(artifact['data']['ID'].decode(), state[artifacts.BAG])
        self.assertIn(stone['data']['ID'].decode(), state[artifacts.DIAMONDS])
        self.assertTrue(p9_equip_deep.bonuses(state, self.tw))

    def snapshot(self, player):
        return player.actor.properties.snapshot(View.STORE)

    async def test_guanshan_confirm_convert_equipment_and_restore(self):
        from tests.unit.test_p9c_guanshan import finish, transfer_args
        peer, role = await self.new_peer(0, level=129)
        cfg = self.tw.get('second_school_base_config', 10)
        self.assertEqual(await self.rpc(peer, gs.SOLO, 10, back=f'rpc_{gs.SOLO}_back'), [0])

        def stage_first_dialogues(data):
            for no in (87423, 87424):
                finish(data, self.tw, no)

        await self.edit(role, stage_first_dialogues)
        tid, = (k for k, t in chapter.instances(self.snapshot(role)[chapter.TASKS]) if t['No'] == 87425)
        back = 'finish_task_back'
        self.assertEqual((await self.rpc(peer, 'finish_task', tid, back=back))[:2], [False, 35])
        event = await self.rpc(peer, tasks.ACCESS, tid, back='task_event_from_server')
        self.assertEqual(event[0], tid.encode())
        self.assertIn(tasks.ACCESS.encode(), event[-1])
        peer, role = await self.reconnect(peer, role)
        self.assertTrue(self.snapshot(role)[chapter.TASKS][tid][tasks.ACCESS])
        await peer.call(tasks.ACCESS, tid)
        self.assertTrue((await self.rpc(peer, 'finish_task', tid, back=back))[0])
        self.assertEqual(self.snapshot(role)[gs.ROOT][gs.FINISHED].count(87425), 1)
        opened, = await self.rpc(peer, gs.UNLOCK, 10, 1, back='rpc_second_school_enhance_back')
        self.assertEqual(opened['errcode'], 0)

        def stage_rest_and_gifts(data):
            data['base']['gold'] = 5_000_000
            for no in (87426, 87427):
                finish(data, self.tw, no)
            self.world.normal_items.grant(data, cfg['jungong_item'], 77)

        await self.edit(role, stage_rest_and_gifts)
        donate, = await self.rpc(peer, gs.DONATE, 10, cfg['jungong_item'], 77,
                                 back='rpc_second_school_jungong_donate')
        self.assertEqual(donate['errcode'], 0)
        for _ in range(5):
            enhanced, = await self.rpc(peer, gs.ENHANCE, 10, back='rpc_second_school_enhance_back')
            self.assertEqual(enhanced['errcode'], 0)
        self.assertEqual(await self.rpc(peer, gs.JOIN, 10, back=f'rpc_{gs.JOIN}_back'), [0])
        keys = []

        def stage_join_dialogues_and_gear(data):
            for no in (87008, 87009, 87010, 87011, 87012, 87045, 87046):
                finish(data, self.tw, no)
            self.world.normal_items.grant(data, cfg['long_need_item'], 1)
            key = equipment.grant(data, self.tw, 101127)
            equipment.move(data, self.tw, key, remove=False)
            keys.append(key)

        await self.edit(role, stage_join_dialogues_and_gear)
        key, = keys
        prior = self.snapshot(role)
        args = transfer_args(10, prior['base']['body_type'])
        response = 'rpc_change_body_type_by_stuff_back'
        # The live tick clears in_battle when no monster has this role on
        # its hate list. Hold the test's combat state through the TCP round trip.
        with patch.object(role.combat, 'tick', return_value=None):
            async with role.lock:
                previous = role.combat.in_battle
                role.combat.in_battle = True
            try:
                self.assertEqual((await self.rpc(peer, gs.CHANGE, *args, back=response))[0], gs.IN_BATTLE)
                self.assertEqual(self.snapshot(role)[WORN], prior[WORN])
                self.assertEqual(self.snapshot(role)[NORMAL_BAG], prior[NORMAL_BAG])
            finally:
                role.combat.in_battle = previous
        self.assertEqual((await self.rpc(peer, gs.CHANGE, *args, back=response))[0], 0)
        kind = self.tw.get('school_attrs_summary', 1)['atk_type']
        mapped = self.tw.get('equip_to_guanshan', f'10_{kind}_1_27')['cast_equip_no']
        self.assertEqual(self.snapshot(role)[WORN][key]['No'], mapped)
        self.assertEqual(await self.rpc(peer, gs.SWAP, key, back='rpc_swap_guanshan_equip_back'), [112026])
        state = self.snapshot(role)
        self.assertEqual(state[WORN][key]['No'], self.tw.get('equips', mapped)['sub_trans'])
        self.assertEqual(state['base']['old_school'], 1)
        self.assertNotIn(-1, state['skills']['slot'])
        _, role = await self.reconnect(peer, role)
        self.assertEqual((role.session.char.school, role.actor.body.school, self.base(role)['school']), (10, 10, 10))
        for root in (gs.ROOT, WORN, 'skills'):
            self.assertEqual(self.snapshot(role)[root], state[root])
        equipment.validate(self.snapshot(role), self.tw)

    async def test_zongpai_low_branch_and_three_card_gates(self):
        from hjyy.entities.avatar_members import imp_p9_zongpai as routes
        from hjyy.sync.p8_xingzhen import CARDS_ROOT
        from tests.unit.test_p8b_xingzhen import CARD_A, CARD_B, make_card
        from tests.unit.test_p9b_zongpai_cap129 import advance, paths
        peer, role = await self.new_peer(0, level=68)

        def train(data):
            skills = data['skills']
            for slot in zp.WUXUE_SLOTS:
                skills[skills['slot'][slot]]['_level'] = 69
            self.world.normal_items.grant(data, 395003, 2)

        back = 'rpc_zongpai_client_back'
        self.assertEqual((await self.rpc(peer, routes.JOIN, back=back))[0]['e_c'], zp.LEVEL)
        await self.level(role, 69)
        await self.edit(role, train)
        await peer.call(routes.JOIN)
        await peer.wait_for(lambda: 28061 in tasks._active(
            role.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)), desc='zongpai entry')
        route = next(p for p in paths(1, zp.ZONG) if p[-1][0] == 28073)
        await self.edit(role, lambda d: self.assertTrue(advance(d, route)))
        for result in (0, zp.DECIPHERED):
            self.assertEqual(await self.rpc(peer, routes.DECIPHER, [115], back=routes.DECIPHER), [result, []])
        self.assertEqual((await self.rpc(peer, routes.UPGRADE, 115, -1, back=back))[0]['e_c'], 107220)
        peer, role = await self.reconnect(peer, role)
        self.assertEqual(self.snapshot(role)['zongpai']['ID'], 101)

        def deck(data):
            data[CARDS_ROOT].update({
                CARD_A: make_card(CARD_A, 10011, namesake=1),
                CARD_B: make_card(CARD_B, 10011, power=10000, enhance_level=1)})
            self.world.normal_items.grant(data, 3154101, 1)
            self.world.normal_items.grant(data, 3154201, 2)

        for level in (88, 89, 129):
            await self.level(role, level)
            for rule, action, args in ((138, 'rankup', (CARD_A,)), (139, 'enhance', (CARD_A, {3154101: 1})),
                                       (140, 'inherit', (CARD_A, CARD_B))):
                with self.subTest(level=level, action=action):
                    await self.edit(role, deck)
                    before = self.snapshot(role)
                    name = 'rpc_renwuzhi_card_' + action
                    code, = await self.rpc(peer, name, *args, back=name + '_back')
                    self.assertEqual(code, cards.ERR_CARD_LEVEL[rule] if level == 88 else 0)
                    after = self.snapshot(role)
                    self.assertEqual(before[CARDS_ROOT] == after[CARDS_ROOT], level == 88)
                    if level == 88:
                        self.assertEqual(before[NORMAL_BAG], after[NORMAL_BAG])
        event, = await self.rpc(peer, routes.SHENRU, 115, back='zongpai_shenru_rpc_back')
        self.assertEqual(event['e_c'], 127552)

    async def arrive(self, peer, role, scene, xyz=None):
        prior = len(peer.teleports)
        async with role.lock:
            moved = await chapter._teleport_locked(self.world, role, scene, xyz)
        if moved:
            await peer.wait_for(lambda: len(peer.teleports) > prior, desc='story map')
            await peer.confirm_arrival()
            await peer.wait_for(lambda: not role.pending, desc='arrival')
        self.assertEqual(role.actor.body.spaceno, scene)

    async def objective(self, peer, tid, name, key, *args):
        event = 'task_event_from_server'
        coop.IDX_MAP[calculate_rpc_index(event)] = event
        await peer.call(name, tid, *args)
        return await peer.wait_rpc(event, lambda a: a[0] == tid.encode() and key.encode() in a[-1])

    async def finish(self, peer, tid):
        reply = await self.rpc(peer, 'finish_task', tid, back='finish_task_back')
        self.assertEqual(reply[:2], [True, 0], reply)

    def active(self, role, number):
        return tasks._active(role.actor.properties.snapshot_root(chapter.TASKS, View.STORE))[number]

    def stage_fenxi(self, state, target):
        """Prepare a validated checkpoint from earlier roles, without awarding loot."""
        from hjyy.services import fenxi
        from tests.unit.test_p9d_story_129 import LateStory
        root = fenxi.ensure(state, self.tw)
        for _ in tasks.role_segments(self.tw)[1]:
            for npc, line in root['story_bag'].items():
                if line['state'] == fenxi.STATE_CAN_UNLOCK:
                    self.assertEqual(tasks.role_request(state, self.tw, npc, unlock=True)['errcode'], 0)
            tasks.refresh_roles(state, self.tw)
            npc = next((k for k, line in root['story_bag'].items() if line['cur_task']), None)
            self.assertIsNotNone(npc, target)
            if root['selected_npc'] != npc:
                self.assertEqual(tasks.role_request(state, self.tw, npc)['errcode'], 0)
            tid = tasks.resume_role(state, self.tw)
            no = state[tasks.TASKS][tid]['No']
            if no == target:
                chapter.validate_offer(state, self.tw)
                return
            choices = sorted(tasks._choices(self.tw, self.tw.get('tasks', no)))
            LateStory.retire(self, state, no, choices[:1])
        self.fail('unreachable story checkpoint')

    async def test_fenxi_exclusive_debate_endings_and_independent_line(self):
        from hjyy.services import fenxi
        for index, target in enumerate((92124, 92125)):
            peer, role = await self.new_peer(index, level=89)
            await self.arrive(peer, role, 47)
            await self.edit(role, lambda d: self.stage_fenxi(d, 90054))
            self.assertEqual(self.snapshot(role)[fenxi.ROOT]['selected_npc'], 6)
            tid = self.active(role, 90054)
            await self.arrive(peer, role, 47, self.tw.get('tasks', 90054)['target_position'])
            await self.objective(peer, tid, 'finish_task_position', chapter.rules.DESTINATION)
            await self.finish(peer, tid)
            await self.edit(role, lambda d: self.stage_fenxi(d, 92123))
            tid = self.active(role, 92123)
            await peer.call('finish_task_debate', tid, [target], {30001: 2 - index}, [])
            self.assertFalse((await self.rpc(peer, 'finish_task', tid, back='finish_task_back'))[0])
            await self.objective(peer, tid, 'finish_task_debate', chapter.rules.DEBATE,
                                 [target], {30001: index + 1}, [])
            peer, role = await self.reconnect(peer, role, index)
            await self.arrive(peer, role, 47)
            self.assertEqual(self.snapshot(role)[tasks.TASKS][tasks.CHOICES][30001], index + 1)
            await self.finish(peer, tid)
            active = tasks._active(self.snapshot(role)[tasks.TASKS])
            self.assertEqual(active.keys() & {92124, 92125}, {target})
            await self.objective(peer, active[target], 'finish_npc_dialog', chapter.rules.DIALOG)
            await self.finish(peer, active[target])
            self.assertTrue(self.active(role, 92126))
            if index:
                continue
            await self.edit(role, lambda d: self.stage_fenxi(d, 90122))
            tid = self.active(role, 90122)
            await self.objective(peer, tid, 'finish_task_animation', chapter.rules.CUTSCENE)
            await self.finish(peer, tid)
            _, role = await self.reconnect(peer, role)
            self.assertTrue({90054, 90122, 92124} <= self.snapshot(role)[tasks.DONE].keys())
            self.assertNotIn(92125, self.snapshot(role)[tasks.DONE])

    def stage_late_main(self, state):
        """Construct the entire 15250–23420 ancestry for the Yiwen entrance."""
        from collections import deque
        from hjyy.services import story_engine
        rows = self.tw.rows['tasks']
        graph = story_engine._main_graph(self.tw)['children']
        school = state['base']['school']
        queue, seen = deque([(15250,)]), set()
        while queue:
            path = queue.popleft()
            n = path[-1]
            if n == 23055:
                break
            if n in seen:
                continue
            seen.add(n)
            for child in sorted(graph.get(n, rows[n].get('post_task', ()))):
                if school in rows[child].get('school_no', (school,)):
                    queue.append((*path, child))
        self.assertEqual(path[-1], 23055)
        done = set(path)
        n = 23056
        while n:
            self.assertNotIn(n, done)
            done.add(n)
            chosen = sorted(tasks._choices(self.tw, rows[n]))[:1]
            n = next(iter(tasks.successors(self.tw, rows[n], done, school, 129, chosen)), None)
        self.assertIn(23420, done)
        state[tasks.TASKS].clear()
        state[tasks.DONE].update(dict.fromkeys(done, True))
        chapter.validate_offer(state, self.tw)

    async def test_yiwen_late_main_required_then_final_reward_reconnect(self):
        from tests.unit.test_p9d_story_129 import LateStory
        peer, role = await self.new_peer(0, level=128)
        fetch, claim = 'task_fetch_yiwen', 'task_get_yiwen_finish_reward'
        async def call(name, no=1):
            return (await self.rpc(peer, name, no, back=name + '_back'))[0]
        self.assertEqual(await call(fetch), yiwen.FETCH_FAILED)
        await self.level(role, 129)
        self.assertEqual(await call(fetch), yiwen.FETCH_FAILED)
        await self.edit(role, self.stage_late_main)
        self.assertEqual(await call(fetch, 2), yiwen.FETCH_FAILED)
        self.assertEqual(await call(fetch), 0)
        self.assertEqual(await call(claim), yiwen.REWARD_FAILED)
        tid = self.active(role, 14281)
        await self.objective(peer, tid, 'finish_task_open_letter', chapter.rules.LETTER)
        await self.finish(peer, tid)
        self.assertTrue(self.active(role, 14282))

        def stage_final_trip(data):
            for _ in yiwen.chapters(self.tw):
                number, = tasks._active(data[tasks.TASKS]).keys() & yiwen.chapters(self.tw).keys()
                if number == 14459:
                    return
                LateStory.retire(self, data, number)
            self.fail('Yiwen frontier')

        await self.edit(role, stage_final_trip)
        tid = self.active(role, 14459)
        row = self.tw.get('tasks', 14459)
        await self.arrive(peer, role, row['target_space'], row['target_position'])
        await self.objective(peer, tid, 'finish_task_position', chapter.rules.DESTINATION)
        await self.objective(peer, tid, 'finish_task_animation', chapter.rules.CUTSCENE)
        gold = self.base(role).get('gold', 0)
        await self.finish(peer, tid)
        self.assertEqual(self.base(role).get('gold', 0), gold)
        self.assertEqual(await call(claim), 0)
        peer, role = await self.reconnect(peer, role)
        self.assertEqual(await call(claim), yiwen.ALREADY_PAID)
        self.assertEqual(self.base(role)['gold'], gold + 50_000)
        self.assertEqual(sum(i['wrap_count'] for _, i in item_entries(
            self.snapshot(role)[NORMAL_BAG]) if i['No'] == 339843), 1)

    stop_loop = coop.DungeonCoop._stop_dungeon_loop
    item_count = coop.DungeonCoop._count_item
    kill = staticmethod(raid.RaidSockets.kill)
    reach_boss = raid.RaidSockets.reach_boss

    async def run_raid(self, scene):
        leader = await raid.RaidSockets.group(self, 10, 10)
        if scene == 2084:
            notify = 'rpc_instance_team_reward_mode_notify'
            self.assertEqual((await self.rpc(leader, 'rpc_instance_set_team_reward_mode',
                                             1, scene, [], back=notify))[1], 0)
        inst = await raid.RaidSockets.enter(self, scene)
        self.assertEqual(inst.slots, tuple(self.ids))
        self.assertFalse(inst.settled_bosses)
        await self.mgr._finish_dungeon(inst)
        self.assertFalse(inst.rewarded_once)
        if scene == 2084:
            boss = await self.reach_boss(inst, inst.boss_numbers[0])
            self.kill(boss)
            await asyncio.gather(*(self.mgr._settle_boss_death(inst, boss) for _ in self.ids))
            await self.mgr._advance_flow(inst, self.clock, time.time())
            roll = next(iter(inst.active_rolls.values()))
            await raid.RaidSockets.rejoin(self, inst, 8)
            await asyncio.gather(*(p.call('rpc_roll_vote_result', roll.vote_id, 'g' if i == 8 else 'b')
                                   for i, p in enumerate(self.peers)))
            replies = await asyncio.gather(*(p.wait_rpc('rpc_notify_vote_result',
                lambda a: a[0][1] == roll.vote_id, timeout=10) for p in self.peers))
            self.assertEqual({r[0][0] for r in replies}, {self.ids[8]})
            self.assertTrue(roll.settled)
        rewards = self.tw.get('fuben_rewards', scene)
        reward = self.tw.get('rewards', rewards['one_time_bonus'])
        item, minimum, maximum = reward['fixed_stuff'][0]
        self.assertEqual((minimum, maximum), (1, 1))
        await raid.RaidSockets.clear_remaining(self, inst, item)
        self.assertEqual(inst.settled_bosses, set(rewards['boss_no']))
        self.assertFalse(inst.flow.gaps)
        for role in self.players:
            self.assertEqual(self.snapshot(role)['day_play']['play_liveness'][37], 20)
            for idx, rid in enumerate(rewards['ziqiang_reward']):
                for token, amount, _ in self.tw.get('rewards', rid)['gamescore']:
                    self.assertGreaterEqual(self.base(role)[shop.WALLETS[token]], amount)

    async def test_xueling_raid_with_rejoining_roll_winner(self):
        await self.run_raid(2084)

    async def test_fenglei_raid_clear(self):
        await self.run_raid(2126)

    async def test_jueqing_raid_clear(self):
        await self.run_raid(2127)

    async def test_dungeon_shop_nine_160_products_rejected_even_with_currency(self):
        peer, role = await self.new_peer(0, level=129)
        await self.edit(role, lambda d: d['base'].update(fuben_low=100000, fuben_high=100000,
                                                        fuben_share=100000))
        blocked = [i for i, row in self.tw.rows['fuben_shops_items'].items() if row.get('level_limit') == 160]
        self.assertEqual(len(blocked), 9)
        async def buy(item):
            return await self.rpc(peer, 'rpc_shop_buy', 16, item, 1, back='rpc_shop_buy')
        before = self.snapshot(role)
        for index in blocked:
            self.assertEqual(await buy(index), [shop.LACK_LEVEL, 16, []])
        self.assertEqual(self.snapshot(role)[NORMAL_BAG], before[NORMAL_BAG])
        for k in shop.WALLETS.values():
            self.assertEqual(self.base(role)[k], before['base'][k])
        self.assertEqual(await buy(41), [0, 16, [[41, 1]]])
        _, role = await self.reconnect(peer, role)
        self.assertEqual(self.snapshot(role)[shop.ROOT][41]['count'], 1)
        self.assertEqual(self.base(role)['fuben_low'], 99900)
        self.assertEqual(self.item_count(role, 503064), 1)

    async def test_item_bank_and_temp_overflow_survive_reconnect_without_silver_bank_changes(self):
        from hjyy.services import p10_inventory as inventory, trade
        from hjyy.sync.p10_inventory import BANK, TEMP
        peer, role = await self.new_peer(0, level=129)
        before = self.snapshot(role).get('silver_bank_data')
        def fill(data):
            data['base']['gold'] = 3_000_000
            normal = self.world.normal_items
            normal.grant(data, 201003, normal.slots - len(list(item_entries(data[NORMAL_BAG]))))
        await self.edit(role, fill)
        ids = [k for k, item in item_entries(self.snapshot(role)[NORMAL_BAG]) if item['No'] == 201003]

        async def overflow(no):
            op = uuid4().hex
            plan = inventory.Overflow(self.world, role.session.char.id, op, int(time.time()))
            def apply(data):
                plan.apply(data, {'stuffs': [(no, 1)]})
                return b'drop'
            async with role.lock:
                receipt = await self.world.change_locked(role, op, apply, extra_commit=plan.commit)
                await trade.deliver(role.session, role, [receipt], plan.messages())
        for no in (10360064, 10360064, 360064, 360064):
            await overflow(no)
        temp = role.actor.properties.snapshot_root(TEMP, View.OWNER)
        keys = sorted((k for k, v in temp.items() if isinstance(v, dict) and v.get('No')),
                      key=lambda k: -temp[k].get('bind', 0))
        self.assertEqual(len(keys), 4)
        async def bag(name, *args):
            return (await self.rpc(peer, name, *args, back=(
                'rpc_bank' if name.startswith('bank_') else 'rpc_temp_bag')))[1]
        self.assertEqual(await bag('temp_bag_fetch', keys[0]), inventory.FULL)
        self.assertEqual(await bag('bank_expand_capacity', 0, 10), 0)
        self.assertEqual(await bag('bank_unlock', 1), 0)
        self.assertEqual(await bag('bank_store', 0, ids[0]), 0)
        self.assertEqual(await bag('bank_store_all', 0, ids[1:4]), 0)
        self.assertEqual(await bag('bank_clear_up', 0), 0)
        self.assertEqual(await bag('temp_bag_fetch', keys[0]), 0)
        self.assertEqual(await bag('temp_bag_discard', keys[1]), 0)
        peer, role = await self.reconnect(peer, role)
        state = self.snapshot(role)
        self.assertEqual(state[NORMAL_BAG][keys[0]]['bind'], 1)
        self.assertEqual(state[BANK][0]['capacity'], 35)
        self.assertEqual(await bag('temp_bag_clear_bag'), 0)
        self.assertEqual(await bag('bank_fetch', 0, ids[0]), 0)
        self.assertEqual(await bag('bank_fetch', 0, ids[0]), inventory.BANK_ITEM)
        state = self.snapshot(role)
        self.assertTrue(ids[0] in state[NORMAL_BAG] and ids[0] not in state[BANK][0])
        self.assertFalse(set(keys) & state[TEMP].keys())
        self.assertEqual(state.get('silver_bank_data'), before)
        self.assertNotIn(BANK, role.actor.properties.snapshot(View.OBSERVER))

    async def test_shopping_cart_and_multi_stacks_are_atomic(self):
        from hjyy.services import p10_inventory as inventory, stacks
        peer, role = await self.new_peer(0, level=129)
        def give(data):
            data['base'].update(diamond=1000, free_diamond=200)
            day_play.grant(data, self.tw, {516001: 3, 301186: 1, 507402: 2}, bound=True)
        await self.edit(role, give)
        async def cart():
            result, = await self.rpc(peer, 'rpc_shopping_cart_settle_stuffs', {1: 5, 2: 1, 3: 1},
                                     back='rpc_shopping_cart_event')
            return result['err_code']
        self.assertEqual(await cart(), 0)
        self.assertEqual(await cart(), inventory.CART_USED)
        base = self.base(role)
        self.assertEqual((base['diamond'], base['free_diamond'], base['festival_coins'][1386]), (440, 0, 800))
        state = self.snapshot(role)
        keys = {row['No']: key for root in (NORMAL_BAG, 'homeworld_stuffs_data')
                for key, row in item_entries(state[root])}
        ids = [keys[n] for n in (516001, 301186, 507402)]
        async def use(operands):
            return await self.rpc(peer, 'rpc_use_multi_stuffs', operands, [2, 1, 2],
                                  back='rpc_stuff_operation_back')
        before = self.snapshot(role)
        self.assertEqual((await use([ids[0], ids[0], ids[2]]))[1], stacks.BAD_INPUT)
        self.assertEqual(before[NORMAL_BAG], self.snapshot(role)[NORMAL_BAG])
        self.assertEqual(await use(ids), [stacks.USE, 0, {'No': 516001}])
        peer, role = await self.reconnect(peer, role)
        self.assertEqual(await cart(), inventory.CART_USED)
        self.assertNotEqual((await use(ids))[1], 0)
        self.assertEqual(self.item_count(role, 516001), 1)
        self.assertEqual(self.item_count(role, 507560), 5)
        self.assertEqual(self.base(role)['diamond'], 440)
        self.assertEqual(self.base(role)['festival_coins'][1126], 44)

    async def private_clock(self):
        from hjyy.services import p11_dmj as dmj
        self.pve = self.world.p11_pve
        self.pve.auto = False
        if task := self.pve._loop_task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.pve._loop_task = None
        self.monday = dmj.week_start(self.tw, time.time()) + 7 * 86400
        self.now = self.monday + 86400 + 7 * 3600
        self.pve.clock = lambda: self.now
        if self.pve.public:
            self.pve.public.clock = self.pve.clock

    async def scalar(self, sql, *args):
        return await self.world.app.db.chat(lambda db: db.execute(sql, args).fetchone()[0])

    async def acknowledge_transfer(self, peers, roles):
        locations = await asyncio.gather(*(self.read_event(peer, 'on_teleport_in', timeout=8) for peer in peers))
        await asyncio.gather(*(peer.confirm_arrival() for peer in peers))
        await peers[0].wait_for(lambda: all(not p.pending for p in roles), desc='map acknowledgements')
        return locations

    async def pve_ballot(self, *, include_leader=False):
        offers = await asyncio.gather(*(self.read_event(p, 'rpc_start_fuben_vote') for p in self.peers))
        self.assertEqual(len({v[0] for v in offers}), 1)
        vote_id = offers[0][0]
        await asyncio.gather(*(p.call('rpc_fuben_vote_result', vote_id, 'a')
                               for p in self.peers[0 if include_leader else 1:]))
        locations = await self.acknowledge_transfer(self.peers, self.players)
        run = self.pve.instance_for_player(self.players[0])
        self.assertIsNotNone(run)
        for role in self.players:
            self.assertIs(self.pve.instance_for_player(role), run)
            self.assertFalse(role.actor.properties.snapshot_root('votes', View.OWNER))
        self.assertEqual({l[1] for l in locations}, {run.space_id})
        return run

    async def defeat(self, run):
        actor = next(a for a in run.monsters.values() if a.template in run.bosses and a.body.died is None)
        self.assertGreater(actor.body.attrs['HP'], 0)
        actor.body.attrs['HP'] = 0
        actor.body.died = self.now
        self.pve.notify_monster_dead(run, actor)
        self.pve.notify_monster_dead(run, actor)
        await self.pve.tick()

    async def test_jifeng_two_floors_skill_refund_and_weekly_mail_once(self):
        from hjyy.services import p11_dmj as dmj
        await self.private_clock()
        peer, role = await self.new_peer(0, level=108)
        denied = await self.rpc(peer, 'rpc_trial_single_enter_space', 1, back='rpc_enter_space_back')
        self.assertEqual(denied[1], dmj.ERR_LEVEL)
        await self.level(role, 109)
        info, = await self.rpc(peer, 'trial_single_decide_duanwei', back='rpc_trial_single_back')
        self.assertEqual(info['errcode'], 0)
        await self.edit(role, lambda state: dmj.reward(self.tw, state, [91384]))
        initial = self.base(role)['festival_coins'][1126]
        for action, args in (('level_up', (7,)), ('reset', ())):
            result, = await self.rpc(peer, 'rpc_dmj_skill_' + action, *args, back='single_dmj_do_event')
            self.assertEqual(result['errcode'], 0)
            if args:
                self.assertLess(self.base(role)['festival_coins'][1126], initial)
        self.assertEqual(self.base(role)['festival_coins'][1126], initial)
        for floor in (1, 2):
            await peer.call('rpc_trial_single_enter_space', floor)
            await self.acknowledge_transfer([peer], [role])
            run = self.pve.instance_for_player(role)
            self.assertEqual((run.level, run.previous), (floor, floor - 1))
            self.assertEqual(self.tw.get('scene_info', run.scene)['level_min'], 109)
            self.assertEqual(await self.rpc(peer, 'rpc_dmj_single_level',
                                            back='rpc_trial_single_cur_level_back'), [{'level': floor}])
            self.now += 7
            await self.defeat(run)
            self.assertEqual(run.phase, dmj.PASS)
        await peer.call('rpc_trial_single_giveup')
        await peer.wait_for(lambda: run.phase == dmj.GIVEUP, desc='confirm rewards')
        await peer.call('rpc_dmj_single_set_resume_reward_num', 2)
        await peer.call('rpc_dmj_single_set_resume_reward_num', True)
        await self.acknowledge_transfer([peer], [role])
        self.assertFalse(self.pve.runs)
        result, = await self.rpc(peer, 'trial_single_query_me_rank', back='rpc_trial_single_back')
        self.assertEqual(result['data']['rank'], 1)
        state = self.snapshot(role)
        self.assertEqual(state[dmj.SOLO]['reward_week_cnt'], 1)
        self.assertEqual(state[dmj.SOLO]['_earned_level'], 2)
        self.assertEqual(state['day_play']['play_times'][274], 1)
        self.now = self.monday + 7 * 86400
        await self.pve.tick()
        await self.pve.tick()
        _, role = await self.reconnect(peer, role)
        self.assertEqual(self.snapshot(role)[dmj.SOLO]['last_week_max_level'], 2)
        self.assertEqual(await self.scalar('SELECT count(*) FROM character_emails WHERE template_no=2713'), 1)

    async def test_rumeng_five_players_affixes_timed_clear_and_weekly_mail(self):
        from hjyy.services import p11_dmj as dmj
        await self.private_clock()
        leader = await raid.RaidSockets.group(self, 5, 5)
        await self.rpc(leader, 'rpc_start_choose_level_by_leader', back='team_start_choose_level_by_leader_notify')
        await leader.call('rpc_trial_select_level', 1)
        await leader.call('rpc_dmj_set_resume_reward_num', True)
        run = await self.pve_ballot(include_leader=True)
        self.assertIn(run.scene, self.tw.rows['trial_space'])
        for role in self.players:
            self.assertEqual(role.actor.properties.snapshot_root(dmj.TEAM, View.OWNER)['envs'], list(run.envs))
            self.assertNotIn('envs', self.snapshot(role)[dmj.TEAM])
        self.now += 18
        await self.defeat(run)
        self.assertEqual(len(run.recorded), 5)
        await leader.call('rpc_trial_giveup')
        await self.acknowledge_transfer(self.peers, self.players)
        for role in self.players:
            data = self.snapshot(role)
            self.assertEqual(data[dmj.TEAM]['trial_max_level_data'], [1, 18])
            self.assertEqual(data['day_play']['play_times'][129], 1)
        self.now = self.monday + 7 * 86400
        await self.pve.tick()
        await self.pve.tick()
        self.assertEqual(await self.scalar('SELECT count(*) FROM character_emails WHERE template_no=1345'), 5)

    async def found_guild(self, roles, *, funds, seq=1, level=1, force=1, score=0):
        from hjyy.services import guild
        from hjyy.storage import guild as store
        gid, leader = new_id(), roles[0].session.char.id
        now = int(time.time())
        def create(db):
            store.insert_guild(db, dict(gid=gid, hostnum=self.config.server_id, seq=seq,
                                        name=f'春雨{seq}', intro='', gid_force=force,
                                        level=level, founder=leader, leader=leader, created_at=now))
            for i, player in enumerate(roles):
                store.add_member(db, gid, player.session.char.id, 100 if i else 1, now)
            store.add_assets(db, gid, funds, 0, score, funds)
        await self.server.db.chat(store.atomic, create)
        for role in roles:
            await guild.reconcile(self.world, role)
        return gid

    async def test_guild_trial_requires_leader_fee_and_both_kills(self):
        from hjyy.services import guild
        from hjyy.storage import guild as store
        await self.private_clock()
        leader = await raid.RaidSockets.group(self, 3, 5)
        scene = 2044
        fee = self.tw.get('guild_fuben_data', scene)['open_fee']
        gid = await self.found_guild(self.players, funds=fee)
        async def unlock(peer, no):
            response = await self.rpc(peer, 'rpc_guild_open_fuben', no, back='rpc_guild_open_fuben_back')
            self.assertEqual(response[2]['__para__']['fuben_no'], no)
            return response[0]
        self.assertEqual(await unlock(self.peers[1], scene), guild.NOT_LEADER)
        self.assertEqual(await unlock(leader, 2105), 109281)
        self.assertEqual(await unlock(leader, scene), 0)
        self.assertEqual(await unlock(leader, scene), 109284)
        self.assertEqual((await self.server.db.chat(store.assets, gid))[0], 0)
        await leader.call('rpc_start_guild_fuben', scene, 'a')
        run = await self.pve_ballot()
        self.assertEqual(run.bosses, self.tw.get('fuben_rewards', scene)['boss_no'])
        await self.defeat(run)
        self.assertIn(run.space_id, self.pve.runs)
        await self.defeat(run)
        await self.acknowledge_transfer(self.peers, self.players)
        self.assertNotIn(run.space_id, self.pve.runs)
        state = self.snapshot(self.players[0])
        self.assertEqual(state['day_play']['play_times'][52], 1)
        self.assertEqual(state['guild']['guild_fuben_times'][scene]['fuben_times'], 1)

    async def test_jinling_bandits_party_hp_barrier_caches_delay_and_persistence(self):
        from hjyy.services import bandit_boss, p11_guild_bandit_pve as pve
        await self.private_clock()
        leader = await raid.RaidSockets.group(self, 3, 5)
        for action, evt in (('boss_info', bandit_boss.E_BOSSES), ('current_state', bandit_boss.E_STAGE)):
            reply = await self.rpc(leader, 'bandit_boss_get_' + action, back='bandit_boss_do_event')
            self.assertEqual(reply[:2], [evt.encode(), 0])
        task = self.tw.get('tasks', 9999)
        for peer, player in zip(self.peers, self.players):
            await self.arrive(peer, player, task['task_npc_world'], task['task_npc_pos'])
            peer.inbox.clear()
        await leader.call('apply_enter_space', 11000, b'', {})
        run = await self.pve_ballot()
        await self.pve.tick()
        role = self.players[0]
        self.assertEqual(self.active(role, 9999), run.jinling.task_id)
        async def strike(serial):
            actor = next(a for a in run.monsters.values() if a.placement == serial)
            self.assertTrue(pve.can_hit(self.world, role, actor))
            before = actor.body.attrs['HP']
            hp = actor.body.attrs['HP'] = pve.limit_health(self.world, role, actor, 0)
            if not hp:
                actor.body.died = self.now
            actor.body.publish(actor)
            await pve.record_hit(self.world, role, actor, before)
            if not hp:
                self.pve.notify_monster_dead(run, actor)
            return actor
        for serial in self.tw.get('spaces.s11000.event', 6)['monsters_id_detected']:
            await strike(serial)
        boss = await strike(999)
        self.assertEqual(boss.body.attrs['HP'], int(boss.body.attrs['HP_MAX'] * .6))
        self.assertFalse(pve.can_hit(self.world, role, boss))
        self.assertEqual(len(set(run.jinling.caches)), 5)
        for serial in run.jinling.caches:
            await strike(serial)
        await strike(999)
        self.now += 2
        await self.pve.tick()
        self.assertIn(run.space_id, self.pve.runs)
        self.now += 1
        await self.pve.tick()
        await self.acknowledge_transfer(self.peers, self.players)
        await self.pve.tick()
        self.assertNotIn(run.space_id, self.pve.runs)
        for p in self.players:
            state = self.snapshot(p)
            self.assertNotIn(run.jinling.task_id, state[tasks.TASKS])
            self.assertEqual(state['day_play']['play_times'][28], 1)
            self.assertEqual(state['day_play']['play_liveness'][28], 0)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_pve_completion WHERE play=28 AND credited=1'), 3)

    async def move_to(self, role, position):
        async with role.lock:
            await self.world.transform_locked(role, tuple(map(float, position)), 0., source='integration')

    async def approach(self, peer, role, actor):
        await self.move_to(role, actor.body.position)
        await peer.wait_for(lambda: actor.guid in role.view.members, desc='visible target')

    async def hit(self, peer, role, actor, *others):
        # Hold the hit roll constant without changing the generated damage or PvP rules.
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5
        await self.approach(peer, role, actor)
        if others:
            await peer.wait_for(lambda: all(a.guid in role.view.members for a in others), desc='attack group')
        tid = role.combat.last_tid + 1
        target = actor.entity.wire_id
        targets = [[a.entity.wire_id] for a in (actor, *others)]
        xyz, yaw = list(role.actor.body.position), role.actor.body.yaw
        result = await self.rpc(peer, 'combat_skill_begin',
                                [yaw, xyz, b'', 0, target, b'', 0, 1, 101, tid, [], b'', []],
                                back='rpc_combat_skill_begin_succ')
        self.assertEqual(result, [{'skill_tid': tid}])
        await peer.call('combat_hit', tid + 1, [101, 10101, xyz, yaw, targets, target],
                        dict(client_hit_ts=0, discard_entities_data=[]))

    async def pvp_tick(self, delta=0):
        from hjyy.services import p11_battlefield as pvp
        self.now += delta
        await pvp.tick(self.world, self.now)

    def arena_clock(self, key):
        from types import SimpleNamespace
        from hjyy.services import p11_battlefield as pvp, p11_dmj as dmj
        # Next open weekday at 21:00 Taipei, after the real login's daily reset.
        weekday = {pvp.OLD: 2, pvp.MOBA: 4}.get(key, 1)
        self.now = dmj.week_start(self.tw, time.time()) + (7 + weekday) * 86400 + 16 * 3600
        self.enterContext(patch.object(pvp, 'time', SimpleNamespace(time=lambda: self.now,
                                                                    monotonic=time.monotonic)))
        self.enterContext(patch.object(pvp.Hub, 'ensure_loop', autospec=True))

    async def arena_entry(self, key):
        from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair
        self.arena_clock(key)
        self.peers, self.players = [], []
        for index in range(2):
            peer, role = await self.new_peer(index, level=80)
            await self.arrive(peer, role, 5)
            peer.inbox.clear()
            self.peers.append(peer)
            self.players.append(role)
        for peer in self.peers:
            if key in fair.MODES:
                event, = await self.rpc(peer, 'fair_lunjian_match', key, back='fair_lunjian_do_event')
                self.assertEqual(event['errcode'], 0, event)
            elif key == pvp.CHIJI:
                info = await self.rpc(peer, 'match_match', 10, back='match_rpc_event')
                self.assertEqual(info[0], 0, info)
            else:
                event, = await self.rpc(peer, key + '_match', back=key + '_do_event')
                self.assertEqual(event['errcode'], 0, event)
        await self.pvp_tick()
        if key not in fair.MODES:
            self.assertIsNone(pvp.battle_for(self.world, self.players[0]))
            await self.pvp_tick(30)
        room = pvp.battle_for(self.world, self.players[0])
        self.assertIsNotNone(room, self.server.gaps.counts)
        self.assertEqual(room.phase, pvp.LOADING)
        self.assertIs(pvp.battle_for(self.world, self.players[1]), room)
        await self.acknowledge_transfer(self.peers, self.players)
        await self.pvp_tick()
        self.assertEqual(room.phase, pvp.PREPARE)
        self.room = room
        self.members = [room.members[role.session.char.id] for role in self.players]
        self.assertNotEqual(self.members[0].camp, self.members[1].camp)
        return room

    async def test_fair_duel_live_teji_hit_result_and_login(self):
        from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair
        room = await self.arena_entry(fair.SINGLE)
        peer, role = self.peers[0], self.players[0]
        member, target = self.members
        no, idx = next(iter(member.available.items()))
        pos = self.tw.get('fair_lunjian_teji', 1)['pos_a'][idx]
        await self.move_to(role, pos)
        await peer.call('fair_lunjian_collect_teji', no, list(pos))
        await peer.wait_for(lambda: no in member.selected, desc='teji pickup')
        await self.pvp_tick(room.starts - self.now)
        self.assertEqual(room.phase, pvp.FIGHT)
        target.hp = 1
        await self.hit(peer, role, self.players[1].actor)
        await peer.wait_for(lambda: room.phase == pvp.ENDED, desc='lethal combat cue')
        self.assertEqual(room.winner, member.camp)
        await self.pvp_tick()
        self.assertEqual(room.phase, pvp.DONE, self.server.gaps.counts)
        data = self.snapshot(role)
        self.assertGreater(data[fair.ROOT]['score'], 1000)
        self.assertEqual(data[fair.ROOT]['day_finish_num_1'], 1)
        self.assertEqual(data['arena']['fair_lunjian_week_arena_score'], 7)
        await self.pvp_tick(3)
        await self.acknowledge_transfer(self.peers, self.players)
        _, role = await self.reconnect(peer, role)
        self.assertEqual(self.snapshot(role)[fair.ROOT]['score'], data[fair.ROOT]['score'])
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_results'), 2)

    async def deliver_beacon(self, key, scene, collect_no, collect_method):
        room = await self.arena_entry(key)
        self.assertEqual(room.scene, scene)
        await self.pvp_tick(room.starts - self.now)
        peer, role, member = self.peers[0], self.players[0], self.members[0]
        for target, method, seconds in ((collect_no, collect_method, 10), (8, 'battlefield_fire_fire', 3)):
            point = room.points[target]
            await self.approach(peer, role, point)
            await peer.call(method, point.entity.wire_id)
            await peer.wait_for(lambda: member.channel, desc=method)
            await self.pvp_tick(seconds)
        return room, role, member

    async def test_yanmen_carried_beacon_submit_and_settlement(self):
        from hjyy.services import p11_battlefield as pvp
        room, role, member = await self.deliver_beacon(pvp.OLD, 4007, 1, 'battlefield_collect_start')
        self.assertEqual(room.score, {member.camp: 30, self.members[1].camp: 0})
        await self.pvp_tick(room.deadline - self.now)
        self.assertEqual(room.phase, pvp.DONE, self.server.gaps.counts)
        self.assertEqual(self.snapshot(role)[pvp.OLD]['score'], 2000)
        self.assertEqual(day_play.liveness(self.snapshot(role)), 6)
        late = self.snapshot(role)
        self.assertFalse(day_play.credit(late, self.tw, pvp.PLAY[pvp.OLD], self.now - 86400))
        self.assertEqual(day_play.liveness(late), 6)
        await self.pvp_tick()
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_results'), 2)

    async def test_jianzhong_shrinking_circle_and_scoped_loot(self):
        from hjyy.services import p11_battlefield as pvp
        room = await self.arena_entry(pvp.CHIJI)
        self.assertEqual(room.scene, 4006)
        await self.pvp_tick(room.starts - self.now)
        peer, role = self.peers[0], self.players[0]
        a, b = self.members
        spawn = list(pvp._aircraft(self.tw, room, 0))
        for other in self.peers:
            await other.call('chiji_leave_feiting', spawn)
        await peer.wait_for(lambda: not a.flying and not b.flying, desc='off aircraft')
        # Visit actual candidate areas until a medicine chest enters view.
        for row in self.tw.rows['spaces.s4006.interactAreaStuff'].values():
            if any(obj.template == 25022 for obj in room.boxes.values()):
                break
            if 25022 in row['inter_stuff_list']:
                await self.move_to(role, row['center_coordinate'])
                async with role.lock:
                    await self.world.flush_owner(role)
        box = next(obj for obj in room.boxes.values() if obj.template == 25022)
        await self.approach(peer, role, box)
        await peer.call('rpc_pick_up_chiji_stuff', box.entity.wire_id, 3106021)
        await peer.wait_for(lambda: 3106021 in a.bag, desc='temporary medicine')
        self.assertEqual(self.item_count(role, 3106021), 0)
        await self.move_to(role, self.tw.get('spaces.s4006.interactAreaStuff', 82)['center_coordinate'])
        await self.move_to(self.players[1], (1900., -210., 1500.))
        await self.pvp_tick(300)
        self.assertEqual(b.hp, b.maximum)
        await self.pvp_tick(260)
        self.assertEqual((room.phase, room.winner, b.rank), (pvp.DONE, a.camp, 2))
        await self.pvp_tick(self.tw.get(pvp.GROUND, 1)['leave_time'])
        await self.acknowledge_transfer(self.peers, self.players)
        self.assertEqual(self.item_count(role, 3106021), 0)
        self.assertEqual(day_play.liveness(self.snapshot(role)), 6)

    async def war_clock(self, weekday=2, hour=19, minute=0):
        from types import SimpleNamespace
        from hjyy.services import p11_dmj as dmj, p11_treasure_guild_war as wars
        self.world._war_task.cancel()
        await asyncio.gather(self.world._war_task, return_exceptions=True)
        self.world._war_task = None
        self.now = dmj.week_start(self.tw, time.time()) + (7 + weekday) * 86400 + (hour - 5) * 3600 + minute * 60
        self.enterContext(patch.object(wars, 'time', SimpleNamespace(time=lambda: self.now)))
        self.world.p11_team.clock = lambda: self.now
        return wars

    async def test_qixing_vote_paid_dig_private_cave_and_single_claim(self):
        wars = await self.war_clock()
        leader = await raid.RaidSockets.group(self, 3, 5)
        role = self.players[0]
        for peer, player in zip(self.peers, self.players):
            await self.arrive(peer, player, 5)
            peer.inbox.clear()
        await self.edit(role, lambda d: day_play.grant(d, self.tw,
                        {301003: 1, 301004: 1, 357001: 2}, bound=True))
        key, = (k for k, item in item_entries(self.snapshot(role)[NORMAL_BAG]) if item['No'] == 301003)
        with patch.object(wars.RANDOM, 'random', return_value=0.):
            use = await self.rpc(leader, 'rpc_use_stuff', key, back='treasure_event')
        self.assertEqual(use[:2], [b'use_campus', 0])
        hunt = wars._hub(self.world).hunts[self.team.tid]
        self.assertTrue(hunt.rare)
        for member in self.players:
            await self.move_to(member, use[2]['pos'])
        await leader.call('treasure_location_check', key)
        await leader.wait_for(lambda: hunt.phase == 'found', desc='located treasure')
        await leader.call('treasure_mining_prepare_check', hunt.ident)
        await leader.wait_for(lambda: hunt.phase == 'vote', desc='vote needed')
        for voter in self.peers[1:]:
            await voter.call('treasure_vote_vote', True)
        await leader.wait_for(lambda: hunt.phase == 'approved', desc='all approvals')
        self.now = hunt.deadline
        await leader.call('treasure_mining_start', hunt.ident)
        await leader.wait_for(lambda: hunt.phase == 'dig', desc='start digging')
        self.now = hunt.deadline - 1
        await wars.tick(self.world, self.now)
        self.assertEqual(self.item_count(role, 301004), 1)
        self.now += 1
        await wars.tick(self.world, self.now)
        await self.acknowledge_transfer(self.peers, self.players)
        self.assertEqual(self.item_count(role, 301004), 0)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_hunt_claims WHERE claimed=1'), 3)
        self.assertEqual(len({r.space_id for r in self.players}), 3)
        for member in self.players:
            self.assertEqual(self.snapshot(member)[wars.HUNT]['mine_count_day'], 1)
            self.assertEqual(day_play.liveness(self.snapshot(member)), 10)
        await leader.wait_for(lambda: leader.props.get(wars.CAVE, {}).get('npcs'))
        npcs = leader.props[wars.CAVE]['npcs']
        npc = next(iter(npcs.values()))['ID'].decode('ascii')
        self.assertTrue(int(npc) > 0)
        self.assertEqual(npcs[npc]['state'], 0)
        sacrifice, search = 'rpc_treasure_cave_sacrifice', 'rpc_treasure_cave_frisk'
        self.assertEqual((await self.rpc(leader, sacrifice, npc, False, back=sacrifice))[0], 0)
        self.assertEqual((await self.rpc(leader, search, npc, back=search))[0], 0)
        self.assertEqual(leader.props[wars.CAVE]['npcs'][npc]['state'], 2)
        after = self.snapshot(role)
        self.assertNotEqual((await self.rpc(leader, search, npc, back=search))[0], 0)
        self.assertEqual(self.snapshot(role)[NORMAL_BAG], after[NORMAL_BAG])
        self.assertEqual(self.item_count(role, 357001), 1)
        resumed, _ = await self.reconnect(leader, role)
        self.assertEqual(resumed.props[wars.CAVE]['npcs'][npc]['state'], 2)

    async def test_guild_declaration_charges_once_real_hit_and_stable_outcome(self):
        from hjyy.storage import guild as store
        from hjyy.services import p11_spar
        wars = await self.war_clock()
        peer, source = await self.new_peer(0, level=129)
        other, victim = await self.new_peer(1, level=129)
        funds = 90_000_000
        first = await self.found_guild([source], level=4, funds=funds, force=4)
        second = await self.found_guild([victim], level=4, funds=funds, seq=2, force=5)
        declare = 'rpc_guild_declare_war_to_other_guild'
        async def attack():
            info = await self.rpc(peer, declare, self.server.codec.wire(second), 0, 0, back=declare + '_back')
            return info[0]
        self.assertEqual(await attack(), 0)
        self.assertEqual(await attack(), wars.DUPLICATE)
        amount = wars.fee(self.tw, 0, False, False)[0]
        self.assertEqual((await self.server.db.chat(store.assets, first))[0], funds - amount)
        self.assertEqual(await self.scalar('SELECT count(*) FROM guild_conflicts'), 1)
        scene = self.tw.get('guild_declare_war', 1)['war_map'][0]
        point = next(p['position'] for p in self.tw.rows[f'spaces.s{scene}.navipoint'].values()
                     if p.get('position') and not p11_spar.locate(self.tw, scene, p['position']).safe)
        for p, role in ((peer, source), (other, victim)):
            await self.arrive(p, role, scene, point)
        self.now += max(self.tw.get('safe_area_config', 1)[key]
                        for key in ('protect_time', 'protect_time_scene')) + 1
        self.assertTrue(wars.war_pair(self.world, source, victim))
        self.assertTrue(await wars.opposed(self.world, source, victim))
        await self.edit(victim, lambda d: d['attr'].update(HP=1))
        await self.hit(peer, source, victim.actor)
        await peer.wait_for(lambda: victim.combat.dead, desc='wartime death')
        self.assertEqual(self.snapshot(victim)['attr']['HP'], 0)
        self.assertEqual(await self.scalar('SELECT host_score FROM guild_conflicts'), 2)
        self.assertEqual(await self.scalar('SELECT count(*) FROM guild_conflict_events'), 1)
        self.now = await self.scalar('SELECT ends FROM guild_conflicts')
        await wars.tick(self.world, self.now)
        await wars.tick(self.world, self.now + 1)
        self.assertFalse(await wars.opposed(self.world, source, victim))
        self.assertEqual(await self.scalar('SELECT winner FROM guild_conflicts WHERE closed=1'), first)
        _, victim = await self.reconnect(other, victim, 1)
        self.assertEqual(await self.scalar('SELECT host_score FROM guild_conflicts'), 2)

    async def test_force_match_flag_hold_and_single_credit(self):
        wars = await self.war_clock(3, 19, 45)
        a, host = await self.new_peer(0, level=129)
        b, guest = await self.new_peer(1, level=129)
        home = await self.found_guild([host], level=4, funds=90_000_000, force=4)
        await self.found_guild([guest], level=4, funds=90_000_000, seq=2, force=5)
        enter = 'rpc_guild_enter_force_battle_space'
        for peer in (a, b):
            self.assertEqual((await self.rpc(peer, enter, back=enter + '_back'))[0], 0)
        await self.acknowledge_transfer([a, b], [host, guest])
        self.assertEqual(host.space_id, guest.space_id)
        self.assertEqual(host.actor.body.spaceno, wars.FORCE_SPACE)
        war, = await self.server.db.chat(wars.current_wars, home, self.now, 'force')
        cfg = self.tw.get('guild_force_battle_base', 1)
        self.now = war['ends'] - cfg['last_time'] * 60
        point, row = next(wars.force_points(self.tw, war, self.now))
        x, y, z = row['point_position']
        await self.move_to(host, (x, y - row['hight'], z))
        flag = 'guild_force_battle_build_flag'
        for code in (0, wars.NO_FLAG):
            result, = await self.rpc(a, flag, back=flag + '_back')
            self.assertEqual(result['errcode'], code)
        self.now += cfg['unlock_time']
        await wars.tick(self.world, self.now)
        self.assertEqual(await self.scalar('SELECT point FROM guild_force_points'), point)
        self.assertEqual(await self.scalar('SELECT host_flags FROM guild_conflicts'), 1)
        self.now = war['ends']
        await wars.tick(self.world, self.now)
        await self.acknowledge_transfer([a, b], [host, guest])
        await wars.tick(self.world, self.now + 1)
        self.assertEqual(await self.scalar('SELECT count(*) FROM guild_conflict_members WHERE credited=1'), 2)
        self.assertEqual(await self.scalar('SELECT winner FROM guild_conflicts'), home)
        for role in (host, guest):
            self.assertEqual(self.snapshot(role)['day_play']['play_times'][14], 1)

    async def test_yanmen_new_and_shared_beacon_delivery(self):
        from hjyy.services import p11_battlefield as pvp
        room, role, member = await self.deliver_beacon(pvp.NEW, 4001, 14, 'battlefield_new_collect_start')
        self.assertEqual(room.score[member.camp], 18)
        await self.pvp_tick(room.deadline - self.now)
        self.assertEqual(self.snapshot(role)[pvp.NEW]['attend_num'], 1)
        self.assertEqual(day_play.liveness(self.snapshot(role)), 6)

    async def test_zhulu_real_hit_kill_respawn_and_result(self):
        from hjyy.services import p11_battlefield as pvp
        room = await self.arena_entry(pvp.MOBA)
        self.assertEqual(room.scene, 24001)
        await self.pvp_tick(room.starts - self.now)
        a, b = self.peers
        host, target = self.players
        self.members[1].hp = 1
        await self.hit(a, host, target.actor)
        await a.wait_for(lambda: self.members[1].hp == 0, desc='zhulu kill')
        await self.pvp_tick(4)
        await b.call('revive_in_battlefield_moba')
        await b.wait_for(lambda: self.members[1].hp == self.members[1].maximum, desc='zhulu revive')
        await self.pvp_tick(room.deadline - self.now)
        self.assertEqual(room.winner, self.members[0].camp)
        self.assertEqual(self.snapshot(host)[pvp.MOBA]['total_kill_num'], 1)
        self.assertEqual(day_play.liveness(self.snapshot(host)), 10)

    async def create_squad(self, offset):
        squad = []
        for index, school in enumerate((1, 2, 4)):
            peer, role = await self.new_peer(offset + index, level=80, school=school)
            await self.arrive(peer, role, 5)
            squad.append((peer, role))
        leader, source = squad[0]
        await self.edit(source, lambda d: d['base'].update(gold=100000))
        event = 'battle_team_event'
        formed = await self.rpc(leader, 'battle_team_create', dict(type='3v3', name=f'点苍{offset}'), back=event)
        self.assertEqual(formed[:2], [6, 1], formed)
        self.assertEqual(self.base(source)['gold'], 50000)
        await leader.call('team_create', 5)
        pid = source.session.entity.wire_id
        book = self.world.teams
        await leader.wait_for(lambda: pid in book.by_member, desc='regular squad created')
        for peer, role in squad[1:]:
            uid = role.session.entity.wire_id
            await leader.call('battle_team_invite', uid)
            await leader.wait_rpc(event, lambda a: a[:2] == [1001, 1])
            invite = await peer.wait_rpc(event, lambda a: a[0] == 5001)
            await peer.call('battle_team_deal_invite', invite[2]['invite']['pid'], '0')
            await peer.wait_rpc(event, lambda a: a[:2] == [1003, 1])
            await leader.call('team_invite', uid, self.config.server_id)
            await peer.wait_for(lambda: (pid, uid) in book.invitations, desc='regular invitation')
            await peer.call('team_deal_invite', pid, '0', {})
            await peer.wait_for(lambda: uid in book.by_member[pid].profiles, desc='joined regular squad')
        return squad

    async def test_dengjiange_six_players_two_rosters_one_settlement(self):
        from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair
        self.arena_clock(fair.TEAM)
        left = await self.create_squad(0)
        right = await self.create_squad(3)
        peers, roles = zip(*left, *right)
        for leader in (peers[0], peers[3]):
            result, = await self.rpc(leader, 'fair_lunjian_match', '3v3', back='fair_lunjian_do_event')
            self.assertEqual(result['errcode'], 0, result)
        await self.pvp_tick()
        room = pvp.battle_for(self.world, roles[0])
        self.assertIsNotNone(room)
        await self.acknowledge_transfer(peers, roles)
        await self.pvp_tick()
        await self.pvp_tick(room.starts - self.now)
        self.assertEqual((len(room.side(1)), len(room.side(2))), (3, 3))
        self.assertFalse(pvp.valid_party(roles[0], roles[2].actor, self.tw.get('skill', '101_1')))
        pos = roles[3].actor.body.position
        for role in roles[3:]:
            await self.move_to(role, pos)
            room.members[role.session.char.id].hp = 1
        await self.hit(peers[0], roles[0], *(role.actor for role in roles[3:]))
        await peers[0].wait_for(lambda: room.phase == pvp.ENDED, desc='three opposing players defeated')
        await self.pvp_tick()
        self.assertEqual(room.phase, pvp.DONE, self.server.gaps.counts)
        self.assertEqual(await self.scalar('SELECT count(*) FROM p11_results'), 6)
        for role in roles:
            state = self.snapshot(role)
            self.assertEqual(day_play.liveness(state), 2)
            self.assertEqual(state[fair.ROOT]['day_finish_num'], 1)
        self.assertEqual(self.snapshot(roles[0])['arena']['fair_lunjian_week_arena_score'], 15)

    async def test_jinling_expression_uses_the_current_emotion_and_one_achievement(self):
        peer, role = await self.new_peer(0, level=80)
        row = self.tw.get('spaces.s7.npc', 300339)
        await self.arrive(peer, role, 7, row['position'])
        npc = next(a for a in self.world.entrance_npcs[7].values() if a.template == row['npc_no'])
        await peer.wait_for(lambda: npc.guid in role.view.members, desc='expression critic')
        await self.edit(role, lambda data: self.world.normal_items.grant(data, 371012, 1))
        key = next(k for k, item in item_entries(self.snapshot(role)[NORMAL_BAG]) if item['No'] == 371012)
        await self.rpc(peer, 'rpc_use_stuff', key.encode(), back='emotion_do_event')
        await peer.call('rpc_bigjianghu_play_expression', 48)
        await peer.call('emotion_begin', 48)
        event, = await self.rpc(peer, 'rpc_bigjianghu_play_expression', 48, back='world_common_result_client')
        self.assertEqual((event['event'], event['data']['npc_id']), (b'npc_popo', npc.entity.wire_id))
        await peer.call('emotion_end', 48)
        for success in (True, False):
            result, = await self.rpc(peer, 'achievement_get_reward', 25010112, back='achievement_do_event')
            self.assertEqual(result['errcode'] == 0, success)
        _, role = await self.reconnect(peer, role)
        self.assertEqual(self.item_count(role, 362006), 1)
        self.assertEqual(self.snapshot(role)['achievement']['finish_achievements'].count(25010112), 1)

    async def test_jinling_watchman_dialog_region_thief_reward_and_relogin(self):
        from hjyy.sync.p9_jianghu import JOURNAL
        peer, role = await self.new_peer(0, level=80)
        watchman = self.tw.get('spaces.s7.npc', 282)
        await self.arrive(peer, role, 7, watchman['position'])
        npc = next(a for a in self.world.entrance_npcs[7].values() if a.template == watchman['npc_no'])
        await peer.wait_for(lambda: npc.guid in role.view.members, desc='watchman visible')
        await peer.call('chat_with_npc_begin', dict(npc_id=npc.entity.wire_id, npc_no=npc.template))
        await peer.wait_for(lambda: role.view.dialog_npc is npc, desc='current speaker')
        await peer.call('rpc_bigjianghu_button_click', 171, 10)
        await peer.wait_for(lambda: 112285 in role.combat.effects, desc='watchman buff')
        await peer.call('chat_with_npc_end', dict(npc_id=npc.entity.wire_id, npc_no=npc.template))
        thief_pos = self.tw.get('world_common_function_info', 133)['npc_coordinate']
        await self.move_to(role, thief_pos)
        await peer.call('rpc_bigjianghu_enter_region_in_space', 7, 9)
        def thief():
            return next((m.actor for m in role.view.members.values() if m.actor.template == 22837), None)
        await peer.wait_for(thief, desc='private thief')
        wire = thief().entity.wire_id
        result, = await self.rpc(peer, 'rpc_bigjianghu_enter_range', wire, 5,
                                 back='world_common_result_client')
        self.assertEqual(result['event'], b'player_popo')
        await peer.wait_for(lambda: not thief(), desc='thief removed')
        await peer.call('rpc_bigjianghu_enter_range', wire, 5)
        before = self.base(role).get('gold', 0)
        event, = await self.rpc(peer, 'achievement_get_reward', 25010118, back='achievement_do_event')
        self.assertEqual(event['errcode'], 0)
        peer, role = await self.reconnect(peer, role)
        self.assertNotIn(112285, role.combat.effects)
        event, = await self.rpc(peer, 'achievement_get_reward', 25010118, back='achievement_do_event')
        self.assertNotEqual(event['errcode'], 0)
        self.assertEqual(self.item_count(role, 509278), 1)
        self.assertEqual(self.base(role)['gold'], before + 20000)
        self.assertEqual(self.snapshot(role)[JOURNAL]['world_reward_count'][218048], 1)
