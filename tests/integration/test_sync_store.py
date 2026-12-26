"""Use a new temporary SQLite file for every scenario. Never touch the manual save."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from hjyy.sync.avatar import AVATAR, SCHEMA_VERSION, initial_state
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints, Conflict

PID = bytes(range(12))
OTHER = b'x' * 12


def award(state):
    item = state['normal_stuffs_data'].setdefault(b'loot', {'No': 8, 'wrap_count': 0})
    item['wrap_count'] += 1
    return b'awarded'


class SyncStore(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'offline.sqlite3'

    def load(self, db, pid=PID, guid=1):
        return db.load(pid, guid, AVATAR, SCHEMA_VERSION, initial_state())

    def test_replay_once_after_lost_reply(self):
        with Checkpoints(self.path) as db:
            p = self.load(db)
            receipt = db.execute(PID, p, 'reward-1', award)
            self.assertEqual(p.revision, 1)
            self.assertEqual(db.pending(PID), [receipt])
        with Checkpoints(self.path) as db:
            p = self.load(db, guid=92)
            result = db.execute(PID, p, 'reward-1', lambda _: self.fail('duplicate callback'))
            self.assertEqual(receipt, result)
            self.assertEqual(p.snapshot(View.OWNER)['normal_stuffs_data'][b'loot']['wrap_count'], 1)
            db.delivered(result)
            self.assertEqual(db.pending(PID), [])
            self.assertEqual(db.execute(PID, p, 'reward-1', award), result)
            self.assertEqual(db.pending(PID), [])
            other = self.load(db, pid=OTHER, guid=2)
            self.assertEqual(db.execute(OTHER, other, 'reward-1', award).revision, 1)
            self.assertEqual(db.pending(PID), [])

    def test_rollback_on_response_insert_failure(self):
        with Checkpoints(self.path) as db:
            p = self.load(db)
            db.execute(PID, p, 'first', award)
            me = p.join('me', 1, 1)
            p.sent(p.prepare(me))
            before = p.snapshot(View.STORE)
            db.db.execute("""CREATE TRIGGER fail_outbox BEFORE INSERT ON sync_results
                             BEGIN SELECT RAISE(ABORT, 'simulated storage error'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(PID, p, 'rollback', award)
            self.assertEqual(self.load(db).snapshot(View.STORE), before)
            self.assertEqual(p.snapshot(View.STORE), before)
            self.assertIsNone(p.prepare(me))
            self.assertIsNone(db.receipt(PID, 'rollback'))
            self.assertEqual(p.revision, 1)
            db.db.execute('DROP TRIGGER fail_outbox')
            self.assertEqual(db.execute(PID, p, 'rollback', award).revision, 2)

    def test_preserve_key_types_and_drop_private_runtime_data(self):
        def change(state):
            state['aoi_data']['tag'] = 'must-not-be-saved'
            state['equip_views']['dress_views'][2] = {'index': 12, 'dyeing_color': [3, 4]}
            state['jump']['JP'] = 0
            for key, no in [(1, 5), ('1', 6), (b'1', 7), (b'\x00\xff', 8)]:
                state['normal_stuffs_data'][key] = {'No': no, 'wrap_count': 3, 'ts_got': 123}
            state['skill_runtime']['skill2mf'][5] = {'ts': 0, 'ids': [11]}
            return b'OK'

        with Checkpoints(self.path) as db:
            p = self.load(db)
            db.execute(PID, p, 'first', change)
            stored = db.db.execute('SELECT document FROM sync_state').fetchone()[0]
            for field in ('must-not-be-saved', 'ts_got', 'dyeing_color', 'skill2mf', 'aoi_data'):
                self.assertNotIn(field, stored)
        with Checkpoints(self.path) as db:
            p = self.load(db)
            me = p.snapshot(View.OWNER)
            self.assertEqual(me['skill_runtime'], {'skill2mf': {}})
            self.assertEqual(me['jump']['JP'], 0)
            self.assertEqual(me['equip_views']['dress_views'], {2: {'index': 12}})
            self.assertEqual({k: v['No'] for k, v in me['normal_stuffs_data'].items()},
                             {1: 5, '1': 6, b'1': 7, b'\x00\xff': 8})

    def test_stale_writer_wrong_owner_and_schema_conflict(self):
        with Checkpoints(self.path) as db, Checkpoints(self.path) as worker:
            first, stale = self.load(db), self.load(worker)
            db.execute(PID, first, 'once', award)
            with self.assertRaises(Conflict):
                worker.execute(PID, stale, 'stale', award)
            self.assertFalse(stale.snapshot(View.OWNER)['normal_stuffs_data'])
            with self.assertRaises(ValueError):
                db.execute(OTHER, first, 'other', award)
            with self.assertRaises(Conflict):
                db.load(PID, 4, AVATAR, SCHEMA_VERSION + 1, initial_state())
            self.assertEqual(self.load(worker).revision, 1)
            with self.assertRaises(RuntimeError):
                with first.edit():
                    pass

    def test_distinct_responses_even_without_state_change(self):
        with Checkpoints(self.path) as db:
            p = self.load(db)
            observer = p.join('other', 1, 25)
            p.sent(p.prepare(observer))
            answers = [db.execute(PID, p, str(i), lambda _: b'not enough') for i in range(2)]
            self.assertEqual(db.pending(PID), answers)
            self.assertIsNone(p.prepare(observer))
            self.assertEqual(self.load(db).revision, 2)
            self.assertEqual(p.snapshot(View.OWNER)['jump']['JP'], -1)

    def test_deletion_not_resurrected_and_bad_draft_discarded(self):
        def clear(state):
            del state['jump']['JP']
            return b'OK'

        def invalid(state):
            state['jump']['JP'] = True
            return b'OK'

        with Checkpoints(self.path) as db:
            p = self.load(db)
            db.execute(PID, p, 'clear', clear)
            with self.assertRaises(ValueError):
                db.execute(PID, p, 'bad', invalid)
            self.assertIsNone(db.receipt(PID, 'bad'))
            self.assertNotIn('JP', self.load(db).snapshot(View.OWNER)['jump'])
            self.assertEqual(p.revision, 1)

    def test_corrupt_record_and_unknown_schema_never_rewrite_data(self):
        with Checkpoints(self.path) as db:
            p = self.load(db)
            db.execute(PID, p, 'award', award)
            for doc in ['{"map":[["jump",{}]]}', '{"map":[["jump",{"map":[]}],["jump",{"map":[]}]]}',
                        '{"map":[["aoi_data",{"map":[["tag","secret"]]}]]}',
                        '{"map":[["new_field",42]]}']:
                with self.subTest(document=doc):
                    db.db.execute('UPDATE sync_state SET document=? WHERE entity=?', (doc, PID))
                    with self.assertRaises(ValueError):
                        self.load(db)
                    self.assertEqual(db.db.execute('SELECT document FROM sync_state').fetchone()[0], doc)

    def test_failed_nested_transaction_does_not_commit_partial_draft(self):
        with Checkpoints(self.path) as db:
            p = self.load(db)

            def nested(state):
                state['jump']['JP'] = 4
                return db.execute(PID, p, 'inner', award).result

            with self.assertRaises(RuntimeError):
                db.execute(PID, p, 'outer', nested)
            self.assertFalse(db.pending(PID))
            self.assertEqual(p.revision, 0)
            self.assertEqual(self.load(db).snapshot(View.OWNER)['jump']['JP'], -1)
            self.assertEqual(db.execute(PID, p, 'normal', award).revision, 1)
