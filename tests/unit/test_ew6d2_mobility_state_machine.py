"""TW 63.1.1.79 server-only draft. EW5 offline Android receipt times in milliseconds.

Only checked_position had absolute XZ. For each rejected sample reconstruct XZ
from the last accepted heading and logged horizontal length, never a correction.
"""
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import airborne, battle_effects, cutscene_motion, ground_motion, movement, qinggong
from hjyy.services.combat import Cast
from hjyy.services.tw_data import TwData
from tests.unit import test_ew6d1_mobility_extractors as terrain, test_jinling_air as jinling
from tests.unit.test_school_skills_p1a import _monster


def forward(origin, yaw, length, height):
    return origin[0]+math.sin(yaw)*length, height, origin[2]+math.cos(yaw)*length


# Main P3593–3700, P3947–4070, P4428–4477, P4599–4661.
# Two-element tuples are reconstructed (radial XZ, absolute Y).
JUMPS = (
    (3593, 7, (-982.215942, -3.603246, 360.268005, 3.112), (
        (0.0, 305),
        (153.882, True),
        (154.476, (-982.216248, -3.603245, 360.279114, 3.112)),
        (156.044, False),
        (156.222, (-982.21759, -2.306675, 360.324585, 3.112)),
        (286.399, (-982.214966, -1.059722, 360.235443, 3.112)),
        (391.516, (-982.213257, -0.605284, 360.178284, 3.112)),
        (434.536, 306),
        (477.481, (-982.213257, -0.595402, 360.178284, 3.112)),
        (477.578, (-982.213257, -0.524493, 360.178284, 3.112)),
        (590.164, (-982.213257, -0.014311, 360.178284, 3.112)),
        (718.955, (-982.213257, 1.273016, 360.178284, 3.112)),
        (830.793, (-982.213257, 3.276598, 360.178284, 3.112)),
        (950.229, (-982.213257, 3.820598, 360.178284, 3.112)),
        (1070.58, (-982.213257, 3.49043, 360.178284, 3.112)),
        (1153.912, 307),
        (1195.316, (-982.213257, 3.635709, 360.178284, 3.112)),
        (1314.243, (-982.213257, 5.52151, 360.178284, 3.112)),
        (1432.537, (-982.207764, 7.609398, 359.992493, 3.112)),
        (1554.61, (-982.173767, 9.720272, 358.842682, 3.112)),
        (1675.403, (-982.132202, 11.303943, 357.439392, 3.112)),
        (1796.639, (-982.092285, 11.656417, 356.089996, 3.112)),
        (1919.457, (-982.054443, 11.362466, 354.812042, 3.112)),
        (2039.663, (-982.018921, 10.661108, 353.612274, 3.112)),
        (2160.651, (-981.981323, 9.219549, 352.342834, 3.112)),
        (2281.715, (-981.942383, 6.891073, 351.026733, 3.112)),
        (2400.68, (-981.902344, 3.638439, 349.673401, 3.112)),
        (2519.196, (-981.863159, -0.38753, 348.350037, 3.112)),
        (2639.928, True),
        (2640.234, (1.539278, -3.6966)),
        (2680.744, 1107),
        (2727.895, 2115),
        (2833.583, (-981.802551, -3.696644, 346.302216, 3.112)),
        (2834.343, (-981.802551, -3.696644, 346.302216, 3.112)),
        (4166.317, 0),
    )),
    (3947, 17, (111.840492, 33.931175, 89.809067, -2.3377), (
        (0.0, 305),
        (106.076, True),
        (106.264, (111.848732, 33.931171, 89.817001, -2.3377)),
        (106.37, False),
        (106.613, (111.883125, 34.582962, 89.850151, -2.3377)),
        (226.338, (111.841805, 36.104038, 89.810326, -2.3377)),
        (345.866, (111.785164, 36.800236, 89.755745, -2.3377)),
        (431.997, 306),
        (474.717, (111.775124, 36.957325, 89.746071, -2.3377)),
        (589.138, (111.775124, 37.472961, 89.746071, -2.3377)),
        (712.087, (111.775124, 38.807106, 89.746071, -2.3377)),
        (831.133, (111.775124, 40.777447, 89.746071, -2.3377)),
        (949.926, (111.775124, 41.300598, 89.746071, -2.3377)),
        (1071.075, (111.775124, 40.970795, 89.746071, -2.3377)),
        (1156.153, 307),
        (1252.209, (111.775124, 41.121861, 89.746071, 1.125702)),
        (1959.733, (111.77681, 42.83268, 89.747009, 1.06447)),
        (1959.931, (112.509735, 45.061256, 90.177719, 1.048871)),
        (1960.029, (113.721619, 47.151829, 90.913742, 1.019257)),
        (1960.136, (114.916229, 48.749985, 91.63369, 1.019965)),
        (1960.244, (1.336157, 49.1452)),
        (1960.518, (2.610079, 48.86)),
        (2033.963, (3.800869, 48.1877)),
        (2153.148, (5.056314, 46.8096)),
        (2275.736, (6.388721, 44.4976)),
        (2393.607, (7.733082, 41.3121)),
        (2514.606, (8.87116, 37.2771)),
        (2599.633, True),
        (2636.374, 2115),
        (2679.676, (9.516797, 35.1063)),
        (2756.776, (9.541254, 35.1261)),
        (2797.406, 0),
        (2805.19, (9.541254, 35.1261)),
        (2838.418, (9.552715, 35.1353)),
        (3041.018, (9.793713, 35.3241)),
        (3083.236, False),
    )),
    (4428, 17, (128.884918, 40.123657, 100.882668, 1.018066), (
        (0.0, 305),
        (46.72, (128.875458, 40.123657, 100.876831, 1.018066)),
        (72.846, False),
        (114.511, (128.834442, 40.836121, 100.851524, 1.018066)),
        (236.73, (128.886871, 42.330414, 100.883865, 1.018066)),
        (354.41, (128.951019, 42.995636, 100.923439, 1.018066)),
        (435.064, 306),
        (476.758, (128.962097, 43.147999, 100.930283, 1.018066)),
        (595.891, (128.962097, 43.676361, 100.930283, 1.018066)),
        (715.689, (128.962097, 44.9599, 100.930283, 1.018066)),
        (837.085, (128.962097, 46.976727, 100.930283, 1.018066)),
        (958.356, (128.962097, 47.489452, 100.930283, 1.018066)),
        (1076.518, (128.962097, 47.157383, 100.930283, 1.018066)),
        (1158.624, 307),
        (1200.95, (128.962097, 47.302448, 100.930283, 1.018066)),
        (1319.511, (128.962097, 49.188251, 100.930283, -2.212962)),
        (1439.46, (128.960388, 51.270489, 100.92923, -2.118696)),
        (1558.773, (128.242096, 53.355331, 100.476212, -2.126248)),
        (1678.193, (127.064606, 54.934971, 99.748032, -2.124394)),
        (1798.698, (125.922409, 55.320675, 99.039268, -2.127712)),
        (1920.354, (124.841103, 55.033531, 98.36779, -2.126251)),
        (2040.852, (123.820267, 54.347778, 97.7379, -2.128314)),
        (2161.588, (122.739944, 52.940228, 97.077164, -2.117284)),
        (2281.624, (121.627373, 50.661839, 96.394249, -2.117426)),
        (2401.619, (120.466484, 47.423412, 95.679626, -2.119796)),
        (2520.832, (119.336937, 43.403259, 94.988792, -2.119694)),
        (2640.946, (1.527699, 39.4016)),
        (2727.121, 1107),
        (2787.661, (117.196526, 36.44817, 93.674583, -2.122953)),
        (2841.623, True),
        (2880.809, (115.801453, 33.931175, 92.82074, -2.12266)),
        (2922.503, 2115),
        (3001.876, (114.871849, 33.931171, 92.249168, -2.121175)),
        (3044.208, (114.871849, 33.931171, 92.249168, -2.121228)),
        (3083.266, 0),
    )),
    (4599, 17, (125.4692, 42.124142, 98.812347, 1.021843), (
        (0.0, 305),
        (52.056, (125.459457, 42.124142, 98.806389, 1.021843)),
        (65.965, False),
        (112.767, (125.41861, 42.80407, 98.781403, 1.021843)),
        (231.974, (125.469109, 44.30941, 98.812294, 1.021843)),
        (341.771, (125.535713, 44.998253, 98.853027, 1.021843)),
        (426.945, 306),
        (486.894, (125.54657, 45.144798, 98.859673, 1.021843)),
        (581.955, (125.54657, 45.65498, 98.859673, 1.021843)),
        (706.173, (125.54657, 46.978367, 98.859673, 1.021843)),
        (828.308, (125.54657, 48.987587, 98.859673, 1.021843)),
        (946.007, (125.54657, 49.489891, 98.859673, 1.021843)),
        (1066.461, (125.54657, 49.149532, 98.859673, 1.021843)),
        (1152.909, 307),
        (1207.429, (125.54657, 49.317513, 98.859673, 1.021843)),
        (1310.208, (125.54657, 51.165554, 98.859673, -2.207218)),
        (1430.613, (125.544876, 53.283699, 98.85865, -2.112952)),
        (1550.583, (124.811539, 55.391712, 98.405518, -2.112932)),
        (1671.118, (123.629257, 56.962364, 97.666985, -2.11865)),
        (1791.287, (122.47718, 57.314373, 96.963341, -2.121968)),
        (1911.936, (121.408646, 57.029305, 96.308159, -2.120507)),
        (2032.439, (120.383194, 56.335274, 95.685074, -2.12257)),
        (2159.231, (119.299736, 54.913799, 95.025993, -2.121422)),
        (2273.839, (118.166374, 52.584751, 94.339333, -2.111682)),
        (2457.661, (117.00882, 49.341206, 93.637154, -2.114052)),
        (2518.966, (115.844711, 45.200909, 92.930954, -2.11395)),
        (2637.728, (1.539898, 41.1964)),
        (2678.134, 1107),
        (2759.426, (113.607094, 37.929005, 91.575813, -2.117209)),
        (2878.887, True),
        (2879.049, (112.2771, 33.931171, 90.77179, -2.116916)),
        (3046.195, 2115),
        (3102.276, (111.381096, 33.931171, 90.228508, -2.115504)),
        (3131.465, 0),
    )),
)


class Motion(unittest.IsolatedAsyncioTestCase):
    setUp = jinling.JinlingAir.setUp
    move = jinling.JinlingAir.move
    jump = jinling.JinlingAir.jump

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def yunmeng(self):
        self.home.school, self.home.body_type = 3, 0
        self.p.state['base']['school'] = 3
        qinggong.initialize(self.p.state, self.tw, 0.)

    async def test_four_flights_with_original_intervals_and_independent_contacts(self):
        for line, scene, origin, frames in JUMPS:
            with self.subTest(line=line):
                self.setUp()
                self.yunmeng()
                p = self.p
                self.home.spaceno = scene
                self.home.position, self.home.yaw = origin[:3], origin[3]
                anchor = origin
                for ms, value in frames:
                    now = 1 + ms/1000
                    if type(value) is bool:
                        p.air.contact(p, value, now)
                    elif type(value) is int:
                        await self.jump(now, value)
                    else:
                        if len(value) == 4:
                            anchor = value
                            xyz = value[:3]
                        else:
                            xyz = forward(anchor, anchor[3], *value)
                        self.move(now, xyz)
                    self.assertFalse(await p.air.tick(p, now), ms)
                self.assertIs(p.actor.body, self.home)
                # P4070 starts a new off-ground interval after settlement.
                self.assertEqual(p.air.on_land, line != 3947)
                self.assertFalse(p.air.active)
                self.assertFalse(any(k['event'] in ('action_rejected', 'jump_recovery')
                                     for _, k in p.logs))

    def test_all_paid_model_arcs_match_graph_and_have_finite_path(self):
        seen = set()
        for school, row in self.tw.rows['school_show'].items():
            for body, model in zip(row['bodytype'], row['model_id_2'], strict=True):
                self.home.school, self.home.body_type = school, body
                for stage in range(1, 4):
                    arc = airborne.slow_track(self.tw, self.home, stage)
                    self.assertGreater(arc.rise, 0)
                    self.assertAlmostEqual(arc.length(0), 0)
                    self.assertGreaterEqual(arc.length(arc.duration), arc.rise)
                    self.assertEqual(arc.length(arc.duration), arc.length(100))
                    seen.add((model, stage))
        self.assertEqual(len(seen), 66)

    async def test_only_paid_current_stage_can_drain_a_pause(self):
        self.yunmeng()
        p = self.p
        x, y, z = origin = self.home.position
        p.state['jump'].update(JP=0., JP_resume_ts=1.)
        await self.jump(1., 305)
        self.assertFalse(p.air.active)
        p.state['jump']['JP'] = p.state['attr']['QINGGONG_VALUE']
        await self.jump(1.1, 305)
        p.air.contact(p, False, 1.11)
        self.move(1.2, (x, y+1, z))
        await self.jump(1.9, 306)
        stage = p.air._stage
        await self.jump(1.91, 306)
        self.assertIs(p.air._stage, stage)
        self.move(1.91, (x+3, y+1, z))
        before = p.travel.updated, p.travel.remaining, stage.spent_xz, stage.spent_y
        for bad in ((x+5, y+1, z), (x+3, y+12, z), (x+3, y-10, z)):
            with self.assertRaises(movement.MoveError):
                self.move(1.911, bad)
        self.assertEqual(before, (p.travel.updated, p.travel.remaining, stage.spent_xz, stage.spent_y))
        self.assertTrue(await p.air.tick(p, p.air.deadline))
        self.assertEqual(self.home.position, origin)

    def test_time_spent_waiting_for_lock_is_not_movement_credit(self):
        t = self.p.travel
        x, y, z = a = self.home.position
        self.move(1., (x+4, y, z))
        b = self.home.position
        with self.assertRaises(movement.MoveError):
            t.check(b, a, 0, 0, 2., player=self.p, received_at=1.001)
        self.assertEqual((t.updated, t.remaining, t._last_pose), (1., 0., b))

    def dash(self, origin, target_pos, *, delay=0., locked=True):
        p = self.p
        self.home.spaceno, self.home.position = 2040, origin
        target = _monster(self.tw, no=self.tw.get('spaces.s2040.monster', 80)['monster_no'],
                          scene=2040, pos=target_pos)
        self.world.add_monster(target)
        row = self.tw.get('skill', '420_1')
        p.combat.cast = Cast(row, None, row['id'], 1, p.view.epoch, target.entity.wire_id, 6.)
        p.travel.begin_skill(self.tw, p, 1.+delay, target=target if locked else None, received_at=1.)
        return target

    def test_nine_harbor_round_trips_using_checked_endpoints_as_lock_proxies(self):
        # Main protocol. Rebuild missing target snapshots from the last
        # verified outward pose. P13317 returned before the duplicate P13320.
        trips = (
            (9784, (293.874512,-216.026855,584.041748), (283.475006,-216.04071,585.150024),
             729.845, 2870.499, ()),
            (10838, (176.290558,-221.77829,558.55365), (179.98204,-221.760376,558.647766),
             725.216, 2854.892, ()),
            (12515, (156.05426,-220.264526,412.220947), (156.011597,-220.264496,401.529785),
             715.605, 2858.196, ((9.585, (156.053543,-220.264526,412.039917)),
                                 (35.659, (156.053452,-220.264526,412.016998)))),
            (12890, (155.677521,-220.264526,412.032043), (156.008759,-220.264633,401.602112),
             726.817, 2843.104, ()),
            (13291, (156.164047,-220.264526,407.212036), (156.007187,-220.264679,401.64209),
             718.517, 2849.886, ()),
            (13658, (155.83075,-220.264526,408.228394), (156.007507,-220.265167,401.805695),
             725.162, 2850.622, ((4.746, (155.846436,-220.264526,407.6586)),)),
            (13984, (155.732788,-220.264526,411.783752), (156.007187,-220.265198,401.817657),
             724.33, 2854.68, ()),
            (14136, (155.732788,-220.264526,411.783752), (156.006271,-220.265442,401.877655),
             717.399, 2840.511, ((5.114, (155.74852,-220.264526,411.213959)),)),
            (14410, (161.286743,-220.294937,412.142578), (156.136444,-220.264526,402.25061),
             721.996, 2866.12, ()),
        )
        for line, origin, dest, out, back, steps in trips:
            with self.subTest(line=line):
                self.setUp()
                self.dash(origin, dest, delay=.061987 if line == 13291 else 0.)
                for ms, pos in steps:
                    self.move(1.+ms/1000, pos)
                before = self.home.position
                self.move(1.+out/1000, dest)
                if line == 13291:
                    self.move(1.75834, (156.007187,-220.265244,401.64209))
                self.move(1.+back/1000, before)
                if line == 13291:
                    self.move(3.887752, origin)
                self.assertEqual(self.home.position, before)
                if math.dist(before, dest) > self.p.travel.limits.burst:
                    self.assertIsNone(self.p.travel.skill)
                    with self.assertRaises(movement.MoveError):
                        self.move(1.+back/1000, dest)

    def test_three_harbor_reconstructed_pairs_use_height_and_paid_offset_once(self):
        # W4367 and W5707. Missing XZ projected along accepted facing.
        boss = self.tw.get('spaces.s2040.monster', 80)['position']
        start = (163.667953, -220.307022, 413.329193)
        for line, origin, target, yaw, delta, length, times in (
                (11617, (140.543198,-222.59584,502.794952), (148.4956,-223.5114,494.8078),
                 2.347463, -.9714, 10.948272, (.717947, .757093)),
                (15448, start, boss, -2.433504, .0425, 11.515829, (.714363, .753827)),
                (15632, start, boss, -2.433503, .0425, 10.945827, (.709011, .748332))):
            with self.subTest(line=line):
                self.setUp()
                self.dash(origin, target)
                if line == 15632:
                    self.move(1.005224, (163.297241,-220.307022,412.89621))
                    self.assertAlmostEqual(self.p.travel.remaining, 4-.570002, delta=.00001)
                old = self.home.position
                dest = forward(old, yaw, length, old[1]+delta)
                for dt in times:
                    self.move(1+dt, dest)
                motion = self.p.travel.skill
                self.assertEqual(motion.outbound, (old, dest))
                self.assertAlmostEqual(motion.offset, 0. if line == 11617 else .418, delta=.01)
                self.assertLess(self.p.travel.remaining, 1.)
                with self.assertRaises(movement.MoveError):
                    self.move(1+times[1], old)
                self.move(3.849886, old)
                self.assertIsNone(self.p.travel.skill)

    def test_no_attack_range_credit_or_target_replacement(self):
        origin = (163.667953,-220.307022,413.329193)
        boss = self.tw.get('spaces.s2040.monster', 80)['position']
        for bad in ('unverified', 'selected', 'replaced', 'reverse', 'side', 'height', 'range',
                    'interrupted', 'expired', 'early', 'insufficient'):
            with self.subTest(bad=bad):
                self.setUp()
                p = self.p
                target = self.dash(origin, boss, locked=bad != 'unverified')
                xyz = forward(origin, -2.433504, 11.515829, boss[1])
                when = 1.715
                if bad == 'selected':
                    p.combat.target = p.actor.entity.wire_id
                elif bad == 'replaced':
                    p.view.members[target.guid].actor = p.actor
                elif bad == 'reverse':
                    xyz = forward(origin, -2.433504, -11.515829, boss[1])
                elif bad == 'side':
                    xyz = forward(boss, -2.433504+math.pi/2, .6, boss[1])
                elif bad == 'height':
                    xyz = xyz[0], xyz[1]+2, xyz[2]
                elif bad == 'range':
                    xyz = forward(origin, -2.433504, p.combat.cast.row['attack_distance_horizontal'], boss[1])
                elif bad == 'interrupted':
                    p.travel.end_skill(p.combat.cast)
                elif bad == 'expired':
                    when = 6.
                elif bad == 'early':
                    when = 1.4
                elif bad == 'insufficient':
                    p.travel.updated, p.travel.remaining = 1.5, 0.
                    # A small ordinary step drains fresh credit right before the dash.
                    self.move(1.71, forward(origin, -2.433504, 2.9, origin[1]))
                before = p.travel.updated, p.travel.remaining, self.home.position
                with self.assertRaises(movement.MoveError):
                    self.move(when, xyz)
                self.assertEqual(before, (p.travel.updated, p.travel.remaining, self.home.position))

    def test_hot_cast_motion_and_movie_need_no_synchronous_projection_read(self):
        origin = (163.667953,-220.307022,413.329193)
        boss = self.tw.get('spaces.s2040.monster', 80)['position']
        # Prime the simulated world (PvP modules, real monster tables) as
        # production startup would, then forbid any disk read in the loop.
        self.dash(origin, boss)
        self.move(1.715, boss)
        self.setUp()
        with patch.object(Path, 'open', side_effect=AssertionError('motion I/O')):
            self.dash(origin, boss)
            self.move(1.715, boss)
            self.move(3.849, origin)
            self.p.air.play(self.p, 204005, b'', 4.)
            self.p.air.playback.close(self.p, stopped=5.)

    def queued(self, missing):
        p = self.p
        p.space_id = new_id()
        p.session.app.codec = IdCodec('base64')
        self.home.school, self.home.spaceno = 6, 74
        self.home.body_type = self.tw.get('school_show', 6)['bodytype'][0]
        origin = self.home.position = (361.618622,67.438469,397.905762)
        yaw = self.home.yaw = -1.55743
        self.move(.5, origin)
        if missing != 'start':
            local = new_id() if missing == 'instance' else p.space_id
            p.travel.local_move(p, True, (p.session.app.codec.wire(local),), .9)
        for tid, (no, t) in enumerate(((607, 1.), (601, 3.01825)), 1):
            row = self.tw.get('skill', f'{no}_1')
            target = p.actor.entity.wire_id if missing == 'target' and tid == 2 else b''
            p.combat.cast = cast = Cast(row, None, no, tid, p.view.epoch, target, 6., yaw=yaw)
            p.travel.begin_skill(self.tw, p, t)
        end = forward(origin, yaw, 7.419061, origin[1]+1.5906)
        if missing != 'end':
            p.combat.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
            p.combat.cast = None
            with patch.object(movement.time, 'monotonic', return_value=4.):
                p.travel.end_skill(cast)
        if missing == 'direction':
            end = forward(origin, yaw, -7.419061, origin[1]+1.5906)
        if missing == 'space':
            p.space_id = new_id()
        if missing != 'stop':
            point = origin if missing == 'mismatch' else end
            p.travel.local_move(p, False, (list(point), missing != 'flag'), 4.002)
        self.assertEqual(self.home.position, origin)
        return end

    def test_unsampled_root_requires_one_uninterrupted_local_pair(self):
        for missing in ('start', 'instance', 'space', 'end', 'stop', 'flag', 'mismatch', 'target',
                        'selection', 'direction', 'epoch', 'actor', 'expired', 'death', 'control',
                        'normal_pose', 'relocation', 'movie', 'logout', 'duplicate'):
            with self.subTest(missing=missing):
                self.setUp()
                end = self.queued(missing)
                p = self.p
                if missing == 'selection':
                    p.combat.target = p.actor.entity.wire_id
                if missing == 'epoch':
                    p.view.epoch += 1
                if missing == 'actor':
                    p.actor = SimpleNamespace(**vars(p.actor))
                if missing == 'death':
                    p.combat.dead = True
                if missing == 'control':
                    battle_effects.apply(p.combat.effects, self.tw, 1000001, 4., 5)
                if missing == 'normal_pose':
                    self.move(4.003, self.home.position)
                if missing == 'relocation':
                    p.travel.relocate(4.003)
                if missing == 'movie':
                    p.air.play(p, 204005, b'', 4.003)
                if missing == 'logout':
                    qinggong.logout_change(p, 4.003)
                if missing == 'duplicate':
                    self.move(4.01, end)
                    self.assertIsNone(p.travel.queued)
                    end = forward(end, self.home.yaw, 7.419061, end[1])
                before = p.travel.remaining, p.travel.updated, self.home.position
                with self.assertRaises(movement.MoveError):
                    self.move(27. if missing == 'expired' else 4.02, end)
                self.assertEqual(before, (p.travel.remaining, p.travel.updated, self.home.position))

    def test_film_branch_origin_epoch_duplicate_stop_and_deadline(self):
        p, t = self.p, self.p.travel
        self.home.spaceno = 2040
        self.home.position = (162.926529,-220.284866,412.463226)
        actor = cutscene_motion.branches(204005, self.home.body_type)[0][1]
        x, _, z = actor['position']
        info = pb.PositionInfo(pos=pb.Position(x=x, y=-220.264526, z=z), dir=pb.Direction(yaw=0.),
                               stamp=1, sextra=b'')
        for bad in ('offset', 'speed', 'expired', 'epoch', 'replay', 'origin', 'third', 'late_pair'):
            with self.subTest(bad=bad):
                p.air.play(p, 204005, b'', 1.)
                play = p.air.playback
                play.close(p, stopped=2.)
                before = self.home.position, t.updated, t.remaining
                self.assertTrue(t.discard_movie_tail(p, info, 2.019636))
                second = pb.PositionInfo.FromString(info.SerializeToString())
                now = 2.050840
                if bad == 'speed':
                    second.speed = 0.
                if bad == 'offset':
                    second.pos.x += .1
                if bad == 'origin':
                    second.pos.x, second.pos.y, second.pos.z = self.home.position
                if bad == 'epoch':
                    p.view.epoch += 1
                if bad == 'expired':
                    now = 2.121
                if bad in ('third', 'replay', 'late_pair'):
                    if bad == 'late_pair':
                        now = 2.098527
                    self.assertTrue(t.discard_movie_tail(p, second, now))
                    if bad == 'replay':
                        play.close(p, stopped=now)
                    now += .001
                self.assertFalse(t.discard_movie_tail(p, second, now))
                self.assertIsNone(t.movie_stop)
                self.assertEqual(before, (self.home.position, t.updated, t.remaining))

    def ride(self):
        p = self.p
        self.home.spaceno = 5
        p.space_id = new_id()
        p.state['mount'].update(is_riding=True, riding_mode=1, used_mount='87')
        p.state['mounts_data'].update(dress_mount=87, has_mounts={87:-1}, dress_mounts={1:87})
        self.home.position = terrain.P7179

    def test_ground_adjustments_never_authorize_flight_or_expired_mounts(self):
        self.ride()
        with patch.object(ground_motion.shared(), 'query', side_effect=AssertionError):
            self.move(1., terrain.P7182)
            x, y, z = self.home.position
            self.move(1.2, (x, y+.05, z))
            before = self.home.position
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(1.2, (x, y+1., z))
            self.assertEqual(self.home.position, before)
            self.move(1.3, terrain.forward(1., -226.3574))
            self.p.state['mount']['is_flying'] = True
            with self.assertRaisesRegex(movement.MoveError, 'flight_limit'):
                self.move(1.4, before)
            self.p.state['mounts_data']['has_mounts'][87] = 1
            with self.assertRaisesRegex(movement.MoveError, 'invalid_mount'):
                self.move(1.4, before)

    def test_small_steps_share_one_vertical_anchor_across_mount_changes(self):
        self.ride()
        t = self.p.travel
        x, y, z = self.home.position
        for i, rise in enumerate((.05, .09, .14, .5)):
            self.move(1.+i*.1, (x+.2*(i+1), y+rise, z))
        t.mount_changed(self.p, True)
        accepted = self.home.position, t.updated, t.remaining
        # Each chord fits, but not the cumulative rise from the ground anchor.
        for q in ((x+.8, y+1.39, z), (x+1., y+2., z)):
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(1.4, q)
            self.assertEqual(accepted, (self.home.position, t.updated, t.remaining))

    @unittest.skipUnless(terrain._has_archive(), 'requires local TW archive')
    def test_shoreline_rock_heightfield_and_overlapping_step(self):
        # P7177–7352. The first rejected meter uses measured yaw. Later
        # radial bearings are reconstructed fits to the archived surface
        # and logged dy, not captured XZ. Unsampled turns are separate runs.
        self.ride()
        engine = ground_motion.shared()
        end = (189.678558,-222.944473,574.802917)
        self.assertTrue(engine.prepare(5, terrain.P7179, end))
        p = self.p
        p.state['jump'].update(InWater=1, InDeepWater=0)
        self.move(.818696, terrain.P7179)
        self.move(1., terrain.P7182)
        p.state['jump']['InWater'] = 0
        x, y, z = terrain.P7182
        for lift in (.05, .1):
            self.move(1.1, (x,y+lift,z))
        for lift in (1., 14.):
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(1.1, (x,y+lift,z))
        for time, q in ((1.200747, terrain.forward(1., -226.3574)),
                        (1.406079, terrain.P7190), (1.607241, terrain.P7192)):
            self.move(time, q)
        for at, dist, yaw, rise in ((.80818,3.932719,-3.071,2.8233), (1.01024,4.717098,-2.939,3.6459),
                                    (1.211254,5.123906,-2.772,3.837), (1.415658,5.309891,-2.586,3.9723)):
            self.move(1.+at, forward(terrain.P7182, yaw, dist, y+rise))
        self.home.position = terrain.P7182
        p.travel.relocate(5.)
        p.air.contact(p, True, 5.)
        for at, dist, yaw, rise in ((4.650105,2.295636,-3.095,1.7666), (4.850547,3.295634,-3.097,2.4704),
                                    (5.052585,4.242571,-3.232,3.165), (5.265878,4.959548,-2.892,3.7256),
                                    (5.466612,5.175842,-2.708,3.8846)):
            self.move(1.+at, forward(terrain.P7182, yaw, dist, y+rise))
        self.home.position = terrain.P7182
        p.travel.relocate(9.)
        p.air.contact(p, False, 9.49787)
        p.air.contact(p, True, 9.562799)
        for at, q in ((9.097961, terrain.P7334), (9.298435, (195.16748,-225.590607,575.635193)),
                      (9.498608, terrain.P7338), (9.699158, terrain.P7340),
                      (9.899212, (193.761108,-223.736954,573.402161)),
                      (10.101923, (192.791031,-223.594345,573.644653)),
                      (10.305848, (191.863068,-223.474258,573.983643)),
                      (10.505969, (190.926849,-223.445847,574.334778)), (10.770919, end)):
            self.move(1.+at, q)
        self.assertEqual(self.home.position, end)

    async def test_small_steps_cannot_outlive_the_arc_or_fund_another_ascent(self):
        self.yunmeng()
        p = self.p
        x, y, z = origin = self.home.position
        await self.jump(1., 305)
        p.air.contact(p, False, 1.01)
        self.move(1.2, (x, y+2, z))
        self.move(1.4, (x+1, y+1.8, z))
        self.move(1.5, (x+2, y+1.5, z))
        self.assertEqual(p.air.phase, 'pending_fall')
        self.move(1.51, (x+2, y+1.5, z))
        self.move(1.52, (x+2, y+1.55, z))
        self.assertEqual(p.air.phase, 'pending_fall')
        with self.assertRaises(movement.MoveError):
            self.move(1.53, (x+2, y+1.6, z))
        with self.assertRaises(movement.MoveError):
            self.move(1.6, (x+2, y+2.5, z))
        with self.assertRaises(movement.MoveError):
            self.move(3., (x+2, y+2.5, z))
        # The frame arrived before expiry, although dispatch waited for the lock.
        p.travel.check(p.actor.body.position, p.actor.body.position, 0., 0., p.air.deadline,
                       received_at=1.65, player=p)
        self.assertEqual(p.travel.updated, 1.65)
        with self.assertRaises(movement.MoveError):
            p.travel.check(p.actor.body.position, origin, 0., 0., p.air.deadline,
                           received_at=p.air.deadline, player=p)
        self.assertTrue(await p.air.tick(p, p.air.deadline))
        self.assertEqual(self.home.position, origin)

    def test_suspended_sheet_or_wall_is_not_an_overlapping_curb(self):
        # Geometric controls independent of any game scene ID or archive.
        g = ground_motion
        body = g.Body('', '', g.STATIC, (), (), True)
        def floor(x, y):
            return [g.Face(body, ((x,y,0), (x,y,1), (1,y,0))),
                    g.Face(body, ((x,y,1), (1,y,1), (1,y,0)))]
        p, q = (0,0,.5), (1,.5,.5)
        layers = floor(0, 0) + floor(.5, .5)
        self.assertEqual(g._step_across(layers, p, q, .7, .1), g.UNSUPPORTED)
        # A skirt on the side, or one hanging above the old sheet, does
        # not establish a step on the edge actually crossed by the rider.
        side = g.Face(body, ((.5,.5,0), (1,.5,0), (1,0,0)))
        hanging = g.Face(body, ((.5,.5,0), (.5,.5,1), (.5,.3,1)))
        for face in (side, hanging):
            self.assertEqual(g._step_across([*layers, face], p, q, .7, .1), g.UNSUPPORTED)
        riser = g.Face(body, ((.5,.5,0), (.5,.5,1), (.5,0,1)))
        self.assertTrue(g._step_across([*layers, riser], p, q, .7, .1).path)
        wall = g.Face(body, ((.3,-1,0), (.3,2,0), (.3,0,1)))
        self.assertEqual(g._step_across([*layers, riser, wall], p, q, .7, .1).status, 'blocked')
        self.assertEqual(g._step_across([*layers, riser], p, q, .2, .1), g.UNSUPPORTED)
