"""Shared temporary world for loopback action, chat and continuous play tests."""
import asyncio
from dataclasses import replace
import json
import time

from generated import common_pb2 as pb
from hjyy.services.console import Console
from hjyy.services.tables import DEFAULT_TABLES
from hjyy.services.visibility import distance
from tests.simulator.protocol import INDEX, apply_area_updates, read_area_fields, read_prop
from tests.simulator.transport import Loopback
from .support import OfflineTest


async def pump_time_sync(client):
    """Time sync that absorbs legitimate JP AoiProp / sync pushes already in flight."""
    sent = time.time()
    await client.call('time_sync', sent)
    async with asyncio.timeout(5):
        while True:
            method, msg = await Loopback.receive(client, {10: pb.AoiProp, 11: pb.AreaMessage})
            if method == 10:
                apply_area_updates(client.properties, msg.props)
                continue
            if client._absorb_notice(msg):
                continue
            if msg.method.md5 != b'client_sync' or msg.id != client.entity.id:
                continue
            args = read_prop(msg.param)
            if (isinstance(args, list) and len(args) == 2 and args[0] == 900001
                    and isinstance(args[1], dict) and args[1].get('s') == sent):
                return args[1]


async def transfer_for_test(world, player, scene):
    """Set up an instance test via the internal transfer path, outside GM routes."""
    async with player.lock:
        if scene == world.visits.home:
            body = player.session.char
            xyz, yaw = body.position, body.yaw
        else:
            entry = world.scenes.entrance(scene)
            xyz, yaw = entry['entrance'], entry['yaw']
        await world.visits.story_transfer(player, scene, xyz, yaw, 'instance_setup')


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

    def client_with_residents(self):
        """Check background NPC traffic separately from the ordered quest packets."""
        client = super().client()
        receive = client.receive
        expected, visible = {}, set()

        async def read(allowed):
            while True:
                kind, msg = await receive({**allowed, 9: pb.AoiGuid, 12: pb.AreaCreateEntityMsg})
                if kind == 9:
                    player = self.world.players[client.entity.guid]
                    self.assertEqual(msg.guid, player.actor.guid)
                    self.assertTrue(msg.init or msg.enter or msg.leave or msg.remove)
                    body = player.actor.body
                    # An old map's last visibility batch can still be queued
                    # after the server has switched the avatar to its next map.
                    scene = client.map_no
                    position = body.position if body.spaceno == scene else client.xyz
                    actors = self.world.entrance_npcs.get(scene, {})
                    for field in (msg.init, msg.enter):
                        for guid in list(field):
                            if guid in actors:
                                actor = actors[guid]
                                self.assertNotIn(guid, visible | expected.keys())
                                self.assertLessEqual(distance(position, actor.body.position),
                                                     self.world.visits.scene(scene)['enter'])
                                expected[guid] = actor
                                field.remove(guid)
                    for field in (msg.leave, msg.remove):
                        for guid in list(field):
                            if guid in visible:
                                visible.remove(guid)
                                field.remove(guid)
                    if not (msg.init or msg.enter or msg.leave or msg.remove):
                        continue
                elif kind == 12 and msg.guid in expected:
                    actor = expected.pop(msg.guid)
                    self.assertEqual((msg.id, msg.name), (actor.entity.wire_id, actor.entity.kind.encode()))
                    data = read_area_fields(msg.props.props)
                    self.assertEqual((data['No'], data.get('serial_id')), (actor.template, actor.placement))
                    visible.add(msg.guid)
                    continue
                self.assertIn(kind, allowed)
                return kind, msg

        client.receive = read
        self.addCleanup(self.assertFalse, expected)
        return client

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
