"""Immutable, versioned lookup for documented TW fields and optional local exports."""
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass
import json
from pathlib import Path
import re
from types import MappingProxyType

from hjyy.config import ROOT
from .preview import parse_models
from .table_index import TableIndex, valid_key
from .tables import BUILD, TableError, _freeze, positive, unique

FACTS = ROOT / 'data/tw_facts.json'
DOCUMENTS = frozenset(('M1_WORLD_AOI_SPEC.md', 'M2_GAMEPLAY_DATA_SPEC.md'))
_PATH = re.compile(r'[a-z][a-z0-9_]*(?:/[a-z][a-z0-9_]*)*')


@dataclass(frozen=True, slots=True)
class ChatPrice:
    minimum: int
    levels: tuple[int, ...]
    costs: tuple[int, ...]
    seconds: tuple[int, ...]

    def price(self, level):
        # The local experiment uses inclusive upper bounds. Only amounts
        # separately observed in the Android UI are considered confirmed.
        return self.costs[min(bisect_left(self.levels, level), len(self.costs) - 1)]


@dataclass(frozen=True, slots=True)
class TwData:
    rows: Mapping
    sources: Mapping
    imports: Mapping

    @classmethod
    def load(cls, *, facts=FACTS, index=None):
        raw = json.loads(Path(facts).read_text(encoding='utf8'), object_pairs_hook=unique)
        imports = TableIndex.load(index) if index else None
        return cls.from_document(raw, imports=imports)

    @classmethod
    def from_document(cls, raw, *, imports=None):
        if (type(raw) is not dict or raw.get('target_build') != BUILD
                or type(raw.get('schema_version')) is not int or raw['schema_version'] != 1
                or type(raw.get('facts')) is not list):
            raise TableError('facts', reason='build')
        rows, sources = {}, {}
        for row in raw['facts']:
            if type(row) is not dict or type(row.get('sample')) is not dict:
                raise TableError('facts', reason='bad_row')
            if row['sample'].get('kind') != 'tw_static' or row.get('key') is None:
                continue
            name, key = row.get('table'), row['key']
            source = row.get('source')
            if (row['sample'].get('build') != BUILD or type(name) is not str
                    or not _PATH.fullmatch(name) or type(key) not in (str, int)
                    or type(source) is not dict or source.get('file') not in DOCUMENTS
                    or not positive(source.get('line')) or type(row.get('fields')) is not dict):
                raise TableError('facts', reason='bad_source')
            if (name, key) in sources:
                raise TableError(name, key, reason='duplicate')
            rows.setdefault(name, {})[key] = _freeze(row['fields'])
            sources[name, key] = f"{source['file']}#{source['line']}"
        # A real export supersedes the entire sample table. Do not synthesize
        # missing rows or fields from another revision of the same table.
        imported = imports.metadata if imports is not None else MappingProxyType({})
        if imports is not None:
            rows.update(imports.rows)
        return cls(MappingProxyType({name: MappingProxyType(values)
                                     for name, values in rows.items()}),
                   MappingProxyType(sources), imported)

    def get(self, table, key):
        if type(table) is not str or not _PATH.fullmatch(table) or not valid_key(key):
            raise TableError('facts', reason='invalid_lookup')
        if table not in self.rows or key not in self.rows[table]:
            raise TableError(table, key if type(key) is int else None)
        return self.rows[table][key]

    def source(self, table, key):
        self.get(table, key)
        if table in self.imports:
            return self.imports[table]['source']
        return self.sources[table, key]

    def describe(self, table, key):
        """Report scalar numbers and column names without dumping strings or binary blobs."""
        row = self.get(table, key)
        columns = row if isinstance(row, Mapping) else {}
        numeric = {k: v for k, v in columns.items() if type(k) is str and (
            type(v) in (int, float) or type(v) is tuple and len(v) <= 16
            and all(type(n) in (int, float) for n in v))}
        return dict(table=table, key=key, source=self.source(table, key),
                    columns=sorted(k for k in columns if type(k) is str), numbers=numeric)

    def schools(self):
        entries = []
        for school, row in self.rows.get('school_show', {}).items():
            if not isinstance(row, Mapping) or any(type(row.get(k)) is not tuple
                                                  for k in ('bodytype', 'model_id_login')):
                raise TableError('school_show', school, reason='invalid_models')
            entries.append(dict(school=school, bodytype=row['bodytype'],
                                model_id_login=row['model_id_login']))
        try:
            return parse_models(dict(build=BUILD, schools=entries))
        except ValueError as exc:
            raise TableError('school_show', reason='invalid_models') from exc

    def chat_price(self, policy):
        channel = policy['channel']
        row = self.get('chat_channel_params', channel)
        if not isinstance(row, Mapping):
            raise TableError('chat_channel_params', channel, reason='bad_row')
        levels, amounts, seconds = (row.get(key) for key in (
            'lv_fenduan', 'tongbi_fenduan', 'cd_fenduan'))
        if (not all(type(seq) is tuple and seq and all(map(positive, seq))
                    for seq in (levels, amounts, seconds))
                or len(levels) != len(amounts) or len(amounts) != len(seconds)
                or tuple(sorted(set(levels))) != levels):
            raise TableError('chat_channel_params', channel, reason='invalid_bands')
        return ChatPrice(policy['minimum_level'], levels, amounts, seconds)
