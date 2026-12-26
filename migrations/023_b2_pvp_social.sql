-- Team identity and final membership remain in the shared P11 tables.
CREATE TABLE IF NOT EXISTS b2_applications (
    tid BLOB NOT NULL REFERENCES p11_teams(tid) ON DELETE CASCADE,
    pid BLOB NOT NULL REFERENCES avatars(id) ON DELETE CASCADE,
    stamp INTEGER NOT NULL, PRIMARY KEY(tid,pid)
);
CREATE INDEX IF NOT EXISTS b2_apply_pid ON b2_applications(pid);
CREATE TRIGGER IF NOT EXISTS b2_after_join AFTER INSERT ON p11_arena_members
BEGIN
    DELETE FROM b2_applications WHERE pid=NEW.pid;
END;
-- A private deletion advances only the requesting character's cursor.
CREATE TABLE IF NOT EXISTS b2_chat_clear (
    owner BLOB NOT NULL REFERENCES avatars(id) ON DELETE CASCADE,
    peer BLOB NOT NULL REFERENCES avatars(id) ON DELETE CASCADE,
    through INTEGER NOT NULL, PRIMARY KEY(owner,peer), CHECK(owner<>peer)
);
CREATE TABLE IF NOT EXISTS b2_comments (
    area TEXT NOT NULL, author BLOB NOT NULL REFERENCES avatars(id) ON DELETE CASCADE,
    body TEXT NOT NULL, stamp INTEGER NOT NULL, PRIMARY KEY(area,author)
);
CREATE TABLE IF NOT EXISTS b2_likes (
    area TEXT NOT NULL, author BLOB NOT NULL,
    voter BLOB NOT NULL REFERENCES avatars(id) ON DELETE CASCADE,
    PRIMARY KEY(area,author,voter), CHECK(author<>voter),
    FOREIGN KEY(area,author) REFERENCES b2_comments(area,author) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS b2_school_points (
    week INTEGER NOT NULL, school INTEGER NOT NULL, building INTEGER NOT NULL,
    pid BLOB NOT NULL REFERENCES avatars(id) ON DELETE CASCADE,
    score INTEGER NOT NULL, exp INTEGER NOT NULL, PRIMARY KEY(week,school,building,pid)
);

-- Never place anonymous participants in p11_chat_members. Its group_info
-- would expose the owner's real character and all members to the group.
CREATE TABLE IF NOT EXISTS b2_anonymous_groups (
    gid BLOB PRIMARY KEY, owner BLOB NOT NULL REFERENCES avatars(id) ON DELETE CASCADE,
    name TEXT NOT NULL, created INTEGER NOT NULL, host INTEGER NOT NULL, UNIQUE(owner,name)
);
CREATE TABLE IF NOT EXISTS b2_anonymous_members (
    gid BLOB NOT NULL REFERENCES b2_anonymous_groups(gid) ON DELETE CASCADE,
    pid BLOB NOT NULL REFERENCES avatars(id) ON DELETE CASCADE, alias BLOB UNIQUE NOT NULL,
    role INTEGER NOT NULL, stamp INTEGER NOT NULL, cleared INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(gid,pid)
);
CREATE TABLE IF NOT EXISTS b2_anonymous_messages (
    seq INTEGER PRIMARY KEY, gid BLOB NOT NULL REFERENCES b2_anonymous_groups(gid) ON DELETE CASCADE,
    alias BLOB NOT NULL, body TEXT NOT NULL, stamp INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS b2_anonymous_history ON b2_anonymous_messages(gid,seq);
