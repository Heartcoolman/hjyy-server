"""Versioned local JSON tables. A candidate must pass all checks before publication."""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping

from hjyy.config import ROOT
from .movement import Limits, MoveError
from .preview import load_models

BUILD = '63.1.1.79'
DEFAULT_TABLES = ROOT / 'data/world.json'
NAME = re.compile(r'[a-z][a-z0-9_]{0,63}')


class TableError(ValueError):
    def __init__(self, table, key=None, field=None, reason='missing'):
        self.table, self.key, self.field, self.reason = table, key, field, reason
        super().__init__(f'{reason}: {table} row {key} field {field}')


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise TableError('json', reason='duplicate_key')
        result[key] = value
    return result


def _number(n):
    return type(n) in (int, float) and -3.4e38 <= n <= 3.4e38


def positive(n):
    return type(n) is int and 0 < n < 2**31


def position(v):
    return type(v) is tuple and len(v) == 3 and all(map(_number, v))


def _freeze(value, depth=0):
    if depth > 24:
        raise TableError('json', reason='too_deep')
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v, depth+1) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v, depth+1) for v in value)
    if type(value) is float and not math.isfinite(value):
        raise TableError('json', reason='not_finite')
    if type(value) is int and not -(1 << 63) <= value < 1 << 63:
        raise TableError('json', reason='integer_range')
    return value


_CHECKS = {
    'scenes': dict(spawn=position, yaw=_number, enter=_number, leave=_number),
    'npcs': dict(kind=lambda k: k == 'Npc'),
    'placements': dict(scene=positive, serial=positive, npc=positive, position=position,
                       yaw=_number, source=lambda s: s in ('server', 'client'),
                       active=lambda v: type(v) is bool),
    'items': dict(max_stack=positive),
}
_OPTIONAL = {
    'world_chat': dict(minimum_level=lambda n: positive(n) and n <= 255, channel=positive,
                       test_only=lambda v: v is True),
    'actions': dict(stamina=positive, test_only=lambda v: v is True),
    'visits': dict(home=positive, test_only=lambda v: v is True),
    'movement': dict(minimum=position, maximum=position, max_speed=_number,
                     burst=_number, test_only=lambda v: v is True),
    'markers': dict(scene=positive, position=position, yaw=_number, test_only=lambda v: v is True,
                    name=lambda v: type(v) is str and NAME.fullmatch(v) and v != 'home'),
}


@dataclass(frozen=True, slots=True)
class Tables:
    rows: Mapping
    schools: Mapping

    @classmethod
    def load(cls, path: Path = DEFAULT_TABLES, *, school_path=None):
        data = json.loads(Path(path).read_text(encoding='utf8'), object_pairs_hook=unique)
        return cls.from_document(data, school_path=school_path)

    @classmethod
    def from_document(cls, data, *, school_path=None):
        if not isinstance(data, dict) or data.get('build') != BUILD:
            raise TableError('json', reason='build')
        raw = data.get('tables')
        if not isinstance(raw, dict) or not raw.keys() >= _CHECKS.keys():
            raise TableError('json', reason='required_tables')
        tables = {}
        for name, entries in raw.items():
            if not NAME.fullmatch(name) or not isinstance(entries, list):
                raise TableError('json', reason='table_format')
            table = {}
            for entry in entries:
                if not isinstance(entry, dict) or not positive(entry.get('id')):
                    raise TableError(name, field='id', reason='invalid')
                row = _freeze(entry)
                key = row['id']
                if key in table:
                    raise TableError(name, key, 'id', 'duplicate')
                for field, check in _CHECKS.get(name, _OPTIONAL.get(name, {})).items():
                    if field not in row or not check(row[field]):
                        raise TableError(name, key, field, 'invalid')
                table[key] = row
            tables[name] = MappingProxyType(table)
        catalog = cls(MappingProxyType(tables),
                      load_models(school_path or ROOT / 'data/tw_school_models.json'))
        for row in tables['scenes'].values():
            if not 0 < row['enter'] < row['leave']:
                raise TableError('scenes', row['id'], 'leave', 'radius_order')
        policies = {}
        for row in tables.get('movement', {}).values():
            scene = catalog.get('scenes', row['id'])
            limits = Limits.from_row(row)
            if any(lo >= hi for lo, hi in zip(limits.minimum, limits.maximum)):
                raise TableError('movement', row['id'], 'minimum', 'inverted_bounds')
            if not 0 < limits.burst <= limits.max_speed:
                raise TableError('movement', row['id'], 'burst', 'invalid_movement_limit')
            try:
                limits.destination(scene['spawn'], scene['yaw'])
            except MoveError as exc:
                raise TableError('scenes', row['id'], 'spawn', str(exc)) from exc
            policies[row['id']] = limits
        for key in tables.get('actions', {}):
            if key not in policies:
                raise TableError('actions', key, 'id', 'missing_movement_policy')
        for row in tables.get('visits', {}).values():
            source, dest = row['home'], row['id']
            if (source == dest or source not in policies or dest not in policies
                    or catalog.get('scenes', dest).get('test_only') is not True):
                raise TableError('visits', dest, 'home', 'invalid_route')
            a, b = policies[source], policies[dest]
            # The current explicit position format carries no verified scene
            # nonce. Only disjoint horizontal areas let us reject prior samples
            # even if the client omits height.
            if not any(a.maximum[i] < b.minimum[i] or b.maximum[i] < a.minimum[i]
                       for i in (0, 2)):
                raise TableError('visits', dest, 'home', 'overlapping_areas')
        markers = set()
        for row in tables.get('markers', {}).values():
            catalog.get('scenes', row['scene'])
            if row['scene'] in policies:
                try:
                    policies[row['scene']].destination(row['position'], row['yaw'])
                except MoveError as exc:
                    raise TableError('markers', row['id'], 'position', str(exc)) from exc
            key = row['scene'], row['name']
            if key in markers:
                raise TableError('markers', row['id'], 'name', 'duplicate')
            markers.add(key)
        serials = set()
        for row in tables['placements'].values():
            catalog.get('scenes', row['scene'])
            catalog.get('npcs', row['npc'])
            key = row['scene'], row['serial']
            if key in serials:
                raise TableError('placements', row['id'], 'serial', 'duplicate')
            serials.add(key)
            if row['source'] != 'server' and row['active']:
                raise TableError('placements', row['id'], 'source', 'client_owned')
        return catalog

    def get(self, name, key):
        if not positive(key) or name not in self.rows or key not in self.rows[name]:
            raise TableError(name, key if positive(key) else None)
        return self.rows[name][key]

    def placements(self, scene):
        self.get('scenes', scene)
        return tuple(v for v in self.rows['placements'].values()
                     if v['scene'] == scene and v['source'] == 'server' and v['active'])

    def marker(self, scene, name):
        row = self.get('scenes', scene)
        if name == 'home':
            return row['spawn'], row['yaw']
        for point in self.rows.get('markers', {}).values():
            if point['scene'] == scene and point['name'] == name:
                return point['position'], point['yaw']
        raise TableError('markers', field='name')
