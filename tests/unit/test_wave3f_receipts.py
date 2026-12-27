"""Receipt retention in isolated SQLite files, server-only draft."""
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from hjyy.sync.avatar import AVATAR, SCHEMA_VERSION, initial_state
from hjyy.sync.store import Checkpoints, RETRY_WINDOW


class ReceiptRetention(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'receipts.sqlite'
        self.owner = bytes(range(12))

    def test_long_run_late_ack_and_restart(self):
        owner, session = self.owner, uuid4().hex
        permanent = ('gm:grant:' + session, 'gm:batch:' + session, 'batch:' + session,
                     'email.claim.' + session, 'dungeon:grant:' + session,
                     'p12:festival:' + session, 'trade.' + session + '.batch', 'opaque')
        pending, durable = [], []
        with Checkpoints(self.path) as store:
            props = store.load(owner, 1, AVATAR, SCHEMA_VERSION, initial_state())

            def commit(key):
                return store.execute(owner, props, key, lambda _: key.encode())

            for key in permanent:
                durable.append(commit(key))
                store.delivered(durable[-1])
            frames = ('trade', 'b1bag', 'b1skill', 'p10items.single', 'p10a', 'p12b1')
            for i in range(1, 4097):
                prefix = frames[(i // 2 - 1) % len(frames)]
                receipt = commit(uuid4().hex if i % 2 else f'{prefix}.{session}.{i}')
                if i % 257 == 1:
                    pending.append(receipt)
                    store.delivered(replace(receipt, result=b'stale'))
                else:
                    store.delivered(receipt)
                if i % 1024 == 0:
                    count, = store.db.execute('SELECT count(*) FROM sync_results').fetchone()
                    self.assertLessEqual(count - len(durable) - len(pending), RETRY_WINDOW + 31)
            late = pending.pop(0)
            store.delivered(late)
            store.delivered(late)
            store.prune_delivered(owner)
            self.assertEqual(store.db.execute('SELECT count(*) FROM sync_results').fetchone()[0],
                             RETRY_WINDOW + len(durable) + len(pending))
            self.assertEqual(store.pending(owner), pending)
        with Checkpoints(self.path) as store:
            props = store.load(owner, 2, AVATAR, SCHEMA_VERSION, initial_state())
            self.assertEqual(store.pending(owner), pending)
            for original in (*durable, *pending, receipt, late):
                again = store.execute(owner, props, original.operation,
                                      lambda _: self.fail('duplicate mutation'))
                self.assertEqual(again, original)
            self.assertEqual(props.revision, 4096 + len(permanent))
            self.assertIsNone(store.receipt(owner, f'trade.{session}.2'))

    def test_legacy_upgrade_index_and_bounded_cleanup_by_owner(self):
        owner, other = self.owner, b'x' * 12
        keys = [uuid4().hex for _ in range(5)]
        db = sqlite3.connect(self.path)
        with db:
            db.execute('''CREATE TABLE sync_results(entity BLOB NOT NULL, operation TEXT NOT NULL,
                       revision INTEGER NOT NULL, result BLOB NOT NULL, delivered INTEGER NOT NULL
                       DEFAULT 0, PRIMARY KEY(entity,operation))''')
            for pid in (owner, other):
                db.executemany('INSERT INTO sync_results VALUES (?,?,?,?,?)',
                               [(pid, k, i, b'ok', int(i != 1)) for i, k in enumerate(keys)])
                db.execute('INSERT INTO sync_results VALUES (?,?,?,?,?)',
                           (pid, 'gm:batch:' + keys[0], 8, b'paid', 1))
        db.close()
        for i in (0, 2):
            with Checkpoints(self.path) as store:
                self.assertEqual([r.operation for r in store.pending(owner)], [keys[1]])
                plan = store.db.execute('''EXPLAIN QUERY PLAN SELECT operation,revision,result
                    FROM sync_results WHERE entity=? AND delivered=0 ORDER BY revision,rowid''',
                                        (owner,)).fetchall()
                self.assertIn('sync_results_pending', str(plan))
                self.assertNotIn('TEMP B-TREE', str(plan))
                self.assertEqual(store.prune_delivered(owner, keep=2, limit=1), 1)
                self.assertIsNone(store.receipt(owner, keys[i]))
                self.assertIsNotNone(store.receipt(owner, 'gm:batch:' + keys[0]))
                self.assertTrue(all(store.receipt(other, k) for k in keys))
                with self.assertRaises(ValueError):
                    store.prune_delivered(owner, keep=0)
        with Checkpoints(self.path) as store:
            self.assertEqual(store.prune_delivered(owner, keep=2), 0)
            self.assertEqual([bool(store.receipt(owner, k)) for k in keys],
                             [False, True, False, True, True])
