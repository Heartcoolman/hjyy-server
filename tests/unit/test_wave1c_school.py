"""Run the positive-weight TW school starts through real task edits in a temporary world."""
import time
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_shop
from hjyy.services import battle_hits, chapter, chapter_rules as rules, cycled_tasks, shop, story_engine
from hjyy.services.task_items import BAG, item_entries
from hjyy.sync.schema import View
from tests.unit import test_p5_combat as arena


class School(arena.Arena):
    async def accept(self, first):
        tw = self.world.tw
        school, = tw.get('tasks', first)['school_no']
        loop = cycled_tasks.SCHOOL_LOOPS[school]
        self.tid = str(loop)
        sequences = cycled_tasks._sequences(tw, loop)
        sequence = next(s for s in sequences if any(
            n == first and weight > 0 for n, weight in zip(
                tw.get('loop_task_sequence', s)['random_task_base'],
                tw.get('loop_task_sequence', s)['appear_ratio'])))
        # Login reads an existing character, including school 10. Only the
        # random draw is fixed. There is no inventory or task progress yet.
        with patch.object(cycled_tasks.RANDOM, 'sample',
                          return_value=[sequence] + [s for s in sequences if s != sequence][:2]):
            self.player = await self.login(f'课业{first}', level=19, school=school)
        now = time.time()

        def start(state):
            entry = cycled_tasks.refresh_day(state, tw, now)
            self.assertIn(sequence, entry['random_list'])
            with patch.object(cycled_tasks.RANDOM, 'choices', return_value=[first]):
                self.assertEqual(cycled_tasks.start(state, tw, loop, sequence, now), (0, first))
            chapter.start_cycle(state, self.tid, first)

        await self.edit(self.player, start)

    async def place(self, scene, xyz):
        async with self.player.lock:
            await self.world.visits.story_transfer(self.player, scene, xyz, 0., 'school')
            self.world.visits.landed(self.player)
            await self.player.combat.tick(self.player)
            await self.world.flush_owner(self.player)

    async def npc(self, scene, no):
        point = story_engine.npc_points(self.world.tw, scene, no)[0]
        await self.place(scene, point)

    def task(self):
        return self.player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER).get(self.tid)

    async def request(self, name, *args, rejected=False):
        async with self.player.lock:
            result = await chapter.request_locked(self.world, self.player, name, self.tid.encode(), *args)
        if rejected:
            self.assertIsNotNone(result, name)
        else:
            self.assertIsNone(result, (name, self.task(), result))

    async def purchase(self, row):
        tw = self.world.tw
        npc = tw.get('npcs', row['seller_id'])
        parent, = [npc[k.replace('function', 'params')][0] for k, v in npc.items()
                   if k.startswith('button_') and k.endswith('_function') and v == 13]
        offers = []
        for no, count in zip(row['seller_stuff_no'], row['seller_stuff_num']):
            goods, = [r for r in tw.rows['npcshop_items'].values() if r['prop_equip_no'] == no
                      and tw.get('npcshop_sub_types', r['npcshop_np'])['npcshop_type'] == parent]
            offers.append((goods, count))
        price = sum(goods['price'] * count for goods, count in offers)
        await self.edit(self.player, lambda state: state['base'].update(gold=price))
        session = self.player.session
        session.last_trade_frame, session.trade_probe = 0, None
        session.frame_number = 1
        await imp_shop.trade(session, 'npcshop_buy', [offers[0][0]['goods_no'], offers[0][1]])
        self.assertEqual(session.reply.await_args.args[2], shop.FORBIDDEN)
        self.assertEqual(self.money(self.player)[0], price)
        await self.npc(row['seller_space_id'], row['seller_id'])
        await self.request('finish_task', rejected=True)
        for goods, count in offers:
            session.frame_number = session.last_trade_frame + 1
            gold = self.money(self.player)[0]
            await imp_shop.trade(session, 'npcshop_buy', [goods['goods_no'], count])
            self.assertEqual(session.reply.await_args.args[2], 0)
            self.assertEqual(self.money(self.player)[0], gold - goods['price'] * count)
            self.assertEqual(self.task()['seller_stuff_num'][goods['prop_equip_no']], count)

    async def fight(self, row):
        await self.place(row['special_monsters_world'], row['special_monsters_pos'][0][0])
        player = self.player
        mob, = player.view.private_monsters.values()
        self.assertIn(mob.guid, player.view.members)
        target = mob.entity.wire_id
        async with player.lock:
            now = time.time()
            while mob.body.died is None:
                self.assertLess(now, mob.body.expires)
                skill = player.combat.combo or 301
                seq = player.combat.last_tid + 1
                xyz = list(player.actor.body.position)
                begin = [0., xyz, b'', 0, target, b'', 0, 1, skill, seq, [], b'', []]
                self.assertIsNone(await player.combat.begin(self.world, player, begin, now))
                args = [seq + 1, [skill, skill * 100 + 1, xyz, 0., [[target]], target], {}]
                self.assertIsNone(await battle_hits.report(self.world, player, args, now))
                self.assertIsNone(player.combat.end(player, [skill, player.combat.combo or 0, seq + 1], now))
                now += .5
        self.assertEqual(self.task()[rules.KILLS], rules.quotas(row))

    async def step(self, row):
        tw = self.world.tw
        if row.get('talk_npc_no'):
            await self.request('talk_with_other_npc', rejected=True)
            await self.npc(row['find_space_no'], row['talk_npc_no'])
            await self.request('talk_with_other_npc')
        if row.get('seller_id'):
            await self.purchase(row)
        for goal in rules.requirements(tw, row):
            if goal == rules.ENTERED:
                xyz, scene = rules.destination(tw, row, goal)
                await self.place(scene, xyz)
                async with self.player.lock:
                    await chapter.check_trap_locked(self.world, self.player)
            elif goal == rules.KILLS:
                await self.fight(row)
            elif goal == rules.EVENT:
                await self.place(row['event_npc_world'], row['event_npc_pos'])
                await self.request('try_finish_task_event')
                await self.request('try_finish_task_event', rejected=True)
                for no in tw.get('npcs', row['event_npc_no']).get('get_item_no', ()):
                    self.assertTrue(any(stack['No'] == no for _, stack in item_entries(self.state(self.player)[BAG])))
            elif goal == rules.DIALOG:
                await self.npc(row['task_npc_world'], row['finish_npc_no'])
                await self.request('finish_npc_dialog')
            elif goal == rules.HAND_IN:
                await self.npc(row['receiver_space_id'], row['receiver_id'])
                await self.request('finish_task', rejected=True)
                need = self.task().get('normal_stuffs_num_need', {})
                selected = {iid: dict(No=s['No'], count=need[s['No']])
                            for iid, s in item_entries(self.state(self.player)[BAG]) if s['No'] in need}
                await self.request('task_finish_hand_in_npc', selected)
                await self.request('task_finish_hand_in_npc', selected, rejected=True)
            elif goal == rules.CUTSCENE:
                await self.request('finish_task_animation')
            elif goal == rules.DEBATE:
                await self.npc(row['ques_npc_spaceno'], row['ques_npc_no'])
                answers = {2290: {16: 2, 17: 1, 18: 1, 19: 1},
                           2294: {22: 1, 23: 1, 24: 1, 25: 1, 26: 1}}
                await self.request('finish_task_debate', [-1], answers[row['no']], [])
            else:
                self.fail((row['no'], goal))
        if row.get('finish_npc_no'):
            await self.npc(row['task_npc_world'], row['finish_npc_no'])
        await self.request('finish_task')

    async def test_all_23_school_starts(self):
        starts = (3025, 3030, 2304, 2288, 2292, 2296, 2307, 2310, 21315, 21318, 21321,
                  21866, 21869, 21872, 25860, 25863, 25866, 80299, 80302, 80305,
                  95054, 95057, 95060)
        for first in starts:
            with self.subTest(first=first):
                await self.accept(first)
                number = first
                while number:
                    self.assertEqual(self.task()['No'], number)
                    row = self.world.tw.get('tasks', number)
                    await self.step(row)
                    number = next(iter(row.get('post_task', ())), None)
                state = self.state(self.player)
                entry = state['cycled_tasks_data'][self.tid]
                self.assertEqual(entry['total_cnt'], 1)
                self.assertEqual(self.task()['cycle_number'], 2)
                self.assertEqual(self.task()['No'], entry['ring_task_no'])
                sequence = self.world.tw.get('loop_task_sequence', entry['random_result'])
                self.assertIn(self.task()['No'], sequence['random_task_base'])
                self.assertFalse(list(item_entries(state[BAG])))
                self.assertNotIn(first, state[chapter.FINISHED])
