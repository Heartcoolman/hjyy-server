"""SQLite storage for peddler/market listings and player auctions. server-only draft.

Every function takes a connection and only uses positional row access, so the
same code runs on the main connection (db.chat) and inside a property
transaction (commit_properties extra_commit). Nothing here begins or commits
unless it is wrapped in `immediate`. Conditional updates make double purchase,
double refund and double claim impossible: the loser sees rowcount 0.

SCHEMA also supports isolated tests without the shared migration runner.
"""
import json

LISTING_COLUMNS = ('sale_id', 'module', 'seller', 'seller_name', 'stuff_no', 'kind', 'item',
                   'count', 'wc', 'price', 'money', 'money_type', 'up_all', 'ts', 'delay',
                   'heat', 'last_deal_ts')
LOT_COLUMNS = ('lot_id', 'seller', 'seller_name', 'stuff_no', 'serial_id', 'class_id', 'cnt',
               'flag', 'start_time', 'end_time', 'extend_total', 'start_price', 'money_type',
               'price', 'bidder', 'bidder_name', 'paid', 'status')
OPEN, SOLD, UNSOLD = 0, 1, 2
HELD, REFUNDED, WON = 0, 1, 2

SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS trade_listings (
        sale_id TEXT PRIMARY KEY, module TEXT NOT NULL, seller BLOB NOT NULL,
        seller_name TEXT NOT NULL, stuff_no INTEGER NOT NULL, kind TEXT NOT NULL,
        item TEXT NOT NULL, count INTEGER NOT NULL CHECK(count>0),
        wc INTEGER NOT NULL CHECK(wc>=0), price INTEGER NOT NULL CHECK(price>0),
        money INTEGER NOT NULL DEFAULT 0 CHECK(money>=0), money_type INTEGER NOT NULL,
        up_all INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL, delay INTEGER NOT NULL DEFAULT 0,
        heat INTEGER NOT NULL DEFAULT 0, last_deal_ts INTEGER NOT NULL DEFAULT 0)''',
    'CREATE INDEX IF NOT EXISTS trade_listings_stuff ON trade_listings(module, stuff_no, price)',
    'CREATE INDEX IF NOT EXISTS trade_listings_seller ON trade_listings(seller, module)',
    '''CREATE TABLE IF NOT EXISTS trade_favors (
        owner BLOB NOT NULL, module TEXT NOT NULL, fav TEXT NOT NULL,
        PRIMARY KEY(owner, module, fav))''',
    '''CREATE TABLE IF NOT EXISTS trade_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, owner BLOB NOT NULL, module TEXT NOT NULL,
        side TEXT NOT NULL, record TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS auction_lots (
        lot_id TEXT PRIMARY KEY, seller BLOB NOT NULL, seller_name TEXT NOT NULL,
        stuff_no INTEGER NOT NULL, serial_id INTEGER NOT NULL, class_id INTEGER NOT NULL,
        cnt INTEGER NOT NULL CHECK(cnt>0), flag TEXT NOT NULL, start_time INTEGER NOT NULL,
        end_time INTEGER NOT NULL, extend_total INTEGER NOT NULL DEFAULT 0,
        start_price INTEGER NOT NULL, money_type INTEGER NOT NULL, price INTEGER NOT NULL,
        bidder BLOB, bidder_name TEXT NOT NULL DEFAULT '', paid TEXT NOT NULL DEFAULT '[]',
        status INTEGER NOT NULL DEFAULT 0)''',
    'CREATE INDEX IF NOT EXISTS auction_lots_open ON auction_lots(status, stuff_no, end_time)',
    '''CREATE TABLE IF NOT EXISTS auction_bids (
        id INTEGER PRIMARY KEY AUTOINCREMENT, lot_id TEXT NOT NULL, bidder BLOB NOT NULL,
        bidder_name TEXT NOT NULL, price INTEGER NOT NULL, paid TEXT NOT NULL,
        state INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL)''',
    'CREATE INDEX IF NOT EXISTS auction_bids_lot ON auction_bids(lot_id, id)',
    # Mail to post after the owning transaction commits. key is the mail idempotency key.
    '''CREATE TABLE IF NOT EXISTS trade_outbox (
        key TEXT PRIMARY KEY, owner BLOB NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
        reward TEXT NOT NULL, ts INTEGER NOT NULL, template INTEGER NOT NULL DEFAULT 0,
        sent INTEGER NOT NULL DEFAULT 0)''',
    # Escrow owed to a character that mail cannot carry (black coin, bound or
    # instance items, history). Credited inside that character's own transaction.
    '''CREATE TABLE IF NOT EXISTS trade_parcels (
        key TEXT PRIMARY KEY, owner BLOB NOT NULL, payload TEXT NOT NULL,
        claimed INTEGER NOT NULL DEFAULT 0)''',
    'CREATE INDEX IF NOT EXISTS trade_parcels_owner ON trade_parcels(owner, claimed)',
)


def ensure_schema(db):
    """Idempotent. Plain CREATE statements, so an open transaction is not committed."""
    for statement in SCHEMA:
        db.execute(statement)


def immediate(db, operation, *args):
    """Run a standalone write on the main connection in one BEGIN IMMEDIATE transaction."""
    with db:
        db.execute('BEGIN IMMEDIATE')
        return operation(db, *args)


# Instance attributes contain int dictionary keys (gem slots), which JSON would
# turn into strings. Dictionaries are stored as tagged pair lists instead.
def pack(value):
    def encode(node):
        if isinstance(node, dict):
            return {'d': [[key, encode(item)] for key, item in node.items()]}
        if isinstance(node, (list, tuple)):
            return [encode(item) for item in node]
        return node
    return json.dumps(encode(value), ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def unpack(text):
    def decode(node):
        if isinstance(node, dict):
            return {key: decode(item) for key, item in node['d']}
        if isinstance(node, list):
            return [decode(item) for item in node]
        return node
    return decode(json.loads(text))


def _rows(db, columns, table, where, args):
    sql = f'SELECT {",".join(columns)} FROM {table} {where}'
    return [dict(zip(columns, tuple(row))) for row in db.execute(sql, args)]


def _insert(db, table, columns, values):
    db.execute(f'INSERT INTO {table}({",".join(columns)}) VALUES ({",".join("?" * len(columns))})',
               tuple(values[name] for name in columns))


def _changed(db, sql, args):
    return db.execute(sql, args).rowcount == 1


# ---------------------------------------------------------------- listings

def add_listing(db, listing):
    _insert(db, 'trade_listings', LISTING_COLUMNS, listing)


def listing(db, module, sale_id):
    found = _rows(db, LISTING_COLUMNS, 'trade_listings', 'WHERE module=? AND sale_id=?',
                  (module, sale_id))
    return found[0] if found else None


def seller_listings(db, module, seller):
    return _rows(db, LISTING_COLUMNS, 'trade_listings',
                 'WHERE module=? AND seller=? ORDER BY ts, sale_id', (module, seller))


def stuff_listings(db, module, stuff_no, ts_after, ts_until, seller=None):
    """Unsold stock listed in (ts_after, ts_until], optionally without one seller."""
    where = 'WHERE module=? AND stuff_no=? AND wc>0 AND ts>? AND ts<=?'
    args = [module, stuff_no, ts_after, ts_until]
    if seller is not None:
        where += ' AND seller!=?'
        args.append(seller)
    return _rows(db, LISTING_COLUMNS, 'trade_listings', where, args)


def take(db, module, sale_id, buyer, amount, price, listed_ts, income, now):
    """Sell `amount` units only if stock, price and listing time are unchanged."""
    return _changed(db, 'UPDATE trade_listings SET wc=wc-?, money=money+?, heat=heat+1, '
                        'last_deal_ts=? WHERE module=? AND sale_id=? AND seller!=? '
                        'AND wc>=? AND price=? AND ts=?',
                    (amount, income, now, module, sale_id, buyer, amount, price, listed_ts))


def claim_money(db, sale_id, seller, amount):
    return _changed(db, 'UPDATE trade_listings SET money=0 WHERE sale_id=? AND seller=? '
                        'AND money=? AND money>0', (sale_id, seller, amount))


def withdraw(db, sale_id, seller, stock):
    """Return unsold stock to the seller. Proceeds stay until drawn."""
    return _changed(db, 'UPDATE trade_listings SET wc=0 WHERE sale_id=? AND seller=? AND wc=? '
                        'AND wc>0', (sale_id, seller, stock))


def reprice(db, sale_id, seller, stock, price, ts, delay):
    return _changed(db, 'UPDATE trade_listings SET price=?, ts=?, delay=? '
                        'WHERE sale_id=? AND seller=? AND wc=? AND wc>0',
                    (price, ts, delay, sale_id, seller, stock))


def prune(db, sale_id):
    db.execute('DELETE FROM trade_listings WHERE sale_id=? AND wc=0 AND money=0', (sale_id,))


# ---------------------------------------------------------- favors, history

def set_favor(db, owner, module, fav, mark):
    if mark:
        db.execute('INSERT OR IGNORE INTO trade_favors VALUES (?,?,?)', (owner, module, fav))
    else:
        db.execute('DELETE FROM trade_favors WHERE owner=? AND module=? AND fav=?',
                   (owner, module, fav))


def favors(db, owner, module):
    return [row[0] for row in db.execute(
        'SELECT fav FROM trade_favors WHERE owner=? AND module=? ORDER BY rowid', (owner, module))]


def add_history(db, owner, module, side, record, limit):
    db.execute('INSERT INTO trade_history(owner,module,side,record) VALUES (?,?,?,?)',
               (owner, module, side, pack(record)))
    db.execute('DELETE FROM trade_history WHERE owner=? AND module=? AND side=? AND id NOT IN '
               '(SELECT id FROM trade_history WHERE owner=? AND module=? AND side=? '
               'ORDER BY id DESC LIMIT ?)',
               (owner, module, side, owner, module, side, limit))


def history(db, owner, module, side):
    return [unpack(row[0]) for row in db.execute(
        'SELECT record FROM trade_history WHERE owner=? AND module=? AND side=? ORDER BY id',
        (owner, module, side))]


# ----------------------------------------------------------------- auctions

def add_lot(db, lot):
    _insert(db, 'auction_lots', LOT_COLUMNS, lot)


def lot(db, lot_id):
    found = _rows(db, LOT_COLUMNS, 'auction_lots', 'WHERE lot_id=?', (lot_id,))
    return found[0] if found else None


def open_lots(db, now, *, stuff_no=None, seller=None, bidder=None):
    where, args = 'WHERE status=? AND end_time>?', [OPEN, now]
    for column, value in (('stuff_no', stuff_no), ('seller', seller), ('bidder', bidder)):
        if value is not None:
            where += f' AND {column}=?'
            args.append(value)
    return _rows(db, LOT_COLUMNS, 'auction_lots', where + ' ORDER BY start_time DESC, lot_id', args)


def due_lots(db, now):
    return _rows(db, LOT_COLUMNS, 'auction_lots',
                 'WHERE status=? AND end_time<=? ORDER BY end_time, lot_id', (OPEN, now))


def lot_count(db, *, stuff_no=None, class_id=None, seller=None):
    """Unsettled lots, including ones past their end that still hold escrow."""
    where, args = 'WHERE status=?', [OPEN]
    for column, value in (('stuff_no', stuff_no), ('class_id', class_id), ('seller', seller)):
        if value is not None:
            where += f' AND {column}=?'
            args.append(value)
    return db.execute(f'SELECT COUNT(*) FROM auction_lots {where}', args).fetchone()[0]


def outbid(db, lot_id, previous_price, previous_bidder, *, price, bidder, bidder_name, paid,
           end_time, extend_total, now):
    """Replace the highest bid only if nobody else moved it since it was read."""
    return _changed(db, 'UPDATE auction_lots SET price=?, bidder=?, bidder_name=?, paid=?, '
                        'end_time=?, extend_total=? WHERE lot_id=? AND status=? AND price=? '
                        'AND bidder IS ? AND end_time>? AND seller!=?',
                    (price, bidder, bidder_name, pack(paid), end_time, extend_total, lot_id, OPEN,
                     previous_price, previous_bidder, now, bidder))


def close_lot(db, lot_id, status, price, bidder):
    return _changed(db, 'UPDATE auction_lots SET status=? WHERE lot_id=? AND status=? '
                        'AND price=? AND bidder IS ?', (status, lot_id, OPEN, price, bidder))


def add_bid(db, lot_id, bidder, bidder_name, price, paid, now):
    db.execute('INSERT INTO auction_bids(lot_id,bidder,bidder_name,price,paid,state,ts) '
               'VALUES (?,?,?,?,?,?,?)', (lot_id, bidder, bidder_name, price, pack(paid), HELD, now))
    return db.execute('SELECT last_insert_rowid()').fetchone()[0]


def held_bid(db, lot_id):
    row = db.execute('SELECT id,bidder,price,paid FROM auction_bids WHERE lot_id=? AND state=? '
                     'ORDER BY id DESC LIMIT 1', (lot_id, HELD)).fetchone()
    return None if row is None else dict(id=row[0], bidder=row[1], price=row[2],
                                         paid=unpack(row[3]))


def finish_bid(db, bid_id, state):
    """A held bid leaves escrow exactly once."""
    return _changed(db, 'UPDATE auction_bids SET state=? WHERE id=? AND state=?',
                    (state, bid_id, HELD))


def bids(db, lot_id):
    return [dict(bidder=row[0], price=row[1], state=row[2]) for row in db.execute(
        'SELECT bidder,price,state FROM auction_bids WHERE lot_id=? ORDER BY id', (lot_id,))]


# --------------------------------------------------------- outbox, parcels

def queue_mail(db, key, owner, title, content, reward, now, template=0):
    db.execute('INSERT OR IGNORE INTO trade_outbox(key,owner,title,content,reward,ts,template) '
               'VALUES (?,?,?,?,?,?,?)', (key, owner, title, content, pack(reward), now, template))


def unsent_mail(db):
    return [dict(key=row[0], owner=row[1], title=row[2], content=row[3], reward=unpack(row[4]),
                 ts=row[5], template=row[6]) for row in db.execute(
        'SELECT key,owner,title,content,reward,ts,template FROM trade_outbox WHERE sent=0 '
        'ORDER BY rowid')]


def mark_sent(db, key):
    db.execute('UPDATE trade_outbox SET sent=1 WHERE key=?', (key,))


def queue_parcel(db, key, owner, payload):
    db.execute('INSERT OR IGNORE INTO trade_parcels(key,owner,payload) VALUES (?,?,?)',
               (key, owner, pack(payload)))


def parcels(db, owner):
    return [(row[0], unpack(row[1])) for row in db.execute(
        'SELECT key,payload FROM trade_parcels WHERE owner=? AND claimed=0 ORDER BY rowid',
        (owner,))]


def claim_parcel(db, key, owner):
    return _changed(db, 'UPDATE trade_parcels SET claimed=1 WHERE key=? AND owner=? AND claimed=0',
                    (key, owner))
