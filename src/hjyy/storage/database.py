"""One thread owns SQLite. Each submitted operation completes its transaction there."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import time

from generated.common_pb2 import PropItem
from hjyy.config import ROOT
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import decode, encode
from hjyy.storage import emails as email_store
from hjyy.storage.models import Character
from hjyy.sync.store import Checkpoints, configure_connection


@dataclass(slots=True)
class _WaitFrame:
    owner: asyncio.Task
    elapsed: list[float]
    closed: bool = False

    def active(self):
        # create_task copies the context, including a reference to this frame.
        return not self.closed and self.owner is asyncio.current_task()


_WAIT_ACCUM: ContextVar[_WaitFrame | None] = ContextVar('hjyy_db_wait', default=None)


@contextmanager
def measure_wait():
    """Seconds spent awaiting this task's SQLite worker, including nested scopes."""
    parent = _WAIT_ACCUM.get()
    frame = _WaitFrame(asyncio.current_task(), [0.0])
    token = _WAIT_ACCUM.set(frame)
    try:
        yield frame.elapsed
    finally:
        frame.closed = True
        _WAIT_ACCUM.reset(token)
        if parent is not None and parent.owner is frame.owner and parent.active():
            parent.elapsed[0] += frame.elapsed[0]


class DuplicateName(Exception):
    pass


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='hjyy-sqlite')
        self.db = None
        self.checkpoints = None

    async def _run(self, func, *args):
        frame = _WAIT_ACCUM.get()
        if frame is None or not frame.active():
            return await asyncio.get_running_loop().run_in_executor(self.worker, func, *args)
        start = time.monotonic()
        try:
            return await asyncio.get_running_loop().run_in_executor(self.worker, func, *args)
        finally:
            if frame.active():
                frame.elapsed[0] += time.monotonic() - start

    async def open(self):
        def init():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path)
            self.db.row_factory = sqlite3.Row
            configure_connection(self.db)
            for migration in ('001_initial.sql', '002_face_drafts.sql', '003_private_chat.sql',
                              '004_friends.sql', '005_friend_groups.sql', '006_wave_p4.sql',
                              '007_guild_assets.sql', '008_p6_trade.sql',
                              '009_p11_contacts.sql', '010_p11_fair_lunjian.sql',
                              '011_p11_battlefield.sql', '012_p11_guild_bandit_pve.sql',
                              '013_p11_treasure_guild_war.sql', '014_p8_jieyi.sql',
                              '015_p12_festival.sql', '016_p12_growth_trade.sql',
                              '017_p12_guild_bank.sql', '019_b1_bag_daily.sql',
                              '020_b2_guild_force.sql', '023_b2_pvp_social.sql',
                              '025_b3_collect_look.sql', '026_kill_reward_pending.sql'):
                self.db.executescript((ROOT / 'migrations' / migration).read_text())
            self.db.executescript(email_store.SCHEMA)
            self.db.commit()
        await self._run(init)

    async def chat(self, operation, *args):
        return await self._run(operation, self.db, *args)

    async def enable_properties(self):
        if self.checkpoints is None:
            self.checkpoints = await self._run(Checkpoints(self.path).__enter__)

    async def load_properties(self, entity, guid, schema, version, defaults, *,
                              post_restore=None, migrations=None):
        return await self._run(lambda: self.checkpoints.load(
            entity, guid, schema, version, defaults, post_restore=post_restore, migrations=migrations))

    async def commit_properties(self, state, operation, change, *, extra_commit=None):
        def update_level(db, entity, saved):
            # The selection screen and the property checkpoint share this transaction.
            level = saved['base']['level']
            if db.execute('UPDATE avatars SET level=? WHERE id=? AND remove_ts=0',
                          (level, entity)).rowcount != 1:
                raise ValueError('Missing active character')
            if extra_commit is not None:
                extra_commit(db, entity, saved)

        draft = state.fork()
        old_revision = draft.revision
        receipt = await self._run(lambda: self.checkpoints.execute(
            draft.entity_id, draft, operation, change, on_commit=update_level))
        if draft.revision != old_revision:
            state.publish(draft)
        return receipt

    async def delivered(self, receipt):
        await self._run(self.checkpoints.delivered, receipt)

    async def pending(self, entity):
        return await self._run(self.checkpoints.pending, entity)

    async def close(self):
        try:
            if self.checkpoints is not None:
                await self._run(self.checkpoints.__exit__, None, None, None)
                self.checkpoints = None
        finally:
            try:
                if self.db is not None:
                    await self._run(self.db.close)
                    self.db = None
            finally:
                self.worker.shutdown(wait=True)

    async def login(self, uid: str) -> bytes | None:
        def op():
            now = int(time.time())
            with self.db as db:
                row = db.execute('''
                    INSERT INTO accounts(id,local_uid,created_at,last_login_at) VALUES (?,?,?,?)
                    ON CONFLICT(local_uid) DO UPDATE SET last_login_at=excluded.last_login_at
                    WHERE status=1 RETURNING id''', (new_id(), uid, now, now)).fetchone()
                return row[0] if row else None
        return await self._run(op)

    async def characters(self, account_id, server_id) -> list[Character]:
        def op():
            rows = self.db.execute('''SELECT * FROM avatars WHERE account_id=? AND server_id=?
                                    AND remove_ts=0 ORDER BY rowid''', (account_id, server_id))
            return [Character.from_row(r) for r in rows]
        return await self._run(op)

    async def face_draft(self, account_id, server_id):
        def op():
            row = self.db.execute('''SELECT nickname,face_data FROM face_drafts
                                     WHERE account_id=? AND server_id=?''',
                                  (account_id, server_id)).fetchone()
            if row is None:
                return {'face_data': {}, 'nickname': ''}
            return {'face_data': decode(PropItem.FromString(row['face_data'])),
                    'nickname': row['nickname']}
        return await self._run(op)

    async def save_face_draft(self, account_id, server_id, face_data, nickname):
        if not isinstance(face_data, dict):
            raise ValueError('Expected face dictionary')
        packed = encode(face_data).SerializeToString()
        if len(packed) > 256 * 1024:
            raise ValueError('Face draft too large')

        def op():
            with self.db as db:
                db.execute('''INSERT INTO face_drafts(account_id,server_id,nickname,face_data)
                              VALUES (?,?,?,?) ON CONFLICT(account_id,server_id) DO UPDATE SET
                              nickname=excluded.nickname,face_data=excluded.face_data''',
                           (account_id, server_id, nickname, packed))
        await self._run(op)

    async def clear_draft_part(self, account_id, server_id, *, face):
        def op():
            with self.db as db:
                if face:
                    db.execute('UPDATE face_drafts SET face_data=? WHERE account_id=? AND server_id=?',
                               (encode({}).SerializeToString(), account_id, server_id))
                else:
                    db.execute("UPDATE face_drafts SET nickname='' WHERE account_id=? AND server_id=?",
                               (account_id, server_id))
        await self._run(op)

    async def create(self, account_id: bytes, server_id: int, char: Character, creation: bytes):
        def op():
            # The serialized PropItem is authoritative, JSON is just a readable preview.
            preview = json.dumps(char.appearance, ensure_ascii=False, default=lambda b: b.hex(),
                                 skipkeys=True, allow_nan=False)
            with self.db as db:
                result = db.execute('''INSERT INTO avatars(id,account_id,server_id,nickname,
                    level,school,body_type,appearance_json,creation_data,spaceno,
                    pos_x,pos_y,pos_z,yaw,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(server_id,nickname) DO NOTHING''',
                    (char.id, account_id, server_id, char.nickname, char.level, char.school,
                     char.body_type, preview, creation, char.spaceno, *char.position, char.yaw,
                     char.created_at))
                if not result.rowcount:
                    raise DuplicateName
                db.execute('DELETE FROM face_drafts WHERE account_id=? AND server_id=? AND nickname=?',
                           (account_id, server_id, char.nickname))
        await self._run(op)

    async def select(self, account_id, server_id, pid) -> Character | None:
        def op():
            with self.db as db:
                row = db.execute('''UPDATE avatars SET last_login_at=unixepoch()
                    WHERE id=? AND account_id=? AND server_id=? AND remove_ts=0 RETURNING *''',
                    (pid, account_id, server_id)).fetchone()
                return Character.from_row(row) if row else None
        return await self._run(op)

    async def save_positions(self, updates):
        if not updates:
            return

        def op():
            with self.db as db:
                db.executemany('''UPDATE avatars SET pos_x=?,pos_y=?,pos_z=?,yaw=?
                                  WHERE id=?''', updates)
        await self._run(op)
