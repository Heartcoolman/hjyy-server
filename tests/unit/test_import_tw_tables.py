"""Miniature synthetic exports. No client, persistent storage or network dependency."""
from contextlib import redirect_stdout
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest

from hjyy.services.table_index import TableIndex, digest
from hjyy.services.tables import BUILD, TableError
from scripts.import_tw_tables import build, main, publish


class ImportTables(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inputs = self.root / 'fixtures'
        self.inputs.mkdir()

    def source(self, name, text):
        path = self.inputs / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding='utf8')
        return path

    def index(self):
        document, report = build([self.inputs])
        self.assertEqual(report['errors'], [])
        output = self.root / 'index.json'
        publish(output, document, index=True)
        return TableIndex.load(output)

    def test_sparse_tagged_and_prior_tuple_references_keep_absence_and_zero_distinct(self):
        self.source('nested/tokens.py', """
_type = 'Tagged'
keys = ('name', 'price', 'parts', 'empty')
tupple_0 = ()
tupple_1 = (7, '7', tupple_0)
table = {7: {'price': 0, 'parts': tupple_1, 'empty': tupple_0},
         '7': {'name': ''}, '007': ('蓝色', 0.5, tupple_1, None)}
""")
        self.source('vacant.json', '{"_type":"Tagged","keys":["color"],"table":{}}')
        index = self.index()
        self.assertEqual(index.get('tokens', 7), dict(price=0, parts=(7, '7', ()), empty=()))
        self.assertEqual(index.get('tokens', '7'), {'name': ''})
        self.assertIsNone(index.get('tokens', '007')['empty'])
        self.assertEqual(index.get('tokens', '007')['price'], .5)
        self.assertEqual(index.rows['vacant'], {})
        meta = index.metadata['tokens']
        self.assertEqual((meta['source'], meta['build'], meta['kind']),
                         ('tokens.py', BUILD, 'tagged'))
        self.assertEqual((meta['count'], meta['key_types']), (3, ('int', 'str')))
        self.assertEqual(meta['columns'], ('name', 'price', 'parts', 'empty'))
        self.assertEqual(len(meta['sha256']), 64)
        with self.assertRaises(TypeError):
            index.get('tokens', 7)['price'] = 1
        with self.assertRaises(TypeError):
            index.metadata['tokens']['columns'] = []

    def test_indexed_rows_and_columns_follow_offsets_not_mapping_order(self):
        self.source('matrix.py', """
columns = {'label': 1, 'balance': 0}
index = {(8, 'A'): 1, 0: 0}
table = [(22, 'first'), (0, '1.0')]
""")
        self.source('grid.json',
                    '{"columns":{"rank":0},"index":{"03":0,"3":1},"table":[[4],[5]]}')
        index = self.index()
        self.assertEqual(index.get('matrix', (8, 'A')), dict(label='1.0', balance=0))
        self.assertEqual(index.get('matrix', 0)['balance'], 22)
        self.assertEqual(index.metadata['matrix']['columns'], ('balance', 'label'))
        self.assertEqual(index.get('grid', '03'), {'rank': 4})
        self.assertEqual(index.get('grid', '3'), {'rank': 5})
        for key in (3, False, ['03'], 3.0, (8, False)):
            with self.assertRaises(TableError):
                index.get('grid', key)

    def test_plain_preserves_long_integer_bytes_nested_mixed_keys_and_array_types(self):
        self.source('mixed.py', """
table = {1: {0: (False, None), '0': [1, 2], b'0': b'\\xff'},
         b'1': -11, '1': '', 9007199254740993: -9007199254740994}
""")
        self.source('rows.json', '[{"id":2,"size":1},{"id":"2","size":9}]')
        self.source('direct.json', '{"03": {"id":"03","rate":"0.5"}}')
        index = self.index()
        self.assertEqual(index.get('mixed', 1), {0: (False, None), '0': (1, 2), b'0': b'\xff'})
        self.assertEqual(index.get('mixed', b'1'), -11)
        self.assertEqual(index.get('mixed', '1'), '')
        self.assertEqual(index.get('mixed', 9007199254740993), -9007199254740994)
        self.assertEqual(index.get('direct', '03')['rate'], '0.5')
        self.assertEqual((index.get('rows', 2)['size'], index.get('rows', '2')['size']), (1, 9))
        data = json.loads((self.root / 'index.json').read_text())
        pairs = data['tables']['mixed']['rows']
        self.assertEqual(pairs[-1][0], ['long', '9007199254740993'])
        self.assertEqual([v[0] for _, v in pairs[0][1][1]], ['tuple', 'list', 'bytes'])
        with self.assertRaises(TypeError):
            index.rows['mixed'][1][0] = 2
        with self.assertRaises(TableError):
            index.get('missing', 2)

    def test_bad_offsets_columns_and_rows_reject_the_whole_batch(self):
        matrix = dict(columns={'a': 0, 'b': 1}, index={'foo': 0, 'bar': 1},
                      table=[[0, 1], [2, 3]])
        bad = (dict(columns={'a': 1, 'b': 2}), dict(columns={'a': 0, 'b': 0}),
               dict(index={'foo': -1, 'bar': 1}), dict(index={'foo': True, 'bar': 0}),
               dict(index={'foo': 1, 'bar': 1}), dict(index={'foo': 0}),
               dict(table=[[0], [1, 2]]))
        for i, change in enumerate(bad):
            self.source(f'bad{i}.json', json.dumps(matrix | change))
        self.source('sparse.py', "keys=('one',)\ntable={1:{'extra':0}}")
        self.source('collision.py', "keys=('one','one')\ntable={}")
        self.source('kind.json', '{"_type":"unknown","keys":[],"table":{}}')
        self.source('ok.py', 'table={1:0}')
        document, report = build([self.inputs])
        self.assertIsNone(document)
        self.assertEqual(report['tables'], {'ok': 1})
        self.assertEqual(len(report['errors']), len(bad)+3)
        errors = {error['source']: error for error in report['errors']}
        self.assertEqual(errors['bad6.json']['key'], ['str', 'foo'])
        self.assertEqual(errors['sparse.py']['key'], ['int', 1])

    def test_no_execution_or_forward_references_and_no_duplicate_silent_overwrites(self):
        sentinel = self.root / 'never_written'
        invalid = (f"table=__import__('pathlib').Path({str(sentinel)!r}).touch()",
                   'from os import path\ntable={}', 'table={1:x for x in []}',
                   'table={1:tupple_3}\ntupple_3=(4,)', 'tupple_0=[1]\ntable={}',
                   'tupple_0=(1,)\ntupple_0=(2,)\ntable={}', 'table=table={}',
                   'table={1:{2:0,2:3}}', 'table={True:2}', 'table={1:1e999}',
                   'table={1:{1,2}}', 'table={1:2+3}', 'table={**{1:2}}',
                   'table={1:2}\ntable={}', 'data={}', 'table={1:taggeddict({})}')
        for i, text in enumerate(invalid):
            self.source(f'code{i}.py', text)
        self.source('bad.json', '{"2": {"name":"first","name":"second"}}')
        self.source('bad_id.json', '[{"id":2},{"id":2}]')
        self.source('nan.json', '{"3": NaN}')
        document, report = build([self.inputs])
        self.assertIsNone(document)
        self.assertFalse(sentinel.exists())
        self.assertEqual(len(report['errors']), len(invalid)+3)
        self.assertNotIn('never_written', json.dumps(report))

    def test_cli_validation_only_then_exclusive_publish_and_no_partial_output(self):
        self.source('ok.json', '{"item":4}')
        out, report = self.root/'data.json', self.root/'report.json'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.inputs)]), 0)
            self.assertFalse(out.exists())
            self.assertEqual(main([str(self.inputs), '--out', str(out)]), 0)
            before = out.read_bytes()
            with self.assertRaises(FileExistsError):
                publish(out, {'test': True})
            self.assertEqual(out.read_bytes(), before)
            self.source('more/ok.py', 'table={1:2}')
            failed = self.root/'failed.json'
            self.assertEqual(main([str(self.inputs), '--report', str(report),
                                   '--out', str(failed)]), 1)
        self.assertFalse(failed.exists())
        errors = json.loads(report.read_text())['errors']
        self.assertEqual([err['reason'] for err in errors], ['duplicate_table'] * 2)

    def test_runtime_revalidates_version_metadata_tags_and_duplicate_rows_after_reload(self):
        self.source('item.py', 'table={4: "ok"}')
        raw, _ = build([self.inputs])
        for change in (lambda row: row.update(count=0), lambda row: row.update(kind='code'),
                       lambda row: row.update(source='other.py'),
                       lambda row: row.update(columns=['z']),
                       lambda row: row.update(key_types=['str']),
                       lambda row: row['rows'].append(row['rows'][0]),
                       lambda row: row['rows'][0][0].__setitem__(0, 'list'),
                       lambda row: row['rows'][0][1].__setitem__(0, 'unknown')):
            modified = copy.deepcopy(raw)
            table = modified['tables']['item']
            change(table)
            table['sha256'] = digest(table)
            with self.assertRaises(ValueError):
                TableIndex.from_document(modified)
        with self.assertRaises(ValueError):
            TableIndex.from_document(raw | {'build': 'unverified'})
        raw['tables']['item']['rows'][0][1][1] = 'tampered'
        with self.assertRaisesRegex(TableError, 'checksum'):
            TableIndex.from_document(raw)
