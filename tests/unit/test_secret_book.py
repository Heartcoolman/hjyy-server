"""TW secret book progression, schema, bonuses and active-panel updates."""
from copy import deepcopy
from unittest.mock import patch
import unittest

from hjyy.services import equipment, growth, secret_book, stacks
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, LIVE, FieldError
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions

BAG = secret_book.BAG
BOOK = secret_book.BOOK_ROOT
PIECE = 321001
BOOK_NO = 320001


def items_of(state, bag):
    return [(key, item) for key, item in item_entries(state[bag])]


def count_of(state, bag, no):
    return sum(item['wrap_count'] for _, item in item_entries(state[bag])
               if item.get('No') == no)


class SecretBookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        growth.check_tables(cls.tw)
        cls.normal = NormalItems.load(cls.tw)
        cls.bag = secret_book.SecretBookBag.load(cls.tw)

    def character(self, level=60, school=1, gold=0):
        state = dict(base=dict(school=school, level=level, exp=self.tw.level_start(level)),
                     attr=dict(HP=100, HP_MAX=100))
        equipment.initialize(state, self.tw)
        self.normal.initialize(state)
        self.bag.initialize(state)
        growth.initialize(state, self.tw)
        if gold:
            state['base']['gold'] = gold
        return state

    def book_ids(self, state):
        return [key for key, item in state.get(BOOK, {}).items()
                if isinstance(item, dict) and 'No' in item]

    def activate(self, state, number):
        # Ensure the bag can hold a whole book even for tests that only grant it.
        self.bag.grant(state, number, 1)
        self.assertEqual(secret_book.activate(state, self.tw, number),
                         secret_book.E_SECRET_BOOK_OK)
        return [key for key, item in state[BOOK].items()
                if isinstance(item, dict) and item.get('No') == number][0]

    def assert_unchanged(self, state, before, err, expected):
        self.assertEqual(err, expected)
        self.assertEqual(state, before)

    def test_schema_permissions_and_authoritative_environment(self):
        verify_permissions(CATALOG)
        for root in (BOOK, BAG):
            rule = CATALOG.children[root]
            self.assertEqual(int(rule.flags), 10)
            self.assertTrue(rule.allows(View.OWNER))
            self.assertTrue(rule.allows(View.STORE))
            self.assertFalse(rule.allows(View.OBSERVER))
        self.assertEqual((self.bag.slots, self.bag.max_slots), (30, 2000))
        self.assertEqual(self.tw.get('secret_book', BOOK_NO)['piece'], 50)
        self.assertEqual(self.tw.get('secret_book', BOOK_NO)['piece_type'], PIECE)
        state = self.character()
        state[BOOK] = {'secret_book_plan': {
            'current_plan': 1, 'last_switch_ts': 0, 1: {}, 2: {}, 3: {}},
            'dunwu_total_times': 0}
        state[BOOK]['a' * 24] = dict(
            ID='a' * 24, No=BOOK_NO, equiped=0, level=1, enhance_level=0,
            expire_ts=-1, dunwu_level=0, refine_attr=[], temp_refine_attr=[])
        CATALOG.validate(state)
        peer = CATALOG.project(state, View.OBSERVER)
        self.assertNotIn(BOOK, peer)
        self.assertNotIn(BAG, peer)
        # The 47 formula leaves consumed by growth are all present in the graph.
        leaves = set()
        for node in __import__('hjyy.services.formula', fromlist=['graphs']).graphs()['player']['nodes']:
            if isinstance(node, (list, tuple)):
                leaves.update(x for x in node if isinstance(x, str) and x.startswith('BOOK_'))
        self.assertEqual(secret_book.BOOK_FIELDS, {name[5:] for name in leaves})
        self.assertEqual(len(leaves), 47)

    def test_full_compound_activate_collection_plan_and_switch(self):
        state = self.character(60, 1)
        baseline = deepcopy(state['attr'])
        base_xiuwei = state['attr']['XIUWEI']
        self.bag.grant(state, PIECE, 50)
        self.assertEqual(count_of(state, BAG, PIECE), 50)
        self.assertEqual(secret_book.compound(state, self.tw, BOOK_NO),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(count_of(state, BAG, PIECE), 0)
        self.assertEqual(count_of(state, BAG, BOOK_NO), 1)
        # Insufficient pieces are rejected without further mutation.
        before = deepcopy(state)
        self.assert_unchanged(state, before, secret_book.compound(state, self.tw, BOOK_NO),
                              secret_book.E_SECRET_BOOK_NO_ENOUGH_PIECE)
        self.assertEqual(secret_book.activate(state, self.tw, BOOK_NO),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(count_of(state, BAG, BOOK_NO), 0)
        book_id, = self.book_ids(state)
        self.assertRegex(book_id, r'^[0-9a-f]{24}$')
        self.assertEqual(state[BOOK][book_id], dict(
            ID=book_id, No=BOOK_NO, equiped=0, level=1, enhance_level=0, expire_ts=-1,
            dunwu_level=0, refine_attr=[], temp_refine_attr=[]))
        plan = state[BOOK]['secret_book_plan']
        self.assertEqual((plan['current_plan'], plan['last_switch_ts']), (1, 0))
        self.assertEqual((plan[1], plan[2], plan[3]), ({}, {}, {}))
        self.assertEqual(state[BOOK]['dunwu_total_times'], 0)

        # Collection attributes apply immediately even while unequipped.
        self.assertEqual(state['attr']['HP_MAX'], baseline['HP_MAX'] + 63)
        self.assertEqual(state['attr']['P_DEF'], baseline['P_DEF'] + 4)
        self.assertGreater(state['attr']['XIUWEI'], base_xiuwei)
        collected = deepcopy(state['attr'])
        before = deepcopy(state)
        self.assertEqual(secret_book.activate(state, self.tw, BOOK_NO),
                         secret_book.E_SECRET_BOOK_HAS_ACTIVATE)
        self.assertEqual(state, before)

        # Slot 2 needs level 70; slot 1 equips at level 60.
        before = deepcopy(state)
        for invalid in (
                (1, {book_id: 2}), (0, {book_id: 1}), (4, {book_id: 1}),
                (1, {book_id: 0}), (1, {book_id: 6}), (1, {book_id: True}),
                (1, {book_id: '1'}), (1, []), (True, {book_id: 1}), ('1', {book_id: 1}),
                (1, {'f' * 24: 1}), (1, {book_id: 1, 'b' * 24: 2})):
            self.assert_unchanged(state, before, secret_book.plan_save(state, self.tw, *invalid),
                                  secret_book.E_SECRET_BOOK_EQUIP_FAILED)
        self.assertEqual(secret_book.plan_save(state, self.tw, 1, {book_id: 1}),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(state[BOOK][book_id]['equiped'], 1)
        self.assertEqual(plan[1], {book_id: 1})
        self.assertEqual(state['attr']['HP_MAX'], baseline['HP_MAX'] + 253)
        self.assertEqual(state['attr']['P_DEF'], baseline['P_DEF'] + 18)
        self.assertGreater(state['attr']['XIUWEI'], collected['XIUWEI'])
        equipped = deepcopy(state['attr'])

        # Saving an empty non-current plan leaves the active equipment untouched.
        self.assertEqual(secret_book.plan_save(state, self.tw, 2, {}),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(state[BOOK][book_id]['equiped'], 1)
        self.assertEqual(state['attr'], equipped)
        self.assertEqual(plan[2], {})
        # Switch to plan 2: equipment drops, collection remains.
        self.assertEqual(secret_book.plan_switch(state, self.tw, 2, now=100),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual((plan['current_plan'], plan['last_switch_ts']), (2, 100))
        self.assertEqual(state[BOOK][book_id]['equiped'], 0)
        self.assertEqual(state['attr'], collected)
        # 3s cooldown; exact boundary is allowed.
        before = deepcopy(state)
        for now in (100, 101, 102):
            self.assert_unchanged(state, before,
                                  secret_book.plan_switch(state, self.tw, 1, now=now),
                                  secret_book.E_SECRET_BOOK_PLAN_SWITCH_IN_CD)
        self.assertEqual(secret_book.plan_switch(state, self.tw, 1, now=103),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual((plan['current_plan'], plan['last_switch_ts']), (1, 103))
        self.assertEqual(state[BOOK][book_id]['equiped'], 1)
        self.assertEqual(state['attr'], equipped)
        before = deepcopy(state)
        for invalid in ((1,), (0,), (4,), (True,), ('1',)):
            self.assert_unchanged(state, before,
                                  secret_book.plan_switch(state, self.tw, invalid[0], now=200),
                                  secret_book.E_SECRET_BOOK_PLAN_SWITCH_FAILED)
        # Bytes book IDs are accepted and stored as text.
        self.assertEqual(secret_book.plan_save(state, self.tw, 3, {book_id.encode('ascii'): 1}),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(plan[3], {book_id: 1})

    def test_plan_save_school_exclusion_and_lock_rules(self):
        # Wrong school and missing school restriction.
        state = self.character(70, 1)
        alien = self.activate(state, 320006)  # school 2 book
        own = self.activate(state, BOOK_NO)
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              secret_book.plan_save(state, self.tw, 1, {alien: 1}),
                              secret_book.E_SECRET_BOOK_EQUIP_FAILED)
        # Books sharing exclude_id cannot be equipped together.
        first = self.activate(state, 320077)
        second = self.activate(state, 320083)
        before = deepcopy(state)
        self.assert_unchanged(
            state, before,
            secret_book.plan_save(state, self.tw, 1, {first: 1, second: 2}),
            secret_book.E_SECRET_BOOK_EQUIP_FAILED)
        # Duplicate slots are rejected before writing anything.
        before = deepcopy(state)
        self.assert_unchanged(
            state, before,
            secret_book.plan_save(state, self.tw, 1, {own: 1, first: 1}),
            secret_book.E_SECRET_BOOK_EQUIP_FAILED)
        # Slot 1 succeeds at 70; slot 5 additionally needs rebirth 1.
        self.assertEqual(secret_book.plan_save(state, self.tw, 1, {own: 1}),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(state[BOOK][own]['equiped'], 1)
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              secret_book.plan_save(state, self.tw, 2, {first: 5}),
                              secret_book.E_SECRET_BOOK_EQUIP_FAILED)
        # 69 cannot open slot 2 (70 requirement).
        low = self.character(69, 1)
        low_book = self.activate(low, BOOK_NO)
        before = deepcopy(low)
        self.assert_unchanged(low, before,
                              secret_book.plan_save(low, self.tw, 1, {low_book: 2}),
                              secret_book.E_SECRET_BOOK_EQUIP_FAILED)
        # A non-current plan must not equip its books yet.
        self.assertEqual(secret_book.plan_save(low, self.tw, 1, {low_book: 1}),
                         secret_book.E_SECRET_BOOK_OK)
        saved = deepcopy(low)
        self.assertEqual(secret_book.plan_save(low, self.tw, 2, {low_book: 1}),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(low[BOOK][low_book]['equiped'], 1)
        self.assertEqual(low[BOOK]['secret_book_plan'][2], {low_book: 1})
        self.assertNotEqual(low, saved)

    def test_level_up_costs_breakthrough_gate_and_enhance(self):
        state = self.character(60, 1, gold=10_000_000)
        book_id = self.activate(state, BOOK_NO)
        self.assertEqual(secret_book.plan_save(state, self.tw, 1, {book_id: 1}),
                         secret_book.E_SECRET_BOOK_OK)
        self.normal.grant(state, 301401, 200)
        gold_start = state['base']['gold']
        money_rows = self.tw.rows['secret_book_money'][5]
        stuff_rows = self.tw.rows['secret_book_level_stuff'][5]
        expected_gold = sum(money_rows[f'money_{lv}'] for lv in range(1, 10))
        expected_mats = sum(stuff_rows[f'score_{lv}'] for lv in range(1, 10))
        for level in range(1, 10):
            self.assertEqual(secret_book.level_up(state, self.tw, book_id),
                             secret_book.E_SECRET_BOOK_OK)
            self.assertEqual(state[BOOK][book_id]['level'], level + 1)
        self.assertEqual(state['base']['gold'], gold_start - expected_gold)
        self.assertEqual(count_of(state, NORMAL_BAG, 301401), 200 - expected_mats)
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              secret_book.level_up(state, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_LEVEL_UP_FAILED)

        # Breakthrough: level 10 -> enhance_level stores the level (10), not 1.
        self.bag.grant(state, PIECE, 5)
        before_attr = deepcopy(state['attr'])
        gold_before = state['base']['gold']
        self.assertEqual(secret_book.enhance(state, self.tw, book_id),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(state[BOOK][book_id]['enhance_level'], 10)
        self.assertEqual(state['base']['gold'], gold_before - 1_500_000)
        self.assertEqual(count_of(state, BAG, PIECE), 0)
        self.assertEqual(state['attr']['CRI_RE'], before_attr['CRI_RE'] + 100)
        self.assertEqual(secret_book.bonuses(state, self.tw)['CRI_RE'], 100)
        # Further enhancement at the same level is refused.
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              secret_book.enhance(state, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_CANNOT_ENHANCE)
        # Level 11 is allowed once the level-10 gate is broken.
        gold_before = state['base']['gold']
        self.assertEqual(secret_book.level_up(state, self.tw, book_id),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(state[BOOK][book_id]['level'], 11)
        self.assertEqual(state[BOOK][book_id]['enhance_level'], 10)
        self.assertEqual(state['base']['gold'], gold_before - money_rows['money_10'])
        self.assertEqual(count_of(state, NORMAL_BAG, 301401),
                         200 - expected_mats - stuff_rows['score_10'])

    def test_level_up_uses_special_material_at_40_and_rejects_shortages(self):
        state = self.character(60, 1, gold=10_000_000)
        book_id = self.activate(state, BOOK_NO)
        state[BOOK][book_id].update(level=40, enhance_level=40)
        self.normal.grant(state, 301401, 50)
        self.normal.grant(state, 301402, 50)
        gold_before = state['base']['gold']
        self.assertEqual(secret_book.level_up(state, self.tw, book_id),
                         secret_book.E_SECRET_BOOK_OK)
        self.assertEqual(state[BOOK][book_id]['level'], 41)
        self.assertEqual(count_of(state, NORMAL_BAG, 301402),
                         50 - self.tw.rows['secret_book_level_stuff'][5]['score_40'])
        self.assertEqual(count_of(state, NORMAL_BAG, 301401), 50)
        self.assertEqual(state['base']['gold'],
                         gold_before - self.tw.rows['secret_book_money'][5]['money_40'])

        # Max level, unknown ID, missing gold and missing materials stay atomic.
        state[BOOK][book_id]['level'] = 50
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              secret_book.level_up(state, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_LEVEL_UP_FAILED)
        for bad in ('0' * 24, b'0' * 24, None, 1, True, 'book'):
            before = deepcopy(state)
            self.assert_unchanged(state, before,
                                  secret_book.level_up(state, self.tw, bad),
                                  secret_book.E_SECRET_BOOK_NOT_EXIST)
        state[BOOK][book_id]['level'] = 1
        no_mats = deepcopy(state)
        no_mats['normal_stuffs_data'] = {}
        before = deepcopy(no_mats)
        self.assert_unchanged(no_mats, before,
                              secret_book.level_up(no_mats, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_LEVEL_UP_FAILED)
        poor = deepcopy(state)
        poor['base']['gold'] = 0
        before = deepcopy(poor)
        self.assert_unchanged(poor, before,
                              secret_book.level_up(poor, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_LEVEL_UP_FAILED)

    def test_enhance_level_and_resource_gates(self):
        state = self.character(60, 1, gold=10_000_000)
        book_id = self.activate(state, BOOK_NO)
        # Not at a breakthrough level.
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              secret_book.enhance(state, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_CANNOT_ENHANCE)
        state[BOOK][book_id]['level'] = 10
        # Character level 59 is below the level-60 limit.
        low = deepcopy(state)
        low['base']['level'] = 59
        within = deepcopy(low)
        self.assert_unchanged(low, within,
                              secret_book.enhance(low, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_CANNOT_ENHANCE)
        # Missing pieces first, then missing gold.
        before = deepcopy(state)
        self.assert_unchanged(state, before,
                              secret_book.enhance(state, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_NO_ENOUGH_PIECE)
        self.bag.grant(state, PIECE, 5)
        poor = deepcopy(state)
        poor['base']['gold'] = 1_499_999
        before = deepcopy(poor)
        self.assert_unchanged(poor, before,
                              secret_book.enhance(poor, self.tw, book_id),
                              secret_book.E_SECRET_BOOK_CANNOT_ENHANCE)
        # Unknown instance never mutates.
        for bad in ('0' * 24, None, 3, b'\xff'):
            before = deepcopy(state)
            self.assert_unchanged(state, before,
                                  secret_book.enhance(state, self.tw, bad),
                                  secret_book.E_SECRET_BOOK_NOT_EXIST)

    def test_bonuses_at_50_score_default_enhance_and_damage_rate(self):
        # Equipped level-50 book: base+rat, GET rat + rat_40, P_ATK_MAX_40.
        state = self.character(60, 1)
        book_id = self.activate(state, BOOK_NO)
        item = state[BOOK][book_id]
        item.update(equiped=1, level=50, enhance_level=0)
        growth.recalculate(state, self.tw)
        bonuses = secret_book.bonuses(state, self.tw)
        self.assertAlmostEqual(bonuses['HP_MAX'], 2026)
        self.assertAlmostEqual(bonuses['P_DEF'], 155)
        self.assertAlmostEqual(bonuses['P_ATK_MAX'], 15)
        self.assertNotIn('CRI_RE', bonuses)
        item['enhance_level'] = 50
        growth.recalculate(state, self.tw)
        bonuses = secret_book.bonuses(state, self.tw)
        self.assertAlmostEqual(bonuses['HP_MAX'], 3026)
        self.assertAlmostEqual(bonuses['P_DEF'], 155)
        self.assertAlmostEqual(bonuses['P_ATK_MAX'], 15)
        self.assertAlmostEqual(bonuses['CRI_RE'], 100)
        self.assertAlmostEqual(bonuses['HIT_RE'], 70)
        self.assertAlmostEqual(bonuses['GP_MAX'], 30)
        inputs = growth.formula_inputs(state, self.tw)
        self.assertAlmostEqual(inputs['BOOK_HP_MAX'], 3026)
        self.assertAlmostEqual(inputs['BOOK_P_DEF'], 155)
        self.assertAlmostEqual(inputs['BOOK_P_ATK_MAX'], 15)
        self.assertAlmostEqual(inputs['BOOK_CRI_RE'], 100)
        # Unequipped level-50 book keeps only collection attributes.
        item['equiped'] = 0
        unequipped = secret_book.bonuses(state, self.tw)
        self.assertAlmostEqual(unequipped['HP_MAX'], 464)
        self.assertAlmostEqual(unequipped['P_DEF'], 43)
        self.assertAlmostEqual(unequipped['P_ATK_MAX'], 15)
        self.assertNotIn('CRI_RE', unequipped)

        # level_score contributes BOOK_SCORE only while equipped.
        scored = self.character(60, 1)
        score_id = self.activate(scored, 320049)
        score_item = scored[BOOK][score_id]
        score_item.update(equiped=1, level=10)
        score_row = self.tw.get('secret_book', 320049)
        expected_score = score_row['level_score'] + score_row['level_score_add'] * 9
        growth.recalculate(scored, self.tw)
        self.assertAlmostEqual(secret_book.bonuses(scored, self.tw)['SCORE'],
                               expected_score)
        self.assertAlmostEqual(growth.formula_inputs(scored, self.tw)['BOOK_SCORE'],
                               expected_score)
        score_item['equiped'] = 0
        self.assertNotIn('SCORE', secret_book.bonuses(scored, self.tw))
        self.assertNotIn('BOOK_SCORE', growth.formula_inputs(scored, self.tw))

        # MAIN_ATK_* maps through school_attrs_summary atk_type.
        mapped = self.character(60, 1)
        mapped_id = self.activate(mapped, 320113)
        mapped[BOOK][mapped_id].update(equiped=1, level=50)
        mapped_bonus = secret_book.bonuses(mapped, self.tw)
        self.assertAlmostEqual(mapped_bonus['P_ATK_MAX'], 15)
        self.assertNotIn('MAIN_ATK_MAX', mapped_bonus)

        # main_type_damage_rate uses second_school_consts pro_atk_type.
        rated = self.character(60, 1)
        rated_id = self.activate(rated, 320004)
        rated[BOOK][rated_id].update(equiped=1, level=50, enhance_level=50)
        self.assertAlmostEqual(secret_book.bonuses(rated, self.tw)['PRO_ATK_C_RATE'], 0.05)
        rated[BOOK][rated_id]['equiped'] = 0
        self.assertNotIn('PRO_ATK_C_RATE', secret_book.bonuses(rated, self.tw))

        # default_enhanced_ability takes the leading abilities regardless of level.
        default_state = self.character(60, 1)
        default_id = self.activate(default_state, 320077)
        default_state[BOOK][default_id].update(equiped=1, level=1, enhance_level=0)
        default_bonus = secret_book.bonuses(default_state, self.tw)
        for ability_id in self.tw.get('secret_book', 320077)['enhanced_ability'][:5]:
            row = self.tw.rows['secret_book_enhance'][ability_id]
            if row.get('main_type_damage_rate'):
                self.assertAlmostEqual(default_bonus['PRO_ATK_C_RATE'],
                                       row['main_type_damage_rate'])

    def test_growth_filters_only_legal_book_leaves(self):
        state = self.character()
        fake = {'HP_MAX': 5, 'SCORE': 7, 'UNKNOWN': 9, 'MAIN_ATK_MIN': 3,
                'PRO_ATK_C_RATE': 0.1}
        with patch.object(secret_book, 'bonuses', return_value=fake):
            inputs = growth.formula_inputs(state, self.tw)
        self.assertEqual({k: v for k, v in inputs.items() if k.startswith('BOOK_')},
                         {'BOOK_HP_MAX': 5, 'BOOK_SCORE': 7, 'BOOK_PRO_ATK_C_RATE': 0.1})

    def test_attribute_panel_xiuwei_tip_and_observer_privacy(self):
        from hjyy.services.attribute_panel import AttributePanel, ATTR_REQUEST
        from hjyy.sync.engine import Properties
        from hjyy.sync.live import LIVE_VERSION
        state = self.character(60, 1)
        self.bag.grant(state, PIECE, 50)
        props = Properties(1, CATALOG, LIVE_VERSION, state)
        panel = AttributePanel()
        owner, peer = props.join('owner', 1, 1), props.join('peer', 1, 2)
        for who in (owner, peer):
            props.sent(props.prepare(who))
        method, values = panel.query(props, self.tw, ATTR_REQUEST, [b'XIUWEI'])
        self.assertEqual((method, values), ('rpc_get_attr_back', {'XIUWEI': 3190}))
        with props.edit() as draft:
            self.assertEqual(secret_book.compound(draft, self.tw, BOOK_NO),
                             secret_book.E_SECRET_BOOK_OK)
            self.assertEqual(secret_book.activate(draft, self.tw, BOOK_NO),
                             secret_book.E_SECRET_BOOK_OK)
        owner_delivery, peer_delivery = props.prepare(owner), props.prepare(peer)
        updated = list(panel.updates(props, self.tw, owner_delivery))
        self.assertEqual(updated, [
            ('rpc_get_attr_back', {'XIUWEI': 3193}),
            ('rpc_xiuwei_increase', {'old_xiuwei': 3190, 'new_xiuwei': 3193}),
        ])
        props.sent(owner_delivery)
        self.assertNotIn('secret_book', {c.path[0] for c in peer_delivery.delta})
        self.assertEqual(list(panel.updates(props, self.tw, peer_delivery)), [])
        props.sent(peer_delivery)
        self.assertNotIn(BOOK, props.snapshot(View.OBSERVER))
        self.assertNotIn(BAG, props.snapshot(View.OBSERVER))
        # Equipping updates the panel again with a second upward tip.
        book_id, = self.book_ids(props.snapshot(View.STORE))
        with props.edit() as draft:
            self.assertEqual(secret_book.plan_save(draft, self.tw, 1, {book_id: 1}),
                             secret_book.E_SECRET_BOOK_OK)
        updated = list(panel.updates(props, self.tw, props.prepare(owner)))
        self.assertEqual(updated, [
            ('rpc_get_attr_back', {'XIUWEI': 3203}),
            ('rpc_xiuwei_increase', {'old_xiuwei': 3193, 'new_xiuwei': 3203}),
        ])

    def test_stacks_compact_secret_bag(self):
        state = {'secret_book_stuffs_data': {'capacity': 30}}
        self.assertEqual(stacks.compact(state, self.normal, 32), stacks.OK)
        self.assertEqual(state, {'secret_book_stuffs_data': {'capacity': 30}})
        self.assertEqual(stacks.compact({}, self.normal, 32), stacks.OK)
        key_a, key_b = 'a' * 24, 'b' * 24
        state = {'secret_book_stuffs_data': {
            'capacity': 30,
            key_a: {'No': PIECE, 'wrap_count': 200, 'index': 3},
            key_b: {'No': PIECE, 'wrap_count': 300, 'index': 1},
        }}
        self.assertEqual(stacks.compact(state, self.normal, 32), stacks.OK)
        self.assertEqual(state['secret_book_stuffs_data'], {
            'capacity': 30,
            key_b: {'No': PIECE, 'wrap_count': 500, 'index': 1},
        })
        bad = {'secret_book_stuffs_data': {
            'capacity': 30, key_a: {'No': 999999, 'wrap_count': 1, 'index': 1}}}
        before = deepcopy(bad)
        self.assertEqual(stacks.compact(bad, self.normal, 32), stacks.BAD_TYPE)
        self.assertEqual(bad, before)
