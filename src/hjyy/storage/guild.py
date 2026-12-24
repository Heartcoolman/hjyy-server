"""Authoritative guild membership. server-only draft.

The primary key on ``guild_members.pid`` is the one-guild-per-character
constraint. Main control runs ``SCHEMA`` from ``Database.open`` next to
``email_store.SCHEMA``.

Functions take an open connection, never commit, and read columns by position:
they run both on the SQLite worker (``db.chat(atomic, ...)``) and inside a
checkpoint ``extra_commit``. Do not add ``with db:`` here.
"""

SCHEMA = '''
CREATE TABLE IF NOT EXISTS guilds (
    gid BLOB PRIMARY KEY CHECK(length(gid) = 12),
    hostnum INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    name TEXT NOT NULL,
    intro TEXT NOT NULL,
    gid_force INTEGER NOT NULL,
    level INTEGER NOT NULL,
    founder BLOB NOT NULL,
    leader BLOB NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE(hostnum, name),
    UNIQUE(hostnum, seq)
);
CREATE TABLE IF NOT EXISTS guild_counters (
    hostnum INTEGER PRIMARY KEY,
    last_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS guild_members (
    pid BLOB PRIMARY KEY CHECK(length(pid) = 12),
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    title INTEGER NOT NULL,
    joined_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_guild_members_gid ON guild_members(gid);
CREATE TABLE IF NOT EXISTS guild_applications (
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    pid BLOB NOT NULL CHECK(length(pid) = 12),
    created_at INTEGER NOT NULL,
    PRIMARY KEY (gid, pid)
);
CREATE TABLE IF NOT EXISTS guild_invites (
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    pid BLOB NOT NULL CHECK(length(pid) = 12),
    inviter BLOB NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (gid, pid)
);
CREATE TABLE IF NOT EXISTS guild_departures (
    pid BLOB PRIMARY KEY CHECK(length(pid) = 12),
    quit_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS guild_assets (
    gid BLOB PRIMARY KEY REFERENCES guilds(gid) ON DELETE CASCADE,
    found INTEGER NOT NULL DEFAULT 0 CHECK(found >= 0),
    prosperity INTEGER NOT NULL DEFAULT 0 CHECK(prosperity >= 0),
    xiulian_score INTEGER NOT NULL DEFAULT 0 CHECK(xiulian_score >= 0)
);
'''

GUILD_COLUMNS = ('gid', 'hostnum', 'seq', 'name', 'intro', 'gid_force', 'level',
                 'founder', 'leader', 'created_at')
_GUILD_SELECT = ','.join(GUILD_COLUMNS)


def atomic(db, operation, *args):
    """Run operation in one immediate transaction. Any exception rolls it back."""
    if db.in_transaction:
        return operation(db, *args)
    db.execute('BEGIN IMMEDIATE')
    try:
        result = operation(db, *args)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return result


def _guild(row):
    return None if row is None else {name: row[i] for i, name in enumerate(GUILD_COLUMNS)}


def guild(db, gid):
    return _guild(db.execute(f'SELECT {_GUILD_SELECT} FROM guilds WHERE gid=?',
                             (gid,)).fetchone())


def guilds(db, hostnum, gid_force=None):
    sql = f'SELECT {_GUILD_SELECT} FROM guilds WHERE hostnum=?'
    args = [hostnum]
    if gid_force is not None:
        sql += ' AND gid_force=?'
        args.append(gid_force)
    return [_guild(row) for row in db.execute(sql + ' ORDER BY seq', args)]


def name_taken(db, hostnum, name):
    return db.execute('SELECT 1 FROM guilds WHERE hostnum=? AND name=?',
                      (hostnum, name)).fetchone() is not None


def next_seq(db, hostnum):
    row = db.execute('SELECT last_seq FROM guild_counters WHERE hostnum=?',
                     (hostnum,)).fetchone()
    return (row[0] if row else 0) + 1


def insert_guild(db, record):
    db.execute(f'INSERT INTO guilds ({_GUILD_SELECT}) VALUES '
               f'({",".join("?" * len(GUILD_COLUMNS))})',
               tuple(record[name] for name in GUILD_COLUMNS))
    db.execute('INSERT INTO guild_counters(hostnum,last_seq) VALUES(?,?) '
               'ON CONFLICT(hostnum) DO UPDATE SET last_seq=MAX(last_seq,excluded.last_seq)',
               (record['hostnum'], record['seq']))


def delete_guild(db, gid):
    for table in ('guild_members', 'guild_applications', 'guild_invites', 'guild_assets',
                  'guilds'):
        db.execute(f'DELETE FROM {table} WHERE gid=?', (gid,))


def assets(db, gid):
    """(found 帮派资金, prosperity 繁荣度, xiulian_score 修炼值)."""
    row = db.execute('SELECT found,prosperity,xiulian_score FROM guild_assets WHERE gid=?',
                     (gid,)).fetchone()
    return (0, 0, 0) if row is None else (row[0], row[1], row[2])


def add_assets(db, gid, found, prosperity, score, limit):
    """add_found: a treasury above the limit gains nothing, else it stops at it."""
    old = assets(db, gid)
    db.execute('INSERT OR REPLACE INTO guild_assets(gid,found,prosperity,xiulian_score) '
               'VALUES(?,?,?,?)',
               (gid, old[0] if old[0] > limit else min(limit, old[0] + found),
                old[1] + prosperity, old[2] + score))


def force_counts(db, hostnum):
    return {row[0]: row[1] for row in db.execute(
        'SELECT gid_force,COUNT(*) FROM guilds WHERE hostnum=? GROUP BY gid_force',
        (hostnum,))}


def membership(db, pid):
    """(gid, title, joined_at) or None."""
    row = db.execute('SELECT gid,title,joined_at FROM guild_members WHERE pid=?',
                     (pid,)).fetchone()
    return None if row is None else (row[0], row[1], row[2])


def add_member(db, gid, pid, title, now):
    """A second guild for the same pid raises sqlite3.IntegrityError."""
    db.execute('INSERT INTO guild_members(pid,gid,title,joined_at) VALUES(?,?,?,?)',
               (pid, gid, title, now))


def remove_member(db, pid):
    db.execute('DELETE FROM guild_invites WHERE inviter=?', (pid,))
    db.execute('DELETE FROM guild_members WHERE pid=?', (pid,))


def set_title(db, pid, title):
    db.execute('UPDATE guild_members SET title=? WHERE pid=?', (title, pid))


def members(db, gid):
    """Member rows joined with the character, ordered by join time."""
    names = ('pid', 'title', 'joined_at', 'nickname', 'level', 'school', 'hostnum')
    return [{name: row[i] for i, name in enumerate(names)} for row in db.execute(
        'SELECT m.pid,m.title,m.joined_at,a.nickname,a.level,a.school,a.server_id '
        'FROM guild_members m JOIN avatars a ON a.id=m.pid '
        'WHERE m.gid=? ORDER BY m.joined_at,m.pid', (gid,))]


def member_ids(db, gid):
    return [row[0] for row in db.execute(
        'SELECT pid FROM guild_members WHERE gid=? ORDER BY joined_at,pid', (gid,))]


def title_count(db, gid, title):
    return db.execute('SELECT COUNT(*) FROM guild_members WHERE gid=? AND title=?',
                      (gid, title)).fetchone()[0]


def member_count(db, gid):
    return db.execute('SELECT COUNT(*) FROM guild_members WHERE gid=?',
                      (gid,)).fetchone()[0]


def profile(db, pid):
    row = db.execute('SELECT nickname,level,school,server_id FROM avatars '
                     'WHERE id=? AND remove_ts=0', (pid,)).fetchone()
    return None if row is None else dict(nickname=row[0], level=row[1], school=row[2],
                                         hostnum=row[3])


def applications(db, gid):
    names = ('pid', 'created_at', 'nickname', 'level', 'school', 'hostnum')
    return [{name: row[i] for i, name in enumerate(names)} for row in db.execute(
        'SELECT q.pid,q.created_at,a.nickname,a.level,a.school,a.server_id '
        'FROM guild_applications q JOIN avatars a ON a.id=q.pid '
        'WHERE q.gid=? ORDER BY q.created_at,q.pid', (gid,))]


def requests_of(db, pid):
    """{gid: applied_at} of one character."""
    return {row[0]: row[1] for row in db.execute(
        'SELECT gid,created_at FROM guild_applications WHERE pid=?', (pid,))}


def applied(db, gid, pid):
    return db.execute('SELECT 1 FROM guild_applications WHERE gid=? AND pid=?',
                      (gid, pid)).fetchone() is not None


def add_application(db, gid, pid, now, limit):
    """Keep the newest ``limit`` requests of one guild."""
    db.execute('INSERT OR REPLACE INTO guild_applications(gid,pid,created_at) VALUES(?,?,?)',
               (gid, pid, now))
    db.execute('DELETE FROM guild_applications WHERE gid=? AND pid NOT IN ('
               'SELECT pid FROM guild_applications WHERE gid=? '
               'ORDER BY created_at DESC,rowid DESC LIMIT ?)', (gid, gid, limit))


def remove_application(db, gid, pid):
    return db.execute('DELETE FROM guild_applications WHERE gid=? AND pid=?',
                      (gid, pid)).rowcount > 0


def clear_requests(db, pid):
    """A character that joins a guild has no pending request or invite left."""
    db.execute('DELETE FROM guild_applications WHERE pid=?', (pid,))
    db.execute('DELETE FROM guild_invites WHERE pid=?', (pid,))


def add_invite(db, gid, pid, inviter, now):
    db.execute('INSERT OR REPLACE INTO guild_invites(gid,pid,inviter,created_at) '
               'VALUES(?,?,?,?)', (gid, pid, inviter, now))


def take_invite(db, gid, pid):
    """Return the inviter and consume the invite, or None."""
    row = db.execute('SELECT inviter FROM guild_invites WHERE gid=? AND pid=?',
                     (gid, pid)).fetchone()
    if row is None:
        return None
    db.execute('DELETE FROM guild_invites WHERE gid=? AND pid=?', (gid, pid))
    return row[0]


def departed(db, pid, now):
    db.execute('INSERT INTO guild_departures(pid,quit_at) VALUES(?,?) '
               'ON CONFLICT(pid) DO UPDATE SET quit_at=excluded.quit_at', (pid, now))


def quit_at(db, pid):
    row = db.execute('SELECT quit_at FROM guild_departures WHERE pid=?', (pid,)).fetchone()
    return row[0] if row else 0
