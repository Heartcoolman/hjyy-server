"""TW 63.1.1.79 server-only draft. No live client, account or external service."""
from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import consumables, day_play, draft_policy, draft_rewards, level_cap
from hjyy.services import lunjian, p8_achieve_book as achievements, piaomiaolu, xiuwei_rank as rank
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.sync import p8_achieve_book, p8_social
from hjyy.sync.b1_bag_daily import LOCAL
from hjyy.sync.live import CATALOG, LIVE_VERSION, restore_p8
from hjyy.sync.lunjian import initialize
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints, _dump
from hjyy.sync.tw_permissions import verify_permissions
from tests.unit.test_rank_p4e import CODEC, HOST, pid, row


class Seasons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.start, cls.end = (int(datetime(*t, tzinfo=day_play.TZ).timestamp())
                              for t in cls.tw.get('jieyi_achievement_season', 1)['time'])

    def test_score_owner_and_persistence_permissions(self):
        verify_permissions(CATALOG)
        data = initialize({}, self.tw)
        p8_achieve_book.restore(data)
        p8_social.restore(data)
        self.assertEqual(data['arena']['season_score'], self.tw.get('arena', 1)['season_score'])
        self.assertEqual(data['arena']['last_finish_time'], 0)
        owner = CATALOG.project(data, View.OWNER)
        self.assertIn('season_score', owner['arena'])
        self.assertNotIn('last_finish_time', owner['arena'])
        self.assertNotIn('season_to_score', owner['achievement'])
        for key in ('arena', 'achievement', 'jieyi_data'):
            self.assertNotIn(key, CATALOG.project(data, View.OBSERVER))
        self.assertEqual(CATALOG.project(data, View.STORE)['arena'], data['arena'])

    def test_earliest_finish_breaks_ties_across_pages_and_excludes_unplayed(self):
        rows = [dict(row(i, 0), arena=200, last_finish_time=110-i) for i in range(1, 103)]
        rows.extend([dict(row(103, 1), arena=999, last_finish_time=0),
                     dict(row(104, 1, forbid=1), arena=999, last_finish_time=1)])
        def page(me, n):
            return rank.ranklist(self.tw, rows, pid(me), 'arena', n, host=HOST, wire=CODEC.wire)[1]
        pages = [page(82, i) for i in range(1, 7)]
        self.assertEqual([r['pid'] for p in pages for r in p['rank']],
                         [CODEC.wire(pid(i)) for i in range(102, 2, -1)])
        self.assertEqual(pages[1]['rank'][0], pages[0]['my_data'])
        self.assertEqual((pages[1]['my_rank'], pages[-1]['rank']), (20, []))
        self.assertEqual(page(103, 1)['my_rank'], -1)
        self.assertEqual(page(2, 1)['my_rank'], -1)
        self.assertNotIn('last_finish_time', str(pages))
        rows[0]['arena'] += 1
        self.assertEqual(page(1, 1)['my_rank'], 0)

    def test_lunjian_delta_is_independent_of_spendable_points(self):
        data = initialize({}, self.tw)
        root, arena = data['lunjian'], data['arena']
        for won, expected in ((True, 212), (False, 205)):
            lunjian.settle_root(root, won, self.start)
            lunjian.settle_score(root, self.tw, 1000, won)
            lunjian.settle_season(arena, root)
            self.assertEqual((arena['season_score'], arena['last_finish_time']), (expected, self.start))
            self.assertEqual(arena['arena_score'], 0)
        arena['season_score'] = 1
        lunjian.settle_season(arena, root)
        self.assertEqual(arena['season_score'], 0)

    def test_window_points_and_duplicate_completion(self):
        for stamp, active in ((self.start-1, False), (self.start, True), (self.end-1, True), (self.end, False)):
            state = {'base': {'level': 90}}
            p8_achieve_book.restore(state)
            root = state['achievement']
            self.assertIn(1010109, achievements.sync_achievements(state, self.tw, stamp))
            self.assertFalse(achievements.sync_achievements(state, self.tw, stamp))
            self.assertFalse(achievements.finish_achievement(state, self.tw, 1010109, self.start))
            self.assertEqual(root['season_to_score'], {1: {1: 1}} if active else {})
            self.assertEqual(root['achieve_point'], 0)

    def test_all_mapped_achievements_use_integral_and_keep_personal_claims(self):
        data = {}
        p8_achieve_book.restore(data)
        p8_social.restore(data)
        data['jieyi_data']['jid'] = 'team'
        total = 0
        for aid, source in self.tw.rows['jieyi_achievement'].items():
            self.assertTrue(achievements.finish_achievement(data, self.tw, aid, self.start))
            total += source['integral']
            self.assertFalse(achievements.finish_achievement(data, self.tw, aid, self.start))
        self.assertEqual(data['achievement']['season_to_score'], {1: {1: total}})
        data['jieyi_data']['season_score_reward'] = {1: 1}
        p8_social.restore(data)
        p8_social.restore(data)
        view = CATALOG.project(data, View.OWNER)['jieyi_data']
        self.assertEqual(view['season_score_reward'], {1: {1: 1}})
        self.assertEqual(view['achievement']['season_to_score'], {1: {1: total}})

    def test_legacy_flat_claim_survives_pre_restore_validation_and_new_checkpoint(self):
        legacy = dict(jieyi_data=dict(jid='team', season_score_reward={1: 1}))
        with Checkpoints(':memory:') as store:
            store.db.execute('INSERT INTO sync_state VALUES (?,?,?,?)',
                             (pid(1), LIVE_VERSION, 1, _dump(legacy)))
            for _ in range(2):
                props = store.load(pid(1), 1, CATALOG, LIVE_VERSION, {}, post_restore=restore_p8)
                self.assertEqual(props.snapshot_root('jieyi_data', View.OWNER)['season_score_reward'],
                                 {1: {1: 1}})
                self.assertEqual(props.snapshot_root('achievement', View.STORE)['season_claims'],
                                 {1: {1: 1}})
        with self.assertRaises(ValueError):
            CATALOG.validate(dict(jieyi_data=dict(season_score_reward={1: {'1': 1}})))


class Curves(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.draft = SimpleNamespace(draft_kill_rewards=True)
        cls.pure = SimpleNamespace(draft_kill_rewards=False)

    def test_all_levels_and_ids_are_monotone_with_both_switches(self):
        for field, ids in (('exp_id', (14120, *range(47201, 47226))),
                           ('silver_id', (14120,)), ('yueli_id', (14120,)), ('token_id', (58003,))):
            for curve in ids:
                values = [draft_rewards.amount(self.draft, field, curve, n) for n in range(1, 130)]
                self.assertGreater(values[0], 0)
                self.assertTrue(all(a < b for a, b in zip(values, values[1:])))
                for config in (None, self.pure, SimpleNamespace()):
                    self.assertIsNone(draft_rewards.amount(config, field, curve, 68))
        for no in range(47201, 47226):
            self.assertEqual(self.tw.get('rewards', no)['exp_id'], no)
        for invalid in (0, 130, True, 1.5):
            self.assertIsNone(draft_rewards.amount(self.draft, 'exp_id', 14120, invalid))
        self.assertIsNone(draft_rewards.amount(self.draft, 'exp_id', 2014, 68))
        self.assertIsNone(draft_rewards.amount(self.draft, 'token_id', 58004, 68))
        config = json.loads(draft_policy.PATH.read_text())
        config['reward_curves']['enabled'] = False
        with patch.object(draft_policy, 'load', return_value=draft_policy.parse(config)):
            self.assertIsNone(draft_rewards.amount(self.draft, 'exp_id', 14120, 68))
        config['reward_curves']['policy'] = ''
        with self.assertRaises(TableError):
            draft_policy.parse(config)

    def test_draft_cannot_supply_consumable_curves_or_install_tables(self):
        row = self.tw.get('rewards', 17106)
        self.assertGreater(draft_rewards.amount(self.draft, 'exp_id', row['exp_id'], 68), 0)
        with self.assertRaises(TableError):
            consumables._experience(self.tw, row, 68, None)
        for name in ('reward_exp', 'reward_money', 'reward_silver', 'reward_yueli'):
            self.assertNotIn(name, self.tw.rows)

    def test_daily_ledger_and_seal_count_only_delivered_exp(self):
        level = 68
        limit = self.tw.get('player_max_exp', level)['routine_exp_max_init']
        base = dict(level=level, exp=self.tw.level_start(level))
        events = {'today_richang_exp': limit-7}
        state = {'base': base, LOCAL: {'events': events}}
        def pay(config):
            return draft_rewards.grant_routine(state, self.tw, config, self.tw.get('rewards', 47225))
        self.assertIsNone(pay(self.pure))
        self.assertEqual(pay(self.draft), 7)
        self.assertEqual(pay(self.draft), 0)
        self.assertEqual(events['today_richang_exp'], limit)
        base['exp'] = level_cap.exp_ceiling(self.tw, level) - 1
        events.clear()
        self.assertEqual(pay(SimpleNamespace(level_cap=level, draft_kill_rewards=True)), 1)
        self.assertEqual(events['today_richang_exp'], 1)

    def test_repeats_and_sweeps_share_daily_allowance(self):
        world = SimpleNamespace(tw=self.tw, app=SimpleNamespace(config=self.draft))
        state = dict(base=dict(level=68, exp=self.tw.level_start(68)),
                     piaomiaolu=dict(ins_finish_today={}, ins_finish_before={100: 1}))
        stamp = int(datetime(2026, 3, 2, 12, tzinfo=day_play.TZ).timestamp())
        rules = piaomiaolu.load_rules(self.tw)
        for i, reward in enumerate((47201, 47225, 47225, 47225)):
            now = stamp + (86400 if i == 3 else i)
            before = state['base']['exp']
            piaomiaolu._repeat_exp(world, state, rules, reward, now)
            self.assertEqual(state['base']['exp'] > before, i != 2)
            state['piaomiaolu']['ins_finish_today'][i or 100] = now
