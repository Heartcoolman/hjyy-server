"""Read-only lookup for typed, local table exports. No source parsing at runtime."""
import base64
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping

from .tables import BUILD, NAME, TableError, unique

FORMAT = 1
SAFE_INTEGER = 2**53 - 1
MAX_DEPTH = 24
FIELDS = {'source', 'build', 'kind', 'columns', 'count', 'key_types', 'rows', 'sha256'}


def digest(entry):
    """Cover the row order, type tags, column names and source metadata."""
    data = {key: value for key, value in entry.items() if key != 'sha256'}
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False)
    return hashlib.sha256(text.encode('utf8')).hexdigest()


def valid_key(key, depth=0):
    return depth <= MAX_DEPTH and (type(key) in (int, str, bytes) or
                                   type(key) is tuple and all(valid_key(k, depth+1) for k in key))


def plain_columns(rows):
    return sorted({c for row in rows.values() if isinstance(row, Mapping)
                   for c in row if type(c) is str and c})


def _require(ok, reason):
    if not ok:
        raise TableError('index', reason=reason)


def _mapping(pairs, depth):
    _require(type(pairs) is list, 'invalid_pairs')
    rows = {}
    for pair in pairs:
        _require(type(pair) is list and len(pair) == 2, 'invalid_pair')
        key = _value(pair[0], depth, key=True)
        _require(key not in rows, 'duplicate_key')
        rows[key] = _value(pair[1], depth)
    return MappingProxyType(rows)


def _value(node, depth, *, key=False):
    _require(depth <= MAX_DEPTH, 'too_deep')
    _require(type(node) is list and len(node) == 2 and type(node[0]) is str, 'invalid_tag')
    tag, data = node
    if key:
        _require(tag in ('int', 'long', 'str', 'bytes', 'tuple'), 'invalid_key')
    if tag == 'int' and type(data) is int and abs(data) <= SAFE_INTEGER:
        return data
    if tag == 'long' and type(data) is str and re.fullmatch(r'-?[1-9][0-9]*', data):
        value = int(data)
        _require(abs(value) > SAFE_INTEGER, 'invalid_long')
        return value
    if tag == 'str' and type(data) is str:
        data.encode('utf8')
        return data
    if tag == 'bytes' and type(data) is str:
        decoded = base64.b64decode(data, validate=True)
        _require(base64.b64encode(decoded).decode('ascii') == data, 'invalid_bytes')
        return decoded
    if tag in ('list', 'tuple') and type(data) is list:
        return tuple(_value(x, depth+1, key=key) for x in data)
    if tag == 'map':
        return _mapping(data, depth+1)
    if tag == 'float' and type(data) is float and math.isfinite(data):
        return data
    if (tag == 'bool' and type(data) is bool) or (tag == 'null' and data is None):
        return data
    raise TableError('index', reason='invalid_value')


def _table(name, entry):
    _require(type(name) is str and NAME.fullmatch(name), 'invalid_table')
    _require(type(entry) is dict and entry.keys() == FIELDS, 'invalid_metadata')
    _require(entry['build'] == BUILD and entry['source'] in (name+'.json', name+'.py'), 'source')
    kind, columns = entry['kind'], entry['columns']
    _require(kind in ('tagged', 'indexed', 'plain'), 'invalid_kind')
    _require(type(columns) is list and all(type(c) is str and c for c in columns)
             and len(set(columns)) == len(columns), 'invalid_columns')
    rows = _mapping(entry['rows'], 0)
    _require(type(entry['count']) is int and entry['count'] == len(rows), 'row_count')
    key_types = sorted({key[0] for key, _ in entry['rows']})
    _require(entry['key_types'] == key_types, 'key_types')
    if kind == 'plain':
        _require(plain_columns(rows) == columns, 'plain_columns')
    else:
        permitted = set(columns)
        for row in rows.values():
            _require(isinstance(row, Mapping) and row.keys() <= permitted, 'invalid_row')
            if kind == 'indexed':
                _require(tuple(row) == tuple(columns), 'indexed_columns')
    _require(entry['sha256'] == digest(entry), 'checksum')
    meta = {k: tuple(v) if type(v) is list else v for k, v in entry.items() if k != 'rows'}
    return rows, MappingProxyType(meta)


@dataclass(frozen=True, slots=True)
class TableIndex:
    rows: Mapping
    metadata: Mapping

    @classmethod
    def load(cls, path):
        raw = json.loads(Path(path).read_text(encoding='utf8'), object_pairs_hook=unique)
        return cls.from_document(raw)

    @classmethod
    def from_document(cls, document):
        _require(type(document) is dict and document.keys() == {'build', 'format', 'tables'}
                 and document['build'] == BUILD and type(document['format']) is int
                 and document['format'] == FORMAT, 'build')
        tables = document['tables']
        _require(type(tables) is dict and tables, 'no_tables')
        rows, metadata = {}, {}
        for name, entry in tables.items():
            rows[name], metadata[name] = _table(name, entry)
        return cls(MappingProxyType(rows), MappingProxyType(metadata))

    def get(self, name, key):
        if type(name) is not str or not NAME.fullmatch(name):
            raise TableError('index', reason='invalid_table')
        if not valid_key(key):
            raise TableError(name, reason='invalid_key')
        if name not in self.rows or key not in self.rows[name]:
            raise TableError(name, key)
        return self.rows[name][key]
