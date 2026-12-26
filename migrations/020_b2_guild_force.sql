-- 63.1.1.79 server-only draft. GuildObj additions share the character commit.
CREATE TABLE IF NOT EXISTS b2_guild_state (
    gid BLOB PRIMARY KEY REFERENCES guilds(gid) ON DELETE CASCADE,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS b2_guild_earnings (
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    period INTEGER NOT NULL,
    pid BLOB NOT NULL,
    contribution INTEGER NOT NULL CHECK(contribution > 0),
    PRIMARY KEY(gid,period,pid)
);
CREATE TABLE IF NOT EXISTS b2_guild_payouts (
    gid BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    period INTEGER NOT NULL,
    pid BLOB NOT NULL,
    amount INTEGER NOT NULL CHECK(amount > 0),
    claimed INTEGER NOT NULL DEFAULT 0 CHECK(claimed IN (0,1)),
    PRIMARY KEY(gid,period,pid)
);
CREATE TABLE IF NOT EXISTS b2_battle_reward (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    pid BLOB NOT NULL, reward INTEGER NOT NULL,
    PRIMARY KEY(war,pid)
);
