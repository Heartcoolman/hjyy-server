"""Table-backed TW equipment growth on detached characters."""
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch

from hjyy.services import chamber, diamonds, equipment, equip_gems as gems, equip_refine as refine
from hjyy.services import equip_upgrade as upgrade, growth, stacks
from hjyy.services.shop import TW
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View


class Upgrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.gems = diamonds.DiamondItems.load(cls.tw)

    def setUp(self):
        self.state = dict(base=dict(school=1, level=39, exp=self.tw.level_start(39), gold=100000),
                          attr=dict(HP=100, HP_MAX=100))
        self.items.initialize(self.state)
        self.gems.initialize(self.state)
        equipment.initialize(self.state, self.tw)
        growth.initialize(self.state, self.tw)
        with patch('hjyy.services.equipment.randint', side_effect=lambda low, high: low):
            self.key = equipment.grant(self.state, self.tw, 101172)
        self.id = self.key.encode('ascii')

    def reject(self, code, *args, **kwargs):
        before = deepcopy(self.state)
        self.assertEqual(upgrade.enhance(self.state, self.tw, *args, **kwargs), code)
        self.assertEqual(self.state, before)

    def test_attributes_use_saved_roll_and_never_double_count_strength(self):
        self.items.grant(self.state, 302001, 3)
        stacks.relocate(self.state, self.items, 1, 2, split=2)
        original = deepcopy(self.state[BAG][self.key]['BASE_ATTR'])
        before = self.state['attr'].copy()
        self.assertEqual(upgrade.enhance(self.state, self.tw, self.id, 302001, 2), 0)
        self.assertEqual(self.state['base']['gold'], 99200)
        (_, remaining), = item_entries(self.state[NORMAL_BAG])
        self.assertEqual((remaining['index'], remaining['wrap_count']), (2, 1))
        growth.recalculate(self.state, self.tw)
        self.assertEqual(self.state['attr'], before)
        equipment.move(self.state, self.tw, self.key, remove=False)
        worn = self.state[WORN][self.key]
        self.assertEqual((worn['power'], worn['enhance_level']), (20, 1))
        self.assertEqual(upgrade.enhance(self.state, self.tw, self.id, 302001, 1), 0)
        self.assertEqual((worn['power'], worn['enhance_level']), (30, 2))
        self.assertEqual(worn['BASE_ATTR'], original)
        values = equipment.bonuses(self.state, self.tw)
        self.assertEqual(values['P_ATK_MAX'], original['P_ATK_MAX'] + 2 * original['P_ATK_MAX_rat'])
        self.assertNotIn('CF_SCORE', values)
        growth.recalculate(self.state, self.tw)
        self.assertAlmostEqual(self.state['attr']['P_ATK_MAX'], 203.49)
        self.assertEqual(self.state['attr']['XIUWEI'], 3011)
        equipment.validate(self.state, self.tw)
        self.assertNotIn(WORN, CATALOG.project(self.state, View.OBSERVER))
        equipment.move(self.state, self.tw, self.key, remove=True)
        growth.initialize(self.state, self.tw)
        self.assertEqual(self.state['attr'], before)
        self.assertEqual(self.state['base']['max_xiuwei'], 3011)
        self.assertEqual(self.state[BAG][self.key]['power'], 30)
        equipment.validate(self.state, self.tw)

    def test_batch_and_last_stone(self):
        for no, qty in ((302005, 1), (302004, 2)):
            self.items.grant(self.state, no, qty)
        self.reject(upgrade.MAX_ENHANCE, self.id, [[302004, 4], [302005, 1]], 1, multi=True)
        self.assertEqual(upgrade.enhance(self.state, self.tw, self.id, [[302005, 1], [302004, 1]],
                                         1, multi=True), 0)
        item = self.state[BAG][self.key]
        self.assertEqual((item['power'], item['enhance_level']), (610, 10))
        self.assertEqual(self.state['base']['gold'], 72000)
        self.reject(upgrade.MAX_ENHANCE, self.id, 302004, 1)
        equipment.validate(self.state, self.tw)

    def test_reject_bad_input_funds_materials_and_forged_instance(self):
        self.items.grant(self.state, 302001, 2)
        self.reject(upgrade.NO_EQUIP, b'capacity', 302001, 1)
        self.reject(upgrade.NO_EQUIP, [], 302001, 1)
        self.reject(upgrade.NOT_ENHANCE, self.id, 315000, 1)
        self.reject(upgrade.NO_MATERIAL, self.id, 302001, 3)
        self.reject(upgrade.NO_MATERIAL, self.id, [[302001, 1], [302002, 1]], 1, multi=True)
        for lines in ([], [[302001, 1]], [[302001, 1], [302001, 2]], [[302001, 1], [302002, 0]],
                      [[302001, 1], {}], [302001, 302002]):
            self.reject(upgrade.INVALID, self.id, lines, 1, multi=True)
        for bad in (False, 0, -1, b'1', 2**31, 1.2, []):
            self.reject(upgrade.INVALID, self.id, 302001, bad)
            self.reject(upgrade.INVALID, self.id, [[302001, 1], [302002, 1]], bad, multi=True)
        self.state['base']['gold'] = 399
        self.reject(upgrade.LACK_GOLD, self.id, 302001, 1)
        self.state['base']['level'] = self.tw.get('gameplay_opening_rule', 2)['level'] - 1
        self.reject(upgrade.LEVEL, self.id, 302001, 1)

    def test_saved_curve_and_owner_permissions(self):
        declarations = property_schema()['modules']['hexm/common/property_define/avatar/equips.py']
        fields = next(entry for entry in declarations['classes'] if entry['name'] == 'Equip')
        flags = {p['name']: p['flag_mask'] for p in fields['properties']}
        for name in ('power', 'enhance_level', 'refine_info', 'refine_info_new',
                     'limit_refine_last_ts', 'limit_refine_count', 'diamond_info'):
            self.assertEqual(int(CATALOG.child(BAG).item.child(name).flags), flags[name])
        for progress in (dict(power=1), dict(enhance_level=1), dict(power=30, enhance_level=1),
                         dict(power=611, enhance_level=10), dict(power=-1, enhance_level=0),
                         dict(power=10, enhance_level=True)):
            draft = deepcopy(self.state)
            draft[BAG][self.key].update(progress)
            with self.assertRaisesRegex(FieldError, 'invalid_enhancement'):
                equipment.validate(draft, self.tw)

    def test_refine_preview_lock_confirmation_and_cancel(self):
        self.items.grant(self.state, 304001, 9)
        self.items.grant(self.state, 305001, 1)
        equipment.move(self.state, self.tw, self.key, remove=False)
        item = self.state[WORN][self.key]
        args = self.state, self.tw, self.id
        when = dict(now=1600000000, created=1600000000)
        for times, mold, locked in ((1, -1, []), (2, 305001, [1])):
            growth.recalculate(self.state, self.tw)
            before = deepcopy(self.state['attr'])
            with patch.object(refine, 'random', side_effect=[0., .05, .99]):
                self.assertEqual(refine.preview(*args, 1, mold, locked, 0, **when), 0)
            expected = {i: [2, 3] for i in range(1, times + 1)}
            self.assertEqual(item['refine_info_new'], expected)
            self.assertEqual(item['limit_refine_count'], times)
            growth.recalculate(self.state, self.tw)
            self.assertEqual(self.state['attr'], before)
            equipment.validate(self.state, self.tw)
            self.assertEqual(refine.confirm(*args, 1, 0), 0)
            self.assertEqual(item['refine_info'], expected)
            self.assertEqual(item['refine_info_new'], {})
            growth.recalculate(self.state, self.tw)
            self.assertEqual(self.state['attr']['STR'], 44 + 3 * times)
            self.assertEqual(self.state['attr']['XIUWEI'], 3010 + times)
        self.assertEqual(refine.preview(*args, 1, -1, [], 0, **when), 0)
        self.assertEqual(refine.confirm(*args, 0, 0), 0)
        self.assertEqual(item['refine_info'], {1: [2, 3], 2: [2, 3]})
        self.assertEqual(refine.confirm(*args, 1, 0), upgrade.INVALID)
        self.assertEqual(self.state['base']['gold'], 85000)
        self.assertEqual(list(item_entries(self.state[NORMAL_BAG])), [])
        equipment.validate(self.state, self.tw)

    def test_refine_bad_inputs_and_new_character_daily_boundary(self):
        self.items.grant(self.state, 304002, 9)
        item = self.state[BAG][self.key]
        args = self.state, self.tw, self.id
        t = int(datetime(2026, 12, 22, 4, 59, 59, tzinfo=TW).timestamp())
        when = dict(now=t, created=t)
        self.assertEqual(refine.preview(*args, 2, -1, [], 0, **when), 0)
        self.assertEqual(refine.confirm(*args, True, 0), 0)
        before = deepcopy(self.state)
        for bad in (([], -1, [], 0), (1, -1, [], 1), (1, 305001, [], 0), (2, -1, [1], 0),
                    (2, 305001, [[1]], 0), (2, 305002, [1, 1], 0), (2, 305001, [0], 0),
                    (2, 305001, [1], 0), (2, -1, {}, 0), (2, 123456, [1], 0)):
            self.assertNotEqual(refine.preview(*args, *bad, **when), 0)
        self.assertEqual(refine.preview(*args, 2, -1, [], 0, in_battle=True, **when), 235255)
        self.assertEqual(self.state, before)
        item['limit_refine_count'] = 30
        self.assertEqual(refine.preview(*args, 2, -1, [], 0, **when), refine.DAILY_LIMIT)
        self.assertEqual(refine.preview(*args, 2, -1, [], 0, now=t + 1, created=t), 0)
        self.assertEqual(item['limit_refine_count'], 1)
        item['limit_refine_count'] = 30
        self.assertEqual(refine.preview(*args, 2, -1, [], 0, now=t + 1, created=t - 4 * 86400), 0)
        self.assertEqual(item['limit_refine_count'], 31)
        self.assertEqual(self.state['base']['gold'], 70000)
        self.assertEqual(refine.confirm(*args, 2, 0), upgrade.INVALID)
        self.assertEqual(refine.confirm(*args, 1, 1), refine.PLAN_LOCKED)
        equipment.validate(self.state, self.tw)
        for bad in ({1: [9999, 1]}, {0: [1, 1]}, {1: [1, 1000]}, {1: [1]}, {1: [True, 1]}):
            item['refine_info_new'] = bad
            with self.assertRaisesRegex(FieldError, 'invalid_refinement'):
                equipment.validate(self.state, self.tw)

    def test_high_grade_three_locked_lines_and_excluded_duplicate(self):
        self.items.grant(self.state, 304003, 3)
        self.items.grant(self.state, 305003, 1)
        item = self.state[BAG][self.key]
        item.update(refine_info={1: [1, 3], 2: [1, 2], 3: [1, 1]}, refine_info_new={},
                    limit_refine_last_ts=1600000000, limit_refine_count=3)
        with patch.object(refine, 'random', side_effect=[.99, 0, 0, 0, 0]):
            err = refine.preview(self.state, self.tw, self.id, 3, 305003, [1, 2, 3], 0,
                                 now=1600000001, created=1600000000)
        self.assertEqual(err, 0)
        result = item['refine_info_new']
        self.assertEqual([result[i][0] for i in range(1, 6)], [1, 1, 1, 2, 3])
        self.assertEqual(self.state['base']['gold'], 80000)
        equipment.validate(self.state, self.tw)
        result[5] = [1, 1]
        with self.assertRaisesRegex(FieldError, 'invalid_refinement'):
            equipment.validate(self.state, self.tw)

    def test_diamond_slots_templates_and_forged_restore(self):
        self.gems.grant(self.state, 303002, 2)
        self.gems.grant(self.state, 303001, 1)
        args = self.state, self.tw, self.id
        old = deepcopy(self.state)
        for slot, no, expected in (
                (0, 303002, gems.BAD_SLOT), (True, 303002, gems.BAD_SLOT), (3, 303002, gems.BAD_SLOT),
                (1, 303001, gems.WRONG_TYPE), (1, 501025, gems.NOT_GEM), (1, 303020, gems.NOT_ENOUGH),
                (2, 303162, gems.SOCKET_LEVEL), (2, [], gems.NOT_GEM)):
            self.assertEqual(gems.socket(*args, slot, no)[0], expected)
        self.assertEqual(gems.socket(*args, 1, remove=True)[0], gems.BAD_SLOT)
        self.assertEqual(self.state, old)
        self.state['base']['level'] = 34
        self.assertEqual(gems.socket(*args, 1, 303002)[0], upgrade.LEVEL)
        self.state['base']['level'] = 39
        for slot in (1, 2):
            self.assertEqual(gems.socket(*args, slot, 303002), (0, (slot, self.id, 303002)))
        self.assertEqual(equipment.bonuses(self.state, self.tw), {})
        equipment.move(self.state, self.tw, self.key, remove=False)
        growth.recalculate(self.state, self.tw)
        self.assertEqual(self.state['attr']['STR'], 54)
        self.assertEqual(self.state['attr']['XIUWEI'], 3014)
        equipment.validate(self.state, self.tw)
        item = self.state[WORN][self.key]
        for forged in ({0: 303002}, {3: 303002}, {1: 501025}, {1: 303001}, {2: 303162}):
            item['diamond_info'] = forged
            with self.assertRaisesRegex(FieldError, 'invalid_diamond'):
                equipment.validate(self.state, self.tw)

    def test_full_gem_bag_preserves_old_stone_until_replacement_can_fit(self):
        args = self.state, self.tw, self.id
        self.gems.grant(self.state, 303002, 1)
        self.assertEqual(gems.socket(*args, 1, 303002)[0], 0)
        self.gems.grant(self.state, 303020, 2)
        self.gems.grant(self.state, 303038, 1)
        bag = self.state[diamonds.BAG]
        for i in range(3, self.gems.slots + 1):
            bag[f'{i:024x}'] = dict(No=303001, wrap_count=1, index=i)
        self.gems.validate_inventory(self.state)
        old = deepcopy(self.state)
        self.assertEqual(gems.socket(*args, 1, remove=True)[0], gems.FULL)
        self.assertEqual(gems.socket(*args, 1, 303020)[0], gems.FULL)
        self.assertEqual(self.state, old)
        self.assertEqual(gems.socket(*args, 1, 303038)[0], 0)
        self.gems.validate_inventory(self.state)
        self.assertEqual(self.state[BAG][self.key]['diamond_info'], {1: 303038})
        self.assertEqual(sum(s['No'] == 303002 for _, s in item_entries(self.state[diamonds.BAG])), 1)

    def test_sixth_hole_and_table_defined_gem_level_exception(self):
        key = equipment.grant(self.state, self.tw, 101162)
        self.gems.grant(self.state, 303011, 1)
        self.gems.grant(self.state, 303271, 1)
        args = self.state, self.tw, key.encode(), 6, 303011
        self.state['base']['level'] = 128
        self.assertEqual(gems.socket(*args)[0], gems.BAD_SLOT)
        self.state['base']['level'] = 129
        self.assertEqual(gems.socket(*args)[0], 0)
        self.assertEqual(gems.socket(self.state, self.tw, self.id, 1, 303271)[0], 0)
        equipment.validate(self.state, self.tw)

    def test_compound_normal_and_forward_table_when_reverse_link_is_wrong(self):
        self.gems.grant(self.state, 303002, 4)
        self.gems.grant(self.state, 303109, 2)
        self.gems.grant(self.state, 303107, 2)
        args = self.state, self.tw
        self.assertEqual(gems.combine(*args, 303020, 2, 303002, now=1600000000),
                         (0, dict(des_No=303020, des_count=2)))
        self.assertEqual(gems.combine(*args, 303038, 1, 303020, now=1600000000)[0], gems.LEVEL_HIGH)
        self.assertEqual(self.tw.get('stuff_items', 303111)['syn_material'], 303107)
        self.assertEqual(gems.combine(*args, 303111, 1, 303107, now=1600000000)[0], gems.BAD_RECIPE)
        self.assertEqual(gems.combine(*args, 303111, 1, 303109, now=1600000000)[0], 0)
        self.assertEqual({v['No']: v['wrap_count'] for _, v in item_entries(self.state[diamonds.BAG])},
                         {303020: 2, 303107: 2, 303111: 1})
        self.assertEqual(self.state['base']['gold'], 100000)
        self.assertNotIn(chamber.BOOK, self.state)

    def test_quick_mixed_grades_and_shared_chamber_limits(self):
        self.state['base']['level'] = 40
        self.gems.grant(self.state, 303020, 1)
        self.gems.grant(self.state, 303002, 1)
        args = self.state, self.tw, 303038, 1, {303020: 1, 303002: 1}, {303002: 1}
        opts = dict(now=1600000000, quick=True)
        old = deepcopy(self.state)
        self.assertEqual(gems.combine(*args, **opts), (0, dict(des_No=303038, des_count=1)))
        self.assertEqual(self.state['base']['gold'], 40000)
        self.assertEqual(self.state[chamber.BOOK]['303002'], dict(No=303002, buy_count_day=1))
        self.assertEqual([v['No'] for _, v in item_entries(self.state[diamonds.BAG])], [303038])
        old[chamber.BOOK] = dict(ts_refresh=1600000000)
        old[chamber.BOOK]['303002'] = dict(No=303002, buy_count_day=40)
        self.state.update(deepcopy(old))
        self.assertEqual(gems.combine(*args, **opts), (chamber.LIMIT, {}))
        self.assertEqual(self.state, old)
        self.state['base']['gold'] = 1
        self.state[chamber.BOOK]['303002']['buy_count_day'] = 39
        old = deepcopy(self.state)
        self.assertEqual(gems.combine(*args, **opts), (chamber.LACK, {}))
        self.assertEqual(self.state, old)

    def test_quick_compound_rounds_up_last_selected_gem_only(self):
        self.state['base']['level'] = 40
        self.gems.grant(self.state, 303002, 4)
        self.gems.grant(self.state, 303020, 2)
        before = deepcopy(self.state)
        opts = dict(quick=True, now=1600000000)
        args = self.state, self.tw, 303038
        for count, source in ((2, {303002: 4, 303020: 2}),
                              (1, {303002: 2, 303020: 2}),
                              (1, {303002: 5, 303020: 0})):
            self.assertEqual(gems.combine(*args, count, source, {}, **opts), (upgrade.INVALID, {}))
            self.assertEqual(self.state, before)
        # The selector takes one grade 1 and ceil((4 - 1) / 2) grade 2 stones.
        self.assertEqual(gems.combine(*args, 1, {303002: 1, 303020: 2}, {}, **opts),
                         (0, dict(des_No=303038, des_count=1)))
        self.assertEqual({v['No']: v['wrap_count'] for _, v in item_entries(self.state[diamonds.BAG])},
                         {303002: 3, 303038: 1})

    def test_grade_six_unlock_and_shop_shortfall(self):
        self.gems.grant(self.state, 303074, 1)
        self.state['base'].update(level=89, gold=960000)
        args = self.state, self.tw, 303092, 1, {303002: 0, 303074: 1}, {303038: 4}
        opts = dict(quick=True, now=1600000000)
        self.assertEqual(self.tw.get('stuff_items', 303092)['unlock_level'], 90)
        before = deepcopy(self.state)
        self.assertEqual(gems.combine(*args, **opts), (112018, {}))
        self.assertEqual(self.state, before)
        self.state['base']['level'] = 90
        self.assertEqual(gems.combine(*args, **opts), (0, dict(des_No=303092, des_count=1)))
        self.assertEqual(self.state['base']['gold'], 0)
        self.assertEqual(self.state[chamber.BOOK]['303038']['buy_count_day'], 4)
        self.assertEqual([v['No'] for _, v in item_entries(self.state[diamonds.BAG])], [303092])

    def test_compound_rejects_malformed_inputs_special_gems_and_locked_recipes(self):
        self.gems.grant(self.state, 303002, 5)
        self.state['base']['level'] = 160
        args = self.state, self.tw
        old = deepcopy(self.state)
        for bad in ((303002, 1, 303002), (303020, 0, 303002), (303020, True, 303002),
                    (303020, 500, 303002), (303020, 1, []), (303020, 1, 303001),
                    (501025, 1, 303002), (303038, 1, 303002), (303142, 1, 303122),
                    (303271, 1, 303002), (303020, 3, 303002)):
            self.assertNotEqual(gems.combine(*args, *bad, now=1600000000)[0], 0)
        for source, buy in (([], {}), ({303002: 1}, {}), ({303002: 3}, {}),
                            ({303002: True}, {303002: 1}), ({303002: 2}, {303002: -1}),
                            ({303002: 1}, {303020: 1}), ({303001: 2}, {}), ({}, {303271: 1}),
                            ({303002: 2}, {'303002': 0}), ({303002: 2}, None)):
            err, _ = gems.combine(*args, 303020, 1, source, buy, quick=True, now=1600000000)
            self.assertNotEqual(err, 0)
        self.assertEqual(self.state, old)
        self.state['base']['rebirth_level'] = 1
        self.assertEqual(gems.combine(*args, 303162, 1, 303142, now=1600000000)[0], gems.MUST_PROTECT)

    def test_compound_rolls_back_chamber_buys_if_output_has_no_slot(self):
        self.gems.grant(self.state, 303002, 2)
        bag = self.state[diamonds.BAG]
        for i in range(2, self.gems.slots + 1):
            bag[f'{i:024x}'] = dict(No=303001, wrap_count=1, index=i)
        self.gems.validate_inventory(self.state)
        before = deepcopy(self.state)
        result = gems.combine(self.state, self.tw, 303020, 1, {303002: 1}, {303002: 1},
                              quick=True, now=1600000000)
        self.assertEqual(result, (upgrade.INVALID, {}))
        self.assertEqual(self.state, before)
        self.state['base']['gold'] = 120000
        next(item for _, item in item_entries(bag) if item['No'] == 303002)['No'] = 303001
        before = deepcopy(self.state)
        result = gems.combine(self.state, self.tw, 303020, 1, {}, {303002: 2},
                              quick=True, now=1600000000)
        self.assertEqual(result, (chamber.ADD_FAILED, {}))
        self.assertEqual(self.state, before)

    def test_same_gem_in_change_list_requires_another_owned_stone(self):
        self.gems.grant(self.state, 303002, 1)
        args = self.state, self.tw, self.id, 1, 303002
        self.assertEqual(gems.socket(*args)[0], 0)
        self.assertEqual(gems.socket(*args)[0], gems.NOT_ENOUGH)
        self.gems.grant(self.state, 303002, 1)
        before = deepcopy(self.state)
        self.assertEqual(gems.socket(*args), (0, (1, self.id, 303002)))
        self.assertEqual(self.state, before)

    def test_special_gem_passive_and_locked_stats_do_not_consume_stones(self):
        key = equipment.grant(self.state, self.tw, 100155)
        for no in (303278, 303288, 303298):
            self.gems.grant(self.state, no, 1)
        before = deepcopy(self.state)
        for no, err in ((303278, 143109), (303288, 143110)):
            self.assertEqual(gems.socket(self.state, self.tw, key.encode(), 1, no)[0], err)
        self.assertEqual(gems.socket(self.state, self.tw, self.id, 1, 303298)[0], 6)
        self.assertEqual(self.state, before)
