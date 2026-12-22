"""Private conversations. Every operation runs on the existing SQLite worker."""
from hjyy.services.chat_contract import (
    FRIENDS, FRIEND_OK, BLACKLIST_FULL, NOT_BLOCKED, ALREADY_BLOCKED, PAGE_SIZE,
)


def profiles(db, host, ids):
    # CommonPopPlayerInfo._query_player_info_callback:1046 and friend_util:264.
    # Never fetch account, position, appearance, balances or inventory here.
    rows = {}
    for pid in ids:
        row = db.execute('''SELECT nickname,level,school,body_type,server_id AS server_hostnum
                            FROM avatars WHERE id=? AND server_id=? AND remove_ts=0''',
                         (pid, host)).fetchone()
        if row:
            rows[pid] = dict(row)
    return rows


def snapshot(db, pid):
    blocked = [r[0] for r in db.execute(
        'SELECT peer FROM chat_contacts WHERE owner=? AND blocked=1', (pid,))]
    recent = [r[0] for r in db.execute('''SELECT peer FROM chat_contacts
        WHERE owner=? AND recent>0 AND blocked=0 ORDER BY recent DESC LIMIT ?''',
        (pid, FRIENDS['contact_limit']))]
    unread = dict(db.execute('''SELECT sender,count(*) FROM chat_messages
        WHERE target=? AND unread=1 GROUP BY sender''', (pid,)))
    return blocked, recent[::-1], unread


def _touch(db, pid, peer):
    db.execute('''INSERT INTO chat_contacts(owner,peer,recent)
        VALUES(?,?,(SELECT coalesce(max(recent),0)+1 FROM chat_contacts WHERE owner=?))
        ON CONFLICT(owner,peer) DO UPDATE SET recent=excluded.recent''', (pid, peer, pid))


def contact(db, host, pid, peer, block):
    if pid == peer or not profiles(db, host, (peer,)):
        return None
    with db:
        if block is None:
            _touch(db, pid, peer)
            return FRIEND_OK
        blocked = [r[0] for r in db.execute(
            'SELECT peer FROM chat_contacts WHERE owner=? AND blocked=1', (pid,))]
        if block and len(blocked) >= FRIENDS['blacklist_limit']:
            return BLACKLIST_FULL
        if block == (peer in blocked):
            return ALREADY_BLOCKED if block else NOT_BLOCKED
        db.execute('''INSERT INTO chat_contacts(owner,peer,blocked) VALUES(?,?,?)
            ON CONFLICT(owner,peer) DO UPDATE SET blocked=excluded.blocked''', (pid, peer, block))
        return FRIEND_OK


def post(db, host, message, key, now_ms, offline):
    sender, target = message.sender, message.target
    pid, peer = sender.pid, target.pid
    with db:
        db.execute('BEGIN IMMEDIATE')
        if len(profiles(db, host, (pid, peer))) != 2:
            return 'unknown_target'
        if db.execute('''SELECT 1 FROM chat_contacts WHERE blocked=1 AND
            ((owner=? AND peer=?) OR (owner=? AND peer=?))''', (pid, peer, peer, pid)).fetchone():
            return 'blocked'
        if key is not None and db.execute(
                'SELECT 1 FROM chat_messages WHERE sender=? AND request_key=?', (pid, key)).fetchone():
            return 'duplicate'
        # friends[1] HD/bin_table/index125#40. This world has no confirmed friendships.
        if sender.level < FRIENDS['stranger_send_message_lv_limit']:
            return 'level_required'
        cooldown = FRIENDS['outline_send_message_cd' if offline else 'stranger_send_message_cd']
        last = db.execute('''SELECT sent_ms FROM chat_messages
            WHERE sender=? AND target=? ORDER BY seq DESC LIMIT 1''', (pid, peer)).fetchone()
        if last and now_ms < last[0] + 1000 * cooldown:
            return 'rate_limited'
        db.execute('''INSERT INTO chat_messages(sender,target,sent_ms,request_key,nickname,
            level,school,body_type,to_name,body) VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (pid, peer, now_ms, key, sender.nickname, sender.level, sender.school,
             sender.body_type, target.nickname, message.text))
        _touch(db, pid, peer)
        _touch(db, peer, pid)
        return 'ok'


def history(db, pid, peer, page):
    if page > (2**63 - 1) // PAGE_SIZE:
        return []
    rows = db.execute('''SELECT * FROM chat_messages WHERE
        (sender=? AND target=?) OR (sender=? AND target=?)
        ORDER BY seq DESC LIMIT ? OFFSET ?''', (pid, peer, peer, pid, PAGE_SIZE, page * PAGE_SIZE))
    return list(rows)[::-1]


def read(db, pid, peer, count):
    with db:
        db.execute('''UPDATE chat_messages SET unread=0 WHERE seq IN (
            SELECT seq FROM chat_messages WHERE target=? AND sender=? AND unread=1
            ORDER BY seq LIMIT ?)''', (pid, peer, count))
