"""P4-B daily loops: liveness, sign-in and school tasks. server-only draft.

Rows are the locked TW 63.1.1.79 tables. Older snapshots lack school_play_stuff.

Harness runs the real member handlers, RPC codec, property schema and SQLite
checkpoints, with the integrated schema composed by daily.with_bound_items().
Loopback checks the catalog as installed, including the pre-merge server.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from generated import common_pb2 as pb
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import cycled_tasks, day_play, signin
from hjyy.services.day_play import Unsupported, game_day
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import daily
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from hjyy.sync.tw_permissions import verify_permissions
from tests.e2e.world_case import WorldCase

TW = TwData.load()
SCHOOL_ITEM = 335001
TW_WITHOUT_COST = TwData(rows={k: TW.rows[k] for k in (
    'loop_task', 'loop_task_sequence', 'play_index', 'refresh_config')})
BAG_RULE = CATALOG.children[NORMAL_BAG]
UNBOUND = replace(BAG_RULE, item=replace(BAG_RULE.item, children={
    k: v for k, v in BAG_RULE.item.children.items() if k != 'bind'}))
PRE_DAILY = replace(CATALOG, children={
    **{k: v for k, v in CATALOG.children.items() if k not in daily.ROOTS}, NORMAL_BAG: UNBOUND})
SCHEMA = daily.with_bound_items(CATALOG)
RPCS = RpcCatalog.load(EXPORT)
GUID, ENTITY = 424242, b'p4b-daily-01'
SCHOOL_PLAYS = {1: 2, 2: 16, 3: 17, 4: 18, 5: 19, 6: 106, 7: 178, 8: 334, 9: 455, 10: 550}
C2S = {'cycled_task_refresh': (), 'start_to_play_cycled_task': (9, 139),
       'rpc_dayplay_add_gameplay_times': (17,), 'rpc_dayplay_receive_reward': (1,),
       'rpc_dayplay_switch_gameplay': (17, 1), 'signin_signin': (),
       'signin_retroactive': (), 'signin_week_reward': (), 'signin_login_reward': (50,)}
S2C = ('cycled_task_refresh_back', 'cycled_task_round_finish', 'start_to_play_back',
       'rpc_dayplay_add_gameplay_times_back', 'rpc_dayplay_receive_reward_back',
       'rpc_dayplay_switch_gameplay_back', 'signin_do_event')


def at(year, month, day, hour=12, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=day_play.TZ).timestamp()


def character(school=3, level=19):
    state = dict(base=dict(level=level, school=school), normal_stuffs_data={'capacity': 40})
    daily.initialize(state, TW)
    return state


def stacks(state, number):
    return sorted((item.get('bind', 0), item['wrap_count'])
                  for _, item in item_entries(state[NORMAL_BAG]) if item['No'] == number)


def count(state, number):
    return sum(amount for _, amount in stacks(state, number))


def put(state, number, amount=1, *, bind=0, slot=1):
    item = dict(No=number, wrap_count=amount, index=slot)
    if bind:
        item['bind'] = 1
    state[NORMAL_BAG][f'{slot:024x}'] = item


def fill(state):
    # 206064 has no wraplimit, so every stack holds one.
    for slot in range(1, 41):
        put(state, 206064, slot=slot)


def lively(state):
    state['day_play']['play_liveness'] = {2: 30, 16: 30, 17: 30, 18: 10}


class Contract(unittest.TestCase):
    def test_routes_are_the_nine_reviewed_client_calls(self):
        routes = Registry(catalog=RPCS).current.by_name
        for name, args in C2S.items():
            method = routes[name]
            self.assertEqual((method.arity, method.requires), ((len(args),), 'catalog'), name)
            self.assertIn('C2S', RPCS.get(calculate_rpc_index(name)).directions)
        for name in S2C:
            self.assertEqual(RPCS.get(calculate_rpc_index(name)).directions, ('S2C',), name)
            self.assertNotIn(name, routes)

    def test_table_keys_the_branch_relies_on(self):
        for school, loop in cycled_tasks.SCHOOL_LOOPS.items():
            row = TW.get('loop_task', loop)
            self.assertEqual((row['loop_task_relate_gameplay'], row['task_num1'],
                              row['loop_num_in_each_round'], row['cycle_max_num']),
                             (SCHOOL_PLAYS[school], 3, 5, 1))
            play = TW.get('play_index', SCHOOL_PLAYS[school])
            self.assertEqual((play['require_level'], play['daily_max'], play['active_point'],
                              play['active_reward']), (19, 20, 30, 1))
            candidates = cycled_tasks._sequences(TW, loop)
            self.assertEqual(len(candidates), 18)
            records = [TW.get('loop_task_sequence', n) for n in candidates]
            self.assertEqual(sorted(r['difficulty'] for r in records), [1]*6 + [2]*6 + [3]*6)
            for candidate in records:
                self.assertNotIn('start_loop', candidate)
                self.assertNotIn('finish_loop', candidate)
                self.assertEqual(len(candidate['random_task_base']), len(candidate['appear_ratio']))
                for task_no in candidate['random_task_base']:
                    if task_no in (2073, 14390):
                        self.assertNotIn(task_no, TW.rows['tasks'])
                        continue
                    task = TW.get('tasks', task_no)
                    self.assertEqual((task['task_type'], task['school_no'], task['open_level']),
                                     (3, (school,), 19))
        self.assertEqual({key: (row['level_min'], row['props_id'])
                          for key, row in TW.rows['day_play_reward'].items()},
                         {1: (20, (2009,)), 2: (40, (2010,)), 3: (60, (2011,)),
                          4: (80, (2012,)), 5: (100, (2013,))})
        self.assertEqual([(row['day_num'], row['props_id'])
                          for _, row in sorted(TW.rows['signin_week'].items())],
                         [(3, 61599), (5, 61600), (7, 61601)])
        config = TW.get('signin', 1)
        self.assertEqual((config['active'], config['retroactive_num']), (100, 30))
        self.assertEqual(len(TW.rows['signin_reward']), 366)
        if 'school_play_stuff' in TW.rows:
            for school in SCHOOL_PLAYS:
                self.assertEqual(TW.get('school_play_stuff', school)['school_item'],
                                 (SCHOOL_ITEM, 10))


class Schema(unittest.TestCase):
    def test_owner_sees_synced_fields_and_peers_see_none(self):
        verify_permissions(SCHEMA)
        state = character()
        put(state, 304001, bind=1)
        cycled_tasks.refresh_day(state, TW, at(2026, 3, 2))
        SCHEMA.validate(state)
        owner = SCHEMA.project(state, View.OWNER)
        entry = owner['cycled_tasks_data']['9']
        self.assertEqual(set(entry), {'No', 'ID', 'round', 'total_cnt', 'random_list',
                                      'random_result'})
        self.assertNotIn('expired_rewards', owner['day_play'])
        self.assertNotIn('reward_details', owner['day_play'])
        self.assertEqual(owner[NORMAL_BAG][f'{1:024x}']['bind'], 1)
        stored = SCHEMA.project(state, View.STORE)
        self.assertIn('ring_task_no', stored['cycled_tasks_data']['9'])
        self.assertIn('expired_rewards', stored['day_play'])
        self.assertFalse(set(daily.ROOTS) & set(SCHEMA.project(state, View.OBSERVER)))
        self.assertTrue(daily.supports_bound_items(SCHEMA))

    def test_composing_does_not_touch_the_input_catalog(self):
        daily.with_bound_items(PRE_DAILY)
        self.assertFalse(set(daily.ROOTS) & set(PRE_DAILY.children))
        self.assertFalse(daily.supports_bound_items(PRE_DAILY))
        with self.assertRaises(ValueError):
            UNBOUND.validate({'a' * 24: dict(No=304001, bind=1)})

    def test_initialize_adds_without_replacing(self):
        state = character()
        state['signin']['retroactive_count'] = 7
        del state['signin']['login_day']
        daily.initialize(state, TW, at(2026, 3, 2))
        self.assertEqual((state['signin']['retroactive_count'], state['signin']['login_day']),
                         (7, 0))
        self.assertEqual(len(state['cycled_tasks_data']['9']['random_list']), 3)


class Liveness(unittest.TestCase):
    NOW = at(2026, 3, 2)

    def play(self, state, play_no, times, now=NOW):
        for _ in range(times):
            self.assertTrue(day_play.credit(state, TW, play_no, now))

    def test_daily_cap_and_level_gate(self):
        state = character()
        self.play(state, 17, 25)
        self.assertEqual(state['day_play']['play_times'][17], 25)
        self.assertEqual(day_play.liveness(state), 20)
        self.assertEqual(state['day_play']['rewards'], {1: 1})
        low = character(level=18)
        self.assertFalse(day_play.credit(low, TW, 17, self.NOW))
        self.assertEqual(low['day_play']['play_times'], {})

    def test_five_boxes_claim_once_and_keep_on_a_full_bag(self):
        state = character(level=61)
        for play_no, times in ((17, 20), (3, 5), (15, 5), (24, 10)):
            self.play(state, play_no, times)
        self.assertEqual(state['day_play']['rewards'], {key: 1 for key in range(1, 6)})
        SCHEMA.validate(state)
        for level_id in (0, 6, 100):
            self.assertEqual(day_play.receive_reward(state, TW, level_id, bound=True),
                             day_play.NUM_INVALID)
        full = deepcopy(state)
        fill(full)
        before = deepcopy(full)
        self.assertEqual(day_play.receive_reward(full, TW, 5, bound=True), day_play.BAG_FULL)
        self.assertEqual(full, before)
        expected = dict(state['day_play']['reward_details'][5]['stuffs'])
        self.assertTrue(expected)
        self.assertEqual(day_play.receive_reward(state, TW, 5, bound=True), day_play.OK)
        for number, amount in expected.items():
            real, _ = day_play.split_bound(number)
            self.assertEqual(count(state, real), amount)
        self.assertEqual(day_play.receive_reward(state, TW, 5, bound=True), day_play.NOT_REWARD)
        self.assertEqual(state['day_play']['rewards'][5], 0)

    def test_school_weekly_limits_and_stale_events(self):
        state = character(level=61)
        self.assertFalse(day_play.credit(state, TW, 2, self.NOW))
        self.play(state, 15, 5)
        self.play(state, 15, 1, at(2026, 3, 3))
        self.assertEqual(day_play.liveness(state), 0)
        self.assertFalse(day_play.credit(state, TW, 24, self.NOW))
        self.play(state, 15, 1, at(2026, 3, 9))
        self.assertEqual(day_play.liveness(state), 6)
        state['base']['level'] = 109
        self.assertFalse(day_play.credit(state, TW, 15, at(2026, 3, 9)))

    def test_day_starts_at_five_and_the_week_on_monday(self):
        state = character()
        sunday = at(2026, 3, 1)
        self.play(state, 17, 20, sunday)
        self.assertFalse(day_play.refresh(state, TW, at(2026, 3, 2, 4, 59)))
        self.assertEqual(day_play.liveness(state), 20)
        unclaimed = dict(state['day_play']['reward_details'][1]['stuffs'])
        self.assertTrue(day_play.refresh(state, TW, at(2026, 3, 2, 5, 0)))
        own = state['day_play']
        self.assertEqual((own['play_times'][17], own['play_times_weekly'][17],
                          day_play.liveness(state), own['rewards'], own['reward_details']),
                         (0, 0, 0, {}, {}))
        self.assertEqual(own['expired_rewards'], unclaimed)
        self.assertEqual(own['total_play_times'][17], 20)
        self.assertEqual(list(own['history_liveness'].values()), [20])
        self.play(state, 17, 1, at(2026, 3, 2))
        day_play.refresh(state, TW, at(2026, 3, 3, 5, 0))
        self.assertEqual((own['play_times'][17], own['play_times_weekly'][17]), (0, 1))

    def test_history_keeps_seven_days(self):
        state = character()
        for day in range(2, 13):
            self.play(state, 17, 1, at(2026, 3, day))
        days = [game_day(TW, stamp).day for stamp in state['day_play']['history_liveness']]
        self.assertEqual(sorted(days), list(range(5, 12)))

    def test_client_cannot_add_liveness_and_switch_is_checked(self):
        state = character()
        self.assertEqual(day_play.add_gameplay_times(TW, 17), day_play.LOCKED)
        self.assertEqual(day_play.add_gameplay_times(TW, 999999), day_play.NUM_INVALID)
        self.assertEqual(day_play.switch_gameplay(state, TW, 17, 0), day_play.OK)
        self.assertEqual(state['day_play']['play_switch'], {17: 0})
        self.assertEqual(day_play.switch_gameplay(state, TW, 999999, 1), day_play.NUM_INVALID)
        self.assertEqual(day_play.liveness(state), 0)


class SignIn(unittest.TestCase):
    def sign(self, state, now, bound=True):
        signin.refresh(state, TW, now)
        return signin.signin(state, TW, now, bound=bound)

    def retro(self, state, now):
        signin.refresh(state, TW, now)
        lively(state)
        return signin.retroactive(state, TW, now, bound=True)

    def test_once_per_game_day_across_the_month_boundary(self):
        state = character()
        self.assertEqual(self.sign(state, at(2026, 3, 31)), signin.OK)
        held = deepcopy(state[NORMAL_BAG])
        self.assertEqual(self.sign(state, at(2026, 4, 1, 4, 59)), signin.HAS_SIGNIN)
        self.assertEqual(state[NORMAL_BAG], held)
        self.assertEqual(self.sign(state, at(2026, 4, 1, 5, 0)), signin.OK)
        self.assertEqual(state['signin']['signin_tag'], {'1': signin.SIGNED})
        SCHEMA.validate(state)

    def test_leap_day_uses_row_229(self):
        state = character()
        row = TW.get('signin_reward', 229)
        self.assertEqual(self.sign(state, at(2028, 2, 29)), signin.OK)
        self.assertEqual(state['signin']['signin_tag'], {'29': signin.SIGNED})
        self.assertEqual(stacks(state, row['reward_no']), [(1, row['reward_num'])])
        self.assertEqual(self.sign(state, at(2028, 3, 1, 5, 0)), signin.OK)
        self.assertEqual(state['signin']['signin_tag'], {'1': signin.SIGNED})

    def test_bound_rewards_stay_bound_or_are_refused(self):
        state = character()
        row = TW.get('signin_reward', 104)
        self.assertEqual(row['reward_no'], 10304001)
        before = deepcopy(state)
        signin.refresh(before, TW, at(2026, 1, 4))
        with self.assertRaisesRegex(Unsupported, 'bind'):
            self.sign(state, at(2026, 1, 4), bound=False)
        self.assertEqual(state, before)
        put(state, 304001, 1)
        self.assertEqual(self.sign(state, at(2026, 1, 4)), signin.OK)
        self.assertEqual(stacks(state, 304001), [(0, 1), (1, row['reward_num'])])
        self.assertEqual(count(state, 10304001), 0)

    def test_every_nontradable_signup_row_is_bound(self):
        for row in TW.rows['signin_reward'].values():
            if '禁交易' not in row['reward_name']:
                continue
            state = character()
            now = at(2028, row['month'], row['day'])
            self.assertEqual(self.sign(state, now), signin.OK)
            number, _ = day_play.split_bound(row['reward_no'], TW)
            self.assertEqual(stacks(state, number), [(1, row['reward_num'])])

    def test_full_bag_marks_nothing(self):
        state = character()
        fill(state)
        now = at(2026, 3, 2)
        self.assertEqual(self.sign(state, now), signin.BAG_FULL)
        self.assertEqual((state['signin']['signin_tag'], state['signin']['week_signin_tag']),
                         ({}, {}))

    def test_week_tiers_claim_in_order_and_reset_on_monday(self):
        state = character()
        results = []
        for day in range(2, 9):  # Monday 2026-03-02 to Sunday
            self.assertEqual(self.sign(state, at(2026, 3, day)), signin.OK)
            results.append(signin.week_reward(state, TW, bound=True))
        limit = signin.WEEK_DAY_LIMIT
        self.assertEqual(results, [limit, limit, signin.OK, limit, signin.OK, limit, signin.OK])
        self.assertEqual(signin.week_reward(state, TW, bound=True), signin.WEEK_ALL_FINISH)
        signin.refresh(state, TW, at(2026, 3, 9, 4, 59))
        self.assertEqual(state['signin']['week_has_reward'], 3)
        signin.refresh(state, TW, at(2026, 3, 9, 5, 0))
        self.assertEqual((state['signin']['week_has_reward'],
                          state['signin']['week_signin_tag']), (0, {}))
        self.assertEqual(signin.week_reward(state, TW, bound=True), limit)

    def test_retroactive_checks_follow_the_client_order(self):
        state = character()
        now = at(2026, 3, 4)
        signin.refresh(state, TW, now)
        self.assertEqual(signin.retroactive(state, TW, now, bound=True), signin.LIVENESS_LIMIT)
        self.assertEqual(self.retro(state, now), signin.NO_ERTROACTIVE)
        self.assertEqual(self.sign(state, now), signin.OK)
        held = deepcopy(state[NORMAL_BAG])
        self.assertEqual(self.retro(state, now), signin.OK)
        self.assertEqual(state['signin']['signin_tag'], {'4': signin.SIGNED, '3': signin.RETRO})
        self.assertNotEqual(state[NORMAL_BAG], held)
        self.assertEqual(state['signin']['week_signin_tag'], {2: True, 1: True})
        self.assertEqual(self.retro(state, now), signin.ERTROACTIVE_LIMIT)
        state['signin']['retroactive_count'] = 30
        self.assertEqual(self.retro(state, at(2026, 3, 5)), signin.MORE_THAN_ERTROACTIVE)

    def test_previous_month_only_counts_for_the_week(self):
        state = character()
        # 2026-04-01 is a Wednesday; Monday and Tuesday belong to March.
        for day, weekday in ((1, 1), (2, 0)):
            now = at(2026, 4, day)
            self.assertEqual(self.sign(state, now), signin.OK)
            tags, held = dict(state['signin']['signin_tag']), deepcopy(state[NORMAL_BAG])
            self.assertEqual(self.retro(state, now), signin.OK)
            self.assertEqual((state['signin']['signin_tag'], state[NORMAL_BAG]), (tags, held))
            self.assertIs(state['signin']['week_signin_tag'][weekday], True)
        now = at(2026, 4, 3)
        self.assertEqual(self.sign(state, now), signin.OK)
        self.assertEqual(self.retro(state, now), signin.HAS_SIGNIN)
        self.assertEqual(state['signin']['retroactive_count'], 2)

    def test_login_reward_needs_the_server_counter_and_pays_once(self):
        state = character()
        self.assertEqual(signin.login_reward(state, TW, 50, bound=True), signin.LOGIN_DAY_LIMIT)
        state['signin']['login_day'] = 50
        self.assertEqual(signin.login_reward(state, TW, 50, bound=True), signin.OK)
        held = deepcopy(state[NORMAL_BAG])
        self.assertEqual(signin.login_reward(state, TW, 50, bound=True), signin.LOGIN_HAS_REWARD)
        for day in (0, 100, 999999):
            self.assertEqual(signin.login_reward(state, TW, day, bound=True),
                             signin.LOGIN_DAY_LIMIT)
        self.assertEqual(state[NORMAL_BAG], held)


class SchoolLoop(unittest.TestCase):
    NOW = at(2026, 3, 2)

    def started(self, school=3):
        state = character(school)
        entry = cycled_tasks.refresh_day(state, TW, self.NOW)
        code, task = cycled_tasks.start(state, TW, entry['No'], entry['random_list'][0], self.NOW)
        self.assertEqual(code, cycled_tasks.OK)
        return state, entry['ID'], task

    def test_each_school_draws_three_of_its_own_and_has_ring_tasks(self):
        for school, loop in cycled_tasks.SCHOOL_LOOPS.items():
            state = character(school)
            entry = cycled_tasks.refresh_day(state, TW, self.NOW)
            self.assertEqual((entry['No'], entry['ID']), (loop, str(loop)))
            self.assertEqual(len(set(entry['random_list'])), 3)
            self.assertLessEqual(set(entry['random_list']), set(cycled_tasks._sequences(TW, loop)))
            for sequence in cycled_tasks._sequences(TW, loop):
                self.assertIn(cycled_tasks._ring_task(TW, sequence, day_play.RANDOM),
                              TW.rows['tasks'])
            SCHEMA.validate(state)
        self.assertIsNone(cycled_tasks.refresh_day(character(school=0), TW, self.NOW))

    def test_school_change_and_mid_round_reselection_cannot_grant_credit(self):
        state, tid, task = self.started()
        state['base']['school'] = 1
        self.assertIsNone(cycled_tasks.fetch_task(state, TW, tid, self.NOW))
        self.assertIsNone(cycled_tasks.finish_task(state, TW, tid, task, self.NOW))
        state['base']['school'] = 3
        self.assertIsNone(cycled_tasks.finish_task(state, TW, tid, task, at(2026, 3, 3)))
        self.assertEqual(day_play.liveness(state), 0)
        self.assertFalse(cycled_tasks.finish_task(state, TW, tid, task, self.NOW))
        choice = state['cycled_tasks_data'][tid]['random_list'][1]
        self.assertEqual(cycled_tasks.start(state, TW, 9, choice, self.NOW),
                         (cycled_tasks.STATE, 0))
        self.assertEqual(cycled_tasks.refresh(state, TW, self.NOW), cycled_tasks.IN_PROGRESS)
        self.assertEqual(day_play.liveness(state), 1)

    def test_start_rejects_without_changing_the_choice(self):
        state = character()
        entry = cycled_tasks.refresh_day(state, TW, self.NOW)
        chosen = entry['random_list'][0]
        other = next(n for n in cycled_tasks._sequences(TW, 9) if n not in entry['random_list'])
        for args, code in (((7, chosen), cycled_tasks.SCHOOL), ((9, other), cycled_tasks.NOT_EXIST)):
            self.assertEqual(cycled_tasks.start(state, TW, *args, self.NOW), (code, 0))
        low = character(level=18)
        self.assertEqual(cycled_tasks.start(low, TW, 9, chosen, self.NOW),
                         (cycled_tasks.OPEN_LEVEL, 0))
        with self.assertRaisesRegex(Unsupported, 'guild'):
            cycled_tasks.start(state, TW, cycled_tasks.GUILD_LOOP, chosen, self.NOW)
        self.assertEqual((entry['random_result'], entry['ring_task_no']), (-1, 0))

    def test_five_server_completions_close_the_day(self):
        state, tid, task = self.started()
        self.assertEqual(cycled_tasks.start(state, TW, 9, state['cycled_tasks_data'][tid]
                                            ['random_result'], self.NOW), (cycled_tasks.STATE, 0))
        closed = []
        for ring in range(5):
            task = cycled_tasks.fetch_task(state, TW, tid, self.NOW)
            self.assertEqual(cycled_tasks.try_transfer_to_task_inst(state, tid), task)
            self.assertIsNone(cycled_tasks.finish_task(state, TW, tid, task + 1, self.NOW))
            closed.append(cycled_tasks.finish_task(state, TW, tid, task, self.NOW))
            self.assertIsNone(cycled_tasks.finish_task(state, TW, tid, task, self.NOW))
        self.assertEqual(closed, [False, False, False, False, True])
        entry = state['cycled_tasks_data'][tid]
        self.assertEqual((entry['total_cnt'], entry['round']), (5, 1))
        self.assertEqual((state['day_play']['play_times'][17], day_play.liveness(state)), (5, 5))
        self.assertIsNone(cycled_tasks.fetch_task(state, TW, tid, self.NOW))
        self.assertEqual(cycled_tasks.start(state, TW, 9, entry['random_list'][0], self.NOW),
                         (cycled_tasks.STATE, 0))
        fresh = cycled_tasks.refresh_day(state, TW, at(2026, 3, 3, 4, 59))
        self.assertEqual(fresh['total_cnt'], 5)
        fresh = cycled_tasks.refresh_day(state, TW, at(2026, 3, 3, 5, 0))
        self.assertEqual((fresh['total_cnt'], fresh['random_result']), (0, -1))

    def test_a_running_ring_survives_the_day_change_and_can_be_abandoned(self):
        state, tid, task = self.started()
        later = at(2026, 3, 3)
        self.assertEqual(cycled_tasks.refresh_day(state, TW, later)['ring_task_no'], task)
        self.assertTrue(cycled_tasks.abandon_task(state, tid))
        self.assertFalse(cycled_tasks.abandon_task(state, tid))
        self.assertIsNone(cycled_tasks.try_transfer_to_task_inst(state, tid))
        self.assertIsNone(cycled_tasks.fetch_task(state, TW, tid, later))

    def test_refresh_costs_the_school_item_bound_first(self):
        state = character()
        with self.assertRaisesRegex(Unsupported, 'school_play_stuff'):
            cycled_tasks.refresh(state, TW_WITHOUT_COST, self.NOW)
        if 'school_play_stuff' not in TW.rows:
            return
        put(state, SCHOOL_ITEM, 9)
        before = deepcopy(state[NORMAL_BAG])
        self.assertEqual(cycled_tasks.refresh(state, TW, self.NOW),
                         cycled_tasks.SIMPLE_STUFF)
        self.assertEqual(state[NORMAL_BAG], before)
        put(state, SCHOOL_ITEM, 4, bind=1, slot=2)
        self.assertEqual(cycled_tasks.refresh(state, TW, self.NOW), cycled_tasks.OK)
        self.assertEqual(stacks(state, SCHOOL_ITEM), [(0, 3)])
        running, _, _ = self.started()
        self.assertEqual(cycled_tasks.refresh(running, TW, self.NOW),
                         cycled_tasks.IN_PROGRESS)


class Harness:
    """One disposable character behind the real handlers and SQLite checkpoints."""
    def __init__(self, path, *, tw=TW, schema=SCHEMA, state=None):
        self.path, self.tw, self.schema = path, tw, schema
        self.defaults = state or character()
        self.registry = Registry(catalog=RPCS)
        self.gaps, self.sent = [], []
        self.open()

    def open(self):
        self.db = Checkpoints(self.path).__enter__()
        properties = self.db.load(ENTITY, GUID, self.schema, 1, deepcopy(self.defaults))
        self.app = SimpleNamespace(world=self, db=self, gaps=self)
        self.session = SimpleNamespace(app=self.app, entity=SimpleNamespace(guid=GUID),
                                       state='IN_GAME', reply=self.reply)
        self.player = SimpleNamespace(session=self.session, lock=asyncio.Lock(), pending=False,
                                      actor=SimpleNamespace(guid=GUID, properties=properties))
        self.players = {GUID: self.player}

    def relog(self):
        self.db.__exit__()
        self.open()

    def state(self, view=View.STORE):
        return self.player.actor.properties.snapshot(view)

    async def change_locked(self, player, operation, mutate):
        assert player.lock.locked()
        properties = player.actor.properties
        draft = properties.fork()
        receipt = self.db.execute(ENTITY, draft, operation, mutate)
        properties.publish(draft)
        return receipt

    async def server_event(self, operation, mutate):
        """What the main controller does for a gameplay completion."""
        async with self.player.lock:
            def apply(state):
                mutate(state)
                return operation.encode()
            await self.delivered(await self.change_locked(self.player, operation, apply))

    async def flush_owner(self, player):
        assert player.lock.locked()

    async def delivered(self, receipt):
        self.db.delivered(receipt)

    def record(self, category, subject, reason, *, session=None):
        self.gaps.append((subject, reason))

    async def reply(self, name, *args):
        assert 'S2C' in RPCS.get(calculate_rpc_index(name)).directions
        self.sent.append((name, decode_args(encode_args(args))[0]))

    async def call(self, name, *args):
        self.sent.clear()
        wire = decode_args(encode_args(args))[0]
        await self.registry.current.by_name[name].handler(self.session, name, wire)
        return list(self.sent)


class Protocol(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'daily.db'

    def harness(self, **kwargs):
        harness = Harness(self.path, **kwargs)
        self.addCleanup(lambda: harness.db.__exit__())
        return harness

    async def event(self, harness, name, *args):
        (reply, (data,)), = await harness.call(name, *args)
        self.assertEqual(reply, 'signin_do_event')
        return data['event'], data['errcode']

    async def test_signing_persists_and_survives_relog(self):
        game = self.harness()
        today = game_day(TW, time.time())
        row = TW.get('signin_reward', today.month * 100 + today.day)
        number, bind = day_play.split_bound(row['reward_no'])
        if '禁交易' in row['reward_name']:
            bind = 1
        self.assertEqual(await self.event(game, 'signin_signin'), (1, 0))
        saved = game.state()
        self.assertEqual(stacks(saved, number), [(bind, row['reward_num'])])
        game.relog()
        self.assertEqual(game.state()['signin'], saved['signin'])
        self.assertEqual(game.state()[NORMAL_BAG], saved[NORMAL_BAG])
        self.assertEqual(await self.event(game, 'signin_signin'), (1, signin.HAS_SIGNIN))
        self.assertEqual(game.state()[NORMAL_BAG], saved[NORMAL_BAG])
        self.assertEqual(await self.event(game, 'signin_retroactive'),
                         (2, signin.LIVENESS_LIMIT))
        self.assertEqual(await self.event(game, 'signin_week_reward'),
                         (9, signin.WEEK_DAY_LIMIT))
        self.assertEqual(await self.event(game, 'signin_login_reward', 50),
                         (6, signin.LOGIN_DAY_LIMIT))

    async def test_box_claim_rolls_back_on_a_full_bag_and_pays_once(self):
        game = self.harness()

        def play(state):
            for _ in range(20):
                day_play.credit(state, game.tw, 17, time.time())
            fill(state)

        await game.server_event('play', play)
        before = game.state()
        self.assertEqual(await game.call('rpc_dayplay_receive_reward', 1),
                         [('rpc_dayplay_receive_reward_back', [day_play.BAG_FULL, 1])])
        for root in ('day_play', NORMAL_BAG):
            self.assertEqual(game.state()[root], before[root])

        def empty(state):
            state[NORMAL_BAG] = {'capacity': 40}

        await game.server_event('empty', empty)
        game.relog()
        self.assertEqual(await game.call('rpc_dayplay_receive_reward', 1),
                         [('rpc_dayplay_receive_reward_back', [0, 1])])
        held = game.state()[NORMAL_BAG]
        self.assertGreater(len(list(item_entries(held))), 0)
        game.relog()
        self.assertEqual(await game.call('rpc_dayplay_receive_reward', 1),
                         [('rpc_dayplay_receive_reward_back', [day_play.NOT_REWARD, 1])])
        self.assertEqual(game.state()[NORMAL_BAG], held)

    async def test_client_requests_never_add_liveness(self):
        game = self.harness()
        self.assertEqual(await game.call('rpc_dayplay_add_gameplay_times', 17),
                         [('rpc_dayplay_add_gameplay_times_back', [day_play.LOCKED, 17])])
        self.assertEqual(await game.call('rpc_dayplay_switch_gameplay', 17, 1),
                         [('rpc_dayplay_switch_gameplay_back', [0])])
        self.assertEqual(game.state()['day_play']['play_liveness'], {})
        self.assertEqual(game.state()['day_play']['play_switch'], {17: 1})
        for name, args in (('rpc_dayplay_add_gameplay_times', ('17',)),
                           ('rpc_dayplay_receive_reward', (-1,)),
                           ('rpc_dayplay_switch_gameplay', (17, 2)),
                           ('signin_login_reward', ('50',)),
                           ('start_to_play_cycled_task', ('9', 139))):
            self.assertEqual(await game.call(name, *args), [], name)
            self.assertEqual(game.gaps[-1], (name, 'invalid_argument'))

    async def test_school_ring_needs_the_task_bridge_and_rolls_back_with_it(self):
        game = self.harness()

        def prepare(state):
            cycled_tasks.refresh_day(state, game.tw, time.time())

        await game.server_event('login', prepare)
        chosen = game.state()['cycled_tasks_data']['9']['random_list'][0]
        self.assertEqual(await game.call('start_to_play_cycled_task', 9, chosen), [])
        self.assertEqual(game.gaps[-1],
                         ('start_to_play_cycled_task', 'task_instance_not_integrated'))
        before = game.state()

        def broken(state, tid, task_no):
            raise RuntimeError('task system failed')

        game.app.cycled_task_bridge = broken
        with self.assertRaisesRegex(RuntimeError, 'task system'):
            await game.call('start_to_play_cycled_task', 9, chosen)
        self.assertEqual(game.state(), before)

        def refused(state, tid, task_no):
            raise Unsupported('unsupported_ring_task')

        game.app.cycled_task_bridge = refused
        self.assertEqual(await game.call('start_to_play_cycled_task', 9, chosen), [])
        self.assertEqual(game.state()['cycled_tasks_data'], before['cycled_tasks_data'])

        made = []
        game.app.cycled_task_bridge = lambda state, tid, task_no: made.append((tid, task_no))
        self.assertEqual(await game.call('start_to_play_cycled_task', 9, chosen),
                         [('start_to_play_back', [True, 0])])
        entry = game.state()['cycled_tasks_data']['9']
        self.assertEqual(made, [('9', entry['ring_task_no'])])
        self.assertEqual(entry['random_result'], chosen)
        self.assertEqual(await game.call('start_to_play_cycled_task', 9, chosen),
                         [('start_to_play_back', [False, cycled_tasks.STATE])])
        self.assertEqual(len(made), 1)

        game.relog()
        finished = []
        for ring in range(5):
            if ring:
                await game.server_event(f'next_{ring}', lambda state: cycled_tasks.fetch_task(
                    state, game.tw, '9', time.time()))
            current = game.state()['cycled_tasks_data']['9']['ring_task_no']
            game.sent.clear()
            async with game.player.lock:
                finished.append(await cycled_tasks.finish_task_locked(
                    game.session, game.player, '9', current, time.time()))
        self.assertEqual(finished, [False, False, False, False, True])
        self.assertEqual(game.sent, [('cycled_task_round_finish', [b'9', current])])
        async with game.player.lock:
            self.assertIsNone(await cycled_tasks.finish_task_locked(
                game.session, game.player, '9', current, time.time()))
        self.assertEqual(game.state()['day_play']['play_liveness'], {17: 5})

    async def test_candidate_refresh_fails_closed_then_charges_once(self):
        game = self.harness(tw=TW_WITHOUT_COST)
        self.assertEqual(await game.call('cycled_task_refresh'), [])
        self.assertEqual(game.gaps[-1],
                         ('cycled_task_refresh', 'school_play_stuff_not_exported'))
        if 'school_play_stuff' not in TW.rows:
            return
        game.tw = TW
        self.assertEqual(await game.call('cycled_task_refresh'),
                         [('cycled_task_refresh_back', [False, cycled_tasks.SIMPLE_STUFF])])
        await game.server_event('give', lambda state: put(state, SCHOOL_ITEM, 15))
        self.assertEqual(await game.call('cycled_task_refresh'),
                         [('cycled_task_refresh_back', [True, 0])])
        game.relog()
        self.assertEqual(count(game.state(), SCHOOL_ITEM), 5)

    async def test_every_route_stays_closed_on_the_unintegrated_schema(self):
        state = dict(base=dict(level=19, school=3), normal_stuffs_data={'capacity': 40})
        game = self.harness(schema=PRE_DAILY, state=state)
        game.app.cycled_task_bridge = lambda *args: self.fail('must not be reached')
        for name, args in C2S.items():
            self.assertEqual(await game.call(name, *args), [], name)
            self.assertEqual(game.gaps[-1], (name, 'daily_roots_not_integrated'))
        # base.school is filled from the character row, so it is not in the store view.
        self.assertEqual(game.state(), PRE_DAILY.project(state, View.STORE))

    async def test_replaced_session_waiting_for_character_lock_cannot_claim(self):
        game = self.harness()
        before = game.state()
        async with game.player.lock:
            queued = asyncio.create_task(game.call('signin_signin'))
            await asyncio.sleep(0)
            game.player.session = SimpleNamespace(state='IN_GAME')
        self.assertEqual(await queued, [])
        self.assertEqual(game.state(), before)

    async def test_offline_or_pending_sessions_change_nothing(self):
        game = self.harness()
        before = game.state()
        game.player.pending = True
        self.assertEqual(await game.call('signin_signin'), [])
        game.player.pending, game.session.state = False, 'CLOSED'
        self.assertEqual(await game.call('signin_signin'), [])
        game.session.state, game.players = 'IN_GAME', {}
        self.assertEqual(await game.call('signin_signin'), [])
        self.assertEqual(game.state(), before)

    async def test_bound_reward_without_the_bag_field_is_not_paid(self):
        schema = replace(SCHEMA, children={**SCHEMA.children,
                                           NORMAL_BAG: UNBOUND})
        game = self.harness(schema=schema)

        def reached(state):
            day_play.refresh(state, game.tw, time.time())
            state['day_play']['rewards'] = {1: 1}
            state['day_play']['reward_details'] = {1: {'stuffs': {10304001: 1}, 'tokens': {}}}

        await game.server_event('reach', reached)
        self.assertEqual(await game.call('rpc_dayplay_receive_reward', 1), [])
        self.assertEqual(game.gaps[-1],
                         ('rpc_dayplay_receive_reward', 'bound_item_without_bind_field'))
        self.assertEqual(game.state()['day_play']['rewards'], {1: 1})
        self.assertEqual(game.state()[NORMAL_BAG], {'capacity': 40})


class Loopback(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def test_daily_protocol_obeys_the_installed_catalog(self):
        await self.start()
        async with self.client() as client:
            player = await self.enter(client)
            bag = player.actor.properties.snapshot(View.STORE)[NORMAL_BAG]
            for name, args in C2S.items():
                await client.call(self.server.rpc_catalog.get(name).index, *args)
            await client.call('time_sync', time.time())
            replies = []
            async with asyncio.timeout(5):
                while 'client_sync' not in replies:
                    index, msg = await client.receive({10: pb.AoiProp, 11: pb.AreaMessage})
                    if index == 11:
                        replies.append(msg.method.md5.decode())
            if daily.SIGNIN in CATALOG.children:
                self.assertIn('signin_do_event', replies)
                self.assertIn('rpc_dayplay_add_gameplay_times_back', replies)
                self.assertEqual(player.actor.properties.snapshot(View.STORE)
                                 [daily.DAY_PLAY]['play_liveness'], {})
                return
            self.assertFalse(set(replies) & set(S2C))
            stored = player.actor.properties.snapshot(View.STORE)
            self.assertEqual(stored[NORMAL_BAG], bag)
            self.assertFalse(set(daily.ROOTS) & set(stored))
        recorded = {(key[1], key[2]) for key in self.server.gaps.counts if key[0] == 'daily'}
        self.assertEqual(recorded, {
            (name, 'task_instance_not_integrated' if name == 'start_to_play_cycled_task'
             else 'daily_roots_not_integrated') for name in C2S})


if __name__ == '__main__':
    unittest.main()
