BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS chat_contacts (
    owner BLOB NOT NULL REFERENCES avatars(id),
    peer BLOB NOT NULL REFERENCES avatars(id),
    blocked INTEGER NOT NULL DEFAULT 0,
    recent INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(owner, peer),
    CHECK(owner <> peer)
);
CREATE TABLE IF NOT EXISTS chat_messages (
    seq INTEGER PRIMARY KEY,
    sender BLOB NOT NULL REFERENCES avatars(id),
    target BLOB NOT NULL REFERENCES avatars(id),
    sent_ms INTEGER NOT NULL,
    request_key TEXT,
    nickname TEXT NOT NULL, level INTEGER NOT NULL, school INTEGER NOT NULL,
    body_type INTEGER NOT NULL, to_name TEXT NOT NULL,
    body TEXT NOT NULL,
    unread INTEGER NOT NULL DEFAULT 1,
    UNIQUE(sender, request_key),
    CHECK(sender <> target)
);
CREATE INDEX IF NOT EXISTS chat_pair ON chat_messages(sender,target,seq);
CREATE INDEX IF NOT EXISTS chat_pending ON chat_messages(target,sender,seq) WHERE unread=1;
INSERT OR IGNORE INTO schema_versions(version) VALUES (3);
COMMIT;
