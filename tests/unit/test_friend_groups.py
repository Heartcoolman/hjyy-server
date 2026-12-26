"""TW friend-group storage rules, projection and migration checks."""
import sqlite3
import unittest

from hjyy.config import ROOT
from hjyy.protocol.entity_id import IdCodec
from hjyy.services.chat import Chat
from hjyy.services.tw_data import TwData
from hjyy.storage import friend_groups as store, friends


HOST = 1
NOW = 1_800_000_000


def pid(index):
    return index.to_bytes(12, 'big')


def make_db():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    for name in ('001_initial.sql', '003_private_chat.sql', '004_friends.sql',
                 '005_friend_groups.sql'):
        db.executescript((ROOT / 'migrations' / name).read_text())
    with db:
        db.execute("INSERT INTO accounts VALUES(?, 'test', ?, ?, 1)", (pid(0), NOW, NOW))
        db.executemany('''INSERT INTO avatars(id,account_id,server_id,nickname,level,school,
            body_type,appearance_json,creation_data,spaceno,pos_x,pos_y,pos_z,yaw,created_at,
            last_login_at) VALUES(?,?,?,?,?,1,?,'{}',X'',74,0,0,0,0,?,?)''',
            [(pid(i), pid(0), HOST, f'侠客{i}', 5, i % 4, NOW, NOW) for i in range(1, 7)])
    return db


class FakeDb:
    def __init__(self, db):
        self.db = db

    async def chat(self, operation, *args):
        return operation(self.db, *args)


class FriendGroupStore(unittest.TestCase):
    def setUp(self):
        self.db = db = make_db()
        self.addCleanup(db.close)
        self.limits = TwData.load().get('friends', 1)
        self.codec = IdCodec()

    def add(self, owner, name, limit=20):
        return store.add(self.db, pid(owner), name, limit)

    def remove(self, owner, name):
        return store.remove(self.db, pid(owner), name)

    def rename(self, owner, old, new):
        return store.change_name(self.db, pid(owner), old, new)

    def pos(self, owner, order):
        return store.change_pos(self.db, pid(owner), order)

    def enter(self, owner, pids, index):
        return store.enter(self.db, pid(owner), pids, index, self.codec)

    def exit(self, owner, peer, index):
        return store.exit(self.db, pid(owner), peer, index, self.codec)

    def edit(self, owner, del_pids, add_pids, index):
        return store.edit(self.db, pid(owner), del_pids, add_pids, index, self.codec)

    def befriend(self, first, second):
        with self.db as db:
            db.execute('INSERT OR IGNORE INTO friend_pairs VALUES(?,?)',
                       sorted((pid(first), pid(second))))

    def members(self, owner, group_id):
        return [row[0] for row in self.db.execute('''SELECT peer FROM friend_group_members
            WHERE owner=? AND group_id=? ORDER BY peer''', (pid(owner), group_id))]

    def snapshot(self, owner):
        return store.snapshot(self.db, pid(owner))

    def test_add_remove_limit_names_and_renumber(self):
        limit = self.limits['group_limit']
        self.assertEqual(limit, 20)
        self.assertEqual(self.add(1, b'\xff'), (16, {}))
        self.assertEqual(self.add(1, 12), (16, {}))
        self.assertEqual(self.add(1, b'   '), (20, {}))
        self.assertEqual(self.add(1, b'x' * 25), (20, {}))
        self.assertEqual(self.add(1, ' 同学 '.encode()),
                         (1, {'name': '同学', 'group_id': 1}))
        self.assertEqual(self.add(1, '同学'), (12, {}))
        self.assertEqual(self.add(1, ' 同学 '.encode()), (12, {}))
        self.assertEqual(self.add(1, b'a' * 24), (1, {'name': 'a' * 24, 'group_id': 2}))
        self.assertEqual(self.add(1, 'a' * 25), (20, {}))
        for i in range(3, limit + 1):
            self.assertEqual(self.add(1, f'组{i}'), (1, {'name': f'组{i}', 'group_id': i}))
        self.assertEqual(self.add(1, '超限'), (14, {}))
        self.assertEqual(self.add(1, '同学'), (14, {}))
        self.assertEqual(self.add(2, '同学'), (1, {'name': '同学', 'group_id': 1}))
        self.assertEqual(self.remove(1, b'\xff'), (16, {}))
        self.assertEqual(self.remove(1, 7), (16, {}))
        self.assertEqual(self.remove(1, '无此组'), (13, {}))
        self.assertEqual(self.remove(1, b'a' * 24), (1, {'name': 'a' * 24}))
        groups, order = self.snapshot(1)
        self.assertEqual([g['group_id'] for g in groups], [1, *range(3, limit + 1)])
        self.assertEqual(order, [1, *range(3, limit + 1)])
        self.assertEqual(groups[0]['name'], '同学')
        self.assertFalse(self.db.execute(
            'SELECT 1 FROM friend_groups WHERE owner=? AND group_id=2', (pid(1),)).fetchone())

    def test_rename_order_validation_and_display_order(self):
        for name in ('甲', '乙', '丙'):
            self.assertEqual(self.add(1, name)[0], 1)
        self.assertEqual(self.rename(1, '乙', '丁'),
                         (1, {'old_name': '乙', 'new_name': '丁'}))
        self.assertEqual(self.rename(1, '甲', b'\xff'), (16, {}))
        self.assertEqual(self.rename(1, b'\xff', '新'), (16, {}))
        self.assertEqual(self.rename(1, 5, '新'), (16, {}))
        self.assertEqual(self.rename(1, '甲', b'   '), (20, {}))
        self.assertEqual(self.rename(1, '甲', '字' * 25), (20, {}))
        self.assertEqual(self.rename(1, '无此组', '新'), (13, {}))
        self.assertEqual(self.rename(1, '甲', '丁'), (12, {}))
        self.assertEqual(self.rename(1, '甲', '甲'),
                         (1, {'old_name': '甲', 'new_name': '甲'}))
        self.assertEqual(self.pos(1, [3, 1, 2]), (1, {'order_list': [3, 1, 2]}))
        groups, order = self.snapshot(1)
        self.assertEqual([(g['group_id'], g['name']) for g in groups],
                         [(1, '甲'), (2, '丁'), (3, '丙')])
        self.assertEqual(order, [3, 1, 2])
        for bad in ([3, 1, 1], [3, 1], [3, 1, 2, 4], [3, '1', 2],
                    [True, 1, 2], 'abc', (3, 1, 2), None):
            self.assertEqual(self.pos(1, bad), (16, {}))
        groups, order = self.snapshot(1)
        self.assertEqual(order, [3, 1, 2])
        self.assertEqual(self.pos(1, []), (16, {}))
        self.assertEqual(self.pos(3, []), (1, {'order_list': []}))

    def test_builtin_and_custom_order_survives_add_remove_and_rejected_edits(self):
        self.add(1, '甲')
        self.add(1, '乙')
        order = [2, 'all_friends', 1, 'special_following', 'special_followers', 'team_history']
        self.assertEqual(self.pos(1, order), (1, {'order_list': order}))
        for bad in (order[:-1], order + [b'all_friends'], order + ['unknown'], order + [[]]):
            self.assertEqual(self.pos(1, bad), (16, {}))
        self.assertEqual(self.snapshot(1)[1], order)
        self.assertEqual(self.snapshot(2)[1], [])
        self.remove(1, '甲')
        self.add(1, '丙')
        order.remove(1)
        self.assertEqual(self.snapshot(1)[1], order + [3])

    def test_enter_exit_edit_membership_rules_and_rollback(self):
        for peer in (2, 3, 4):
            self.befriend(1, peer)
        self.assertEqual(self.add(1, '组1')[0], 1)
        self.assertEqual(self.add(1, '组2')[0], 1)
        for index in (-1, 2, True, '0', None):
            self.assertEqual(self.enter(1, [pid(2)], index), (13, {}))
        for pids in ([], 'x', None, [b'bad'], [pid(2), b'\xff'], [b'!!!!!!!!!!!!!!!!']):
            self.assertEqual(self.enter(1, pids, 0), (16, {}))
        self.assertEqual(self.enter(1, [pid(6)], 0), (7, {}))
        self.assertEqual(self.enter(1, [pid(2), pid(6)], 0), (7, {}))
        self.assertEqual(self.members(1, 1), [])
        self.assertEqual(self.enter(1, [pid(2).hex(), pid(3)], 0),
                         (1, {'group_idx': 0}))
        self.assertEqual(self.members(1, 1), [pid(2), pid(3)])
        self.assertEqual(self.enter(1, [pid(2), pid(3)], 0), (15, {}))
        self.assertEqual(self.enter(1, [pid(2), pid(4)], 0), (1, {'group_idx': 0}))
        self.assertEqual(self.members(1, 1), [pid(2), pid(3), pid(4)])
        self.db.execute(f'''CREATE TRIGGER abort_enter BEFORE INSERT ON friend_group_members
            WHEN NEW.peer=X'{pid(3).hex()}' BEGIN SELECT RAISE(ABORT,'busy'); END''')
        with self.assertRaises(sqlite3.IntegrityError):
            self.enter(1, [pid(2), pid(3)], 1)
        self.assertEqual(self.members(1, 2), [])
        self.db.execute('DROP TRIGGER abort_enter')
        self.assertEqual(self.exit(1, pid(2), -1), (13, {}))
        self.assertEqual(self.exit(1, b'\xff', 0), (16, {}))
        self.assertEqual(self.exit(1, pid(6), 0), (7, {}))
        self.assertEqual(self.exit(1, pid(4), 0), (1, {}))
        self.assertEqual(self.members(1, 1), [pid(2), pid(3)])
        self.assertEqual(self.exit(1, pid(4), 0), (1, {}))
        self.assertEqual(self.edit(1, True, [], 0), (16, {}))
        self.assertEqual(self.edit(1, [], None, 0), (16, {}))
        self.assertEqual(self.edit(1, [b'bad'], [], 0), (16, {}))
        self.assertEqual(self.edit(1, [], [b'bad'], 0), (16, {}))
        self.assertEqual(self.edit(1, [pid(2)], [pid(6)], 1), (7, {}))
        self.assertEqual(self.edit(1, [pid(2)], [pid(4)], 1),
                         (1, {'group_idx': 1}))
        self.assertEqual(self.members(1, 2), [pid(4)])
        self.assertEqual(self.members(1, 1), [pid(2), pid(3)])
        self.assertEqual(self.edit(1, [pid(2)], [pid(6)], 0), (7, {}))
        self.assertEqual(self.members(1, 1), [pid(2), pid(3)])
        self.db.execute(f'''CREATE TRIGGER abort_edit BEFORE INSERT ON friend_group_members
            WHEN NEW.peer=X'{pid(4).hex()}' BEGIN SELECT RAISE(ABORT,'busy'); END''')
        with self.assertRaises(sqlite3.IntegrityError):
            self.edit(1, [pid(2)], [pid(4)], 0)
        self.assertEqual(self.members(1, 1), [pid(2), pid(3)])
        self.db.execute('DROP TRIGGER abort_edit')
        self.assertEqual(self.edit(1, [pid(6)], [], 0), (1, {'group_idx': 0}))
        self.assertEqual(self.members(1, 1), [pid(2), pid(3)])
        self.assertEqual(self.edit(1, [pid(2)], [pid(4)], 0),
                         (1, {'group_idx': 0}))
        self.assertEqual(self.members(1, 1), [pid(3), pid(4)])

    def test_snapshot_filters_and_cascade_with_idempotent_migration(self):
        for peer in (2, 3, 4):
            self.befriend(1, peer)
        self.assertEqual(self.add(1, '组1')[0], 1)
        self.assertEqual(self.add(1, '组2')[0], 1)
        self.assertEqual(self.enter(1, [pid(2), pid(3), pid(4)], 0)[0], 1)
        self.assertEqual(self.pos(1, [2, 1])[0], 1)
        with self.db as db:
            db.execute('INSERT INTO friend_group_members VALUES(?,?,?)', (pid(1), 1, pid(6)))
        self.assertIsNotNone(self.db.execute(
            'SELECT 1 FROM schema_versions WHERE version=5').fetchone())
        self.db.executescript((ROOT / 'migrations' / '005_friend_groups.sql').read_text())
        self.assertEqual(self.db.execute('SELECT count(*) FROM friend_groups').fetchone()[0], 2)
        self.assertEqual(friends.change(self.db, HOST, pid(1), pid(3), 6, self.limits, NOW).status, 1)
        self.assertEqual(friends.change(self.db, HOST, pid(1), pid(4), 10, self.limits, NOW).status, 1)
        groups, order = self.snapshot(1)
        self.assertEqual(order, [2, 1])
        self.assertEqual([(g['group_id'], g['name'], g['members']) for g in groups],
                         [(1, '组1', [pid(2)]), (2, '组2', [])])
        self.assertEqual(self.members(1, 1), [pid(2), pid(3), pid(4), pid(6)])
        with self.db as db:
            db.execute('DELETE FROM friend_groups WHERE owner=? AND group_id=?', (pid(1), 1))
        self.assertEqual(self.members(1, 1), [])
        self.assertEqual(self.db.execute(
            'SELECT count(*) FROM friend_groups WHERE owner=?', (pid(1),)).fetchone()[0], 1)


class FriendGroupRestore(unittest.IsolatedAsyncioTestCase):
    async def test_chat_restore_exposes_wire_groups_and_order(self):
        db = make_db()
        self.addCleanup(db.close)
        archive = IdCodec()
        for peer in (2, 3, 4):
            with db as conn:
                conn.execute('INSERT INTO friend_pairs VALUES(?,?)',
                             sorted((pid(1), pid(peer))))
        self.assertEqual(store.add(db, pid(1), '甲'), (1, {'name': '甲', 'group_id': 1}))
        self.assertEqual(store.add(db, pid(1), '乙'), (1, {'name': '乙', 'group_id': 2}))
        self.assertEqual(store.enter(db, pid(1), [pid(2), pid(3)], 0, archive),
                         (1, {'group_idx': 0}))
        with db as conn:
            conn.execute('INSERT INTO friend_group_members VALUES(?,?,?)', (pid(1), 1, pid(6)))
            conn.execute('DELETE FROM friend_pairs WHERE second_id=?', (pid(3),))
        self.assertEqual(store.change_pos(db, pid(1), [2, 1]),
                         (1, {'order_list': [2, 1]}))
        codec = IdCodec('base64')
        fields = await Chat(hostnum=HOST).restore(FakeDb(db), pid(1), codec)
        self.assertEqual(set(fields['friends']),
                         {'friend_requests', 'blacklist', 'chat_history',
                          'groups', 'group_order_list'})
        self.assertEqual(fields['friends']['groups'], [
            {'group_id': 1, 'name': '甲', 'members': [codec.wire(pid(2))]},
            {'group_id': 2, 'name': '乙', 'members': []},
        ])
        self.assertEqual(fields['friends']['group_order_list'], [2, 1])
        self.assertIn('personal_unread', fields['chat'])
