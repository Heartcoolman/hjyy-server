"""TW 63.1.1.79. Progression calls on isolated drafts, no client entry claim."""
from copy import deepcopy
import unittest

from hjyy.services import growth, jingmai, level_cap, p8_mingge, skill_panel
from hjyy.services.opening import Opening
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from tests.unit.test_jingmai import count_of, make_state


class MeridianContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_only_entry_is_160_and_has_open_is_not_a_level_override(self):
        # JingMaiService.check_open:75–80 and GameplayOpeningService:154–171.
        info = Opening(self.tw).button('jingmai')
        self.assertEqual(info['rule_ids'], [105])
        self.assertEqual((info['id'], info['level'], info['hide']), (105, 160, 0))
        self.assertNotIn('need_task', info)
        self.assertEqual(level_cap.HARD_CAP, 129)
        for level in (level_cap.HARD_CAP, info['level'] - 1, info['level']):
            state = {'base': {'level': level}}
            self.assertEqual(skill_panel.can_acknowledge(self.tw, state, 105), level == 160)
            self.assertNotIn('gameplay_opening', state)

    def test_sidu_requires_all_five_character_thresholds_before_consuming(self):
        tw = self.tw
        state = make_state(tw, level=160)
        bag = jingmai.JingmaiBag.load(tw)
        bag.initialize(state)
        point = tw.get('jingmai_point', 3009)
        rule = tw.get('jingmai_upgrade_cost', point['xuewei_unlock_condition_id'])
        aid = rule['require_finish_achievement']
        self.assertEqual((point['xuewei_unlock_condition_id'], aid), (1, 9030103))
        (material, cost), = point['xuewei_unlock_cost_item']
        bottle, per = tw.get('jingmai_setting', 1)['jingluo_item'][0]
        # Build the main line by paying each actual edge and point cost.
        before = state['attr'].copy()
        for number in (3001, 3002, 3003, 3004):
            if number != 3001:
                count = tw.get('jingmai_line_exp', number)['exp_max'] // per
                bag.grant(state, bottle, count)
                self.assertEqual(jingmai.line_exp_by_stuff(state, tw, 3, number, bottle, count), 0)
            for no, n in tw.get('jingmai_point', number)['xuewei_unlock_cost_item']:
                bag.grant(state, no, n)
            self.assertEqual(jingmai.unlock(state, tw, 3, number), 0)
        self.assertGreater(state['attr']['HP_MAX'], before['HP_MAX'])
        self.assertGreater(state['attr']['XIUWEI'], before['XIUWEI'])
        bag.grant(state, material, cost * 2)

        def refused():
            original = deepcopy(state)
            self.assertEqual(jingmai.unlock(state, tw, 3, 3009), jingmai.ERR_JM_UNLOCK_LACK_COND)
            self.assertEqual(state, original)

        self.assertNotIn('achievement', state)
        refused()
        state['achievement'] = {}
        refused()
        state['achievement']['achievements'] = {str(aid): {'finish': 0}}
        thresholds = tw.get('achievement', aid)
        points = dict(zip(thresholds['character_id'], thresholds['character_num'], strict=True))
        self.assertEqual(points, dict.fromkeys((5, 6, 8, 9, 10), 999))
        state['character'] = {'ability_points': sum(points.values())}
        points[10] -= 1
        self.assertEqual(p8_mingge.add_ability_point(state, tw, points)['error_code'], 0)
        growth.recalculate(state, tw)
        refused()
        self.assertEqual(p8_mingge.add_ability_point(state, tw, {10: 1})['error_code'], 0)
        growth.recalculate(state, tw)
        self.assertEqual(state['achievement']['achievements'][str(aid)]['finish'], 1)
        self.assertEqual(state['achievement']['achievements'][str(aid)]['reward'], 0)
        owner = CATALOG.project(state, View.OWNER)
        before, ap = owner['attr'].copy(), jingmai.bonuses(owner, tw)
        self.assertEqual(jingmai.unlock(owner, tw, 3, 3009), 0)
        self.assertEqual(count_of(owner, material), cost)
        self.assertEqual(owner[jingmai.DATA][3]['points'][3009]['is_active'], 1)
        self.assertEqual(owner['achievement']['finish_achievements'].count(aid), 1)
        # All ten 3009_1_school rows grant 易容无相 only, with no AP stat or score.
        rows = [v for v in tw.rows['jingmai_lvup_effect'].values()
                if v['xuewei_id'] == 3009 and v['xuewei_chongshu'] == 1]
        self.assertEqual(len(rows), 10)
        for row in rows:
            self.assertIn('易容无相', row['xuewei_skill_name'])
            self.assertFalse(row.keys() & (jingmai.AP_ATTRS | {'MAIN_ATK_MIN', 'MAIN_ATK_MAX', 'xiuwei'}))
        self.assertEqual(jingmai.bonuses(owner, tw), ap)
        self.assertEqual(owner['attr'], before)
        self.assertEqual(jingmai.unlock(owner, tw, 3, 3009), jingmai.ERR_JM_BAD_CONDITION)
        self.assertEqual(count_of(owner, material), cost)
