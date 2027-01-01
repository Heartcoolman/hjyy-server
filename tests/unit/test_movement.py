import json
import math
import unittest

from hjyy.services.movement import Limits, MoveError, Travel
from hjyy.services.tables import DEFAULT_TABLES, TableError, Tables


class MovementLimits(unittest.TestCase):
    def setUp(self):
        self.limits = Limits((-20, -5, -20), (20, 5, 20), 10, 4)
        self.travel = Travel.start(self.limits, 100.0)

    def test_destination_inclusive_edges_and_finite_heading(self):
        self.limits.destination(self.limits.minimum, -math.tau)
        self.limits.destination(self.limits.maximum, math.tau)
        for xyz, yaw in (((0, 0), 0), ((1, False, 0), 0), ((1, 0, 0), math.nan),
                         ((math.inf, 0, 0), 0), ((0, 0, 0), 1e8), ((0, -5.01, 0), 0),
                         ((0, 0, -20.1), 0), ((20.1, 0, 0), 0)):
            with self.subTest(xyz=xyz, yaw=yaw), self.assertRaises(MoveError):
                self.limits.destination(xyz, yaw)

    def test_burst_limited_across_many_smaller_moves_and_zero_speed(self):
        for x in range(4):
            self.travel.check((x, 0, 0), (x+1, 0, 0), 0, 0, 100.0)
        self.assertEqual(self.travel.remaining, 0)
        for _ in range(30):
            with self.assertRaisesRegex(MoveError, 'distance_limit'):
                self.travel.check((4, 0, 0), (4.1, 0, 0), 0, 0, 100.0)
        self.travel.check((4, 0, 0), (4, .1, 0), 0, 0, 100.)
        self.assertEqual(self.travel.remaining, 0)
        self.travel.check((4, .1, 0), (4, 1, 1), 0, 10, 100.125)
        self.assertAlmostEqual(self.travel.remaining, 0.25)
        with self.assertRaises(MoveError):
            self.travel.check((4, 1, 1), (4, 1, 6), 0, 1, 1000000.0)
        self.assertAlmostEqual(self.travel.remaining, 0.25)
        self.assertEqual(self.travel.updated, 100.125)

    def test_speed_rejection_and_clock_rollback_do_not_increase_allowance(self):
        for speed in (-1, 10.01, math.nan, math.inf):
            with self.assertRaisesRegex(MoveError, 'speed_range'):
                self.travel.check((0, 0, 0), (0, 1, 0), 0, speed, 100.0)
        self.travel.check((0, 0, 0), (0, 0, 4), 0, 10, 100)
        self.travel.check((0, 0, 4), (0, 0, 4), 1, 0, 90)
        self.assertEqual(self.travel.updated, 100)
        with self.assertRaises(MoveError):
            self.travel.check((0, 0, 4), (1, 0, 4), 0, 10, 100)

    def test_teleport_allows_ground_settling_and_limits_duplicate_corrections(self):
        self.travel.relocate(140)
        with self.assertRaises(MoveError):
            self.travel.check((0, 0, 0), (3, 0, 0), 0, 1, 140)
        self.travel.check((0, 0, 0), (0, -0.25, 0), 0, 0, 140)
        self.assertTrue(self.travel.should_correct(140))
        self.assertFalse(self.travel.should_correct(140.24))
        self.assertTrue(self.travel.should_correct(140.25))
        self.travel.relocate(140.26)
        self.assertTrue(self.travel.should_correct(140.26))

    def test_reject_limits_that_exclude_existing_markers_or_spawn(self):
        for change in (dict(id=75), dict(test_only=False), dict(minimum=[0, 0]),
                       dict(minimum=[400, 51, 327]), dict(maximum=[423, 66, 341]),
                       dict(minimum=[433, 50, 308]), dict(burst=0), dict(max_speed=True),
                       dict(max_speed=0), dict(max_speed=float('inf')), dict(burst=11)):
            raw = json.loads(DEFAULT_TABLES.read_text())
            raw['tables']['movement'][0].update(change)
            with self.subTest(change=change), self.assertRaises(TableError):
                Tables.from_document(raw)

    def test_action_defaults_require_local_area_and_bounded_integer_energy(self):
        for fields in (dict(id=999), dict(stamina=True), dict(stamina=0),
                       dict(stamina=2**31), dict(test_only=False)):
            doc = json.loads(DEFAULT_TABLES.read_text())
            doc['tables']['actions'][0].update(fields)
            with self.subTest(fields=fields), self.assertRaises(TableError):
                Tables.from_document(doc)

    def test_visit_must_be_declared_and_separated_in_the_horizontal_plane(self):
        for change in (lambda t: t['visits'][0].update(home=2104),
                       lambda t: t['visits'][0].update(test_only=False),
                       lambda t: t['visits'][0].update(id=333),
                       lambda t: t['scenes'][1].update(test_only=False),
                       lambda t: t['movement'][1].update(minimum=[420, -152, 310])):
            raw = json.loads(DEFAULT_TABLES.read_text())
            change(raw['tables'])
            with self.subTest(line=change.__code__.co_firstlineno), self.assertRaises(TableError):
                Tables.from_document(raw)
