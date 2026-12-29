"""TW 63.1.1.79 server-only draft. Projection checks and negative movement controls."""
from hashlib import sha256
import json
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import airwalls, dungeon_cues, lunjian_battle, movement
from hjyy.services.combat import Cast
from hjyy.services.tables import BUILD, TableError
from hjyy.services.tw_data import TwData
from tests.unit import requires_archive, test_jinling_air as jinling
from tests.unit.test_school_skills_p1a import _character


class Projection(unittest.TestCase):
    def test_checksums_fail_closed_and_scene_rows_are_lazy(self):
        for load in (airwalls._index, movement._roots):
            load.cache_clear()
            with patch.object(Path, 'read_bytes', return_value=b'{}'):
                with self.assertRaisesRegex(TableError, 'file_checksum'):
                    load()
        airwalls.scene.cache_clear()
        index = airwalls._index()
        self.assertEqual(len(index), 474)
        self.assertEqual(airwalls.scene.cache_info().currsize, 0)
        self.assertIs(airwalls.scene(17), airwalls.scene(17))
        self.assertEqual(airwalls.scene.cache_info().currsize, 1)

    @requires_archive
    def test_reproduce_both_raw_projections(self):
        from scripts import prepare_tw_airwalls, prepare_tw_skill_motion
        for exporter, path, digest in ((prepare_tw_airwalls, airwalls.FILE, airwalls.DIGEST),
                                       (prepare_tw_skill_motion, movement.MOTION_FILE, movement.MOTION_DIGEST)):
            raw = exporter.generate()
            self.assertEqual(sha256(raw).hexdigest(), digest)
            self.assertEqual(path.read_bytes(), raw)

    def test_full_frozen_scene_index_and_distinct_preload_counts(self):
        doc = json.loads(airwalls.FILE.read_bytes())
        self.assertEqual(doc['build'], BUILD)
        self.assertEqual(len(doc['scenes']), 474)
        rows = []
        for no, source in doc['scenes'].items():
            scene = airwalls.scene(int(no))
            self.assertEqual(set(scene), set(map(int, source)))
            self.assertTrue(all(i == w['serial_id'] for i, w in scene.items()))
            rows.extend(scene.values())
        self.assertEqual(len(rows), 7035)
        self.assertEqual(sum(w.get('is_loaded') == 1 for w in rows), 3873)
        self.assertEqual(sum(w.get('is_loaded', 1) and 'width' in w for w in rows), 3565)
        self.assertEqual(sum(w.get('is_loaded') == 1 and 'width' not in w for w in rows), 328)
        self.assertIs(airwalls.scene(1066), airwalls.scene(1066))
        with self.assertRaises(TypeError):
            airwalls.scene(1066)[30]['pitch'] = 0
        self.assertFalse(airwalls.initial(74))
        self.assertNotIn(airwalls.scene(30012)[17], airwalls.initial(30012))
        self.assertFalse(airwalls.initial(7))  # Monster skill masks
        self.assertFalse(airwalls.initial(12103))  # Neither boat lane is selected.
        self.assertNotIn(airwalls.scene(3018)[25], airwalls.initial(3018))
        tw = TwData.load()
        for table in tw.rows:
            if table.endswith('.dynamic_airwall'):
                self.assertEqual(tw.rows[table], airwalls.scene(int(table.split('.')[1][1:])), table)

    def test_pitch_box_edges_caps_and_missing_width(self):
        wall = airwalls.scene(1066)[30]
        x, y, z = wall['barrier_position']
        # Airwall.update_postion_by_rotate:135. The physical normal is
        # tilted, so the +Y quarter-height does not lie on the yaw plane.
        h = wall['height']/4
        plane = z - h*math.tan(wall['pitch'])
        def point(shift, offset=0.):
            return x+offset, y+3*h, plane+shift
        for side in (1, -1):
            self.assertTrue(movement.crosses_wall(wall, point(side*.1), point(-side*.1)))
            self.assertFalse(movement.crosses_wall(wall, point(side, 7), point(-side, 7)))
        self.assertFalse(movement.crosses_wall(wall, (x,y+3*h,z-.1), (x,y+3*h,z+.1)))
        slab = airwalls.scene(1066)[38]
        x, y, z = slab['barrier_position']
        self.assertTrue(movement.crosses_wall(slab, (x,y-1,z), (x,y+2,z)))
        self.assertFalse(movement.crosses_wall(slab, (x,y+2,z), (x,y+1.1,z)))
        thick = airwalls.scene(1066)[24]
        x, y, z = thick['barrier_position']
        self.assertTrue(movement.crosses_wall(thick, (x,y+1,z+3), (x,y+1,z+2)))
        self.assertFalse(movement.crosses_wall(thick, (x,y+1,z+2), (x,y+1,z+3)))
        thin = airwalls.scene(23002)[1]
        x, y, z = thin['barrier_position']
        self.assertTrue(movement.crosses_wall(thin, (x,y+1,z-1), (x,y+1,z+1)))
        self.assertFalse(movement.crosses_wall(thin, (x+.03,y+1,z-1), (x+.03,y+1,z+1)))

    def test_raw_animation_and_hd_trans_have_different_roles(self):
        raw = json.loads(movement.MOTION_FILE.read_bytes())
        self.assertEqual((raw['schools'], raw['models'], raw['scanned']), (10, 22, 62344))
        self.assertEqual(raw['empty_trans'], sum(raw['counts'].values()))
        self.assertEqual(len(movement._roots()), raw['counts']['bound'])
        for model in (1003, 1009):
            clip = dungeon_cues.timeline(420, model)
            root = movement._root(420, model, clip)
            self.assertFalse(clip['trans'])
            self.assertAlmostEqual(root['return_at'], 2.866)
            self.assertLess(root['return_at'], root['returned'])
            self.assertIsNone(movement._root(407, model, dungeon_cues.timeline(407, model)))
        for model in (1008, 1013):
            root = movement._root(607, model, dungeon_cues.timeline(607, model))
            self.assertTrue(root['cue_match'])
            self.assertAlmostEqual(root['end'][1], 7.852, delta=.001)
            self.assertIsNone(root['return_at'])


class Motion(unittest.IsolatedAsyncioTestCase):
    setUp = jinling.JinlingAir.setUp
    jump = jinling.JinlingAir.jump
    move = jinling.JinlingAir.move

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_arena_removes_only_matched_serials_in_the_started_copy(self):
        self.home.spaceno = 1066
        p = self.p
        self.world.app.codec = IdCodec('base64')
        p.space_id = new_id()
        battle = SimpleNamespace(arena=1066, space_id=self.world.app.codec.wire(p.space_id), started=0.)
        def active():
            return {w['serial_id'] for w in movement._active_walls(p)}
        with patch.object(lunjian_battle, 'battle_for', return_value=battle):
            before = active()
            battle.started = 1.
            self.assertEqual(before - active(), set(lunjian_battle._barriers(self.tw, battle.arena)))
            self.assertIn(30, active())
            battle.space_id = None
            self.assertEqual(active(), before)

    def test_live_dungeon_switches_do_not_reopen_or_share_defaults(self):
        self.home.spaceno = scene = 2040
        self.p.space_id = self.p.actor.entity.wire_id
        rows = self.tw.rows['spaces.s2040.dynamic_airwall']
        loaded = next(k for k,r in rows.items() if r.get('is_loaded'))
        dormant = next(k for k,r in rows.items() if not r.get('is_loaded'))
        flow = SimpleNamespace(scene=scene, active_walls={loaded}, boss_walls={dormant},
                               dynamic_airwalls=rows)
        self.world.dungeons = SimpleNamespace(instance_for_player=lambda _: SimpleNamespace(flow=flow))
        self.assertEqual({w['serial_id'] for w in movement._active_walls(self.p)}, {loaded, dormant})
        flow.active_walls.clear()
        flow.boss_walls.clear()
        self.assertEqual(list(movement._active_walls(self.p)), [])
        self.assertIn(rows[loaded], airwalls.initial(scene))

    async def test_early_restart_requires_payment_and_cannot_chain_or_move_rollback(self):
        p, home = self.p, self.home.position
        x, y, z = home
        await self.jump(1., 305)
        p.air.contact(p, False, 1.2)
        self.move(1.38, (x, y+2.73765, z))
        await self.jump(1.417, 2081)
        self.assertFalse(p.air.can_relaunch(p, 2.))
        balance = p.state['jump']['JP']
        await self.jump(1.522, 305)
        self.assertLess(p.state['jump']['JP'], balance)
        self.move(1.64, (x, y+3.7, z))
        await self.jump(1.8, 2081)
        self.assertFalse(p.air.can_relaunch(p, 1.9))
        self.assertTrue(await p.air.tick(p, p.air.deadline))
        self.assertEqual(p.actor.body.position, home)
        self.assertIsNone(p.travel.landing)

    async def test_falling_does_not_pay_for_horizontal_speed_or_unlimited_drop(self):
        x, y, z = origin = self.home.position
        await self.jump(1., 305)
        self.p.air.contact(self.p, False, 1.01)
        self.move(1.2, (x, y+2, z))
        self.move(1.4, (x+1, y+1, z))
        await self.jump(1.45, 1073)
        for pos in ((x+6, y-2, z), (x+1, y-10, z)):
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(1.5, pos)
        self.move(1.55, (x+2, y-2, z))
        self.assertTrue(await self.p.air.tick(self.p, self.p.air.deadline))
        self.assertEqual(self.p.actor.body.position, origin)

    def test_slope_does_not_grant_reverse_or_extra_signed_translation(self):
        self.home.spaceno = 2040
        self.home.position = (140.967316, -223.528397, 500.172058)
        self.home.yaw = yaw = 3.035616
        p = self.p
        target = _character(self.tw, guid=2, scene=2040, pos=(141.3288,-223.4845,496.773)).actor
        p.combat.cast = Cast(self.tw.get('skill', '407_1'), None, 407, 1, p.view.epoch,
                             target.entity.wire_id, 4., yaw=yaw)
        p.travel.begin_skill(self.tw, p, 1., target=target)
        self.move(1.21, (141.03,-223.528397,499.58))
        self.move(1.577, (141.008316,-223.528397,499.786774))
        self.move(1.604, (140.673355,-222.52861,502.935669))
        x, y, z = p.actor.body.position
        def endpoint(step, rise):
            return x-math.sin(yaw)*step, y+rise, z-math.cos(yaw)*step
        for step, rise in ((-4.355152, 1.5481), (4.355152, 4.), (5., 1.5481)):
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(1.683, endpoint(step, rise))
        self.move(1.683, endpoint(4.355152, 1.5481))

    def test_movie_tail_must_match_and_cannot_renew(self):
        p = self.p
        x, y, z = self.home.position
        info = pb.PositionInfo(pos=pb.Position(x=x, y=y, z=z), dir=pb.Direction(yaw=0.),
                               stamp=1, sextra=b'')
        for field in ('x', 'speed', 'late'):
            travel = p.travel
            travel.movie_stop = p.view.epoch, 1.
            self.assertTrue(travel.discard_movie_tail(p, info, 1.032))
            second = pb.PositionInfo.FromString(info.SerializeToString())
            if field == 'x':
                second.pos.x += 1
            if field == 'speed':
                second.speed = 0
            when = 1.2 if field == 'late' else 1.098527
            self.assertFalse(travel.discard_movie_tail(p, second, when))
            self.assertFalse(travel.discard_movie_tail(p, info, 1.1))

    def queue_camp(self, *, contact=True):
        p = self.p
        self.home.spaceno = 74
        self.home.school, self.home.body_type = 6, self.tw.get('school_show', 6)['bodytype'][0]
        self.home.position = (361.009247, 67.678642, 397.909088)
        self.home.yaw = yaw = -1.5570638
        self.move(1., self.home.position)

        def begin(no, tid, now):
            row = self.tw.get('skill', f'{no}_1')
            cast = Cast(row, None, no, tid, p.view.epoch, b'', now+row['cd'], yaw=yaw)
            p.combat.cast = cast
            p.travel.begin_skill(self.tw, p, now)
            return cast

        begin(607, 1, 2.)
        if contact:
            p.air.contact(p, False, 2.237)
            p.air.contact(p, True, 2.277)
        last = begin(601, 2, 4.)
        p.combat.last_ended = last.epoch, last.main, last.row['id'], last.tid
        p.combat.cast = None
        with patch.object(movement.time, 'monotonic', return_value=5.):
            p.travel.end_skill(last)
        x, y, z = self.home.position
        return x+math.sin(yaw)*6.729608, y+1.3333, z+math.cos(yaw)*6.729608

    def test_unsampled_camp_stride_cannot_change_direction_or_fund_a_second_step(self):
        end = self.queue_camp()
        x, y, z = start = self.home.position
        for wrong in ((2*x-end[0], end[1], end[2]), (end[0], y+5, end[2]),
                      (end[0], end[1], z+2), (end[0]-2, end[1], end[2])):
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(5.007, wrong)
        self.move(5.007, end)
        self.assertIsNone(self.p.travel.queued)
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            self.move(5.008, start)

    def test_unsampled_stride_requires_continuity_contact_and_a_fresh_skill_end(self):
        for missing in ('epoch', 'receipt', 'contact', 'late', 'pose', 'relocate'):
            with self.subTest(missing=missing):
                self.setUp()
                end = self.queue_camp(contact=missing != 'contact')
                if missing == 'epoch':
                    self.p.view.epoch += 1
                elif missing == 'receipt':
                    self.p.combat.last_ended = None
                elif missing == 'pose':
                    self.move(5., self.home.position)
                elif missing == 'relocate':
                    self.p.travel.relocate(5.)
                with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                    self.move(6. if missing == 'late' else 5.007, end)

    def test_seven_late_returns_require_the_same_accepted_leg_and_animation_time(self):
        # EW4 first rejection P, last two distinct outbound positions, times
        # since cast and logged XZ distance. The return direction is inferred.
        pairs = (
            (9405, (298.216339,-216.04071,579.891785), (302.496887,-216.026855,572.124023), .7176, 2.8427, 8.869115),
            (9775, (293.128754,-216.009781,576.672058), (283.5578,-216.04071,581.311096), .7155, 2.8477, 10.635968),
            (13150, (156.179398,-220.264526,409.869781), (156.010773,-220.264618,401.580353), .7207, 2.8566, 8.291144),
            (13718, (156.049057,-220.264526,412.283539), (156.009583,-220.264771,401.667511), .8208, 2.8452, 10.616101),
            (14302, (146.17392,-220.264526,404.260376), (155.950348,-220.264526,401.818512), .7167, 2.8514, 10.076768),
            (14643, (155.750305,-220.264526,410.455261), (155.937897,-220.264526,401.877197), .7211, 2.8569, 8.580115),
            (15470, (154.333221,-220.264526,409.438812), (155.835022,-220.264526,402.362), .7229, 2.8556, 7.23441),
        )
        for line, start, dest, out, back, distance in pairs:
            with self.subTest(line=line):
                self.setUp()
                self.home.spaceno, self.home.position = 2040, start
                self.assertAlmostEqual(math.dist(start[::2], dest[::2]), distance, delta=.000002)
                p = self.p
                target = _character(self.tw, guid=2, scene=2040, pos=dest).actor
                p.combat.cast = Cast(self.tw.get('skill', '420_1'), None, 420, 1,
                                     p.view.epoch, target.entity.wire_id, 6.)
                p.travel.begin_skill(self.tw, p, 1., target=target)
                self.move(1.+out, dest)
                with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                    self.move(1.+out+.001, start)
                with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                    self.move(1.+back, (start[0]+1, start[1], start[2]))
                self.move(1.+back, start)
                self.assertIsNone(p.travel.skill)
                with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                    self.move(1.+back+.001, dest)
