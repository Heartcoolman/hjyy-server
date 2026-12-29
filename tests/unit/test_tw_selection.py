from pathlib import Path
import tempfile
import unittest

from hjyy.config import Config
from hjyy.protocol.entity_id import validate_client_id
from hjyy.services.character import build_character
from hjyy.services.preview import MODELS, load_models
from hjyy.storage.models import appearance_fields


class TWSelection(unittest.TestCase):
    def setUp(self):
        self.cfg = Config.for_test(Path('.'))

    def test_tw_client_id_is_not_an_entity_id_setting(self):
        for cid in (b'AAECAwQFBgcICQoL', bytes(range(12))):
            validate_client_id(cid)
        for cid in (b'', b'A' * 15, b'?' * 16, b'A' * 15 + b'=', b'0' * 24, 'A' * 16):
            with self.subTest(cid=cid), self.assertRaises(ValueError):
                validate_client_id(cid)

    def test_all_22_combinations_in_source_order(self):
        # Body 0, 1, 2, 3, independent of the order of the paired source columns.
        expected = [(1506, 1500, None, None), (None, 1501, None, 1505),
                    (1502, None, 1510, None), (None, 1503, None, 1509),
                    (1504, 1507, None, None), (1513, None, 1508, None),
                    (None, 1512, 1511, None), (1514, 1515, None, None),
                    (1518, None, None, 1519), (1521, 1520, 1522, 1523)]
        self.assertEqual(sum(map(len, MODELS.values())), 22)
        for school, variants in enumerate(expected, 1):
            for body, model in enumerate(variants):
                data = dict(nickname='少侠', school=school, body_type=body)
                with self.subTest(school=school, body=body):
                    if model is None:
                        with self.assertRaises(ValueError):
                            build_character(data, self.cfg)
                    else:
                        self.assertEqual(MODELS[school][body], model)
                        if school == 10:
                            with self.assertRaisesRegex(ValueError, '关山.*转职'):
                                build_character(data, self.cfg)
                        else:
                            self.assertEqual(build_character(data, self.cfg)[0].body_type, body)

    def test_missing_body_uses_first_available_not_male_for_every_school(self):
        for school, expected in [(1, 1), (3, 0), (6, 2)]:
            char, _ = build_character(dict(nickname='少侠', school=school), self.cfg)
            self.assertEqual(char.body_type, expected)
        for field in [dict(school=11), dict(body_type=True), dict(face_info_version='2'),
                      dict(face_info_version=-1), dict(hair=4, appearance={'hair': 5})]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                build_character({'nickname': '少侠', 'school': 1, **field}, self.cfg)

    def test_old_creation_shapes(self):
        self.assertEqual(appearance_fields({'appearance': {}, 'hair': 3, 'face': 7}),
                         ({'hair': 3, 'face': 7}, 0))
        self.assertEqual(appearance_fields({'appearance': {'face_info_version': 2}})[1], 2)
        self.assertEqual(appearance_fields({'appearance': {}, 'face_info_version': 3})[1], 3)
        self.assertEqual(appearance_fields({'appearance': {'face_info_version': None}}), ({}, 0))

    def test_bad_pairing_is_not_silently_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'sample.json'
            p.write_text('{"build":"63.1.1.79","schools":['
                         '{"school":1,"bodytype":[1,0],"model_id_login":[1500]}]}')
            with self.assertRaises(ValueError):
                load_models(p)
