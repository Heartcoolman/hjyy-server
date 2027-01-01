"""Only the SQLite worker reads contacts or changes a relationship."""
from dataclasses import dataclass
from itertools import batched

from hjyy.services import chat_contract as c

# Bound input before deduplication and SQL parameters independently.
PROFILE_LIMIT = 512
_PROFILE_CHUNK = 250


def profiles(db, host, ids):
    # CommonPopPlayerInfo:1046 and friend_util:264. Never expose the account,
    # position, appearance, inventory or the owner's other contacts.
    if not ids:
        return {}
    if len(ids) > PROFILE_LIMIT:
        raise ValueError('profile batch limit exceeded')
    ids = tuple(dict.fromkeys(ids))
    found = {}
    for chunk in batched(ids, _PROFILE_CHUNK):
        placeholders = ','.join('?' for _ in chunk)
        rows = db.execute(f'''SELECT id,nickname,level,school,body_type,server_id AS server_hostnum
                              FROM avatars WHERE server_id=? AND remove_ts=0
                              AND id IN ({placeholders})''', (host, *chunk))
        for row in rows:
            base = dict(row)
            pid = base.pop('id')
            found[pid] = base
    return {pid: found[pid] for pid in ids if pid in found}


def friend_ids(db, pid):
    return {r[0] for r in db.execute('''
        SELECT id FROM avatars WHERE remove_ts=0
          AND server_id=(SELECT server_id FROM avatars WHERE id=? AND remove_ts=0)
          AND id IN (SELECT second_id FROM friend_pairs WHERE first_id=?
                     UNION ALL SELECT first_id FROM friend_pairs WHERE second_id=?)''',
        (pid, pid, pid))}


def are_friends(db, pid, peer):
    return bool(db.execute('SELECT 1 FROM friend_pairs WHERE first_id=? AND second_id=?',
                           sorted((pid, peer))).fetchone())


def pending(db, pid):
    # The order of each tuple is part of FriendPopupApply.get_friend_apply_info.
    return [tuple(r) for r in db.execute('''
        SELECT a.id,a.nickname,a.level,a.school,a.body_type,a.server_id
        FROM friend_requests r JOIN avatars a ON a.id=r.sender
        WHERE r.target=? AND r.pending=1 AND a.remove_ts=0
          AND a.server_id=(SELECT server_id FROM avatars WHERE id=?)
        ORDER BY r.sent_at,r.rowid''', (pid, pid))]


def friends(db, host, pid):
    return profiles(db, host, sorted(friend_ids(db, pid)))


def logout(db, pid, now):
    with db:
        db.execute('''INSERT INTO friend_last_seen VALUES(?,?)
                      ON CONFLICT(pid) DO UPDATE SET logout_time=excluded.logout_time''',
                   (pid, now))
    return friend_ids(db, pid)


def directory(db, host, pid, online, now, days, sex, nickname, exact_id):
    """The recommendation and search panels use the same public profile shape."""
    recommend = sex is not None
    blocked = {row[0] for row in db.execute('''
        SELECT peer FROM chat_contacts WHERE owner=? AND blocked=1
        UNION SELECT owner FROM chat_contacts WHERE peer=? AND blocked=1''', (pid, pid))}
    excluded = blocked | {pid}
    if recommend:
        excluded.update(friend_ids(db, pid))
        excluded.update(r[0] for r in db.execute(
            'SELECT target FROM friend_requests WHERE sender=? AND pending=1', (pid,)))
    rows = db.execute('''
        SELECT a.id,a.body_type,a.last_login_at,s.logout_time FROM avatars a
        LEFT JOIN friend_last_seen s ON a.id=s.pid
        WHERE a.server_id=? AND a.remove_ts=0 AND (? OR a.nickname=? OR a.id=?)
        ORDER BY a.last_login_at DESC, a.id''', (host, recommend, nickname, exact_id))
    ids = []
    for target, body, login, left in rows:
        if target in excluded:
            continue
        if recommend and sex != 2 and not (
                0 <= body < len(c.BODY_TYPE_GENDER) and c.BODY_TYPE_GENDER[body] == sex):
            continue
        if target not in online:
            if recommend and now - login > c.QUERY_LOGIN_SPAN:
                continue
            if left and now - left > days * 86400:
                continue
        ids.append(target)
    if recommend:
        ids.sort(key=lambda target: target not in online)
        ids = ids[:c.MAX_RECOMMEND]
    return profiles(db, host, ids)


@dataclass(frozen=True)
class Result:
    status: int
    people: dict | None = None
    removed: bool = False
    cleared: frozenset = frozenset()


def _blockers(db, pid, peer):
    return {r[0] for r in db.execute('''SELECT owner FROM chat_contacts WHERE blocked=1 AND
        ((owner=? AND peer=?) OR (owner=? AND peer=?))''', (pid, peer, peer, pid))}


def _set_block(db, pid, peer, enabled, blockers, limits):
    if enabled == (pid in blockers):
        return c.ALREADY_BLOCKED if enabled else c.NOT_BLOCKED
    if enabled:
        count = db.execute('SELECT count(*) FROM chat_contacts WHERE owner=? AND blocked=1',
                           (pid,)).fetchone()[0]
        if count >= limits['blacklist_limit']:
            return c.BLACKLIST_FULL
    db.execute('''INSERT INTO chat_contacts(owner,peer,blocked) VALUES(?,?,?)
        ON CONFLICT(owner,peer) DO UPDATE SET blocked=excluded.blocked''', (pid, peer, enabled))
    return c.FRIEND_OK


def _request(db, pid, peer, now, limits):
    last = db.execute('SELECT sent_at,pending FROM friend_requests WHERE sender=? AND target=?',
                      (pid, peer)).fetchone()
    if last and now - last[0] < limits['reguest_cd']:
        return c.SAME_TARGET
    if not (last and last[1]) and len(pending(db, peer)) >= limits['request_limit']:
        return c.TOO_FREQUENT
    db.execute('''INSERT INTO friend_requests VALUES(?,?,?,1)
        ON CONFLICT(sender,target) DO UPDATE SET sent_at=excluded.sent_at,pending=1''',
               (pid, peer, now))
    return c.FRIEND_OK


def change(db, host, pid, peer, event, limits, now):
    """Check both sides and change both or neither. No caller supplies a level or profile."""
    if pid == peer:
        return Result(c.SELF)
    with db:
        db.execute('BEGIN IMMEDIATE')
        people = profiles(db, host, (pid, peer))
        if len(people) != 2:
            return Result(c.SEND_ERRORS['unknown_target'])
        existing = are_friends(db, pid, peer)
        blockers = _blockers(db, pid, peer)
        inboxes = frozenset(r[0] for r in db.execute('''SELECT target FROM friend_requests
            WHERE pending=1 AND ((sender=? AND target=?) OR (sender=? AND target=?))''',
            (pid, peer, peer, pid)))
        if event in (c.ADD, c.REQUEST):
            if pid in blockers:
                return Result(c.ALREADY_BLOCKED)
            if peer in blockers:
                return Result(c.OTHER_BLOCKED)
            if existing:
                return Result(c.ALREADY_FRIEND)
            if event == c.REQUEST and people[pid]['level'] < limits['add_friend_level']:
                return Result(c.LOW_LEVEL)
            if event == c.ADD and pid not in inboxes:
                return Result(c.WRONG_PARAMS)
            if len(friend_ids(db, pid)) >= limits['friend_limit']:
                return Result(c.FRIEND_FULL)
            if len(friend_ids(db, peer)) >= limits['friend_limit']:
                return Result(c.OTHER_FULL)
            if event == c.REQUEST:
                return Result(_request(db, pid, peer, now, limits), people)
            db.execute('INSERT INTO friend_pairs VALUES(?,?)', sorted((pid, peer)))
        elif event == c.DISMISS:
            if pid not in inboxes:
                return Result(c.WRONG_PARAMS)
            inboxes = frozenset((pid,))
        elif event == c.REMOVE:
            if not existing:
                return Result(c.NOT_FRIEND)
        elif event in (c.ADD_BLACKLIST, c.REMOVE_BLACKLIST):
            status = _set_block(db, pid, peer, event == c.ADD_BLACKLIST, blockers, limits)
            if status != c.FRIEND_OK or event == c.REMOVE_BLACKLIST:
                return Result(status, people)
        else:
            return Result(c.WRONG_PARAMS)
        # text_msg[216119] confirms that blocking severs an existing friendship.
        removed = existing and event in (c.REMOVE, c.ADD_BLACKLIST)
        if removed:
            db.execute('DELETE FROM friend_pairs WHERE first_id=? AND second_id=?',
                       sorted((pid, peer)))
        for owner in inboxes:
            # Keep the timestamp so dismissing an application cannot defeat reguest_cd.
            db.execute('UPDATE friend_requests SET pending=0 WHERE sender=? AND target=?',
                       (pid if owner == peer else peer, owner))
        return Result(c.FRIEND_OK, people, removed, inboxes)
