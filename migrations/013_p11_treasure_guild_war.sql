CREATE TABLE IF NOT EXISTS guild_conflicts (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('war','force')),
    host BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    guest BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    scene INTEGER NOT NULL, starts INTEGER NOT NULL, ends INTEGER NOT NULL,
    cost INTEGER NOT NULL, item INTEGER NOT NULL,
    host_score INTEGER NOT NULL DEFAULT 0, guest_score INTEGER NOT NULL DEFAULT 0,
    host_flags INTEGER NOT NULL DEFAULT 0, guest_flags INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0, winner BLOB, map_id BLOB, settled_at INTEGER,
    CHECK(host != guest AND starts < ends AND cost >= 0 AND item >= 0)
);
CREATE INDEX IF NOT EXISTS idx_guild_conflicts_open ON guild_conflicts(closed,kind,ends);
CREATE TABLE IF NOT EXISTS guild_conflict_events (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    event_id TEXT NOT NULL, gid BLOB NOT NULL, at INTEGER NOT NULL, action TEXT NOT NULL,
    PRIMARY KEY(war,event_id)
);
CREATE TABLE IF NOT EXISTS guild_conflict_members (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    pid BLOB NOT NULL, gid BLOB NOT NULL, credited INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(war,pid)
);
CREATE INDEX IF NOT EXISTS idx_guild_conflict_members_pending ON guild_conflict_members(pid,credited);
CREATE TABLE IF NOT EXISTS guild_force_points (
    war INTEGER NOT NULL, event_id TEXT NOT NULL, point INTEGER NOT NULL,
    PRIMARY KEY(war,event_id),
    FOREIGN KEY(war,event_id) REFERENCES guild_conflict_events(war,event_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS guild_force_chests (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    area INTEGER NOT NULL, gid BLOB NOT NULL, pid BLOB NOT NULL, opened INTEGER NOT NULL,
    PRIMARY KEY(war,area)
);
CREATE TABLE IF NOT EXISTS guild_force_vault (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    slot INTEGER NOT NULL, item INTEGER NOT NULL, available INTEGER NOT NULL CHECK(available>=0),
    PRIMARY KEY(war,gid,item)
);
CREATE INDEX IF NOT EXISTS guild_force_vault_recent ON guild_force_vault(gid,slot DESC);
CREATE TABLE IF NOT EXISTS guild_force_allocations (
    war INTEGER NOT NULL, gid BLOB NOT NULL, item INTEGER NOT NULL, pid BLOB NOT NULL,
    assigned INTEGER NOT NULL, received INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(war,gid,item,pid),
    FOREIGN KEY(war,gid,item) REFERENCES guild_force_vault(war,gid,item) ON DELETE CASCADE,
    CHECK(assigned>=received AND received>=0)
);
CREATE TABLE IF NOT EXISTS guild_force_distribution_ops (
    pid BLOB NOT NULL, request TEXT NOT NULL, recipient BLOB NOT NULL,
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE, payload TEXT NOT NULL,
    PRIMARY KEY(pid,request)
);
CREATE TABLE IF NOT EXISTS p11_hunt_claims (
    pid BLOB NOT NULL, hunt TEXT NOT NULL, created INTEGER NOT NULL, pack TEXT NOT NULL,
    leader INTEGER NOT NULL, cave INTEGER NOT NULL, claimed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(pid, hunt)
);
