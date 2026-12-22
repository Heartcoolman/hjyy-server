"""Private conversations. Every operation runs on the existing SQLite worker."""
from hjyy.services.chat_contract import FRIENDS, PAGE_SIZE
from .friends import are_friends, pending, profiles


def _recent(db, pid):
    rows = db.execute('''SELECT peer FROM chat_contacts
        WHERE owner=? AND recent>0 AND blocked=0 ORDER BY recent DESC LIMIT ?''',
        (pid, FRIENDS['contact_limit']))
    return [r[0] for r in rows][::-1]


def recent_profiles(db, host, pid):
    return profiles(db, host, _recent(db, pid))


def snapshot(db, pid):
    blocked = [r[0] for r in db.execute(
        'SELECT peer FROM chat_contacts WHERE owner=? AND blocked=1', (pid,))]
    unread = dict(db.execute('''SELECT sender,count(*) FROM chat_messages
        WHERE target=? AND unread=1 GROUP BY sender''', (pid,)))
    return blocked, _recent(db, pid), unread, pending(db, pid)


def _touch(db, pid, peer):
    db.execute('''INSERT INTO chat_contacts(owner,peer,recent)
        VALUES(?,?,(SELECT coalesce(max(recent),0)+1 FROM chat_contacts WHERE owner=?))
        ON CONFLICT(owner,peer) DO UPDATE SET recent=excluded.recent''', (pid, peer, pid))


def remember(db, host, pid, peer):
    base = profiles(db, host, (peer,)).get(peer)
    if pid == peer or not base:
        return None
    with db:
        _touch(db, pid, peer)
        return base


def post(db, host, message, key, now_ms):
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
        # friends[1] HD/bin_table/index125#40. Only the accepted pair bypasses this gate.
        if (sender.level < FRIENDS['stranger_send_message_lv_limit']
                and not are_friends(db, pid, peer)):
            return 'level_required'
        # ChatManager.get_chat_channel_cd:758 returns 0 for normal private
        # text, including mail queued while the recipient is disconnected.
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
