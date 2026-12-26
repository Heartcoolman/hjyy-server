CREATE TABLE IF NOT EXISTS p11_results(
    battle TEXT NOT NULL, pid BLOB NOT NULL, verdict TEXT NOT NULL,
    settled INTEGER NOT NULL DEFAULT 0, reward TEXT, claimed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(battle,pid)
);
CREATE INDEX IF NOT EXISTS p11_outstanding ON p11_results(pid,claimed);
