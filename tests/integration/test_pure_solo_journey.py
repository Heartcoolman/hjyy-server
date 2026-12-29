"""TW 63.1.1.79 server-only draft. Pure Shaolin journey through chapter two."""
from dataclasses import replace
from datetime import timedelta
import json
import math

from hjyy.services import chapter_rules as rules
from hjyy.services import (cycled_tasks, day_play, equip_upgrade, equipment, fuyuan,
                           life_skills, piaomiaolu, shop, signin, story_engine, welfare)
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.equipment import BAG as GEAR
from hjyy.sync.equipment import WORN
from tests.integration.pure_solo import MONDAY, WALLET, ShaolinJourney


class PureSolo(ShaolinJourney):
    def worn(self):
        return {self.tw.get('equips', item['No'])['subtype']: item['No']
                for _, item in equipment.iter_items(self.props[WORN])}

    async def improve(self):
        # Keep the stronger prologue staff, cap and robe. Fill empty slots with school rewards.
        for no in (103272, 104272):
            await self.equip(no)
        for _, item in list(item_entries(self.props[GEAR])):
            if self.tw.get('equips', item['No'])['subtype'] not in self.worn():
                await self.equip(item['No'])
        self.assertEqual(set(self.worn()), set(range(1, 13)))
        for no in (3391049, 339010):
            key, = [k for k, v in item_entries(self.props[NORMAL_BAG]) if v['No'] == no]
            await self.rpc('rpc_use_stuff', key)
            tid = str(self.tw.get('stuff_items', no)['tittle_id'])
            self.assertEqual(self.peer.expect_rpc('title_do_event')[0]['data']['tid'], tid.encode())
            reply, = await self.rpc('title_equip_title', 0, tid, back='title_do_event')
            self.assertEqual(reply['errcode'], 0)
        for aid in (2010101, 2010103):
            self.assertTrue(self.props['achievement']['achievements'][str(aid)]['finish'])
            reply, = await self.rpc('achievement_get_reward', aid, back='achievement_do_event')
            self.assertEqual(reply['errcode'], 0)

        self.skills = [self.tw.get('skill_panel', (2, slot))['default_skill'] for slot in range(1, 5)]
        gold = self.props['base']['gold']
        result = await self.rpc('skill_quick_enhance', self.skills, back='rpc_skill_manager')
        self.assertEqual(result, [b'quick_enhance_all', 0, {'skills': dict.fromkeys(self.skills, 9)}])
        self.assertLess(self.props['base']['gold'], gold)

    async def harvest(self, serial, times=1):
        # Positive serials are interactPointStuff. Negative ones address interactSpStuffDetail.
        row, comp, action, cooldown = life_skills._point(self.tw, 5, serial)
        await self.walk(row['position'])

        def find():
            return next((eid for kind, eid, f in self.peer.scene_objects.values()
                         if kind == b'InteractComEntity' and f.get('com_serial_id') == abs(serial)), None)

        await self.peer.wait_for(find, desc=f'Jiangnan node {serial}')
        wire = find()
        for index in range(times):
            if index:
                self.now = math.ceil(self.now + cooldown)
            start = await self.rpc('rpc_interactcom_collect', wire, '-1', back='rpc_interactcom_collect_back')
            self.assertEqual(start, [0])
            self.now += action['duration'] + .01
            end = await self.rpc('rpc_ahead_finish_collect', wire, back='rpc_interactcom_finish_collect_back')
            self.assertEqual(end, [0])
        no, amount = comp['stuff_no']
        self.assertGreaterEqual(self.count(no, 'identity_stuffs_data'), amount * times)

    def count(self, no, bag=NORMAL_BAG):
        return sum(v['wc'] for _, v in item_entries(self.props[bag]) if v['No'] == no)

    async def field(self):
        spawn = self.tw.get('spaces.s5.reservation', 11)
        await self.visit(5, spawn['position'])
        await self.walk(spawn['position'])
        template, = spawn['monsters_No']
        await self.peer.wait_for(lambda: len(self.peer.group(template)) == spawn['monster_num'][0])
        mob = next(m for m in self.server.world.monsters.values()
                   if m.guid in self.peer.scene_objects and m.template == template)
        self.assertTrue(self.peer.scene_objects[mob.guid][2]['base']['from_reservation'])
        self.assertNotIn('related_drop_num', self.tw.get('monsters', template))
        before = self.saved()[0]
        await self.fight(mob)
        self.assertEqual(self.saved()[0], before)
        self.now += spawn['refresh_time'] + 1
        await self.peer.wait_for(lambda: mob.guid not in self.peer.scene_objects
                                 and len(self.peer.group(template)) == spawn['monster_num'][0],
                                 desc='public respawn')

        for kind, skill in ((0, 1), (0, 2), (0, 3), (1, 3)):
            result = await self.rpc('interact_com_learn_skill', kind, skill, 1,
                                    back='interact_com_learn_skill_back')
            self.assertEqual(result[0], 0)
        await self.harvest(-1725)
        await self.harvest(100191, times=self.tw.get('com_collect_skill', '1_1')['exp'])
        self.assertEqual(self.props['interactcom_skill']['collect_skill'][1][0], 2)
        self.assertEqual(self.saved()[0]['exp'], before['exp'])
        for serial in (100224, 100225, 100226):
            await self.harvest(serial)
        # ScenePhotoService.upload_secne_photo:82. Local reference, no file upload.
        view = self.tw.get('tianjige_scenery', 20)
        await self.walk(view['target_position'])
        result = await self.rpc('tianjige_scenery_collect', view['id'], view['name'], 0, 0,
                                back='rpc_tianjimilu_info_back')
        self.assertEqual(result[1], 0)
        self.assertIn(view['id'], self.props['tianjimilu']['scenery'])

    async def workshop(self):
        self.assertEqual((await self.rpc('npcshop_buy', 197, 1, back='rpc_npcshop'))[1], 0)
        self.assertEqual(self.count(self.tw.get('npcshop_items', 197)['prop_equip_no']), 1)
        price = self.tw.get('chamber_items', 307001)['price']
        result = await self.rpc('chamber_buy', 307001, 1, price, back='chamber_event')
        self.assertEqual(result[1], 0)

        # 3011 破旧的药锄. Real ingredients, no starter furnace or recipe scroll supplied.
        recipe = self.tw.get('com_formula', 3011)

        def held(n):
            return self.count(n) + self.count(n, 'identity_stuffs_data')

        missing = [n for n, qty in zip(recipe['stuff_id_list'], recipe['stuff_num_list'], strict=True)
                   if held(n) < qty]
        self.assertEqual(missing, [341001])
        scroll = self.tw.get('recipe_to_stuff_no', 3011)['stuff_no']
        furnace = self.tw.get('life_skills_use_to_stuff', self.tw.get('life_skills_create_to_use', 5)['use_no'])
        self.assertEqual((held(scroll), held(furnace['stuff_no'])), (0, 0))
        self.assertNotIn(3011, self.props['interactcom_skill'].get('compose_formula_id_lst', ()))
        before = self.saved()
        reply = await self.rpc('rpc_formula_synthetic', 5, 3011, '-1', back='rpc_stuff_operation_back')
        self.assertEqual(reply, [13, shop.FORBIDDEN, {}])
        self.assertEqual(self.saved(), before)
        self.missing = [scroll, furnace['stuff_no'], *missing]

    async def day(self, index):
        boundary = MONDAY + timedelta(days=index)
        if index:
            self.assertLess(self.now, boundary.timestamp() - 1)
            self.now = boundary.timestamp() - 1
            self.assertEqual(day_play.game_day(self.tw, self.now), boundary.date() - timedelta(days=1))
            reply, = await self.rpc('signin_signin', back='signin_do_event')
            self.assertEqual(reply['errcode'], signin.HAS_SIGNIN)
            self.now += 1
        self.assertEqual(day_play.game_day(self.tw, self.now), boundary.date())
        reply, = await self.rpc('signin_signin', back='signin_do_event')
        self.assertEqual(reply['errcode'], 0)
        if index + 1 in {r['day_num'] for r in self.tw.rows['signin_week'].values()}:
            reply, = await self.rpc('signin_week_reward', back='signin_do_event')
            self.assertEqual(reply['errcode'], 0)

        # OnlineGift uses minutes since midnight/login, independently of the 05:00 reset.
        for no, row in sorted(self.tw.rows['online_gifts'].items()):
            self.now = max(self.now, boundary.timestamp() + row['online_time'] * 60)
            reply = await self.rpc('online_gift_fetch', no, back='rpc_online_gift')
            self.assertEqual(reply[1], 0, (index, no))
            self.gifts += 1
        loop = cycled_tasks.SCHOOL_LOOPS[2]
        pick = self.props['cycled_tasks_data'][str(loop)]['random_list'][0]
        start = await self.rpc('start_to_play_cycled_task', loop, pick, back='start_to_play_back')
        self.assertEqual(start, [False, cycled_tasks.OPEN_LEVEL])
        self.assertNotIn(str(loop), self.tasks)
        self.assertEqual(day_play.liveness(self.props), 0)
        claim = await self.rpc('rpc_dayplay_receive_reward', 1, back='rpc_dayplay_receive_reward_back')
        self.assertEqual(claim, [day_play.NOT_REWARD, 1])

    async def open_money_bags(self):
        for no in (501005, 502006, 502002):
            self.assertGreater(self.count(no), 0)
            for key, item in list(item_entries(self.props[NORMAL_BAG])):
                if item['No'] == no:
                    reply = await self.rpc('rpc_use_stuff_multi', key, item['wc'], back='rpc_stuff_operation_back')
                    self.assertEqual(reply, [1, 0, {'No': no}])
            self.assertEqual(self.count(no), 0)

    async def limits(self):
        base = self.props['base']
        self.assertEqual((base['level'], base['exp'], base['potential_point'][0]), (9, 3600, 0))
        self.assertEqual(self.active()[1], 6002)
        self.assertEqual(self.tw.get('tasks', 6020)['post_task'], (6002, 2730))
        self.assertNotIn(6002, self.props['tasks_finish_map'])
        needed = self.tw.get('tasks', 2730)['open_level']
        self.assertEqual(self.tw.level_start(needed) - base['exp'], 1900)
        potential_level = next(n for n in range(1, 21)
                               if self.tw.get('avatar_attrs', f'2_{n}_0').get('ATTR_POINT'))
        self.assertEqual(potential_level, 20)
        self.assertGreater(self.count(302003), 0)
        self.assertGreater(self.count(304001), 0)
        weapon = next(k for k, v in equipment.iter_items(self.props[WORN]) if v['No'] == 101272)
        before = self.saved()
        for rpc, args in (('rpc_enhance_equip', (weapon, 302003, 1)),
                          ('rpc_refine_equip', (weapon, 1, -1, [], 0))):
            reply = await self.rpc(rpc, *args, back=rpc + '_back')
            self.assertEqual(reply[:2], [equip_upgrade.FAILED, equip_upgrade.LEVEL])
        first_gift = min(self.tw.rows['level_gift_conf'].values(), key=lambda r: r['lv'])
        reply = await self.rpc('get_level_gift_bag', first_gift['id'], back='rpc_get_level_gift')
        self.assertEqual(reply[0], welfare.ERROR_LEVEL_GIFT_LEVEL_NOT_ENOUGH)
        self.assertEqual(self.saved(), before)
        loop = self.tw.get('loop_task', cycled_tasks.SCHOOL_LOOPS[2])
        levels = {'2730': needed, 'potential': potential_level,
                  'school': self.tw.get('play_index', loop['loop_task_relate_gameplay'])['open_level'],
                  'gift': first_gift['lv'], 'divination': fuyuan.level_required(self.tw),
                  'piaomiaolu': piaomiaolu.load_rules(self.tw).open_level,
                  'jifeng': self.tw.get('play_index', 274)['open_level'],
                  'armory': self.tw.get('bingqiku', 1)['open_level']}
        for rule in (2, 4, 6, 12, 125, 146):
            row = self.tw.get('gameplay_opening_rule', rule)
            levels[row['open_description']] = row['level']
        self.assertTrue(all(n > base['level'] for n in levels.values()))
        return levels

    async def buy_supplies(self, tid, row):
        # loop_task_sequence.random_task_base2 -> tasks.normal_stuffs_by_level.
        # Pay the chamber_items price, then submit the actual inventory IDs.
        materials = cycled_tasks.supply_materials(self.tw, row, self.experience()[0])
        stacks = {}
        for no, count in materials.items():
            price = self.tw.get('chamber_items', no)['price']
            gold = self.props['base']['gold']
            held = self.count(no)
            reply = await self.rpc('chamber_buy', no, count, price, back='chamber_event')
            self.assertEqual(reply[1], 0, reply)
            self.assertEqual(self.props['base']['gold'], gold - price * count)
            self.assertEqual(self.count(no), held + count)
            for iid, item in item_entries(self.props[NORMAL_BAG]):
                if count and item['No'] == no:
                    take = min(count, item['wc'])
                    stacks[iid] = {'No': no, 'count': take}
                    count -= take
            self.assertEqual(count, 0)
        pos = story_engine.npc_points(self.tw, row['receiver_space_id'], row['receiver_id'])[0]
        await self.walk(pos)
        before = {no: self.count(no) for no in materials}
        await self.rpc('task_finish_hand_in_npc', tid, stacks)
        for no, count in materials.items():
            self.assertEqual(self.count(no), before[no] - count)

    async def school_ring(self, tid):
        steps = []
        ring = self.tasks[tid]['cycle_number']
        while self.tasks.get(tid, {}).get('cycle_number') == ring:
            no = self.tasks[tid]['No']
            row = self.tw.get('tasks', no)
            self.assertNotIn(no, steps)
            if steps:
                self.assertIn(no, self.tw.get('tasks', steps[-1])['post_task'])
            steps.append(no)
            for key in rules.requirements(self.tw, row):
                if not self.tasks[tid].get(key):
                    if key == rules.HAND_IN and cycled_tasks.is_school_supply(self.tw, row):
                        await self.buy_supplies(tid, row)
                    else:
                        await self.objective(tid, row, key)
                    self.assertTrue(self.tasks[tid].get(key), (no, key))
            if row.get('finish_npc_no'):
                points = story_engine.npc_points(self.tw, row['task_npc_world'], row['finish_npc_no'])
                await self.walk(points[0])
            ack = await self.rpc('finish_task', tid, back='finish_task_back')
            self.assertEqual(ack, [True, 0, {'task_no': no}, tid.encode()], no)
        return steps

    async def school_day(self):
        # task_service:1173 and master_task:92. If no household chores
        # (difficulty 2) are offered, log in on the next game day.
        loop = cycled_tasks.SCHOOL_LOOPS[2]
        config = self.tw.get('loop_task', loop)
        tid = str(loop)
        for offset in range(21):
            choices = self.props['cycled_tasks_data'][tid]['random_list']
            self.assertEqual(len(choices), config['task_num1'])
            pick = next((k for k in choices if self.tw.get('loop_task_sequence', k)['difficulty'] == 2), None)
            if pick is not None:
                break
            await self.stop()
            self.now += timedelta(days=1).total_seconds()
            await self.boot()
            self.assertEqual(self.experience(), (19, 28700))
        else:
            self.fail('No household chores offered in three weeks')
        sequence = self.tw.get('loop_task_sequence', pick)
        reward = self.tw.get('rewards', sequence['additional_reward_no'])
        reply = await self.rpc('start_to_play_cycled_task', loop, pick, back='start_to_play_back')
        self.assertEqual(reply, [True, 0])
        await self.rpc('try_transfer_to_task_inst', tid)
        await self.arrive()
        await self.rpc('loading_completed', {})
        self.assertEqual(self.peer.raw.map_no, config['npc_space'])
        rings = []
        for index in range(1, config['loop_num_in_each_round'] + 1):
            self.assertEqual(self.tasks[tid]['cycle_number'], index)
            pool = 'random_task_base2' if index == config['task_school_sure'] else 'random_task_base'
            self.assertIn(self.tasks[tid]['No'], sequence[pool])
            rings.append(await self.school_ring(tid))
            self.assertEqual(self.props['cycled_tasks_data'][tid]['total_cnt'], index)
            self.assertEqual(self.props['school_play']['gongxun'], index * reward['school_gongxun'])
            self.assertEqual(day_play.liveness(self.props), index)
        self.assertEqual(self.peer.expect_rpc('cycled_task_round_finish'), [tid.encode(), rings[-1][-1]])
        return rings, offset

    async def test_no_automatic_offers(self):
        self.config = replace(self.config, auto_chapter=False)
        await self.boot(create=True)
        self.assertFalse(self.tasks)
        self.assertFalse(self.props['tasks_finish_map'])
        await self.stop()

    async def test_journey(self):
        await self.boot(create=True)
        base = self.props['base']
        self.assertEqual((self.peer.raw.map_no, base['school'], base['level'], base['exp']), (74, 2, 1, 0))
        self.assertFalse(self.props['tasks_finish_map'])
        self.assertFalse(getattr(self.server.world, 'banquet_trial', None))
        initial_score = self.props['attr']['XIUWEI']
        self.assertEqual([base.get(k, 0) for k in WALLET], [0, 0, 0, 0])
        self.gifts = 0
        await self.opening()
        await self.improve()
        await self.field()
        await self.workshop()
        for index in range(7):
            await self.day(index)
            if index == 2:
                await self.restart()
        self.assertEqual(self.props['signin']['week_has_reward'], 3)
        self.assertEqual(self.gifts, 35)
        signin_days = len(self.props['signin']['signin_tag'])
        self.assertEqual(signin_days, 7)
        await self.open_money_bags()
        levels = await self.limits()
        totals = self.saved()[0]
        # 93,958 story + 10,000 achievements + 980,000 bags, less 3,016 skill costs,
        # 4,000 life skills and 11,000 for the NPC purchase and copper ingot.
        self.assertEqual([totals[k] for k in WALLET], [1065942, 7000, 0, 0])
        skills = {n: self.props['skills'][n]['_level'] for n in self.skills}
        self.assertEqual(skills, dict.fromkeys(self.skills, 9))
        self.assertGreater(self.props['attr']['XIUWEI'], initial_score)
        await self.mingge(1, 178)
        await self.restart()
        second = []
        while self.tasks:
            tid, no = self.active()
            self.assertEqual(self.tw.get('tasks', no)['chapter_no'], 2)
            self.assertNotIn(no, self.completed)
            await self.finish(tid)
            second.append(no)
        self.assertEqual(second[:3], [2730, 2877, 2899])
        self.assertEqual((len(second), second[-1]), (79, 2873), second)
        self.assertEqual(self.experience(), (19, 28700))
        self.assertEqual(set(self.completed), set(self.props['tasks_finish_map']))
        self.assertEqual(self.tw.get('tasks', second[-1])['post_task'], (2874,))
        gate = self.tw.get('tasks', 2874)
        self.assertEqual(gate['open_level'], 24)
        self.assertEqual(self.experience()[0], levels['school'])
        weekly_rewards = self.props['signin']['week_has_reward']
        school, wait_days = await self.school_day()
        self.assertEqual(self.experience(), (19, 28700))
        score = self.props['attr']['XIUWEI']
        merit = self.props['school_play']['gongxun']
        await self.restart()
        self.assertEqual(self.props['attr']['XIUWEI'], score)
        self.assertEqual(self.props['school_play']['gongxun'], merit)
        self.assertFalse(self.tasks)
        self.assertEqual(self.props['cycled_tasks_data']['7']['total_cnt'], 5)
        self.assertEqual(day_play.liveness(self.props), 5)
        totals = self.saved()[0]
        self.assertEqual([totals[k] for k in ('silver', 'free_diamond', 'diamond', 'com_token', 'bound_diamond')],
                         [7000, 0, 0, 0, 0])
        await self.stop()
        # Real equipment rolls and hit counts vary. Keep the actual score in the run output.
        report = {
            'status': 'server-only draft', 'days': signin_days + wait_days, 'signin_days': signin_days,
            'online_gifts': self.gifts, 'weekly_rewards': weekly_rewards,
            **totals, 'xiuwei': self.props['attr']['XIUWEI'], 'equipped': self.worn(),
            'skills': {self.basic: self.props['skills'][self.basic]['_level'], **skills},
            'main': self.completed, 'boss_casts': self.boss_hits,
            'titles': sorted(self.props['title']['title']), 'scenery': list(self.props['tianjimilu']['scenery']),
            'collected': {n: self.count(n, 'identity_stuffs_data') for n in (904001, 905001, 906001)},
            'craft_3011_missing': self.missing, 'liveness': day_play.liveness(self.props),
            'chapter_two': second, 'total_completed': len(self.props['tasks_finish_map']),
            'mingge': 178, 'school_rings': school, 'school_merit': merit,
            'next_task': gate['no'], 'next_name': gate['task_name'], 'next_level': gate['open_level'],
            'exp_needed': self.tw.level_start(gate['open_level']) - totals['exp'],
            'required_levels': levels, 'exp_to_20': self.tw.level_start(20) - totals['exp'],
            'verified': ['装备穿戴', '称号', '成就', '技能升级', '采集', '风景', '商会', '签到',
                         '在线礼物', '侠义豪杰', '脸谱穿戴', '二章抉择', '少林课业', '活跃度'],
            'cold_restart': True,
        }
        print(json.dumps(report, ensure_ascii=False))
