CREATE TABLE IF NOT EXISTS guild_assets (
    gid BLOB PRIMARY KEY REFERENCES guilds(gid) ON DELETE CASCADE,
    found INTEGER NOT NULL DEFAULT 0 CHECK(found >= 0),
    prosperity INTEGER NOT NULL DEFAULT 0 CHECK(prosperity >= 0),
    xiulian_score INTEGER NOT NULL DEFAULT 0 CHECK(xiulian_score >= 0)
);
