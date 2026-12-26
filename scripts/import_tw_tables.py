"""Validate local declarative tables in bulk. No input modules are imported or executed."""
import argparse
import ast
import base64
from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from hjyy.services.table_index import (FORMAT, MAX_DEPTH, SAFE_INTEGER, TableIndex, digest,
                                       plain_columns, valid_key)
from hjyy.services.tables import BUILD, NAME, TableError
from scripts.import_table import read_rows


TUPLE = re.compile(r'tupple_[0-9]+')
FIELDS = {'_type', 'keys', 'columns', 'index', 'table'}
MAX_EXPANDED_VALUES = 2_000_000


def _check(condition, reason, key=None):
    if not condition:
        raise TableError('input', key, reason=reason)


def _literal(node, tuples, depth=0):
    _check(depth <= MAX_DEPTH, 'too_deep')
    if isinstance(node, ast.Constant):
        _check(type(node.value) in (str, bytes, int, float, bool, type(None)), 'unknown_value')
        _check(type(node.value) is not float or math.isfinite(node.value), 'not_finite')
        return node.value
    if isinstance(node, ast.Name):
        _check(node.id in tuples, 'unknown_reference')
        return tuples[node.id]
    if (isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub))
            and isinstance(node.operand, ast.Constant)
            and type(node.operand.value) in (int, float)):
        value = _literal(node.operand, tuples, depth+1)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, (ast.Tuple, ast.List)):
        values = [_literal(x, tuples, depth+1) for x in node.elts]
        return tuple(values) if isinstance(node, ast.Tuple) else values
    if isinstance(node, ast.Dict):
        result = {}
        for k, v in zip(node.keys, node.values):
            key = _literal(k, tuples, depth+1)
            _check(valid_key(key), 'invalid_key')
            _check(key not in result, 'duplicate_key', key)
            result[key] = _literal(v, tuples, depth+1)
        return result
    raise TableError('input', reason='non_literal')


def _read(path):
    if path.suffix == '.json':
        raw = read_rows(path)
        return raw if type(raw) is dict and FIELDS.intersection(raw) else {'table': raw}
    _check(path.suffix == '.py', 'unsupported_format')
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        tree = ast.parse(path.read_text(encoding='utf8'))
    record, tuples = {}, {}
    for stmt in tree.body:
        _check(isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
               and isinstance(stmt.targets[0], ast.Name), 'non_declaration')
        name = stmt.targets[0].id
        _check(name not in record and name not in tuples, 'duplicate_assignment')
        _check(name in FIELDS or TUPLE.fullmatch(name), 'unknown_declaration')
        value = _literal(stmt.value, tuples)
        if TUPLE.fullmatch(name):
            _check(type(value) is tuple, 'invalid_tuple')
            tuples[name] = value
        else:
            record[name] = value
    return record


def _columns(names):
    _check(type(names) in (list, tuple) and all(type(c) is str and c for c in names)
           and len(names) == len(set(names)), 'invalid_columns')
    return list(names)


def _ordered(index, size, reason):
    _check(type(index) is dict and len(index) == size
           and all(type(i) is int for i in index.values())
           and set(index.values()) == set(range(size)), reason)
    return sorted(index, key=index.get)


def _layout(record):
    _check('table' in record, 'missing_table')
    table = record['table']
    shape = set(record)
    if shape == {'columns', 'index', 'table'}:
        columns = record['columns']
        _check(type(columns) is dict and type(table) in (list, tuple), 'invalid_matrix')
        fields = _columns(_ordered(columns, len(columns), 'column_offsets'))
        keys = _ordered(record['index'], len(table), 'row_offsets')
        rows = {}
        for key, row in zip(keys, table):
            _check(type(row) in (tuple, list) and len(row) == len(fields), 'row_width', key)
            rows[key] = dict(zip(fields, row))
        return 'indexed', fields, rows
    if shape in ({'keys', 'table'}, {'_type', 'keys', 'table'}):
        _check(record.get('_type', 'Tagged') == 'Tagged', 'unknown_type')
        _check(type(table) is dict, 'invalid_tagged')
        fields = _columns(record['keys'])
        allowed = set(fields)
        rows = {}
        for key, row in table.items():
            if type(row) in (tuple, list):
                _check(len(row) == len(fields), 'row_width', key)
                row = dict(zip(fields, row))
            _check(type(row) is dict and row.keys() <= allowed, 'unknown_column', key)
            rows[key] = row
        return 'tagged', fields, rows
    _check(shape == {'table'}, 'unknown_structure')
    if type(table) in (list, tuple):
        rows = {}
        for row in table:
            _check(type(row) is dict and 'id' in row and valid_key(row['id']), 'missing_id')
            _check(row['id'] not in rows, 'duplicate_key', row['id'])
            rows[row['id']] = row
        table = rows
    _check(type(table) is dict, 'invalid_table')
    return 'plain', plain_columns(table), table


def _pack(value, budget, depth=0):
    # Earlier tuple references can expand into many values even in a short input.
    budget[0] -= 1
    _check(budget[0] >= 0, 'expanded_size')
    _check(depth <= MAX_DEPTH, 'too_deep')
    kind = type(value)
    if kind is dict:
        return ['map', [[_pack(k, budget, depth+1), _pack(v, budget, depth+1)]
                        for k, v in value.items()]]
    if kind in (list, tuple):
        return [kind.__name__, [_pack(item, budget, depth+1) for item in value]]
    if kind is bytes:
        return ['bytes', base64.b64encode(value).decode('ascii')]
    if kind is int and abs(value) > SAFE_INTEGER:
        return ['long', str(value)]
    if value is None:
        return ['null', None]
    _check(kind in (bool, int, float, str), 'unknown_value')
    _check(kind is not float or math.isfinite(value), 'not_finite')
    if kind is str:
        value.encode('utf8')
    return [kind.__name__, value]


def _entry(path):
    kind, columns, rows = _layout(_read(path))
    budget = [MAX_EXPANDED_VALUES]
    pairs = [[_pack(key, budget), _pack(value, budget)] for key, value in rows.items()]
    entry = dict(source=path.name, build=BUILD, kind=kind, columns=columns, count=len(rows),
                 key_types=sorted({key[0] for key, _ in pairs}), rows=pairs)
    entry['sha256'] = digest(entry)
    TableIndex.from_document(dict(format=FORMAT, build=BUILD, tables={path.stem: entry}))
    return entry


def _inputs(paths):
    files = set()
    for name in paths:
        path = Path(name)
        if path.is_symlink() or not path.is_dir():
            files.add(path)
            continue
        for folder, dirs, names in path.walk(follow_symlinks=False):
            dirs[:] = sorted(n for n in dirs if not n.startswith('.') and n != '__pycache__')
            files.update(folder / f for f in names if not f.startswith('.')
                         and Path(f).suffix in ('.json', '.py'))
    return sorted(files)


def build(inputs):
    """Collect every error and return no index on any failure."""
    files = _inputs(inputs)
    counts = Counter(p.stem for p in files)
    tables, errors = {}, []
    for path in files:
        try:
            _check(not path.is_symlink() and path.is_file(), 'not_local_file')
            _check(NAME.fullmatch(path.stem), 'invalid_table_name')
            _check(counts[path.stem] == 1, 'duplicate_table')
            tables[path.stem] = _entry(path)
        except TableError as exc:
            error = dict(source=path.name, reason=exc.reason)
            if exc.key is not None and valid_key(exc.key):
                try:
                    error['key'] = _pack(exc.key, [1000])
                except ValueError:
                    pass
            errors.append(error)
        except (OSError, ValueError, TypeError, SyntaxError, RecursionError, OverflowError):
            errors.append(dict(source=path.name, reason='invalid_input'))
    if not files:
        errors.append(dict(reason='no_tables'))
    report = dict(build=BUILD, files=len(files), errors=errors,
                  tables={name: row['count'] for name, row in tables.items()})
    document = dict(build=BUILD, format=FORMAT, tables=tables)
    return (None if errors else document), report


def publish(path, data, *, index=False):
    """A complete, round-trip checked file or no new file. Never overwrite an existing export."""
    with TemporaryDirectory(dir=path.parent) as tmp:
        draft = Path(tmp) / 'export.json'
        draft.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False) + '\n',
                         encoding='utf8')
        if index:
            TableIndex.load(draft)
        os.link(draft, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description='批量检查自有声明表，默认不写文件')
    parser.add_argument('inputs', type=Path, nargs='+', help='已导出的 .json 或 .py 文件或目录')
    parser.add_argument('--out', type=Path, help='全部通过后写入新的只读查询索引')
    parser.add_argument('--report', type=Path, help='将逐表行数和错误清单写入新文件')
    args = parser.parse_args(argv)
    if args.report and args.report == args.out:
        parser.error('报告和索引需使用不同文件')
    document, report = build(args.inputs)
    try:
        if args.report:
            publish(args.report, report)
        if document is not None and args.out:
            publish(args.out, document, index=True)
    except (OSError, ValueError):
        parser.error('无法生成新文件，请核对路径和目标文件是否已经存在')
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return int(document is None)


if __name__ == '__main__':
    sys.exit(main())
