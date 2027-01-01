"""A single Gate stream, with one reader and a bounded, ordered writer."""

import asyncio
from collections import deque
from math import isfinite

from .framing import MAX_FRAME, checked_length, pack_frame, unpack_body
from .pipeline import Pipeline


class Connection:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        max_frame: int = MAX_FRAME,
        max_buffer: int = 16 * 1024 * 1024,
        queue_limit: int = 256,
        drain_timeout: float = 5.0,
        close_timeout: float = 2.0,
    ):
        if max_frame < 2 or max_buffer < 6 or queue_limit < 1:
            raise ValueError('invalid connection limits')
        self._reader = reader
        self._writer = writer
        self._max_frame = min(max_frame, max_buffer - 4)
        self._max_buffer = max_buffer
        self._queue_limit = queue_limit
        if not all(isfinite(s) and s > 0 for s in (drain_timeout, close_timeout)):
            raise ValueError('invalid transport timeout')
        self._drain_timeout = drain_timeout
        self._close_timeout = close_timeout
        self._close_lock = asyncio.Lock()
        self._finished = False
        self._pipeline = Pipeline(max_buffer)
        self._outbox: deque[tuple[list[bytes], int, asyncio.Future[None]]] = deque()
        self._pending_frames = 0
        self._pending_bytes = 0
        self._pump: asyncio.Task | None = None
        self._closed = False

    def enable_encryption(self, key: bytes) -> None:
        self._pipeline.enable_encryption(key)

    def enable_compression(self) -> None:
        self._pipeline.enable_compression()

    async def read_frame(self) -> tuple[int, bytes]:
        try:
            header = await self._pipeline.read_exactly(self._reader, 4)
        except asyncio.IncompleteReadError as exc:
            if exc.partial:
                raise ValueError('truncated frame header') from exc
            raise EOFError from None
        length = checked_length(header, self._max_frame)
        try:
            body = await self._pipeline.read_exactly(self._reader, length)
        except asyncio.IncompleteReadError as exc:
            raise ValueError('truncated frame body') from exc
        return unpack_body(body)

    async def send(self, method: int, payload: bytes) -> None:
        await self.send_batch([(method, payload)])

    async def send_batch(self, frames: list[tuple[int, bytes]]) -> None:
        if self._closed:
            raise ConnectionError('connection closed')
        if not frames:
            return
        if self._pending_frames + len(frames) > self._queue_limit:
            raise ConnectionError('outbound queue full')
        size = sum(len(data) + 6 for _, data in frames)
        if size > self._max_buffer:
            raise ValueError('outbound batch too large')
        if self._pending_bytes + size > self._max_buffer:
            raise ConnectionError('outbound byte limit exceeded')

        # Validate the entire batch before advancing any stream. No await between
        # encoding and enqueueing, so subsequent phase changes cannot affect it.
        packets = [pack_frame(method, data, self._max_frame) for method, data in frames]
        wire = [self._pipeline.encode(packet) for packet in packets]
        done = asyncio.get_running_loop().create_future()
        self._outbox.append((wire, size, done))
        self._pending_bytes += size
        self._pending_frames += len(wire)
        if self._pump is None:
            self._pump = asyncio.create_task(self._write_loop(), name='gate-writer')
        await done

    async def _write_loop(self) -> None:
        try:
            while self._outbox:
                packets, size, done = self._outbox[0]
                for packet in packets:
                    self._writer.write(packet)
                async with asyncio.timeout(self._drain_timeout):
                    await self._writer.drain()
                self._outbox.popleft()
                self._pending_frames -= len(packets)
                self._pending_bytes -= size
                if not done.done():
                    done.set_result(None)
        except TimeoutError:
            self.abort()
        except (OSError, RuntimeError) as exc:
            self._closed = True
            self._reject_pending(str(exc))
            self._writer.close()
        finally:
            self._pump = None

    def _reject_pending(self, reason: str) -> None:
        while self._outbox:
            _, _, done = self._outbox.popleft()
            if not done.done():
                done.set_exception(ConnectionError(reason))
        self._pending_frames = 0
        self._pending_bytes = 0

    def abort(self) -> None:
        """Stop an uncertain partial write immediately. Cleanup awaits close later."""
        self._closed = True
        self._reject_pending('connection aborted')
        if self._pump is not None and self._pump is not asyncio.current_task():
            self._pump.cancel()
        self._writer.transport.abort()

    async def close(self) -> None:
        # Shutdown and Session.cleanup can join the same transport concurrently.
        async with self._close_lock:
            if self._finished:
                return
            self._closed = True
            self._reject_pending('connection closed')
            self._writer.close()
            if self._pump is not None:
                pump = self._pump
                pump.cancel()
                await asyncio.gather(pump, return_exceptions=True)
            try:
                async with asyncio.timeout(self._close_timeout):
                    await self._writer.wait_closed()
            except TimeoutError:
                self.abort()
            except OSError:
                pass
            self._finished = True
