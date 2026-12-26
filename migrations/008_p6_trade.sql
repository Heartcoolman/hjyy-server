-- Wave P6 escrow and auction storage; server-only draft.
CREATE TABLE IF NOT EXISTS trade_listings (
        sale_id TEXT PRIMARY KEY, module TEXT NOT NULL, seller BLOB NOT NULL,
        seller_name TEXT NOT NULL, stuff_no INTEGER NOT NULL, kind TEXT NOT NULL,
        item TEXT NOT NULL, count INTEGER NOT NULL CHECK(count>0),
        wc INTEGER NOT NULL CHECK(wc>=0), price INTEGER NOT NULL CHECK(price>0),
        money INTEGER NOT NULL DEFAULT 0 CHECK(money>=0), money_type INTEGER NOT NULL,
        up_all INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL, delay INTEGER NOT NULL DEFAULT 0,
        heat INTEGER NOT NULL DEFAULT 0, last_deal_ts INTEGER NOT NULL DEFAULT 0);

CREATE INDEX IF NOT EXISTS trade_listings_stuff ON trade_listings(module, stuff_no, price);

CREATE INDEX IF NOT EXISTS trade_listings_seller ON trade_listings(seller, module);

CREATE TABLE IF NOT EXISTS trade_favors (
        owner BLOB NOT NULL, module TEXT NOT NULL, fav TEXT NOT NULL,
        PRIMARY KEY(owner, module, fav));

CREATE TABLE IF NOT EXISTS trade_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, owner BLOB NOT NULL, module TEXT NOT NULL,
        side TEXT NOT NULL, record TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS auction_lots (
        lot_id TEXT PRIMARY KEY, seller BLOB NOT NULL, seller_name TEXT NOT NULL,
        stuff_no INTEGER NOT NULL, serial_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
        cnt INTEGER NOT NULL CHECK(cnt>0), flag TEXT NOT NULL, start_time INTEGER NOT NULL,
        end_time INTEGER NOT NULL, extend_total INTEGER NOT NULL DEFAULT 0,
        start_price INTEGER NOT NULL, money_type INTEGER NOT NULL, price INTEGER NOT NULL,
        bidder BLOB, bidder_name TEXT NOT NULL DEFAULT '', paid TEXT NOT NULL DEFAULT '[]',
        status INTEGER NOT NULL DEFAULT 0);

CREATE INDEX IF NOT EXISTS auction_lots_open ON auction_lots(status, stuff_no, end_time);

CREATE TABLE IF NOT EXISTS auction_bids (
        id INTEGER PRIMARY KEY AUTOINCREMENT, lot_id TEXT NOT NULL, bidder BLOB NOT NULL,
        bidder_name TEXT NOT NULL, price INTEGER NOT NULL, paid TEXT NOT NULL,
        state INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL);

CREATE INDEX IF NOT EXISTS auction_bids_lot ON auction_bids(lot_id, id);

CREATE TABLE IF NOT EXISTS trade_outbox (
        key TEXT PRIMARY KEY, owner BLOB NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
        reward TEXT NOT NULL, ts INTEGER NOT NULL, template INTEGER NOT NULL DEFAULT 0,
        sent INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS trade_parcels (
        key TEXT PRIMARY KEY, owner BLOB NOT NULL, payload TEXT NOT NULL,
        claimed INTEGER NOT NULL DEFAULT 0);

CREATE INDEX IF NOT EXISTS trade_parcels_owner ON trade_parcels(owner, claimed);
