-- SERVER_DRAFT_POLICY: each public monster incarnation pays each fighter
-- once. After the credit, sync_results retains the durable business key.
CREATE TABLE IF NOT EXISTS kill_reward_pending (
    character_id BLOB NOT NULL REFERENCES avatars(id),
    kill_id TEXT NOT NULL,
    game_day INTEGER NOT NULL,
    awards TEXT NOT NULL,
    PRIMARY KEY (character_id, kill_id)
);
