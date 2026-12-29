"""TW 63.1.1.79 server-only draft. Fractional production, deadlines and task evidence."""
from copy import deepcopy
import unittest

from hjyy.services import zongmen, zongmen_buildings as buildings, zongmen_draw as draw
from hjyy.services import zongmen_tasks as tasks
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync.zongmen import OBJ, TASK_FIELD
from hjyy.sync.zongmen_draw import DRAW


class WorkerChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)
        cls.period = buildings.misc(cls.tw)['product_timer']

    def setUp(self):
        self.state = {'base': {'level': 64}, 'tasks_data': {}}
        self.items.initialize(self.state)
        self.now = 1_800_000_000
        zid, space = zongmen.new_ids()
        zongmen.create(self.state, self.tw, '墨雨', hostnum=1001, owner_name='听雨', now=self.now,
                       zid=zid, space_id=space, normal_items=self.items)
        self.season = zongmen.active_season(self.tw, 1001, self.now)
        self.obj = self.state[OBJ]

    def recruit(self, count):
        result = draw.place(self.state, self.tw, 3171046, 1, [[float(i), 0.] for i in range(count)], False, 1,
                            season=self.season, now=self.now)
        draw.claim(self.state, self.tw, 1, result['flag_ids'], 1, season=self.season, now=self.now)
        return next(iter(self.obj['disciples']))

    def test_lazy_and_punctual_processing_agree_through_upgrade_and_time_reversal(self):
        who = self.recruit(1)
        for no in (5, 6, 7):
            buildings.upgrade(self.state, self.tw, no, 1, self.now)
        self.now += 6
        zongmen.settle(self.state, self.tw, self.now)
        tasks.claim_batch(self.state, self.tw, [8], 1, self.items)
        buildings.add_work(self.state, self.tw, 7, who, 7, self.now)
        self.now += 4 * self.period
        zongmen.settle(self.state, self.tw, self.now)
        buildings.dec_work(self.state, self.tw, 7, who)
        buildings.upgrade(self.state, self.tw, 1, 2, self.now)
        self.now += buildings.config(self.tw, 1, 2)['pro_time']
        zongmen.settle(self.state, self.tw, self.now)
        initial = buildings.buildings_info(self.tw, self.obj)['cangku']['stock'][3027]
        buildings.add_work(self.state, self.tw, 4, who, 7, self.now)
        stamp = self.now
        # The next shift comes before level two finishes; the following shift uses job 12.
        buildings.upgrade(self.state, self.tw, 4, 2, stamp + self.period - 1)
        online = deepcopy(self.state)
        for elapsed in (self.period, self.period + 479, 2 * self.period):
            zongmen.settle(online, self.tw, stamp + elapsed)
        end = stamp + 2 * self.period
        zongmen.settle(self.state, self.tw, end)
        self.assertEqual(online, self.state)
        projection = buildings.buildings_info(self.tw, self.obj)
        self.assertAlmostEqual(projection['cangku']['stock'][3027],
                               initial + (12.6 + 18.9 - 2 * 1.92) * 2 - 1384)
        self.assertEqual(projection['buildings_4']['worker'][who]['s_t'], self.now)
        for stamp in (end, end - 2 * self.period, end + self.period - 1):
            self.assertFalse(zongmen.settle(self.state, self.tw, stamp)['produced'])
        self.assertEqual(online, self.state)

    def test_shortage_spends_nothing_and_never_banks_missed_shifts(self):
        who = self.recruit(1)
        for no in (5, 6, 7):
            buildings.upgrade(self.state, self.tw, no, 1, self.now)
        zongmen.settle(self.state, self.tw, self.now + 6)
        buildings.add_work(self.state, self.tw, 5, who, 7, self.now + 6)
        start = self.now + 6
        zongmen.settle(self.state, self.tw, start + 300 * self.period)
        worker = self.obj['buildings'][5]['worker'][who]
        self.assertEqual(worker['unwork'], 1)
        old = dict(self.obj['stock'])
        zongmen.settle(self.state, self.tw, start + 400 * self.period)
        self.assertEqual(old, self.obj['stock'])
        tid = next(t for t, item in tasks.stage_instances(self.state, self.tw) if item['No'] == 9301)
        tasks.claim(self.state, self.tw, tid, self.items)
        zongmen.settle(self.state, self.tw, start + 401 * self.period)
        self.assertEqual(worker['unwork'], 0)
        projected = buildings.buildings_info(self.tw, self.obj)
        self.assertAlmostEqual(projected['buildings_5']['worker'][who]['output'][3028], 261 * 25.2)

    def test_rolls_before_phase_and_unverified_tower_claim(self):
        who = self.recruit(10)
        self.assertEqual(self.state[DRAW]['accumulative_draw_count'], 10)
        for no in (5, 6, 7):
            buildings.upgrade(self.state, self.tw, no, 1, self.now)
        zongmen.settle(self.state, self.tw, self.now + 6)
        for no in (4, 5, 6, 7):
            buildings.add_work(self.state, self.tw, no, who, 4, self.now + 6)
            tasks.mark(self.state, self.tw)
            buildings.dec_work(self.state, self.tw, no, who)
        tasks.claim_batch(self.state, self.tw, [8], 1, self.items)
        by_no = {item['No']: item for _, item in tasks.stage_instances(self.state, self.tw)}
        self.assertEqual(by_no[9309][TASK_FIELD], [3])
        self.assertEqual(by_no[9313][TASK_FIELD], [])
        self.assertEqual(tasks.CONDITION_NO['kaizong_pata_level'], 14)
        with self.assertRaises(buildings.Refused):
            tasks.claim(self.state, self.tw, by_no[9313]['ID'], self.items)
