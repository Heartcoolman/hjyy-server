"""TW 63.1.1.79 server-only draft. Exercise only archived tasks and paid draws."""
import copy
import random
import unittest

from hjyy.services import b3_collect_look as look, chapter, p8_renwuzhi as rw, story_engine
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync import p8_xingzhen as sync
from hjyy.sync.live import FieldError


class ArchiveRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.pools = cls.tw.rows[rw.DRAW_ROOT]
        cls.periods = cls.tw.rows['renwuzhi_base_card_refresh']
        cls.rewards = cls.tw.rows['renwuzhi_base_card_reward']

    def fresh(self, level=40):
        state = dict(base=dict(level=level, school=1), tasks_data={}, tasks_finish_map={})
        self.items.initialize(state)
        sync.restore(state)
        return state

    def test_all_story_owners_starts_and_corrupt_instance(self):
        seen = set()
        for sid, row in self.tw.rows['renwuzhi_task_story'].items():
            with self.subTest(sid=sid):
                first = row['show_task'][0]
                self.assertEqual(rw.task_start(self.fresh(39), self.tw, sid)[0], rw.ERR_TASK_HAS_NOT_OPEN)
                state = self.fresh()
                self.assertEqual(rw.task_start(state, self.tw, sid)[0], 0)
                self.assertEqual(rw.task_continue(state, self.tw, sid, first), (0, {'fetch_task': first}))
                target = story_engine.transfer_target(self.tw, self.tw.get('tasks', first))
                self.assertEqual(target[0], self.tw.get('tasks', first)['parallel_universes'])
                chapter.validate_offer(state, self.tw)
                key, = state[chapter.TASKS]
                self.assertEqual(state[chapter.TASKS][key], dict(ID=key, No=first, state=chapter.DOING))
                self.assertTrue(set(row['unlock_task']) <= set(row['show_task']))
                for n in row['show_task']:
                    self.assertEqual(rw._story_id(self.tw, n), sid)
                    self.assertNotIn(n, seen)
                    seen.add(n)
                state[chapter.TASKS][key]['No'] = row['unlock_task'][0]
                with self.assertRaises(FieldError):
                    chapter.validate_offer(state, self.tw)
        self.assertEqual(seen, self.tw.rows['renwuzhi_task_story_node'].keys())
        self.assertEqual(len(seen), 495)

    def test_story_cycle_resets_at_taipei_five_on_configured_days(self):
        state = self.fresh()
        stamp = rw._ts((2025, 12, 5, 5, 0, 0))  # Friday
        self.assertEqual(rw.task_start(state, self.tw, 1, stamp - 1)[0], 0)
        self.assertEqual(rw.task_start(state, self.tw, 2, stamp - 1)[0], 0)
        self.assertEqual(rw.task_start(state, self.tw, 3, stamp - 1)[0], rw.ERR_TASK_START_NUM_NO_ENOUGH)
        self.assertEqual(rw.task_start(state, self.tw, 3, stamp)[0], 0)
        self.assertEqual(state[rw.TASK_ROOT]['cycle_start_num'], 1)
        self.assertEqual(rw.task_continue(state, self.tw, 1)[0], 0)
        self.assertEqual(rw.task_continue(state, self.tw, 2)[0], rw.ERR_TASK_ONLY_CONTINUE)
        self.assertEqual(rw.task_continue(state, self.tw, 1, 42275)[0], rw.ERR_TASK_NO_BACK)
        self.assertFalse(look.training_kill(state, self.tw, 70183, None, 90201))

    def test_all_pity_rows_have_unique_group_thresholds_and_calendar(self):
        self.assertEqual(len(self.rewards), 98)
        self.assertEqual(len(self.periods), 64)
        groups = set()
        for period in self.periods.values():
            for key in ('begin_time', 'end_time'):
                self.assertEqual(rw._monthly_period(self.tw, rw._ts(period[key])), period)
            groups.add(period['reward_id'])
        self.assertEqual(groups, {r['class_mainid'] for r in self.rewards.values()})
        self.assertEqual(len(self.rewards), len({(r['class_mainid'], r['reward_condition'])
                                                 for r in self.rewards.values()}))

    def test_paid_monthly_multiple_choices_and_expiry(self):
        state = self.fresh()
        pool = self.pools[1]
        stamp = rw._ts(self.periods[64]['end_time'])
        ticket, cost = pool['hundred_lottery']
        self.items.grant(state, ticket, cost * 5)
        claim = rw.receive_monthly_baodi_reward
        rng = random.Random(1)
        for _ in range(5):
            result, _ = rw.draw_100_times(state, self.tw, self.items, 1, stamp, rng)
            self.assertEqual(result['e_c'], 0)
            while state[rw.DRAW_ROOT][1]['rarity_extra_reward_ls']:
                result, _ = rw.receive_rarity_extra_reward(state, self.tw, self.items, 1, stamp, rng)
                self.assertEqual(result['e_c'], 0)
        self.assertEqual(rw._bag_count(state, ticket), 0)
        before = copy.deepcopy(state)
        for key, option, error in ((1, 0, rw.ERR_DRAW_REWARD_ID_NOT_MET),
                                   (84, 0, rw.ERR_DRAW_SELECT_REQUIRED),
                                   (84, 3154012, rw.ERR_DRAW_INVALID_OPTION),
                                   (84, [3154204], rw.ERR_DRAW_INVALID_OPTION)):
            self.assertEqual(claim(state, self.tw, self.items, 1, key, option, stamp)[0]['e_c'], error)
            self.assertEqual(state, before)
        key = 84
        options = self.rewards[key]['option_reward']
        for no, count in (options[0], options[-1]):
            payload, _ = claim(state, self.tw, self.items, 1, key, no, stamp, rng)
            self.assertEqual(payload['e_c'], 0)
            self.assertTrue(payload['data']['selected_stuff'])
            entry = state[rw.DRAW_ROOT][1]['monthly_rewards'][key]
            self.assertEqual(entry['selected_stuffs'][no], count)
        self.assertEqual(entry['received_times'], 2)
        before = copy.deepcopy(state)
        self.assertEqual(claim(state, self.tw, self.items, 1, key, options[-1][0], stamp)[0]['e_c'], 143031)
        self.assertEqual(claim(state, self.tw, self.items, 1, 77, 0, stamp + 1)[0]['e_c'], 143027)
        self.assertEqual(state, before)

    def test_cross_month_and_shop_rollback(self):
        state = self.fresh()
        stamp = rw._ts(self.periods[63]['end_time'])
        for n in self.pools[1]['stuff']:
            self.items.grant(state, n, 11)
        for action, tick in ((rw.draw_ten_times, stamp), (rw.draw_once, stamp + 1)):
            self.assertEqual(action(state, self.tw, self.items, 1, {}, tick)[0]['e_c'], 0)
        monthly = state[rw.DRAW_ROOT][1]['monthly_rewards']
        self.assertEqual((monthly['refresh_id'], monthly['draw_times']), (64, 1))
        event = rw._ts(self.pools[7]['start_time'])
        self.items.grant(state, 3154012, 1)
        before = copy.deepcopy(state)
        self.assertEqual(rw.exchange_stuff(state, self.tw, self.items, 7, {3169164: 1}, event)[0]['e_c'],
                         rw.ERR_DRAW_EXCHANGE_MATERIAL)
        for order in ({3154013: True}, {3154012: -1}, {3169164: 1}, {3154012: 0}, {3154012: 1.0}):
            self.assertEqual(rw.buy_stuff(state, self.tw, self.items, 1, order, 1, stamp)[0]['e_c'],
                             rw.ERR_INVALID_PARA)
        self.assertEqual(state, before)

    def test_expired_pools_cannot_issue_or_sell_anything(self):
        stamp = rw._ts(self.periods[64]['end_time']) + 1
        state = self.fresh()
        before = copy.deepcopy(state)
        for k, pool in self.pools.items():
            if k == 1:
                continue
            no = pool['stuff'][0]
            for action, args in ((rw.buy_stuff, (False, {no: 1}, k)),
                                 (rw.exchange_stuff, (k, {no: 1})), (rw.draw_once, (k, {})),
                                 (rw.receive_fanli_reward, (k, 1, 0)),
                                 (rw.receive_rarity_extra_reward, (k,)),
                                 (rw.receive_total_times_reward, (k, 0)),
                                 (rw.receive_total_times_reward_new, (k, 500, 0))):
                result, _ = action(state, self.tw, self.items, *args, now=stamp)
                self.assertEqual(result['e_c'], rw.ERR_DRAW_NOT_OPEN, (action.__name__, k))
        self.assertEqual(state, before)
        state = self.fresh(39)
        for action, args in ((rw.buy_stuff, (False, {3154012: 1}, 1)),
                             (rw.draw_once, (1, {}))):
            result, _ = action(state, self.tw, self.items, *args, now=stamp)
            self.assertEqual(result['e_c'], rw.ERR_DRAW_LEVEL)
            self.assertEqual(self.fresh(39), state)

    def test_restore_advanced_ziwei_removes_only_empty_initial_duplicates(self):
        for suffix, level in (('2_0', 5), ('1_1', 20), ('1_2', 40)):
            levels = {f'{d}_{suffix}': dict(level=level, exp=0) for d in sync.ZIWEI_DIRECTIONS}
            state = {sync.ZIWEI_ROOT: dict(level={**sync.ziwei_default_nodes(), **levels})}
            sync.restore(state)
            sync.restore(state)
            self.assertEqual(state[sync.ZIWEI_ROOT]['level'], levels)

    def test_all_persona_routes_reach_their_display_nodes(self):
        """Static graph coverage only. This test cannot create a task or credit an objective."""
        from hjyy.services import tasks

        def trails(question, step=1, clicks=None):
            if not question:
                yield {}, []
                return
            choice = story_engine._debate_row(self.tw, question, step)
            clicks = clicks or {}
            if choice['id'] in clicks:
                return
            for slot in range(1, 5):
                if not choice.get(f'ans_{slot}'):
                    continue
                answers = {**clicks, choice['id']: slot}
                params = story_engine._int_list(choice.get(f'param_{slot}', ()))
                if choice.get(f'type_{slot}', 0) == 1:
                    yield answers, list(params)
                elif params == (-1,):
                    yield answers, []
                elif params[0] > 0:
                    yield from trails(question, params[0], answers)
                else:
                    # 50524/50552 also contain -2 exits without a task branch.
                    self.assertEqual(params, (-2,))

        for sid, cfg in self.tw.rows['renwuzhi_task_story'].items():
            pending = [(cfg['show_task'][0], dict(ID=sid))]
            seen = set()
            while pending:
                number, context = pending.pop()
                signature = (number, frozenset(context.get('ending', {}).items()),
                             frozenset(context.get('variables', {}).items()))
                if signature in seen:
                    continue
                seen.add(signature)
                row = self.tw.get('tasks', number)
                for clicks, branch in trails(row.get('ques_argue_no')):
                    if clicks:
                        self.assertEqual(tasks._outcome(self.tw, number, clicks), tuple(branch))
                    trial = copy.deepcopy(context)
                    trial['answers'] = clicks
                    nxt = rw._advance_route(trial, self.tw, row, {'after_task_nos': branch})
                    if nxt:
                        self.assertEqual(rw._story_id(self.tw, nxt), sid)
                        pending.append((nxt, trial))
                    else:
                        self.assertIn(number, cfg['unlock_task'])
            visited = {entry[0] for entry in seen}
            self.assertTrue(set(cfg['show_task']) <= visited)
            self.assertEqual(visited, {n for n, r in self.tw.rows['tasks'].items()
                                       if r.get('persona_id') == sid} | set(cfg['show_task']))
