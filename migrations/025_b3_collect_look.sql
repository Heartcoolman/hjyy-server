-- SERVER_DRAFT_POLICY: explicit, server-local face shares only. A share code
-- identifies an immutable copy, never the avatar's live private profile.
CREATE TABLE IF NOT EXISTS b3_face_shares (
    server_id INTEGER NOT NULL,
    share_id TEXT NOT NULL,
    account_id BLOB NOT NULL REFERENCES accounts(id),
    face_data BLOB NOT NULL,
    PRIMARY KEY (server_id, share_id),
    UNIQUE (server_id, account_id, face_data)
);
