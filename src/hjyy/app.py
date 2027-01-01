"""Lifecycle and loopback-only TCP listener for a local Gate and Game instance."""
import asyncio
from collections import Counter, deque
from inspect import isawaitable
from itertools import count
import socket
import time
import traceback

from hjyy.config import Config, ROOT
from hjyy.diagnostics.gaps import Gaps, load_rpc_names
from hjyy.diagnostics.logging import Journal
from hjyy.entities.avatar_members.registry import Registry
from hjyy.entities.base import Entity
from hjyy.gateway.handshake import make_key
from hjyy.gateway.session import Session
from hjyy.protocol.entity_id import IdCodec
from hjyy.protocol.methods import verify_schema
from hjyy.services.world import Space
from hjyy.storage.database import Database
from hjyy.transport.connection import Connection


class Server:
    def __init__(self, config: Config, key=None):
        self.config = config
        self.key = key
        self.db = Database(config.database)
        self.space = Space(config.spaceno)
        self.codec = IdCodec(config.id_format)
        self._guids = count(1)
        self._sessions = {}
        self.counters = Counter()
        self.timers = {}
        self._stopping = asyncio.Event()
        self._errors = deque(maxlen=256)
        self.world = None

    def entity(self, name, raw_id):
        return Entity(name, self.codec.wire(raw_id), next(self._guids))

    async def __aenter__(self):
        verify_schema()
        if self.key is None:
            self.key = await asyncio.to_thread(make_key)
        self.public_key = self.key.public_key()
        self.logs = Journal(self.config.runtime / 'logs')
        try:
            names = load_rpc_names(ROOT / 'data/rpc_names.json') if self.config.framework else {}
            self.gaps = Gaps(self.logs, names)
            self.rpc_catalog = None
            if self.config.exported_world:
                from hjyy.diagnostics.rpc_catalog import RpcCatalog
                from hjyy.services.tw_export import EXPORT, require_runtime_data
                require_runtime_data(server=True)
                self.rpc_catalog = await asyncio.to_thread(RpcCatalog.load, EXPORT)
                self.rpc_catalog.verify_names(names)
            self.avatar_members = Registry(names, catalog=self.rpc_catalog)
            if self.config.framework:
                from hjyy.services.runtime import World
                self.world = await asyncio.to_thread(World, self) if self.config.exported_world else World(self)
            await self.db.open()
            if self.world:
                await self.db.enable_properties()
                await self.world.start_activities()
            self.listener = await asyncio.start_server(self._accept, '127.0.0.1', self.config.port,
                                                       family=socket.AF_INET)
        except BaseException as exc:
            if hasattr(self, 'gaps') and isinstance(exc, ValueError):
                await self._stop_step(self.gaps.error, exc)
            self._stopping.set()
            if self.world:
                await self._stop_step(self.world.stop_activities)
            await self._stop_step(self.db.close)
            await self._stop_step(self.logs.close)
            if self._errors:
                raise BaseExceptionGroup('Server startup and cleanup failed', [exc, *self._errors])
            raise
        self.port = self.listener.sockets[0].getsockname()[1]
        self._timers = [asyncio.create_task(
            self.periodic('save_positions', self.config.save_interval,
                          lambda: self.db.save_positions(self.space.updates())), name='save-positions')]
        if self.config.catalog_items:
            from hjyy.services import auction
            self._timers.append(asyncio.create_task(
                self.periodic('auction', self.config.save_interval, lambda: auction.tick(self)),
                name='auction-settlement'))
        from hjyy.entities.avatar_members import FROZEN_OWNER
        routing = self.avatar_members.current
        frozen = len(routing.modules.get(FROZEN_OWNER, ()))
        self.logs.write('server', event='started', port=self.port, framework=self.config.framework,
                        share_avatars=self.config.share_avatars,
                        catalog_routes=len(routing.by_name) - frozen, frozen_routes=frozen)
        return self

    def _accept(self, reader, writer):
        if self._stopping.is_set() or writer.get_extra_info('peername')[0] != '127.0.0.1':
            writer.close()
            return
        cfg = self.config
        conn = Connection(reader, writer, max_frame=cfg.max_frame, max_buffer=cfg.max_buffer,
                          queue_limit=cfg.queue_limit)
        session = Session(self, conn)
        self._sessions[session] = asyncio.create_task(self._serve(session), name='gate-session')

    async def _serve(self, session):
        try:
            try:
                await session.run()
            except (ConnectionError, EOFError):
                pass
            except (ValueError, TimeoutError) as err:
                self.counters['rejected_sessions'] += 1
                session.log('errors', event='reject', reason=type(err).__name__,
                            stack=[(f.name, f.lineno) for f in traceback.extract_tb(err.__traceback__, limit=-8)],
                            **session.rpc_shape)
            finally:
                await session.cleanup()
        except Exception as err:
            self.counters['unexpected_errors'] += 1
            self._errors.append(err)
            session.log('errors', event='unexpected', reason=type(err).__name__,
                        stack=[(f.name, f.lineno) for f in traceback.extract_tb(err.__traceback__)])
        finally:
            del self._sessions[session]

    async def periodic(self, name, interval, tick, *, immediate=False):
        """One worker per timer. Never overlap retries of an unfinished tick."""
        status = self.timers[name] = dict(alive=True, last_success=None, last_failure=None,
                                          last_error=None, failures=0)
        try:
            await self._run_timer(name, interval, tick, status, immediate)
        finally:
            status['alive'] = False

    async def _run_timer(self, name, interval, tick, status, immediate):
        delay = 0 if immediate else interval
        while not self._stopping.is_set():
            if delay:
                try:
                    await asyncio.wait_for(self._stopping.wait(), delay)
                    return
                except TimeoutError:
                    pass
            try:
                await tick()
            except Exception as exc:
                status.update(last_failure=time.time(), last_error=type(exc).__name__,
                              failures=status['failures'] + 1)
                delay = min(60.0, interval * 2 ** min(status['failures'] - 1, 4))
                try:
                    self.gaps.record('timer', name, status['last_error'])
                except OSError:
                    # The journal and SQLite may share the same full volume.
                    self.counters['timer_log_errors'] += 1
            else:
                status.update(last_success=time.time(), failures=0)
                delay = interval

    def timer_status(self):
        return {name: status.copy() for name, status in self.timers.items()}

    def snapshot(self):
        active = self.space.occupants
        return dict(sessions=len(self._sessions), online=len(active),
                    positions={self.codec.text(pid): c.position for pid, c in active.items()},
                    counters=self.counters.copy(),
                    timers=self.timer_status())

    async def _stop_step(self, action, *args, **kwargs):
        """Run each cleanup even when a previous one failed or was cancelled."""
        try:
            result = action(*args, **kwargs)
            return await result if isawaitable(result) else result
        except BaseException as error:
            self._errors.append(error)

    async def _join(self, tasks):
        results = await asyncio.gather(*tasks, return_exceptions=True)
        self._errors.extend(error for error in results if isinstance(error, BaseException))

    async def __aexit__(self, exc_type, exc, tb):
        self._stopping.set()
        # Keep the bounded history, but don't evict shutdown failures from it.
        self._errors = deque(self._errors)
        await self._stop_step(self.listener.close)
        # Close connections first. Server.wait_closed also waits on existing transports.
        active = list(self._sessions.items())
        await self._stop_step(self._join, (s.conn.close() for s, _ in active))
        await self._stop_step(self._join, (task for _, task in active))
        await self._stop_step(self.listener.wait_closed)
        await self._stop_step(self._join, self._timers)
        if self.world is not None:
            from .services import kill_rewards, lunjian_battle
            await self._stop_step(self.world.stop_activities)
            await self._stop_step(lunjian_battle.close, self.world)
            failures = await self._stop_step(kill_rewards.drain, self.world)
            if failures:
                self._errors.extend(failures)
            await self._stop_step(self.world.piaomiaolu.shutdown)
            await self._stop_step(self.world.dungeons.shutdown)
        await self._stop_step(self.db.close)
        await self._stop_step(self.logs.write, 'server', event='stopped', counters=dict(self.counters))
        await self._stop_step(self.logs.close)
        if self._errors:
            raise BaseExceptionGroup('Unexpected server exceptions', tuple(self._errors))
