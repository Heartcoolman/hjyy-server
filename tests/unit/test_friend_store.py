"""TW limits and transaction failures in an in-memory copy of the real schema."""
import sqlite3
import unittest

from hjyy.config import ROOT
from hjyy.services.tw_data import TwData
from hjyy.storage import friends


def pid(index):
    return index.to_bytes(12, 'big')


class FriendStore(unittest.TestCase):
    now = 1_800_000_000
    host = 1

    def setUp(self):
        self.db = db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        for name in ('001_initial.sql', '003_private_chat.sql', '004_friends.sql'):
            db.executescript((ROOT / 'migrations' / name).read_text())
        self.limits = TwData.load().get('friends', 1)
        self.count = self.limits['friend_limit'] + 5
        with db:
            db.execute("INSERT INTO accounts VALUES(?, 'test', ?, ?, 1)",
                       (pid(0), self.now, self.now))
            db.executemany('''INSERT INTO avatars(id,account_id,server_id,nickname,level,school,
                body_type,appearance_json,creation_data,spaceno,pos_x,pos_y,pos_z,yaw,created_at,
                last_login_at) VALUES(?,?,?,?,?,1,?,'{}',X'',74,0,0,0,0,?,?)''',
                [(pid(i), pid(0), self.host, f'侠客{i}', self.limits['add_friend_level'], i % 4,
                  self.now, self.now) for i in range(1, self.count+1)])

    def act(self, owner, target, event):
        return friends.change(self.db, self.host, pid(owner), pid(target), event,
                              self.limits, self.now).status

    def test_failed_approval_and_failed_block_are_atomic(self):
        self.assertEqual(self.act(1, 2, 3), 1)
        self.db.execute('''CREATE TRIGGER abort_clear BEFORE UPDATE ON friend_requests
            BEGIN SELECT RAISE(ABORT,'busy'); END''')
        with self.assertRaises(sqlite3.IntegrityError):
            self.act(2, 1, 4)
        self.assertFalse(friends.friend_ids(self.db, pid(1)))
        self.assertEqual([row[0] for row in friends.pending(self.db, pid(2))], [pid(1)])
        self.db.execute('DROP TRIGGER abort_clear')
        self.assertEqual(self.act(2, 1, 4), 1)
        self.db.execute('''CREATE TRIGGER abort_remove BEFORE DELETE ON friend_pairs
            BEGIN SELECT RAISE(ABORT,'busy'); END''')
        with self.assertRaises(sqlite3.IntegrityError):
            self.act(2, 1, 10)
        self.assertFalse(self.db.execute('SELECT 1 FROM chat_contacts').fetchone())
        self.assertEqual(friends.friend_ids(self.db, pid(1)), {pid(2)})
        self.assertEqual(friends.friend_ids(self.db, pid(2)), {pid(1)})

    def test_full_inbox_replacement_and_friend_capacity_rechecked_at_approval(self):
        limit = self.limits['request_limit']
        for i in range(2, limit+2):
            self.assertEqual(self.act(i, 1, 3), 1)
        self.assertEqual(self.act(limit+2, 1, 3), 116054)
        self.now += self.limits['reguest_cd']
        self.assertEqual(self.act(2, 1, 3), 1)
        self.assertEqual(len(friends.pending(self.db, pid(1))), limit)
        with self.db as db:
            db.executemany('INSERT INTO friend_pairs VALUES(?,?)',
                           [(pid(2), pid(i)) for i in range(3, self.limits['friend_limit']+3)])
        self.assertEqual(self.act(1, 2, 4), 6)  # sender filled their final slot while pending
        self.assertEqual(self.act(2, self.count, 3), 3)
        self.assertFalse(friends.are_friends(self.db, pid(1), pid(2)))
        self.assertEqual(len(friends.pending(self.db, pid(1))), limit)

    def test_real_local_directory_ignores_removed_foreign_stale_and_blocked_people(self):
        def query(sex=2, name=None):
            return friends.directory(self.db, self.host, pid(1), {pid(self.count)}, self.now,
                                     self.limits['forbid_days'], sex, name, None)

        with self.db as db:
            db.execute('UPDATE avatars SET server_id=2 WHERE id=?', (pid(2),))
            db.execute('UPDATE avatars SET remove_ts=1 WHERE id=?', (pid(3),))
            db.execute('UPDATE avatars SET last_login_at=? WHERE id=?', (self.now-604801, pid(4)))
        self.assertEqual(self.act(1, 2, 3), 308023)
        self.assertEqual(self.act(1, 3, 3), 308023)
        self.assertEqual(self.act(5, 1, 10), 1)
        self.assertEqual(self.act(1, 6, 10), 1)
        rows = query()
        self.assertEqual(len(rows), 20)
        self.assertEqual(next(iter(rows)), pid(self.count))
        self.assertFalse(set(rows).intersection(pid(i) for i in range(1, 7)))
        for sex in (0, 1):
            self.assertTrue(all(r['body_type'] % 2 == sex for r in query(sex).values()))
        self.assertEqual(set(query(None, '侠客4')), {pid(4)})
        friends.logout(self.db, pid(4), self.now - 86400 * self.limits['forbid_days'] - 1)
        for i in range(1, 7):
            self.assertEqual(query(None, f'侠客{i}'), {})
