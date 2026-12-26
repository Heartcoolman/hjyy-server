"""Build a validated local catalog from declarative rows. Does not import client modules."""
import argparse
import ast
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.services.tables import DEFAULT_TABLES, NAME, TableError, Tables, positive, unique


def read_rows(source):
    text = source.read_text(encoding='utf8')
    if source.suffix == '.json':
        return json.loads(text, object_pairs_hook=unique)
    if source.suffix != '.py':
        raise ValueError('输入应为 JSON 或单条 table 赋值的 Python 文本')
    tree = ast.parse(text)
    if len(tree.body) != 1:
        raise ValueError('只接受单条 table 赋值')
    statement = tree.body[0]
    if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name) and statement.targets[0].id == 'table'):
        raise ValueError('需要 table 字面量')
    for node in ast.walk(statement.value):
        if isinstance(node, ast.Dict):
            keys = [ast.literal_eval(key) for key in node.keys]
            if len(keys) != len(set(keys)):
                raise TableError('input', reason='duplicate_key')
            if node is not statement.value and any(type(k) is not str for k in keys):
                raise ValueError('嵌套字典键须为文本，避免数字键变成字符串')
    return ast.literal_eval(statement.value)


def normalize(raw):
    if type(raw) in (list, tuple):
        return list(raw)
    if type(raw) is not dict:
        raise TableError('input', reason='bad_rows')
    rows = []
    for key, row in raw.items():
        if type(key) is str and key.isascii() and key.isdecimal() and key[:1] != '0':
            key = int(key)
        if not positive(key) or type(row) is not dict:
            raise TableError('input', reason='bad_row')
        ident = row.get('id', key)
        if not positive(ident) or ident != key:
            raise TableError('input', key, 'id', 'key_mismatch')
        rows.append(dict(row, id=key))
    return rows


def build(base, name, source):
    if not NAME.fullmatch(name):
        raise ValueError('表名不符合要求')
    document = json.loads(base.read_text(encoding='utf8'), object_pairs_hook=unique)
    Tables.from_document(document)
    document['tables'][name] = normalize(read_rows(source))
    # Validate exactly what a subsequent reload will read, including tuples and ranges.
    output = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    Tables.from_document(json.loads(output, object_pairs_hook=unique))
    return output


def publish(destination, text):
    # Use a same-filesystem link so publication cannot replace a working catalog.
    with TemporaryDirectory(dir=destination.parent) as tmp:
        candidate = Path(tmp) / 'catalog.json'
        candidate.write_text(text, encoding='utf8')
        Tables.load(candidate)
        os.link(candidate, destination)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='替换一张表并验证整个候选目录，不覆盖已有文件')
    parser.add_argument('table')
    parser.add_argument('source', type=Path)
    parser.add_argument('--base', type=Path, default=DEFAULT_TABLES)
    parser.add_argument('--out', type=Path, help='保存到尚不存在的文件，默认只验证')
    options = parser.parse_args()
    try:
        output = build(options.base, options.table, options.source)
        if options.out:
            publish(options.out, output)
        print('校验通过', options.table, len(json.loads(output)['tables'][options.table]), '行')
    except (ValueError, TypeError, SyntaxError, OSError, RecursionError) as exc:
        parser.error(str(exc))
