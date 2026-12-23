"""SQLite persistence for one character's custom friend groups."""
from .friends import are_friends, friend_ids

# hexm/common/consts/friend_consts.py and avatar/friends.py FriendProp.groups.
ERR_OK = 1
ERR_NOT_HAS_FRIEND = 7
ERR_HAS_GROUP = 12
ERR_NOT_HAS_GROUP = 13
ERR_GROUP_LIMIT = 14
ERR_HAS_IN_GROUP = 15
ERR_WRONG_PARAMS = 16
ERR_GROUP_NICKNAME_LIMIT = 20
NAME_LIMIT = 24


def decode_name(value):
    if type(value) is bytes:
        try:
            value = value.decode('utf8')
        except UnicodeDecodeError:
            return None
    elif type(value) is not str:
        return None
    try:
        value.encode('utf8')
    except UnicodeEncodeError:
        return None
    return value.strip()


def _groups(db, owner):
    return list(db.execute('''SELECT group_id,name,sort_order FROM friend_groups
        WHERE owner=? ORDER BY group_id''', (owner,)))


def _group_at(db, owner, group_idx):
    if type(group_idx) is not int or group_idx < 0:
        return None
    rows = _groups(db, owner)
    return rows[group_idx] if group_idx < len(rows) else None


def _parse(codec, value):
    try:
        return codec.parse(value)
    except (ValueError, TypeError):
        return None


def _parse_many(codec, values, *, allow_empty):
    if type(values) is not list or not allow_empty and not values:
        return None
    parsed = []
    for value in values:
        peer = _parse(codec, value)
        if peer is None:
            return None
        parsed.append(peer)
    return parsed


def snapshot(db, owner):
    """Raw owner groups in group_id order plus display order, friends only."""
    ids = friend_ids(db, owner)
    groups = []
    for group_id, name in db.execute('''SELECT group_id,name FROM friend_groups
            WHERE owner=? ORDER BY group_id''', (owner,)):
        members = [row[0] for row in db.execute('''SELECT peer FROM friend_group_members
            WHERE owner=? AND group_id=? ORDER BY peer''', (owner, group_id))
            if row[0] in ids]
        groups.append(dict(group_id=group_id, name=name, members=members))
    order = [row[0] for row in db.execute('''SELECT group_id FROM friend_groups
        WHERE owner=? ORDER BY sort_order ASC, group_id ASC''', (owner,))]
    return groups, order


def add(db, owner, name, limit=20):
    text = decode_name(name)
    if text is None:
        return ERR_WRONG_PARAMS, {}
    if not text or len(text) > NAME_LIMIT:
        return ERR_GROUP_NICKNAME_LIMIT, {}
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        rows = _groups(db, owner)
        if len(rows) >= limit:
            return ERR_GROUP_LIMIT, {}
        if any(row[1] == text for row in rows):
            return ERR_HAS_GROUP, {}
        group_id = max((row[0] for row in rows), default=0) + 1
        sort_order = max((row[2] for row in rows), default=-1) + 1
        db.execute('''INSERT INTO friend_groups(owner,group_id,name,sort_order)
            VALUES(?,?,?,?)''', (owner, group_id, text, sort_order))
        return ERR_OK, dict(name=text, group_id=group_id)


def remove(db, owner, name):
    text = decode_name(name)
    if text is None:
        return ERR_WRONG_PARAMS, {}
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT group_id FROM friend_groups WHERE owner=? AND name=?',
                         (owner, text)).fetchone()
        if row is None:
            return ERR_NOT_HAS_GROUP, {}
        group_id = row[0]
        db.execute('DELETE FROM friend_group_members WHERE owner=? AND group_id=?',
                   (owner, group_id))
        db.execute('DELETE FROM friend_groups WHERE owner=? AND group_id=?',
                   (owner, group_id))
        remaining = list(db.execute('''SELECT group_id FROM friend_groups WHERE owner=?
            ORDER BY sort_order ASC, group_id ASC''', (owner,)))
        for index, (gid,) in enumerate(remaining):
            db.execute('UPDATE friend_groups SET sort_order=? WHERE owner=? AND group_id=?',
                       (index, owner, gid))
        return ERR_OK, dict(name=text)


def change_name(db, owner, old_name, new_name):
    old = decode_name(old_name)
    new = decode_name(new_name)
    if old is None or new is None:
        return ERR_WRONG_PARAMS, {}
    if not new or len(new) > NAME_LIMIT:
        return ERR_GROUP_NICKNAME_LIMIT, {}
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        rows = _groups(db, owner)
        target = next((row for row in rows if row[1] == old), None)
        if target is None:
            return ERR_NOT_HAS_GROUP, {}
        if new != old and any(row[1] == new for row in rows):
            return ERR_HAS_GROUP, {}
        db.execute('UPDATE friend_groups SET name=? WHERE owner=? AND group_id=?',
                   (new, owner, target[0]))
        return ERR_OK, dict(old_name=old, new_name=new)


def change_pos(db, owner, order_list):
    if (type(order_list) is not list
            or any(type(group_id) is not int for group_id in order_list)
            or len(set(order_list)) != len(order_list)):
        return ERR_WRONG_PARAMS, {}
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        current = [row[0] for row in db.execute(
            'SELECT group_id FROM friend_groups WHERE owner=?', (owner,))]
        if set(order_list) != set(current):
            return ERR_WRONG_PARAMS, {}
        for index, group_id in enumerate(order_list):
            db.execute('UPDATE friend_groups SET sort_order=? WHERE owner=? AND group_id=?',
                       (index, owner, group_id))
        return ERR_OK, dict(order_list=list(order_list))


def enter(db, owner, pids, group_idx, codec):
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        group = _group_at(db, owner, group_idx)
        if group is None:
            return ERR_NOT_HAS_GROUP, {}
        parsed = _parse_many(codec, pids, allow_empty=False)
        if parsed is None:
            return ERR_WRONG_PARAMS, {}
        if any(not are_friends(db, owner, peer) for peer in parsed):
            return ERR_NOT_HAS_FRIEND, {}
        group_id = group[0]
        existing = {row[0] for row in db.execute(
            'SELECT peer FROM friend_group_members WHERE owner=? AND group_id=?',
            (owner, group_id))}
        if all(peer in existing for peer in parsed):
            return ERR_HAS_IN_GROUP, {}
        for peer in parsed:
            if peer not in existing:
                db.execute('''INSERT OR IGNORE INTO friend_group_members(owner,group_id,peer)
                    VALUES(?,?,?)''', (owner, group_id, peer))
        return ERR_OK, dict(group_idx=group_idx)


def exit(db, owner, pid, group_idx, codec):
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        group = _group_at(db, owner, group_idx)
        if group is None:
            return ERR_NOT_HAS_GROUP, {}
        peer = _parse(codec, pid)
        if peer is None:
            return ERR_WRONG_PARAMS, {}
        if not are_friends(db, owner, peer):
            return ERR_NOT_HAS_FRIEND, {}
        db.execute('''DELETE FROM friend_group_members
            WHERE owner=? AND group_id=? AND peer=?''', (owner, group[0], peer))
        return ERR_OK, {}


def edit(db, owner, del_pids, add_pids, group_idx, codec):
    with db:
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        group = _group_at(db, owner, group_idx)
        if group is None:
            return ERR_NOT_HAS_GROUP, {}
        removals = _parse_many(codec, del_pids, allow_empty=True)
        additions = _parse_many(codec, add_pids, allow_empty=True)
        if removals is None or additions is None:
            return ERR_WRONG_PARAMS, {}
        if any(not are_friends(db, owner, peer) for peer in additions):
            return ERR_NOT_HAS_FRIEND, {}
        group_id = group[0]
        for peer in set(removals):
            db.execute('''DELETE FROM friend_group_members
                WHERE owner=? AND group_id=? AND peer=?''', (owner, group_id, peer))
        for peer in set(additions):
            db.execute('''INSERT OR IGNORE INTO friend_group_members(owner,group_id,peer)
                VALUES(?,?,?)''', (owner, group_id, peer))
        return ERR_OK, dict(group_idx=group_idx)
