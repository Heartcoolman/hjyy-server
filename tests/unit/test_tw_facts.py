"""The builder accepts reviewed text only. Unit fixtures never open resource archives."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from scripts import build_tw_facts as tw


class NumericIndex(unittest.TestCase):
    def test_ambiguous_and_missing_anchors_require_review(self):
        for lines in (['none'], ['sample', 'sample']):
            with self.assertRaises(ValueError):
                tw._line(lines, 'sample')
        with self.assertRaises(ValueError):
            tw._fields('level=3', 'level speed')
        self.assertEqual(tw._numbers('0,3,-140.5'), [0, 3, -140.5])
        for raw in ('1a', '3.0.9', '1,', '5e7', 'false'):
            with self.assertRaises(ValueError):
                tw._numbers(raw)

    def test_manifest_preserves_multiple_revisions_and_ignores_unrelated_sections(self):
        key = 'aa/' + 'a' * 32
        module = 'hexm/client/data/example.py'
        lines = [f'| {module} | {key} |', 'not a mapping']
        links = tw._manifest_links(lines)
        self.assertEqual(links, {module: (1, key)})
        manifest = dict(file_list_force={'63.1.1.9': {key: [], 'unrelated': []}},
                        file_list_optional={tw.BUILD: {key: []}},
                        file_list_batch={tw.BUILD: {'bb/' + 'b' * 32: []}})
        summary, by_module = tw.manifest_index(manifest, links)
        self.assertEqual(summary, dict(status='listed', resource_key_count=1, version_count=2))
        self.assertEqual([e['version'] for e in by_module[module]['entries']],
                         ['63.1.1.9', tw.BUILD])
        self.assertEqual(tw.manifest_index(None, links), ({'status': 'unavailable'}, {}))
        with self.assertRaises(ValueError):
            tw._manifest_links(lines * 2)
        with self.assertRaises(ValueError):
            tw.manifest_index({'file_list_force': {}}, links)

    def test_unknown_ids_do_not_match_prices_counts_or_coordinates(self):
        row = dict(domain='shop', key=1, fields=dict(price=789, ids=[2, 3], position=[4, 5, 6]),
                   refs={'ids': 'item'})
        doc = {'facts': [row]}
        self.assertEqual(tw.lookup(doc, 1, 'shop')[0]['matched_as'], ['key'])
        self.assertEqual(tw.lookup(doc, 3, 'item')[0]['matched_as'], ['ids'])
        self.assertFalse(tw.lookup(doc, 3, 'shop'))
        for number in (789, 4, 5, 6, 999):
            self.assertFalse(tw.lookup(doc, number))
        for bad in (True, 1.1, -1, '1'):
            with self.assertRaises(ValueError):
                tw.lookup(doc, bad)

    def test_candidate_write_is_deterministic_and_never_replaces_distinct_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, report = {'facts': []}, {'issues': []}
            tw.publish(root, catalog, report)
            tw.publish(root, catalog, report)
            with self.assertRaises(ValueError):
                tw.publish(root, {'facts': [1]}, report)
            self.assertEqual(tw._json(root / 'candidates.json'), catalog)
            self.assertEqual(tw._json(root / 'report.json'), report)
            with self.assertRaises(ValueError):
                json.loads('{"field": 1, "field": 2}', object_pairs_hook=tw._unique)

    def test_reject_ambiguous_keys_and_boolean_numbers(self):
        self.assertFalse(tw._equal([1, 0], [1, False]))
        with self.assertRaises(ValueError):
            tw._index([{'id': 1}, {'id': 1}])
        with self.assertRaises(ValueError):
            tw._index([{'id': True}])

    def test_wardrobe_prefers_isolated_fixture_with_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / 'data'
            data.mkdir()
            legacy = data / 'wardrobe.json'
            legacy.write_text('{}', encoding='utf8')
            self.assertEqual(tw.wardrobe_path(data), legacy)
            fixture = root / 'tests/fixtures/wardrobe.json'
            fixture.parent.mkdir(parents=True)
            fixture.write_text('{}', encoding='utf8')
            self.assertEqual(tw.wardrobe_path(data), fixture)


@unittest.skipUnless(all((tw.RESEARCH / f).is_file() for f in
                     (tw.HANDOFF, tw.ENGINE, tw.PROTOCOL, tw.M1, tw.M2)),
                     '复核实际来源需要相邻目录中的五份文字规格')
class ReviewedSamples(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # This part deliberately uses no installed patch or external application.
        cls.index, cls.report = tw.build(manifest=None)

    def row(self, table, key):
        result, = (r for r in self.index['facts'] if (r['table'], r['key']) == (table, key))
        return result

    def test_numeric_rows_and_declared_origins_are_reproducible(self):
        self.assertEqual(tw.build(manifest=None), (self.index, self.report))
        self.assertEqual(len(self.index['origins']), 5)
        self.assertEqual(self.index['manifest']['status'], 'unavailable')
        self.assertTrue(self.report['issues'])
        for row in self.index['facts']:
            self.assertTrue(row['use'])
            self.assertGreater(row['source']['line'], 0)
            self.assertIn(row['source']['file'], (tw.M1, tw.M2))
            for value in row['fields'].values():
                for n in value if type(value) is list else [value]:
                    self.assertIn(type(n), (int, float))

    def test_legacy_equipment_cross_version_and_unconfirmed_costumes_remain_separate(self):
        self.assertEqual(self.row('equips_old', 101101)['sample']['kind'], 'tw_legacy')
        self.assertEqual(self.row('creation_fields', None)['sample'],
                         {'kind': 'cross_version', 'build': tw.REFERENCE})
        self.assertEqual(self.row('equip_views', None)['fields']['index'], -1)
        self.assertFalse(tw.lookup(self.index, 92001))
        local, = tw.local_lookup(self.report, 92001, 'clothing')
        self.assertEqual(local['status'], 'test_only')
        self.assertEqual(self.row('task_stuffs', 700203)['fields']['carry_max_num'], 3)
        self.assertEqual(self.row('toy_items', 369001)['fields']['wraplimit'], 999)

    def test_currency_display_does_not_create_a_purchase_rule_or_a_balance_mapping(self):
        token = self.row('wealth_token_definition', 0)
        self.assertEqual((token['use'], token['fields']), ('display_only', {}))
        goods, = tw.lookup(self.index, 101001)
        self.assertEqual(goods['source']['row'], 1)
        self.assertIsNone(goods['key'])
        self.assertEqual(goods['matched_as'], ['prop_equip_no'])
        self.assertEqual(goods['fields']['currency_type'], 3)
        self.assertNotIn('gold', goods['fields'])
        self.assertEqual(self.row('chat_channel_params', 3)['fields']['tongbi_fenduan'],
                         [2000, 1000, 1000])

    def test_map_placement_scope_and_direction_are_preserved(self):
        record, = tw.lookup(self.index, 315038, 'npc')
        self.assertEqual((record['table'], record['key']), ('spaces/s74/npc', 1))
        self.assertEqual(self.row('spaces/s2104/npc', 3)['fields']['npc_no'], 324023)
        self.assertEqual(self.row('teleport_info', 3)['fields']['teleport_to_list'], [4])
        self.assertNotIn('teleport_to_list', self.row('teleport_info', 4)['fields'])
        self.assertFalse(tw.lookup(self.index, 15147, 'npc'))
        local, = tw.local_lookup(self.report, 15147, 'npc')
        self.assertEqual(local['status'], 'unverified')

    def test_report_flags_changed_coordinates_models_and_missing_fixture_marker(self):
        root = tw.ROOT / 'data'
        world = tw._json(root / 'world.json')
        schools = tw._json(root / 'tw_school_models.json')
        wardrobe = tw._json(tw.wardrobe_path(root))
        next(r for r in world['tables']['scenes'] if r['id'] == 74)['spawn'][0] += 1
        schools['schools'][0]['model_id_login'].reverse()
        schools['build'] = tw.REFERENCE
        wardrobe['test_only'] = False
        original = deepcopy((world, schools, wardrobe))
        result = tw.audit(self.index, world, schools, wardrobe)
        issues = {row['issue'] for row in result['issues']}
        self.assertTrue({'different_build', 'test_only_missing'} <= issues)
        mismatches = [r['different'] for r in result['checks'] if r['status'] == 'mismatch']
        self.assertIn(['spawn'], mismatches)
        self.assertIn(['model_id_login'], mismatches)
        self.assertEqual((world, schools, wardrobe), original)
