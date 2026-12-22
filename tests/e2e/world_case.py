"""Shared temporary world for loopback action, chat and continuous play tests."""
import asyncio
from dataclasses import replace
import json

from generated import common_pb2 as pb
from hjyy.services.console import Console
from hjyy.services.tables import DEFAULT_TABLES
from tests.simulator.protocol import INDEX, read_area_fields, read_prop
from .support import OfflineTest


class WorldCase(OfflineTest):
    share = True
    users = 2

    def setUp(self):
        super().setUp()
        world = json.loads(DEFAULT_TABLES.read_text())
        self.setup_tables(world['tables'])
        tables = self.root / 'world.json'
        tables.write_text(json.dumps(world))
        self.config = replace(self.config, framework=True, spaceno=74,
                              world_table=tables, travel_checks=True, share_avatars=self.share,
                              id_format='base64', tick_seconds=0.02,
                              users=tuple(f'test_user_{i+1:03d}' for i in range(self.users)))

    def setup_tables(self, tables):
        tables['placements'] = []

    def attach(self, server):
        self.server = server
        self.world = server.world
        self.admin = Console(self.world, test_inventory=True, test_actions=True)

    async def start(self):
        self.attach(await super().start())
        return self.server

    async def enter(self, client, number=1, *, name=None, new=False):
        rows = await client.login(self.config.users[number-1])
        if rows and not new:
            pid = next(row['id'] for row in rows if name is None or row['nickname'] == name)
        else:
            pid = await client.create(name or f'踏青{number}')
        await client.enter(pid)
        return self.world.players[client.entity.guid]

    async def arrived(self, client):
        await client.send(client.movement(*client.xyz, yaw=client.yaw, speed=0))
        await client.time_sync()
        self.assertFalse(self.world.players[client.entity.guid].pending)

    async def pair(self, first, second):
        a = await self.enter(first)
        b = await self.enter(second, 2)
        if self.share:
            await self.appears(first, second)
            await self.appears(second, first)
        return a, b

    async def appears(self, viewer, target):
        notice = await viewer.expect(9, pb.AoiGuid)
        self.assertEqual((notice.guid, [*notice.init, *notice.enter]),
                         (viewer.entity.guid, [target.entity.guid]))
        msg = await viewer.expect(12, pb.AreaCreateEntityMsg)
        self.assertEqual((msg.name, msg.guid, msg.id),
                         (b'Avatar', target.entity.guid, target.entity.id))
        return read_area_fields(msg.props.props)

    async def removed(self, viewer, target):
        notice = await viewer.expect(9, pb.AoiGuid)
        self.assertEqual((notice.guid, list(notice.remove)),
                         (viewer.entity.guid, [target.entity.guid]))

    async def cue(self, viewer, target, action, phase, seq):
        msg = await viewer.expect(11, pb.AreaMessage)
        self.assertEqual((msg.id, msg.guid, msg.type),
                         (target.entity.id, target.entity.guid, pb.AreaMessage.MT_GAME_CLIENT))
        self.assertEqual((msg.method.index, msg.method.md5), (INDEX['client_sync'], b'client_sync'))
        self.assertEqual(read_prop(msg.param), [900002, dict(action=action.encode(),
                                                              phase=phase.encode(), seq=seq)])

    async def chat(self, viewer):
        data, = await viewer._receive_rpc('chat_rpc_receive_chat_message', 1)
        return data

    async def wait_left(self, guid):
        async with asyncio.timeout(3):
            while guid in self.world.players:
                await asyncio.sleep(.005)
