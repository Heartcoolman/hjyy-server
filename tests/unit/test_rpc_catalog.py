"""Synthetic text, never imported. No dependency on a client or live laboratory."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.protocol.rpc_index import calculate_rpc_index, lookup
from hjyy.protocol.rpc_router import resolve
from hjyy.services.tables import BUILD
from scripts import build_rpc_catalog as tool


class RpcCatalog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.samples = self.root / 'samples'
        self.samples.mkdir()

    def sample(self, name, text):
        path = self.samples / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text)
        return path

    def test_only_explicit_calls_and_declarations_in_full_listing(self):
        self.sample('nested/m.dis.txt', """
=== code sample
     0 LOAD_NAME           0 ('rpc_method')
     3 CALL_FUNCTION       0
     6 LOAD_CONST          8 (function)
     9 MAKE_FUNCTION       0
    12 CALL_FUNCTION       1
    15 STORE_NAME          3 ('sample_declared')
    18 LOAD_ATTR           0 ('server')
    21 LOAD_ATTR           2 ('sample_direct')
    24 LOAD_GLOBAL         5 ('not_a_method')
    27 LOAD_FAST           3 ('private_value')
    30 CALL_FUNCTION       1
    33 CALL_FUNCTION       1
    36 POP_TOP
    37 LOAD_ATTR           0 ('server')
    40 LOAD_ATTR           2 ('attribute_only')
    43 CALL_FUNCTION       1
    46 LOAD_ATTR           0 ('call_server')
    49 LOAD_CONST          0 ('sample_literal')
    52 LOAD_FAST           2 ('private_value')
    55 CALL_FUNCTION       2
    58 LOAD_ATTR           0 ('call_server')
    61 LOAD_FAST           7 ('private_value')
    64 CALL_FUNCTION       1
    67 LOAD_NAME           0 ('rpc_method')
    70 STORE_NAME          3 ('not_a_declaration')
    73 LOAD_ATTR           0 ('server')
=== code another
     0 LOAD_ATTR           0 ('wrong_scope')
     3 CALL_FUNCTION       0
     6 LOAD_ATTR           0 ('call_server')
     9 LOAD_CONST          1 ('truncated')
""")
        candidate, report = tool.catalog([self.samples])
        self.assertEqual(candidate['names'], ['sample_declared', 'sample_direct', 'sample_literal'])
        self.assertEqual(report['unrecognized'], dict(unconfirmed_call_server=2,
                                                       unconfirmed_attribute=1,
                                                       unconfirmed_decorator=1))
        self.assertNotIn('private_value', json.dumps(report))

    def test_source_is_not_run_and_document_mentions_are_comparison_only(self):
        sentinel = self.root / 'forbidden'
        path = self.sample('nested/a.py', f"""
from pathlib import Path
Path({str(sentinel)!r}).touch()
@api.rpc_method()
async def sample_declared():
    obj.server.sample_direct()
    obj.server.sample_direct()
    obj.call_server('sample_literal', 'PRIVATE_INPUT')
    obj.call_server(dynamic)
    read = obj.server.mere_attribute
""")
        self.sample('spec.md', '上行 `sample_direct()`、`sample_spec_only()` 和 `rpc_doc_hint`')
        candidate, report = tool.catalog([path, self.samples, path])
        self.assertFalse(sentinel.exists())
        self.assertEqual(candidate['names'], ['sample_declared', 'sample_direct', 'sample_literal'])
        self.assertEqual(report['review'], ['rpc_doc_hint', 'sample_spec_only'])
        self.assertEqual(report['files']['source'], 1)
        direct = next(row for row in report['sources'] if row['kind'] == 'source')
        self.assertEqual(direct['methods']['sample_direct'], 2)
        self.assertEqual(report['unrecognized'], dict(unconfirmed_call_server=1))
        for marker in ('PRIVATE_INPUT', str(self.root), 'mere_attribute', 'dynamic'):
            self.assertNotIn(marker, json.dumps(report))
        self.assertEqual(tool.catalog([self.samples, path]), (candidate, report))

    def test_metadata_only_bytecode_symlinks_skip_trees_and_broken_text(self):
        self.sample('dis/a.dis.txt',
                    "LOAD_ATTR 0 ('server')\nLOAD_ATTR 2 ('demo')\nCALL_FUNCTION 0")
        self.sample('std27_pyc/a.pyc', 'obj.server.do_not_open()')
        self.sample('std27_pyc/b.pyc', 'obj.server.also_skip()')
        self.sample('raw/c.py', 'obj.server.wrong_scope()')
        self.sample('decoded_cn_ref/d.py', 'obj.server.wrong_scope()')
        self.sample('bad.py', 'syntax error secret')
        self.sample('bad.dis.txt', '').write_bytes(b'\xff')
        other = self.root / 'outside.py'
        other.write_text('obj.server.do_not_follow()')
        (self.samples / 'link.py').symlink_to(other)
        opened = []
        original = Path.open

        def checked(path, *args, **kwargs):
            opened.append(path.name)
            return original(path, *args, **kwargs)

        with patch.object(Path, 'open', checked):
            candidate, report = tool.catalog([self.samples])
        self.assertEqual(candidate['names'], ['demo'])
        self.assertCountEqual(opened, ['a.dis.txt', 'bad.py', 'bad.dis.txt'])
        self.assertEqual(report['files']['bytecode'], 2)
        self.assertEqual(report['files']['same_stem'], 1)
        self.assertEqual(report['files']['bytecode_without_listing'], 1)
        self.assertEqual(report['unrecognized'], {'unreadable': 2})
        with self.assertRaises(ValueError):
            tool.collect([self.samples / 'link.py'])

    def test_conflicting_input_and_registered_labels_are_quarantined(self):
        self.sample('fake.py', 'obj.server.label_a()\nobj.server.label_b()')
        with patch.object(tool, 'calculate_rpc_index', return_value=41), \
                patch.object(tool, 'lookup', return_value='registered_label'):
            candidate, report = tool.catalog([self.samples])
            self.assertEqual(candidate['names'], [])
            self.assertEqual(report['conflicts'], [
                dict(rpc_index=41, names=['label_a', 'label_b', 'registered_label'])])
            with self.assertRaises(ValueError):
                tool.collect([self.samples])

    def test_journal_counts_do_not_grant_a_route_or_expose_content(self):
        self.sample('fixture.py', 'obj.server.sample_new()\nobj.server.time_sync()')
        base = self.root / 'base.json'
        base.write_text(json.dumps(dict(build=BUILD, names=['sample_old'])))
        journal = self.root / 'journal.jsonl'
        marker = 'KEEP_THIS_PRIVATE'
        new = calculate_rpc_index('sample_new')
        unknown = calculate_rpc_index('sample_unconfirmed')
        rows = [('entity', new), ('entity', new), ('entity', calculate_rpc_index('time_sync')),
                ('entity', calculate_rpc_index('sample_old')), ('entity', unknown),
                ('entity', -1), ('entity', True), ('gate', 7), ('game', 9)]
        journal.write_text(''.join(json.dumps(dict(channel=k, rpc_index=i, session_id=marker,
                                                   arguments=[marker], rpc_name=marker)) + '\n'
                                   for k, i in rows) + 'partial')
        candidate, report = tool.catalog([self.samples], base=base, journal=journal)
        self.assertEqual(candidate, dict(build=BUILD, names=['sample_new', 'sample_old']))
        self.assertEqual(report['coverage'], dict(records=5, distinct=4, before=2, after=3,
                                                   unresolved=[dict(rpc_index=unknown, records=1)]))
        self.assertNotIn(marker, json.dumps([candidate, report]))
        output = self.root / 'candidate.json'
        output.write_text(json.dumps(candidate))
        self.assertEqual(load_rpc_names(output)[new], 'sample_new')
        self.assertIsNone(lookup(new))
        self.assertIsNone(resolve('PlayerAvatar', 'IN_GAME', new))

    def test_cli_report_is_repeatable_and_never_overwrites(self):
        self.sample('a.py', 'obj.server.sample_new()')
        self.sample('b.md', '下行 `sample_documentation()`')
        results = []
        for n in range(2):
            output = StringIO()
            path = self.root / f'report{n}.json'
            args = [str(self.samples), '--report', str(path)]
            with redirect_stdout(output):
                tool.main(args)
            results.append((output.getvalue(), path.read_bytes()))
        self.assertEqual(results[0], results[1])
        self.assertEqual(json.loads(results[0][0])['names'], ['sample_new'])
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            tool.main(args)
        self.assertEqual(path.read_bytes(), results[0][1])
