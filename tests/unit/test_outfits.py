"""TW 63.1.1.79 try-on checks against the local typed export, without a client."""
from collections import ChainMap, Counter
from copy import deepcopy
from dataclasses import FrozenInstanceError
from types import MappingProxyType
import unittest

from hjyy.services.outfits import OutfitError, Outfits
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData


class OutfitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = Outfits(cls.tw)
        cls.huashan = MappingProxyType({'school': 1, 'body_type': 1, 'level': 1})
        cls.yunmeng = MappingProxyType({'school': 3, 'body_type': 0, 'level': 1})

    def reject(self, reason, *args, **kwargs):
        with self.assertRaises(OutfitError) as error:
            self.catalog.plan(*args, **kwargs)
        self.assertEqual(error.exception.reason, reason)
        self.assertEqual(str(error.exception), reason)

    def test_full_catalog_is_queryable_and_keeps_assets_private(self):
        infos = [self.catalog.info(key) for key in self.tw.rows['equip_views']]
        self.assertEqual(len(infos), 3306)
        self.assertEqual(sum(i.meshes_valid for i in infos), 245)
        self.assertEqual(sum(i.view_type in (1, 2, 6, 7) and i.meshes_valid
                             and bool(i.verified_items) for i in infos), 108)
        for info in infos:
            self.assertFalse(hasattr(info, 'meshes'))
            self.assertTrue(set(info.verified_items) <= set(info.unlock_stuff_no)
                            & set(info.mapped_items))
        with self.assertRaises(FrozenInstanceError):
            infos[0].view_type = 7

    def test_real_suit_matrix_all_school_and_body_pairs(self):
        passed = Counter()
        selected = set()
        for school, row in self.tw.rows['school_show'].items():
            for body in row['bodytype']:
                base = {'school': school, 'body_type': body}
                for suit, views in ((38, (160, 161)), (43, (175, 176)), (45, (181, 182))):
                    with self.subTest(school=school, body=body, suit=suit):
                        self.assertEqual(self.catalog.suit(suit), views)
                        if (suit == 43 and body in (0, 2)) or (suit == 45 and body in (1, 3)):
                            self.reject('ineligible', base, views, {}, views)
                            with self.assertRaisesRegex(OutfitError, 'ineligible'):
                                self.catalog.suit(suit, base=base)
                            continue
                        self.assertEqual(self.catalog.suit(suit, base=base), views)
                        result = self.catalog.plan(base, set(views), {}, views)
                        self.assertEqual(result, {views[0]: {'index': 6}, views[1]: {'index': 7}})
                        self.catalog.validate(base, views, result)
                        self.assertEqual(self.catalog.plan(base, views, result, views,
                                                           take_off=True), {})
                        passed[suit] += 1
                        if school in (1, 3):
                            selected.add((school, body, suit))
        self.assertEqual(passed, {38: 22, 43: 11, 45: 11})
        self.assertEqual(selected, {(1, 1, 38), (1, 0, 38), (3, 0, 38), (3, 2, 38),
                                    (1, 1, 43), (1, 0, 45), (3, 0, 45), (3, 2, 45)})

    def test_suit_lookup_distinguishes_variants_and_preview_support(self):
        suites = [self.catalog.suit(n) for n in self.tw.rows['equip_view_suits']]
        self.assertEqual(len(suites), 543)
        self.assertEqual(sum(len(row) == 4 for row in suites), 6)
        self.assertEqual(self.catalog.suit(217, base=self.huashan), (481, 482))
        self.assertEqual(self.catalog.suit(217, base=self.yunmeng), (483, 484))
        self.assertEqual(self.catalog.plan(self.huashan, {481, 482}, {}, [481, 482]),
                         {481: {'index': 6}, 482: {'index': 7}})
        self.assertEqual(self.catalog.plan({'school': 2, 'body_type': 1}, {4}, {}, [4]),
                         {4: {'index': 4}})
        self.reject('ineligible', {'school': 2, 'body_type': 1}, {177}, {}, [177])
        self.reject('unverified_item', self.huashan, {317}, {}, [317])
        for number in (1593, 1632):
            self.assertIn(number, self.tw.rows['cloth3_color'])
            self.assertEqual(self.catalog.plan(self.huashan, {number}, {}, [number]),
                             {number: {'index': 7}})

    def test_every_suit_and_body_pair_classified_or_round_tripped(self):
        outcomes, counts = Counter(), Counter()
        suites, items, views = {}, set(), set()
        for school, row in self.tw.rows['school_show'].items():
            for body in row['bodytype']:
                base = {'school': school, 'body_type': body}
                for key in self.tw.rows['equip_view_suits']:
                    try:
                        asked = self.catalog.suit(key, base=base)
                        # Per-case grants are local to this isolated coverage test.
                        owned = frozenset(asked)
                        result = self.catalog.plan(base, owned, {}, asked)
                    except OutfitError as exc:
                        outcomes[exc.reason] += 1
                        continue
                    outcomes['passed'] += 1
                    counts[school, body] += 1
                    suites[key] = len(asked)
                    views.update(asked)
                    for number in asked:
                        items.update(self.catalog.eligible_items(base, number))
                    self.assertEqual(set(result), owned)
                    self.catalog.validate(base, owned, result)
                    self.assertFalse(self.catalog.plan(base, owned, result, asked, take_off=True))
        # 31 suits x 22 school/body pairs now have a missing native shader.
        self.assertEqual(outcomes, {'passed': 7204, 'ineligible': 3642, 'unsafe_resource': 682,
                                    'unverified_item': 418})
        self.assertEqual(Counter(suites.values()), {2: 457, 1: 12})
        self.assertEqual((len(views), len(items)), (938, 1413))
        self.assertEqual([counts[pair] for pair in ((1, 1), (1, 0), (3, 0), (3, 2))],
                         [332, 332, 327, 327])

    def test_direct_items_do_not_grant_the_opposite_gender_or_confer_ownership(self):
        male, female = self.catalog.info(175), self.catalog.info(181)
        self.assertIn(201045, male.mapped_items)
        self.assertIn(201045, female.verified_items)
        self.assertNotIn(201045, self.catalog.eligible_items(self.huashan, 175))
        self.assertIn(201043, self.catalog.eligible_items(self.huashan, 175))
        self.assertIn(201005, self.catalog.eligible_items(self.yunmeng, 25))
        self.reject('locked', self.huashan, male.verified_items, {}, [175])
        self.reject('locked', self.huashan, {175}, {}, [175, 176])
        self.reject('ineligible', self.huashan, {25}, {}, [25])
        self.reject('ineligible', self.yunmeng, {15}, {}, [15])

    def test_slots_replace_atomically_and_leave_unrelated_entries_untouched(self):
        owned = frozenset((15, 16, 160, 161, 175, 176))
        old = self.catalog.plan(self.huashan, owned, {}, [15, 16])
        self.assertEqual(old, {15: {'index': 1}, 16: {'index': 2}})
        for invalid in ([15, 160], [16, 161], [160, 175], [176, 161]):
            self.reject('slot_conflict', self.huashan, owned, old, invalid)
        self.reject('not_worn', self.huashan, owned, old, [15, 161], take_off=True)
        changed = self.catalog.plan(self.huashan, owned, old, [160])
        self.assertEqual(changed, {16: {'index': 2}, 160: {'index': 6}})
        self.assertIsNot(changed[16], old[16])
        self.assertEqual(self.catalog.plan(self.huashan, owned, changed, [15]), old)
        self.assertEqual(self.catalog.plan(self.huashan, owned, changed, [160]), changed)
        changed[16]['index'] = 9
        self.assertEqual(old, {15: {'index': 1}, 16: {'index': 2}})

    def test_reject_corrupted_checkpoints_and_malformed_requests(self):
        worn = {160: {'index': 6}}
        for current in ({160: {'index': 7}}, {160: {'index': 6, 'dyeing_color': [1]}},
                        {160: {}}, {160: None}, {15: {'index': True}}):
            self.reject('invalid_worn', self.huashan, {15, 160}, current, [160])
        self.reject('locked', self.huashan, {15}, worn, [15])
        self.reject('invalid_ownership', self.huashan, {True}, {}, [1])
        self.reject('invalid_school', {'school': True, 'body_type': 1}, {160}, {}, [160])
        for body in (False, 3, -1, 1.0, '1', None):
            self.reject('invalid_body', {'school': 1, 'body_type': body}, {160}, {}, [160])
        for invalid in (160, [True], [160, 160], [], [160.0], [2**31], {'nos': [160]}, [[160]]):
            self.reject('arguments', self.huashan, {160}, worn, invalid)
        self.reject('arguments', self.huashan, {160}, worn, [160], take_off=1)
        self.reject('unknown_view', self.huashan, {92001}, {}, [92001])
        self.assertEqual(worn, {160: {'index': 6}})

    def test_table_inconsistencies_cannot_authorize_a_view(self):
        def overlay(table, key, **fields):
            rows = self.tw.rows[table]
            changed = ChainMap({key: ChainMap(fields, rows[key])}, rows)
            return Outfits(TwData(ChainMap({table: changed}, self.tw.rows)))

        for fields in ({'body_require': (0,)}, {'school_require': (3,)},
                       {'level_require': 2}, {'subtype': 2}, {'no': 1}):
            with self.assertRaisesRegex(OutfitError, 'unverified_item'):
                overlay('stuff_items', 201099, **fields).plan(self.huashan, {160}, {}, [160])
        for fields in ({'meshes': ('',)}, {'forbid_yulan': 1}, {'festival_only': 1}):
            with self.assertRaisesRegex(OutfitError, 'unverified_preview'):
                overlay('equip_views', 160, **fields).plan(self.huashan, {160}, {}, [160])
        with self.assertRaisesRegex(OutfitError, 'invalid_table'):
            overlay('equip_views', 160, body_require=(False,)).info(160)
        with self.assertRaisesRegex(OutfitError, 'invalid_suit'):
            overlay('equip_view_suits', 38, item_ids=(160, 176)).suit(38)

    def test_partial_stack_expiry_and_permanent_unlock(self):
        from hjyy.sync.snapshot import owner_fields

        state = dict(base=self.yunmeng, equip_views={'hide_weapon': False})
        items = NormalItems.load(self.tw)
        items.initialize(state)
        self.catalog.restore_live(state, 0)
        equip = state['equip_views']
        for source, no in ((201045, 181), (202096, 182)):
            items.grant(state, source, 2)
            key = next(k for k, row in item_entries(state[NORMAL_BAG]) if row['No'] == source)
            self.assertEqual(self.catalog.unlock(state, key, 0), no)
            with self.assertRaisesRegex(OutfitError, 'already_unlocked'):
                self.catalog.unlock(state, key, 0)
            bag = owner_fields(state)[NORMAL_BAG]
            self.assertEqual(bag[key]['wc'], 1)
            self.assertEqual(bag['count'], len(equip['has_views']))
        expiry = self.tw.get('stuff_items', 201045)['add_time_num'] * 86400
        self.assertEqual(equip['has_views'], {181: expiry, 182: -1})
        equip['dress_views'] = self.catalog.plan(self.yunmeng, equip['has_views'], {}, [181, 182])
        self.catalog.restore_live(state, expiry - 1)
        self.assertEqual(set(equip['dress_views']), {181, 182})
        self.catalog.restore_live(state, expiry)
        self.assertEqual(equip['has_views'], {182: -1})
        self.assertEqual(set(equip['dress_views']), {182})

    def test_visible_direct_weapon_sources(self):
        items = NormalItems.load(self.tw)
        activated = set()
        for no, row in self.tw.rows['equip_views'].items():
            if row['view_type'] != 4 or row.get('is_show') or row.get('is_independent'):
                continue
            style = self.catalog.info(no)
            if not style.meshes_valid or not style.verified_items:
                continue
            school, = style.school_require
            base = dict(school=school, body_type=self.tw.get('school_show', school)['bodytype'][0], level=1)
            for source in self.catalog.eligible_items(base, no):
                item = self.tw.get('stuff_items', source)
                self.assertEqual((item['meshes'], item['unlock_mode'], item['add_time_num']), (no, 1, 30))
                state = dict(base=base, equip_views={'hide_weapon': False})
                items.initialize(state)
                self.catalog.restore_live(state, 0)
                items.grant(state, source, 1)
                (key, _), = item_entries(state[NORMAL_BAG])
                self.assertEqual(self.catalog.unlock(state, key, 0), no)
                self.assertEqual(state['equip_views']['has_views'], {no: item['add_time_num'] * 86400})
                self.assertNotIn(key, state[NORMAL_BAG])
                activated.add(source)
        self.assertEqual(len(activated), 75)

    def test_weapon_variant_is_private_to_one_school_and_expires_by_view(self):
        items = NormalItems.load(self.tw)
        for base, sources, views in ((self.huashan, (203023, 203003), (63, 33)),
                                     (self.yunmeng, (203025, 203005), (68, 28))):
            state = dict(base=dict(base), equip_views={'hide_weapon': False})
            self.catalog.restore_live(state, 0)
            items.initialize(state)
            equip = state['equip_views']
            owned = equip['has_views']

            def add(source):
                items.grant(state, source, 1)
                return next(key for key, stack in item_entries(state[NORMAL_BAG]) if stack['No'] == source)

            other = 203025 if base == self.huashan else 203023
            wrong = add(other)
            before = deepcopy(state)
            with self.assertRaisesRegex(OutfitError, 'ineligible'):
                self.catalog.unlock(state, wrong, 0)
            self.assertEqual(state, before)
            for start, (source, no) in enumerate(zip(sources, views, strict=True)):
                self.assertEqual(self.catalog.unlock(state, add(source), start), no)
                self.assertEqual(set(owned), set(views[:start+1]))
                equip['dress_views'] = self.catalog.plan(base, owned, equip['dress_views'], [no])
                self.assertEqual(equip['dress_views'], {no: {'index': 4}})
            self.reject('slot_conflict', base, owned, equip['dress_views'], list(views))
            first, second = views
            expiry = self.tw.get('stuff_items', sources[0])['add_time_num'] * 86400
            again = add(sources[0])
            before = deepcopy(state)
            with self.assertRaisesRegex(OutfitError, 'already_unlocked'):
                self.catalog.unlock(state, again, expiry - 1)
            self.assertEqual(state, before)
            self.catalog.restore_live(state, expiry - 1)
            self.assertEqual(owned, {first: expiry, second: expiry + 1})
            self.catalog.restore_live(state, expiry)
            self.assertEqual(owned, {second: expiry + 1})
            self.assertEqual(equip['dress_views'], {second: {'index': 4}})
            self.reject('locked', base, owned, equip['dress_views'], [first])
            self.catalog.restore_live(state, expiry + 1)
            self.assertEqual((owned, equip['dress_views']), ({}, {}))
            self.assertEqual(self.catalog.unlock(state, again, expiry + 1), first)
            self.assertEqual(owned, {first: 2 * expiry + 1})

    def test_weapon_days_do_not_enable_other_slots_or_hidden_sources(self):
        items = NormalItems.load(self.tw)
        state = dict(base=dict(self.huashan), equip_views={'hide_weapon': False})
        self.catalog.restore_live(state, 0)
        items.initialize(state)
        rows = self.tw.rows['equip_views']
        hidden = ChainMap({63: ChainMap({'is_show': rows[177]['is_show']}, rows[63])}, rows)
        changed = Outfits(TwData(ChainMap({'equip_views': hidden}, self.tw.rows)))
        for source, catalog in ((201023, self.catalog), (202023, self.catalog), (203023, changed)):
            items.grant(state, source, 1)
            key = next(k for k, stack in item_entries(state[NORMAL_BAG]) if stack['No'] == source)
            before = deepcopy(state)
            with self.assertRaisesRegex(OutfitError, 'unsupported_duration'):
                catalog.unlock(state, key, 0)
            self.assertEqual(state, before)
