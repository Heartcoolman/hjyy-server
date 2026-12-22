import json
from pathlib import Path
import tempfile
import unittest

from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.services.tables import DEFAULT_TABLES, TableError, Tables
from scripts.build_rpc_catalog import EXPORT, _indices, catalog
from scripts.import_table import build, publish


class Catalog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'config.json'

    def write(self, modify):
        document = json.loads(DEFAULT_TABLES.read_text())
        modify(document['tables'])
        self.path.write_text(json.dumps(document))
        return Tables.load(self.path)

    def test_data_driven_extension_and_immutability(self):
        catalog = self.write(lambda tables: tables.update(
            shops=[{'id': 200, 'stock': [{'id': 12, 'amount': 7}]}]))
        shop = catalog.get('shops', 200)
        self.assertEqual(shop['stock'][0]['amount'], 7)
        with self.assertRaises(TypeError):
            shop['stock'][0]['amount'] = 1
        with self.assertRaises(TypeError):
            catalog.rows['shops'] = {}
        for name, key in [('scenes', True), ('items', 3), ('unknown', 1)]:
            with self.assertRaises(TableError):
                catalog.get(name, key)
        self.assertEqual(catalog.schools[3][0], 1502)

    def test_validate_references_types_distance_and_unique_placement(self):
        for change in (
            lambda t: t['npcs'].clear(),
            lambda t: t['scenes'][0].update(leave=7),
            lambda t: t['placements'][0].update(source='client', active=True),
            lambda t: t['scenes'][0].update(spawn=[0, 1]),
            lambda t: t['scenes'][0].update(spawn=[1, 2, float('nan')]),
            lambda t: t['placements'].append({**t['placements'][0], 'id': 99}),
            lambda t: t['items'][0].update(max_stack=True),
            lambda t: t['items'].append({'id': 1, 'max_stack': 2}),
            lambda t: t['placements'][0].update(scene=321),
        ):
            with self.subTest(line=change.__code__.co_firstlineno), self.assertRaises(TableError):
                self.write(change)

    def test_refuse_duplicate_json_keys_and_wrong_version(self):
        for raw in ['{"build":"63.1.1.79","build":"63.1.1.79"}', '{"build":"other"}']:
            self.path.write_text(raw)
            with self.assertRaises(TableError):
                Tables.load(self.path)

    def test_local_markers_are_optional_unique_and_map_bound(self):
        catalog = Tables.load()
        self.assertEqual(catalog.marker(74, 'home')[0], catalog.get('scenes', 74)['spawn'])
        self.assertEqual(catalog.marker(74, 'side')[0], catalog.get('markers', 2)['position'])
        old = self.write(lambda t: t.pop('markers'))
        self.assertEqual(old.marker(74, 'home'), catalog.marker(74, 'home'))
        with self.assertRaises(TableError):
            old.marker(74, 'side')
        for change in (
                lambda t: t['markers'][0].update(scene=777),
                lambda t: t['markers'][0].update(name='home'),
                lambda t: t['markers'][0].update(name='side'),
                lambda t: t['markers'][0].update(position=[0, 1]),
                lambda t: t['markers'][0].update(test_only=False),
                lambda t: t['markers'][0].update(yaw=True)):
            with self.subTest(line=change.__code__.co_firstlineno), self.assertRaises(TableError):
                self.write(change)

    def test_compat_names_match_real_export_and_reject_malformed_entries(self):
        names = load_rpc_names(EXPORT / 'rpc_names_compat.json')
        full = catalog()
        self.assertEqual(full['names'], sorted(names.values()))
        first = full['names'][0]
        for invalid in ([first, first], [first + '/'], [first, None]):
            self.path.write_text(json.dumps(dict(build=full['build'], names=invalid)))
            with self.assertRaises(ValueError):
                load_rpc_names(self.path)

    def test_observation_filter_preserves_only_entity_indices_for_the_requested_session(self):
        exported = load_rpc_names(EXPORT / 'rpc_names_compat.json')
        methods = {name: i for i, name in exported.items()}
        check, login = methods['check_version'], methods['sdk_login']
        rows = [('entity', check, 'a'), ('entity', login, 'b'), ('gate', login, 'a')]
        self.path.write_text(''.join(json.dumps(dict(channel=kind, rpc_index=index,
                                    session_id=session)) + '\n' for kind, index, session in rows))
        self.assertEqual(list(_indices(self.path)), [check, login])
        self.assertEqual(list(_indices(self.path, 'a')), [check])
        self.assertEqual(list(_indices(self.path, 'b')), [login])

    def test_json_and_literal_table_ingestion_without_overwriting(self):
        self.path.write_text('{"77":{"name":"test","max_stack":9}}')
        candidate = self.path.with_name('candidate.json')
        raw = build(DEFAULT_TABLES, 'items', self.path)
        publish(candidate, raw)
        self.assertEqual(Tables.load(candidate).get('items', 77)['max_stack'], 9)
        sample = self.path.with_suffix('.py')
        sample.write_text('table = {2: {"location": (12, 0, 20)}}')
        result = build(candidate, 'travel', sample)
        with self.assertRaises(FileExistsError):
            publish(candidate, result)
        self.assertEqual(candidate.read_text(), raw)
        catalog = Tables.from_document(json.loads(result))
        self.assertEqual(catalog.get('travel', 2)['location'], (12, 0, 20))
        self.assertEqual(catalog.placements(74)[0]['npc'], 15147)

    def test_table_ingestion_rejects_code_duplicate_keys_and_dangling_rows(self):
        source = self.path.with_suffix('.py')
        for text in ('table={1:{},1:{}}', 'table={1:{"v":1,"v":2}}',
                     'table={1:{"id":2}}', 'table={1:{"id":True}}',
                     'table={1:{"group":{1:1}}}', 'table={1:{},"1":{}}',
                     'import os\ntable={}', 'table=dict()', 'table={**{}}'):
            with self.subTest(text=text), self.assertRaises((TypeError, ValueError)):
                source.write_text(text)
                build(DEFAULT_TABLES, 'extra', source)
        self.path.write_text('[{"id": 17, "kind":"Npc"}]')
        with self.assertRaises(TableError):
            build(DEFAULT_TABLES, 'npcs', self.path)
