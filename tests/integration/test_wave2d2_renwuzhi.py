"""TW 63.1.1.79 server-only draft. TCP peers, temporary SQLite and typed TW rows."""
import asyncio
from itertools import count
import json
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.services import (b3_collect_look as look, chapter, chapter_rules as rules, combat,
                           p8_renwuzhi as rw, story_monsters)
from tests.integration.dungeon_character import HUASHAN, prepare_character
from tests.integration.lv129_support import Loopback


class Persona(Loopback):
    async def draw(self, peer, action, *args, error=0):
        event, = await self.rpc(peer, 'rpc_renwuzhi_draw_' + action, *args,
                                back='rpc_persona_drawcard_draw')
        self.assertEqual(event['e_c'], error, event)
        return event['data']

    async def purchase(self, peer, role, qty):
        costs = {k: qty for k in self.tw.get('renwuzhi_draw_card', 1)['stuff']}
        amount = sum(self.tw.get('renwuzhi_goods_price', k)['num'] * qty for k in costs)
        await self.edit(role, lambda s: s['base'].update(festival_coins={2000: amount // 2}, diamond=amount // 2))
        await self.draw(peer, 'buy_stuff', False, costs, 1, error=rw.ERR_DRAW_MONEY_NOT_ENOUGH)
        await self.draw(peer, 'buy_stuff', True, costs, 1)
        self.assertEqual((self.base(role)['diamond'], self.base(role)['festival_coins'][2000]), (0, 0))
        for n in costs:
            self.assertEqual(rw._bag_count(self.snapshot(role), n), qty)

    async def land(self, peer, role, scene=None):
        frame = await self.read_event(peer, 'on_teleport_in')
        if scene:
            self.assertEqual(frame[0], scene)
        await peer.confirm_arrival()
        await peer.wait_for(lambda: not role.pending, desc='arrival')
        self.assertEqual(role.actor.body.spaceno, frame[0])

    async def enter(self, peer, role, checkpoint, expected):
        code, info = await self.rpc(peer, 'renwuzhi_task_continue', 1, checkpoint,
                                    back='renwuzhi_task_continue_back')
        self.assertEqual((code, info), (0, {'fetch_task': expected}))
        await self.land(peer, role, self.tw.get('tasks', expected)['parallel_universes'])
        self.assertTrue(self.active(role, expected))

    async def walk(self, peer, role, target):
        # As in test_wave3c_guild: ordinary movement packets and full movement
        # validation. Advance only the input clock between consecutive samples.
        body = role.actor.body
        start = body.position
        delta = math.dist(start, target)
        if delta < .01:
            return
        steps = math.ceil(delta / min(1.8, role.travel.limits.burst * .8))
        yaw = math.atan2(target[0] - start[0], target[2] - start[2])
        rejected = self.server.counters['rejected_moves']
        interval = role.travel.limits.burst / role.travel.limits.max_speed
        clock = count(max(role.travel.updated, time.monotonic()) + interval, interval)
        with patch.object(player_avatar, 'time', SimpleNamespace(monotonic=clock.__next__)):
            for i in range(1, steps + 1):
                pos = [a + (b - a) * i / steps for a, b in zip(start, target)]
                await peer.raw.send(peer.raw.movement(*pos, yaw=yaw, speed=0 if i == steps else 4))
            await peer.wait_for(lambda: math.dist(body.position, target) < .01 or
                                self.server.counters['rejected_moves'] > rejected, timeout=10,
                                desc=f'walking to {target}')
        if self.server.counters['rejected_moves'] != rejected:
            events = map(json.loads, (self.root / 'logs/protocol.jsonl').read_text().splitlines())
            reasons = [row['reason'] for row in events if row['event'] == 'rejected_move']
            self.fail((body.spaceno, start, target, body.position, reasons))

    async def battle(self, peer, role, token):
        await peer.wait_for(lambda: any(k[0] == token for k in role.view.private_monsters), desc='spawn')
        for k, mob in list(role.view.private_monsters.items()):
            if k[0] != token:
                continue
            await self.walk(peer, role, mob.body.position)
            await peer.wait_for(lambda: mob.guid in peer.scene_objects)
            target = mob.entity.wire_id
            clock = max(time.time(), self.combat_time)
            basic = next(n for n, r in self.tw.rows['avatar_skill_base'].items()
                         if r.get('auto_attack') and not r.get('main_skill')
                         and r.get('school') == role.actor.body.school)
            gaps = self.server.gaps.counts
            handler = self.routes.by_name['combat_skill_begin'].handler
            # Expiration on the combat tick and the private registry's cue
            # handler must agree even if SQLite takes longer than a swing.
            game = SimpleNamespace(time=lambda: clock, monotonic=time.monotonic)
            with patch.dict(handler.__globals__, time=game), patch.object(combat, 'time', game):
                while mob.body.died is None:
                    clock = max(clock, role.combat.deadlines.get(basic, 0))
                    self.combat_time = clock
                    self.assertLess(clock, mob.body.expires, (mob.template, mob.body.attrs['HP']))
                    skill, seq = role.combat.combo or basic, role.combat.last_tid + 1
                    xyz, yaw = list(role.actor.body.position), role.actor.body.yaw
                    args = [yaw, xyz, b'', 0, target, b'', 0, 1, skill, seq, [], b'', []]
                    await peer.call('combat_skill_begin', args)
                    cue = next(p['hit_point'] for p in self.tw.rows['hit_points'].values()
                               if p.get('skill_id') == skill)
                    was = mob.body.attrs['HP']
                    await peer.call('combat_hit', seq + 1, [skill, cue, xyz, yaw, [[target]], target],
                                    dict(client_hit_ts=0, discard_entities_data=[]))
                    await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[basic])
                    await peer.call('rpc_combat_skill_end', [skill, role.combat.combo or 0, seq + 1])
                    async with asyncio.timeout(3):
                        while role.combat.last_tid != seq or role.combat.cast:
                            self.assertFalse([k for k in gaps if k[0] == 'combat'], (skill, seq, gaps))
                            await asyncio.sleep(.001)
                    self.assertFalse(role.combat.dead, (mob.template, skill, seq))
                    self.assertLess(mob.body.attrs['HP'], was, (mob.template, was, self.server.gaps.counts))
                    clock += self.tw.get('avatar_skill_base', basic)['cd']
            self.combat_time = clock

    async def advance(self, peer, role, number, *, ending=42217, score=1, final=42243):
        row = self.tw.get('tasks', number)
        tid = self.active(role, number)
        objectives = list(rules.requirements(self.tw, row))
        if not objectives and self.tw.rows['finish_task_dialogs'].get(number, {}).get('type') == 2:
            objectives.append(rules.DIALOG)
        for key in objectives:
            if key == rules.KILLS:
                await self.battle(peer, role, tid)
                continue
            if key in (rules.EVENT, rules.DESTINATION):
                await self.walk(peer, role, row['event_npc_pos' if key == rules.EVENT else 'target_position'])
            args = ()
            if key == rules.DEBATE:
                args = {42183: ([], {18009: 1, 18010: 1, 18011: 1, 18030: 1, 18031: 1}, []),
                        42194: ([42195], {18019: 4}, []),
                        42202: ([], {1: {18020: 1, 18021: 1, 18022: 1},
                                     -1: {18020: 2, 18024: 1, 18025: 1},
                                     -2: {18020: 3, 18026: 1}}[score], []),
                        42216: ([ending], {18027: {42217: 3, 42218: 1, 42219: 2}[ending]}, []),
                        42242: ([final], {18028: 1 if final == 42243 else 2}, [])}[number]
            rpc = next(name for name, field in rules.REQUESTS.items() if field == key)
            await self.objective(peer, tid, rpc, key, *args)
        transforms = len(peer.transforms)
        await self.finish(peer, tid)
        await peer.wait_for(lambda: tid not in peer.props[chapter.TASKS], desc=str(number))
        story = peer.props[rw.TASK_ROOT]['stories'][1]
        next_no = story['continue_task_no']
        if next_no:
            following = self.tw.get('tasks', next_no)
            dest = following.get('parallel_universes')
            if dest != row['parallel_universes']:
                await self.land(peer, role, dest)
            elif row.get('finish_space_no') == dest or following.get('fetch_space_no') == dest:
                # 42212 -> 42213: the task receipt precedes an in-map move
                # of over 400 m. Wait for the new origin before walking.
                await peer.wait_for(lambda: len(peer.transforms) > transforms, desc=f'{number} relocation')
                async with role.lock:
                    self.assertLess(math.dist(role.actor.body.position, peer.raw.xyz), .01)
        return next_no

    async def test_mowen(self):
        peer, role = await self.new_peer(0, school=HUASHAN, level=129)
        # A level-only character dies to the level-160 training boss. Use the
        # same TW PvE loadout as the party tests before starting the story.
        await self.edit(role, lambda state: prepare_character(state, self.world, school=HUASHAN))
        # Wave 2A persists absolute skill deadlines across restarts. Anchor each
        # new task monster's lifetime to the same accelerated clock as its hits.
        self.combat_time = time.time()
        self.enterContext(patch.object(story_monsters, 'time', SimpleNamespace(
            time=lambda: max(time.time(), self.combat_time))))
        ticks = count(time.monotonic() + 1, .5)
        self.enterContext(patch.object(player_avatar, 'time', SimpleNamespace(
            monotonic=lambda: next(ticks), time=time.time)))
        await self.purchase(peer, role, 10)
        # Seed 1 buys a normal ten-roll containing 10022. No card/history edits.
        handler = self.routes.by_name['rpc_renwuzhi_draw_ten_times'].handler
        with patch.dict(handler.__globals__, secrets=SimpleNamespace(randbits=lambda _: 1)):
            await self.draw(peer, 'ten_times', 1, {})
        cards = [v['No'] for _, v in rw._iter_cards(peer.props[rw.CARDS_ROOT])]
        self.assertIn(10022, cards)
        for n in self.tw.get('renwuzhi_draw_card', 1)['stuff']:
            self.assertEqual(rw._bag_count(self.snapshot(role), n), 0)
        self.assertEqual(await self.rpc(peer, 'rpc_renwuzhi_fuben_start', back='rpc_notice_pop'),
                         [102356, []])
        self.assertEqual(await self.rpc(peer, 'renwuzhi_task_start', 1, back='renwuzhi_task_start_back'),
                         [0, {}])
        await self.enter(peer, role, 42181, 42181)
        old = self.active(role, 42181)
        self.assertEqual((await self.rpc(peer, 'finish_task', old, back='finish_task_back'))[:2],
                         [0, rules.REQUIRED[rules.DESTINATION]])
        self.assertEqual(await self.advance(peer, role, 42181), 42261)
        self.assertEqual(peer.props[rw.TASK_ROOT]['stories'][1]['finish_task'], [42181])
        self.assertIn(42181, peer.props[rw.TASK_ROOT]['back_node_ending_value'])
        active = self.active(role, 42261)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, 42261), active)
        await peer.call('apply_enter_space', 21054, '', {})
        await self.land(peer, role, 21054)
        number = 42261
        while number:
            number = await self.advance(peer, role, number)
        self.assertIn(42217, peer.props[rw.TASK_ROOT]['stories'][1]['finish_task'])
        story = peer.props[rw.TASK_ROOT]['stories'][1]
        self.assertEqual(len(story['finish_task']), 8)
        await peer.call('renwuzhi_task_get_stage_reward', 1, 1)
        await peer.wait_for(lambda: 1 in peer.props[rw.TASK_ROOT]['stories'][1]['stage_reward'])
        self.assertEqual(rw._bag_count(self.snapshot(role), 500987), 1)
        self.assertEqual(self.base(role)['festival_coins'][1157], 200)
        await peer.call('renwuzhi_task_get_stage_reward', 1, 1)
        await peer.call('apply_enter_space', 5, '', {})
        await self.land(peer, role, 5)
        await self.enter(peer, role, 42216, 42216)
        story = peer.props[rw.TASK_ROOT]['stories'][1]
        self.assertIn(42217, story['finish_task'])
        self.assertNotIn(42217, story['now_route'])
        self.assertEqual(await self.advance(peer, role, 42216, ending=42218), 42218)
        self.assertEqual(await self.advance(peer, role, 42218), 42230)
        await peer.call('apply_enter_space', 5, '', {})
        await self.land(peer, role, 5)
        origin = role.actor.body.position
        self.assertEqual(rw._bag_count(self.snapshot(role), 500987), 1)
        self.assertEqual(self.base(role)['festival_coins'][1157], 200)
        # renwuzhi_consts[1] -> spaces.s90291.event[3] -> monster[9].
        with patch.object(look, 'secrets', SimpleNamespace(choice=lambda options: options[-1])):
            self.assertEqual(await self.rpc(peer, 'rpc_renwuzhi_fuben_start', back='rpc_renwuzhi_start_makeup'),
                             [[1]])
        await self.land(peer, role)
        self.assertIn(role.actor.body.spaceno, self.tw.get('renwuzhi_consts', 1)['space_list'])
        await peer.call('rpc_renwuzhi_start_makeup', 1, False)
        await peer.wait_for(lambda: '9588' in peer.props.get('buffs_data', {}).get('oc_buffs', {}), desc='Mo Wen buff')
        self.assertEqual(role.combat.effects[9588].row['change_model_with_skill'], 504)
        local = self.snapshot(role)[look.LOCAL]
        spawn = self.tw.get(f"spaces.s{local['disguise_space']}.monster", local['training_serial'])
        self.assertEqual(spawn['monster_no'], 70202)
        await self.battle(peer, role, local['training_id'])
        await peer.wait_for(lambda: peer.props['renwuzhi_fuben']['fuben_finish_times'] == 1)
        self.assertEqual(rw._bag_count(self.snapshot(role), 500987), 5)
        self.assertEqual(self.base(role)['festival_coins'][1157], 1650)
        await peer.call('apply_exit_space')
        await self.land(peer, role, 5)
        self.assertEqual(role.actor.body.position, origin)
        self.assertNotIn(9588, role.combat.effects)
        self.assertNotIn('9588', peer.props.get('buffs_data', {}).get('oc_buffs', {}))
        self.assertNotIn(look.LOCAL, peer.props)
        before = self.snapshot(role)
        await self.restart()
        peer, role = await self.resume(0)
        for key in (rw.TASK_ROOT, rw.CARDS_ROOT, 'renwuzhi_fuben', chapter.TASKS):
            self.assertEqual(self.snapshot(role)[key], before[key])
        self.assertEqual(await self.rpc(peer, 'rpc_renwuzhi_fuben_start', back='rpc_renwuzhi_start_makeup'),
                         [[1]])
        await self.land(peer, role)
        await peer.call('rpc_renwuzhi_start_makeup', 0, True)
        await peer.wait_for(lambda: '9588' in peer.props.get('buffs_data', {}).get('oc_buffs', {}))
        unfinished = self.snapshot(role)[look.LOCAL]
        await self.restart()
        peer, role = await self.resume(0)
        self.assertNotIn('9588', peer.props.get('buffs_data', {}).get('oc_buffs', {}))
        self.assertEqual(await self.rpc(peer, 'rpc_renwuzhi_fuben_start', back='rpc_renwuzhi_start_makeup'),
                         [[1]])
        await self.land(peer, role, unfinished['disguise_space'])
        self.assertEqual(self.snapshot(role)[look.LOCAL]['training_id'], unfinished['training_id'])
        await peer.call('rpc_renwuzhi_start_makeup', 1, False)
        await peer.wait_for(lambda: '9588' in peer.props.get('buffs_data', {}).get('oc_buffs', {}))
        await peer.call('apply_quit_space')
        await self.land(peer, role, 74)
        self.assertEqual(self.base(role)['festival_coins'][1157], 1650)
        self.assertEqual(self.snapshot(role)['renwuzhi_fuben']['fuben_finish_times'], 1)
        self.assertEqual(self.snapshot(role)['renwuzhi_fuben']['fuben_enter_times'], 2)

        # All three score bands of meter 21 and all eight Mo Wen endings.
        # 42275 saves BEFORE task 42199, so replaying it must revisit 42202.
        async def run_path(point, expected, ending, score=1, final=42243):
            first = self.tw.get('renwuzhi_task_story_node', point)['save_point']
            await self.enter(peer, role, point, first)
            number = first
            while number:
                last = number
                number = await self.advance(peer, role, number, ending=ending, score=score, final=final)
            self.assertEqual(last, expected)
            await peer.call('apply_enter_space', 5, '', {})
            await self.land(peer, role, 5)

        async def stage(index):
            await peer.call('renwuzhi_task_get_stage_reward', 1, index)
            await peer.wait_for(lambda: index in peer.props[rw.TASK_ROOT]['stories'][1]['stage_reward'])

        await run_path(42216, 42240, 42218)
        await run_path(42216, 42228, 42219)
        for value, end, alternate in ((-1, 42244, 42225), (-2, 42257, 42229)):
            # A relog resumes from the stored save; keep the simulated combat clock monotonic.
            peer, role = await self.reconnect(peer, role)
            await run_path(42275, end, 42218, value)
            if value == -1:
                await stage(2)
                await run_path(42218, 42251, 42218, value, 42245)
            await run_path(42216, alternate, 42219, value)
        await stage(3)
        story = peer.props[rw.TASK_ROOT]['stories'][1]
        self.assertCountEqual(story['finish_task'], self.tw.get('renwuzhi_task_story', 1)['show_task'])
        self.assertEqual(set(story['stage_reward']), {1, 2, 3})
        self.assertEqual(rw._bag_count(self.snapshot(role), 500987), 11)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props[rw.TASK_ROOT]['stories'][1], story)
        for index in (1, 2, 3):
            await peer.call('renwuzhi_task_get_stage_reward', 1, index)
        self.assertEqual((await self.rpc(peer, 'renwuzhi_task_continue', 1, 0,
                                         back='renwuzhi_task_continue_back'))[0], rw.ERR_TASK_NO_CONTINUE)
        self.assertEqual(rw._bag_count(self.snapshot(role), 500987), 11)

    async def test_month_and_exchange(self):
        peer, role = await self.new_peer(0, level=129)
        pool = self.tw.get('renwuzhi_draw_card', 7)
        token, = pool['stuff']
        limit = dict(self.tw.get('renwuzhi_goods_price', token)['item_limit'])[7]
        await self.purchase(peer, role, limit + 50)
        await self.draw(peer, 'exchange_stuff', 7, {token: 1}, error=rw.ERR_DRAW_NOT_OPEN)
        await self.draw(peer, 'buy_stuff', False, {token: 1}, 7, error=rw.ERR_DRAW_NOT_OPEN)
        stamp = rw._ts(pool['start_time'])
        handler = self.routes.by_name['rpc_renwuzhi_draw_once'].handler
        with patch.dict(handler.__globals__, time=SimpleNamespace(time=lambda: stamp)):
            await self.draw(peer, 'exchange_stuff', 7, {token: limit})
            self.assertEqual(rw._bag_count(self.snapshot(role), token), limit)
            await self.draw(peer, 'exchange_stuff', 7, {token: 1}, error=rw.ERR_DRAW_EXCHANGE_LIMIT)
            for i in range(5):
                if peer.props[rw.DRAW_ROOT][1]['rarity_extra_reward_ls']:
                    await self.draw(peer, 'receive_rarity_extra_reward', 1)
                await self.draw(peer, 'ten_times', 1, {})
            monthly = self.snapshot(role)[rw.DRAW_ROOT][1]['monthly_rewards']
            reward = next(k for k in monthly if type(k) is int)
            self.assertEqual(self.tw.get('renwuzhi_base_card_reward', reward)['class_mainid'],
                             rw._monthly_period(self.tw, stamp)['reward_id'])
            self.assertEqual(monthly['draw_times'], 50)
            grant = await self.draw(peer, 'receive_monthly_baodi_reward', 1, reward, {})
            self.assertTrue(grant['random_reward'])
            await self.draw(peer, 'receive_monthly_baodi_reward', 1, reward, {},
                            error=rw.ERR_DRAW_REWARD_GOTTEN)
        saved = self.snapshot(role)
        await self.restart()
        peer, role = await self.resume(0)
        handler = self.routes.by_name['rpc_renwuzhi_draw_once'].handler
        with patch.dict(handler.__globals__, time=SimpleNamespace(time=lambda: stamp)):
            await self.draw(peer, 'exchange_stuff', 7, {token: 1}, error=rw.ERR_DRAW_EXCHANGE_LIMIT)
            await self.draw(peer, 'receive_monthly_baodi_reward', 1, reward, {},
                            error=rw.ERR_DRAW_REWARD_GOTTEN)
        self.assertEqual(self.snapshot(role)[rw.DRAW_ROOT], saved[rw.DRAW_ROOT])
        self.assertEqual(self.snapshot(role)[rw.CARDS_ROOT], saved[rw.CARDS_ROOT])

    async def test_growth_and_collection(self):
        from hjyy.services import p8_ziwei as zw, growth
        peer, role = await self.new_peer(0, level=129)
        await self.purchase(peer, role, 10)
        await self.draw(peer, 'ten_times', 1, {})
        cards = [key for key, _ in rw._iter_cards(peer.props[rw.CARDS_ROOT])]
        for index, cid in enumerate(cards[:3], 1):
            name = 'rpc_renwuzhi_card_plan_save'
            self.assertEqual(await self.rpc(peer, name, index, {cid: 1}, 0, back=name + '_back'), [0])
        name = 'rpc_renwuzhi_card_plan_switch'
        self.assertEqual(await self.rpc(peer, name, 1, back=name + '_back'), [0])

        amount, gold = zw.lvup_cost(self.tw, 0, 96)
        inner = self.tw.get('ziwei_break_inner_limit', 5)
        await self.grant(role, self.tw.get('ziwei_upgrade_cost', 1)['level_up_item'][0], amount)
        await self.grant(role, inner['level_up_item'][0], inner['level_up_item_num'][0])
        await self.edit(role, lambda s: s['base'].update(gold=gold + inner['level_up_bronze']))
        for action, args in (('upgrade', (96,)), ('break', ())):
            event, = await self.rpc(peer, 'rpc_ziwei_doushu_' + action, *args, back='ziwei_do_event')
            self.assertEqual(event['errcode'], 0)
        self.assertTrue(event['data']['inner_break'])
        self.assertEqual(set(peer.props[zw.ROOT]['level']), {f'{i}_2_0' for i in range(1, 5)})
        points = dict(self.tw.get('character_talent', 48)['equip_param'])
        await self.edit(role, lambda s: s['character'].update(ability_points=sum(points.values())))
        for action, args in (('add_ability_point', (points,)), ('unlock_talent', (48,)),
                             ('equip_talent', (1, 48))):
            event, = await self.rpc(peer, 'character_' + action, *args, back='rpc_character_event')
            self.assertEqual(event['error_code'], 0)
        self.assertEqual(peer.props['character']['talent'][1], 48)
        self.assertEqual(peer.props['character']['ability_points'], 0)

        key = await self.grant(role, 339138)
        self.assertEqual((await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back'))[1], 0)
        for name, args in (('title_equip_title', (0, b'2039')), ('title_add_equip_buff', (b'2039',))):
            event, = await self.rpc(peer, name, *args, back='title_do_event')
            self.assertEqual(event['errcode'], 0)
        await self.edit(role, lambda s: s['base'].update(gold=0))
        event, = await self.rpc(peer, 'achievement_get_reward', 1010101, back='achievement_do_event')
        self.assertEqual(event['errcode'], 0)

        cfg = self.tw.get('tianjige_scenery', 1)
        await self.arrive(peer, role, cfg['target_space'], cfg['target_position'])
        for _ in range(2):
            reply = await self.rpc(peer, 'tianjige_scenery_collect', 1, cfg['name'], 0, 0,
                                   back='rpc_tianjimilu_info_back')
            self.assertEqual(reply[1], 0)
        saved = self.snapshot(role)
        self.assertEqual(saved['tianjimilu']['collected_num'][6], cfg['record_count'])
        self.assertIn(1, saved['tianjimilu']['clues'])
        bonuses = growth.source_totals(saved, self.tw)
        for name in ('renwuzhi', 'renwuzhi_wear', 'ziwei'):
            self.assertTrue(bonuses[name])
        await self.restart()
        peer, role = await self.resume(0)
        recovered = self.snapshot(role)
        for root in (rw.CARDS_ROOT, zw.ROOT, 'character', 'tianjimilu', 'title', 'achievement'):
            self.assertEqual(saved[root], recovered[root], root)
        self.assertEqual(growth.source_totals(recovered, self.tw), bonuses)
        event, = await self.rpc(peer, 'achievement_get_reward', 1010101, back='achievement_do_event')
        self.assertNotEqual(event['errcode'], 0)
        self.assertEqual(self.base(role)['gold'], saved['base']['gold'])

    async def test_month_end_substitution_mail(self):
        peer, role = await self.new_peer(0, level=129)
        end = rw._ts(self.tw.get('renwuzhi_base_card_refresh', 64)['end_time'])
        ticket, cost = self.tw.get('renwuzhi_draw_card', 1)['hundred_lottery']
        await self.grant(role, ticket, 5 * cost)
        handler = self.routes.by_name['rpc_renwuzhi_draw_once'].handler
        selected = self.tw.get('renwuzhi_base_card_reward', 84)['option_reward']
        action = 'receive_monthly_baodi_reward'
        with patch.dict(handler.__globals__, time=SimpleNamespace(time=lambda: end)):
            for _ in range(5):
                await self.draw(peer, '100_times', 1)
                while peer.props[rw.DRAW_ROOT][1]['rarity_extra_reward_ls']:
                    await self.draw(peer, 'receive_rarity_extra_reward', 1)
            await self.draw(peer, action, 1, 84, {}, error=rw.ERR_DRAW_SELECT_REQUIRED)
            await self.draw(peer, action, 1, 84, {'selected_stuff': selected[-1][0]})
            await self.draw(peer, action, 1, 79, {})
            self.assertEqual(peer.props[rw.DRAW_ROOT][1]['monthly_rewards'][84]['received_times'], 1)
        await self.restart()
        peer, role = await self.resume(0)
        for _ in range(2):
            await self.draw(peer, action, 1, 84, {}, error=rw.ERR_DRAW_REWARD_ID_NOT_MET)
        source = " FROM character_emails WHERE source='renwuzhi_month'"
        self.assertEqual(await self.scalar('SELECT COUNT(*)' + source), 1)
        self.assertEqual(await self.scalar('SELECT template_no' + source), 3215)
        eid = await self.scalar('SELECT eid' + source)
        # 82 has one unselected option, 84 has one of two still outstanding.
        first, qty = selected[0]
        other, count = self.tw.get('renwuzhi_base_card_reward', 82)['option_reward'][0]
        self.assertEqual(other, first)
        qty += count
        before = rw._bag_count(self.snapshot(role), first)
        claim = 'rpc_email_receive_email_reward'
        self.assertEqual((await self.rpc(peer, claim, 3, eid, back=claim + '_back'))[0], 0)
        self.assertEqual(rw._bag_count(self.snapshot(role), first), before + qty)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(await self.scalar('SELECT COUNT(*)' + source), 1)
        self.assertEqual((await self.rpc(peer, claim, 3, eid, back=claim + '_back'))[0], 16003)
        self.assertEqual(rw._bag_count(self.snapshot(role), first), before + qty)

    async def test_shop_frame_replay_and_separate_purchase(self):
        peer, role = await self.new_peer(0, level=40)
        no = self.tw.get('renwuzhi_draw_card', 1)['stuff'][0]
        cost = self.tw.get('renwuzhi_goods_price', no)['num']
        await self.edit(role, lambda s: s['base'].update(diamond=cost * 2))
        order = (False, {no: 1}, 1)
        await self.draw(peer, 'buy_stuff', *order)
        self.assertEqual(self.base(role)['diamond'], cost)
        # A second dispatch of the exact frame still has sufficient currency.
        # The receipt, not an insufficient-funds failure, prevents a double debit.
        rpc = 'rpc_renwuzhi_draw_buy_stuff'
        await self.routes.by_name[rpc].handler(role.session, rpc, order)
        self.assertEqual((await self.read_event(peer, 'rpc_persona_drawcard_draw'))[0]['e_c'], 0)
        self.assertEqual(self.base(role)['diamond'], cost)
        self.assertEqual(rw._bag_count(self.snapshot(role), no), 1)
        await self.draw(peer, 'buy_stuff', *order)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.base(role)['diamond'], 0)
        self.assertEqual(rw._bag_count(self.snapshot(role), no), 2)
