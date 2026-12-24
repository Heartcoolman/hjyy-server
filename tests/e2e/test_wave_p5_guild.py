"""帮派 ring settlement and 打坐 rewards on a disposable loopback server.

server-only draft: no real client has run this. Kill counters are credited with
chapter.on_kill (the combat path's own function) after checking that the ring's
monsters spawned; every other objective goes through the client RPCs.
"""
from dataclasses import replace
from datetime import datetime
import time
from types import MappingProxyType
from unittest import mock
from uuid import uuid4

from hjyy.services import chapter, draft_policy, guild, guild_sit, story_engine, story_monsters
from hjyy.services.task_items import item_entries
from hjyy.sync.schema import View
from . import test_wave_p4 as p4  # A module import: its tests are not rerun here.
from .world_case import WorldCase

GUILD_SPACE = 10001
TID = b'5'


class GuildRewards(WorldCase):
    share = False
    request = p4.WaveP4.request
    ready = p4.WaveP4.ready

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def change(self, player, mutate):
        def apply(state):
            mutate(state)
            return b'test'

        async with player.lock:
            receipt = await self.world.change_locked(player, uuid4().hex, apply)
            await self.server.db.delivered(receipt)

    def saved(self, player, name):
        return player.actor.properties.snapshot_root(name, View.STORE)

    def owned(self, player, number):
        return sum(item['wrap_count'] for _, item in item_entries(self.saved(player, 'normal_stuffs_data'))
                   if item['No'] == number)

    async def assets(self):
        def read(db):
            return [tuple(row) for row in db.execute(
                'SELECT found,prosperity,xiulian_score FROM guild_assets')]

        rows = await self.server.db.chat(read)
        return rows[0] if rows else (0, 0, 0)

    def wallet(self, player):
        base = self.saved(player, 'base')
        return {key: base.get(key, 0) for key in (
            'gold', 'silver', 'black_coin', 'guild_dkp', 'guild_building_score')}

    async def founded(self, client, number=1):
        player = await self.ready(client, number)
        await self.change(player, lambda state: state['base'].update(gold=1_000_000))
        result = await self.request(client, 'rpc_guild_create_guild', name='青雲',
                                    intro='同道相助', force_id=4, gold_num=1_000_000)
        self.assertEqual(result['rpc_guild_create_guild_back'][0], guild.OK)
        return player

    async def arrive(self, client, player):
        await client.send(client.movement(*client.xyz, yaw=client.yaw, speed=0))
        await self.request(client)
        self.assertFalse(player.pending)

    async def go(self, client, player, scene, position):
        if player.actor.body.spaceno != scene:
            if scene == GUILD_SPACE:
                gid = self.saved(player, 'guild')['gid']
                await self.request(client, 'apply_enter_space', GUILD_SPACE, gid, {})
            else:
                async with player.lock:
                    await self.world.visits.story_transfer(player, scene, position, 0.0, 'test')
                await self.request(client)
            await self.arrive(client, player)
        async with player.lock:
            await self.world.transform_locked(player, position, client.yaw, source='test')
        await self.request(client)

    async def at_npc(self, client, player, scene, number):
        await self.go(client, player, scene, story_engine.npc_points(self.world.tw, scene, number)[0])

    def step(self, player):
        item = self.saved(player, 'tasks_data').get('5')
        return item and item['No']

    async def take_ring(self, client, player):
        await self.at_npc(client, player, GUILD_SPACE, 10002)
        replies = await self.request(client, 'start_to_play_cycled_task', 5, -1)
        self.assertEqual(replies['start_to_play_back'], [True, 0])
        return self.step(player)

    async def meet(self, client, player):
        """Meet the objective of the running step without submitting it."""
        tw, number = self.world.tw, self.step(player)
        row = tw.get('tasks', number)
        if row.get('talk_npc_no'):
            await self.at_npc(client, player, row['find_space_no'], row['talk_npc_no'])
            await self.request(client, 'talk_with_other_npc', TID)
            self.assertTrue(self.saved(player, 'tasks_data')['5']['has_talk_with_other_npc'])
        elif row.get('event_npc_no'):
            await self.go(client, player, row['event_npc_world'], row['event_npc_pos'])
            replies = await self.request(client, 'try_finish_task_event', TID)
            self.assertEqual(replies['finish_task_event_back'][:2], [True, 0])
        elif row.get('kill_special_monsters_no'):
            scene = row['special_monsters_world']
            await self.go(client, player, scene, row['special_monsters_pos'][0][0])
            async with player.lock:
                story_monsters.reconcile(self.world, player)
            spawned = [mob for key, mob in player.view.private_monsters.items() if key[0] == '5']
            self.assertEqual(len(spawned), sum(row['kill_special_monsters_num']), number)
            self.assertTrue(all(story_monsters.can_credit(player, m, time.time()) for m in spawned))

            def kill(state):
                for mob in spawned:
                    self.assertTrue(chapter.on_kill(state, tw, mob.template, task_id='5',
                                                    scene=scene))

            await self.change(player, kill)
        if row.get('normal_stuffs_no'):
            task = self.saved(player, 'tasks_data')['5']
            (item, count), = task['normal_stuffs_num_need'].items()
            self.assertIn((item, count), ((315001, 3), (316002, 3)))
            self.assertEqual(task['normal_stuffs_num'], {item: 0})
            await self.change(player, lambda s: self.world.normal_items.grant(s, item, count))
            self.assertEqual(self.saved(player, 'tasks_data')['5']['normal_stuffs_num'],
                             {item: count})
            await self.at_npc(client, player, row['receiver_space_id'], row['receiver_id'])
            stuffs = {key: {'No': item, 'count': count}
                      for key, value in item_entries(self.saved(player, 'normal_stuffs_data'))
                      if value['No'] == item}
            await self.request(client, 'task_finish_hand_in_npc', TID, stuffs)
            self.assertTrue(self.saved(player, 'tasks_data')['5']['finish_hand_in_npc'])
            self.assertEqual(self.owned(player, item), 0)
        if row.get('finish_npc_no'):
            await self.at_npc(client, player, row['task_npc_world'], row['finish_npc_no'])

    async def submit(self, client):
        return await self.request(client, 'finish_task', TID)

    async def fill_bag(self, player):
        def fill(state):
            bag = state['normal_stuffs_data']
            used = {item['index'] for _, item in item_entries(bag)}
            for index in range(1, bag['capacity'] + 1):
                if index not in used:
                    bag[uuid4().hex[:24]] = dict(No=315007, wrap_count=1, index=index)

        await self.change(player, fill)

    async def test_full_round_pays_every_step_once_and_rolls_back_a_full_bag(self):
        await self.start()
        async with self.client() as client:
            player = await self.founded(client)
            self.assertEqual(await self.take_ring(client, player), 11023)
            # Finishing before the server saw the talk changes nothing.
            refused = await self.submit(client)
            self.assertFalse(refused['finish_task_back'][0])
            await self.meet(client, player)

            await self.fill_bag(player)
            before = self.wallet(player), await self.assets()
            refused = await self.submit(client)
            self.assertEqual(refused['finish_task_back'][:2], [False, 119])
            self.assertEqual((self.wallet(player), await self.assets()), before)
            self.assertEqual(self.step(player), 11023)

            def clear(state):
                bag = state['normal_stuffs_data']
                for key, item in list(item_entries(bag)):
                    if item['No'] == 315007:
                        del bag[key]

            await self.change(player, clear)
            paid = await self.submit(client)
            self.assertEqual(paid['finish_task_back'], [True, 0, {'task_no': 11023}, TID])
            self.assertEqual(self.step(player), 11024)
            self.assertEqual(self.wallet(player), dict(
                gold=6000, silver=20, black_coin=0, guild_dkp=115, guild_building_score=0))
            self.assertEqual(await self.assets(), (10000, 0, 0))
            self.assertEqual(self.owned(player, 3118022), 1)

            # Abandoning inside a chain resumes it; the paid step is not offered again.
            await self.request(client, 'abandon_task', TID)
            self.assertIsNone(self.step(player))
            self.assertEqual(await self.take_ring(client, player), 11024)

            steps = [11023]
            while True:
                number = self.step(player) or await self.take_ring(client, player)
                await self.meet(client, player)
                if number == 11037:
                    break
                paid = await self.submit(client)
                self.assertTrue(paid['finish_task_back'][0], number)
                self.assertNotIn('cycled_task_round_finish', paid)
                steps.append(number)
                self.assertLess(len(steps), 10)

        # The accepted last step and its hand-in survive a relogin.
        await self.wait_empty()
        async with self.client() as client:
            player = await self.enter(client)
            await self.request(client)
            self.assertEqual(self.step(player), 11037)
            self.assertTrue(self.saved(player, 'tasks_data')['5']['finish_hand_in_npc'])
            await self.at_npc(client, player, GUILD_SPACE, 10002)
            paid = await self.submit(client)
            self.assertTrue(paid['finish_task_back'][0])
            self.assertEqual(paid['cycled_task_round_finish'], [TID, 11037])
            self.assertEqual(steps[:4], [11023, 11024, 11025, 11008])
            self.assertTrue(set(steps[4:6]) <= set(range(11010, 11015)))
            self.assertEqual(steps[6:], [11035, 11036])
            self.assertEqual(self.wallet(player), dict(
                gold=8 * 6000 + 30000, silver=8 * 20 + 200, black_coin=0,
                guild_dkp=9 * 115, guild_building_score=0))
            self.assertEqual(await self.assets(), (90000, 0, 0))
            self.assertEqual(self.owned(player, 3118022), 9)
            entry = self.saved(player, 'cycled_tasks_data')['5']
            self.assertEqual((entry['total_cnt'], entry['ring_task_no']), (5, 0))
            self.assertEqual(self.saved(player, 'day_play')['play_times'][3], 5)

            await self.submit(client)
            await self.at_npc(client, player, GUILD_SPACE, 10002)
            replies = await self.request(client, 'start_to_play_cycled_task', 5, -1)
            self.assertFalse(replies['start_to_play_back'][0])
            self.assertEqual(self.wallet(player)['guild_dkp'], 9 * 115)

    async def test_meditation_pays_each_gap_and_the_tenth_adds_the_bound_chest(self):
        await self.start()
        async with self.client() as client:
            player = await self.founded(client)
            await self.go(client, player, GUILD_SPACE, (48.65, -2.14, 203.55))
            now = [datetime.now(guild_sit.TW).replace(
                hour=19, minute=15, second=0, microsecond=0).timestamp()]
            guild_sit.hall(self.world).clock = lambda: now[0]
            self.assertEqual((await self.request(client, 'rpc_guild_sit_get_pos'))
                             ['rpc_guild_sit_get_pos_back'][1], 0)
            self.assertEqual((await self.request(client, 'rpc_guild_sit_on'))
                             ['rpc_guild_sit_on_back'][1], 0)
            wallet = self.wallet(player)

            async def tick(seconds=30):
                now[0] += seconds
                await guild_sit.expire(self.world)
                return await self.request(client)

            def paid():
                return self.saved(player, 'guild').get('guild_sit_rewards', {})

            self.assertNotIn('rpc_guild_sit_receive_reward', await tick(29))
            self.assertEqual(paid(), {})
            self.assertEqual((await tick(1))['rpc_guild_sit_receive_reward'], [])
            self.assertEqual(paid(), {'230094': 1})
            self.assertEqual(await self.assets(), (540, 2, 0))
            await guild_sit.expire(self.world)
            self.assertEqual(paid(), {'230094': 1})

            policy = dict(draft_policy.load())
            policy['guild_sit'] = MappingProxyType({'cultivation_per_tick': 7})
            with mock.patch.object(draft_policy, 'load', lambda: policy):
                for _ in range(8):
                    await tick()
            self.assertEqual(paid(), {'230094': 9})
            await self.fill_bag(player)
            before = self.wallet(player), await self.assets()
            self.assertNotIn('rpc_guild_sit_receive_reward', await tick())
            self.assertEqual((self.wallet(player), await self.assets()), before)
            self.assertEqual(paid(), {'230094': 9})

            def free_one(state):
                bag = state['normal_stuffs_data']
                del bag[next(k for k, v in item_entries(bag) if v['No'] == 315007)]

            await self.change(player, free_one)
            self.assertIn('rpc_guild_sit_receive_reward', await tick())
            self.assertEqual(paid(), {'230094': 10, '230102': 1})
            chest = [item for _, item in item_entries(self.saved(player, 'normal_stuffs_data'))
                     if item['No'] == 505758]
            self.assertEqual([(item['wrap_count'], item['bind']) for item in chest], [(1, 1)])
            await tick()
            self.assertEqual(paid(), {'230094': 11, '230102': 1})
            after = self.wallet(player)
            self.assertEqual({key: after[key] - wallet[key] for key in after}, dict(
                gold=55000, silver=0, black_coin=110, guild_dkp=110, guild_building_score=33))
            self.assertEqual(await self.assets(), (5940, 22, 56))

            # Standing up stops the payments, and the counts survive for the day.
            await self.request(client, 'rpc_guild_sit_off')
            await tick()
            self.assertEqual(paid()['230094'], 11)
            later = now[0] + 2 * 86400
            counts, wallet = paid(), self.wallet(player)
        await self.wait_empty()
        async with self.client() as client:
            player = await self.enter(client)
            await self.request(client)
            self.assertEqual(self.saved(player, 'guild')['guild_sit_rewards'], counts)
            self.assertEqual(self.wallet(player), wallet)
            state = {'guild': self.saved(player, 'guild')}
            guild_sit.refresh_day(state, self.world.tw, later)
            self.assertEqual(state['guild']['guild_sit_rewards'], {})
