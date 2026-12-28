"""S1/S2, TW 63.1.1.79. Checkpoints and supplies are fixtures, actions are wire requests."""
from dataclasses import replace
import json
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_p9_zongpai as zrpc
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import chapter, chapter_rules as rules, diamonds, equip_forge, equipment, mail
from hjyy.services import p8_renwuzhi as cards, p9_branch_quest as yiwen, p9_guanshan as gs
from hjyy.services import p9_zongpai as zp, p10_shenbing as artifact, recovery, story_engine, tasks
from hjyy.services.task_items import NORMAL_BAG
from hjyy.storage import emails
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.p8_xingzhen import CARDS_ROOT
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.unit.test_p8b_xingzhen import CARD_A, make_card
from tests.unit.test_p9b_zongpai_cap129 import advance, face_args, paths


class Growth(Loopback):
    async def earn(self, peer, role, level, *, capped=False):
        # Seed only an unclaimed attachment. mail.apply_reward must execute on TCP claim.
        target = self.tw.level_start(level)
        amount = target - self.base(role)['exp']
        self.assertGreater(amount, 0)
        eid = await mail.send_mail(self.server, role.session.char.id, title='经验', content='升级验证',
                                   reward={'exp': amount})
        name = 'rpc_email_receive_email_reward'
        result = await self.rpc(peer, name, mail.SYS_EMAIL, eid, back=name + '_back')
        code = mail.ERR_EMAIL_RECEIVE_REWARD_FAILED if capped else mail.ERR_OK
        self.assertEqual(result, [code, mail.SYS_EMAIL, eid.encode()])
        row = await self.server.db.chat(emails.get_email, role.session.char.id.hex(), eid)
        self.assertEqual(bool(row['is_claimed']), not capped)
        expected = min(level, 129), min(target, self.tw.level_start(130) - 1)
        await peer.wait_for(lambda: (peer.props['base']['level'], peer.props['base']['exp']) == expected,
                            desc=f'level/exp {expected}')
        self.assertEqual((role.actor.body.level, self.base(role)['exp']), expected)

    async def do_task(self, peer, role, no, goals):
        tid = self.active(role, no)
        row = self.tw.get('tasks', no)
        for goal in goals:
            if goal == rules.DIALOG and row.get('finish_npc_no'):
                scene = row['task_npc_world']
                points = story_engine.npc_points(self.tw, scene, row['finish_npc_no'])
                await self.arrive(peer, role, scene, points[0] if points else row.get('finish_npc_pos'))
            elif goal in (rules.EVENT, rules.DESTINATION):
                xyz, scene = rules.destination(self.tw, row, goal)
                await self.arrive(peer, role, scene, xyz)
            request = next(k for k, v in rules.REQUESTS.items() if v == goal) if goal != tasks.ACCESS else goal
            await self.objective(peer, tid, request, goal)
        transfer = story_engine.finish_transfer_target(self.tw, row)
        if transfer and transfer[0] != role.actor.body.spaceno:
            coop.IDX_MAP[calculate_rpc_index('finish_task_back')] = 'finish_task_back'
            await peer.call('finish_task', tid)
            await peer.wait_for(lambda: peer.raw.map_no == transfer[0], desc='chapter transition')
            await peer.confirm_arrival()
            self.assertEqual((await self.read_event(peer, 'finish_task_back'))[:2], [True, 0])
        else:
            await self.finish(peer, tid)
        self.assertTrue(self.snapshot(role)[tasks.DONE][no])
        return tid

    async def test_s2_guanshan_owner_observer_and_restart(self):
        peer, role = await self.new_peer(0, level=39)
        observer, other = await self.new_peer(1, level=89)
        cfg = self.tw.get('second_school_base_config', 10)

        async def visibility(school):
            await self.arrive(observer, other, role.actor.body.spaceno, role.actor.body.position)
            guid = role.actor.guid
            await observer.wait_for(lambda: observer.nearby.get(guid, {}).get('base', {}).get('school') == school)
            data = observer.nearby[guid]
            # avatar/player_base:85,88,185,187 and avatar/second_school:12–14.
            self.assertTrue({'skills', gs.ROOT}.isdisjoint(data))
            self.assertTrue({'old_school', 'second_school', 'second_school_type', 'creation_school',
                             'school_change_info'}.isdisjoint(data['base']))

        async def fetch(name, code):
            self.assertEqual(await self.rpc(peer, name, 10, back=f'rpc_{name}_back'), [code])

        async def cultivate(name, *args):
            reply, = await self.rpc(peer, name, 10, *args, back='rpc_second_school_enhance_back')
            return reply['errcode']

        await fetch(gs.SOLO, gs.SHORT_LEVEL)
        await self.earn(peer, role, 40)
        await fetch(gs.SOLO, 0)
        for no in cfg['normal_task_list']:
            await self.do_task(peer, role, no, [tasks.ACCESS if no == 87425 else rules.DIALOG])
            if no == 87425:
                await visibility(1)
                self.assertEqual(await cultivate(gs.UNLOCK, 1), 0)
                await peer.wait_for(lambda: peer.props['base']['second_school'] == 10)
                old_slots = list(peer.props['skills']['slot'])
                await peer.call(gs.CHOOSE, 2)
                await peer.wait_for(lambda: peer.props['base']['second_school_type'] == 2)
                skills = peer.props['skills']
                self.assertEqual(skills['slot'], old_slots)
                self.assertNotIn(-1, old_slots)
                self.assertNotIn(-1, skills)
                self.assertNotIn(2100001, skills)
                self.assertTrue({2001016, 2100002, 2100019} <= skills.keys())
                await visibility(1)
        await self.grant(role, cfg['jungong_item'], 77)
        await self.edit(role, lambda s: s['base'].update(gold=499999))
        donated, = await self.rpc(peer, gs.DONATE, 10, cfg['jungong_item'], 77,
                                  back='rpc_second_school_jungong_donate')
        self.assertEqual(donated['errcode'], 0)
        self.assertEqual(self.item_count(role, cfg['jungong_item']), 0)
        before = self.snapshot(role)
        self.assertEqual(await cultivate(gs.ENHANCE), gs.LACK_MONEY)
        self.assertEqual(self.snapshot(role), before)
        await self.edit(role, lambda s: s['base'].update(gold=5000000))
        for rank in range(2, 7):
            self.assertEqual(await cultivate(gs.ENHANCE), 0)
            self.assertEqual(self.snapshot(role)[gs.ROOT][10]['level'], rank)
        self.assertEqual((self.base(role)['gold'], self.base(role)['festival_coins'][1538]), (0, 0))
        await self.earn(peer, role, 88)
        await fetch(gs.JOIN, gs.TASK_LEVEL)
        await self.earn(peer, role, 89)
        await fetch(gs.JOIN, 0)
        for no in (87008, 87009, 87010, 87011, 87012, 87045):
            await self.do_task(peer, role, no, [rules.EVENT if 87010 <= no <= 87012 else rules.DIALOG])
        await self.do_task(peer, role, 87046, [rules.DESTINATION, rules.CUTSCENE])
        await visibility(1)
        # Start with the original school's level-80 weapon. The formal switch
        # must remap that same instance before the inner/outer conversion.
        await self.edit(role, lambda s: equipment.grant(s, self.tw, 101106))
        key, = (k for k, item in self.snapshot(role)[BAG].items()
                if isinstance(item, dict) and item.get('No') == 101106)
        self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', key, back='rpc_stuff_operation_back'), [3, 0, {}])
        await self.grant(role, cfg['long_need_item'])
        body = self.base(role)['body_type']
        change = 'rpc_change_body_type_by_stuff_back'
        self.assertEqual((await self.rpc(peer, gs.CHANGE, *face_args(10, body), back=change))[0], 0)
        self.assertEqual(self.item_count(role, cfg['long_need_item']), 0)
        await visibility(10)
        self.assertEqual(peer.props['base']['old_school'], 1)
        before = self.snapshot(role)
        self.assertEqual((await self.rpc(peer, gs.CHANGE, *face_args(1, body), back=change))[0], gs.COOLDOWN)
        self.assertEqual(self.snapshot(role), before)

        source = self.tw.get('equip_to_guanshan', '10_1_1_6')['cast_equip_no']
        self.assertEqual(before[WORN][key]['No'], source)
        self.assertEqual(await self.rpc(peer, gs.SWAP, key, back='rpc_swap_guanshan_equip_back'), [112026])
        saved = self.snapshot(role)
        self.assertEqual(saved[WORN][key]['No'], self.tw.get('equips', source)['sub_trans'])
        await self.restart()
        peer, role = await self.resume(0)
        observer, other = await self.resume(1)
        await visibility(10)
        self.assertEqual((role.session.char.school, role.actor.body.school, peer.props['base']['school']), (10, 10, 10))
        for root in (gs.ROOT, 'skills', WORN, NORMAL_BAG):
            self.assertEqual(self.snapshot(role)[root], saved[root])
        for field in ('old_school', 'school_change_info', 'second_school', 'second_school_type', 'festival_coins'):
            self.assertEqual(self.base(role)[field], saved['base'][field])

    async def test_s1_jinling_experience_gates_and_overflow(self):
        from hjyy.services import jinling_trial, p9_equip_deep
        # Level changes leave MP below the new maximum during the refusal checks.
        self.enterContext(patch.object(recovery, 'wall_ms', return_value=recovery.wall_ms()))
        self.config = replace(self.config, auto_chapter=True)
        await self.restart()
        peer, role = await self.new_peer(0, level=1)
        self.assertEqual(peer.props['base']['level'], 1)

        def skip_prologue(state):
            state[tasks.TASKS].clear()
            jinling_trial.initialize(state, self.tw)
            jinling_trial.grant_history_rewards(state, self.world)
            chapter.validate_offer(state, self.tw)

        await self.earn(peer, role, jinling_trial.LEVEL)
        await self.edit(role, skip_prologue)
        await self.do_task(peer, role, 6020, [rules.DESTINATION])
        self.assertEqual(peer.raw.map_no, 7)
        self.assertTrue(self.active(role, 2730))
        row = self.tw.get('equips', 101160)
        keys = []

        def supplies(s):
            s['base']['gold'] = 10000000
            for part in ('atlas', 'metal'):
                self.world.normal_items.grant(s, row[f'forge_{part}_no'], row[f'forge_{part}_amount'])
            s[CARDS_ROOT][CARD_A] = make_card(CARD_A, 10011, namesake=1)
            for no, qty in ((3154201, 2), (322002, 1), (310002, 100), (3167001, 1)):
                self.world.normal_items.grant(s, no, qty)
            keys.append(equipment.grant(s, self.tw, 101107))

        await self.edit(role, supplies)
        for level, rule, name, args, error in (
                (70, 9, 'rpc_forge_equip', (101160, -1, -1, -1), equip_forge.LACK_LEVEL),
                (89, 138, 'rpc_renwuzhi_card_rankup', (CARD_A,), cards.ERR_CARD_LEVEL[138]),
                (100, 114, 'rpc_purify_equip', (keys[0],), p9_equip_deep.LEVEL),
                (109, 136, 'rpc_shenbing_build', (3167001, 1, 0), 150184),
                (129, 106, 'task_fetch_yiwen', (1,), yiwen.FETCH_FAILED)):
            with self.subTest(rule=rule):
                self.assertEqual(self.tw.get('gameplay_opening_rule', rule)['level'], level)
                await self.earn(peer, role, level - 1)
                success = equip_forge.SUCCEED if level == 70 else 0
                for unlocked, expected in ((False, error), (True, success)):
                    if unlocked:
                        await self.earn(peer, role, level)
                        if level == 129:
                            await self.edit(role, self.stage_late_main)
                    before = self.snapshot(role)
                    back = 'shenbing_do_event' if level == 109 else name + '_back'
                    reply = await self.rpc(peer, name, *args, back=back)
                    code = reply[0]['errcode'] if level == 109 else reply[1 if level in (70, 100) else 0]
                    self.assertEqual(code, expected)
                    if not unlocked:
                        self.assertEqual(self.snapshot(role), before)
        awarded = self.snapshot(role)
        self.assertEqual(awarded[CARDS_ROOT][CARD_A]['rank'], 1)
        self.assertEqual(awarded[BAG][keys[0]]['purify_level'], 1)
        self.assertTrue(self.active(role, 14281))
        # The first attachment still adds XP. At the ceiling, retain the next one.
        await self.earn(peer, role, 130)
        await self.earn(peer, role, 160, capped=True)
        peer, role = await self.reconnect(peer, role)
        self.assertEqual(peer.props['base']['exp'], self.tw.level_start(130) - 1)
        self.assertEqual(self.base(role)['level'], 129)
        self.assertTrue(self.active(role, 14281))

    async def test_s1_main_chapters_and_replayed_finish(self):
        # Do not let a natural MP tick change the snapshot during a rejected replay.
        self.enterContext(patch.object(recovery, 'wall_ms', return_value=recovery.wall_ms()))
        peer, role = await self.new_peer(0, level=129)
        # Pick the actual prefix of one valid school-specific path, stopping BEFORE
        # each tested objective. Only finish_task on the socket can retire it.
        scratch = self.snapshot(role)
        self.stage_late_main(scratch)
        late = self.tw.rows['tasks']
        prefix = set(scratch[tasks.DONE]) - tasks.index(self.tw)[0]
        number = 23056
        samples = {23056: (rules.DESTINATION, rules.CUTSCENE), 14906: (rules.CUTSCENE,),
                   23141: (rules.DESTINATION, rules.CUTSCENE), 23201: (rules.DESTINATION, rules.CUTSCENE),
                   23253: (rules.CUTSCENE,), 23341: (rules.DIALOG,)}
        seen = []
        while number:
            row = late[number]
            if number in samples:
                def checkpoint(state):
                    state[tasks.DONE] = dict.fromkeys(prefix, True)
                    state[tasks.TASKS].clear()
                    chapter._start(state[tasks.TASKS], number)
                    chapter.validate_offer(state, self.tw)
                await self.edit(role, checkpoint)
                tid = await self.do_task(peer, role, number, samples[number])
                after = self.snapshot(role)
                self.assertTrue(set(row['post_task']) & tasks._active(after[tasks.TASKS]).keys())
                gap = ('task', 'finish_task', 'no_owner_task')
                count = self.server.gaps.counts[gap]
                await peer.call('finish_task', tid)
                await peer.wait_for(lambda: self.server.gaps.counts[gap] == count + 1, desc='retired task')
                self.assertEqual(self.snapshot(role), after)
                seen.append(row['chapter_no'])
            prefix.add(number)
            chosen = sorted(tasks._choices(self.tw, row))[:1]
            number = next(iter(tasks.successors(self.tw, row, prefix, 1, 129, chosen)), None)
        self.assertEqual(seen, list(range(8, 14)))
        _, role = await self.reconnect(peer, role)
        self.assertTrue(samples.keys() <= self.snapshot(role)[tasks.DONE].keys())

    async def test_s1_fenxi_debate_lost_reply_and_restart(self):
        for index, target in enumerate((92124, 92125)):
            peer, role = await self.new_peer(index, level=89)
            await self.arrive(peer, role, 47)
            await self.edit(role, lambda s: self.stage_fenxi(s, 92123))
            self.assertEqual(self.tw.get('tasks', 92123)['ques_argue_no'], 92123)
            tid = self.active(role, 92123)
            await self.objective(peer, tid, 'finish_task_debate', rules.DEBATE, [target], {30001: index + 1}, [])
            await peer.call('finish_task', tid)
            peer, role = await self.reconnect(peer, role, index)
            await self.arrive(peer, role, 47)
            before = self.snapshot(role)
            self.assertEqual(tasks._active(before[tasks.TASKS]).keys() & {92124, 92125}, {target})
            await peer.call('finish_task', tid)
            await self.do_task(peer, role, target, [rules.DIALOG])
            self.assertTrue(self.active(role, 92126))
        await self.restart()
        for index, target in enumerate((92124, 92125)):
            _, role = await self.resume(index)
            state = self.snapshot(role)
            self.assertEqual(state[tasks.TASKS][tasks.CHOICES][30001], index + 1)
            self.assertEqual(state[tasks.DONE].keys() & {92124, 92125}, {target})
            self.assertTrue(self.active(role, 92126))

    async def test_s2_normal_school_change_dragon_gem_and_book_boundaries(self):
        from hjyy.services import secret_book
        peer, role = await self.new_peer(0, level=129)
        await self.arrive(peer, role, 17)
        cfg = self.tw.get('school_change_data', 1)
        keys = []

        def prepare(s):
            self.stage_late_main(s)
            s['base'].update(gold=3072000)
            diamonds.DiamondItems.load(self.tw).grant(s, 303162, 1)
            secret_book.SecretBookBag.load(self.tw).grant(s, 320001, 1)
            for no, qty in ((cfg['school_change_stuff'], 1), (cfg['secret_book_change_stuff'], 150),
                            (cfg['gem_change_stuff_id'], 1)):
                self.world.normal_items.grant(s, no, qty)
            gem = artifact._diamond(self.tw, 1, 1, [7], 3168011, 0)
            keys.append(artifact._instance(s, artifact.DIAMONDS, gem))
            s[artifact.DIAMONDS]['skill_collection'][3168011] = 2
            for no in (3168166, 3168167):
                artifact.grant(s, self.tw, no, 1)

        await self.edit(role, prepare)
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_activate', 320001,
                                        back='rpc_secret_book_operation_back'), [1, 30101, {}])
        book, = (k for k, v in self.snapshot(role)[secret_book.BOOK_ROOT].items()
                 if isinstance(v, dict) and v.get('No') == 320001)
        route = next(p for p in paths(1, zp.CHANGE) if p[-1][0] == 70246)
        await peer.call(zrpc.FETCH)
        await peer.wait_for(lambda: cfg['change_school_task'] in tasks._active(self.snapshot(role)[tasks.TASKS]))
        await self.edit(role, lambda s: advance(s, route[:-1]))
        self.assertEqual(self.base(role)['school_change_info']['school_can_change'], [3])
        args = face_args(3, self.tw.get('school_show', 3)['bodytype'][0])
        back = 'rpc_change_body_type_by_stuff_back'
        self.assertEqual((await self.rpc(peer, gs.CHANGE, *args, back=back))[0], 0)
        self.assertEqual(self.item_count(role, cfg['school_change_stuff']), 0)
        self.assertEqual(self.base(role)['school_change_info']['last_main_school'], 1)
        self.assertEqual(self.base(role)['school'], 3)
        before = self.snapshot(role)
        self.assertEqual((await self.rpc(peer, gs.CHANGE, *args, back=back))[0], zp.SCHOOL_CD)
        self.assertEqual(self.snapshot(role), before)
        # All archived level 9/10 gems require 160. Even fully funded requests must fail.
        name = 'rpc_diamond_change_by_change_school'
        gem_rows = self.tw.rows['school_change_diamond']
        self.assertEqual(len(gem_rows), 24)
        self.assertEqual({self.tw.get('stuff_items', no)['unlock_level'] for no in gem_rows}, {160})
        self.assertEqual(await self.rpc(peer, name, {303162: 1}, False, back=name + '_back'), [177026])
        self.assertEqual(self.snapshot(role), before)
        # change_school_shop_secret.py:295 sends (l_book.ID, id_cur).
        from hjyy.services.p12_growth_trade_gaps import school_books
        target, scroll, cost = school_books(self.tw, 1, 3)[320001]
        self.assertEqual(target, 320012)
        previous = self.item_count(role, scroll)
        swap = 'rpc_secret_book_swap_book_with_No'
        self.assertEqual(await self.rpc(peer, swap, book, target, back='rpc_secret_book_operation_back'),
                         [11, 30101, {}])
        self.assertEqual(self.item_count(role, scroll), previous - cost)
        paid = self.snapshot(role)
        self.assertEqual(paid[secret_book.BOOK_ROOT][book]['No'], target)
        self.assertNotEqual((await self.rpc(peer, swap, book, target,
                                            back='rpc_secret_book_operation_back'))[1], 0)
        self.assertEqual(self.snapshot(role), paid)
        for suffix, args in (('prop', ()), ('skill', (True,))):
            event, = await self.rpc(peer, 'rpc_dragon_diamond_change_school_' + suffix,
                                    keys[0], *args, back='shenbing_do_event')
            self.assertEqual(event['errcode'], 0)
        saved = self.snapshot(role)
        gems = saved[artifact.DIAMONDS]
        self.assertEqual(gems[keys[0]]['refine_info'], [3])
        self.assertEqual(gems[keys[0]]['diamond_skill'], 3168015)
        self.assertEqual(gems['skill_collection'], {3168015: 2})
        self.assertFalse({3168166, 3168167} & {entry['No'] for _, entry in artifact.entries(gems)})
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual((role.session.char.school, peer.props['base']['school']), (3, 3))
        for field in (artifact.DIAMONDS, diamonds.BAG, secret_book.BOOK_ROOT, NORMAL_BAG):
            self.assertEqual(self.snapshot(role)[field], saved[field])

    async def test_s1_high_tier_no_mutations(self):
        from hjyy.services.p10_inventory import FormationItems
        peer, role = await self.new_peer(0, level=129)
        keys = []

        def setup(s):
            for slot in zp.WUXUE_SLOTS:
                s['skills'][s['skills']['slot'][slot]]['_level'] = 69
            self.world.normal_items.grant(s, 395003, 1)
            self.world.normal_items.grant(s, 324002, 200)
            FormationItems.load(self.tw).grant(s, 3147001, 1)
            keys.append(equipment.grant(s, self.tw, 101107))
            s[CARDS_ROOT][CARD_A] = make_card(CARD_A, 170014)

        await self.edit(role, setup)
        await peer.call(zrpc.JOIN)
        await peer.wait_for(lambda: 28061 in tasks._active(self.snapshot(role)[tasks.TASKS]))
        route = next(p for p in paths(1, zp.ZONG) if p[-1][0] == 28073)
        await self.edit(role, lambda s: self.assertTrue(advance(s, route)))
        self.assertEqual(await self.rpc(peer, zrpc.DECIPHER, [115], back=zrpc.DECIPHER), [0, []])
        before = self.snapshot(role)
        for rule, level in ((66, 130), (137, 140), (118, 145), (155, 149), (68, 160), (148, 160)):
            self.assertEqual(self.tw.get('gameplay_opening_rule', rule)['level'], level)
        # skill_create_handler:476, zhenfa_data_handle:937 (formation[1].item_no=3147001),
        # canbing_page_base:32 (goto_btn_config[4462]), equip_cuifeng:624.
        capped = (('rpc_created_skill_by_seg', ([],)), ('rpc_formation_activate', (1,)),
                  ('canbing_open_menu', ()), ('rpc_equip_cuifeng', (keys[0], False)))
        unknown = self.server.counters['unknown_rpc']
        revision = role.actor.properties.revision
        for name, args in capped:
            if name == 'rpc_formation_activate':
                self.assertEqual(await self.rpc(peer, name, *args, back='rpc_formation_operation_back'),
                                 [5, 121706, {}])
            else:
                self.assertEqual(await self.rpc(peer, name, *args, back='rpc_notice_pop'), [112006, []])
            self.assertEqual(self.snapshot(role), before)
            self.assertEqual(role.actor.properties.revision, revision)
        self.assertEqual(self.server.counters['unknown_rpc'], unknown)
        log = (self.config.runtime / 'logs/world.jsonl').read_text().splitlines()
        rejects = [json.loads(line) for line in log if 'frozen_feature_rejected' in line]
        self.assertEqual([(r['rpc_name'], r['reason']) for r in rejects],
                         [(name, 'level_cap') for name, _ in capped])
        for name, args in (('rpc_renwuzhi_card_refine', (CARD_A, '3', 1)),
                           ('rpc_renwuzhi_card_refine_confirm', (CARD_A, '3'))):
            self.assertEqual(await self.rpc(peer, name, *args, back=name + '_back'), [cards.ERR_CARD_LEVEL[137]])
            self.assertEqual(self.snapshot(role), before)
        self.assertEqual(await self.rpc(peer, 'rpc_fumo_slot_equip', 1, 324002, 200, 1,
                                        back='rpc_fumo_slot_equip_back'), [112027, 112009, 0])
        for method, args, code in (('rpc_bqk_unlock_point', (10, 1001, 2, 1001201), zp.B_BREAK1),
                                   ('rpc_bqk_open_pinjian', (10, 1001, 3), zp.B_BREAK2)):
            result = await self.rpc(peer, method, *args, back='rpc_bqk_back')
            self.assertEqual(result, [zrpc.ARMORY[method][0].encode(), code, {}])
            self.assertEqual(self.snapshot(role), before)
        result, = await self.rpc(peer, zrpc.UPGRADE, 115, -1, back='rpc_zongpai_client_back')
        self.assertEqual(result['e_c'], zp.SKILL_160)
        result, = await self.rpc(peer, zrpc.SHENRU, 115, back='zongpai_shenru_rpc_back')
        self.assertEqual(result['e_c'], zp.UNAVAILABLE)
        self.assertEqual(self.snapshot(role), before)
