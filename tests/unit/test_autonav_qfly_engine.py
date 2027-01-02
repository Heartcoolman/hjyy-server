"""TW 63.1.1.79, server-only draft. No client clock or archive assets in gameplay."""
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from hjyy.services import navigation_data
from hjyy.services.tables import BUILD, TableError
from hjyy.services.tw_data import TwData
from tests.unit import requires_archive


class Projection(unittest.TestCase):
    @requires_archive
    def test_full_archive_rebuild(self):
        from scripts import prepare_tw_navigation
        self.assertEqual(prepare_tw_navigation.generate(), navigation_data.FILE.read_bytes())

    def test_checksums_version_and_immutable_projection(self):
        load = navigation_data.load
        raw = navigation_data.FILE.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), navigation_data.DIGEST)
        doc = json.loads(raw)
        self.assertEqual(doc['build'], BUILD)
        checksum = doc.pop('sha256')
        self.assertEqual(sha256(json.dumps(doc, sort_keys=True, separators=(',', ':')).encode()
                                ).hexdigest(), checksum)
        for fault in (None, 'build', 'sha256'):
            load.cache_clear()
            changed = raw + b' ' if not fault else json.dumps(doc | {'sha256': checksum, fault: ''}).encode()
            digest = navigation_data.DIGEST if not fault else sha256(changed).hexdigest()
            with (patch.object(Path, 'read_bytes', return_value=changed),
                  patch.object(navigation_data, 'DIGEST', digest), self.assertRaises(TableError)):
                load()
        with self.assertRaises(TypeError):
            load()['edges']['7'][0]['choice'] = 0

    def test_directed_intersection_and_gaps(self):
        doc = navigation_data.load()
        counts = doc['counts']
        self.assertEqual(counts['v1'] + counts['v2'], 1157)
        self.assertEqual((counts['navipoint'], counts['scenes'], counts['nonzero']), (1181, 351, 8489))
        self.assertEqual((counts['unmatched'], counts['zero'], counts['gaps']), (508, 50, 558))
        self.assertEqual(len(doc['edges']), 336)
        self.assertEqual(sum(map(len, doc['edges'].values())), 7981)
        self.assertEqual(counts['nonzero'] - counts['unmatched'], counts['authorized'])
        self.assertTrue(all(e['start'] != e['dest'] and e['nav'] and e['choice'] in range(5)
                            for rows in doc['edges'].values() for e in rows))
        self.assertFalse(any(set(e['nodes']) == {104, 105} for e in doc['edges']['15233']))
        nodes = {e['nodes'] for e in doc['edges']['2731']}
        self.assertIn((583, 585), nodes)
        self.assertIn((585, 584), nodes)
        self.assertNotIn((585, 583), nodes)

    def test_model_bindings_and_all_motion_tracks(self):
        tw = TwData.load()
        models = navigation_data.load()['models']
        self.assertEqual((len({r['school'] for r in models.values()}), len(models)), (10, 22))
        self.assertEqual(sum(len(r['choices']) for r in models.values()), 110)
        for model, data in models.items():
            school = tw.get('school_show', data['school'])
            self.assertEqual(school['model_id_2'][school['bodytype'].index(data['body'])], int(model))
            self.assertEqual(tw.get('model', int(model))['navigation_fly_graph'], data['graph'])
            self.assertEqual(set(data['choices']), set('01234'))
            for flag, clip in data['choices'].items():
                with self.subTest(model=model, choice=flag):
                    self.assertGreater(clip['forward'], 0)
                    self.assertAlmostEqual(clip['end_sec'],
                                           clip['duration'] * clip['time_per'] / clip['play_speed'])
                    self.assertTrue(0 < clip['reach_dest_sec'] <= clip['end_sec'])
                    self.assertEqual(clip['frames'][0], (0, 0, 0, 0))
                    self.assertEqual(clip['frames'][-1][1], 1.)
                    self.assertTrue(clip['path'].endswith('.anim'))
                    self.assertEqual(len(clip['sha256']), 64)
        clip = models['1003']['choices']['3']
        self.assertTrue(clip['path'].endswith('/jump_all.anim'))
        self.assertAlmostEqual(clip['play_speed'], .8)
        self.assertAlmostEqual(clip['reach_dest_sec'], 3.375, places=5)
        self.assertAlmostEqual(clip['end_sec'], 5.530, places=3)
