"""TW loopback frames and SQLite checkpoints. Android rendering is separate."""
import asyncio
from dataclasses import replace
import time
from types import SimpleNamespace
from unittest.mock import patch

from generated import common_pb2 as pb
from tests.movement_clock import movement_clock
from hjyy.services import mounts, qinggong, runtime
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.simulator.client import CHARACTER
from tests.simulator.peer import public_fields
from tests.simulator.protocol import apply_area_updates, game_frame, read_prop
from .world_case import WorldCase, transfer_for_test

JUMP, GROUND, ROLL, WATER = 355002958, 1263982498, 796547199, 347357744
DRESS, RIDE, DOWN, MODE = 1887312779, 1839813491, 1525686694, 1458985281


class CatalogMobility(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def update(self, viewer, source=None):
        while True:
            kind, packet = await viewer.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                break
            self.assertEqual(packet.method.index, 1921597561)
        self.assertEqual(packet.guid, (source or viewer).entity.guid)
        state = viewer.peer if source else viewer.properties
        fields = apply_area_updates(state, packet.props)
        if source:
            public_fields(packet.props, initial=False, catalog=True)
            self.assertNotIn(NORMAL_BAG, fields)
            self.assertEqual(state['jump'].keys(), {'InWater', 'InDeepWater'})
            self.assertNotIn('FLY_SPD', state['attr'])
            self.assertEqual(state['mount'].keys(), {'used_mount', 'riding_mode', 'is_riding', 'is_flying'})
        return fields

    async def rpc(self, viewer, name, *args):
        want = self.server.rpc_catalog.get(name).index
        while True:
            packet = await viewer.expect(11, pb.AreaMessage)
            if packet.method.index == 1921597561 and want != 1921597561:
                continue
            break
        self.assertEqual((packet.id, packet.guid), (viewer.entity.id, viewer.entity.guid))
        self.assertEqual(packet.method.index, want)
        self.assertEqual(read_prop(packet.param) or [], list(args))

    async def event(self, viewer, source, number, data):
        await self.rpc(viewer, 'sync_by_id', source.entity.id, number, [data])

    async def jump(self, a, b, code, event, *, landing=None):
        await a.call(JUMP, code, list(a.xyz) if landing is None else landing, 0.)
        self.assertIn('jump', await self.update(a))
        await self.rpc(a, 'rpc_client_jump_on_syn_info')
        if b:
            await self.event(b, a, event, {'jump_state': code})
        return a.properties['jump']

    async def begin_roll(self, client, player):
        body = player.actor.body
        roll = self.world.tw.get('jump_cost', f'{body.school}_roll_1')['id']
        tid = player.combat.last_tid + 1
        data = [body.yaw, list(body.position), b'', 0, b'', b'', 0, 1, roll, tid, [], b'', []]
        await client.call(self.server.rpc_catalog.get('combat_skill_begin').index, data)
        await self.rpc(client, 'rpc_combat_skill_begin_succ', {'skill_tid': tid})
        # Combat publishes the skill state before the stamina delta.
        await self.update(client)
        return roll

    async def test_fast_jump_glide_empty_fall_and_roll_never_echo(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            self.assertEqual(a.properties['jump']['JP'], 300)
            self.assertEqual(a.properties['attr']['FLY_SPD'], 20)
            for code, expected in ((401, 280), (402, 260), (403, 220), (404, 220), (660, 220)):
                jump = await self.jump(a, b, code, 18 if code == 401 else 19)
                self.assertEqual(jump['JP'], expected)
            self.assertEqual(jump['JP_resume_speed'], -50)
            # Advance only the jump clock, keeping socket deadlines independent.
            async with player.lock:
                empty = jump['JP_resume_ts'] + jump['JP'] / -jump['JP_resume_speed'] + 0.1
                clock = SimpleNamespace(time=lambda: empty, monotonic=time.monotonic)
                with patch.object(qinggong, 'time', clock):
                    await qinggong.tick_locked(self.world, player, player.air.glide_until)
            exhausted = (await self.update(a))['jump']
            self.assertEqual((exhausted['JP'], exhausted['JP_resume_speed']), (0, 5))
            await self.rpc(a, 'rpc_client_jump_on_syn_info')
            await self.rpc(a, 'rpc_client_jump_fall')
            await self.event(b, a, 19, {'jump_state': 1172})
            await a.call(JUMP, 1172, [], 0.)
            await a.call(GROUND, 1)
            jump = await self.jump(a, b, 2180, 21)
            self.assertEqual(jump['JP_resume_speed'], 40)
            await a.call(JUMP, 0, [], 0.)
            await a.call(ROLL)
            await a.time_sync()
            await b.time_sync()
            self.assertFalse(player.air.active)
            self.assertEqual(self.server.gaps.counts['action', 'rpc_server_jump_cost_by_roll',
                                                     'unmatched_roll'], 1)

    async def test_roll_persistence_no_implicit_offline_recovery(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.enter(a)
            await self.enter(b, 2)
            await self.appears(a, b)
            observer = await self.appears(b, a)
            await self.begin_roll(a, player)
            await a.call(ROLL)
            jump = (await self.update(a))['jump']
            self.assertEqual(jump['JP'], 270)
            await self.rpc(a, 'rpc_client_jump_on_syn_info')
            await b.call('time_sync', 1)
            # Skill and public combat properties may arrive before the
            # observer's barrier. Check every delta for a stamina leak.
            while True:
                kind, packet = await b.receive({10: pb.AoiProp, 11: pb.AreaMessage})
                if kind == 10:
                    self.assertEqual(packet.guid, a.entity.guid)
                    delta = apply_area_updates(observer, packet.props)
                    self.assertLessEqual(delta.keys(), player.actor.properties.snapshot(View.OBSERVER).keys())
                    self.assertEqual(observer['jump'].keys(), {'InWater', 'InDeepWater'})
                elif packet.method.md5 == b'client_sync':
                    event, data = read_prop(packet.param)
                    self.assertEqual((event, data['s']), (900001, 1))
                    break
                else:
                    self.assertEqual(packet.method.md5, b'sync_by_id')
            self.assertNotIn('JP', player.actor.properties.snapshot(View.OBSERVER)['jump'])
            self.assertEqual(player.actor.properties.snapshot(View.STORE)['jump']['JP'], 270)
        await self.wait_empty()
        saved = player.actor.properties.snapshot(View.STORE)['jump']['JP']
        self.assertGreaterEqual(saved, 270)
        self.assertLess(saved, 300)
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['jump']['JP'], saved)
            self.assertGreater(a.properties['jump']['JP_resume_ts'], jump['JP_resume_ts'])
            self.assertEqual((await self.update(a))['jump']['JP'], 300)
            await self.rpc(a, 'rpc_client_jump_on_syn_info')

    async def test_slow_jump_rejections_water_scope_and_safe_landing(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.enter(a)
            await self.enter(b, 2)
            await self.appears(a, b)
            b.peer = await self.appears(b, a)
            old = player.actor.properties.revision
            for code in (8192, -1):
                await a.call(JUMP, code, [], 0.)
            await a.call(JUMP, 305, [1., 2.], 0.)
            await a.call(JUMP, 305, [], float('nan'))
            await a.call(GROUND, 9)
            await a.call(WATER, 0, 2104)
            await a.call(WATER, 4, 74)
            await a.time_sync()
            await b.time_sync()
            self.assertEqual(player.actor.properties.revision, old)
            for code, expected in ((0, (1, 0)), (2, (1, 1)), (3, (1, 0)), (1, (0, 0))):
                await a.call(WATER, code, 74)
                for fields in (await self.update(a), await self.update(b, a)):
                    jump = fields['jump']
                    self.assertEqual((jump['InWater'], jump['InDeepWater']), expected)
            x, y, z = a.xyz
            away = self.world.tables.get('scenes', 2104)['spawn']
            await a.call(GROUND, 0)
            self.assertEqual((await self.jump(a, b, 305, 18))['JP'], 290)
            await a.call(JUMP, 305, [], 0.)
            await self.jump(a, b, 339, 19)
            await a.call(ROLL)
            await a.send(a.movement(x, y + 1, z, speed=0))
            await b.expect(8, pb.AoiInfo)
            self.assertEqual(player.session.char.position, player.actor.body.position)
            prev_jp = a.properties['jump']['JP']
            self.assertLess((await self.jump(a, b, 338, 19))['JP'], prev_jp)
            prev_jp = a.properties['jump']['JP']
            self.assertLess((await self.jump(a, b, 339, 19))['JP'], prev_jp)
            await self.jump(a, b, 1107, 19)
            await a.call(GROUND, 1)
            await self.jump(a, b, 2115, 21, landing=away)
            self.assertEqual(player.session.char.position, player.actor.body.position)
            for _ in range(2):
                await a.send(a.movement(x + .2, y, z, speed=0))
            try:
                while True:
                    await asyncio.wait_for(a.receive({10: pb.AoiProp}), timeout=.05)
            except TimeoutError:
                pass
            await a.time_sync()
            await b.expect(8, pb.AoiInfo)
            await b.time_sync()
            self.assertFalse(player.air.active)
            self.assertAlmostEqual(player.session.char.position[0], x + .2, places=4)

    async def test_manual_cancel_closes_other_jump_without_pose_restore(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            await self.jump(a, b, 337, 18)
            async with player.lock:
                self.assertTrue(await qinggong.cancel_flight_locked(self.world, player))
            self.assertEqual((await self.update(a))['jump']['JP_resume_speed'], 40)
            await self.rpc(a, 'rpc_client_jump_on_syn_info')
            await self.event(b, a, 21, {'jump_state': 0})
            self.assertEqual(player.actor.body.position, a.xyz)
            self.assertEqual(player.air.jump_state, 0)
            await b.time_sync()

    async def test_yunmeng_standing_third_jump_returns_before_and_after_land_cue(self):
        await self.start()
        async with self.client() as a:
            with patch.dict(CHARACTER, school=3, body_type=0):
                player = await self.enter(a)
            x, y, z = a.xyz
            start = time.monotonic()
            clock = SimpleNamespace(monotonic=lambda: start + ms / 1000, time=time.time)

            async def move(offset):
                info = pb.PositionInfo(pos=pb.Position(x=x, y=y+offset, z=z),
                                       dir=pb.Direction(yaw=a.yaw))
                await a.send(game_frame(7, pb.ForwardPosInfo(entityid=a.entity.id, pos=info)))
                await a.time_sync()
                self.assertAlmostEqual(player.actor.body.position[1], y+offset, places=4)

            # TW 63.1.1.79 Android scene 74. Replay the observed intervals and
            # relative heights, with no optional speed, on a fresh local spawn.
            with movement_clock(clock, qinggong):
                ms = 0
                await self.jump(a, None, 305, 18)
                ms = 10
                await move(-.0058)
                await a.call(GROUND, 0)
                for ms, height in ((117, .906), (238, 2.4276), (360, 3.1143)):
                    await move(height)
                ms = 441
                await self.jump(a, None, 306, 19)
                for ms, height in ((481, 3.2666), (602, 3.7805), (723, 5.0966),
                                   (843, 7.0954), (963, 7.6081), (1084, 7.2707)):
                    await move(height)
                ms = 1165
                self.assertEqual((await self.jump(a, None, 307, 19))['JP'], 240)
                for ms, height in ((1204, 7.4101), (1322, 9.2253), (1443, 11.4645),
                                   (1563, 13.5347), (1683, 15.1549), (1800, 15.5934),
                                   (1918, 15.3769), (2037, 14.7865), (2158, 13.4954),
                                   (2278, 11.3123), (2401, 8.1262)):
                    await move(height)
                # Remaining heights use evenly divided interpolation from recorded times.
                ms = 2522
                await move(8.1262 / 2)
                ms = 2641
                await move(0)
                self.assertTrue(player.air.active)
                await a.call(GROUND, 1)
                ms = 2682
                await self.jump(a, None, 1075, 19)
                ms = 2722
                await self.jump(a, None, 2083, 21)
                self.assertFalse(player.air.active)
                ms = 2761
                await move(0)
                self.assertFalse(player.air.active)
                self.assertEqual(self.server.counters['rejected_moves'], 0)

    async def item(self, a, number):
        await self.admin.execute(f'@add {number} 1', guid=a.entity.guid)
        bag = (await self.update(a))[NORMAL_BAG]
        return next(row['ID'] for _, row in item_entries(bag) if row['No'] == number)

    async def unlock(self, a, number, no):
        key = await self.item(a, number)
        await a.call(self.server.rpc_catalog.get('rpc_use_stuff').index, key)
        fields = await self.update(a)
        self.assertFalse(any(row['ID'] == key for _, row in item_entries(fields[NORMAL_BAG])))
        # Only permanent 桃花驹 / 逍遥游 complete yayun_achievement 152 / 720.
        if aid := {206043: 152, 206099: 720}.get(number):
            self.assertEqual(fields['yayun_achieve']['achievements'][str(aid)]['finish'], 1)
            await self.rpc(a, 'rpc_yayun_achieve_finish', aid, [])
        await self.rpc(a, 'rpc_stuff_operation_back', 1, 0, {'No': number})
        return fields['mounts_data']['has_mounts'][no]

    async def guest(self, a):
        player = await self.enter(a)
        await transfer_for_test(self.world, player, 2104)
        self.assertEqual(await a.transferred(), 2104)
        await self.arrived(a)
        return player

    async def disconnect_riding(self, *, recovering=False):
        await self.start()
        async with self.client() as a:
            player = await self.guest(a)
            props = player.actor.properties
            base_speed = a.properties['attr']['SPD_RIDE_FAST']
            self.assertEqual(await self.unlock(a, 206043, 39), -1)
            await a.call(DRESS, 39, 1)
            selection = (await self.update(a))['mounts_data']
            # Exercise the quarter-second ride within one gift accounting
            # second. Crossing the second boundary requires a logout write.
            start = props.snapshot_root('online_gift_data', View.OWNER)['ts_last_cal']
            clock = SimpleNamespace(time=lambda: start, monotonic=time.monotonic)
            with patch.object(qinggong, 'time', clock):
                if recovering:
                    roll = await self.begin_roll(a, player)
                    await a.call(ROLL)
                    self.assertEqual((await self.update(a))['jump']['JP'], 270)
                    await self.rpc(a, 'rpc_client_jump_on_syn_info')
                    await a.call(self.server.rpc_catalog.get('rpc_combat_skill_end').index,
                                 [roll, 0, player.combat.last_tid + 1])
                await a.call(RIDE)
                await self.update(a)
                await self.event(a, a, 41, {'model_id': 10058, 'e_c': 0})
                await a.call(MODE, 2)
                await self.update(a)
                await self.event(a, a, 44, {'new_mode': 2})
                ride_speed = a.properties['attr']['SPD_RIDE_FAST']
                self.assertLess(ride_speed, base_speed)
                revision = props.revision
                end = SimpleNamespace(time=lambda: start + .25, monotonic=time.monotonic)
                with patch.object(runtime, 'time', end):
                    a.writer.close()
                    await self.wait_empty()
        # Reopen the checkpoint without the login callback that masks stale riding state.
        with Checkpoints(self.config.database) as db:
            saved = db.load(props.entity_id, props.guid, props.schema, props.version, {})
            self.assertEqual(db.pending(props.entity_id), [])
        forbidden = self.config.spaceno == 74
        self.assertEqual(saved.revision, revision + int(forbidden or recovering))
        state = saved.snapshot(View.STORE)
        self.assertEqual(state['mounts_data'], selection)
        self.assertEqual(state['mount'], dict(is_riding=not forbidden, used_mount='' if forbidden else '39',
                                              riding_mode=0 if forbidden else 2))
        self.assertEqual(state['attr']['SPD_RIDE_FAST'], base_speed if forbidden else ride_speed)
        self.assertEqual(state['jump']['JP'], 280 if recovering else 300)
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.map_no, self.config.spaceno)
            self.assertEqual(a.properties['mounts_data'], selection)
            self.assertEqual(a.properties['mount']['is_riding'], not forbidden)
            self.assertEqual(a.properties['jump']['JP'], state['jump']['JP'])

    async def test_disconnect_clears_ride_at_forbidden_home_without_stamina_change(self):
        await self.disconnect_riding()

    async def test_disconnect_commits_dismount_and_stamina_in_one_revision(self):
        await self.disconnect_riding(recovering=True)

    async def test_disconnect_keeps_ride_at_permitted_home_without_extra_writes(self):
        self.config = replace(self.config, spaceno=2001)
        await self.disconnect_riding()

    async def join_guest(self, b, a):
        player = await self.enter(b, 2)
        await transfer_for_test(self.world, player, 2104)
        self.assertEqual(await b.transferred(), 2104)
        await b.send(b.movement(*b.xyz, yaw=b.yaw, speed=0))
        await self.appears(a, b)
        b.peer = await self.appears(b, a)

    async def mounted_event(self, a, b, number, data):
        for viewer in (a, b):
            await self.update(viewer, None if viewer is a else a)
            await self.event(viewer, a, number, data)
        self.assertEqual(a.properties['mount'], b.peer['mount'])
        self.assertEqual(a.properties['mounts_data'], b.peer['mounts_data'])
        self.assertEqual(a.properties['attr']['SPD_RIDE_FAST'], b.peer['attr']['SPD_RIDE_FAST'])

    async def test_dress_ride_lead_down_and_newcomer_snapshot(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.guest(a)
            await a.call(RIDE)
            await self.event(a, a, 41, {'e_c': 34001})
            await self.rpc(a, 'rpc_notice_pop', 152216, ['尚未擁有可用的陸地坐騎，請先啟用並裝備。'.encode()])
            self.assertEqual(await self.unlock(a, 206043, 39), -1)
            await a.call(DRESS, 39, 1)
            selection = (await self.update(a))['mounts_data']
            self.assertEqual(selection['dress_mounts'], {1: 39})
            self.assertEqual(selection['dress_mount'], 39)
            await a.call(RIDE)
            self.assertEqual((await self.update(a))['mount']['used_mount'], b'39')
            await self.event(a, a, 41, {'model_id': 10058, 'e_c': 0})
            await self.join_guest(b, a)
            self.assertEqual(b.peer['mount']['is_riding'], 1)
            self.assertEqual(b.peer['mounts_data'], selection)
            self.assertEqual(b.peer['mount'], a.properties['mount'])
            self.assertNotIn('FLY_SPD', b.peer['attr'])
            self.assertNotIn('JP', b.peer['jump'])
            self.assertNotIn(NORMAL_BAG, b.peer)
            await b.time_sync()  # No replay of the earlier mount-up.
            speed = b.peer['attr']['SPD_RIDE_FAST']
            self.assertEqual(speed, 540)
            await a.call(MODE, 2)
            await self.mounted_event(a, b, 44, {'new_mode': 2})
            self.assertEqual(b.peer['mount']['riding_mode'], 2)
            self.assertAlmostEqual(b.peer['attr']['SPD_RIDE_FAST'],
                                   speed * (1 + self.world.tw.get('riding_mode_data', 2)['speedup']))
            saved = player.actor.properties.snapshot(View.STORE)
            self.assertTrue(saved['mount']['is_riding'])
            self.assertEqual(saved['mount']['riding_mode'], 2)
            revision = player.actor.properties.revision
            for mode in (2, 3, -1, '1'):
                await a.call(MODE, mode)
            await a.call(JUMP, 305, [], 0.)
            await a.call(DOWN, {})
            await a.call(RIDE)
            await self.event(a, a, 41, {'e_c': 34010})
            await self.rpc(a, 'rpc_notice_pop', 152216, ['目前已在騎乘中。'.encode()])
            await a.time_sync()
            await b.time_sync()
            self.assertEqual(player.actor.properties.revision, revision)
            await a.call(MODE, 1)
            await self.mounted_event(a, b, 44, {'new_mode': 1})
            self.assertEqual(b.peer['attr']['SPD_RIDE_FAST'], speed)
            await a.call(DOWN, b'')  # MountService.down() default argument.
            await self.mounted_event(a, b, 43, {})
            self.assertEqual(b.peer['mount']['used_mount'], b'')
            self.assertEqual(b.peer['mount']['is_riding'], 0)
            self.assertEqual(b.peer['mounts_data']['dress_mount'], 39)
            await a.call(RIDE)
            await self.mounted_event(a, b, 41, {'model_id': 10058, 'e_c': 0})
            self.assertEqual(b.peer['mount']['is_riding'], 1)
            await a.call(DOWN, None)
            await self.mounted_event(a, b, 43, {})
            await a.call(RIDE)
            await self.mounted_event(a, b, 41, {'model_id': 10058, 'e_c': 0})
            async with player.lock:
                self.assertTrue(await mounts.dismount_locked(self.world, player))
                self.assertFalse(await mounts.dismount_locked(self.world, player))
            await self.mounted_event(a, b, 43, {})
            await a.time_sync()
            await b.time_sync()
        await self.wait_empty()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.properties['mounts_data'], selection)
            self.assertEqual(a.properties[NORMAL_BAG]['count'], 0)
            await a.call(RIDE)
            await self.event(a, a, 41, {'e_c': 34011})
            await self.rpc(a, 'rpc_notice_pop', 152216, ['此場景無法騎乘。'.encode()])

    async def test_owner_item_only_permanent_duplicates_and_forbidden_scene(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.enter(a)
            await self.enter(b, 2)
            await self.appears(a, b)
            b.peer = await self.appears(b, a)
            use = self.server.rpc_catalog.get('rpc_use_stuff').index
            key = await self.item(a, 206001)
            self.assertEqual((await a.expect(11, pb.AreaMessage)).method.index, 1921597561)
            await b.call(use, key)
            await self.rpc(b, 'rpc_stuff_operation_back', 1, 105096, {})
            await b.time_sync()
            await a.call(DRESS, 1, 1)
            await a.time_sync()
            self.assertEqual(a.properties['mounts_data']['dress_mount'], -1)
            await a.call(use, key)
            await self.update(a)
            await self.rpc(a, 'rpc_stuff_operation_back', 1, 0, {'No': 206001})
            fields = await self.update(b, a)
            self.assertEqual(fields.keys(), {'mounts_data'})
            self.assertEqual(fields['mounts_data']['has_mounts'], {1: -1})
            await a.call(DRESS, 1, 1)
            await self.update(a)
            await self.update(b, a)
            duplicate = await self.item(a, 206001)
            revision = player.actor.properties.revision
            await a.call(use, duplicate)
            await self.rpc(a, 'rpc_stuff_operation_back', 1, 108618, {'No': 206001})
            await a.call(DRESS, 1, 2)
            await a.call(DRESS, 39, 1)
            await a.call(DRESS, '1', 1)
            await a.call(DRESS, 1, '1')
            await a.call(RIDE)
            await self.event(a, a, 41, {'e_c': 34011})
            await self.rpc(a, 'rpc_notice_pop', 152216, ['此場景無法騎乘。'.encode()])
            await b.time_sync()
            self.assertEqual(player.actor.properties.revision, revision)
            self.assertEqual(a.properties[NORMAL_BAG]['count'], 1)
            self.assertEqual(b.peer['mount']['is_riding'], 0)
            self.assertEqual(b.peer['mounts_data']['dress_mounts'], {1: 1})

    async def test_r6_water_mount_cannot_ride_on_land_then_select_a_land_mount(self):
        await self.start()
        async with self.client() as a:
            player = await self.guest(a)
            await self.unlock(a, 206099, 82)  # R6 saved has_mounts={82:-1}, dress_mounts={}
            saved = player.actor.properties.snapshot(View.STORE)
            await a.call(RIDE)
            await self.event(a, a, 41, {'e_c': 34001})
            await self.rpc(a, 'rpc_notice_pop', 152216, ['尚未擁有可用的陸地坐騎，請先啟用並裝備。'.encode()])
            self.assertEqual(self.server.gaps.counts['mount', 'rpc_mount_ride', 'no_compatible_mount'], 1)
            self.assertEqual(player.actor.properties.snapshot(View.STORE), saved)
            await self.unlock(a, 206043, 39)
            await a.call(DRESS, 39, 1)
            await self.update(a)
            await a.call(RIDE)
            self.assertTrue((await self.update(a))['mount']['is_riding'])
            await self.event(a, a, 41, {'model_id': 10058, 'e_c': 0})
            self.assertEqual(player.actor.properties.snapshot(View.STORE)['mounts_data']['dress_mounts'], {1: 39})

    async def test_xiaoyaoyou_timed_and_permanent_share_one_mount(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            use = self.server.rpc_catalog.get('rpc_use_stuff').index
            end = await self.unlock(a, 206102, 82)
            self.assertGreater(end, time.time())
            key = await self.item(a, 206102)
            before = player.actor.properties.snapshot(View.STORE)
            await a.call(use, key)
            await self.rpc(a, 'rpc_stuff_operation_back', 1, 6, {'No': 206102})
            await self.rpc(a, 'rpc_notice_pop', 152216,
                           ['此坐騎仍在使用期限內，暫不支援續期，道具未消耗。'.encode()])
            self.assertEqual(player.actor.properties.snapshot(View.STORE), before)
            self.assertEqual(await self.unlock(a, 206099, 82), -1)
            before = player.actor.properties.snapshot(View.STORE)
            await a.call(use, key)
            await self.rpc(a, 'rpc_stuff_operation_back', 1, 108618, {'No': 206102})
            self.assertEqual(player.actor.properties.snapshot(View.STORE), before)

    async def test_expiry_and_dress_change_dismount_every_viewer(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player = await self.guest(a)
            await self.unlock(a, 206001, 1)
            now = int(time.time())
            end = await self.unlock(a, 206083, 39)
            self.assertGreaterEqual(end, now + 24 * 3600)
            self.assertLessEqual(end, int(time.time()) + 24 * 3600)
            await a.call(DRESS, 1, 1)
            await self.update(a)
            await self.join_guest(b, a)
            await a.call(RIDE)
            await self.mounted_event(a, b, 41, {'model_id': 10000, 'e_c': 0})
            await a.call(MODE, 2)  # ride_data[1].riding_mode = (1,9).
            await a.time_sync()
            await b.time_sync()
            await a.call(DRESS, 39, 1)
            await self.mounted_event(a, b, 43, {})
            self.assertEqual(b.peer['mounts_data']['dress_mount'], 39)
            await a.call(RIDE)
            await self.mounted_event(a, b, 41, {'model_id': 10058, 'e_c': 0})
            async with player.lock:
                await mounts.expire_locked(self.world, player, end)
            await self.mounted_event(a, b, 43, {})
            self.assertEqual(b.peer['mounts_data'],
                             {'dress_mount': -1, 'dress_mounts': {}, 'has_mounts': {1: -1}})
            await a.call(RIDE)
            await self.event(a, a, 41, {'e_c': 34001})
            await self.rpc(a, 'rpc_notice_pop', 152216, ['請先裝備陸地坐騎。'.encode()])
            await b.time_sync()

    async def test_disconnect_charges_only_active_glide_time_and_never_stores_air_pose(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            home = a.xyz
            for code in (401, 402, 403, 404, 660):
                jump = await self.jump(a, None, code, 18 if code == 401 else 19)
            x, y, z = a.xyz
            await a.send(a.movement(x + .25, y, z, speed=20))
            await a.time_sync()
            self.assertNotEqual(player.actor.body.position, home)
            self.assertEqual(player.air.ground_pose(player).position, home)
            # Simulate two seconds online between the glide and a disconnect.
            clock = SimpleNamespace(time=lambda: jump['JP_resume_ts'] + 2., monotonic=time.monotonic)
            with patch.object(runtime, 'time', clock):
                a.writer.close()
                await self.wait_empty()
            self.assertEqual(player.actor.properties.snapshot(View.STORE)['jump']['JP'], 120)
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(a.xyz, home)
            self.assertEqual(a.properties['jump']['JP'], 120)
            self.assertEqual(a.properties['jump']['JP_resume_speed'], 40)

    async def test_failed_charge_and_combat_cancel_leave_no_unpaid_airborne_body(self):
        await self.start()
        async with self.client() as a, self.client() as b:
            player, _ = await self.pair(a, b)
            props = player.actor.properties
            baseline = props.snapshot(View.STORE)
            async with player.lock:
                with patch.object(self.world, 'change_locked', side_effect=OSError):
                    with self.assertRaises(OSError):
                        await qinggong.handle_locked(self.world, player, 'rpc_jump_state_change',
                                                     [305, list(a.xyz), 0.])
                self.assertFalse(player.air.active)
                self.assertIs(player.actor.body, player.session.char)
                self.assertEqual(props.snapshot(View.STORE), baseline)
            await a.time_sync()
            await b.time_sync()
            await self.jump(a, b, 401, 18)
            async with player.lock:
                self.assertTrue(await qinggong.cancel_flight_locked(self.world, player))
                self.assertFalse(await qinggong.cancel_flight_locked(self.world, player))
            self.assertEqual((await self.update(a))['jump']['JP_resume_speed'], 40)
            await self.rpc(a, 'rpc_client_jump_on_syn_info')
            await self.event(b, a, 21, {'jump_state': 0})
            self.assertIsNone(player.air.speed_limit)
            await b.time_sync()

    async def test_ground_water_and_map_return_recheck_active_mount(self):
        await self.start()
        async with self.client() as a:
            player = await self.guest(a)
            await self.unlock(a, 206043, 39)
            await a.call(DRESS, 39, 1)
            await self.update(a)
            await a.call(GROUND, 0)
            await a.call(RIDE)
            await self.event(a, a, 41, {'e_c': 34010})
            await self.rpc(a, 'rpc_notice_pop', 152216, ['請在落地後再上馬。'.encode()])
            await a.call(GROUND, 1)
            await a.call(RIDE)
            await self.update(a)
            await self.event(a, a, 41, {'e_c': 0, 'model_id': 10058})
            await a.call(WATER, 2, 2104)
            self.assertFalse((await self.update(a))['mount']['is_riding'])
            await self.event(a, a, 43, {})
            self.assertEqual((await self.update(a))['jump']['InDeepWater'], 1)
            await a.call(RIDE)
            await self.event(a, a, 41, {'e_c': 34001})
            await self.rpc(a, 'rpc_notice_pop', 152216, ['尚未擁有可用的水上坐騎，請先啟用並裝備。'.encode()])
            await a.call(WATER, 1, 2104)
            await self.update(a)
            await a.call(RIDE)
            await self.update(a)
            await self.event(a, a, 41, {'e_c': 0, 'model_id': 10058})
            await transfer_for_test(self.world, player, self.world.visits.home)
            self.assertFalse((await self.update(a))['mount']['is_riding'])
            await self.event(a, a, 43, {})
            self.assertEqual(await a.transferred(), 74)
            await self.arrived(a)
            self.assertEqual(player.actor.properties.snapshot(View.STORE)['mounts_data']['dress_mount'], 39)
