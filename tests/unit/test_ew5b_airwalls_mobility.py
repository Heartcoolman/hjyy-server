"""TW 63.1.1.79 server-only draft. Projection checks and negative movement controls."""
from hashlib import sha256
import json
import math
from pathlib import Path
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import new_id
from hjyy.services import airwalls, lunjian_battle, qinggong
from hjyy.services.combat import Cast
from hjyy.services.tables import BUILD, TableError
from hjyy.services.tw_data import TwData
from tests.unit import requires_archive, test_jinling_air as jinling
from tests.unit.test_school_skills_p1a import _character


class Projection(unittest.TestCase):
    def test_checksums_fail_closed_and_scene_rows_are_lazy(self):
        for load in (airwalls._index,):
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
        from scripts import prepare_tw_airwalls
        raw = prepare_tw_airwalls.generate()
        self.assertEqual(sha256(raw).hexdigest(), airwalls.DIGEST)
        self.assertEqual(airwalls.FILE.read_bytes(), raw)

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
            self.assertTrue(airwalls.crosses_wall(wall, point(side*.1), point(-side*.1)))
            self.assertFalse(airwalls.crosses_wall(wall, point(side, 7), point(-side, 7)))
        self.assertFalse(airwalls.crosses_wall(wall, (x,y+3*h,z-.1), (x,y+3*h,z+.1)))
        slab = airwalls.scene(1066)[38]
        x, y, z = slab['barrier_position']
        self.assertTrue(airwalls.crosses_wall(slab, (x,y-1,z), (x,y+2,z)))
        self.assertFalse(airwalls.crosses_wall(slab, (x,y+2,z), (x,y+1.1,z)))
        thick = airwalls.scene(1066)[24]
        x, y, z = thick['barrier_position']
        self.assertTrue(airwalls.crosses_wall(thick, (x,y+1,z+3), (x,y+1,z+2)))
        self.assertFalse(airwalls.crosses_wall(thick, (x,y+1,z+2), (x,y+1,z+3)))
        thin = airwalls.scene(23002)[1]
        x, y, z = thin['barrier_position']
        self.assertTrue(airwalls.crosses_wall(thin, (x,y+1,z-1), (x,y+1,z+1)))
        self.assertFalse(airwalls.crosses_wall(thin, (x+.03,y+1,z-1), (x+.03,y+1,z+1)))

class Motion(unittest.IsolatedAsyncioTestCase):
    setUp = jinling.JinlingAir.setUp
    jump = jinling.JinlingAir.jump
    move = jinling.JinlingAir.move

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_arena_removes_only_matched_serials_in_the_started_copy(self):
        self.home.spaceno = scene = 1066
        p = self.p
        p.space_id = new_id()
        book = airwalls.ledger(self.world)
        scope = scene, p.space_id
        book.set_active(scope, airwalls.initial(scene))

        def active():
            return {w['serial_id'] for w in book.resolve(self.home.spaceno,
                                                          (self.home.spaceno, self.p.space_id))}

        before = active()
        gates = lunjian_battle._barriers(self.tw, scene)
        book.remove(scope, gates)
        self.assertEqual(before - active(), set(gates))
        self.assertIn(30, active())
        p.space_id = new_id()
        self.assertEqual(active(), before)

    def test_live_dungeon_switches_do_not_reopen_or_share_defaults(self):
        self.home.spaceno = scene = 2040
        self.p.space_id = self.p.actor.entity.wire_id
        rows = self.tw.rows['spaces.s2040.dynamic_airwall']
        loaded = next(k for k, r in rows.items() if r.get('is_loaded'))
        dormant = next(k for k, r in rows.items() if not r.get('is_loaded'))
        scope = scene, self.p.space_id
        book = airwalls.ledger(self.world)
        book.set_active(scope, (rows[loaded], rows[dormant]))
        self.assertEqual({w['serial_id'] for w in book.resolve(scene, scope)}, {loaded, dormant})
        book.set_active(scope, ())
        self.assertFalse(book.resolve(scene, scope))
        self.assertIn(rows[loaded], airwalls.initial(scene))

    async def test_jump_pays_jp_and_recovers_over_time(self):
        p = self.p
        jump = p.state['jump']
        cap = p.state['attr']['QINGGONG_VALUE']
        jump.update(JP=0., JP_resume_ts=1., JP_resume_speed=20.)
        self.assertEqual(qinggong.current_jp(jump, cap, 3.), 40.)
        await self.jump(1., 305)
        self.assertFalse(p.air.active)
        jump.update(JP=cap, JP_resume_ts=1., JP_resume_speed=0.)
        await self.jump(1.1, 305)
        self.assertTrue(p.air.active)
        expected = cap - qinggong.cost(self.tw, self.home.school, p.state['attr'], 305)
        self.assertAlmostEqual(p.state['jump']['JP'], expected)

