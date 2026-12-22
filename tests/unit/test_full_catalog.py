"""Small synthetic evidence sets for lookup, validation, direction and privacy checks."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.protocol.rpc_router import resolve
from hjyy.services.tables import BUILD
from scripts.verify_tw_rpc import coverage, verify


def fixture():
    names, indices = {}, {}
    site = dict(module='example/source.py', scope='Local.try_it', lineno=7, pattern='server.attr',
                n_pos=2, n_kw=1)
    decl = dict(module='example/receiver.py', class_name='Example', rpc_type='CLIENT_STUB',
                lineno=11, arg_names=['item'], arg_types=['Int', 'Dict'])
    for name, directions in [('example_send', ['C2S']), ('example_received', ['S2C']),
                             ('example_both', ['C2S', 'S2C'])]:
        code = calculate_rpc_index(name)
        incoming, outgoing = 'C2S' in directions, 'S2C' in directions
        count = 4 if incoming else 0
        names[name] = dict(name=name, index=code, directions=list(directions),
                           s2c_decls=[copy.deepcopy(decl)] if outgoing else [],
                           c2s_call_count=count, c2s_patterns=[site['pattern']] if incoming else [],
                           c2s_sample_callers=[site.copy()] if incoming else [])
        indices[str(code)] = dict(name=name, directions=list(directions), c2s_call_count=count,
                                  s2c_decl_count=int(outgoing))
    observations = {str(calculate_rpc_index('example_send')): dict(
        status='verified', observed_count=2, verified_names=['example_send'],
        sources=['m1g-server'])}
    stats = dict(total_unique_rpc_names=3, c2s_only=1, s2c_only=1, both_directions=1,
                 total_s2c_decls=2, total_c2s_call_sites=8, hash_collisions=0,
                 emulator_observed_unique_entity_indices=1, emulator_resolved_verified=1)
    return dict(build=BUILD, salt='0', stats=stats, collisions={}, by_index=indices, by_name=names,
                source_archive='private_source', emulator_unknown_check=observations)


class FullCatalog(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.doc = fixture()
        self.full = self.root/'rpc_catalog_full.json'
        self.full.write_text(json.dumps(self.doc))
        self.compat = self.root/'rpc_names_compat.json'
        self.compat.write_text(json.dumps(dict(build=BUILD, names=list(self.doc['by_name']))))
        self.code = calculate_rpc_index('example_both')

    def test_bidirectional_queries_are_immutable_and_do_not_install_routes(self):
        catalog = RpcCatalog.load(self.root, compat=self.compat)
        method = catalog.get(self.code)
        self.assertIs(method, catalog.get('example_both'))
        self.assertEqual(method.directions, ('C2S', 'S2C'))
        self.assertEqual(method.sampled_arities, ((2, 1),))
        self.assertEqual(method.c2s_sample_callers[0].scope, 'Local.try_it')
        self.assertEqual(method.s2c_decls[0].lineno, 11)
        with self.assertRaises(TypeError):
            catalog.by_name['other'] = method
        with self.assertRaises(AttributeError):
            method.s2c_decls[0].arg_names = ()
        for key in ('unknown', str(self.code), -1, False, [], None):
            self.assertIsNone(catalog.get(key))
            self.assertIsNone(catalog.describe(key))
        members = Registry({m.index: m.name for m in catalog.by_name.values()}).current
        self.assertIsNone(resolve('PlayerAvatar', 'IN_GAME', self.code, members=members))
        self.assertNotIn('example_both', members.by_name)

    def test_description_retains_unequal_lists_and_distinguishes_samples_from_totals(self):
        catalog = RpcCatalog.from_document(self.doc)
        item = catalog.describe('example_both')
        self.assertEqual((item['c2s_call_count'], item['c2s_sample_count']), (4, 1))
        self.assertEqual(item['c2s_arities'], [dict(n_pos=2, n_kw=1)])
        self.assertEqual(item['s2c_decls'], [dict(arg_types=['Int', 'Dict'], arg_names=['item'],
                                                  type_count=2, name_count=1)])
        for private in ('private_source', 'example/source.py', 'Local.try_it', 'Example'):
            self.assertNotIn(private, json.dumps(item))
        item['s2c_decls'][0]['arg_types'].clear()
        self.doc['by_name']['example_both']['s2c_decls'][0]['arg_names'].clear()
        self.assertEqual(catalog.describe(self.code)['s2c_decls'][0]['arg_names'], ['item'])
        self.assertEqual(catalog.describe(self.code)['s2c_decls'][0]['arg_types'], ['Int', 'Dict'])

    def test_reject_mismatched_indices_directions_counts_and_malformed_evidence(self):
        code = str(self.code)
        for change in (
            lambda d: d.update(build='other'), lambda d: d.update(salt='unexpected'),
            lambda d: d.update(collisions={'conflict': []}),
            lambda d: d['stats'].update(c2s_only=0),
            lambda d: d['by_index'].pop(code),
            lambda d: d['by_index'][code].update(directions=['C2S']),
            lambda d: d['by_index'][code].update(name='other'),
            lambda d: d['by_index'][code].update(c2s_call_count=3),
            lambda d: d['by_name']['example_both'].update(index=2),
            lambda d: d['by_name']['example_both']['s2c_decls'][0].update(arg_types=[42]),
            lambda d: d['by_name']['example_both']['c2s_sample_callers'][0].update(n_pos=True),
            lambda d: d['by_name']['example_both']['c2s_sample_callers'][0].update(n_kw=-1),
            lambda d: d['by_name']['example_both']['s2c_decls'][0].update(module='../hidden.py'),
            lambda d: next(iter(d['emulator_unknown_check'].values())).update(verified_names=[]),
        ):
            doc = copy.deepcopy(self.doc)
            change(doc)
            with self.subTest(change=change), self.assertRaises(ValueError):
                RpcCatalog.from_document(doc)

    def test_mismatched_compatibility_and_duplicate_json_fields_do_not_load(self):
        self.compat.write_text(json.dumps(dict(build=BUILD, names=['example_send'])))
        with self.assertRaises(ValueError):
            RpcCatalog.load(self.full, compat=self.compat)
        self.full.write_text('{"by_name":{},' + json.dumps(self.doc)[1:])
        with self.assertRaises(ValueError):
            RpcCatalog.load(self.full)

    def test_log_filters_and_snapshot_comparison_are_independent_of_guessed_names(self):
        journal = self.root/'m1g-server/logs/unknown_rpc.jsonl'
        journal.parent.mkdir(parents=True)
        code = calculate_rpc_index('example_send')
        marker = 'NEVER_EMIT'
        rows = [('entity', code), ('entity', code), ('gate', self.code), ('entity', -1)]
        journal.write_text(''.join(json.dumps(dict(channel=k, rpc_index=i, session_id=marker,
                                                   arguments=[marker], rpc_name=marker)) + '\n'
                                   for k, i in rows))
        report = verify(self.root, self.root, self.compat)
        observed = report['coverage']
        self.assertTrue(observed['same_indices'] and observed['same_record_counts'])
        self.assertEqual(observed['all']['records'], 2)
        self.assertEqual(observed['all']['resolved'], 1)
        self.assertNotIn(marker, json.dumps(report))
        self.assertNotIn('private_source', json.dumps(report))
        self.assertFalse(report['ok'])  # A three-name fixture cannot cover all registered routes.
        server = self.root/'older/logs/unknown_rpc.jsonl'
        server.parent.mkdir(parents=True)
        wrong = calculate_rpc_index('example_received')
        server.write_text(''.join(json.dumps(dict(channel='entity', rpc_index=i)) + '\n'
                                  for i in (wrong, 42)))
        checked = coverage(RpcCatalog.load(self.full), self.root)
        self.assertFalse(checked['same_indices'])
        self.assertEqual(checked['all']['direction_mismatches'], [wrong])
        self.assertEqual(checked['all']['unresolved'], [42])
        self.assertEqual(checked['by_lab']['m1g-server']['unique'], 1)
        self.assertEqual(checked['by_lab']['m1g-server']['exported'], 1)
        journal.write_text('')
        incomplete = coverage(RpcCatalog.load(self.full), self.root)
        self.assertEqual(incomplete['by_lab']['m1g-server']['missing_from_logs'], [code])
