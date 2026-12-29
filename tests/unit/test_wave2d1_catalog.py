"""Full TW 63.1.1.79 catalog joins, no override rows. server-only draft."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
import unittest

from hjyy.services import b3_scene_interact as scene, day_play, mall, mounts
from hjyy.services.outfits import Outfits, OutfitError
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.mall import TZ

NOW = int(datetime(2026, 12, 27, tzinfo=TZ).timestamp())


class Catalog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.outfits = Outfits(cls.tw)
        cls.items = NormalItems.load(cls.tw)

    def fresh(self, school=4, body=1):
        state = dict(base=dict(school=school, body_type=body, level=129,
                               diamond=1000000, silver=1000000), equip_views={})
        self.items.initialize(state)
        self.outfits.restore_live(state, NOW)
        return state

    def test_every_sale_and_all_22_role_shapes_match_inventory_activation(self):
        accepted, blocked = set(), {}
        cases = [(school, body) for school, row in self.tw.rows['school_show'].items()
                 for body in row['bodytype']]
        self.assertEqual(len(cases), 22)
        for key, listing in self.tw.rows['mall_items_view'].items():
            source, _ = day_play.split_bound(listing['stuff_no'], self.tw)
            reasons = set()
            for school, body in cases:
                state = self.fresh(school, body)
                original = deepcopy(state)
                gaps = []
                code, _ = mall.buy(state, self.tw, 3, key, 1, NOW, gaps=gaps)
                if code:
                    reasons.update(gaps)
                    self.assertEqual(state, original)
                    continue
                accepted.add(key)
                (stack, record), = item_entries(state[NORMAL_BAG])
                self.assertEqual(record['No'], source)
                no = self.outfits.unlock(state, stack, NOW)
                self.assertNotIn(stack, state[NORMAL_BAG])
                result = self.outfits.plan(state['base'], state['equip_views']['has_views'], {}, [no])
                self.assertEqual(result[no]['index'], self.tw.get('equip_views', no)['view_type'])
            if key not in accepted:
                blocked[key] = reasons
        self.assertEqual((len(accepted), len(blocked)), (88, 2))
        self.assertEqual(set(blocked), {47, 48})
        self.assertTrue(all('appearance_unverified_item' in reasons for reasons in blocked.values()))
        self.assertEqual([self.tw.get('mall_items_view', k)['stuff_no'] for k in (47, 48)],
                         [201152, 202152])

    def test_unmapped_and_festival_items_remain_in_inventory(self):
        items = self.tw.rows['stuff_items']
        views = self.tw.rows['equip_views']
        missing = {203087: 364, 203088: 368, 203089: 372, 203090: 376, 203091: 380,
                   291012: 444, 291014: 3027, 2230600: 3907}
        festival = {n for n, row in items.items() if row.get('type') == 2
                    and views.get(row.get('meshes'), {}).get('festival_only')}
        self.assertEqual(len(festival), 18)
        for no, view in missing.items():
            self.assertEqual(items[no]['meshes'], view)
            self.assertNotIn(view, views)
        for no in set(missing) | festival:
            state = self.fresh()
            self.items.grant(state, no, 1)
            key, _ = next(item_entries(state[NORMAL_BAG]))
            before = deepcopy(state)
            with self.assertRaises(OutfitError) as exc:
                self.outfits.unlock(state, key, NOW)
            if no in missing:
                self.assertEqual(exc.exception.reason, 'missing_item_view')
            self.assertEqual(state, before)

    def test_sale_clock_duplicate_instances_and_expired_right(self):
        state = self.fresh()
        opening = self.tw.get('mall_items_view', 110)['onsell_time']
        stamp = int(datetime(*opening, tzinfo=TZ).timestamp())
        self.assertEqual(mall.buy(state, self.tw, 3, 110, 1, stamp-1)[0], mall.FORBIDDEN)
        self.assertEqual(mall.buy(state, self.tw, 3, 110, 1, stamp)[0], 0)
        state = self.fresh()
        self.assertNotEqual(mall.buy(state, self.tw, 3, 37, 2, NOW)[0], 0)
        self.assertEqual(mall.buy(state, self.tw, 3, 37, 1, NOW)[0], 0)
        before = deepcopy(state)
        self.assertNotEqual(mall.buy(state, self.tw, 3, 41, 1, NOW)[0], 0)
        self.assertEqual(before, state)
        key, _ = next(item_entries(state[NORMAL_BAG]))
        no = self.outfits.unlock(state, key, NOW)
        end = state['equip_views']['has_views'][no]
        self.assertEqual(mall.buy(state, self.tw, 3, 41, 1, end-1)[0], 112077)
        self.assertEqual(mall.buy(state, self.tw, 3, 41, 1, end)[0], 0)

    def test_all_wild_sources_and_spawn_policies(self):
        self.assertEqual([len(self.tw.rows[k]) for k in
                          ('com_wild_animal', 'wild_animal_map', 'wild_anim_fresh_config')], [10, 7, 44])
        for source in self.tw.rows['wild_animal_map']:
            row = scene._animal(self.tw, source)
            state = self.fresh()
            self.items.grant(state, source, 1)
            key, _ = next(item_entries(state[NORMAL_BAG]))
            for feed in row['teacher_stuff']:
                self.items.grant(state, feed, 1)
            scene.train(state, self.tw, key, NOW)
            end = state['tame_horse'][key]['deadline_ts']
            self.assertEqual(end, NOW + row['teacher_time'])
            with self.assertRaisesRegex(scene.Refused, 'horse_not_ready'):
                scene.settle(state, self.tw, key, end-1)
            scene.settle(state, self.tw, key, end)
            self.assertEqual([v['No'] for _, v in item_entries(state[NORMAL_BAG])],
                             [row['teacher_suc_stuff']])
        schedule = self.tw.rows['wild_anim_fresh_config'].values()
        expected = {no for row in schedule for no in row['horse']}
        actual = Counter()
        for area, locations in scene._grounds(self.tw).items():
            for serial, (row, xyz, respawn) in locations.items():
                self.assertFalse(scene.protected(self.tw, area, xyz))
                self.assertTrue(any(rule['location'][serial-1] == (area, *xyz)
                                    and row['no'] in rule['horse'] and respawn == rule['horse_time']
                                    for rule in schedule))
                actual[row['no']] += 1
        self.assertEqual(set(actual), expected)
        self.assertEqual(len(expected), 6)

    def test_saddle_sources_and_mount_profiles(self):
        rows = self.tw.rows
        self.assertEqual(len(rows['saddle_items']), 13)
        for no, data in rows['saddle_stuffs'].items():
            for source in data['stuff_nos']:
                item = rows['stuff_items'][source]
                self.assertEqual(item['saddle'], no)
                stamp = mounts.saddle_deadline(self.tw, item, NOW)
                days = item.get('effect_time', -1)
                self.assertEqual(stamp, NOW + days * 86400 if days > 0 else -1)
        self.assertEqual({k for k, row in rows['ride_data'].items() if row.get('support_fly')},
                         {43, 65, 91, 116, 120})
        accelerated = [k for k, row in rows['ride_data'].items() if row.get('acc_cd')]
        self.assertEqual(len(accelerated), 4)
        for no in accelerated:
            mount = dict(is_riding=True, riding_mode=1)
            normal = mounts.riding_speed(self.tw, mount, dict(dress_mount=no))
            fast = mounts.riding_speed(self.tw, mount, dict(dress_mount=no), boost=True)
            self.assertGreater(fast[1], normal[1])
            self.assertAlmostEqual(fast[0] / normal[0], fast[1] / normal[1])
