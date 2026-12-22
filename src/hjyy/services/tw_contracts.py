"""Pinned, read-only client declarations. No evaluation of client expressions."""
from functools import cache
from hashlib import sha256
import json

from hjyy.config import ROOT
from .tables import BUILD, TableError, _freeze, unique

EXPORT = ROOT.parent / 'hjyy-server-research' / 'exported_tw_data'
M2DE = EXPORT / 'm2de_supplement'


@cache
def research_lock():
    path = ROOT / 'data/tw_m2.json'
    if path.resolve() != path:
        raise TableError('tw_m2', reason='redirected_lock')
    doc = json.loads(path.read_bytes(), object_pairs_hook=unique)
    if doc.get('build') != BUILD or len(doc.get('tables', {})) != 23:
        raise TableError('tw_m2', reason='invalid_lock')
    return _freeze(doc)


def read_reviewed(name):
    file = EXPORT / name
    if name == 'tables' or name not in research_lock() or file.resolve() != file:
        raise TableError(name, reason='unexpected_contract')
    raw = file.read_bytes()
    if sha256(raw).hexdigest() != research_lock()[name]:
        raise TableError(name, reason='file_checksum')
    doc = json.loads(raw, object_pairs_hook=unique)
    if doc.get('build') != BUILD:
        raise TableError(name, reason='build')
    return doc


@cache
def sync_events():
    doc = read_reviewed('tw_sync_events.json')
    rows = doc['events']
    if (doc['base'] != 0 or doc['count'] != len(rows) or len(rows) != 190
            or len({row['event'] for row in rows}) != len(rows)
            or len(doc['by_name']) != len(rows)
            or any(row['id'] != index or doc['by_name'].get(row['name']) != row
                   for index, row in enumerate(rows))):
        raise TableError('tw_sync_events', reason='event_index')
    return _freeze(doc['by_name'])


def sync_event(name: str) -> int:
    return sync_events()[name]['id']


@cache
def property_schema():
    doc = read_reviewed('tw_property_schema_full.json')
    modules = doc['modules']
    classes = [c for m in modules.values() for c in m['classes']]
    props = [p for c in classes for p in c['properties']]
    totals = (len(modules), len(classes), len(props), sum(p['flag_mask'] is None for p in props))
    stats = doc['stats']
    if (totals != (671, 1292, 7297, 8)
            or totals != tuple(stats[k] for k in ('scanned_modules', 'total_classes',
                                                  'total_properties', 'unresolved_flag_count'))
            or stats['root_entity_counts'] != {
                k: r['property_count'] for k, r in doc['root_entities'].items()}):
        raise TableError('tw_property_schema_full', reason='declarations')
    # Monster and BattleNpc each declare buffs_data twice. The final binding
    # is the exported property. The counts above include both declarations.
    for name, root in doc['root_entities'].items():
        declarations = next(c['properties'] for c in modules[root['module']]['classes']
                            if c['name'] == 'Properties')
        if (len(declarations) != root['property_count']
                or root['properties'] != {p['name']: p for p in declarations}):
            raise TableError(name, reason='root_properties')
    return _freeze(doc)
