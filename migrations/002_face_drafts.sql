BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS face_drafts (
    account_id BLOB NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    server_id INTEGER NOT NULL,
    nickname TEXT NOT NULL,
    face_data BLOB NOT NULL CHECK(length(face_data) <= 262144),
    PRIMARY KEY (account_id, server_id)
);
INSERT OR IGNORE INTO schema_versions(version) VALUES (2);
COMMIT;
