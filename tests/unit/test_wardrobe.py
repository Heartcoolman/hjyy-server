from copy import deepcopy
import json
import random
import unittest

from hjyy.services.tables import Tables
from hjyy.services.wardrobe import DEFAULT, EQUIP, WARDROBE, Wardrobe, WardrobeError
from hjyy.sync.schema import View


class WardrobeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tables = Tables.load()
        cls.catalog = Wardrobe.load(tables=cls.tables)

    def setUp(self):
        self.data = dict(normal_stuffs_data={}, equip_views={'hide_weapon': False})

    def act(self, *command):
        self.catalog.apply(self.data, *command)

    def reject(self, *command):
        before = deepcopy(self.data)
        with self.assertRaises(WardrobeError):
            self.act(*command)
        self.assertEqual(self.data, before)

    def own(self, number):
        self.act('grant', self.catalog.views[number].ticket, 1)
        self.act('unlock', number)

    def test_table_validation_and_immutable_copy(self):
        doc = json.loads(DEFAULT.read_text(encoding='utf8'))
        catalog = Wardrobe.from_document(doc, tables=self.tables)
        doc['colors'][0]['rgb'][0] = 0
        self.assertNotEqual(catalog.colors[1][0], 0)
        self.assertTrue(catalog.test_only)
        self.assertEqual(catalog.items[1], self.tables.get('items', 1)['max_stack'])
        with self.assertRaises(TypeError):
            catalog.items[1] = 5
        for path, value in [
                (('test_only',), 1), (('version',), True), (('bag', 'capacity'), 0),
                (('items', 0, 'id'), 1), (('items', 0, 'max_stack'), True),
                (('colors', 0, 'rgb'), [0, 255, 256]), (('colors', 0, 'id'), 2),
                (('views', 0, 'slot'), 'missing'), (('views', 1, 'ticket'), 999),
                (('views', 0, 'colors'), [1, 1]), (('views', 0, 'colors'), [3])]:
            with self.subTest(path=path, value=value):
                broken = deepcopy(doc)
                target = broken
                for part in path[:-1]:
                    target = target[part]
                target[path[-1]] = value
                with self.assertRaises(WardrobeError):
                    Wardrobe.from_document(broken, tables=self.tables)

    def test_reject_bad_requests_without_initializing(self):
        for command in [('grant', 99, 1), ('grant', 1, -1), ('grant', 1, 0),
                        ('grant', True, 1), ('grant', 1, 2.0), ('grant', 1, True),
                        ('grant', 1, 2**65), ('grant', 1), ('weapon', 2), ('weapon', False),
                        ('wear', 91001), ('unlock', 92001), ('unlisted',), ('reset', 1)]:
            with self.subTest(command=command):
                self.reject(*command)
        self.assertNotIn('wardrobe', self.data)

    def test_split_merge_consume_and_reuse_index_without_reusing_id(self):
        self.act('grant', 91001, 7)
        self.act('grant', 91001, 4)
        first, second, last = self.data['normal_stuffs_data']
        self.assertEqual([r['wrap_count'] for r in self.data['normal_stuffs_data'].values()],
                         [5, 5, 1])
        self.reject('consume', last, 2)
        self.reject('consume', second, 0)
        self.act('consume', second, 5)
        self.act('grant', 91002, 1)
        bag = self.data['normal_stuffs_data']
        self.assertNotIn(second, bag)
        self.assertEqual(bag[max(bag)], dict(index=2, No=91002, wrap_count=1))
        self.reject('consume', second, 1)
        self.assertEqual(bag[first]['wrap_count'], 5)

    def test_full_bag_rolls_back_partial_merge_and_accepts_exact_fit(self):
        self.act('grant', 91001, 5 * self.catalog.capacity - 1)
        self.reject('grant', 91001, 2)
        self.reject('grant', 91002, 1)
        self.act('grant', 91001, 1)
        self.assertTrue(all(row['wrap_count'] == 5
                            for row in self.data['normal_stuffs_data'].values()))

    def test_mixed_stacks_conserve_totals(self):
        rng = random.Random(915)
        counts = dict.fromkeys(self.catalog.items, 0)
        for _ in range(300):
            bag = self.data['normal_stuffs_data']
            before = deepcopy(self.data)
            if bag and rng.random() < .4:
                instance = rng.choice(tuple(bag))
                row = bag[instance]
                amount = rng.randint(1, row['wrap_count'])
                self.act('consume', instance, amount)
                counts[row['No']] -= amount
            else:
                number, amount = rng.choice(tuple(counts)), rng.randint(1, 12)
                limit = self.catalog.items[number]
                space = (self.catalog.capacity - len(bag)) * limit + sum(
                    limit - row['wrap_count'] for row in bag.values() if row['No'] == number)
                if amount > space:
                    self.reject('grant', number, amount)
                    self.assertEqual(before, self.data)
                else:
                    self.act('grant', number, amount)
                    counts[number] += amount
            bag = self.data['normal_stuffs_data']
            self.assertEqual(len(bag), len({row['index'] for row in bag.values()}))
            actual = dict.fromkeys(counts, 0)
            for row in bag.values():
                actual[row['No']] += row['wrap_count']
            self.assertEqual(actual, counts)

    def test_unlock_consumes_only_one_matching_ticket(self):
        self.act('grant', 91001, 2)
        self.reject('unlock', 92002)
        self.act('unlock', 92001)
        self.reject('unlock', 92001)
        self.assertEqual(self.data['normal_stuffs_data'][1]['wrap_count'], 1)
        self.assertEqual(self.data['wardrobe']['unlocked'], {92001: 0})
        self.assertEqual(self.catalog.public(self.data), {'equip_views': {'hide_weapon': False}})

    def test_outfit_off_and_full_reset_restore_original_appearance(self):
        initial = dict(hide_weapon=True, standing_version=2, dress_views={})
        self.data['equip_views'] = deepcopy(initial)
        self.own(92001)
        self.act('wear', 92001)
        self.act('off', 92001)
        self.assertEqual(self.data['equip_views'], initial)
        self.reject('off', 92001)
        self.act('weapon', 0)
        self.act('wear', 92001)
        self.act('reset')
        self.assertEqual(self.data['equip_views'], initial)
        self.act('wear', 92001)
        self.assertIn(92001, self.data['equip_views']['dress_views'])

    def test_exclusive_hair_independent_accessory_and_hidden_weapon(self):
        for number in (92001, 92002, 92003, 92004):
            self.own(number)
            self.act('wear', number)
        self.act('weapon', 1)
        self.assertEqual(set(self.data['equip_views']['dress_views']), {92001, 92003, 92004})
        self.reject('off', 92002)
        self.act('off', 92003)
        self.act('wear', 92002)
        self.assertEqual(set(self.data['equip_views']['dress_views']), {92001, 92002})
        self.assertIs(self.data['equip_views']['hide_weapon'], True)

    def test_dye_rules_and_preview_matches_public_view(self):
        self.reject('dye', 92001, 1)
        self.reject('wear', 92001)
        self.own(92002)
        self.own(92003)
        self.reject('dye', 92003, 1)
        self.reject('dye', 92002, 2)
        self.reject('dye', 92002, True)
        self.reject('dye', 92002, 999)
        self.act('dye', 92002, 1)
        before = deepcopy(self.data)
        preview = self.catalog.preview(self.data, 'wear', 92002)
        self.assertEqual(self.data, before)
        self.act('wear', 92002)
        self.assertEqual(preview, self.catalog.public(self.data))
        preview['equip_views']['dress_views'][92002]['dyeing_color'].clear()
        self.assertEqual(self.data['equip_views']['dress_views'][92002]['dyeing_color'],
                         list(self.catalog.colors[1]))

    def test_legacy_checkpoint_preserves_metadata_and_other_roots(self):
        self.data['normal_stuffs_data'][b'old'] = dict(No=1, index=2, wrap_count=98, ts_got=1)
        untouched = self.data['base'] = {'gold': 42}
        original = deepcopy(self.data)
        self.catalog.restore(self.data)
        self.assertEqual(self.data, original)
        self.act('grant', 1, 2)
        self.assertIs(self.data['base'], untouched)
        self.assertEqual(self.data['normal_stuffs_data'][b'old']['ts_got'], 1)
        self.assertEqual(self.data['normal_stuffs_data'][b'old']['wrap_count'], 99)
        self.assertEqual(self.data['normal_stuffs_data'][1]['index'], 1)
        self.assertEqual(WARDROBE.project(self.data['wardrobe'], View.OBSERVER), {})
        self.assertEqual(self.catalog.public(self.data), {'equip_views': {'hide_weapon': False}})

    def test_refuse_to_overwrite_unmanaged_state(self):
        self.data['equip_views']['dress_views'] = {7: {'index': 1}}
        self.reject('reset')
        self.data['equip_views'] = {'hide_weapon': False, 'future_style': 45}
        self.reject('grant', 1, 1)

    def test_reject_inconsistent_state_before_commit_or_restore(self):
        self.own(92001)
        self.act('wear', 92001)
        self.act('dye', 92001, 2)
        self.act('grant', 91002, 6)
        original = self.data
        for change in (
                lambda d: d['normal_stuffs_data'][3].update(index=1),
                lambda d: d['normal_stuffs_data'][2].update(wrap_count=6),
                lambda d: d['wardrobe'].update(next_id=2),
                lambda d: d['wardrobe']['unlocked'].clear(),
                lambda d: d['wardrobe']['unlocked'].update({92001: 9}),
                lambda d: d['equip_views']['dress_views'][92001].update(index=2),
                lambda d: d['equip_views']['dress_views'][92001].update(dyeing_color=[4])):
            self.data = deepcopy(original)
            change(self.data)
            self.reject('reset')
            before = deepcopy(self.data)
            with self.assertRaises(WardrobeError):
                self.catalog.restore(self.data)
            self.assertEqual(self.data, before)
        self.data = deepcopy(original)
        self.data['equip_views'] = EQUIP.project(original['equip_views'], View.STORE)
        self.catalog.restore(self.data)
        self.assertEqual(self.data, original)
