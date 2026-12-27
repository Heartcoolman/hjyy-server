"""TW 63.1.1.79, disposable SQLite and real World commits. server-only draft."""
import asyncio
from contextlib import asynccontextmanager
import sqlite3
from unittest.mock import patch

from hjyy.services import p8_mentor as mentor
from hjyy.sync.schema import View
from hjyy.sync.store import Conflict
from tests.unit import test_p8d_social as social


class MentorTransactions(social.SocialCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = self.enterContext(social.clock(mentor))
        basic = self.tw.get('mentor_basic', 1)
        self.fee = basic['break_up_silver']
        self.master = await self.player(level=basic['master_level'], silver=self.fee)
        self.student = await self.player(level=basic['graduate_level'], silver=0,
                                         max_xiuwei=basic['graduate_xiuwei'])
        self.m, self.s = self.wire(self.master), self.wire(self.student)
        await self.ok(self.student, 'student_apply_master', self.m, '')

    async def ok(self, who, method, *args):
        rows = await self.call(who, method, *args)
        self.assertEqual(self.ment(rows)['errcode'], 0, rows)

    async def accept(self):
        await self.ok(self.master, 'master_tackle_application', self.s, True)

    def check_relation(self, flag):
        master = self.root(self.master, 'mentor')
        student = self.root(self.student, 'mentor')
        self.assertEqual(master['my_students'], {} if flag is None else {self.s: flag})
        self.assertEqual(student['my_master'], self.m if flag == 0 else b'')

    async def restart_pair(self):
        def durable():
            return [(p.actor.properties.revision, p.actor.properties.snapshot_root('mentor', View.STORE),
                     self.base(p)['silver']) for p in (self.master, self.student)]

        before = durable()
        self.master, self.student = await self.cold_start(self.master, self.student)
        self.assertEqual(durable(), before)

    async def snapshot_pair(self):
        def rows(db):
            return [list(map(tuple, db.execute('SELECT * FROM ' + table + ' ORDER BY rowid')))
                    for table in ('sync_state', 'sync_results')]

        live = [(p.actor.properties.revision, self.root(p, 'mentor'), self.base(p), len(p.session.sent))
                for p in (self.master, self.student)]
        return live, await self.db.chat(rows)

    @asynccontextmanager
    async def fail_after_peer_write(self):
        """Abort the primary receipt *after* the peer checkpoint and receipt have run."""
        before = await self.snapshot_pair()
        await self.db.chat(lambda db: db.executescript("""
            CREATE TRIGGER fail_mentor_pair BEFORE INSERT ON sync_results
            WHEN NEW.operation LIKE 'p8_mentor:%' AND EXISTS (
                SELECT 1 FROM sync_results WHERE operation=NEW.operation AND entity<>NEW.entity)
            BEGIN SELECT RAISE(ABORT, 'second receipt'); END;
        """))
        try:
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'second receipt'):
                yield
        finally:
            await self.db.chat(lambda db: db.executescript('DROP TRIGGER fail_mentor_pair'))
        self.assertEqual(await self.snapshot_pair(), before)
        self.assertFalse(self.master.lock.locked() or self.student.lock.locked())

    async def test_peer_version_conflict_cannot_overwrite_an_independent_checkpoint(self):
        # The loaded apprentice is still revision zero. Another writer wins revision one.
        peer = self.student.actor.properties.fork()
        await self.db.commit_properties(peer, 'independent', lambda doc: b'prior')
        before = await self.snapshot_pair()
        with self.assertRaises(Conflict):
            await self.accept()
        self.assertEqual(await self.snapshot_pair(), before)
        self.check_relation(None)
        self.master, self.student = await self.cold_start(self.master, self.student)
        self.check_relation(None)
        self.assertEqual(self.student.actor.properties.revision, peer.revision)
        await self.accept()
        self.check_relation(0)

    async def test_last_insert_failure_rolls_back_even_the_initial_peer_seed(self):
        async with self.fail_after_peer_write():
            await self.accept()
        await self.restart_pair()
        self.check_relation(None)
        self.assertIn(self.s, self.root(self.master, 'mentor')['apply_request'])
        await self.accept()
        self.check_relation(0)

    async def test_cancel_twice_after_sql_commit_keeps_locks_through_peer_publication(self):
        committed, release = asyncio.Event(), asyncio.Event()
        original = self.db.commit_properties

        async def pause(*args, **kwargs):
            receipt = await original(*args, **kwargs)
            committed.set()
            await release.wait()
            return receipt

        with patch.object(self.db, 'commit_properties', pause):
            task = asyncio.create_task(self.accept())
            try:
                await asyncio.wait_for(committed.wait(), 5)
                for _ in range(2):
                    task.cancel()
                    await asyncio.sleep(0)
                    self.assertTrue(self.master.lock.locked() and self.student.lock.locked())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(self.master.lock.locked() or self.student.lock.locked())
        self.check_relation(0)
        rows = await self.db.chat(lambda db: list(db.execute(
            "SELECT entity,operation,revision,delivered FROM sync_results "
            "WHERE operation LIKE 'p8_mentor:accept_application:%'")))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], rows[1][1])
        self.assertEqual({(r[0], r[2], r[3]) for r in rows},
                         {(p.session.char.id, p.actor.properties.revision, 1)
                          for p in (self.master, self.student)})
        await self.restart_pair()
        self.check_relation(0)

    async def test_cancellation_raised_by_world_after_publication_still_syncs_both(self):
        original = self.world.change_locked

        async def interrupted(*args, **kwargs):
            await original(*args, **kwargs)
            raise asyncio.CancelledError

        with patch.object(self.world, 'change_locked', interrupted):
            with self.assertRaises(asyncio.CancelledError):
                await self.accept()
        self.check_relation(0)
        await self.restart_pair()
        self.check_relation(0)

    async def test_personal_request_is_retriable_without_a_half_registered_pair(self):
        await self.ok(self.master, 'mentor_clear_request')
        await self.ok(self.student, 'student_apply_personal_master', self.m, '')
        state = mentor._state(self.world)
        m, s = self.master.session.char.id, self.student.session.char.id
        async with self.fail_after_peer_write():
            await self.ok(self.master, 'master_tackle_personal_application', self.s, True)
        self.assertIn(s, state.personal_applies[m])
        self.assertFalse(state.personal_pairs)
        await self.ok(self.master, 'master_tackle_personal_application', self.s, True)
        self.assertNotIn(s, state.personal_applies[m])
        self.assertEqual(state.personal_pairs, {m: s})
        self.assertEqual(self.root(self.master, 'mentor')['personal_student'], self.s)
        self.assertEqual(self.root(self.student, 'mentor')['personal_master'], self.m)

    async def test_student_last_to_confirm_can_retry_and_cancelled_finish_cannot_pay_twice(self):
        await self.accept()
        await self.ok(self.student, 'mentor_try_request_chuangong_by_student')
        await self.ok(self.master, 'mentor_confirm_chuangong_by_master', True, self.s)
        async with self.fail_after_peer_write():
            await self.ok(self.student, 'mentor_confirm_chuangong', True, self.m)
        await self.ok(self.student, 'mentor_confirm_chuangong', True, self.m)
        async with self.fail_after_peer_write():
            await self.ok(self.student, 'mentor_stop_chuangong')
        self.now[0] += self.tw.get('mentor_chuangong', 1)['last_time']
        original = self.world.change_locked

        async def interrupted(*args, **kwargs):
            await original(*args, **kwargs)
            raise asyncio.CancelledError

        with patch.object(self.world, 'change_locked', interrupted):
            with self.assertRaises(asyncio.CancelledError):
                await mentor.settle_due(self.world)
        self.assertFalse(mentor._state(self.world).chuangong)
        for p in (self.master, self.student):
            self.assertFalse(self.root(p, 'mentor')['chuangonging'])
        await mentor.settle_due(self.world)
        await self.restart_pair()
        self.assertEqual(self.root(self.master, 'mentor')['chuangong_info'], {self.s: 1})
        self.assertEqual(self.root(self.master, 'mentor')['taolizhi'],
                         self.tw.get('mentor_task_data', 1)['taoli'])

    async def test_paid_request_refund_and_confirmation_each_survive_restart(self):
        await self.accept()
        async with self.fail_after_peer_write():
            await self.ok(self.master, 'mentor_request_delete_relation', self.s, True)
        self.assertEqual(self.base(self.master)['silver'], self.fee)
        await self.ok(self.master, 'mentor_request_delete_relation', self.s, True)
        await self.restart_pair()
        self.assertEqual(self.base(self.master)['silver'], 0)
        self.assertEqual(self.root(self.student, 'mentor')['delete_request'], {self.m: 1})
        async with self.fail_after_peer_write():
            await self.ok(self.master, 'mentor_abort_delete_relation_request', self.s)
        await self.ok(self.master, 'mentor_abort_delete_relation_request', self.s)
        await self.restart_pair()
        retry = await self.call(self.master, 'mentor_abort_delete_relation_request', self.s)
        self.assertEqual(self.ment(retry)['errcode'], mentor.ERR_NO_SUCH_REQUEST)
        self.assertEqual(self.base(self.master)['silver'], self.fee)
        await self.ok(self.student, 'mentor_request_delete_relation', self.m, False)
        async with self.fail_after_peer_write():
            await self.ok(self.master, 'mentor_confirm_delete_relation_request', self.s)
        self.check_relation(0)
        await self.ok(self.master, 'mentor_confirm_delete_relation_request', self.s)
        await self.restart_pair()
        self.check_relation(None)
        for p, other in ((self.master, self.s), (self.student, self.m)):
            self.assertEqual(self.root(p, 'mentor')['del_members_this_week'], [other])
            self.assertEqual(self.root(p, 'mentor')['delete_request'], {})

    async def test_training_retries_once_after_offline_peer_and_failed_commit_then_graduates(self):
        await self.accept()
        await self.restart_pair()
        self.check_relation(0)
        await self.ok(self.master, 'mentor_try_request_chuangong', self.s)
        await self.ok(self.student, 'mentor_confirm_chuangong', True, self.m)
        async with self.fail_after_peer_write():
            await self.ok(self.master, 'mentor_confirm_chuangong_by_master', True, self.s)
        state = mentor._state(self.world)
        self.assertFalse(state.chuangong)
        await self.ok(self.master, 'mentor_confirm_chuangong_by_master', True, self.s)
        self.now[0] += self.tw.get('mentor_chuangong', 1)['last_time']
        self.student.session.state = 'OFFLINE'
        before = await self.snapshot_pair()
        await mentor.settle_due(self.world)
        self.assertEqual(await self.snapshot_pair(), before)
        self.student.session.state = 'IN_GAME'
        async with self.fail_after_peer_write():
            await mentor.settle_due(self.world)
        self.assertTrue(state.chuangong)
        for p in (self.master, self.student):
            self.assertTrue(self.root(p, 'mentor')['chuangonging'])
        await mentor.settle_due(self.world)
        await mentor.settle_due(self.world)
        self.assertFalse(state.chuangong)
        for p in (self.master, self.student):
            self.assertFalse(self.root(p, 'mentor')['chuangonging'])
        await self.restart_pair()
        self.check_relation(0)
        reward = self.tw.get('mentor_task_data', 1)
        root = self.root(self.master, 'mentor')
        self.assertEqual((root['taolizhi'], root['mentor_point'], root['chuangong_info']),
                         (reward['taoli'], reward['shimen_exp'], {self.s: 1}))
        async with self.fail_after_peer_write():
            await self.ok(self.master, 'mentor_begin_out_of_mentor')
        self.check_relation(0)
        await self.ok(self.master, 'mentor_begin_out_of_mentor')
        self.assertEqual(self.root(self.student, 'mentor')['is_graduated'], 1)
        await self.restart_pair()
        self.check_relation(1)
        self.assertEqual(self.root(self.master, 'mentor')['out_time'], self.now[0])
