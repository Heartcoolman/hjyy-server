"""Local festival publications, per-batch progress and replayable outcomes.

SERVER_DRAFT_POLICY. These identifiers and quotas are local to the GM system.
No client schema or player data is stored in a publication.
"""
from dataclasses import dataclass
import json
from uuid import uuid4

from hjyy.services.p12_festival_catalog import InvalidPlan


@dataclass(frozen=True, slots=True)
class Publication:
    instance: str
    revision: int
    batch: str
    action: str
    plan: str


def current(db):
    rows = db.execute("""
        SELECT instance,revision,batch,action,plan FROM p12_festival_publication
        JOIN (SELECT instance,MAX(revision) AS revision FROM p12_festival_publication
              GROUP BY instance) USING (instance,revision)
        ORDER BY instance""")
    return {r[0]: Publication(*r) for r in rows}


def publish(db, instance, revision, action, plan, now, validate):
    """Serialize competing administrators, including restarts and duplicate sends."""
    db.execute('BEGIN IMMEDIATE')
    try:
        active = current(db)
        last = active.get(instance)
        if last and revision <= last.revision:
            previous = db.execute(
                'SELECT action,plan FROM p12_festival_publication WHERE instance=? AND revision=?',
                (instance, revision)).fetchone()
            if (not previous or previous[0] != action
                    or (action != 'stop' and previous[1] != plan)):
                raise InvalidPlan('修订号已使用，修改内容时请提高修订号')
            db.rollback()
            return active, False
        if action == 'stop':
            if last is None:
                raise InvalidPlan('找不到要停止的实例')
            plan = last.plan
        batch = uuid4().hex if last is None or action == 'new' else last.batch
        active[instance] = Publication(instance, revision, batch, action, plan)
        validate(active)
        db.execute("""INSERT INTO p12_festival_publication
                   (instance,revision,batch,action,plan,created) VALUES (?,?,?,?,?,?)""",
                   (instance, revision, batch, action, plan, now))
        db.commit()
        return active, True
    except BaseException:
        db.rollback()
        raise


def _require_current(db, publication):
    row = db.execute("""SELECT revision,batch,action FROM p12_festival_publication
                     WHERE instance=? ORDER BY revision DESC LIMIT 1""",
                     (publication.instance,)).fetchone()
    if not row or row[0] != publication.revision or row[1] != publication.batch or row[2] == 'stop':
        raise InvalidPlan('节日实例已切换或关闭')


class Ledger:
    """Detached counter deltas. Never write during reward generation.

    Counters use period=0 for the entire batch. A day is a Taipei calendar
    ordinal after the table reset time. Batches and event IDs scope both the
    personal and shared counters. A byte-empty owner selects the latter.
    """
    def __init__(self, publication, festival, owner, values):
        self.publication = publication
        self.key = (publication.batch, festival, owner)
        self.before = values
        self.values = dict(values)

    def get(self, kind, ref, period=0, *, shared=False):
        return self.values.get((b'' if shared else self.key[2], kind, ref, period), 0)

    def put(self, kind, ref, amount, period=0, *, shared=False):
        self.values[b'' if shared else self.key[2], kind, ref, period] = amount

    def add(self, kind, ref, delta, period=0, *, shared=False):
        val = self.get(kind, ref, period, shared=shared) + delta
        self.put(kind, ref, val, period, shared=shared)
        return val

    def items(self, name):
        for (actor, kind, ref, period), quantity in self.values.items():
            if kind == name and actor == self.key[2]:
                yield ref, period, quantity

    def commit(self, db, owner, operation, kind, ref, now, payload):
        if not db.in_transaction or self.key[2] != owner:
            raise RuntimeError('Festival actions require the owning checkpoint transaction')
        pub = self.publication
        _require_current(db, pub)
        for key, amount in self.values.items():
            previous = self.before.get(key)
            if amount == previous:
                continue
            index = (*self.key[:2], *key)
            if previous is None:
                n = db.execute("""INSERT INTO p12_festival_counter
                               (batch,festival,owner,kind,ref,period,amount)
                               VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                               (*index, amount)).rowcount
            else:
                n = db.execute("""UPDATE p12_festival_counter SET amount=?
                               WHERE batch=? AND festival=? AND owner=? AND kind=? AND ref=?
                               AND period=? AND amount=?""", (amount, *index, previous)).rowcount
            if n != 1:
                raise InvalidPlan('库存或进度已更新，请刷新后再试')
        db.execute("""INSERT INTO p12_festival_receipt
                   (batch,festival,owner,operation,instance,revision,kind,ref,created,result)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                   (*self.key, operation, pub.instance, pub.revision, kind, ref, now, payload))


def read(db, pub, festival, owner):
    _require_current(db, pub)
    rows = db.execute("""SELECT owner,kind,ref,period,amount FROM p12_festival_counter
                      WHERE batch=? AND festival=? AND owner IN (?,x'')""",
                      (pub.batch, festival, owner))
    return Ledger(pub, festival, owner, {tuple(row[:4]): row[4] for row in rows})


def attend(db, windows, owner, day):
    """One sign-in per actual online day. Never retroactively count offline days."""
    with db:
        for pub, festival, signins in windows:
            _require_current(db, pub)
            for mode in signins:
                db.execute("""INSERT INTO p12_festival_counter
                           (batch,festival,owner,kind,ref,period,amount)
                           VALUES (?,?,?,'login',?,?,1) ON CONFLICT DO NOTHING""",
                           (pub.batch, festival, owner, mode, day))
        return [read(db, p, festival, owner) for p, festival, _ in windows]


def prior(db, pub, festival, owner, operation):
    old = db.execute("""SELECT result FROM p12_festival_receipt
                      WHERE batch=? AND festival=? AND owner=? AND operation=?""",
                     (pub.batch, festival, owner, operation)).fetchone()
    return json.loads(old[0]) if old else None
