"""TW 63.1.1.79. Detached saves only, server-only draft."""
from copy import deepcopy
from random import Random
import unittest

from hjyy.services import equipment, growth, p8_achieve_book as book, p8_ziwei as zw
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from tests.unit.test_p8b_xingzhen import NOW, bag_count, fresh_state, ziwei_nodes


class Wave6C(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_old_wardrobe_partial_then_complete_then_restore(self):
        owned = {1115: -1, 1116: NOW + 3600, 1121: NOW - 1, 1122: -1}
        state = {'equip_views': {'has_views': owned}, 'yayun_achieve': {'show_ts': NOW}}
        self.assertEqual(book.recalculate_yayun(state, self.tw), [])
        root = state['yayun_achieve']
        self.assertEqual((root['charm_score'], root['charm_level']), (6 + 8, 1))
        self.assertEqual(root['achievements']['532'], {'finish': 0, '1115': 1})
        owned.update({1116: -1, 1121: -1})
        self.assertEqual(book.recalculate_yayun(state, self.tw), [
            ('rpc_yayun_achieve_finish', 532, []), ('rpc_yayun_achieve_finish', 548, [])])
        self.assertEqual((root['charm_score'], root['charm_level']), (35, 2))
        self.assertEqual(root['part_score'], {'yayun_bf_shizhuang': 35, 'yayun_qf_shizhuang': 35})
        self.assertEqual(root['show_ts'], NOW)
        restored = CATALOG.project(state, View.STORE)
        self.assertEqual(book.recalculate_yayun(restored, self.tw), [])
        self.assertEqual(restored, state)
        self.assertNotIn('yayun_achieve', CATALOG.project(state, View.OBSERVER))
        self.assertNotIn('d_dyeing_used', CATALOG.project(state, View.OWNER)['yayun_achieve'])
        # Expiring a trial never removes permanently earned points.
        owned[522] = NOW + 1
        self.assertEqual(book.recalculate_yayun(state, self.tw), [])
        del owned[522]
        self.assertEqual(book.recalculate_yayun(state, self.tw), [])
        self.assertEqual(root['charm_score'], 35)

    def test_login_repairs_zero_and_stale_scores_once(self):
        state = {'equip_views': {'has_views': dict.fromkeys((1115, 1116, 1121, 1122), -1)}}
        self.assertTrue(book.restore_yayun(state, self.tw))
        self.assertFalse(book.restore_yayun(state, self.tw))
        state['yayun_achieve']['charm_score'] = 0
        self.assertTrue(book.restore_yayun(state, self.tw))
        self.assertEqual(state['yayun_achieve']['charm_score'], 35)
        self.assertEqual(book.recalculate_yayun(state, self.tw), [])
        self.assertFalse(book.restore_yayun(state, self.tw))

    def test_alternatives_and_collection_bonus_do_not_multiply(self):
        views = dict.fromkeys((3160, 3161, 3240, 3241, 522, 858), -1)
        state = {'equip_views': {'has_views': views},
                 'mounts_data': {'has_mounts': {4: -1}, 'has_saddles': {1: -1}},
                 'appearance': {'makeup': {190: {}}}, 'emotion': {'unlock_emotions': {529: 1}},
                 'replace_effect': {'bag': {1: {'expire_ts': 0}}}}
        replies = book.recalculate_yayun(state, self.tw)
        self.assertEqual({aid for _, aid, _ in replies},
                         {48, 133, 136, 159, 172, 332, 348, 349, 350, 809, 1306})
        root = state['yayun_achieve']
        self.assertEqual(root['charm_score'], 50 + 10 + 20 + 20 + 250 + 70 + 10 + 10 + 5 + 10 + 50)
        self.assertEqual(root['part_score']['yayun_bf_guajian'], 25)
        self.assertEqual(root['part_score']['yayun_qf_zuoqi'], 30)
        self.assertEqual(root['part_score']['yayun_qf_texiao'], 340)
        self.assertEqual(book.recalculate_yayun(state, self.tw), [])

    def test_series_repeat_and_rank_thresholds(self):
        mounts = {152: -1, 154: NOW + 1}
        state = {'mounts_data': {'has_mounts': mounts},
                 'yayun_achieve': {'d_dyeing_used': {398023: 5 * 25}}}
        book.recalculate_yayun(state, self.tw)
        root = state['yayun_achieve']
        # 936 repeats 24 times, 937-940 separately reward total usage.
        dye = 24 * 100 + 100 + 200 + 300 + 600
        self.assertEqual(root['charm_score'], 100 + dye)
        self.assertEqual(root['achievements']['936']['count'], 125)
        mounts[153] = -1
        self.assertEqual(book.recalculate_yayun(state, self.tw), [])
        self.assertEqual(root['charm_score'], 140 + dye)
        mounts[154] = -1
        self.assertEqual(book.recalculate_yayun(state, self.tw),
                         [('rpc_yayun_achieve_finish', 1886, [])])
        self.assertEqual(root['charm_score'], 180 + dye)
        for level, row in self.tw.rows['yayun_score_class'].items():
            self.assertEqual(book.yayun_level(self.tw, row['score']), level)

    def test_one_random_chart_per_step_and_discounted_affordable_prefix(self):
        for count, gold, err in ((3, 100_000, 143152), (40, 10_500, 143153)):
            with self.subTest(error=err):
                state, _ = fresh_state(self.tw, {3118022: count}, gold)
                result = zw.upgrade(state, self.tw, 50, NOW, Random(7))
                self.assertEqual(result['data']['count'], 2)
                self.assertEqual(sum(d['exp'] for d in result['data']['mingpu_dict'].values()), 200)
                self.assertEqual(state[zw.ROOT]['upgrade_daily_times'], 2)
                self.assertEqual(bag_count(state, 3118022), count - 3)
                self.assertEqual(state['base']['gold'], gold - 10_500)
                before = deepcopy(state)
                self.assertEqual(zw.upgrade(state, self.tw, 50, NOW)['errcode'], err)
                self.assertEqual(state, before)

    def test_every_ziwei_stage_caps_exactly_without_lost_experience(self):
        dose = self.tw.get('ziwei_upgrade_cost', 1)['item_exp']
        for stage in range(3):
            for order in zw.ORDER:
                with self.subTest(stage=stage, order=order):
                    row = self.tw.get('ziwei_upgrade_base', f'1_{order}_{stage}')
                    start, limit = row['unlock_level'], row['level']
                    nodes = ziwei_nodes(order, stage, start)
                    expected = {}
                    for key in nodes:
                        mode = self.tw.get('ziwei_upgrade_base', key)['level_up_exp']
                        exp = self.tw.get('ziwei_upgrade_exp_cost', mode)
                        expected[key] = sum(exp[f'level_{i}'] for i in range(start + 1, limit + 1))
                    times, rem = divmod(sum(expected.values()), dose)
                    self.assertEqual(rem, 0)
                    items, gold = zw.lvup_cost(self.tw, 0, times)
                    state, _ = fresh_state(self.tw, {3118022: items + 3}, gold + 10000)
                    state[zw.ROOT] = {'stage': stage, 'level': nodes}
                    event = zw.upgrade(state, self.tw, times + 1001, NOW, Random(129))
                    self.assertEqual(event['data']['count'], times)
                    deltas = event['data']['mingpu_dict']
                    self.assertEqual({k: d['exp'] for k, d in deltas.items()}, expected)
                    self.assertEqual(state[zw.ROOT]['level'], ziwei_nodes(order, stage, limit))
                    self.assertEqual(state[zw.ROOT]['upgrade_daily_times'], times)
                    self.assertEqual((bag_count(state, 3118022), state['base']['gold']), (3, 10000))
                    before = deepcopy(state)
                    self.assertEqual(zw.upgrade(state, self.tw, 1, NOW)['errcode'], 143151)
                    self.assertEqual(state, before)

    def test_saved_zhan_wuji_xinde_pays_only_exp(self):
        state = {'base': {'school': 4, 'level': 90, 'exp': self.tw.level_start(90), 'gold': 0},
                 'attr': {'HP': 100, 'HP_MAX': 100}}
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        score = state['attr']['XIUWEI']
        state['skills'][413]['exp'] = 480
        self.assertEqual(growth.enhance(state, self.tw, [413], quick=True), 0)
        growth.recalculate(state, self.tw)
        skill = state['skills'][413]
        self.assertEqual((skill['_level'], skill['exp']), (3, 100))
        self.assertEqual((state['attr']['XIUWEI'], state['base']['gold']), (score + 40, 0))
        before = deepcopy(state)
        self.assertEqual(growth.enhance(state, self.tw, 413), growth.LACK_EXP)
        self.assertEqual(state, before)
