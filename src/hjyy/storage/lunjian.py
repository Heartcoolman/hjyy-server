"""Companion checkpoint inside the first duelist's existing SQLite transaction.

Both sides have durable queue/entry checkpoints. Never recreate a missing
character, accept a stale revision or commit this connection independently.
"""
from hjyy.sync.store import Conflict, Receipt, _dump


def save_opponent(db, draft, operation, change):
    if not db.in_transaction:
        raise RuntimeError('Missing duel transaction')
    entity = draft.entity_id

    def save(version, previous, revision, projection):
        changed = db.execute('''UPDATE sync_state SET revision=?, document=?
            WHERE entity=? AND schema_version=? AND revision=? AND EXISTS
            (SELECT 1 FROM avatars WHERE id=? AND remove_ts=0)''',
                             (revision, _dump(projection), entity, version, previous, entity))
        if changed.rowcount != 1:
            raise Conflict('Stale duelist checkpoint')
        db.execute('''INSERT INTO sync_results(entity,operation,revision,result)
                      VALUES (?,?,?,?)''', (entity, operation, revision, result))

    with draft.edit(persist=save, record_result=True) as data:
        result = change(data)
    return Receipt(entity, operation, draft.revision, result)
