"""TW 63.1.1.79 schedule2_exp_info display contract."""
import unittest

from hjyy.services import growth, p12_growth_trade_gaps as panel
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import _members


class ScheduleExperience(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_private_persistent_integer_fields_match_archive(self):
        fields = ('today_max_base_exp', 'today_max_server_exp', 'yingfu_exp')
        for key in fields:
            rule = CATALOG.children['base'].children[key]
            prop = _members('base')[key]
            self.assertIs(rule.kind, type(prop['default']))
            self.assertEqual(rule.flags, prop['flag_mask'])
            self.assertTrue(rule.allows(View.OWNER))
            self.assertTrue(rule.allows(View.STORE))
            self.assertFalse(rule.allows(View.OBSERVER))

    def test_all_levels_repair_zero_preserve_balances_and_separate_pursuit(self):
        tw = self.tw
        base = dict(level=1, today_max_base_exp=0)
        growth.schedule_experience(tw, base)
        self.assertEqual((base['today_max_server_exp'], base['yingfu_exp']), (0, 0))
        base['yingfu_exp'] = tw.get('player_max_exp', 1)['compensation_exp_max']
        for level, row in tw.rows['player_max_exp'].items():
            base['level'] = level
            growth.schedule_experience(tw, base)
            self.assertEqual(base['today_max_base_exp'], row['routine_exp_max_init'])
            self.assertGreater(base['today_max_base_exp'], 0)
            self.assertEqual(base['yingfu_exp'], row['compensation_exp_max'])
        now = panel._timestamp(tw.get('player_pursue_exp_consts', 1)['start_time'])
        base.update(level=89, exp=tw.level_start(89))
        growth.schedule_experience(tw, base)
        self.assertGreater(panel.experience_view(tw, base, now)['pursue_percent'], 0)
        self.assertEqual(float(base['today_max_server_exp']) / base['today_max_base_exp'], 0)

    def test_invalid_limit_cannot_be_published(self):
        tw = TwData({'player_max_exp': {1: dict(self.tw.get('player_max_exp', 1), routine_exp_max_init=0)}})
        with self.assertRaisesRegex(TableError, 'invalid_limit'):
            growth.schedule_experience(tw, dict(level=1))
