import asyncio
from collections import Counter
import time
from uuid import uuid4

from hjyy.entities import account
from hjyy.gateway.dispatcher import dispatch
from hjyy.gateway.handshake import handshake

FRAME_QUEUE_LIMIT = 64
FRAME_BYTE_LIMIT = 16 * 1024 * 1024


class FrameQueue(asyncio.Queue):
    """One Gate reader, one dispatcher. Apply backpressure on both budgets."""
    def __init__(self, byte_limit):
        super().__init__(maxsize=FRAME_QUEUE_LIMIT)
        self.byte_limit = min(byte_limit, FRAME_BYTE_LIMIT)
        self.queued_bytes = 0
        self._space = asyncio.Event()
        self._stopped = False

    def _size(self, frame):
        size = len(frame[2]) + 6  # frame length and method, as in Connection.send_batch
        if size > self.byte_limit:
            raise ValueError('inbound frame exceeds queue budget')
        return size

    async def put(self, frame):
        size = self._size(frame)
        while not self._stopped and self.queued_bytes + size > self.byte_limit:
            self._space.clear()
            await self._space.wait()
        await super().put(frame)

    def put_nowait(self, frame):
        size = self._size(frame)
        if self.queued_bytes + size > self.byte_limit:
            raise asyncio.QueueFull
        super().put_nowait(frame)
        self.queued_bytes += size

    def get_nowait(self):
        frame = super().get_nowait()
        self.queued_bytes -= self._size(frame)
        self._space.set()
        return frame

    def shutdown(self, immediate=False):
        super().shutdown(immediate)
        if immediate:
            self.queued_bytes = 0
        self._stopped = True
        self._space.set()


TRANSITIONS = {
    'WAIT_SEED': 'WAIT_SESSION_KEY', 'WAIT_SESSION_KEY': 'WAIT_CONNECT',
    'WAIT_CONNECT': 'ACCOUNT_READY', 'ACCOUNT_READY': 'WAIT_VERSION',
    'WAIT_VERSION': 'WAIT_LOGIN', 'WAIT_LOGIN': 'CHARACTER_SELECT',
    'CHARACTER_SELECT': 'ENTERING_WORLD', 'ENTERING_WORLD': 'IN_GAME',
}


class Session:
    def __init__(self, app, conn):
        self.app, self.conn = app, conn
        self.session_id = uuid4().hex
        self.frame_number = 0
        self.frame_received_at: float | None = None
        self.frame_seq = 0
        self.frame_backlog = 0
        self.last_trade_frame = 0
        self.trade_probe = None
        self.state = 'WAIT_SEED'
        self.client_id = self.account_id = self.entity = self.char = None
        self.previous_account = None
        self.is_simulator = False
        self.lab_console = None
        self.chapter_interrupt = None
        self.chapter_recovered = False
        self.checkpoint_invalid = False
        self.connected_at = time.time()
        self.last_activity = time.monotonic()
        self.last_heartbeat = self.last_move_stamp = self.version = None
        self.move_count = 0
        self.missing_maps = frozenset()
        self.unknown_counts = Counter()
        self.rpc_shape = {}

    def log(self, category, **fields):
        self.app.logs.write(category, session_id=self.session_id, state=self.state, **fields)

    def transition(self, state):
        if state != 'CLOSED' and TRANSITIONS.get(self.state) != state:
            raise RuntimeError('Unexpected server state change')
        if state == 'ENTERING_WORLD':
            # The account is a temporary entity unique to this connection.
            self.previous_account = self.entity
        elif state == 'CLOSED':
            self.previous_account = None
        self.state = state
        self.log('sessions', event='state')

    def heartbeat(self, kind):
        self.last_heartbeat = time.monotonic()
        self.app.counters[kind + '_heartbeats'] += 1

    async def reply(self, name, *args):
        await self.conn.send(*self.entity.rpc(name, *args))
        self.log('protocol', event='send', rpc_name=name)

    def unknown(self, channel, index, length, name=None, args=(), kwargs=None):
        self.app.counters['unknown_rpc'] += 1
        name = self.app.gaps.rpc(self, channel, index, name)
        key = (channel, self.entity.kind, index)
        if len(self.unknown_counts) >= 1024 and key not in self.unknown_counts:
            self.unknown_counts.pop(next(iter(self.unknown_counts)))
        self.unknown_counts[key] += 1
        count = self.unknown_counts[key]
        if count & (count - 1) == 0:  # 1, 2, 4, 8, ...
            evidence = {}
            if channel == 'entity' and self.app.config.catalog_items:
                from hjyy.diagnostics.observations import observe
                match = observe(self, index, name, args, kwargs)
                if match is not None:
                    evidence['observation'] = match
            self.log('unknown_rpc', channel=channel, entity_type=self.entity.kind,
                     rpc_index=index, rpc_index_hex=hex(index), rpc_name=name,
                     arguments=[type(arg).__name__ for arg in args[:32]],
                     positional_count=len(args), keyword_count=len(kwargs or {}),
                     payload_size=length, occurrence_count=count, **evidence)

    async def _read_frames(self, frames):
        """Only decode the stream here. All role and protocol state belongs to run()."""
        try:
            while True:
                method, payload = await self.conn.read_frame()
                await frames.put((time.monotonic(), method, payload))
        finally:
            # Drain good frames before propagating EOF or a malformed next frame.
            frames.shutdown()

    async def run(self):
        self.log('sessions', event='connected')
        async with asyncio.timeout(self.app.config.handshake_timeout):
            await handshake(self)
            await account.activate(self)
        frames = FrameQueue(self.app.config.max_buffer)
        reader = asyncio.create_task(self._read_frames(frames), name='gate-reader')
        try:
            while True:
                async with asyncio.timeout(self.app.config.idle_timeout):
                    try:
                        received, method, payload = await frames.get()
                    except asyncio.QueueShutDown:
                        await reader
                        return
                    # Retries of a dispatch must keep the same trade operation key.
                    self.frame_number += 1
                    self.frame_seq = self.frame_number
                    self.frame_backlog = frames.qsize()
                    self.frame_received_at = self.last_activity = received
                    try:
                        await dispatch(self, method, payload)
                        self.rpc_shape.clear()  # Keep failed RPC diagnostics for Server._serve.
                    finally:
                        self.frame_received_at = None
                        self.frame_backlog = 0
        finally:
            # A failed dispatch may have committed without replying. Stop
            # the world watcher before joining the reader yields the lock.
            self.transition('CLOSED')
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    async def cleanup(self):
        self.lab_console = None
        self.rpc_shape.clear()
        if self.state != 'CLOSED':
            self.transition('CLOSED')
        try:
            if self.app.world and self.unknown_counts:
                self.log('protocol', event='unhandled_totals',
                         methods=[[channel, entity, index, count]
                                  for (channel, entity, index), count in self.unknown_counts.items()])
            if self.char is not None:
                char = self.char
                if self.app.world:
                    self.log('protocol', event='movement_total', accepted=self.move_count,
                             entity=self.entity.guid, simulated=self.is_simulator)
                save_pose = None
                if self.app.world:
                    player = self.app.world.players.get(self.entity.guid)
                    if player is not None and player.session is self:
                        from hjyy.services.airborne import save_position
                        save_pose = save_position(player)
                try:
                    if self.app.world:
                        await self.app.world.leave(self)
                finally:
                    # Temporary trips replace the actor's body. Only the
                    # reserved home character holds the safe login position.
                    try:
                        # A failed checkpoint leaves the last confirmed login
                        # state authoritative, including its saved position.
                        if not self.checkpoint_invalid:
                            pos, yaw = save_pose if save_pose is not None else (char.position, char.yaw)
                            await self.app.db.save_positions([(*pos, yaw, char.id)])
                    finally:
                        self.app.space.occupants.pop(char.id, None)
        finally:
            await self.conn.close()
