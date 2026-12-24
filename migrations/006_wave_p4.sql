CREATE TABLE IF NOT EXISTS zongmen_names (
    hostnum INTEGER NOT NULL,
    name TEXT NOT NULL,
    character BLOB NOT NULL UNIQUE,
    PRIMARY KEY (hostnum, name)
);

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
