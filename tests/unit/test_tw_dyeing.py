"""TW clothing palette boundaries without reading any client assets."""
import unittest
from copy import deepcopy
from hjyy.services import dyeing
from hjyy.services.outfits import OutfitError
from hjyy.services.task_items import NORMAL_BAG
from hjyy.services.tw_data import TwData


class Dyeing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_palette_bands_and_weighted_radius(self):
        row = self.tw.get('cloth_color', 176)
        for value, rgb in ((0, (0, 0, 0)), (1, (255, 255, 255))):
            _, _, color = dyeing.render(self.tw, dict(school=1, body_type=1), 176, [.5, 0, value])
            self.assertEqual(color, rgb)
            self.assertEqual(dyeing.cost(row, 1, color), (366003, 120))
        r, g, b = row['valuable_1'][0]
        self.assertEqual(dyeing.cost(row, 1, (r, g+17, b)), (366003, 19))
        self.assertEqual(dyeing.cost(row, 1, (r, g+18, b)), (366003, 10))

    def test_repeat_requests_and_cross_stack_consumption(self):
        data = {'base': dict(school=1, body_type=1), 'equip_views': {
            'has_views': {176: -1}, 'dress_views': {176: dict(index=7)}},
            NORMAL_BAG: {k: dict(index=k, No=366003, wrap_count=7) for k in (2, 1)}}
        args = [176, 0, [.25, .75, .75]]
        dyeing.apply(self.tw, data, 'rpc_equip_view_dyeing', args)
        self.assertEqual(data[NORMAL_BAG], {2: dict(index=2, No=366003, wrap_count=4)})
        before = deepcopy(data)
        with self.assertRaisesRegex(OutfitError, 'unchanged'):
            dyeing.apply(self.tw, data, 'rpc_equip_view_dyeing', args)
        self.assertEqual(data, before)
        data['equip_views']['dyeing'][176]['dyeing_plan_cost'][0] = 0
        with self.assertRaisesRegex(OutfitError, 'invalid_plan_cost'):
            dyeing.validate(self.tw, data)
