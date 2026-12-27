"""TW 63.1.1.79 school career projection. See services.xiuwei_rank."""
import unittest

from hjyy.services import xiuwei_rank as rank
from hjyy.services.tw_data import TwData
from hjyy.storage import xiuwei_rank as store
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from tests.unit.test_rank_p4e import CODEC, HOST, pid, row


class CareerBoards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def page(self, rows, school=4, page=1):
        return rank.ranklist(self.tw, rows, pid(1), f'shengya_{school}', page,
                             host=HOST, wire=CODEC.wire)[1]

    def test_all_ten_tags_use_school_not_offset_and_keep_other_boards_closed(self):
        records = [dict(row(i, 1, school=i), shengya=1000*i) for i in range(1, 11)]
        for school in range(1, 11):
            page = self.page(records, school)
            self.assertEqual([r['score'] for r in page['rank']], [school*1000])
            self.assertEqual(page['my_rank'], 0 if school == 1 else -1)
            self.assertEqual(page['bucket'], {str(school-1): 1})
        # Career scores alone must never rank a building.
        self.assertEqual(rank.standings(self.tw, records, 'feats_1_1'), [])
        for name in ('shengya', 'shengya_0', 'shengya_11', 'shengya_04', 'camp_rank'):
            expected = 'unavailable_board' if rank.known_board(self.tw, name) else 'unknown_board'
            with self.assertRaisesRegex(rank.Rejected, expected):
                rank.standings(self.tw, records, name)

    def test_score_mean_zeros_private_fields_cap_and_eligibility(self):
        data = {'career': {'score_data': {1: {'score': 2001}, 2: {'score': 0},
                                          'old_rank_score': 90000}}}
        self.assertEqual(CATALOG.project(data, View.STORE), data)
        self.assertEqual(CATALOG.project(data, View.OWNER), data)
        self.assertEqual(CATALOG.project(data, View.OBSERVER), {})
        records = [dict(row(1, 99999, school=4), **store._extra(data)),
                   dict(row(2, 10, school=4), shengya=200001),
                   dict(row(3, 1, school=4, level=44), shengya=1001),
                   dict(row(4, 1, school=4, forbid=1), shengya=1001),
                   dict(row(5, 5000, school=4), shengya=0), row(6, 10000, school=4)]
        page = self.page(records)
        self.assertEqual([r['score'] for r in page['rank']], [200000, 1000])
        self.assertEqual((page['my_rank'], page['bucket']), (1, {'0': 1, '199': 1}))
        self.assertNotIn('score_data', str(page))

    def test_bucket_includes_eligible_players_below_top_hundred(self):
        records = [dict(row(i, 0, school=4), shengya=1000+i) for i in range(1, 102)]
        page = self.page(records, page=5)
        self.assertEqual([r['score'] for r in page['rank']], list(range(1021, 1001, -1)))
        self.assertEqual((page['my_rank'], page['my_data']['score']), (-1, 1001))
        self.assertEqual(page['bucket'], {'1': 101})
        self.assertEqual(self.page(records, page=6)['rank'], [])
