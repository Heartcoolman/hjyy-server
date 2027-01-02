"""Two independent clients; corrections are decoded from the owner's real stream."""
import asyncio
from dataclasses import replace
import json
import math
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.console import Console
from hjyy.services.movement import MoveError
from hjyy.services.tables import DEFAULT_TABLES, TableError
from hjyy.sync.schema import View
from scripts.emulator_report import travel_report
from tests.simulator.protocol import game_frame, read_area_fields
from .support import OfflineTest


class TravelLab(OfflineTest):
    def setUp(self):
        super().setUp()
        self.raw = json.loads(DEFAULT_TABLES.read_text())
        self.raw['tables']['placements'] = []
        self.path = self.root / 'travel.json'
        self.path.write_text(json.dumps(self.raw))
        self.config = replace(self.config, framework=True, share_avatars=True, travel_checks=True,
                              spaceno=74, world_table=self.path, tick_seconds=0.02)

    async def enter(self, client, number=1):
        rows = await client.login(f'test_user_{number:03d}')
        identity = rows[0]['id'] if rows else await client.create(f'位置测试{number}')
        await client.enter(identity)
        return client.entity.guid

    async def pair(self, first, second):
        a, b = await self.enter(first), await self.enter(second, 2)
        for client, target in ((first, b), (second, a)):
            self.assertEqual(list((await client.expect(9, pb.AoiGuid)).init), [target])
            self.assertEqual((await client.expect(12, pb.AreaCreateEntityMsg)).guid, target)
        return a, b

    async def test_stamina_from_table_is_for_owner_only_and_not_in_the_save(self):
        self.raw['tables']['actions'][0]['stamina'] = 735
        self.path.write_text(json.dumps(self.raw))
        world = (await self.start()).world
        async with self.client() as a, self.client() as b:
            first, second = await self.enter(a), await self.enter(b, 2)
            for client, guid in ((a, first), (b, second)):
                self.assertEqual(client.properties['jump']['JP'], 735)
                self.assertEqual(client.properties['attr']['QINGGONG_VALUE'], 735)
                state = world.players[guid].actor.properties
                for view in (View.STORE, View.OBSERVER):
                    data = state.snapshot(view)
                    self.assertNotIn('jump', data)
                    self.assertNotIn('QINGGONG_VALUE', data.get('attr', {}))
                await client.expect(9, pb.AoiGuid)
                peer = await client.expect(12, pb.AreaCreateEntityMsg)
                fields = read_area_fields(peer.props.props)
                self.assertNotIn('jump', fields)
                self.assertNotIn('QINGGONG_VALUE', fields['attr'])
            await Console(world).execute('@hp 90', guid=first)
            await a.expect(10, pb.AoiProp)
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['attr']['HP'], 90)
            self.assertEqual(a.properties['jump']['JP'], 735)
        await self.wait_empty()

    async def test_action_settings_absent_keeps_original_owner_packet(self):
        del self.raw['tables']['actions']
        self.path.write_text(json.dumps(self.raw))
        await self.start()
        async with self.client() as a:
            await self.enter(a)
            self.assertNotIn('jump', a.properties)
            self.assertNotIn('QINGGONG_VALUE', a.properties['attr'])
        await self.wait_empty()

    async def test_plain_coordinates_owner_peer_relogin_and_omitted_yaw(self):
        world = (await self.start()).world
        admin = Console(world)
        async with self.client() as a, self.client() as b:
            first, second = await self.pair(a, b)
            before = world.players[second].actor.pose
            for args in ('419.125 58.25 323.5 -1.75', '418.25 58.125 324.75'):
                result = await admin.execute(f'@as {first} @tp {args}')
                xyz, yaw = await a.correction()
                self.assertEqual((xyz, yaw), (result['position'], -1.75))
                self.assertEqual(result['map'], 74)
                update, = (await b.expect(8, pb.AoiInfo)).pos
                self.assertEqual((update.guid, update.speed), (first, 0))
                self.assertEqual((update.pos.x, update.pos.y, update.pos.z, update.dir.yaw),
                                 (*xyz, yaw))
                self.assertEqual(world.players[second].actor.pose, before)
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual((a.xyz, a.yaw), ((418.25, 58.125, 324.75), -1.75))
            await admin.execute('@tp home')
            self.assertEqual(await a.correction(), (world.scene['spawn'], world.scene['yaw']))
        await self.wait_empty()

    async def test_ground_correction_is_still_then_following_walk_restarts(self):
        world = (await self.start()).world
        async with self.client() as a, self.client() as b:
            first, _ = await self.pair(a, b)
            await Console(world).execute('@tp 418.4 58.22 325.65 -2.63', guid=first)
            await a.correction()
            await b.expect(8, pb.AoiInfo)

            async def settle(x):
                info = pb.PositionInfo(pos=pb.Position(x=x, y=58.355, z=325.6294),
                                       dir=pb.Direction(yaw=-2.63))
                await a.send(game_frame(7, pb.ForwardPosInfo(entityid=a.entity.id, pos=info)))
                sample, = (await b.expect(8, pb.AoiInfo)).pos
                self.assertAlmostEqual(sample.pos.x, x, places=4)
                self.assertAlmostEqual(sample.pos.y, 58.355, places=4)
                return sample

            landing = await settle(418.3945)
            self.assertTrue(landing.HasField('speed'))
            self.assertEqual(landing.speed, 0.0)
            walk = await settle(418.15)
            self.assertFalse(walk.HasField('speed'))
        await self.wait_empty()

    async def test_invalid_local_command_and_failed_send_never_publish(self):
        world = (await self.start()).world
        admin = Console(world)
        async with self.client() as a, self.client() as b:
            first, _ = await self.pair(a, b)
            player = world.players[first]
            before = player.actor.pose
            for values in ('1 2', '417 58 324 0 1', 'nan 58 324', '417 1e200 324',
                           '417 58 324 inf', '418 58 344', '418 58 bad', '420 58 324 8'):
                with self.subTest(values=values), self.assertRaises(MoveError):
                    await admin.execute('@tp '+values, guid=first)
            with patch.object(player.session, 'reply', side_effect=ConnectionError):
                with self.assertRaises(ConnectionError):
                    await admin.execute('@tp 419 58 324', guid=first)
            self.assertEqual(player.actor.pose, before)
            await a.time_sync()
            await asyncio.sleep(3*self.config.tick_seconds)
            await b.time_sync()
            self.assertEqual(world.app.counters['world_positions'], 0)
        await self.wait_empty()

    async def test_invalid_position_corrected_to_owner_only_then_movement_recovers(self):
        world = (await self.start()).world
        async with self.client() as a, self.client() as b:
            first, _ = await self.pair(a, b)
            player = world.players[first]
            session = player.session.session_id
            original, yaw = a.xyz, a.yaw
            x, y, z = original
            max_x = player.travel.limits.maximum[0]
            transforms = []
            original_reply = player.session.reply

            async def spy(name, *args, **kwargs):
                if name == 'on_transform_updated':
                    transforms.append(args)
                return await original_reply(name, *args, **kwargs)

            with patch.object(player.session, 'reply', spy):
                # All rejected frames are safety-only refusals; none may pull the owner back.
                frames = [
                    game_frame(7, pb.ForwardPosInfo(entityid=b.entity.id, pos=pb.PositionInfo(
                        pos=pb.Position(x=x+1, y=y, z=z), dir=pb.Direction(yaw=0.5)))),
                    a.movement(max_x + 100., y, z, speed=1.),
                    a.movement(x, math.nan, z, speed=1.),
                    a.movement(x, y, z, yaw=math.inf),
                    a.movement(x, y, z, yaw=math.tau + .5, speed=1.),
                    a.movement(x, y, z, speed=-1.),
                ]
                rejected_before = world.app.counters['rejected_moves']
                for frame in frames:
                    await a.send(frame)
                await a.time_sync()
                self.assertEqual(world.app.counters['rejected_moves'] - rejected_before, 6)
                self.assertEqual(player.actor.pose, (*original, yaw))
                self.assertEqual(transforms, [])
                self.assertEqual(world.app.counters['position_corrections'], 0)

                # A subsequent valid move applies immediately and reaches the AOI peer.
                await a.send(a.movement(x+0.5, y, z, speed=3))
                await b.time_sync()
                corrected, = (await b.expect(8, pb.AoiInfo)).pos
                self.assertEqual(corrected.guid, first)
                self.assertAlmostEqual(corrected.pos.x, x+0.5, places=4)
                self.assertAlmostEqual(player.actor.body.position[0], x+0.5, places=4)
                self.assertEqual(transforms, [])
                self.assertEqual(world.app.counters['position_corrections'], 0)
        await self.wait_empty()
        summary = travel_report(self.root / 'logs', session)
        self.assertEqual(summary['accepted_moves'], 1)
        self.assertEqual(summary['rejected_moves'], 6)
        self.assertNotIn('position_correction', summary['travel']['events'])
        self.assertEqual(summary['travel']['rejected'], {
            'wrong_entity': 1, 'outside_test_area': 1, 'invalid_coordinates': 2,
            'invalid_yaw': 1, 'speed_range': 1})
        async with self.client() as a:
            await self.enter(a)
            self.assertAlmostEqual(a.xyz[0], x+0.5, places=4)
        await self.wait_empty()

    async def test_delayed_sample_during_teleport_cannot_revert_the_destination(self):
        world = (await self.start()).world
        async with self.client() as a:
            player = world.players[await self.enter(a)]
            transforms = []
            original_reply = player.session.reply

            async def spy(name, *args, **kwargs):
                if name == 'on_transform_updated':
                    transforms.append(args)
                return await original_reply(name, *args, **kwargs)

            with patch.object(player.session, 'reply', spy):
                before = tuple(player.actor.body.position)
                await Console(world).execute('@tp 425 59 324 1.25', guid=a.entity.guid)
                self.assertEqual(await a.correction(), ((425, 59, 324), 1.25))
                self.assertEqual(player.actor.pose, (425, 59, 324, 1.25))
                self.assertEqual(len(transforms), 1)
                # Inject late same-map echoes from the pre-teleport source plus a queued
                # old-timestamp frame: neither may revert the destination or push a transform.
                player.session.frame_received_at = player.travel.relocation_sent_at - 0.05
                await a.send(a.movement(*before))
                await a.time_sync()
                player.session.frame_received_at = None
                await a.send(a.movement(*before))
                await a.time_sync()
                self.assertEqual(player.actor.body.position, (425, 59, 324))
                self.assertEqual(len(transforms), 1)
                self.assertEqual(world.app.counters['position_corrections'], 0)
                self.assertEqual(world.app.counters['rejected_moves'], 0)
                # Non-source new position releases the handoff and moves normally.
                await a.send(a.movement(425, 58.875, 324, speed=0))
                await a.time_sync()
                self.assertEqual(player.actor.body.position, (425, 58.875, 324))
                self.assertEqual(len(transforms), 1)
            self.assertEqual(world.app.counters['position_corrections'], 0)
            self.assertEqual(world.app.counters['rejected_moves'], 0)
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.xyz, (425, 58.875, 324))
        await self.wait_empty()

    async def test_policy_reload_cannot_change_active_allowance_or_disable_checks(self):
        world = (await self.start()).world
        original = world.limits
        policy = self.raw['tables']['movement'][0]
        async with self.client() as a:
            await self.enter(a)
            policy['max_speed'] = 12
            self.path.write_text(json.dumps(self.raw))
            with self.assertRaises(TableError):
                world.reload_tables()
            self.assertIs(world.limits, original)
        await self.wait_empty()
        world.reload_tables()
        self.assertEqual(world.limits.max_speed, 12)
        del self.raw['tables']['movement']
        self.path.write_text(json.dumps(self.raw))
        with self.assertRaises(TableError):
            world.reload_tables()
        self.assertEqual(world.limits.max_speed, 12)
