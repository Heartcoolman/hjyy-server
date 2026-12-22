"""Table-backed TW equipment growth on detached characters."""
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch

from hjyy.services import equipment, equip_refine as refine, equip_upgrade as upgrade, growth, stacks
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

    def setUp(self):
        self.state = dict(base=dict(school=1, level=39, exp=self.tw.level_start(39), gold=100000),
                          attr=dict(HP=100, HP_MAX=100))
        self.items.initialize(self.state)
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
                     'limit_refine_last_ts', 'limit_refine_count'):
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
