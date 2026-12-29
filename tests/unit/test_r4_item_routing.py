"""Catalog routes and atomic legacy book repair, TW 63.1.1.79."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from hjyy.services import chamber, chapter_rules, day_play, item_routing, mail, secret_book
from hjyy.services.secret_book import BAG, BOOK_ROOT
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from hjyy.sync.snapshot import owner_fields


class CatalogRouting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.books = secret_book.SecretBookBag.load(cls.tw)
        cls.world = SimpleNamespace(tw=cls.tw)

    def setUp(self):
        self.state = dict(base=dict(level=89, school=1, exp=self.tw.level_start(89)))
        self.items.initialize(self.state)

    def test_every_book_template_and_wired_tabs(self):
        rows = self.tw.rows['stuff_items']
        numbers = [n for n, r in rows.items() if r.get('type') == 32 and r.get('subtype') in (20, 21)]
        self.assertEqual(len(numbers), 247)
        for n in numbers:
            state = {}
            self.items.grant(state, n, 1)
            self.assertEqual(self.books.total(state, n), 1)
            self.assertEqual(set(state), {BAG})
        samples = {303001: 'diamond', 301705: 'jingmai', 400211: 'task', 301401: 'normal',
                   384001: 'offline_work', 3171046: 'zongmen', 3147001: 'zhenfa', 3113001: 'xinde', 341077: 'identity',
                   3158900: 'elite_chef', 375001: 'mentor', 3167001: 'shenbing', 3168001: 'dragon_diamond'}
        for no, tab in samples.items():
            with self.subTest(tab=tab):
                root = tab + '_stuffs_data'
                self.items.grant(self.state, no, 1)
                wire = owner_fields(CATALOG.project(self.state, View.OWNER))
                self.assertTrue(any(isinstance(v, dict) and v.get('No') == no and v.get('wc') == 1
                                    for v in wire[root].values()))
                self.assertNotIn(root, CATALOG.project(self.state, View.OBSERVER))
        self.assertEqual(item_routing.destination(self.tw, 320000), NORMAL_BAG)

    def test_chamber_uses_live_special_tabs_for_both_directions(self):
        self.state['base']['gold'] = 10000000
        for no, root, config in ((341104, 'identity_stuffs_data', 27),
                                 (3168002, 'dragon_diamond_stuffs_data', 30)):
            self.state[root] = dict(capacity=self.tw.get('stuff_config', config)['initial_num'])
            price = self.tw.get('chamber_items', no)['price']
            for event in ('buy', 'sell'):
                self.assertEqual(chamber.handle(self.state, self.items, event, (no, 1, price), 1800000000)[0], 0)
                self.assertFalse(list(item_entries(self.state[NORMAL_BAG])))
                self.assertEqual(len(list(item_entries(self.state[root]))), int(event == 'buy'))

    def test_campaign_mail_and_bound_daily_items_share_slots(self):
        chapter_rules.award(self.state, self.world, self.tw.get('tasks', 20052))
        self.assertEqual(self.books.total(self.state, 321043), 1)
        mail.apply_reward(self.world, self.state, {'stuffs': {320028: 1, 10321047: 7}})
        day_play.grant(self.state, self.tw, {321047: 5, 10321047: 2}, bound=True)
        self.assertEqual(self.books.total(self.state, 320028), 1)
        self.assertEqual({s.get('bind', 0): s['wrap_count'] for _, s in item_entries(self.state[BAG])
                          if s['No'] == 321047}, {0: 5, 1: 9})
        self.assertEqual(self.state[NORMAL_BAG], {'capacity': self.items.slots})

    def test_repair_partial_stack_id_collision_and_repeat(self):
        a, b = 'a' * 24, 'b' * 24
        limit = self.books.limits(321047)[0]
        self.state[BAG] = {'capacity': 30, a: dict(No=321047, wrap_count=limit - 1, index=2)}
        self.state[NORMAL_BAG].update({
            a: dict(No=321047, wrap_count=3, index=1),
            b: dict(No=321047, wrap_count=3, index=2, bind=1, stuff_add_ts=123)})
        self.assertTrue(secret_book.restore(self.state, self.tw))
        target = self.state[BAG]
        self.assertEqual(target[a], dict(No=321047, wrap_count=limit, index=2))
        self.assertEqual(target[b], dict(No=321047, wrap_count=3, index=3, bind=1, stuff_add_ts=123))
        self.assertEqual(self.books.total(self.state, 321047), limit + 5)
        self.assertEqual(self.state[BOOK_ROOT]['secret_book_plan']['current_plan'], 1)
        before = deepcopy(self.state)
        self.assertFalse(secret_book.restore(self.state, self.tw))
        self.assertEqual(self.state, before)

    def test_full_bag_batch_rollback_and_repair_capacity(self):
        self.items.grant(self.state, 321047, self.books.slots * self.books.limits(321047)[0])
        before = deepcopy(self.state)
        with self.assertRaises(FieldError):
            day_play.grant(self.state, self.tw, {301401: 1, 320028: 1}, bound=True)
        self.assertEqual(self.state, before)
        with self.assertRaises(FieldError):
            item_routing.grant_stacks(self.state, self.tw, [(341077, 1), (320999, 1)], bind=1)
        self.assertEqual(self.state, before)
        self.state[NORMAL_BAG]['a' * 24] = dict(No=320028, wrap_count=1, index=1)
        secret_book.restore(self.state, self.tw)
        self.assertEqual(self.state[BAG]['capacity'], self.books.slots + 5)
        self.assertEqual(self.books.total(self.state, 320028), 1)

    def test_bag_metadata_is_copied_and_never_counts_as_inventory(self):
        self.items.grant(self.state, 375001, 1)
        root = 'mentor_stuffs_data'
        bag = self.state[root]
        bag.update(initialized=-1, migrate_from_normal_stuffs=False, auto_recycle_stuffs={'2_2_5': 1})
        wire = owner_fields({root: bag})[root]
        self.assertEqual(wire['count'], 1)
        self.assertEqual([v['No'] for _, v in item_entries(wire)], [375001])
        self.assertEqual(wire['auto_recycle_stuffs'], bag['auto_recycle_stuffs'])
        self.assertIsNot(wire['auto_recycle_stuffs'], bag['auto_recycle_stuffs'])

    def test_misplaced_stacks_migrate_atomically_and_do_not_clone(self):
        from hjyy.sync.p10_inventory import STAR_BAG
        rows = self.tw.get('renwuzhi_draw_card', 1)
        no = rows['stuff'][0]
        key = '1' * 24
        self.state[NORMAL_BAG][key] = dict(index=4, No=no, wrap_count=11, bind=1)
        self.assertTrue(item_routing.restore_tabs(self.state, self.tw))
        self.assertNotIn(key, self.state[NORMAL_BAG])
        self.assertEqual(self.state[STAR_BAG][key], dict(index=1, No=no, wrap_count=11, bind=1))
        self.assertFalse(item_routing.restore_tabs(self.state, self.tw))
        self.state[NORMAL_BAG][key] = dict(index=4, No=no, wrap_count=1)
        before = deepcopy(self.state)
        with self.assertRaises(FieldError):
            item_routing.restore_tabs(self.state, self.tw)
        self.assertEqual(self.state, before)

    def test_all_typed_grants_are_private_or_fail_before_write(self):
        from hjyy.services.tables import TableError
        from hjyy.sync.p10_inventory import STACK_TABS
        routes = self.tw.rows['stuff_item_no_to_type']
        for kind, (root, config) in STACK_TABS.items():
            number = next(n for n, r in routes.items() if r['stuff_type'] == kind
                          and n in self.tw.rows['stuff_items'])
            self.items.grant(self.state, number, 1)
            snapshot = owner_fields(CATALOG.project(self.state, View.OWNER))[root]
            self.assertEqual(snapshot['capacity'], self.tw.get('stuff_config', config)['initial_num'])
            self.assertEqual([d['No'] for _, d in item_entries(snapshot)], [number])
            self.assertNotIn(root, CATALOG.project(self.state, View.OBSERVER))
        for kind in item_routing._NON_STACK:
            number = next(n for n, r in routes.items() if r['stuff_type'] == kind
                          and n in self.tw.rows['stuff_items'])
            with self.assertRaises(TableError):
                self.items.grant(self.state, number, 1)
        self.assertEqual(list(item_entries(self.state[NORMAL_BAG])), [])
