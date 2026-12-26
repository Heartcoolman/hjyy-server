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
CREATE TABLE IF NOT EXISTS p11_chat_members (
    gid BLOB NOT NULL REFERENCES p11_groups(gid) ON DELETE CASCADE,
    member BLOB NOT NULL REFERENCES avatars(id), entered INTEGER NOT NULL,
    since_seq INTEGER NOT NULL, read_seq INTEGER NOT NULL, alias TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(gid,member)
);
CREATE INDEX IF NOT EXISTS p11_chat_by_member ON p11_chat_members(member,gid);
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
