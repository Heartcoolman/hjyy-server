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
