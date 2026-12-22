"""Exercise version transitions against independent connections to a private database."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from hjyy.protocol.entity_id import new_id
from hjyy.sync.live import LIVE, LIVE_VERSION, MIGRATIONS
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints, Conflict


class Migration(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(tmp) / 'test.sqlite'
        self.db = self.enterContext(Checkpoints(self.path))
        self.entity = new_id()
        self.item = new_id().hex()
        self.doc = {'base': {'level': 1}, 'normal_stuffs_data': {
            self.item: dict(No=313001, wrap_count=3, index=1)}}
        self.old = self.db.load(self.entity, 1, LIVE, 1, self.doc)
        self.receipt = self.db.execute(self.entity, self.old, 'grant', lambda _: b'awarded')

    def row(self):
        return self.db.db.execute('SELECT * FROM sync_state').fetchone()

    def upgrade(self, **kwargs):
        return self.db.load(self.entity, 2, LIVE, LIVE_VERSION, {},
                            migrations=MIGRATIONS, **kwargs)

    def test_upgrade_once_keeps_items_and_receipts_across_reopen(self):
        upgraded = self.upgrade()
        self.assertEqual(upgraded.revision, 2)
        self.assertEqual(upgraded.snapshot(View.STORE),
                         dict(self.doc, tasks_data={}, tasks_finish_map={}))
        self.assertEqual(self.db.pending(self.entity), [self.receipt])
        saved = self.row()
        self.assertEqual(saved[1:3], (LIVE_VERSION, 2))
        with Checkpoints(self.path) as other:
            current = other.load(self.entity, 3, LIVE, LIVE_VERSION, {},
                                 migrations=MIGRATIONS)
            self.assertEqual(other.execute(self.entity, current, 'grant', lambda _: self.fail()),
                             self.receipt)
            self.assertEqual(current.snapshot(View.STORE), upgraded.snapshot(View.STORE))
        self.assertEqual(self.row(), saved)
        with self.assertRaises(Conflict):
            self.db.execute(self.entity, self.old, 'stale', lambda _: b'')

    def test_invalid_restore_and_storage_failure_leave_original_untouched(self):
        saved = self.row()
        with self.assertRaises(ValueError):
            self.upgrade(post_restore=lambda doc: doc['base'].update(level='bad'))
        self.assertEqual(self.row(), saved)
        self.db.db.execute("""CREATE TRIGGER failed BEFORE UPDATE ON sync_state BEGIN
                              SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.upgrade()
        self.assertFalse(self.db.db.in_transaction)
        self.assertEqual(self.row(), saved)
        self.db.db.execute('DROP TRIGGER failed')
        self.assertEqual(self.upgrade().version, LIVE_VERSION)

    def test_another_writer_wins_during_validation(self):
        with Checkpoints(self.path) as other:
            def race(_):
                other.execute(self.entity, self.old.fork(), 'second', lambda state: b'accepted')

            with self.assertRaises(Conflict):
                self.upgrade(post_restore=race)
            self.assertEqual(self.row()[1:3], (1, 2))
        self.assertEqual(self.upgrade().revision, 3)

    def test_unreviewed_versions_fail_without_rewrite(self):
        saved = self.row()
        with self.assertRaises(Conflict):
            self.db.load(self.entity, 2, LIVE, LIVE_VERSION + 1, {}, migrations=MIGRATIONS)
        self.assertEqual(self.row(), saved)
        self.upgrade()
        saved = self.row()
        with self.assertRaises(Conflict):
            self.db.load(self.entity, 2, LIVE, 1, {}, migrations=MIGRATIONS)
        self.assertEqual(self.row(), saved)
