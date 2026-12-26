"""P5 reward details: wild monster kills, extra ring rewards, retroactive reset.

Locked TW 63.1.1.79 rows, a temporary SQLite world and no listener. Only the
damage number is supplied to the kill. server-only draft.
"""
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from random import Random
import tempfile
import time
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.app import Server
from hjyy.config import Config
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import encode
from hjyy.services import battle_hits, chapter, cycled_tasks, day_play, draft_policy, kill_rewards, signin
from hjyy.services import mail
from hjyy.services.battle_math import Hit
from hjyy.services.combat import Cast
from hjyy.services.monsters import MonsterPoint
from hjyy.services.runtime import World
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.storage.models import Character
from hjyy.sync import daily
from hjyy.sync.live import CATALOG
from hjyy.sync.p10_inventory import TEMP, TEMP_CAP
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions

TW = TwData.load()
SCENE = 5
WOLF = ('monster', 1)               # 10101 野狼王, resident 精英怪, no related_drop_num
SOLDIER = ('reservation', 10006)    # 10114 散兵游勇, resident 小怪
WEATHER_GOLD = ('reservation', 10032)   # 72001 -> rewards 90020, ascription 3, 10 a day
WEATHER_BOSS = ('reservation', 10035)   # 72002 -> rewards 90021, ascription 3, 1 a day
FILLER = 201043
LIMIT_TIP = 'rpc_drop_ascription_reward_limit'


def policy(**kill):
    sections = dict(draft_policy.load())
    sections['monster_kill'] = MappingProxyType(dict(sections['monster_kill'], **kill))
    return patch.object(draft_policy, 'load', return_value=sections)


class Arena(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        config = replace(Config.for_test(Path(temp.name)), framework=True, catalog_items=True,
                         auto_chapter=True, travel_checks=True, spaceno=74, id_format='base64')
        self.app = Server(config)
        self.app.gaps = Mock()
        await self.app.db.open()
        self.addAsyncCleanup(self.app.db.close)
        await self.app.db.enable_properties()
        self.world = self.app.world = await asyncio.to_thread(World, self.app)
        self.a = await self.login('一')
        await self.visit(self.a)

    async def login(self, name, *, level=1, school=1):
        app, world, config = self.app, self.world, self.app.config
        aid = await app.db.login(name)
        body = world.tw.get('school_show', school)['bodytype'][0]
        char = Character(new_id(), name, level, school, body, {}, 74, config.spawn, config.yaw, 1)
        await app.db.create(aid, config.server_id, char, encode({}).SerializeToString())
        avatar = app.entity('Avatar', char.id)
        session = SimpleNamespace(app=app, session_id=str(avatar.guid), entity=avatar, char=char,
                                  state='IN_GAME', is_simulator=False, missing_maps=set(), log=Mock(),
                                  reply=AsyncMock(), chapter_interrupt=None, conn=SimpleNamespace(
                                      send_batch=AsyncMock(), send=AsyncMock(), abort=Mock()))
        player, delivery, _ = await world.prepare(session, char, avatar)
        player.actor.properties.sent(delivery)
        world.players[avatar.guid] = player
        app.space.occupants[char.id] = char
        world.teams.online(player)
        return player

    async def visit(self, player, scene=SCENE):
        async with player.lock:
            await self.world.visits.change(player, scene)
            self.world.visits.landed(player)
            await player.combat.tick(player)

    async def spawn(self, where):
        kind, serial = where
        key = SCENE, -serial if kind == 'reservation' else serial
        self.world.monsters.pop(key, None)
        if where == WEATHER_BOSS:
            # No refresh_time on this weather row, so the console loader refuses
            # it. Stand in for the missing weather spawner at the archived point.
            row = self.world.tw.get('spaces.s5.reservation', serial)
            point = MonsterPoint.template_at(self.world.tw, SCENE, serial, 72002,
                                             row['position'], row['orientation'][0])
            self.world.monsters[point.key] = point.create(self.app)
            return self.world.monsters[point.key]
        return await self.world.spawn_monster(SCENE, serial, reservation=kind == 'reservation')

    async def kill(self, player, mob, *, damage=None):
        skill = self.world.tw.get('skill', '101_1')
        cast = Cast(skill, self.world.tw.get('skill_dmg', '101_1'), 101, 1, player.view.epoch,
                    mob.entity.wire_id, 0)
        point = self.world.tw.get('hit_points', '101_1_10101')
        hit = Hit(mob.body.attrs['HP'] if damage is None else damage, False, False, False)
        async with player.lock:
            with patch.object(battle_hits, 'calculate', return_value=hit):
                result = await battle_hits.strike(self.world, player, [mob], cast, point, time.time())
        await kill_rewards.drain(self.world)
        return result

    def state(self, player):
        return player.actor.properties.snapshot(View.STORE)

    def money(self, player):
        base = self.state(player)['base']
        return base.get('gold', 0), base['exp']

    def tips(self, player):
        return sum(call.args[0] == LIMIT_TIP for call in player.session.reply.await_args_list)

    def items(self, player):
        result = {}
        for _, item in item_entries(self.state(player)[NORMAL_BAG]):
            result[item['No']] = result.get(item['No'], 0) + item['wrap_count']
        return result

    async def edit(self, player, change):
        async with player.lock:
            def mutate(state):
                change(state)
                return b'test'
            await self.world.change_locked(player, 'test.' + new_id().hex(), mutate)


class DraftKills(Arena):
    async def test_resident_monster_pays_level_times_policy_until_the_daily_limit(self):
        with policy(exp_per_level=3, gold_per_level=7, daily_limit=2):
            for expected in (1, 2):
                mob = await self.spawn(SOLDIER)
                gold, exp = self.money(self.a)
                self.assertIsNone(await self.kill(self.a, mob))
                level = mob.body.attrs['level']
                self.assertEqual(self.money(self.a), (gold + 7 * level, exp + 3 * level))
                counts = self.state(self.a)['drop_ascrip_data']['num_map']
                self.assertEqual(counts[kill_rewards.DRAFT_COUNTER], expected)
                self.assertEqual(self.tips(self.a), 0)
            mob = await self.spawn(SOLDIER)
            before = self.money(self.a)
            self.assertIsNone(await self.kill(self.a, mob))
        self.assertIsNotNone(mob.body.died)
        self.assertEqual(self.money(self.a), before)
        self.assertEqual(self.tips(self.a), 1)

    async def test_the_count_starts_again_on_the_next_game_day(self):
        with policy(daily_limit=1):
            await self.kill(self.a, await self.spawn(WOLF))
            tomorrow = time.time() + 86400
            before = self.money(self.a)
            with patch.object(kill_rewards.time, 'time', return_value=tomorrow):
                await self.kill(self.a, await self.spawn(WOLF))
        self.assertGreater(self.money(self.a)[0], before[0])
        self.assertEqual(self.tips(self.a), 0)

    async def test_disabled_policy_private_and_non_resident_monsters_pay_nothing(self):
        mob = await self.spawn(WOLF)
        before = self.money(self.a)
        with policy(enabled=False):
            await self.kill(self.a, mob)
        self.assertEqual(self.money(self.a), before)

        mob = await self.spawn(WOLF)
        self.assertEqual(kill_rewards._source(self.world, mob), ())
        for change in (dict(watch=False), dict(task_id='0' * 24),
                       dict(template=dict(mob.body.point.template, base_type='BOSS')),
                       dict(template=dict(mob.body.point.template, guishuquan='个人专属怪')),
                       dict(scene=2096)):
            original = mob.body.point
            mob.body.point = replace(original, **change)
            self.world.monsters[mob.body.point.key] = mob
            self.assertIsNone(kill_rewards._source(self.world, mob), change)
            mob.body.point = original
        # A detached copy of a resident monster is not the public incarnation.
        self.assertIsNone(kill_rewards._source(self.world, mob.body.point.create(self.app)))

    async def test_a_sealed_level_caps_the_draft_experience(self):
        self.app.config = replace(self.app.config, level_cap=1)
        await self.kill(self.a, await self.spawn(WOLF))
        base = self.state(self.a)['base']
        self.assertEqual((base['level'], base['exp']), (1, self.world.tw.level_start(2) - 1))
        self.assertGreater(base['gold'], 0)


class TableKills(Arena):
    async def test_both_fighters_are_paid_and_the_group_limit_holds(self):
        b = await self.login('二')
        await self.visit(b)
        mob = await self.spawn(WEATHER_GOLD)
        self.assertEqual(mob.template, 72001)
        for player in (self.a, b):
            player.actor.body.position = mob.body.position
        # The other fighter's non-lethal hit, through the real strike.
        self.assertIsNone(await self.kill(b, mob, damage=1))
        self.assertIsNone(mob.body.died)
        self.assertGreater(mob.body.hate[b.actor.guid], 0)
        start = {p.actor.guid: self.money(p) for p in (self.a, b)}
        await self.kill(self.a, mob)
        for player in (self.a, b):
            gold, exp = self.money(player)
            self.assertIn(gold - start[player.actor.guid][0], range(2000, 10001))
            self.assertEqual(exp, start[player.actor.guid][1])
            self.assertEqual(self.state(player)['drop_ascrip_data']['num_map'][
                kill_rewards.COUNTERS + 90020], 1)

        def nearly(state):
            state['drop_ascrip_data']['num_map'][kill_rewards.COUNTERS + 90020] = 10
        await self.edit(self.a, nearly)
        mob = await self.spawn(WEATHER_GOLD)
        for player in (self.a, b):
            player.actor.body.position = mob.body.position
        mob.body.hate[b.actor.guid] = 5
        before_a, before_b = self.money(self.a), self.money(b)
        await self.kill(self.a, mob)
        self.assertEqual((self.money(self.a), self.tips(self.a)), (before_a, 1))
        self.assertGreater(self.money(b)[0], before_b[0])

    async def test_an_idle_entry_in_the_aggro_table_is_not_a_fighter(self):
        b = await self.login('二')
        await self.visit(b)
        mob = await self.spawn(WEATHER_GOLD)
        for player in (self.a, b):
            player.actor.body.position = mob.body.position
        mob.body.hate[b.actor.guid] = 0
        before = self.money(b)
        await self.kill(self.a, mob)
        self.assertEqual(self.money(b), before)

    async def fill_bags(self, player, *, temp):
        def fill(state):
            capacity = state[NORMAL_BAG].get('capacity') or 40
            state[NORMAL_BAG] = {'capacity': capacity, **{
                f'{index:024x}': dict(No=FILLER, wrap_count=1, index=index)
                for index in range(1, capacity + 1)}}
            if temp:
                state[TEMP].update({f'{index + capacity:024x}': {
                    'index': index, NORMAL_BAG: dict(No=FILLER, wrap_count=1)}
                    for index in range(1, TEMP_CAP + 1)})
                state[TEMP]['count'] = TEMP_CAP
        await self.edit(player, fill)

    async def overflow_letters(self):
        return await self.app.db.chat(lambda db: db.execute(
            "SELECT character_id, reward_json FROM character_emails WHERE source='item_overflow'"
        ).fetchall())

    async def test_kill_fills_temporary_bag_and_mails_the_other_fighters_overflow(self):
        other = await self.login('二')
        await self.visit(other)
        mob = await self.spawn(WEATHER_BOSS)
        for fighter in (self.a, other):
            fighter.actor.body.position = mob.body.position
            await self.fill_bags(fighter, temp=fighter is other)
        self.assertIsNone(await self.kill(other, mob, damage=1))
        with patch.object(day_play, 'RANDOM', Random(7)):
            self.assertIsNone(await self.kill(self.a, mob))
        self.assertIsNotNone(mob.body.died)
        bag = self.a.actor.properties.snapshot_root(TEMP, View.OWNER)
        self.assertEqual(bag['count'], 1)
        item, = (v for v in bag.values() if isinstance(v, dict))
        self.assertEqual((item['No'], item['wc']), (301006, 1))
        (recipient, packed), = await self.overflow_letters()
        self.assertEqual(recipient, other.session.char.id.hex())
        rolled = mob.body.drops[other.actor.guid, 90021]
        self.assertEqual(dict(json.loads(packed)['stuffs']), rolled.items)
        other.session.reply.assert_any_await('rpc_temp_bag', 'on_bag_full', 0, {})

    async def test_full_bags_and_failed_mail_refuse_the_kill_and_keep_the_same_roll(self):
        mob = await self.spawn(WEATHER_BOSS)
        self.a.actor.body.position = mob.body.position
        await self.fill_bags(self.a, temp=True)
        before = self.state(self.a)
        with (patch.object(day_play, 'RANDOM', Random(7)),
              patch.object(mail, 'insert_prepared_in_transaction', side_effect=OSError('mail write')),
              self.assertRaisesRegex(OSError, 'mail write')):
            await self.kill(self.a, mob)
        self.assertEqual(await self.overflow_letters(), [])
        self.assertIsNone(mob.body.died)
        self.assertGreater(mob.body.attrs['HP'], 0)
        after = self.state(self.a)
        for root in ('base', NORMAL_BAG, TEMP, 'drop_ascrip_data'):
            self.assertEqual(after[root], before[root], root)
        rolled = mob.body.drops[self.a.actor.guid, 90021]
        self.assertEqual(rolled.gold, 120000)
        self.assertTrue(rolled.items)

        await self.edit(self.a, lambda state: state.update(
            {NORMAL_BAG: {'capacity': state[NORMAL_BAG]['capacity']}}))
        gold = self.money(self.a)[0]
        self.assertIsNone(await self.kill(self.a, mob))
        self.assertEqual(self.money(self.a)[0] - gold, 120000)
        self.assertEqual(self.items(self.a), rolled.items)
        self.assertEqual(self.state(self.a)['drop_ascrip_data']['num_map'][
            kill_rewards.COUNTERS + 90021], 1)

    async def test_unknown_ascription_and_missing_curves_are_recorded(self):
        mob = await self.spawn(WEATHER_GOLD)
        mob.body.point = replace(mob.body.point, template=dict(mob.body.point.template,
                                                              drop_ascription=8))
        before = self.money(self.a)
        await self.kill(self.a, mob)
        self.assertEqual(self.money(self.a), before)
        self.assertIn('unsupported_drop_ascription',
                      [call.args[2] for call in self.app.gaps.record.call_args_list])

        drop, gaps = kill_rewards.Drop(), set()
        kill_rewards.roll(self.world.tw, 47201, 108, Random(1), drop, gaps)
        self.assertEqual((drop.gold, drop.silver, drop.exp), (89355, 336, 0))
        self.assertEqual(drop.items[310001], 3)
        self.assertEqual(gaps, {'reward_curve_missing.exp_id',
                                'unsupported_reward_field.buff_reward'})
        self.assertEqual(kill_rewards.daily_group(self.world.tw, 90020), (90020, 10))
        self.assertEqual(kill_rewards.daily_group(self.world.tw, 90021), (90021, 1))
        self.assertIsNone(kill_rewards.daily_group(self.world.tw, 47201))


class SchoolRings(Arena):
    TID = '9'

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.s = await self.login('課', level=19, school=3)

    async def ring(self):
        """Choose and accept a candidate through the real start and task bridge."""
        now = time.time()

        def accept(state):
            entry = cycled_tasks.refresh_day(state, self.world.tw, now)
            code, task = cycled_tasks.start(state, self.world.tw, 9, entry['random_list'][0], now,
                                            Random(1))
            self.assertEqual(code, cycled_tasks.OK)
            chapter.start_cycle(state, self.TID, task)
        await self.edit(self.s, accept)
        return self.state(self.s)['cycled_tasks_data'][self.TID]['random_result']

    async def finish(self):
        """Hand in the running step. Objectives are stood in for; steps may chain."""
        item = self.state(self.s)['tasks_data'][self.TID]
        with patch.object(chapter, 'cycle_ready', return_value=True):
            async with self.s.lock:
                return await chapter._cycle_request(self.world, self.s, 'finish_task', self.TID, item)

    async def finish_until_last_step(self):
        for _ in range(8):
            item = self.state(self.s)['tasks_data'][self.TID]
            if not self.world.tw.get('tasks', item['No']).get('post_task'):
                return item['No']
            self.assertIsNone(await self.finish())
            self.assertEqual(self.state(self.s)['school_play']['gongxun'], 0)   # not a ring yet
        self.fail('ring chain did not end')

    async def test_finished_ring_pays_merit_building_exp_and_swords_once(self):
        row = self.world.tw.get('loop_task_sequence', await self.ring())
        await self.finish_until_last_step()
        reward = self.world.tw.get('rewards', row['additional_reward_no'])
        money = self.money(self.s)
        held = self.items(self.s).get(335001, 0)
        self.assertIsNone(await self.finish())
        play = self.state(self.s)['school_play']
        kind, merit, built = row['schooltasktype'], reward['school_gongxun'], reward[
            'school_building_exp']
        self.assertEqual((play['gongxun'], play['feats'], play['day_feats'], play['week_feats']),
                         (merit, {kind: merit}, {kind: merit}, {kind: merit}))
        self.assertEqual((play['build_exp'], play['day_build_exp'], play['week_build_exp']),
                         ({kind: built}, {kind: built}, {kind: built}))
        self.assertEqual((play['day_feats_by_reason'], play['day_build_exp_by_reason']),
                         ({1: merit}, {1: built}))
        self.assertIn(self.items(self.s)[335001] - held, range(3, 10))
        self.assertEqual(self.money(self.s), money)                     # curve tables absent
        owner = self.s.actor.properties.snapshot(View.OWNER)['school_play']
        self.assertEqual(owner['gongxun'], merit)
        self.assertNotIn('day_play_refresh_time', owner)
        self.assertNotIn('school_play', self.s.actor.properties.snapshot(View.OBSERVER))
        verify_permissions(CATALOG)

    async def test_full_bag_keeps_the_ring_running_and_pays_nothing(self):
        await self.ring()
        await self.finish_until_last_step()

        def fill(state):
            capacity = state[NORMAL_BAG].get('capacity') or 40
            state[NORMAL_BAG] = {'capacity': capacity, **{
                f'{index:024x}': dict(No=FILLER, wrap_count=1, index=index)
                for index in range(1, capacity + 1)}}
        await self.edit(self.s, fill)
        before = self.state(self.s)
        self.assertEqual(await self.finish(), 'reward_capacity')
        after = self.state(self.s)
        for root in ('school_play', 'cycled_tasks_data', 'day_play', 'tasks_data', NORMAL_BAG):
            self.assertEqual(after[root], before[root], root)
        reply = self.s.session.reply.await_args_list[-1].args
        self.assertEqual(reply[:3], ('finish_task_back', False, 119))
        task = before['cycled_tasks_data'][self.TID]['ring_task_no']
        async with self.s.lock:
            self.assertIsNone(await cycled_tasks.finish_task_locked(
                self.s.session, self.s, self.TID, task, time.time()))
        self.assertEqual(self.state(self.s)['cycled_tasks_data'], before['cycled_tasks_data'])


class SchoolCounters(unittest.TestCase):
    def state(self):
        state = dict(base=dict(level=19, school=3), normal_stuffs_data={'capacity': 40})
        daily.initialize(state, TW)
        return state

    def finish(self, state, now):
        entry = cycled_tasks.refresh_day(state, TW, now, Random(1))
        if entry['random_result'] == -1:
            cycled_tasks.start(state, TW, 9, entry['random_list'][0], now, Random(2))
        task = cycled_tasks.fetch_task(state, TW, '9', now, Random(3))
        self.assertIsNotNone(cycled_tasks.finish_task(state, TW, '9', task, now, rng=Random(4)))
        return TW.get('rewards', TW.get('loop_task_sequence', entry['random_result'])[
            'additional_reward_no'])

    def test_every_school_sequence_has_the_reviewed_extra_reward(self):
        amounts = set()
        for loop in cycled_tasks.SCHOOL_LOOPS.values():
            for number in cycled_tasks._sequences(TW, loop):
                row = TW.get('loop_task_sequence', number)
                reward = TW.get('rewards', row['additional_reward_no'])
                self.assertEqual((reward['gongxun_type'], reward['gongxun_source']),
                                 (row['schooltasktype'], 1))
                self.assertEqual(reward['fixed_stuff'], ((335001, 3, 9),))
                amounts.add((reward['school_gongxun'], reward['school_building_exp']))
        self.assertEqual(amounts, {(80, 160), (72, 144), (64, 128)})

    def test_five_rings_add_up_and_day_and_week_counters_reset(self):
        state = self.state()
        monday = time.mktime((2026, 3, 2, 12, 0, 0, 0, 0, -1))
        for _ in range(5):
            reward = self.finish(state, monday)
        merit = reward['school_gongxun']
        play = state['school_play']
        self.assertEqual((play['gongxun'], sum(play['day_feats'].values())), (5 * merit, 5 * merit))
        self.assertIsNone(cycled_tasks.fetch_task(state, TW, '9', monday, Random(3)))
        self.assertEqual(play['gongxun'], 5 * merit)

        cycled_tasks.refresh_school_play(state, TW, monday + 86400)
        self.assertEqual((play['day_feats'], play['day_build_exp_by_reason']), ({}, {}))
        self.assertEqual(sum(play['week_feats'].values()), 5 * merit)
        cycled_tasks.refresh_school_play(state, TW, monday + 7 * 86400)
        self.assertEqual((play['week_feats'], play['week_build_exp']), ({}, {}))
        self.assertEqual((play['gongxun'], sum(play['feats'].values())), (5 * merit, 5 * merit))


class RetroactiveReset(unittest.TestCase):
    def after(self, mode, first, second):
        state = dict(base=dict(level=19, school=3), normal_stuffs_data={'capacity': 40})
        daily.initialize(state, TW)
        signin.refresh(state, TW, first)
        state['signin']['retroactive_count'] = 30
        sections = dict(draft_policy.load(), signin=MappingProxyType(dict(retroactive_reset=mode)))
        with patch.object(draft_policy, 'load', return_value=sections):
            signin.refresh(state, TW, second)
        return state['signin']['retroactive_count']

    def test_the_draft_policy_decides_whether_a_new_month_clears_the_count(self):
        def at(month, day, hour=12):
            return time.mktime((2026, month, day, hour, 0, 0, 0, 0, -1))

        self.assertEqual(self.after('month', at(1, 10), at(1, 31)), 30)
        self.assertEqual(self.after('month', at(1, 31), at(2, 2)), 0)
        self.assertEqual(self.after('never', at(1, 31), at(2, 2)), 30)


if __name__ == '__main__':
    unittest.main()
