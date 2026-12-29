"""Pinned TW 63.1.1.79 render checks, server-only draft. No archive access at runtime."""
from collections import defaultdict
from collections.abc import Mapping, Set
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
import json
from types import MappingProxyType

from hjyy.config import ROOT
from .tables import BUILD, TableError, _freeze, unique

PATH = ROOT / 'data/tw_asset_safety.json'
FILE_SHA256 = '3040562d7ec0002c3fe355c8b9fec98437f32148ad3e4d9986c6f82726ab99f2'


def _by_school(pairs):
    result = defaultdict(set)
    for school, no in pairs:
        result[school].add(no)
    return MappingProxyType({key: frozenset(values) for key, values in result.items()})


def read(path):
    """Verify the reviewed file independently of its embedded payload checksum."""
    if path.resolve() != path:
        raise TableError('asset_safety', reason='redirected_file')
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != FILE_SHA256:
        raise TableError('asset_safety', reason='file_checksum')
    data = json.loads(raw, object_pairs_hook=unique)
    if data.get('build') != BUILD:
        raise TableError('asset_safety', reason='build')
    digest = data.pop('sha256', None)
    if sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest() != digest:
        raise TableError('asset_safety', reason='payload_checksum')
    causes = {name: frozenset(values) for name, values in data['views'].items()}
    views = frozenset().union(*causes.values())
    mounts = data['mounts']
    replacements = data['replacements']
    return MappingProxyType(dict(
        causes=MappingProxyType(causes), views=views,
        # Never try to render a dormant dye on an already excluded view at login.
        special=frozenset(tuple(v) for v in data['special'] if v[0] not in views),
        models=frozenset(mounts['models']), saddles=frozenset(mounts['unavailable_saddles']),
        mount_items=frozenset(mounts['unavailable_items']), toys=frozenset(data['toys']),
        missing_paths=_by_school(replacements['missing_paths']),
        missing_models=_by_school(replacements['missing_models']),
        lookups=_freeze(data['lookups']),
    ))


@cache
def load():
    return read(PATH)


@cache
def lookup(name):
    """Indexed projections of the auxiliary binary appearance/interaction tables."""
    return MappingProxyType({int(k): v for k, v in load()['lookups'][name].items()})


# The offline generator imports the same planner and audit helpers. Defer
# reading the policy until a veto is actually used, including on a clean build.
@dataclass(frozen=True, eq=False, slots=True)
class ResourceSet(Set):
    key: str

    def __contains__(self, value):
        return value in load()[self.key]

    def __len__(self):
        return len(load()[self.key])

    def __iter__(self):
        return iter(load()[self.key])

    def intersection(self, other):
        return load()[self.key].intersection(other)

    _from_iterable = staticmethod(frozenset)


@dataclass(frozen=True, eq=False, slots=True)
class SchoolEffects(Mapping):
    key: str

    def __getitem__(self, key):
        return load()[self.key][key]

    def __len__(self):
        return len(load()[self.key])

    def __iter__(self):
        return iter(load()[self.key])
