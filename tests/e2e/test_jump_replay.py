"""Replay two anonymised sequences from local standing jumps over loopback."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path

from generated import common_pb2 as pb
from hjyy.services.tables import DEFAULT_TABLES
from tests.simulator.protocol import game_frame
from .support import OfflineTest


TRACES = Path(__file__).parents[1] / 'fixtures' / 'standing_jumps.json'


class StandingJumpReplay(OfflineTest):
    async def replay(self, index, phases):
        trace = json.loads(TRACES.read_text())[index]
        doc = json.loads(DEFAULT_TABLES.read_text())
        doc['tables']['placements'] = []
        scene = next(row for row in doc['tables']['scenes'] if row['id'] == 74)
        # Start at the last checked ground pose. Omit pre-jump idle time.
        scene.update(spawn=trace['ground']['position'], yaw=trace['ground']['yaw'])
        table = self.root / 'replay.json'
        table.write_text(json.dumps(doc))
        self.config = replace(self.config, framework=True, travel_checks=True,
                              spaceno=74, world_table=table, tick_seconds=0.02)
        await self.start()
        async with self.client() as client:
            await client.login()
            pid = await client.create('原地跳跃')
            await client.enter(pid)
            self.assertEqual((client.xyz, client.yaw), (tuple(scene['spawn']), scene['yaw']))
            loop = asyncio.get_running_loop()
            start = loop.time()
            positions = []
            for row in trace['timeline']:
                # Absolute deadlines avoid accumulating a delay at every packet.
                await asyncio.sleep(max(0, start + row['ms'] / 1000 - loop.time()))
                if 'position' in row:
                    x, y, z = row['position']
                    # Neither recording included a speed. Keep that field absent.
                    info = pb.PositionInfo(pos=pb.Position(x=x, y=y, z=z),
                                           dir=pb.Direction(yaw=row['yaw']))
                    positions.append((info.pos.x, info.pos.y, info.pos.z, info.dir.yaw))
                    msg = pb.ForwardPosInfo(entityid=client.entity.id, pos=info)
                    await client.send(game_frame(7, msg))
                elif row['rpc'] == 'rpc_jump_state_change':
                    # The reports did not record the RPC's proposed target or height.
                    await client.call(row['rpc'], row['code'], [0., 0., 0.], 0.)
                else:
                    self.assertEqual(row['rpc'], 'jump_change_land_state')
                    await client.call(row['rpc'], row['code'])

            for seq, phase in enumerate(phases, 1):
                # The simulator verifies the recipient and RPC method on every frame.
                event, data = await client._receive_rpc('client_sync', 2)
                self.assertEqual(event, 900002)
                self.assertEqual(data, dict(action=b'jump', phase=phase, seq=seq))
            await client.time_sync()  # Flush the idle event and detect extra replies.
            self.assertEqual(self.server.counters['moves'], len(positions))
            self.assertEqual(self.server.counters['rejected_moves'], 0)
            player = self.server.world.players[client.entity.guid]
            self.assertFalse(player.air.active)
            self.assertEqual(player.actor.pose, positions[-1])
        await self.wait_empty()
        async with self.client() as client:
            await client.login()
            await client.enter(pid)
            self.assertEqual((*client.xyz, client.yaw), positions[-1])
        await self.wait_empty()

    async def test_ground_sample_before_landing_notice(self):
        await self.replay(0, (b'start', b'end'))

    async def test_fall_then_landing_notice_before_ground_samples(self):
        await self.replay(1, (b'start', b'fall', b'end'))
