-- Local gift audit and quotas. A row and any trade_parcels entry are created
-- in the sender checkpoint transaction. Requests are private, one-use offers.
CREATE TABLE IF NOT EXISTS b1_gifts (
    op TEXT PRIMARY KEY,
    sender BLOB NOT NULL REFERENCES avatars(id),
    recipient BLOB NOT NULL REFERENCES avatars(id),
    kind TEXT NOT NULL CHECK (kind IN ('beg','donate','gift','present')),
    item INTEGER NOT NULL CHECK (item > 0),
    amount INTEGER NOT NULL CHECK (amount > 0),
    stamp INTEGER NOT NULL,
    day INTEGER NOT NULL,
    anonymous INTEGER NOT NULL CHECK (anonymous IN (0,1)),
    fulfilled INTEGER NOT NULL DEFAULT 0 CHECK (fulfilled IN (0,1)),
    CHECK (sender != recipient)
);
CREATE INDEX IF NOT EXISTS b1_gifts_sent ON b1_gifts(sender, day, kind, item);
CREATE INDEX IF NOT EXISTS b1_gifts_inbox ON b1_gifts(recipient, day, kind, item);

-- FriendFavorProp.favors is projected to both owners from one symmetric row.
-- No client message can set verified_level. Keep it distinct from raw points.
CREATE TABLE IF NOT EXISTS b1_friend_favor (
    first_id BLOB NOT NULL,
    second_id BLOB NOT NULL,
    points INTEGER NOT NULL DEFAULT 0 CHECK (points >= 0),
    verified_level INTEGER NOT NULL DEFAULT 0 CHECK (verified_level >= 0),
    PRIMARY KEY(first_id,second_id),
    FOREIGN KEY(first_id,second_id) REFERENCES friend_pairs(first_id,second_id) ON DELETE CASCADE,
    CHECK(first_id < second_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS b1_favor_second ON b1_friend_favor(second_id);
