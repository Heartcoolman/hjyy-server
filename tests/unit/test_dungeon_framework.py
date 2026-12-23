"""Unit tests for Wave 3 general 5-person dungeon framework (real TW tables)."""
from copy import deepcopy
import random
import time
import unittest

from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services.dungeon import (
    DungeonInstance, clamp_monster_level, can_need_item, daily_reset_ts,
    weekly_reset_ts, period_start, boss_reward_count, resolve_roll_winner,
    draw_pool, draw_team_items, dungeon_point, ERR_ENTER_SPACE_OF_NOT_IN_TEAM,
)
from hjyy.services.monsters import MonsterPoint
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, default_instance_data
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_catalog

DUNGEONS = (2040, 2041, 2050)
ALL_BOSSES = {18017, 22007, 18200, 18201, 18027, 18016, 18028}


class RealTablesAndLevelClamp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_all_108_monsters_and_7_bosses_present_in_real_tables(self):
        total = 0
        found_bosses = set()
        for spaceno in DUNGEONS:
            scene = self.tw.get('scene_info', spaceno)
            guide = self.tw.get('instance_guide', spaceno)
            rewards = self.tw.get('fuben_rewards', spaceno)
            self.assertEqual(scene['space_type'], 1)
            self.assertEqual(scene['team_min_num'], 1)
            self.assertEqual(guide['member_limit'], 5)
            self.assertIn(spaceno, self.tw.rows['instance_guide'])
            rows = self.tw.rows[f'spaces.s{spaceno}.monster']
            total += len(rows)
            lo, hi = scene['monster_level_min_max']
            for serial, row in rows.items():
                no = row['monster_no']
                point = dungeon_point(self.tw, spaceno, serial, no, 45 if spaceno == 2040 else (55 if spaceno == 2041 else 62))
                self.assertEqual(point.number, no)
                self.assertEqual(point.template['level'], 45 if spaceno == 2040 else (55 if spaceno == 2041 else 62))
                self.assertTrue(lo <= point.template['level'] <= hi)
                if point.template.get('level') != self.tw.get('monsters', no)['level']:
                    self.assertIsNot(point.template, self.tw.get('monsters', no))
                # Original archived row must be untouched.
                self.assertEqual(self.tw.get('monsters', no).get('level'), self.tw.rows['monsters'][no]['level'])
                self.assertEqual(MonsterPoint.load(self.tw, spaceno, serial).number, no)
            for bno in rewards['boss_no']:
                found_bosses.add(bno)
        self.assertEqual(total, 108)
        self.assertEqual(found_bosses, ALL_BOSSES)
        self.assertEqual(len(ALL_BOSSES), 7)

    def test_dynamic_level_clamp_bounds_and_readonly_templates(self):
        cases = [(2040, (40, 70), 18017), (2041, (50, 75), 18200), (2050, (60, 90), 18028)]
        for spaceno, bounds, boss in cases:
            lo, hi = bounds
            self.assertEqual(tuple(self.tw.get('scene_info', spaceno)['monster_level_min_max']), bounds)
            for avg, expected in ((1, lo), (lo, lo), ((lo + hi) // 2, (lo + hi) // 2), (hi, hi), (250, hi)):
                self.assertEqual(clamp_monster_level(avg, bounds), expected)
            static_level = self.tw.get('monsters', boss)['level']
            serial = next(k for k, r in self.tw.rows[f'spaces.s{spaceno}.monster'].items()
                          if r['monster_no'] == boss)
            point_low = dungeon_point(self.tw, spaceno, serial, boss, lo)
            point_high = dungeon_point(self.tw, spaceno, serial, boss, hi)
            self.assertEqual(point_low.template['level'], lo)
            self.assertEqual(point_high.template['level'], hi)
            self.assertEqual(self.tw.get('monsters', boss)['level'], static_level)
            # Constructing an Actor yields the scaled HP without mutating the table.
            class _App:
                def entity(self, kind, rid):
                    from hjyy.entities.base import Entity
                    return Entity(kind, rid, 12345)
            actor = point_high.create(_App())
            self.assertEqual(actor.properties.snapshot_root('base', View.OWNER)['level'], hi)

    def test_roll_priority_and_cross_school_need_rules(self):
        # 'n' > 'g' > 'b', same-tier max roll_point, all 'b' -> no winner.
        winner, point = resolve_roll_winner({b'a': ('g', 99), b'b': ('n', 1), b'c': ('b', 100)})
        self.assertEqual((winner, point), (b'b', 1))
        winner, point = resolve_roll_winner({b'a': ('g', 88), b'b': ('g', 20), b'c': ('n', 40)})
        self.assertEqual((winner, point), (b'c', 40))
        winner, point = resolve_roll_winner({b'a': ('g', 50), b'b': ('g', 91), b'c': ('b', 100)})
        self.assertEqual((winner, point), (b'b', 91))
        self.assertEqual(resolve_roll_winner({b'a': ('b', 0), b'b': ('b', 0)}), (b'', 0))

        # Real equipment: 101170 school_require=1, 101270 school_require=2.
        self.assertTrue(can_need_item(self.tw, 101170, 1))
        self.assertFalse(can_need_item(self.tw, 101170, 2))
        self.assertTrue(can_need_item(self.tw, 101270, 2))
        self.assertFalse(can_need_item(self.tw, 101270, 1))

    def test_0500_daily_and_weekly_reset_and_num_map_periods(self):
        # Local 2026-12-23 12:00 -> Wednesday; previous Monday 05:00 & today 05:00.
        lt = (2026, 12, 23, 12, 0, 0, 0, 0, -1)
        import time as _t
        noon = _t.mktime(lt)
        d0 = daily_reset_ts(noon)
        self.assertEqual(_t.localtime(d0).tm_hour, 5)
        self.assertEqual(_t.localtime(d0).tm_mday, 23)
        w0 = weekly_reset_ts(noon)
        self.assertEqual(_t.localtime(w0).tm_wday, 0)  # Monday
        self.assertEqual(_t.localtime(w0).tm_hour, 5)
        # Before 05:00 belongs to previous day's cycle.
        early = _t.mktime((2026, 12, 23, 3, 0, 0, 0, 0, -1))
        self.assertEqual(daily_reset_ts(early), _t.mktime((2026, 12, 22, 5, 0, 0, 0, 0, -1)))
        # Monday before 05:00 belongs to last week's cycle.
        mon_early = _t.mktime((2026, 12, 21, 2, 0, 0, 0, 0, -1))
        self.assertEqual(weekly_reset_ts(mon_early), _t.mktime((2026, 12, 14, 5, 0, 0, 0, 0, -1)))
        self.assertEqual(period_start(0, noon), d0)
        self.assertEqual(period_start(1, noon), w0)

        entry = {'refresh_ts': d0, 'num_map': {18017: 2, -18017: d0}}
        self.assertEqual(boss_reward_count(entry, 18017, 0, noon), 2)
        next_day = d0 + 86400
        self.assertEqual(boss_reward_count(entry, 18017, 0, next_day), 0)
        # Weekly boss retains count across daily 05:00 boundary until next Monday 05:00.
        w_entry = {'refresh_ts': w0, 'num_map': {18200: 1, -18200: w0}}
        next_day_for_weekly = min(d0 + 86400, w0 + 6 * 86400)
        self.assertEqual(boss_reward_count(w_entry, 18200, 1, next_day_for_weekly), 1)
        self.assertEqual(boss_reward_count(w_entry, 18200, 1, w0 + 7 * 86400), 0)

    def test_weighted_reward_draw_uses_real_table_items(self):
        rng = random.Random(20261223)
        row = self.tw.get('rewards', 3001)
        drops = draw_pool(self.tw, row.get('random_stuff_list'), rng)
        for no in drops:
            self.assertTrue(no in self.tw.rows['stuff_items'] or no in self.tw.rows['equips'])
        team_items = draw_team_items(self.tw, self.tw.get('rewards', 3004), rng)
        for no, cnt in team_items:
            self.assertGreater(cnt, 0)
            self.assertTrue(no in self.tw.rows['equips'] or no in self.tw.rows['stuff_items'])


class SchemaAndRoutes(unittest.TestCase):
    def test_c2s_routes_registered_with_catalog_and_exact_arities(self):
        reg = Registry()
        expected = {
            'apply_enter_space': (3,),
            'rpc_fuben_vote_result': (2,),
            'apply_exit_from_team_dungeon': (0,),
            'apply_back_to_fuben_space': (1,),
            'rpc_roll_vote_result': (2,),
            'instance_team_get_teammate_boss_reward_num': (0,),
        }
        for name, arity in expected.items():
            method = reg.current.by_name.get(name)
            self.assertIsNotNone(method, name)
            self.assertEqual(method.arity, arity)
            self.assertEqual(method.requires, 'catalog')
            self.assertEqual(reg.current.by_index.get(calculate_rpc_index(name)), name)

    def test_live_schema_flags_and_permissions_match_tw_declarations(self):
        tw = TwData.load()
        verify_catalog(CATALOG, tw)
        self.assertTrue(CATALOG.children['instance_data'].allows(View.OWNER))
        self.assertTrue(CATALOG.children['instance_data'].allows(View.STORE))
        self.assertFalse(CATALOG.children['drop_ascrip_data'].allows(View.OWNER))
        self.assertTrue(CATALOG.children['drop_ascrip_data'].allows(View.STORE))
        self.assertTrue(CATALOG.children['votes'].allows(View.OWNER))
        self.assertFalse(CATALOG.children['votes'].allows(View.STORE))
        self.assertTrue(CATALOG.children['roll_votes'].allows(View.OWNER))
        self.assertFalse(CATALOG.children['roll_votes'].allows(View.STORE))
        state = {'instance_data': default_instance_data(), 'drop_ascrip_data': {'refresh_ts': 0, 'num_map': {}},
                 'votes': {}, 'roll_votes': {}}
        CATALOG.children['instance_data'].validate(state['instance_data'])
        CATALOG.children['votes'].validate(state['votes'])
