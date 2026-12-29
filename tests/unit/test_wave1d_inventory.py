"""TW 63.1.1.79. Non-empty cleanup, reward accounting and time boundaries."""
from copy import deepcopy
from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from uuid import uuid4

from hjyy.services import b1_bag_daily as daily, bag_disposal, consumables, day_play
from hjyy.services import item_routing, level_cap, mail, p10_inventory, stacks
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync import b1_bag_daily as fields, store
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View

# stuff_consts:785–860,991–1018 and stuff_config. The last five tab paths
# have no production catalog root. Exercise real existing objects, never
# add them to NormalItems.grant or claim a full avatar login for these five.
TABS = {
    341: ('identity_stuffs_data', 27, 341001),
    375: ('mentor_stuffs_data', 24, 375001),
    384: ('offline_work_stuffs_data', 18, 384001),
    3103: ('jingmai_stuffs_data', 31, 301192),
    3113: ('xinde_stuffs_data', 17, 3113001),
    3158: ('elite_chef_stuffs_data', 28, 3158900),
    3171: ('zongmen_stuffs_data', 32, 3171001),
    389: ('created_skill_seg_bag', 9, 389001),
    394: ('skills.self_created_skills', 10, 394001),
    3102: ('activity_stuffs_data', 12, 3102001),
    3192: ('mold_stuffs_data', 36, 3192211),
    301616: ('scs_view_stuffs_data', 10, 301616),
}
SATURDAY = int(datetime(2027, 1, 16, 10, tzinfo=day_play.TZ).timestamp())


class Wave1D(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.world = SimpleNamespace(tw=cls.tw)

    def setUp(self):
        self.state = dict(base=dict(school=3, level=89, exp=self.tw.level_start(89), gold=0))
        self.items.initialize(self.state)
        daily.refresh(self.state, self.tw, SATURDAY)

    def grant(self, no, amount=1, bind=0):
        self.items.grant(self.state, no, amount, bind=bind)
        return next(k for k, v in item_entries(self.state[item_routing.destination(self.tw, no)])
                    if v['No'] == no and v.get('bind', 0) == bind)

    def test_twelve_populated_tabs_keep_bindings_instance_data_and_order(self):
        metadata = {
            389: dict(attrs={}, has_init=1), 394: dict(seg_0={'No': 389001}),
            3102: dict(activity_info={'flower_arrangement': {}}),
            3192: dict(enhance_level=1, main_citiao={}), 301616: dict(duration=1),
        }
        for kind, (path, config, no) in TABS.items():
            with self.subTest(tab=kind):
                initial = self.tw.get('stuff_config', config)['initial_num']
                bag = dict(capacity=initial)
                if kind == 375:
                    bag.update(initialized=-1, migrate_from_normal_stuffs=False)
                if kind == 394:
                    bag.update(common_cd_ts=0, common_cd_skill_id=0)
                state = {path: bag} if kind != 394 else dict(skills=dict(self_created_skills=bag))
                small, large, bound, special = [uuid4().hex[:24] for _ in range(4)]
                limit = self.tw.get('stuff_items', no).get('wraplimit', 1)
                bag[special] = dict(No=no, index=13, wrap_count=1,
                                    **metadata.get(kind, dict(stuff_add_ts=SATURDAY)))
                bag[bound] = dict(No=no, index=5, wrap_count=1, bind=1)
                bag[large] = dict(No=no, index=11, wrap_count=min(limit, 3))
                bag[small] = dict(No=no, index=3, wrap_count=1)
                before = deepcopy(bag)
                self.assertEqual(stacks.compact(state, self.items, kind), stacks.OK)
                expected = [small, bound, large, special] if limit == 1 else [large, bound, special]
                if limit != 1:
                    self.assertNotIn(small, bag)
                    before[large]['wrap_count'] += 1
                self.assertEqual(len(bag), len(before) - int(limit != 1))
                for index, key in enumerate(expected, 1):
                    self.assertEqual(bag[key], dict(before[key], index=index))
                for key in before.keys() - {small, large, bound, special}:
                    self.assertEqual(bag[key], before[key])
                # Exact checkpoint serialization, independent of the live root allowlist.
                restored = store._unpack(json.loads(store._dump(state)))
                self.assertEqual(restored, state)
                self.assertEqual(stacks.compact(restored, self.items, kind), stacks.OK)
                self.assertEqual(restored, state)
                if kind in (389, 394, 3192, 301616):
                    with self.assertRaises(TableError):
                        self.items.grant({}, no, 1)
                if kind == 3102:
                    self.assertEqual(item_routing.destination(self.tw, no), NORMAL_BAG)

    def test_sort_by_star_then_number_and_fill_from_smallest_without_overflow(self):
        self.grant(341001, 1)
        self.grant(341023, 1)
        self.grant(341002, 1)
        bag = self.state['identity_stuffs_data']
        size = self.items.limits(341001)[0]
        largest, rest = uuid4().hex[:24], uuid4().hex[:24]
        bag[largest] = dict(No=341001, wrap_count=size - 1, index=6)
        bag[rest] = dict(No=341001, wrap_count=2, index=10)
        self.assertEqual(stacks.compact(self.state, self.items, 341), stacks.OK)
        self.assertEqual(sorted((s['index'], s['No'], s['wrap_count']) for _, s in item_entries(bag)),
                         [(1, 341023, 1), (2, 341001, size), (3, 341001, 2), (4, 341002, 1)])
        self.assertEqual((bag[largest]['index'], bag[rest]['index']), (2, 3))

    def test_rejected_late_wrong_tab_and_colliding_slot_are_atomic(self):
        self.grant(341001, 3)
        bag = self.state['identity_stuffs_data']
        bag[uuid4().hex[:24]] = dict(No=341001, wrap_count=4, index=3)
        for no, index in ((384001, 4), (341002, 3)):
            key = uuid4().hex[:24]
            bag[key] = dict(No=no, wrap_count=1, index=index)
            before = deepcopy(self.state)
            self.assertEqual(stacks.compact(self.state, self.items, 341), stacks.BAD_TYPE)
            self.assertEqual(self.state, before)
            del bag[key]

    def test_recycle_only_actual_delta_not_old_stacks_locks_or_rearrangement(self):
        self.grant(304001, 5, 1)
        before = deepcopy(self.state[NORMAL_BAG])
        daily.set_recycle(self.state, self.tw, '2_2_5', True)
        stacks.relocate(self.state, self.items, 1, 9, split=2)
        daily.apply_recycle(self.state, self.tw, before)
        self.assertEqual(self.state['base']['gold'], 0)
        old = deepcopy(self.state[NORMAL_BAG])
        self.grant(304001, 2, 1)
        self.grant(304001, 3)
        bag = self.state[NORMAL_BAG]
        for index, field in enumerate(('locked', 'is_lock', 'ts_sale_lock', 'lock_type'), 10):
            bag[uuid4().hex[:24]] = dict(No=304001, index=index, bind=1, wrap_count=1, **{field: 1})
        intact = deepcopy(self.state)
        plan = bag_disposal.recycle_plan(self.state, self.tw, {NORMAL_BAG: old})
        self.assertEqual(plan[2], 2000)
        self.assertEqual(self.state, intact)
        daily.apply_recycle(self.state, self.tw, old)
        self.assertEqual(self.state['base']['gold'], 2000)
        self.assertEqual(daily._totals(self.state[NORMAL_BAG]), {(304001, 1): 9, (304001, 0): 3})

    def test_recycle_full_refund_overflow_and_no_recursive_conversion(self):
        for key in ('2_2_5', '2_2_6'):
            daily.set_recycle(self.state, self.tw, key, True)
        self.grant(305001, 1, 1)
        self.grant(201003, self.items.slots - 1)
        old = deepcopy(self.state)
        with self.assertRaises(FieldError) as exc:
            bag_disposal.grant_reward(self.world, self.state, {'stuffs': [(10305001, 1)]})
        self.assertEqual(exc.exception.reason, 'bag_full')
        self.assertEqual(self.state, old)
        key = next(k for k, v in item_entries(self.state[NORMAL_BAG]) if v['No'] == 201003)
        del self.state[NORMAL_BAG][key]
        bag_disposal.grant_reward(self.world, self.state, {'stuffs': [(10305001, 1)]})
        self.assertEqual(daily._totals(self.state[NORMAL_BAG])[304001, 1], 2)
        self.assertEqual(self.state['base']['gold'], 0)
        self.state['base']['gold'] = mail.INT64_MAX
        old = deepcopy(self.state)
        with self.assertRaises(mail.MailError):
            daily._reward(self.world, self.state, 46051)
        self.assertEqual(self.state, old)

    def test_bound_secret_pages_return_to_normal_only_when_opted_in(self):
        self.grant(321021, 1, 1)
        daily.set_recycle(self.state, self.tw, '2_2_7', True)
        item_routing.grant_stacks(self.state, self.tw, [(321021, 2)], bind=1, recycle=True)
        self.assertEqual(daily._totals(self.state['secret_book_stuffs_data']), {(321021, 1): 1})
        self.assertEqual(daily._totals(self.state[NORMAL_BAG]), {(301401, 0): 20})

    def test_experience_modes_daily_boundary_and_realm_seal(self):
        base = self.state['base']
        limit = self.tw.get('player_max_exp', base['level'])['routine_exp_max_init']
        self.state[fields.LOCAL].setdefault('events', {})['today_richang_exp'] = limit
        def use(no):
            key = self.grant(no)
            p10_inventory.use_multi(self.world, self.state, [key], [1])
        old = base['exp']
        for no, amount in ((500724, 10000), (500725, 1000), (505377, 880000)):
            use(no)
            old += amount
            self.assertEqual(self.state['base']['exp'], old)
        daily.refresh(self.state, self.tw, SATURDAY + 86400)
        use(500504)
        self.assertEqual(self.state['base']['exp'], old + 10000)
        self.assertEqual(self.state[fields.LOCAL]['events']['today_richang_exp'], 10000)
        for cap in (89, 129):
            ceiling = level_cap.exp_ceiling(self.tw, cap)
            self.state['base'].update(level=cap, exp=ceiling - 1)
            self.world.app = SimpleNamespace(config=SimpleNamespace(level_cap=cap))
            use(500724)
            self.assertEqual((self.state['base']['level'], self.state['base']['exp']), (cap, ceiling))

    def test_unresolved_curves_rating_fields_and_token_9_do_not_pay_gold_or_debit(self):
        normal = self.grant(504003)
        for no in (501062, 504010, 503031):
            other = self.grant(no)
            old = deepcopy(self.state)
            with self.assertRaises(p10_inventory.Refused) as exc:
                p10_inventory.use_multi(self.world, self.state, [normal, other], [1, 1])
            self.assertEqual(exc.exception.code, stacks.BAD_ITEM)
            self.assertEqual(self.state, old)

    def test_questions_issued_once_private_answer_keys_and_no_early_certificate(self):
        ren = self.state[fields.REN]
        self.assertEqual(len(ren['quests']), 10)
        self.assertTrue(all(k.startswith('1_') and self.tw.get('quest_data', k)['right_answer']
                            for k in ren['quests']))
        self.assertNotIn(fields.LOCAL, CATALOG.project(self.state, View.OWNER))
        def call(verb, *args, now=SATURDAY):
            return daily.exam(self.state, self.tw, 'rpc_keju_' + verb, args, now, 7)
        ids = list(ren['quests'])
        with self.assertRaises(daily.Refused):
            call('renshi_answer_quest', ids[0], 5)
        for i, qid in enumerate(ids):
            self.assertTrue(call('renshi_answer_quest', qid, 1)['is_right'])
            if i == 5:
                with self.assertRaises(daily.Refused):
                    call('renshi_fetch_stuff')
                daily.refresh(self.state, self.tw, SATURDAY, login=True)
                self.assertEqual(list(ren['quests']), ids)
        with self.assertRaises(daily.Refused):
            call('renshi_answer_quest', ids[0], 1)
        call('renshi_fetch_stuff')
        with self.assertRaises(daily.Refused):
            call('renshi_fetch_stuff')
        call('dishi_try_to_start')
        di = self.state[fields.DI]
        self.assertEqual(di['process'], 0)
        self.assertEqual(len(di['quests']), sum(self.tw.get('keju_config', 0)['npc_dati_shuliang']))
        first, second, *_ = di['quests']
        self.assertFalse(call('dishi_answer_quest', first, 2)['is_right'])
        self.assertEqual((di['process'], di['cost_ts']), (0, 30))
        call('dishi_answer_quest', second, 1)
        self.assertEqual(di['process'], 1)
        with self.assertRaises(daily.Refused):
            call('dishi_allow_navi', now=SATURDAY + 1770)
        daily.refresh(self.state, self.tw, SATURDAY + 7 * 86400)
        self.assertEqual(self.state[fields.REN]['right_count'], 0)
        self.assertFalse(self.state[fields.DI]['quests'])

    def test_expired_coupon_and_pve_threshold_do_not_authorize_a_second_box(self):
        for when in (SATURDAY, *[int(datetime(*v, tzinfo=day_play.TZ).timestamp()) for v in
                                 self.tw.get('welfare_newperson_help_config', 1)['activity_valid_time']]):
            with self.assertRaises(daily.Refused) as exc:
                daily.coupon(self.world, self.state, 1, when)
            self.assertEqual(exc.exception.code, daily.shop.CLOSED)
        with self.assertRaises(daily.Refused):
            daily.pve_progress(self.world, self.state, 1, 1, take_box=3068)
        # Only the server assignment is staged. Earn the score from zero.
        self.state['pvp_level'] = dict(pve_tasks=dict.fromkeys((1, 2, 3, 10, 15), 0))
        before = deepcopy(self.state)
        with self.assertRaises(daily.Refused):
            daily.pve_progress(self.world, self.state, 1, 1, take_box=3068)
        self.assertEqual(self.state, before)
        for n in (1, 2, 3, 10):
            daily.pve_progress(self.world, self.state, n, 1)
        daily.pve_progress(self.world, self.state, 15, 1, take_box=3068)
        before = deepcopy(self.state)
        for n in (3068, 3069):
            with self.assertRaises(daily.Refused):
                daily.pve_progress(self.world, self.state, 15, 1, take_box=n)
        self.assertEqual(self.state, before)
        daily.refresh(self.state, self.tw, SATURDAY + 7 * 86400)
        self.assertEqual(self.state['pvp_level']['pve_score'], 0)
        self.assertFalse(self.state['pvp_level']['pve_tasks'])
