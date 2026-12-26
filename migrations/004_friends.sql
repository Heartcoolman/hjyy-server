BEGIN IMMEDIATE;
-- One ordered pair is the complete, bilateral relationship.
CREATE TABLE IF NOT EXISTS friend_pairs (
    first_id BLOB NOT NULL REFERENCES avatars(id),
    second_id BLOB NOT NULL REFERENCES avatars(id),
    PRIMARY KEY(first_id, second_id),
    CHECK(first_id < second_id)
);
CREATE INDEX IF NOT EXISTS friend_second ON friend_pairs(second_id);
CREATE TABLE IF NOT EXISTS friend_requests (
    sender BLOB NOT NULL REFERENCES avatars(id),
    target BLOB NOT NULL REFERENCES avatars(id),
    sent_at INTEGER NOT NULL,
    pending INTEGER NOT NULL CHECK(pending IN (0,1)),
    PRIMARY KEY(sender, target),
    CHECK(sender <> target)
);
CREATE INDEX IF NOT EXISTS friend_inbox ON friend_requests(target, sent_at) WHERE pending=1;
CREATE TABLE IF NOT EXISTS friend_last_seen (
    pid BLOB PRIMARY KEY NOT NULL REFERENCES avatars(id),
    logout_time INTEGER NOT NULL
);
INSERT OR IGNORE INTO schema_versions(version) VALUES (4);
COMMIT;
