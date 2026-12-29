"""Real loopback peers. Only the per-test SQLite directory survives a restart."""
import asyncio
from contextlib import AsyncExitStack
import time
from types import SimpleNamespace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.protocol.rpc_index import calculate_rpc_index
from tests.simulator.protocol import game_frame, prop
from tests.simulator.client import CHARACTER
from tests.e2e.support import OfflineTest
from tests.integration import test_dungeon_coop as coop, test_wave_p12_p13 as festival
from tests.integration import test_wave_p9_p10_p11 as prior


class Loopback(OfflineTest):
    asyncSetUp = prior.Live.asyncSetUp
    asyncTearDown = prior.Live.asyncTearDown
    open_peers = prior.Live.open_peers
    rpc = prior.Live.rpc
    reconnect = prior.Live.reconnect
    read_event = prior.Live.read_event
    edit = prior.Live.edit
    snapshot = prior.Live.snapshot
    base = prior.Live.base
    level = prior.Live.level
    item_count = prior.Live.item_count
    grant = festival.Live.grant
    scalar = prior.Live.scalar
    arrive = prior.Live.arrive
    objective = prior.Live.objective
    finish = prior.Live.finish
    active = prior.Live.active
    stage_fenxi = prior.Live.stage_fenxi
    stage_late_main = prior.Live.stage_late_main
    acknowledge_transfer = prior.Live.acknowledge_transfer
    stop_loop = prior.Live.stop_loop
    private_clock = prior.Live.private_clock
    pve_ballot = prior.Live.pve_ballot
    found_guild = prior.Live.found_guild
    move_to = prior.Live.move_to
    approach = prior.Live.approach
    hit = prior.Live.hit
    pvp_tick = prior.Live.pvp_tick
    arena_clock = prior.Live.arena_clock
    arena_entry = prior.Live.arena_entry
    war_clock = prior.Live.war_clock
    create_squad = prior.Live.create_squad

    def set_combat_wall_clock(self, now):
        # Only advance cooldowns in this registry generation. Receipt time
        # must use the same monotonic clock as Combat.begin and Travel.
        handler = self.routes.by_name['combat_skill_begin'].handler
        clock = SimpleNamespace(time=now, monotonic=time.monotonic)
        self.enterContext(patch.dict(handler.__globals__, time=clock))

    async def new_peer(self, index, *, level=50, school=None):
        if school is None:
            return await prior.Live.new_peer(self, index, level=level)
        # School must agree in character selection and the property checkpoint.
        with patch.dict(CHARACTER, school=school, body_type=self.tw.get('school_show', school)['bodytype'][0]):
            return await prior.Live.new_peer(self, index, level=level)

    async def keyword_call(self, peer, name, *args, **keywords):
        self.routes.by_name[name].match_keywords(len(args), keywords)
        if args:
            keywords['__args'] = args
        entity = peer.raw.entity
        msg = pb.AreaMessage(type=pb.AreaMessage.MT_CLIENT_GAME, id=entity.id, guid=entity.guid,
                             method=pb.Md5OrIndex(index=calculate_rpc_index(name)), param=prop(keywords))
        await peer.raw.send(game_frame(9, msg))

    async def start(self):
        self.stack = await self.enterAsyncContext(AsyncExitStack())
        self.server = await self.stack.enter_async_context(Server(self.config))
        return self.server

    async def restart(self):
        await asyncio.gather(*(p.close() for p in self.open_peers))
        self.open_peers.clear()
        await self.wait_empty()
        await self.stack.aclose()
        await self.start()
        self.world = self.server.world
        self.tw = self.world.tw
        self.mgr = self.world.dungeons
        self.routes = self.server.avatar_members.current

    async def resume(self, index):
        raw = await self.client().__aenter__()
        try:
            avatar, = await raw.login(self.config.users[index])
            await raw.enter(avatar['id'])
        except BaseException:
            await raw.__aexit__(None, None, None)
            raise
        peer = coop.Peer(raw, raw.properties)
        self.open_peers.append(peer)
        return peer, self.world.players[raw.entity.guid]
