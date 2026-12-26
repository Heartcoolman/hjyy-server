-- TW 63.1.1.79 SaleServiceBase:91-110. Post, fill, cancel and collect
-- run inside the payer's checkpoint transaction. Keep closed rows for the
-- shared weekly quota and audit. A fill owns exactly one escrowed item record.
CREATE TABLE IF NOT EXISTS p12_purchase (
    req_id TEXT PRIMARY KEY,
    shop TEXT NOT NULL CHECK (shop IN ('market', 'peddler')),
    buyer BLOB NOT NULL,
    stuff_no INTEGER NOT NULL,
    price INTEGER NOT NULL CHECK (price > 0),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    remaining INTEGER NOT NULL CHECK (remaining BETWEEN 0 AND quantity),
    ts INTEGER NOT NULL,
    pub_days INTEGER NOT NULL CHECK (pub_days > 0),
    refresh_ts INTEGER NOT NULL,
    closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS p12_purchase_owner ON p12_purchase(buyer, shop, closed);
CREATE INDEX IF NOT EXISTS p12_purchase_week ON p12_purchase(buyer, refresh_ts);
CREATE TABLE IF NOT EXISTS p12_purchase_fill (
    id INTEGER PRIMARY KEY,
    req_id TEXT NOT NULL REFERENCES p12_purchase(req_id),
    seller BLOB NOT NULL,
    ts INTEGER NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    income INTEGER NOT NULL CHECK (income >= 0),
    bag TEXT NOT NULL,
    item TEXT NOT NULL,
    claimed INTEGER NOT NULL DEFAULT 0 CHECK (claimed IN (0, 1))
);
CREATE INDEX IF NOT EXISTS p12_purchase_unclaimed ON p12_purchase_fill(req_id, claimed);
