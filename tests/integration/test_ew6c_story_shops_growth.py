"""TW 63.1.1.79. TCP peers and disposable SQLite only. server-only draft."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
import math
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.services import (bag_disposal, chapter, chapter_rules as rules,
                           day_play, miwen, p9_guanshan as gs, piaomiaolu as pm, shop, signin,
                           story_engine as story)
from hjyy.services.task_items import BAG, NORMAL_BAG, item_entries
from hjyy.sync.b1_bag_daily import LIMITED
from tests.integration import test_wave2a_combat as wire, test_wave3a1_pve as pve
from tests.integration import test_dungeon_playable_all15 as driver
from tests.integration.lv129_support import Loopback
from tests.unit.test_generic_main_story import ancestor_done, position_for_objective
from tests.unit.test_p9c_guanshan import transfer_args


class Opening(Loopback):
    cast = wire.CombatWire.cast
    cue = wire.CombatWire.cue

    async def fight(self, peer, role, tid, row):
        await self.arrive(peer, role, row['special_monsters_world'], row['special_monsters_pos'][0][0])
        count = sum(rules.quotas(row).values())
        await peer.wait_for(lambda: sum(k[0] == tid for k in role.view.private_monsters) == count)
        school = role.actor.body.school
        basic = self.tw.get('skill_panel', (school, 0))['default_skill']
        interval = self.tw.get('avatar_skill_base', basic)['cd']
        for key, actor in list(role.view.private_monsters.items()):
            if key[0] != tid:
                continue
            target = actor.entity.wire_id
            async with asyncio.timeout(30):
                while actor.body.died is None:
                    await self.approach(peer, role, actor)
                    skill = role.combat.combo or basic
                    seq = await self.cast(peer, role, skill, target)
                    for point in self.tw.rows['hit_points'].values():
                        if point.get('skill_id') == skill:
                            await self.cue(peer, role, skill, point['hit_point'], target)
                    await peer.call('rpc_combat_skill_end', [skill, role.combat.combo or 0, seq + 1])
                    await asyncio.sleep(interval + .02)
        await peer.wait_for(lambda: peer.props[chapter.TASKS][tid].get(rules.KILLS)
                            == rules.quotas(row))

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def checkpoint(self, role, number):
        school = self.base(role)['school']
        done = ancestor_done(self.tw, school, number) - {number}

        def stage(state):
            state[chapter.TASKS].clear()
            state[chapter.FINISHED] = dict.fromkeys(done, True)
            chapter._start(state[chapter.TASKS], number)

        await self.edit(role, stage)
        return self.active(role, number)

    async def transferred(self, index, school):
        # create_char.update_label:384 hides creation for the second school.
        # Use the real transfer RPC with its eligibility checkpoint.
        peer, role = await self.new_peer(index, school=1, level=129)
        cfg = self.tw.get('second_school_base_config', school)

        def prepare(state):
            state[chapter.TASKS].clear()
            state['base'].update(second_school=school, second_school_type=1, diamond=100000)
            state[gs.ROOT][school] = dict(level=next(r['cultivate_level'] for r in
                self.tw.rows['second_school_enhance'].values()
                if r['cultivate_no'] == cfg['cultivate_no'] and r.get('is_max')))
            state[gs.ROOT][gs.FINISHED].append(cfg['long_finish_task'])
            self.world.normal_items.grant(state, cfg['long_need_item'], 1)

        await self.edit(role, prepare)
        args = transfer_args(school, self.base(role)['body_type'])
        reply = await self.rpc(peer, gs.CHANGE, *args, back='rpc_change_body_type_by_stuff_back')
        self.assertEqual(reply[0], gs.OK)
        return await self.reconnect(peer, role, index)

    async def advance(self, peer, role, number):
        row = self.tw.get('tasks', number)
        tid = self.active(role, number)
        for key in rules.requirements(self.tw, row):
            if key == rules.KILLS:
                await self.fight(peer, role, tid, row)
                continue
            scene, point = position_for_objective(self.tw, row, key)
            if scene and key not in (rules.LETTER, rules.CUTSCENE):
                await self.arrive(peer, role, scene, point)
            if key == rules.ENTERED:
                await self.sample(peer, role)
                await peer.wait_for(lambda: peer.props[chapter.TASKS][tid].get(key))
                continue
            args = ()
            if key == rules.DEBATE:
                # Both tower conversations can finish by listening to each line.
                question, step, clicks = row['ques_argue_no'], 1, {}
                while step > 0:
                    line = story._debate_row(self.tw, question, step)
                    self.assertNotIn(line['id'], clicks)
                    clicks[line['id']] = 1
                    step = int(line['param_1'][0])
                args = ([step], clicks, [])
            rpc = next(name for name, field in rules.REQUESTS.items() if field == key)
            await self.objective(peer, tid, rpc, key, *args)
        target = story.finish_transfer_target(self.tw, row)
        if target and target[0] != role.actor.body.spaceno:
            await peer.call('finish_task', tid)
            await peer.wait_for(lambda: peer.raw.map_no == target[0])
            self.assertLess(math.dist(peer.raw.xyz, target[1]), .01)
            await peer.confirm_arrival()
            reply = await self.read_event(peer, 'finish_task_back')
            self.assertEqual(reply[:2], [1, 0])
        else:
            await self.finish(peer, tid)
        self.assertTrue(self.snapshot(role)[chapter.FINISHED][number])

    async def sample(self, peer, role):
        body = role.actor.body
        await peer.raw.send(peer.raw.movement(*body.position, yaw=body.yaw, speed=0))

    async def test_ten_school_exits_merge_in_jinling(self):
        exits = {row['school_no'][0]: n for n, row in self.tw.rows['tasks'].items()
                 if row.get('task_type') == 1 and 6020 in row.get('post_task', ())}
        self.assertEqual(exits.keys(), self.tw.rows['school_show'].keys())
        for index, (school, last) in enumerate(sorted(exits.items())):
            with self.subTest(school=school, last=last):
                if school in self.tw.rows['xinshou_info']:
                    peer, role = await self.new_peer(index, school=school, level=30)
                    first, = story.next_candidates(self.tw, school, rules.route(self.tw, school))
                    await self.checkpoint(role, first)
                    await self.arrive(peer, role, *rules.school_landing(self.tw, school))
                    await self.advance(peer, role, first)
                    successor, = self.tw.get('tasks', first)['post_task']
                    self.assertTrue(self.active(role, successor))
                else:
                    peer, role = await self.transferred(index, school)
                self.assertEqual(self.base(role)['school'], school)
                await self.checkpoint(role, last)
                await self.advance(peer, role, last)
                await self.advance(peer, role, 6020)
                self.assertTrue(self.active(role, 2730))
                await peer.close()
                self.open_peers.remove(peer)
        await self.restart()
        for index in range(len(exits)):
            peer, role = await self.resume(index)
            self.assertTrue(peer.props[chapter.FINISHED][6020])
            self.assertIn(self.active(role, 2730), peer.props[chapter.TASKS])

    async def test_canghai_trap_combat_and_tower_round_trip(self):
        peer, role = await self.new_peer(0, school=6, level=89)
        await self.checkpoint(role, 15406)
        for number in range(15406, 15420):
            if number == 15411:
                await self.sample(peer, role)
                await peer.wait_for(lambda: any(t.get('No') == number for _, t in
                                                chapter.instances(peer.props[chapter.TASKS])))
            await self.advance(peer, role, number)
            if number == 15417:
                self.assertEqual(peer.raw.map_no, 15111)
                await self.restart()
                peer, role = await self.resume(0)
                tid = self.active(role, 15418)
                await self.arrive(peer, role, 23)
                await peer.call('try_transfer_to_task_inst', tid)
                await peer.wait_for(lambda: peer.raw.map_no == 15111)
                await peer.confirm_arrival()
        self.assertEqual(peer.raw.map_no, 23)
        self.assertTrue(self.active(role, 15420))

    async def test_chapter_two_both_choices_survive_before_hand_in_and_merge(self):
        question = story._debate_row(self.tw, 2733, 1)
        choices = [int(question[f'param_{i}'][0]) for i in (1, 2)]
        pending = []
        for i, target in enumerate(choices):
            peer, role = await self.new_peer(i, school=1, level=89)
            tid = await self.checkpoint(role, 2733)
            await peer.call('try_transfer_to_task_inst', tid)
            await peer.wait_for(lambda: peer.raw.map_no == 2731)
            await peer.confirm_arrival()
            await self.objective(peer, tid, 'finish_task_debate', rules.DEBATE,
                                 [target], {question['id']: i + 1}, [])
            self.assertNotIn(rules.AFTER_TASKS, peer.props[chapter.TASKS][tid])
            pending.append(tid)
        await self.restart()
        for i, tid in enumerate(pending):
            peer, role = await self.resume(i)
            self.assertEqual(self.snapshot(role)[chapter.TASKS][tid][rules.AFTER_TASKS], [choices[i]])
            await self.finish(peer, tid)
            await self.advance(peer, role, choices[i])
            self.assertTrue(self.active(role, 2736))
            self.assertNotIn(choices[1 - i], self.snapshot(role)[chapter.FINISHED])


class SoloStages(driver.DungeonPlayer):
    start = pve.Encounters.start
    login = pve.Encounters.login
    reboot = pve.Encounters.reboot
    attack = pve.Encounters.attack
    fight_to_end = pve.Encounters.fight_to_end
    travel = pve.Encounters.travel
    transfer = pve.Encounters.transfer
    piaomiao = pve.Encounters.piaomiao

    async def asyncSetUp(self):
        with patch.object(driver, 'Phone', pve.Client):
            await super().asyncSetUp()
        self.pve = self.world.p11_pve
        self.world.piaomiaolu.clock = self.clock.time
        self.world.piaomiaolu.auto = False

    async def test_first_three_stages_return_to_each_origin_without_exit(self):
        ruleset = pm.load_rules(self.tw)
        for idx, origin in ((100, 5), (101, 7), (102, 5)):
            peer, manager = self.peer, self.world.piaomiaolu
            if peer.raw.map_no != origin:
                await self.travel(origin)
            xyz = peer.raw.xyz
            await self.piaomiao('add_ins', idx)
            number, scene = manager.routes.chains[idx // 100][idx % 100]
            await peer.call('apply_enter_space', scene, b'', {})
            await self.transfer(scene)
            run = manager.instance_for_player(self.viewer)
            self.assertEqual(run.number, number)
            while self.clock.time() < run.expires_at:
                await manager.tick()
                await self.step()
                if peer.has_rpc('piaomiaolu_do_event'):
                    break
                mobs = [e for e in peer.entries.values() if e.kind == 'Monster' and e.hp]
                if mobs:
                    await self.fight_to_end(min(mobs, key=lambda e: math.dist(e.xyz, peer.raw.xyz)),
                                            run.expires_at)
                else:
                    self.clock.elapsed += 1
            self.assertTrue(run.settled)
            events = [args[0] for args in peer.take('piaomiaolu_do_event')]
            self.assertEqual([e['event'] for e in events], [pm.E_REWARD, pm.E_INS_RESULT])
            self.assertEqual(events[0]['data'], {'task_ins': idx,
                                                'num': ruleset.chapters[1].fragments[idx % 100]})
            self.assertEqual(peer.raw.map_no, scene)
            await manager.tick()
            await self.transfer(origin)
            self.assertLess(math.dist(peer.raw.xyz, xyz), .01)
            self.assertFalse(manager.runs)
            await self.reboot()
            root = deepcopy(self.peer.props['piaomiaolu'])
            self.assertEqual(set(root['ins_finish_before']), set(range(100, idx + 1)))
            self.assertEqual(root['ins_finish_today'], root['ins_finish_before'])
            self.assertEqual(root['fragment'], sum(ruleset.chapters[1].fragments[:idx % 100 + 1]))
            self.assertEqual(root['max_ins_avail'], min(idx + 1, 102))
            error, = await self.peer.ask('piaomiaolu_add_ins', idx, back='piaomiaolu_do_event')
            self.assertEqual(error['errcode'], pm.ERR_LEVEL_LIMIT)
            self.assertEqual(root, self.peer.props['piaomiaolu'])


class Growth(Loopback):
    async def test_vendor_without_a_school_errand_and_single_slot_incense(self):
        peer, role = await self.new_peer(0, school=3, level=61)
        goods = [self.tw.get('npcshop_items', no) for no in (13, 14, 525)]
        self.assertFalse(any(self.tw.get('tasks', entry['No']).get('seller_stuff_no')
                             for _, entry in chapter.instances(self.snapshot(role)[chapter.TASKS])))
        gold = sum(r['price'] for r in goods[:2])
        incense = goods[-1]
        silver = incense['price'] * (incense['limit_max'] + 1)
        await self.edit(role, lambda state: state['base'].update(gold=gold, silver=silver))

        async def buy(row, count, code):
            response = await self.rpc(peer, 'npcshop_buy', row['goods_no'], count, back='rpc_npcshop')
            self.assertEqual(response, [b'buy', code, {'errcode': code}])

        await buy(goods[0], 1, shop.FORBIDDEN)
        await self.arrive(peer, role, 8, story.npc_points(self.tw, 8, 302096)[0])
        for row in goods[:2]:
            await buy(row, 1, shop.OK)
        self.assertEqual(self.base(role)['gold'], 0)
        await self.arrive(peer, role, 10, story.npc_points(self.tw, 10, 3242)[0])
        await buy(incense, incense['limit_max'], shop.OK)
        await buy(incense, 1, shop.LIMIT)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.base(role)['silver'], incense['price'])
        self.assertEqual({v['No'] for _, v in item_entries(peer.props[BAG])},
                         {row['prop_equip_no'] for row in goods[:2]})
        stacks = [v['wc'] for _, v in item_entries(peer.props[NORMAL_BAG])
                  if v['No'] == incense['prop_equip_no']]
        self.assertEqual(stacks, [1] * incense['limit_max'])
        await buy(incense, 1, shop.LIMIT)

    async def test_first_eligible_login_has_a_shop_before_any_impression(self):
        cfg = self.tw.get('tlshop_settings', 1)
        peer, role = await self.new_peer(0, school=3, level=cfg['unlock_level'])
        self.assertEqual(self.snapshot(role)[LIMITED]['ts_start'], -1)
        await self.restart()
        peer, role = await self.resume(0)
        window = self.snapshot(role)[LIMITED]
        keys = window['item_sort_list']
        self.assertEqual(len(keys), cfg['recommend_sum'])
        self.assertEqual(window['ts_end'] - window['ts_start'], cfg['last_time'])
        self.assertEqual(peer.props[LIMITED]['item_sort_list'], [k.encode() for k in keys])
        self.assertNotIn(500669, [window[k]['No'] for k in keys])
        key = keys[0]
        amount = window[key]['price']
        await self.edit(role, lambda state: state['base'].update(diamond=2 * amount, free_diamond=0))
        name = 'rpc_tlshop_buy'
        self.assertEqual(await self.rpc(peer, name, key, 1, back=name), [0, [key.encode(), 1]])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props[LIMITED]['ts_end'], window['ts_end'])
        self.assertEqual(peer.props[LIMITED][key]['count'], 1)
        self.assertEqual((await self.rpc(peer, name, key, 1, back=name))[0], shop.LIMIT)
        self.assertEqual(self.base(role)['diamond'], amount)

    async def test_discard_sell_secret_and_duplicate_use_after_restart(self):
        peer, role = await self.new_peer(0, level=61)
        paper = await self.grant(role, 3166001, 2)
        first = await self.grant(role, 39563)
        second = await self.grant(role, 301009, 3)
        gold = self.base(role).get('gold', 0)
        back = 'rpc_stuff_operation_back'
        duplicate = await self.rpc(peer, 'rpc_throw_stuff_multi', [first, first], back=back)
        self.assertEqual(duplicate, [bag_disposal.THROW, bag_disposal.BAD_INPUT, {}])
        self.assertEqual(await self.rpc(peer, 'rpc_discard_stuff', first, back=back),
                         [bag_disposal.DISCARD, 0, {}])
        self.assertEqual(await self.rpc(peer, 'rpc_sell_stuff_multi', [[second, 2]], back=back),
                         [bag_disposal.SELL, 0, {}])
        self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', paper, back=back),
                         [miwen.USE, 0, {'No': 3166001}])
        secret = self.tw.get('tianjimilu_miwen_stuff', 3166001)['secret_id']
        category = self.tw.get('tianjimilu_miwen_base', secret)['type_1']
        stamp = peer.props[miwen.ROOT][miwen.UNLOCKED][category][secret]
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', paper, back=back),
                         [miwen.USE, miwen.ALREADY_UNLOCKED, {'No': 3166001}])
        self.assertEqual(peer.props[miwen.ROOT][miwen.UNLOCKED][category][secret], stamp)
        self.assertNotIn(first, peer.props[NORMAL_BAG])
        self.assertEqual(peer.props[NORMAL_BAG][paper]['wc'], 1)
        self.assertEqual(peer.props[NORMAL_BAG][second]['wc'], 1)
        self.assertEqual(self.base(role)['gold'], gold + 2 * self.tw.get('stuff_items', 301009)['sell_price'])

    async def test_liveness_makeup_week_and_clock_rollback(self):
        peer, role = await self.new_peer(0, school=3, level=61)
        date = datetime(datetime.now(day_play.TZ).year + 1, 1, 1, 5, tzinfo=day_play.TZ)
        monday = int((date + timedelta(days=(-date.weekday()) % 7)).timestamp())
        wednesday = monday + 2 * 86400

        async def call(stamp, name, *args):
            handler = self.routes.by_name[name].handler
            box = name == 'rpc_dayplay_receive_reward'
            with patch.dict(handler.__globals__, time=SimpleNamespace(time=lambda: stamp)):
                result = await self.rpc(peer, name, *args,
                                        back=name + '_back' if box else 'signin_do_event')
            if box:
                self.assertEqual(result[1], args[0])
                return result[0]
            event, = result
            self.assertEqual(event['data'], {})
            self.assertEqual(event['event'], {'signin_signin': 1, 'signin_retroactive': 2,
                                             'signin_week_reward': 9}[name])
            return event['errcode']

        self.assertEqual(await call(monday, 'signin_signin'), signin.OK)
        self.assertEqual(await call(wednesday, 'signin_signin'), signin.OK)
        self.assertEqual(await call(wednesday, 'signin_retroactive'), signin.LIVENESS_LIMIT)

        def credit(state):
            # Trusted completion callbacks only. The wire never supplies points.
            for play, total in ((17, 20), (3, 5), (15, 5), (24, 10)):
                for _ in range(total):
                    self.assertTrue(day_play.credit(state, self.tw, play, wednesday))

        await self.edit(role, credit)
        claim = 'rpc_dayplay_receive_reward'
        for tier in self.tw.rows['day_play_reward']:
            self.assertEqual(await call(wednesday, claim, tier), day_play.OK)
        self.assertEqual(await call(wednesday, 'signin_retroactive'), signin.OK)
        self.assertEqual(await call(wednesday, 'signin_week_reward'), signin.OK)
        saved = self.snapshot(role)['signin']
        self.assertEqual(saved['week_has_reward'], 1)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)['signin'], saved)
        self.assertEqual(await call(wednesday, claim, 1), day_play.NOT_REWARD)
        self.assertEqual(await call(wednesday, 'signin_retroactive'), signin.ERTROACTIVE_LIMIT)
        self.assertEqual(await call(wednesday, 'signin_week_reward'), signin.WEEK_DAY_LIMIT)
        self.assertEqual(await call(monday - 1, 'signin_signin'), signin.HAS_SIGNIN)
        self.assertEqual(self.snapshot(role)['signin'], saved)
        self.assertEqual(await call(monday + 7 * 86400, 'signin_signin'), signin.OK)
        self.assertEqual(peer.props['signin']['week_has_reward'], 0)
        self.assertEqual(peer.props['signin']['week_signin_tag'], {0: True})
        self.assertEqual(day_play.liveness(self.snapshot(role)), 0)
