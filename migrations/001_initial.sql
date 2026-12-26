BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS schema_versions (
    version INTEGER PRIMARY KEY,
    applied_at INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE IF NOT EXISTS accounts (
    id BLOB PRIMARY KEY NOT NULL CHECK(length(id)=12),
    local_uid TEXT UNIQUE NOT NULL,
    created_at INTEGER NOT NULL,
    last_login_at INTEGER NOT NULL,
    status INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS avatars (
    id BLOB PRIMARY KEY NOT NULL CHECK(length(id)=12),
    account_id BLOB NOT NULL REFERENCES accounts(id),
    server_id INTEGER NOT NULL,
    nickname TEXT NOT NULL,
    level INTEGER NOT NULL DEFAULT 1,
    school INTEGER NOT NULL,
    body_type INTEGER NOT NULL,
    appearance_json TEXT NOT NULL,
    creation_data BLOB NOT NULL,
    spaceno INTEGER NOT NULL,
    pos_x REAL NOT NULL,
    pos_y REAL NOT NULL,
    pos_z REAL NOT NULL,
    yaw REAL NOT NULL,
    created_at INTEGER NOT NULL,
    last_login_at INTEGER NOT NULL DEFAULT 0,
    remove_ts INTEGER NOT NULL DEFAULT 0,
    UNIQUE(server_id, nickname)
);
CREATE INDEX IF NOT EXISTS idx_owner ON avatars(account_id, server_id);
INSERT OR IGNORE INTO schema_versions(version) VALUES (1);
COMMIT;
