BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS friend_groups (
    owner BLOB NOT NULL,
    group_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    PRIMARY KEY(owner, group_id),
    UNIQUE(owner, name)
);
CREATE TABLE IF NOT EXISTS friend_group_members (
    owner BLOB NOT NULL,
    group_id INTEGER NOT NULL,
    peer BLOB NOT NULL,
    PRIMARY KEY(owner, group_id, peer),
    FOREIGN KEY(owner, group_id) REFERENCES friend_groups(owner, group_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS friend_builtin_order (
    owner BLOB NOT NULL,
    group_key TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    PRIMARY KEY(owner, group_key)
);
INSERT OR IGNORE INTO schema_versions(version) VALUES (5);
COMMIT;
