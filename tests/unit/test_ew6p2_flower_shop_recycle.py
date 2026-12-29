"""TW 63.1.1.79, EW6 #9. Archived rows and detached drafts only."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
import unittest

from hjyy.services import b1_bag_daily as daily, bag_decompose as salvage, day_play, mall
from hjyy.services.item_routing import destination
from hjyy.services.mail import INT64_MAX
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.b1_bag_daily import LIMITED
from hjyy.sync.live import CATALOG
from hjyy.sync.p7_life_craft import ELITE_CHEF
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.world = SimpleNamespace(tw=cls.tw)

    def setUp(self):
        self.state = {'base': dict(school=3, level=129, body_type=0)}
        self.items.initialize(self.state)

    def grant(self, no, count=1):
        self.items.grant(self.state, no, count)
        bag = self.state[destination(self.tw, no)]
        return next(key for key, item in item_entries(bag) if item['No'] == no)

    def test_shop_id_is_derived_only_for_the_owner_even_on_old_windows(self):
        verify_permissions(CATALOG)
        now = 1798564238  # EW6 restored-main-live, Yunmeng
        daily.refresh(self.state, self.tw, now, login=True)
        saved = deepcopy(self.state[LIMITED])
        private = {LIMITED: saved, 'base': {'caipinjifen': 30}}
        original = deepcopy(private)
        owner = CATALOG.project(private, View.OWNER)
        window = owner[LIMITED]
        self.assertEqual(owner['base']['caipinjifen'], 30)
        self.assertEqual(CATALOG.project(private, View.OBSERVER), {'base': {}})
        self.assertEqual(CATALOG.project(private, View.STORE), original)
        self.assertEqual(private, original)
        self.assertEqual(window['item_sort_list'], saved['item_sort_list'])
        self.assertEqual(len(window['item_sort_list']), self.tw.get('tlshop_settings', 1)['recommend_sum'])
        for key in window['item_sort_list']:
            self.assertNotIn('ID', saved[key])
            self.assertEqual(window[key], dict(saved[key], ID=key))
            row = self.tw.get('tlshop_items', int(window[key]['ID']))
            self.assertEqual(row['stuff_no'], window[key]['No'])
            self.assertNotEqual(row['stuff_no'], 500669)
            no, _ = day_play.split_bound(row['stuff_no'], self.tw)
            self.assertEqual(mall.check_purchase(self.state, self.tw, no, 1, now), mall.OK)

    def test_every_dish_refund_uses_the_archived_amount_and_bag(self):
        counts = Counter()
        expected = 0
        for no, row in self.tw.rows['stuff_items'].items():
            for rid in row.get('decompose', ()):
                scores = self.tw.rows['rewards'].get(rid, {}).get('gamescore', ())
                if not any(token == 65 for token, _, _ in scores):
                    continue
                with self.subTest(no=no):
                    ((token, low, high),) = scores
                    self.assertEqual((token, low), (65, high))
                    key = self.grant(no)
                    root = destination(self.tw, no)
                    result = salvage.decompose_one(self.world, self.state, key.encode(), 1)
                    self.assertEqual((result.err, result.returned), (0, {}))
                    expected += low
                    self.assertEqual(self.state['base']['caipinjifen'], expected)
                    self.assertNotIn(key, self.state[root])
                    counts[root] += 1
        self.assertEqual(counts, {NORMAL_BAG: 58, ELITE_CHEF: 245})

    def test_chef_cutoff_and_mixed_batch_keep_the_original_stack(self):
        key = self.grant(314051, 3)
        chef = self.grant(3158000)
        refund = self.grant(301015)
        ids = [k.encode() for k in (key, chef, refund)]
        cutoff = self.tw.get('stuff_items', 3158000)['shenchu_check']
        timestamp = int(datetime(*cutoff, tzinfo=day_play.TZ).timestamp())
        stack = self.state[ELITE_CHEF][chef]
        stack['stuff_add_ts'] = timestamp + 1
        before = deepcopy(self.state)
        self.assertEqual(salvage.decompose_many(self.world, self.state, ids).err,
                         salvage.CANNOT_DECOMPOSE)
        self.assertEqual(self.state, before)
        stack['stuff_add_ts'] = timestamp
        result = salvage.decompose_many(self.world, self.state, ids, [2, 1, 1])
        self.assertEqual((result.err, result.returned), (0, {301016: 1}))
        self.assertEqual(self.state['base']['caipinjifen'], 90)
        self.assertEqual(self.state[NORMAL_BAG][key]['wrap_count'], 1)
        self.assertNotIn(chef, self.state[ELITE_CHEF])

    def test_locks_ambiguous_instance_and_overflow_never_consume_a_stack(self):
        key = self.grant(314051)
        for lock in ('is_piled', 'locked', 'is_lock', 'lock_type', 'ts_sale_lock'):
            draft = deepcopy(self.state)
            draft[NORMAL_BAG][key][lock] = 1
            result = salvage.decompose_one(self.world, draft, key.encode(), 1)
            self.assertEqual((result.err, result.commit), (salvage.CANNOT_DECOMPOSE, None))
            self.assertIn(key, draft[NORMAL_BAG])
        self.state[ELITE_CHEF] = {key: self.state[NORMAL_BAG][key].copy()}
        self.assertEqual(salvage.decompose_one(self.world, self.state, key.encode(), 1).err,
                         salvage.BAD_ID)
        del self.state[ELITE_CHEF]
        self.state['base']['caipinjifen'] = INT64_MAX - 29
        before = deepcopy(self.state)
        result = salvage.decompose_one(self.world, self.state, key.encode(), 1)
        self.assertEqual((result.err, result.commit), (salvage.CANNOT_DECOMPOSE, None))
        self.assertEqual(self.state, before)

    def test_selection_is_required_and_only_one_reward_is_granted(self):
        key = self.grant(397993).encode()
        before = deepcopy(self.state)
        for idx in (False, None, -1, 2, b'0'):
            result = salvage.decompose_one(self.world, self.state, key, 1, idx)
            self.assertEqual(result.err, salvage.BAD_INPUT)
        self.assertEqual(salvage.decompose_many(self.world, self.state, [key]).err,
                         salvage.CANNOT_DECOMPOSE)
        self.assertEqual(self.state, before)
        result = salvage.decompose_one(self.world, self.state, key, 1, 1)
        self.assertEqual((result.err, result.returned), (0, {301820: 24}))
        self.assertEqual([v['No'] for _, v in item_entries(self.state[NORMAL_BAG])], [301820])
