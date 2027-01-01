"""Only the SQLite worker reads or writes character_emails."""
import json

COLUMNS = (
    'eid', 'character_id', 'etype', 'template_no', 'sender', 'sender_npc', 'title',
    'content', 'reward_json', 'is_read', 'is_claimed', 'created_at', 'expire_at',
    'deleted', 'source', 'idempotency_key',
)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS character_emails (
    eid TEXT PRIMARY KEY,
    character_id TEXT NOT NULL,
    etype INTEGER NOT NULL,
    template_no INTEGER NOT NULL DEFAULT 0,
    sender TEXT NOT NULL,
    sender_npc INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    reward_json TEXT,
    is_read INTEGER NOT NULL DEFAULT 0,
    is_claimed INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    expire_at INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_character_emails_owner
    ON character_emails(character_id, etype, deleted, created_at DESC);
CREATE TABLE IF NOT EXISTS scheduled_emails (
    idempotency_key TEXT PRIMARY KEY,
    character_id TEXT NOT NULL,
    due INTEGER NOT NULL,
    prepared TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheduled_emails_due ON scheduled_emails(character_id, due);
'''


def ensure_schema(db):
    db.executescript(SCHEMA)
    if not db.in_transaction:
        db.commit()


def deliver_due(db, owner, now, insert):
    """Promote only due letters. A later arrival gets a fresh inbox rowid."""
    args = (owner, now)
    select = 'SELECT prepared FROM scheduled_emails WHERE character_id=? AND due<=? ORDER BY due, rowid'
    if not db.execute(select + ' LIMIT 1', args).fetchone():
        return
    db.execute('SAVEPOINT due_letters')
    try:
        for (raw,) in db.execute(select, args).fetchall():
            insert(db, json.loads(raw))
        db.execute('DELETE FROM scheduled_emails WHERE character_id=? AND due<=?', args)
    except BaseException:
        db.execute('ROLLBACK TO due_letters')
        raise
    finally:
        db.execute('RELEASE due_letters')


def _begin(db):
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')


def _finish(db, *, failed=False):
    if db.in_transaction:
        if failed:
            db.rollback()
        else:
            db.commit()


def _row_dict(row):
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    keys = row.keys() if hasattr(row, 'keys') else COLUMNS
    return {k: row[k] for k in keys}


def _clean_ids(eids, limit=50):
    if eids is None or isinstance(eids, (str, bytes)):
        return []
    return list(dict.fromkeys(e for e in eids if type(e) is str and e))[:limit]


def _placeholders(values):
    return ','.join('?' for _ in values)


def reward_of(row):
    raw = row.get('reward_json') if isinstance(row, dict) else row['reward_json']
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    result = {}
    exp = data.get('exp', 0)
    if type(exp) is int and exp > 0:
        result['exp'] = exp
    for field in ('tokens', 'stuffs', 'dir_character_exps'):
        raw_pairs = data.get(field) or ()
        pairs = {}
        if isinstance(raw_pairs, dict):
            raw_pairs = list(raw_pairs.items())
        if isinstance(raw_pairs, (list, tuple)):
            for pair in raw_pairs:
                if (isinstance(pair, (list, tuple)) and len(pair) == 2
                        and type(pair[0]) is int and type(pair[1]) is int and pair[1] > 0):
                    pairs[pair[0]] = pairs.get(pair[0], 0) + pair[1]
        if pairs:
            result[field] = [[k, pairs[k]] for k in sorted(pairs)]
    return result or None


def insert_email(db, *, eid, character_id, etype, template_no=0, sender='', sender_npc=8007,
                 title='', content='', reward_json=None, is_read=0, is_claimed=0,
                 created_at=0, expire_at=-1, source='', idempotency_key=None):
    """Insert one row; return (row_dict, created_bool). Never rewrites on idempotency hit."""
    _begin(db)
    try:
        if idempotency_key is not None:
            existing = db.execute(
                'SELECT * FROM character_emails WHERE idempotency_key=?',
                (idempotency_key,)).fetchone()
            if existing is not None:
                _finish(db)
                return _row_dict(existing), False
        db.execute('''INSERT INTO character_emails
            (eid, character_id, etype, template_no, sender, sender_npc, title, content,
             reward_json, is_read, is_claimed, created_at, expire_at, deleted, source, idempotency_key)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)''',
            (eid, character_id, etype, template_no, sender, sender_npc, title, content,
             reward_json, int(bool(is_read)), int(bool(is_claimed)),
             created_at, expire_at, source, idempotency_key))
        row = db.execute('SELECT * FROM character_emails WHERE eid=?', (eid,)).fetchone()
        _finish(db)
        return _row_dict(row), True
    except BaseException:
        _finish(db, failed=True)
        raise


def get_email(db, character_id, eid):
    if type(eid) is not str or not eid or type(character_id) is not str:
        return None
    row = db.execute('SELECT * FROM character_emails WHERE eid=? AND character_id=?',
                     (eid, character_id)).fetchone()
    return _row_dict(row)


def _live_clause(now):
    return '(deleted=0 AND (expire_at<=0 OR expire_at>?))'


def list_emails(db, character_id, etype, now, *, offset=0, limit=50):
    """Newest-first inbox page. Deleted and expired rows never leave SQLite."""
    offset = max(0, int(offset))
    limit = max(0, min(int(limit), 50))
    if limit == 0:
        return []
    rows = db.execute(f'''SELECT * FROM character_emails
        WHERE character_id=? AND etype=? AND {_live_clause(now)}
        ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?''',
        (character_id, etype, now, limit, offset)).fetchall()
    return [_row_dict(r) for r in rows]


def count_unread(db, character_id, etype, now):
    row = db.execute(f'''SELECT COUNT(*) FROM character_emails
        WHERE character_id=? AND etype=? AND is_read=0 AND {_live_clause(now)}''',
        (character_id, etype, now)).fetchone()
    return int(row[0])


def unread_counts(db, character_id, now, etypes=(1, 2, 3)):
    return {int(et): count_unread(db, character_id, int(et), now) for et in etypes}


def find_by_eids(db, character_id, etype, eids, now=None):
    ids = _clean_ids(eids, limit=10000)
    if not ids:
        return {}
    live = '' if now is None else f' AND {_live_clause(now)}'
    args = [character_id, etype, *ids] + ([now] if now is not None else [])
    rows = db.execute(f'''SELECT * FROM character_emails
        WHERE character_id=? AND etype=? AND eid IN ({_placeholders(ids)}){live}''', args).fetchall()
    return {r['eid']: _row_dict(r) for r in rows}


def owned_ids(db, character_id, eids):
    ids = _clean_ids(eids, limit=10000)
    if not ids:
        return set()
    rows = db.execute(f'''SELECT eid FROM character_emails
        WHERE character_id=? AND eid IN ({_placeholders(ids)})''',
        [character_id, *ids]).fetchall()
    return {r[0] for r in rows}


def mark_read(db, character_id, etype, eids, now):
    """Mark owned, live eids read; False only if an eid belongs to someone else."""
    ids = _clean_ids(eids, limit=10000)
    if not ids:
        return True
    owned = owned_ids(db, character_id, ids)
    if any(e not in owned for e in ids):
        return False
    live_rows = find_by_eids(db, character_id, etype, ids, now)
    targets = [e for e in ids if e in live_rows]
    if not targets:
        return True
    _begin(db)
    try:
        db.execute(f'''UPDATE character_emails SET is_read=1
            WHERE character_id=? AND eid IN ({_placeholders(targets)})''',
            [character_id, *targets])
        _finish(db)
        return True
    except BaseException:
        _finish(db, failed=True)
        raise


def mark_claimed(db, character_id, eid, etype, now):
    """Atomic is_claimed 0->1 on a single row; True iff this call flipped it."""
    _begin(db)
    try:
        cur = db.execute('''UPDATE character_emails SET is_claimed=1, is_read=1
            WHERE eid=? AND character_id=? AND etype=? AND is_claimed=0 AND deleted=0
              AND (expire_at<=0 OR expire_at>?)''',
            (eid, character_id, etype, now))
        ok = cur.rowcount == 1
        _finish(db)
        return ok
    except BaseException:
        _finish(db, failed=True)
        raise


def claim_in_transaction(db, character_id, eid, etype, now):
    """Execute on the open Checkpoints transaction connection (no BEGIN/COMMIT)."""
    cur = db.execute('''UPDATE character_emails SET is_claimed=1, is_read=1
        WHERE eid=? AND character_id=? AND etype=? AND is_claimed=0 AND deleted=0
          AND (expire_at<=0 OR expire_at>?)''',
        (eid, character_id, etype, now))
    if cur.rowcount != 1:
        raise RuntimeError('email claim state changed')


def delete_emails(db, character_id, etype, eids, now):
    """Soft-delete deletable mails. Returns (status, deleted_eids, unread_count).

    status: 0 ok, 16002 eid invalid, 16009 has unclaimed attachment, 16006 invalid batch.
    """
    ids = _clean_ids(eids)
    if not ids:
        return 16006, [], count_unread(db, character_id, etype, now)
    owned = owned_ids(db, character_id, ids)
    if any(e not in owned for e in ids):
        return 16002, [], count_unread(db, character_id, etype, now)
    rows = find_by_eids(db, character_id, etype, ids)
    targets = []
    blocked = False
    for e in ids:
        row = rows.get(e)
        if row is None or row['deleted'] or (0 < row['expire_at'] <= now):
            continue
        if row['reward_json'] and not row['is_claimed']:
            blocked = True
            break
        targets.append(e)
    # All-or-nothing batch: on e_c=16009 the TW client keeps its local cache, so the
    # server must not delete a subset behind the client's back.
    if blocked:
        return 16009, [], count_unread(db, character_id, etype, now)
    _begin(db)
    try:
        if targets:
            db.execute(f'''UPDATE character_emails SET deleted=1
                WHERE character_id=? AND eid IN ({_placeholders(targets)})''',
                [character_id, *targets])
        _finish(db)
    except BaseException:
        _finish(db, failed=True)
        raise
    code = 16009 if blocked else 0
    return code, targets, count_unread(db, character_id, etype, now)


def cleanup_expired(db, character_id, now):
    """Soft-delete expired mails for one owner. Returns number cleaned."""
    _begin(db)
    try:
        cur = db.execute('''UPDATE character_emails SET deleted=1
            WHERE character_id=? AND deleted=0 AND expire_at>0 AND expire_at<=?''',
            (character_id, now))
        count = cur.rowcount
        _finish(db)
        return count
    except BaseException:
        _finish(db, failed=True)
        raise


def count_live(db, character_id, etype, now):
    row = db.execute(f'''SELECT COUNT(*) FROM character_emails
        WHERE character_id=? AND etype=? AND {_live_clause(now)}''',
        (character_id, etype, now)).fetchone()
    return int(row[0])


def admin_list(db, character_id, *, etype=None, include_deleted=False, now=0,
               limit=50, offset=0):
    clauses = ['character_id=?']
    args = [character_id]
    if etype is not None:
        clauses.append('etype=?')
        args.append(etype)
    if not include_deleted:
        clauses.append('deleted=0')
        clauses.append('(expire_at<=0 OR expire_at>?)')
        args.append(now)
    limit = max(1, min(int(limit), 300))
    offset = max(0, int(offset))
    args.extend([limit, offset])
    rows = db.execute(f'''SELECT * FROM character_emails
        WHERE {' AND '.join(clauses)}
        ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?''', args).fetchall()
    return [_row_dict(r) for r in rows]
