"""TW 63.1.1.79. EW5 protocol positions, offline geometry only. Server-only draft."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hjyy.services import cutscene_motion as movie, ground_motion as ground
from hjyy.services.tables import BUILD

# EW5 checked_position. P7190/7192 logged distance and rise but no target XZ.
P7179 = (195.30210876464844, -227.6339569091797, 578.5944213867188)
P7182 = (195.2871856689453, -227.52645874023438, 578.261474609375)
P7334 = (195.21031188964844, -226.0455780029297, 576.63427734375)
P7338 = (195.12461853027344, -224.81309509277344, 574.63623046875)
P7340 = (194.6165008544922, -223.960205078125, 573.825439453125)


def forward(distance, y):
    yaw = -3.0968101024627686
    x, _, z = P7182
    return x + distance*math.sin(yaw), y, z + distance*math.cos(yaw)


P7190 = forward(2.000051, -225.8836)
P7192 = forward(3.000138, -225.2902)


class Projections(unittest.TestCase):
    def test_digest_size_and_version(self):
        size = 0
        for path, digest in ((ground.FILE, ground.DIGEST), (ground.JUMP, ground.JUMP_DIGEST),
                             (ground.SKILL, ground.SKILL_DIGEST), (movie.FILE, movie.DIGEST)):
            data = path.read_bytes()
            size += len(data)
            self.assertEqual(sha256(data).hexdigest(), digest)
            self.assertEqual(json.loads(data)['build'], BUILD)
        self.assertLess(size, 5_000_000)

    def test_corrupt_indexes_never_publish(self):
        for fn in (ground.index, ground.jump_models, ground.skill_tracks, movie.index):
            fn.cache_clear()
            with patch.object(Path, 'read_bytes', return_value=b'{}'):
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    fn()
            self.assertTrue(fn())

    def test_scene_map_world_and_physical_assets(self):
        data = ground.index()
        self.assertEqual((len(data['scenes']), len(data['maps']), len(data['worlds'])),
                         (1182, 92, 96))
        self.assertEqual(sum(sum(w['layers'].values()) for w in data['worlds'].values()), 133548)
        self.assertEqual(Counter(v[3] for v in data['assets'].values()),
                         {'mesh': 5432, 'heightfield': 3730, 'landscape': 41})
        self.assertEqual(sum(bool(data['maps'][str(k)]['world'])
                             for k in data['scenes'].values()), 1177)
        self.assertEqual(data['controller'], dict(StepOffset=.7, MaxSlope=.75, SupportedDelta=.1))
        self.assertEqual(data['steps']['230018'], .2)
        self.assertEqual(data['scenes']['5'], 89)
        path = data['maps']['89']['world']
        self.assertEqual(path, 'Worlds/world_jiangnan_spring.iworld.bin')
        self.assertEqual(data['worlds'][path]['kinds']['heightfield'], 256)
        with self.assertRaises(TypeError):
            data['controller']['StepOffset'] = 0

    def test_slow_and_fast_models_align(self):
        fast = json.loads((ground.FILE.parent / 'tw_jump_motion.json').read_bytes())['models']
        slow = ground.jump_models()
        self.assertEqual(set(slow), set(fast))
        self.assertEqual(len(slow), 22)
        self.assertEqual(len({m['school'] for m in slow.values()}), 10)
        for model, row in slow.items():
            self.assertEqual((row['school'], row['body']),
                             (fast[model]['school'], fast[model]['body']))
            self.assertEqual(set(row['stages']), {'1', '2', '3'})
            for stage in row['stages'].values():
                for name in ('fly_stand', 'fly_run'):
                    jump = stage[name]
                    self.assertEqual(jump['cue'], 400)
                    self.assertEqual(jump['land']['cue'], 404)
                    self.assertAlmostEqual(jump['fall'],
                                           jump['duration']*jump['time_per']/jump['speed'])
                    self.assertTrue(any(t['End'] == jump['land']['state']
                                        for t in jump['transitions']))
                    self.assertTrue(any(t.get('StartNest') == jump['state']
                                        for t in row['switches']))
                    self.assertEqual(jump['keys'][0][0], 0)
                    self.assertGreater(len(jump['keys']), 1)

    def test_yunmeng_launch_and_land_have_separate_clocks(self):
        model = ground.jump_models()['1002']
        self.assertTrue(model['graph'].endswith('/yunmeng_fly_slow.graph'))
        for kind, count, anim in (('fly_stand', 44, 'yunmeng_junmp03.anim'),
                                  ('fly_run', 47, 'yunmeng_junmprun03.anim')):
            row = model['stages']['3'][kind]
            self.assertEqual(Path(row['anim']).name, anim)
            self.assertEqual(len(row['keys']), count)
            self.assertEqual(row['duration'], 1.867)
            self.assertAlmostEqual(max(p[2] for p in row['keys']), 16.1171, places=4)
            self.assertAlmostEqual(row['speed'], 1.2)
            self.assertEqual(row['scale'], (1, .8, .8))
            self.assertGreater(row['fall'], 1)
            self.assertLess(row['land']['cue_seconds'], .1)

    def test_all_root_keys_and_sparse_hd_translations(self):
        tracks = ground.skill_tracks()
        legacy = json.loads((ground.FILE.parent / 'tw_skill_motion.json').read_bytes())['rows']
        self.assertEqual(set(legacy), set(tracks['rows']))
        self.assertEqual(len(tracks['hd']), 390)
        schools = {ground.jump_models()[key.split('_')[1]]['school'] for key in tracks['hd']}
        self.assertEqual(len(schools), 10)
        for key, row in tracks['rows'].items():
            self.assertEqual(row['sha256'], legacy[key]['sha256'])
            self.assertEqual(row['duration'], legacy[key]['duration'])
            self.assertEqual(row['keys'][-1][1::2], tuple(legacy[key]['end']))
            for seg in row['segments']:
                self.assertEqual(seg['start'], row['keys'][seg['first']][0])
                self.assertEqual(seg['end'], row['keys'][seg['last']][0])

    def test_feint_hold_return_and_mid_cast_cut(self):
        key = '420_1003'
        row = ground.skill_tracks()['rows'][key]
        self.assertTrue(row['anim'].endswith('/wudang_skill13.anim'))
        phases = [(s['phase'], s['start'], s['end']) for s in row['segments']]
        self.assertIn(('outbound', .7, .833), phases)
        self.assertIn(('hold', .833, 2.866), phases)
        self.assertIn(('return', 2.866, 3.033), phases)
        self.assertAlmostEqual(ground.cut_position(key, .7495)[2], (1.475370+4.201050)/2, places=5)
        self.assertAlmostEqual(ground.cut_position(key, 1.)[2], 8.002, places=5)
        self.assertAlmostEqual(ground.cut_position(key, 3.033)[2], 0)

    def test_canghai_net_root_is_relative_and_time_bounded(self):
        key = '607_1008'
        row = ground.skill_tracks()['rows'][key]
        self.assertTrue(row['anim'].endswith('/canghai_skill_D.anim'))
        self.assertEqual(row['duration'], 2.667)
        self.assertAlmostEqual(ground.cut_position(key, 2.667)[2], 7.851615, places=6)
        self.assertLess(ground.cut_position(key, 2.01825)[2], 7.851615)
        self.assertIsNone(ground.cut_position(key, 2.668))

    def test_movies_inventory_and_body_scoping(self):
        doc = movie.index()
        self.assertEqual(len(doc['movies']), 2092)
        events = [e for m in doc['movies'].values() for e in m['branches']]
        self.assertEqual(len(events), 1953)
        self.assertEqual(len({e['graph'] for e in events if not doc['graphs'][e['graph']]}), 23)
        self.assertEqual(sum(len(g['timelines']) for g in doc['graphs'].values() if g), 1950)
        self.assertEqual(sum(t['restore'] for g in doc['graphs'].values() if g
                             for t in g['timelines'].values()), 3)
        self.assertEqual(len({movie.branches(204005, b)[0][0]['graph'] for b in range(4)}), 4)
        self.assertFalse(movie.branches(204005, None))
        resolved = [e for e in events if (g := doc['graphs'][e['graph']])
                    and e['name'] in g['timelines']]
        self.assertEqual(len(resolved), 1892)
        for no, row in doc['movies'].items():
            for event in row['branches']:
                graph = doc['graphs'][event['graph']]
                if not graph or event['name'] not in graph['timelines']:
                    self.assertNotIn(event, [e for e, _ in movie.branches(no, event['body'])])

    def test_escape_movie_distances_from_two_android_logs(self):
        (evt, actor), = movie.branches(204005, 1)
        self.assertTrue(evt['graph'].endswith('/204005selhw_nan.graph'))
        point = actor['position'][::2]
        self.assertEqual(tuple(round(v, 8) for v in point), (154.74899292, 413.10299683))
        self.assertAlmostEqual(math.dist(point, (162.92652893066406, 412.4632263183594)),
                               8.202524, places=6)
        self.assertAlmostEqual(math.dist(point, (151.42185974121094, 396.3576965332031)),
                               17.072636, places=6)
        self.assertIsNone(actor['pose_ctrl'])
        self.assertNotEqual(actor['motion'][0]['position'][1], actor['position'][1])
        with self.assertRaises(TypeError):
            actor['mode'] = 1


class Guardrails(unittest.TestCase):
    def test_cold_miss_queues_only_one_worker_and_closed_engine_stays_unavailable(self):
        engine = ground.GroundMotion()
        with patch.object(ground, '_disabled', return_value=False), patch.object(
                engine._worker, 'submit') as submit:
            for _ in range(3):
                self.assertEqual(engine.query(5, P7179, P7182), ground.UNAVAILABLE)
            submit.assert_called_once()
            engine.close()
            self.assertEqual(engine.query(5, P7179, P7182), ground.UNAVAILABLE)

    def test_disabled_does_not_try_to_open_archive(self):
        engine = ground.GroundMotion()
        self.addCleanup(engine.close)
        with patch.dict(os.environ, HJYY_SKIP_ARCHIVE_TESTS='1'), patch.object(
                Path, 'open', side_effect=AssertionError('unexpected archive I/O')):
            self.assertFalse(engine.prepare(5, P7179, P7182))
            self.assertEqual(engine.query(5, P7179, P7182).status, 'unavailable')

    def test_missing_truncated_or_unmapped_world(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'resources.tar'
            engine = ground.GroundMotion(path)
            self.addCleanup(engine.close)
            self.assertFalse(engine.prepare(5, P7179, P7182))
            path.write_bytes(b'')
            self.assertFalse(engine.prepare(5, P7179, P7182))
            self.assertFalse(engine.prepare(25924, P7179, P7182))
            self.assertEqual(engine.query(5, P7179, P7182), ground.UNAVAILABLE)

    def test_gaps_vertical_faces_and_wrong_layers(self):
        # Abstract triangles only. No synthetic scene IDs or business records.
        body = ground.Body('', '', ground.STATIC, (), (), True)
        def strip(a, b, y):
            return [ground.Face(body, ((a,y,0), (a,y,1), (b,y,0))),
                    ground.Face(body, ((a,y,1), (b,y,1), (b,y,0)))]
        a, b = (0, 0, .5), (1, 0, .5)
        base = strip(0, 1, 0)
        layers = base + strip(0, 1, 3)
        self.assertEqual(ground.trace(layers, a, b, .7, .1).height, 0)
        self.assertEqual(ground.trace(layers, a, (1,3,.5), .7, .1), ground.UNSUPPORTED)
        separated = strip(0, .49, 0) + strip(.51, 1, 0)
        self.assertEqual(ground.trace(separated, a, b, .7, .1), ground.UNSUPPORTED)
        wall = ground.Face(body, ((.5,-1,0), (.5,1,0), (.5,0,1)))
        self.assertEqual(ground.trace([*base, wall], a, b, .7, .1), ground.UNSUPPORTED)
        step = strip(0, .5, 0) + strip(.5, 1, .5)
        self.assertEqual(ground.trace(step, a, (1,.5,.5), .7, .1).height, .5)
        self.assertEqual(ground.trace(step, a, (1,.5,.5), .2, .1), ground.UNSUPPORTED)


def _has_archive():
    try:
        return not ground._disabled() and ground._archive().is_file()
    except (OSError, KeyError, ValueError):
        return False


@unittest.skipUnless(_has_archive(), 'requires local TW archive')
class Jiangnan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = ground.GroundMotion()
        cls.addClassCleanup(cls.engine.close)
        if not cls.engine.prepare(5, P7179, P7340):
            raise AssertionError('failed to prepare TW geometry')

    def test_point_probes_match_checked_or_reconstructed_positions(self):
        for point in (P7179, P7182, P7190, P7192, P7334, P7338, P7340):
            with self.subTest(point=point):
                result = self.engine.query(5, point, point)
                self.assertEqual(result.status, 'supported')
                self.assertAlmostEqual(result.height, point[1], delta=.001)
                body = result.path[-1][2].face.body
                if point == P7192:
                    self.assertEqual(ground.index()['assets'][body.shape][3], 'heightfield')
                else:
                    self.assertEqual(body.name, 'shitou_fengbianshi_112')
                    self.assertEqual(body.shape, '2fbaabac-6bce-496f-9be6-28a9a6b0151c')

    def test_same_size_damage_and_out_of_range_triangle_fail_closed(self):
        entry = ground.index()['assets']['2fbaabac-6bce-496f-9be6-28a9a6b0151c']
        with ground._archive().open('rb') as stream:
            raw = bytearray(ground._resource(stream, entry))
            stream.seek(entry[0])
            data = bytearray(stream.read(entry[1]))
        data[-1] ^= 1
        with self.assertRaisesRegex(ValueError, 'checksum'):
            ground._resource(BytesIO(data), (0, *entry[1:]))
        layout = ground.shape_layout(raw)
        _, offset, fmt = layout[3]
        struct.pack_into(fmt, raw, offset, layout[1], 0, 0)
        with self.assertRaisesRegex(ValueError, 'invalid mesh'):
            ground.mesh(raw, layout)

    def test_continuous_rock_to_terrain_and_back(self):
        for p, q in ((P7179, P7182), (P7182, forward(1, -226.3574)), (P7182, P7190),
                     (P7182, P7192), (P7334, P7338), (P7338, P7340)):
            result = self.engine.query(5, p, q)
            self.assertEqual(result.status, 'supported')
            self.assertAlmostEqual(result.height, q[1], delta=.001)
        self.assertEqual(self.engine.query(5, P7182, (P7182[0], -213.515342, P7182[2])),
                         ground.UNSUPPORTED)

    def test_warm_queries_are_concurrent_and_require_no_io(self):
        with patch.object(Path, 'open', side_effect=AssertionError('unexpected I/O')):
            with ThreadPoolExecutor(max_workers=4) as pool:
                values = list(pool.map(lambda _: self.engine.query(5, P7182, P7192).height,
                                       range(64)))
        self.assertEqual(len(set(values)), 1)
        self.assertAlmostEqual(values[0], P7192[1], delta=.001)
