"""Local social records for TW 63.1.1.79. server-only draft.

Client fields are from avatar/chat.py:17,30,84, avatar/friends.py:12 and
avatar/special_follow.py:18. Project only to the owner. Relationship state
is stored once per edge. Level, nickname, character and server IDs always
come from the local database. See services.p11_contacts for wire events.
"""
from dataclasses import dataclass, field

from .friends import are_friends, friend_ids, profiles


SCHEMA = """
CREATE TABLE IF NOT EXISTS p11_preferences (
    owner BLOB NOT NULL REFERENCES avatars(id), name TEXT NOT NULL,
    value INTEGER NOT NULL CHECK(value IN (0,1)), PRIMARY KEY(owner,name)
);
CREATE TABLE IF NOT EXISTS p11_pinned (
    owner BLOB NOT NULL REFERENCES avatars(id), peer BLOB NOT NULL REFERENCES avatars(id),
    stamp INTEGER NOT NULL, PRIMARY KEY(owner,peer), CHECK(owner<>peer)
);
CREATE TRIGGER IF NOT EXISTS p11_unpin AFTER DELETE ON friend_pairs BEGIN
    DELETE FROM p11_pinned WHERE (owner=old.first_id AND peer=old.second_id)
        OR (owner=old.second_id AND peer=old.first_id);
END;
CREATE TABLE IF NOT EXISTS p11_follow (
    owner BLOB NOT NULL REFERENCES avatars(id), peer BLOB NOT NULL REFERENCES avatars(id),
    visible INTEGER NOT NULL CHECK(visible IN (0,1)), remark TEXT NOT NULL DEFAULT '',
    stamp INTEGER NOT NULL, PRIMARY KEY(owner,peer), CHECK(owner<>peer)
);
CREATE INDEX IF NOT EXISTS p11_follow_peer ON p11_follow(peer,owner);
CREATE TABLE IF NOT EXISTS p11_exclusion (
    owner BLOB NOT NULL REFERENCES avatars(id), peer BLOB NOT NULL REFERENCES avatars(id),
    blocked INTEGER NOT NULL DEFAULT 0, until_ts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(owner,peer), CHECK(owner<>peer)
);
CREATE TABLE IF NOT EXISTS p11_groups (
    gid BLOB PRIMARY KEY, owner BLOB NOT NULL REFERENCES avatars(id), name TEXT NOT NULL,
    created INTEGER NOT NULL, seq INTEGER NOT NULL DEFAULT 0, UNIQUE(owner,name)
);
CREATE TABLE IF NOT EXISTS p11_members (
    gid BLOB NOT NULL REFERENCES p11_groups(gid) ON DELETE CASCADE,
    member BLOB NOT NULL REFERENCES avatars(id), entered INTEGER NOT NULL,
    since_seq INTEGER NOT NULL, read_seq INTEGER NOT NULL, alias TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(gid,member)
);
CREATE INDEX IF NOT EXISTS p11_member ON p11_members(member,gid);
CREATE TABLE IF NOT EXISTS p11_invites (
    gid BLOB NOT NULL REFERENCES p11_groups(gid) ON DELETE CASCADE,
    sender BLOB NOT NULL REFERENCES avatars(id), peer BLOB NOT NULL REFERENCES avatars(id),
    stamp INTEGER NOT NULL, PRIMARY KEY(gid,peer), CHECK(sender<>peer)
);
CREATE INDEX IF NOT EXISTS p11_invitee ON p11_invites(peer,gid);
CREATE TABLE IF NOT EXISTS p11_messages (
    gid BLOB NOT NULL REFERENCES p11_groups(gid) ON DELETE CASCADE,
    seq INTEGER NOT NULL, sender BLOB NOT NULL REFERENCES avatars(id),
    body TEXT NOT NULL, stamp INTEGER NOT NULL, request_key TEXT,
    PRIMARY KEY(gid,seq), UNIQUE(gid,sender,request_key)
);
"""

# chat_consts.GROUP_INVITE_DURATION. Follow limits come from special_follow[1].
INVITE_AGE = 604800


class Denied(ValueError):
    def __init__(self, code, *params):
        super().__init__(code)
        self.code = code
        self.params = list(params)


@dataclass
class Result:
    refresh: set = field(default_factory=set)
    callbacks: list = field(default_factory=list)

    def push(self, recipient, *args):
        self.callbacks.append((recipient, args))

    def group(self, recipient, event, wire, **data):
        self.push(recipient, 'group_chat_do_event',
                  dict(event=event, errcode=0, data=dict(group_id=wire, **data)))


def _one(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    return row[0] if row else None


def _blocked(db, a, b):
    return _one(db, 'SELECT blocked FROM chat_contacts WHERE owner=? AND peer=?', a, b)


def _members(db, gid):
    return {row[0] for row in db.execute(
        'SELECT member FROM p11_members WHERE gid=?', (gid,))}


def group_info(db, gid, codec, pid, online):
    row = db.execute('''SELECT g.owner,g.name,g.created,g.seq,a.server_id,m.read_seq
        FROM p11_groups g JOIN avatars a ON a.id=g.owner
        JOIN p11_members m ON g.gid=m.gid AND member=? WHERE g.gid=? AND a.remove_ts=0''',
                     (pid, gid)).fetchone()
    if not row:
        return None
    owner, name, created, seq, host, read = row
    members = {codec.wire(k): dict(online=int(k in online), hostnum=host, enter_ts=ts,
                                   role=0, extra={'alias': alias} if alias else {})
               for k, ts, alias in db.execute('''SELECT member,entered,alias FROM p11_members
                   JOIN avatars ON member=id WHERE gid=? AND remove_ts=0''', (gid,))}
    return dict(owner_id=codec.wire(owner), name=name, members=members, last_read_msg_seq=read,
                total_msg_seq=seq, create_ts=created, hostnum=host, tag=0)


def snapshot(db, pid, codec, now, online=(), clear=False):
    """SQL backing for login and private AOI refresh. No public properties."""
    if not _one(db, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='p11_preferences'"):
        return {}  # read-only projections of pre-P11 databases
    wire = codec.wire
    host = _one(db, 'SELECT server_id FROM avatars WHERE id=? AND remove_ts=0', pid)
    if host is None:
        return {}
    prefs = {k: bool(v) for k, v in db.execute(
        'SELECT name,value FROM p11_preferences WHERE owner=?', (pid,))}
    following, followers, disabled, forbidden, cooldown = {}, {}, {}, {}, {}
    for owner, peer, visible, remark, stamp in db.execute('''SELECT owner,peer,visible,remark,stamp
            FROM p11_follow WHERE owner=? OR peer=?''', (pid, pid)):
        if owner == pid:
            following[wire(peer)] = dict(hostnum=host, is_public=bool(visible), remark=remark)
        elif visible:
            followers[wire(owner)] = dict(hostnum=host, is_public=True)
    for owner, peer, blocked, until in db.execute('''SELECT owner,peer,blocked,until_ts
            FROM p11_exclusion WHERE owner=? OR peer=?''', (pid, pid)):
        if blocked:
            if owner == pid:
                forbidden[wire(peer)] = host
            else:
                disabled[wire(owner)] = host
        if owner == pid and until > now:
            cooldown[wire(peer)] = until
    friends = friend_ids(db, pid)
    pinned = {wire(peer): dict(hostnum=host, ts=ts) for peer, ts in db.execute(
        'SELECT peer,stamp FROM p11_pinned WHERE owner=?', (pid,)) if peer in friends}
    groups = {}
    for gid, in db.execute('SELECT gid FROM p11_members WHERE member=?', (pid,)):
        info = group_info(db, gid, codec, pid, online)
        if info is not None:
            groups[gid] = info
    invites = {}
    for gid, name, ts, sender, nickname in db.execute('''SELECT i.gid,g.name,i.stamp,i.sender,a.nickname
            FROM p11_invites i JOIN p11_groups g ON i.gid=g.gid JOIN avatars a ON a.id=i.sender
            WHERE i.peer=? AND i.stamp>? AND a.remove_ts=0''', (pid, now - INVITE_AGE)):
        invites[gid] = dict(group_name=name, ts=ts, from_nickname=nickname,
                                  group_tag=0, group_id=gid, from_id=wire(sender))
    result = {}
    if pinned or clear:
        result['friends'] = dict(top_id_to_data=pinned)
    quiet = prefs.pop('do_not_disturb', False)
    if clear or any((quiet, followers, following, disabled, forbidden, cooldown)):
        result['spe_follow'] = dict(do_not_disturb=quiet, following=following, followers=followers,
                                    followers_blacklist=forbidden, following_blacklist=disabled,
                                    recent_cancel_following=cooldown)
    if clear or any((prefs, groups, invites)):
        result['chat'] = dict(chat_voice_switch=prefs, group_chat_info=groups, group_invite_info=invites)
    return result


def atomic(db, operation, *args):
    db.execute('BEGIN IMMEDIATE')
    try:
        result = operation(db, *args)
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise


def settings(db, pid, prefs):
    db.executemany('INSERT INTO p11_preferences VALUES (?,?,?) ON CONFLICT(owner,name) '
                   'DO UPDATE SET value=excluded.value',
                   ((pid, k, int(v)) for k, v in prefs.items()))
    return Result({pid})


def pin(db, pid, peer, host, codec, enable, now):
    if not are_friends(db, pid, peer) or peer not in profiles(db, host, (peer,)):
        raise Denied(7)  # friend_consts.NOT_FRIEND
    if enable:
        db.execute('INSERT OR IGNORE INTO p11_pinned VALUES(?,?,?)', (pid, peer, now))
    else:
        db.execute('DELETE FROM p11_pinned WHERE owner=? AND peer=?', (pid, peer))
    out = Result({pid})
    out.push(pid, 'friend_do_event', dict(event=39 if enable else 40, errcode=1,
                                           data={'id': codec.wire(peer)}))
    return out


def follow(db, owner, peer, host, codec, event, value, now, config):
    if peer == owner:
        raise Denied(3)
    docs = profiles(db, host, (owner, peer))
    if len(docs) != 2:
        raise Denied(1060092)
    wire = codec.wire
    args = owner, peer
    old = db.execute('SELECT visible FROM p11_follow WHERE owner=? AND peer=?', args).fetchone()
    out = Result({owner, peer})
    mine = {'following_pid': wire(peer), 'following_nickname': docs[peer]['nickname']}
    other = {'follower_pid': wire(owner), 'nickname': docs[owner]['nickname']}
    notify = None
    if event in (1, 8):
        if docs[owner]['level'] < config['follow_player_level']:
            raise Denied(1060111)
        if _blocked(db, owner, peer):
            raise Denied(1060033, '黑名單')
        if _blocked(db, peer, owner):
            raise Denied(1060034, '黑名單')
        if _one(db, 'SELECT blocked FROM p11_exclusion WHERE owner=? AND peer=?', peer, owner):
            raise Denied(1060110)
        if event == 1 and not old:
            until = _one(db, 'SELECT until_ts FROM p11_exclusion WHERE owner=? AND peer=?', *args)
            if until and until > now:
                raise Denied(1060052, (until - now + 59) // 60)
            if _one(db, 'SELECT count(*) FROM p11_follow WHERE owner=?', owner) >= config['follow_num']:
                raise Denied(1060049)
            if _one(db, 'SELECT count(*) FROM p11_follow WHERE peer=?', peer) >= config['be_followed_num']:
                raise Denied(1060051)
            db.execute('INSERT INTO p11_follow(owner,peer,visible,stamp) VALUES(?,?,?,?)',
                       (*args, value, now))
            if value:
                notify = 2
        elif not old or (event == 1 and old[0] != value):
            raise Denied(3)
        elif old[0] != value:
            db.execute('UPDATE p11_follow SET visible=? WHERE owner=? AND peer=?', (value, *args))
            notify = 9
        mine['is_public'] = other['is_public'] = bool(value)
    elif event in (3, 4):
        if not old:
            raise Denied(3)
        if event == 3:
            db.execute('DELETE FROM p11_follow WHERE owner=? AND peer=?', args)
            db.execute('INSERT INTO p11_exclusion(owner,peer,until_ts) VALUES(?,?,?) '
                       'ON CONFLICT(owner,peer) DO UPDATE SET until_ts=excluded.until_ts',
                       (*args, now + 60 * config['refollow_cd']))
            if old[0]:
                notify, other = 10, dict(following_pid=wire(owner))
        else:
            db.execute('UPDATE p11_follow SET remark=? WHERE owner=? AND peer=?', (value, *args))
    elif event in (5, 11):
        if (event == 5 and not _one(db, 'SELECT blocked FROM p11_exclusion WHERE owner=? AND peer=?', *args)
                and _one(db, 'SELECT count(*) FROM p11_exclusion WHERE owner=? AND blocked=1',
                         owner) >= config['forbid_follow_limit']):
            raise Denied(1060112)
        db.execute('INSERT INTO p11_exclusion(owner,peer,blocked) VALUES(?,?,?) '
                   'ON CONFLICT(owner,peer) DO UPDATE SET blocked=excluded.blocked',
                   (*args, event == 5))
        mine = dict(forbid_pid=wire(peer))
        if event == 5 and db.execute('DELETE FROM p11_follow WHERE owner=? AND peer=?',
                                     (peer, owner)).rowcount:
            notify, other = 6, dict(forbid_pid=wire(owner))
    else:
        raise Denied(3)
    callback = 'rpc_special_follow_operation_callback'
    out.push(owner, callback, event, 0, [], mine)
    if notify and not _one(db, 'SELECT value FROM p11_preferences WHERE owner=? AND name=?',
                           peer, 'do_not_disturb'):
        out.push(peer, callback, notify, 0, [], other)
    return out


def group_cost(db, pid, name, config):
    if _one(db, 'SELECT 1 FROM p11_groups WHERE owner=? AND name=?', pid, name):
        raise Denied(116403)
    if _one(db, 'SELECT count(*) FROM p11_members WHERE member=?', pid) >= config['group_chat_group_limit']:
        raise Denied(116394)
    num = _one(db, 'SELECT count(*) FROM p11_groups WHERE owner=?', pid)
    if num >= config['group_chat_is_leader_limit']:
        raise Denied(116393)
    # chat_group_service.get_create_cost:121 uses leader_count + 1.
    _, kind, price = max(row for row in config['create_group_chat_cost'] if row[0] <= num + 1)
    return kind, price


def create(db, pid, gid, name, config, cost, now):
    """Character checkpoint on_commit. Failure here rolls the silver debit back."""
    if cost != group_cost(db, pid, name, config):
        raise Denied(116405)
    db.execute('INSERT INTO p11_groups(gid,owner,name,created) VALUES (?,?,?,?)',
               (gid, pid, name, now))
    db.execute('INSERT INTO p11_members VALUES(?,?,?,0,0,?)', (gid, pid, now, ''))


def _accept(db, row, pid, wire, codec, config, yes, now):
    gid = row['gid']
    invitation = db.execute('SELECT sender,stamp FROM p11_invites WHERE gid=? AND peer=?',
                            (gid, pid)).fetchone()
    if not invitation or now - invitation[1] >= INVITE_AGE:
        raise Denied(116408)
    sender = invitation[0]
    members = _members(db, gid)
    if sender not in members or _blocked(db, pid, sender) or _blocked(db, sender, pid):
        raise Denied(116408)
    out = Result({pid})
    if yes:
        if pid in members:
            raise Denied(116407)
        if len(members) >= config['group_chat_member_limit']:
            raise Denied(116395)
        if _one(db, 'SELECT count(*) FROM p11_members WHERE member=?', pid) >= config['group_chat_group_limit']:
            raise Denied(116394)
        # SERVER_DRAFT_POLICY: no access to messages predating this invitation.
        db.execute('INSERT INTO p11_members VALUES(?,?,?,?,?,?)',
                   (gid, pid, now, row['seq'], row['seq'], ''))
        out.refresh.update(members)
        out.group(pid, 14, wire)
        for peer in members:
            out.group(peer, 24, wire, action_id=1, member_id=codec.wire(pid))
    db.execute('DELETE FROM p11_invites WHERE gid=? AND peer=?', (gid, pid))
    out.group(pid, 19, wire, opt=int(yes))
    out.group(sender, 27, wire, opt=int(yes),
              nickname=_one(db, 'SELECT nickname FROM avatars WHERE id=?', pid))
    return out


def group(db, pid, gid, event, value, host, codec, config, now, online):
    row = db.execute('SELECT * FROM p11_groups WHERE gid=?', (gid,)).fetchone()
    if not row:
        raise Denied(116410)
    wire = gid
    if event == 19:
        return _accept(db, row, pid, wire, codec, config, value, now)
    members = _members(db, gid)
    if pid not in members:
        raise Denied(116398)
    owner = row['owner']
    if event in (16, 23, 25, 29) and pid != owner:
        raise Denied(116396)
    out = Result(members.copy())
    if event == 17:
        peer = value
        if peer in members:
            raise Denied(116406)
        if len(members) >= config['group_chat_member_limit']:
            raise Denied(116395)
        if (peer not in profiles(db, host, (peer,)) or _blocked(db, pid, peer)
                or _blocked(db, peer, pid)):
            raise Denied(116397)
        if _one(db, 'SELECT 1 FROM p11_invites WHERE gid=? AND peer=? AND stamp>?',
                gid, peer, now - INVITE_AGE):
            raise Denied(116401)
        db.execute('INSERT OR REPLACE INTO p11_invites VALUES(?,?,?,?)', (gid, pid, peer, now))
        out.refresh = {peer}
        out.group(pid, 17, wire, member_id=codec.wire(peer))
        out.group(peer, 18, wire)
    elif event in (15, 23):
        who = pid if event == 15 else value
        if who == owner:
            raise Denied(116404)
        if who not in members:
            raise Denied(116397)
        db.execute('DELETE FROM p11_members WHERE gid=? AND member=?', (gid, who))
        out.refresh.update(r[0] for r in db.execute(
            'SELECT peer FROM p11_invites WHERE gid=? AND sender=?', (gid, who)))
        db.execute('DELETE FROM p11_invites WHERE gid=? AND sender=?', (gid, who))
        out.group(who, 15, wire)
        if event == 23:
            out.group(pid, 23, wire, member_id=codec.wire(who))
        for peer in members - {who}:
            out.group(peer, 24, wire, action_id=2, member_id=codec.wire(who), member_hostnum=host)
    elif event == 16:
        if value not in members or value == owner:
            raise Denied(116397)
        if _one(db, 'SELECT count(*) FROM p11_groups WHERE owner=?', value) >= config['group_chat_is_leader_limit']:
            raise Denied(116393)
        if _one(db, 'SELECT 1 FROM p11_groups WHERE owner=? AND name=?', value, row['name']):
            raise Denied(116403)
        db.execute('UPDATE p11_groups SET owner=? WHERE gid=?', (value, gid))
        for peer in members:
            out.group(peer, 16, wire, member_id=codec.wire(value))
            out.group(peer, 24, wire, action_id=3, member_id=codec.wire(value))
    elif event == 25:
        if _one(db, 'SELECT 1 FROM p11_groups WHERE owner=? AND name=? AND gid<>?', pid, value, gid):
            raise Denied(116403)
        db.execute('UPDATE p11_groups SET name=? WHERE gid=?', (value, gid))
        for peer in members:
            out.group(peer, event, wire, name=value)
    elif event == 28:
        db.execute('UPDATE p11_members SET alias=? WHERE gid=? AND member=?', (value, gid, pid))
        for peer in members:
            out.group(peer, event, wire, member_id=codec.wire(pid))
    elif event == 22:
        out.refresh = {pid}
        db.execute('UPDATE p11_members SET read_seq=? WHERE gid=? AND member=?', (row['seq'], gid, pid))
        out.group(pid, event, wire)
    elif event == 29:
        out.refresh.update(r[0] for r in db.execute('SELECT peer FROM p11_invites WHERE gid=?', (gid,)))
        # The foreign keys remove invitations, membership and group history.
        if db.execute('DELETE FROM p11_groups WHERE gid=? AND owner=?', (gid, pid)).rowcount != 1:
            raise Denied(116410)
        for peer in members:
            out.group(peer, event, wire)
    elif event == 36:
        out.refresh.clear()
        out.group(pid, event, wire, result=group_info(db, gid, codec, pid, online))
    else:
        raise Denied(3)
    return out


def post(db, pid, gid, text, key, stamp, interval):
    """Verify membership and the posting interval inside the writer transaction."""
    members = _members(db, gid)
    if pid not in members:
        raise Denied(116398)
    if key and _one(db, 'SELECT 1 FROM p11_messages WHERE gid=? AND sender=? AND request_key=?',
                    gid, pid, key):
        return None
    last = _one(db, 'SELECT max(stamp) FROM p11_messages WHERE gid=? AND sender=?', gid, pid)
    if last is not None and stamp - last < interval:
        raise Denied(116056)
    seq = _one(db, 'UPDATE p11_groups SET seq=seq+1 WHERE gid=? RETURNING seq', gid)
    db.execute('INSERT INTO p11_messages VALUES (?,?,?,?,?,?)', (gid, seq, pid, text, stamp, key))
    db.execute('UPDATE p11_members SET read_seq=? WHERE gid=? AND member=?', (seq, gid, pid))
    return seq, members


def history(db, pid, gid, page, page_size):
    start = _one(db, 'SELECT since_seq FROM p11_members WHERE gid=? AND member=?', gid, pid)
    if start is None:
        raise Denied(116398)
    rows = db.execute('''SELECT m.sender,m.body,m.stamp,m.seq,a.nickname,a.school,a.body_type,a.level
        FROM p11_messages m JOIN avatars a ON m.sender=a.id
        WHERE gid=? AND seq>? AND a.remove_ts=0
        ORDER BY seq DESC LIMIT ? OFFSET ?''', (gid, start, page_size, page * page_size))
    return list(reversed(rows.fetchall()))
