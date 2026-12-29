"""Local grants using only the supplied TW templates and bag configuration."""
from collections import ChainMap, Counter
from copy import deepcopy
import unittest
from unittest.mock import patch
from uuid import uuid4

from hjyy.services.tables import TableError
from hjyy.services.item_routing import destination
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems, TaskItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError, LIVE, LIVE_VERSION
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints


class RealItemsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.normal = NormalItems.load(cls.tw)
        cls.tasks = TaskItems.load(cls.tw)

    def rejected(self, catalog, state, number, amount, error=FieldError):
        before = deepcopy(state)
        with self.assertRaises(error):
            catalog.grant(state, number, amount)
        self.assertEqual(state, before)

    def test_initial_capacity_and_template_coverage(self):
        self.assertEqual(self.normal.slots, 40)
        self.assertEqual(self.tasks.slots, 25)
        # stuff_consts.get_bag_name_by_type:785-860. Templates that
        # require skill objects, equipment attributes or a battle context
        # must not fall back to a normal bag. Pin each client destination
        # independently of the server's supported-tab list.
        special = {389: ('created_skill_seg_bag', 146), 394: ('skills.self_created_skills', 1),
                   301616: ('scs_view_stuffs_data', 1), 3192: ('mold_stuffs_data', 50),
                   3181: ('bw_battle_stuffs_data', 79), 3100: ('skill_stuffs_data', 44)}
        rejected = Counter()
        for catalog, table, size, usable in (
                (self.normal, 'stuff_items', 29427, 29427 - 36 - 321),
                (self.tasks, 'task_stuffs', 319, 317)):
            rows = self.tw.rows[table]
            self.assertEqual(len(rows), size)
            accepted = 0
            for key, row in rows.items():
                if catalog is self.tasks and 'wraplimit' not in row:
                    with self.assertRaises(TableError):
                        catalog.limits(key)
                    continue
                self.assertEqual(catalog.limits(key), (row.get('wraplimit', 1), row.get('carry_max_num')))
                isolated = {}
                catalog.initialize(isolated)
                root = destination(self.tw, key)
                if catalog is self.normal:
                    kind = self.tw.get('stuff_item_no_to_type', key)['stuff_type']
                    if kind in special:
                        self.assertEqual(root, special[kind][0])
                        self.rejected(catalog, isolated, key, 1, TableError)
                        rejected[kind] += 1
                        continue
                if root in ('shenbing_stuffs_data', 'dragon_diamond_stuffs_data') and (
                        row.get('is_shenbing_equip') or row.get('lsy_kind')
                        or key == self.tw.get('shenbing_misc', 1)['shenbing_tayin_item']):
                    # Unique rolls cannot be reconstructed from a template grant.
                    self.rejected(catalog, isolated, key, 1)
                    continue
                catalog.grant(isolated, key, 1)
                (_, stack), = item_entries(isolated[root])
                if root != catalog.bag:
                    self.assertFalse(list(item_entries(isolated[catalog.bag])))
                    self.assertGreater(isolated[root]['capacity'], 0)
                self.assertEqual(isolated[catalog.bag]['capacity'], catalog.slots)
                self.assertEqual((stack['No'], stack['wrap_count']), (key, 1))
                accepted += 1
            self.assertEqual(accepted, usable)
        self.assertEqual(rejected, {k: count for k, (_, count) in special.items()})

    def test_no_capacity_fallback_or_mismatched_template_ids(self):
        def overlay(name, key, **values):
            rows = self.tw.rows[name]
            changed = ChainMap({key: ChainMap(values, rows[key])}, rows)
            return TwData(ChainMap({name: changed}, self.tw.rows))

        for fields in ({'initial_num': False}, {'initial_num': 0}, {'no': 3}, {'num_cap': 0}):
            with self.assertRaises(TableError):
                NormalItems.load(overlay('stuff_config', 2, **fields))
        with self.assertRaises(TableError):
            TaskItems.load(TwData({'bag_rule': self.tw.rows['bag_rule']}))
        for fields in ({'no': 201043}, {'wraplimit': True}, {'wraplimit': 0}):
            catalog = NormalItems.load(overlay('stuff_items', 369001, **fields))
            self.rejected(catalog, {}, 369001, 1, TableError)

    def test_initialize_preserves_legacy_items_and_is_idempotent(self):
        for catalog, number in ((self.normal, 313001), (self.tasks, 400211)):
            state = {}
            catalog.grant(state, number, 2)
            original = state[catalog.bag]
            self.assertNotIn('capacity', original)
            key, = original
            entry = original[key]
            catalog.validate(state)
            catalog.initialize(state)
            self.assertIs(state[catalog.bag], original)
            self.assertIs(state[catalog.bag][key], entry)
            self.assertEqual(original['capacity'], catalog.slots)
            self.assertEqual(list(item_entries(original)), [(key, entry)])
            before = deepcopy(state)
            catalog.initialize(state)
            self.assertEqual(state, before)
            catalog.grant(state, number, 4)
            self.assertEqual(state[catalog.bag][key]['wrap_count'], 6)
            self.assertEqual(state[catalog.bag]['capacity'], catalog.slots)

    def test_capacity_does_not_consume_a_slot_and_survives_full_bag_reload(self):
        state = {}
        for catalog, number in ((self.normal, 313001), (self.tasks, 400211)):
            catalog.initialize(state)
            self.assertEqual(state[catalog.bag], {'capacity': catalog.slots})
            self.assertEqual(list(item_entries(state[catalog.bag])), [])
            size, _ = catalog.limits(number)
            catalog.grant(state, number, catalog.slots * size - 1)
            self.rejected(catalog, state, number, 2)
            catalog.grant(state, number, 1)
            stacks = list(item_entries(state[catalog.bag]))
            self.assertEqual(len(stacks), catalog.slots)
            self.assertEqual({r['index'] for _, r in stacks}, set(range(1, catalog.slots + 1)))
            self.assertTrue(all(r['wrap_count'] == size for _, r in stacks))
            self.assertEqual(state[catalog.bag]['capacity'], catalog.slots)
            self.rejected(catalog, state, number, 1)
        restored = LIVE.project(state, View.STORE)
        self.assertEqual(restored, state)
        for catalog in (self.normal, self.tasks):
            catalog.initialize(restored)
            catalog.validate(restored)
        self.assertEqual(restored, state)
        self.assertEqual(LIVE.project(restored, View.OWNER), state)
        self.assertEqual(LIVE.project(restored, View.OBSERVER), {})

    def test_invalid_bag_metadata_is_rejected_without_repairing_it(self):
        for catalog, number in ((self.normal, 313001), (self.tasks, 400211)):
            limits = (None, False, 0, catalog.slots + 1, float(catalog.slots), str(catalog.slots))
            for value in limits:
                state = {catalog.bag: {'capacity': value}}
                with self.assertRaisesRegex(FieldError, 'invalid_capacity'):
                    catalog.initialize(state)
                self.rejected(catalog, state, number, 1)
                self.assertEqual(state, {catalog.bag: {'capacity': value}})
            # Iteration skips named properties across all tabs. Persisted normal
            # and task bags still reject flags outside their own schema.
            for key, value in (('initialized', -1), ('migrate_from_normal_stuffs', False),
                               ('auto_recycle_stuffs', {'2_2_5': 1})):
                bad = {catalog.bag: {key: value}}
                self.assertEqual(list(item_entries(bad[catalog.bag])), [])
                with self.assertRaises(FieldError):
                    catalog.initialize(bad)
                self.assertEqual(bad, {catalog.bag: {key: value}})

    def test_in_memory_reload_upgrades_only_on_explicit_initialize_and_commit(self):
        entity = uuid4().bytes[:12]

        def create_legacy(data):
            self.normal.grant(data, 313001, 6)
            self.tasks.grant(data, 400211, 1)
            return b'ok'

        def initialize(data):
            self.normal.initialize(data)
            self.tasks.initialize(data)

        def add_stack(data):
            self.normal.grant(data, 313001, self.normal.limits(313001)[0])
            return b'ok'

        with Checkpoints(':memory:') as db:
            first = db.load(entity, 1, LIVE, LIVE_VERSION, {})
            db.execute(entity, first, 'legacy', create_legacy)
            previous = first.snapshot(View.OWNER)
            current = db.load(entity, 2, LIVE, LIVE_VERSION, {}, post_restore=initialize)
            restored = current.snapshot(View.OWNER)
            for catalog in (self.normal, self.tasks):
                bag = restored[catalog.bag]
                self.assertEqual(bag['capacity'], catalog.slots)
                self.assertEqual(dict(item_entries(bag)), previous[catalog.bag])
            self.assertEqual(db.load(entity, 3, LIVE, LIVE_VERSION, {}).snapshot(View.OWNER),
                             previous)
            db.execute(entity, current, 'stack', add_stack)
            rejoined = db.load(entity, 4, LIVE, LIVE_VERSION, {})
            after = rejoined.snapshot(View.OWNER)
            self.assertEqual(after, current.snapshot(View.OWNER))
            self.assertEqual(after[BAG], restored[BAG])
            self.assertEqual(after[NORMAL_BAG]['capacity'], self.normal.slots)
            self.assertEqual([r['wrap_count'] for _, r in item_entries(after[NORMAL_BAG])],
                             [9999, 6])
            self.assertEqual(rejoined.snapshot(View.OBSERVER), {})

    def test_normal_stacks_are_private_and_do_not_grant_appearance(self):
        state = {}
        self.normal.grant(state, 369001, 998)
        key, = state[NORMAL_BAG]
        self.assertRegex(key, r'^[a-f0-9]{24}$')
        self.normal.grant(state, 369001, 4)
        self.assertEqual(state[NORMAL_BAG][key], dict(No=369001, index=1, wrap_count=999))
        self.assertEqual(list(state[NORMAL_BAG].values())[1],
                         dict(No=369001, index=2, wrap_count=3))
        self.normal.grant(state, 201043, 11)
        self.assertEqual([r['wrap_count'] for r in state[NORMAL_BAG].values()], [999, 3, 10, 1])
        self.assertEqual(set(state), {NORMAL_BAG})
        self.assertEqual(LIVE.project(state, View.OWNER), state)
        self.assertEqual(LIVE.project(state, View.OBSERVER), {})
        recovered = LIVE.project(state, View.STORE)
        self.assertEqual(recovered, state)
        self.normal.validate(recovered)

    def test_local_command_limit_does_not_invalidate_existing_holdings(self):
        state = {}
        self.rejected(self.tasks, state, 700203, 2)
        for expected in range(1, 4):
            self.tasks.grant(state, 700203, 1)
            state = LIVE.project(state, View.STORE)
            self.tasks.validate(state)
            self.assertEqual(len(state[BAG]), expected)
        self.assertEqual(self.tasks.limits(700203), (1, 3))
        self.assertEqual(list(state[BAG].values()), [
            dict(No=700203, index=i, wrap_count=1, remain_use_times=0) for i in (1, 2, 3)])
        self.rejected(self.tasks, state, 700203, 1)
        self.tasks.grant(state, 400211, 1)
        list(state[BAG].values())[-1]['No'] = 700203
        with self.assertRaisesRegex(FieldError, 'over_limit'):
            self.tasks.validate(state)

    def test_independent_bags_and_first_free_slot(self):
        state = {}
        self.tasks.grant(state, 400211, 21)
        old = deepcopy(state[BAG])
        self.normal.grant(state, 201099, 3)
        self.assertEqual(old, state[BAG])
        del state[NORMAL_BAG][list(state[NORMAL_BAG])[1]]
        self.normal.grant(state, 201043, 1)
        self.assertEqual(list(state[NORMAL_BAG].values())[-1]['index'], 2)
        self.assertEqual([r['wrap_count'] for r in state[BAG].values()], [20, 1])
        self.assertEqual(LIVE.project(state, View.OBSERVER), {})
        self.assertEqual(LIVE.project(state, View.OWNER), state)
        self.assertEqual(LIVE.project(state, View.STORE), state)

    def test_capacity_failure_rolls_back_existing_merges_and_new_instances(self):
        for catalog, number in ((self.tasks, 400211), (self.normal, 201043)):
            size, _ = catalog.limits(number)
            full = size * catalog.slots
            self.rejected(catalog, {}, number, full + 1)
            state = {}
            catalog.grant(state, number, full - 1)
            self.rejected(catalog, state, number, 2)
            catalog.grant(state, number, 1)
            self.assertEqual(len(state[catalog.bag]), catalog.slots)
            self.assertEqual(sum(r['wrap_count'] for r in state[catalog.bag].values()), full)
            self.rejected(catalog, state, number, 1)
        with patch('hjyy.services.task_items.uuid4', return_value=uuid4()):
            self.rejected(self.normal, {}, 201099, 2)

    def test_missing_ordinary_stack_size_is_one(self):
        state = {}
        self.assertNotIn('wraplimit', self.tw.get('stuff_items', 206043))
        self.normal.grant(state, 206043, 2)
        self.assertEqual([v['wrap_count'] for _, v in item_entries(state[NORMAL_BAG])], [1, 1])
        self.rejected(self.normal, state, 206043, self.normal.slots)

    def test_missing_task_stack_sizes_wrong_table_and_invalid_grants(self):
        # Template lookup is still strict, but generic grants route task boxes.
        with self.assertRaises(TableError):
            self.normal.limits(700203)
        state = {}
        self.normal.grant(state, 700203, 1)
        self.assertEqual(set(state), {BAG})
        self.tasks.validate(state)
        for catalog, number in ((self.tasks, 409998), (self.tasks, 369001)):
            self.rejected(catalog, {}, number, 1, TableError)
        for number, amount in ((True, 1), (369001, False), (369001, 0), (369001, -1),
                               (369001, 1.0), (369001, 2**31), ('369001', 1)):
            self.rejected(self.normal, {}, number, amount)

    def test_invalid_checkpoint_blocks_addition_without_overwriting_it(self):
        state = {}
        self.normal.grant(state, 201099, 2)
        key = next(iter(state[NORMAL_BAG]))
        for name, value in (('No', True), ('index', 0), ('index', 2),
                            ('index', self.normal.slots + 1), ('wrap_count', 2),
                            ('wrap_count', False), ('remain_use_times', 0)):
            bad = deepcopy(state)
            bad[NORMAL_BAG][key][name] = value
            self.rejected(self.normal, bad, 201043, 1)
        self.rejected(self.normal, {NORMAL_BAG: None}, 201043, 1)
        self.rejected(self.normal, {NORMAL_BAG: {201099: state[NORMAL_BAG][key]}}, 201043, 1)
