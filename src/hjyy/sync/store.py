"""Transactional SQLite checkpoints, also used by the opt-in world runtime."""
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3

from .engine import Properties
from .schema import KEY_TYPES, MAX_DEPTH, Rule, View, check_scalar


class Conflict(Exception):
    """A different commit or schema already owns this revision."""


def _pack(value):
    if isinstance(value, dict):
        return {'map': [[_pack(k), _pack(v)] for k, v in value.items()]}
    if isinstance(value, bytes):
        return {'binary': value.hex()}
    if isinstance(value, list):
        return [_pack(v) for v in value]
    if value is not None:
        check_scalar(value)
    return value


def _unpack(value, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError('Too many nested properties')
    if isinstance(value, dict):
        if set(value) == {'binary'} and type(value['binary']) is str:
            return bytes.fromhex(value['binary'])
        if set(value) != {'map'} or type(value['map']) is not list:
            raise ValueError('Invalid checkpoint object')
        result = {}
        for pair in value['map']:
            if type(pair) is not list or len(pair) != 2:
                raise ValueError('Invalid map entry')
            k = _unpack(pair[0], depth + 1)
            if type(k) not in KEY_TYPES or k in result:
                raise ValueError('Invalid or duplicate key in stored state')
            result[k] = _unpack(pair[1], depth + 1)
        return result
    if isinstance(value, list):
        return [_unpack(v, depth + 1) for v in value]
    if value is not None:
        check_scalar(value)
    return value


def _dump(state):
    return json.dumps(_pack(state), separators=(',', ':'), allow_nan=False, ensure_ascii=False)


def _restore(rule, defaults, saved):
    # Restore exactly the saved persistent keys, including absence after a deletion.
    # Retain only ephemeral defaults. Do not resurrect absent dynamic entries.
    if saved is None:
        return None
    if rule.kind is list:
        return [_restore(rule.item, None, element) for element in saved]
    if rule.kind is not dict:
        return saved
    result = {}
    defaults = defaults or {}
    for k, child in defaults.items():
        if not rule.child(k).allows(View.STORE):
            result[k] = child
    for k, child in saved.items():
        result[k] = _restore(rule.child(k), defaults.get(k), child)
    return result


@dataclass(frozen=True, slots=True)
class Receipt:
    entity: bytes
    operation: str
    revision: int
    result: bytes


class Checkpoints:
    """Run on the owning SQLite thread, with a dedicated transaction connection."""
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.db = sqlite3.connect(self.path, isolation_level=None)
        try:
            self.db.executescript('''
                CREATE TABLE IF NOT EXISTS sync_state (
                    entity BLOB PRIMARY KEY NOT NULL, schema_version INTEGER NOT NULL,
                    revision INTEGER NOT NULL, document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sync_results (
                    entity BLOB NOT NULL, operation TEXT NOT NULL, revision INTEGER NOT NULL,
                    result BLOB NOT NULL, delivered INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(entity,operation));
            ''')
        except BaseException:
            self.db.close()
            raise
        return self

    def __exit__(self, *exc):
        self.db.close()

    def load(self, entity: bytes, guid: int, schema: Rule, version: int, defaults: dict,
             *, post_restore=None, migrations=None):
        """Rebuild transient fields on a private copy before the first projection."""
        if type(entity) is not bytes or len(entity) != 12:
            raise ValueError('Expected stable 12-byte entity id')
        row = self.db.execute('SELECT schema_version,revision,document FROM sync_state '
                              'WHERE entity=?', (entity,)).fetchone()
        restored, revision = defaults, 0
        upgrading = row is not None and row[0] != version
        if row is not None:
            if upgrading and (row[0] >= version or not migrations
                              or any(v not in migrations for v in range(row[0], version))):
                raise Conflict('Schema migration required. Stored state left untouched')
            saved = _unpack(json.loads(row[2]))
            for old_version in range(row[0], version):
                migrations[old_version](saved)
            if schema.project(saved, View.STORE) != saved:
                raise ValueError('Unexpected nonpersistent field')
            schema.validate(defaults)
            restored, revision = _restore(schema, defaults, saved), row[1]
        if post_restore is not None:
            # Even a merged checkpoint can still share ephemeral subtrees with defaults.
            restored = deepcopy(restored)
            # A same-version repair can request the same CAS and validation
            # as a schema migration. New characters still start at revision 0.
            if post_restore(restored) is True and row is not None:
                upgrading = True
        state = Properties(guid, schema, version, restored, revision=revision + int(upgrading),
                           entity_id=entity)
        if upgrading:
            # No edits before post_restore and validation have both succeeded. A
            # concurrent commit (including another migration) invalidates our read.
            if self.db.in_transaction:
                raise RuntimeError('Nested migration')
            payload = _dump(state.snapshot(View.STORE))
            self.db.execute('BEGIN IMMEDIATE')
            try:
                changed = self.db.execute('''UPDATE sync_state
                    SET schema_version=?, revision=?, document=?
                    WHERE entity=? AND schema_version=? AND revision=? AND document=?''',
                    (version, state.revision, payload, entity, *row))
                if changed.rowcount != 1:
                    raise Conflict('Stale checkpoint during migration')
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
        return state

    def receipt(self, entity: bytes, operation: str):
        row = self.db.execute('SELECT revision,result FROM sync_results '
                              'WHERE entity=? AND operation=?', (entity, operation)).fetchone()
        return Receipt(entity, operation, *row) if row else None

    def pending(self, entity: bytes):
        rows = self.db.execute('SELECT operation,revision,result FROM sync_results '
                               'WHERE entity=? AND delivered=0 ORDER BY revision,rowid', (entity,))
        return [Receipt(entity, *row) for row in rows]

    def delivered(self, receipt: Receipt):
        self.db.execute('UPDATE sync_results SET delivered=1 WHERE entity=? AND operation=? '
                        'AND revision=? AND result=?', (receipt.entity, receipt.operation,
                                                       receipt.revision, receipt.result))

    def execute(self, entity: bytes, props: Properties, operation: str, change,
                *, on_commit=None) -> Receipt:
        """Call a synchronous, side-effect-free mutation once per durable business key."""
        if type(entity) is not bytes or len(entity) != 12 or not operation:
            raise ValueError('Invalid entity or operation')
        if self.db.in_transaction:
            raise RuntimeError('Nested transaction')
        if not isinstance(operation, str):
            raise ValueError('Expected a business operation key')
        if props.entity_id != entity:
            raise ValueError('Different character bound to these properties')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            existing = self.receipt(entity, operation)
            if existing is not None:
                self.db.commit()
                return existing
            row = self.db.execute('SELECT schema_version,revision FROM sync_state WHERE entity=?',
                                  (entity,)).fetchone()
            if (row or (props.version, 0)) != (props.version, props.revision):
                raise Conflict('Stale in-memory state')

            def commit(version, _previous, revision, projection):
                if on_commit is not None:
                    on_commit(self.db, entity, projection)
                self.db.execute('''INSERT INTO sync_state VALUES (?,?,?,?)
                    ON CONFLICT(entity) DO UPDATE SET revision=excluded.revision,
                    document=excluded.document''', (entity, version, revision, _dump(projection)))
                self.db.execute('''INSERT INTO sync_results(entity,operation,revision,result)
                    VALUES (?,?,?,?)''', (entity, operation, revision, result))
                self.db.commit()

            with props.edit(persist=commit, record_result=True) as draft:
                result = change(draft)
                if type(result) is not bytes:
                    raise ValueError('Expected a binary response')
            return Receipt(entity, operation, props.revision, result)
        except BaseException:
            self.db.rollback()
            raise
