-- Local GM history. A revision is immutable; MAX(revision) is the live plan.
-- Old batches (including awards and stock) are intentionally never cascaded.
CREATE TABLE IF NOT EXISTS p12_festival_publication (
    instance TEXT NOT NULL, revision INTEGER NOT NULL CHECK (revision > 0),
    batch TEXT NOT NULL, action TEXT NOT NULL CHECK (action IN ('new','restore','stop')),
    plan TEXT NOT NULL, created INTEGER NOT NULL,
    PRIMARY KEY (instance,revision)
) WITHOUT ROWID;

-- Empty owner is the realm-wide counter. Player keys are the stable 12-byte PID.
CREATE TABLE IF NOT EXISTS p12_festival_counter (
    batch TEXT NOT NULL, festival INTEGER NOT NULL, owner BLOB NOT NULL,
    kind TEXT NOT NULL, ref INTEGER NOT NULL, period INTEGER NOT NULL,
    amount INTEGER NOT NULL CHECK (amount >= 0),
    PRIMARY KEY (batch,festival,owner,kind,ref,period)
) WITHOUT ROWID;

-- Receipt, stock, and property checkpoint are written by the SAME transaction.
CREATE TABLE IF NOT EXISTS p12_festival_receipt (
    batch TEXT NOT NULL, festival INTEGER NOT NULL, owner BLOB NOT NULL,
    operation TEXT NOT NULL, instance TEXT NOT NULL, revision INTEGER NOT NULL,
    kind TEXT NOT NULL, ref INTEGER NOT NULL, created INTEGER NOT NULL, result TEXT NOT NULL,
    PRIMARY KEY (batch,festival,owner,operation),
    FOREIGN KEY (instance,revision) REFERENCES p12_festival_publication (instance,revision)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS p12_festival_owner
    ON p12_festival_receipt (owner,instance,revision,created);
