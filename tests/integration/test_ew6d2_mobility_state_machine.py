"""EW5 63.1.1.79, server-only draft. TCP loopback, disposable database."""
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.gateway import session as gateway_session
from hjyy.services import actions, combat, movement, qinggong, runtime
from tests.integration import test_engine_e2_combat as engine
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import game_frame


class Wire(Loopback):
    cast = engine.Realtime.cast
    records = engine.Realtime.records
    pause_ticks = engine.Realtime.pause_ticks

    def clock(self):
        self.ms = 0
        base = time.monotonic() + 60

        def mono():
            return base + self.ms / 1000

        self.now = mono
        clock_ns = SimpleNamespace(monotonic=mono, time=lambda: mono())
        for mod in (gateway_session, actions, player_avatar, qinggong):
            self.enterContext(patch.object(mod, 'time', clock_ns, create=True))
        for rpc in ('rpc_start_cutscene', 'start_local_move'):
            route = self.routes.by_name.get(rpc)
            if route is not None:
                self.enterContext(patch.dict(route.handler.__globals__, time=clock_ns))

    def at(self, ms):
        self.exact, self.ms = ms, int(ms)

    def gameplay_time(self):
        if not hasattr(self, 'now'):
            self.clock()
        start = time.time() - self.ms / 1000
        clock = SimpleNamespace(monotonic=self.now, time=lambda: start + self.ms / 1000)
        for module in (runtime, combat):
            self.enterContext(patch.object(module, 'time', clock))
        fn = self.routes.by_name['combat_skill_begin'].handler
        self.enterContext(patch.dict(fn.__globals__, time=clock))

    async def barrier(self):
        stamp = time.monotonic()
        await self.peer.call('time_sync', stamp)
        await self.peer.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == stamp)

    async def pose(self, xyz, yaw=0.):
        info = pb.PositionInfo(pos=pb.Position(x=xyz[0], y=xyz[1], z=xyz[2]),
                               dir=pb.Direction(yaw=yaw), stamp=int(self.ms), sextra=b'')
        msg = pb.ForwardPosInfo(entityid=self.peer.raw.entity.id, pos=info)
        await self.peer.raw.send(game_frame(7, msg))
        await self.barrier()

    async def harbor(self):
        self.peer, self.role = await self.new_peer(0, level=129, school=4)
        await self.peer.call('team_create', 5)
        await self.peer.call('apply_enter_space', 2040, b'', {})
        await self.peer.wait_for(lambda: self.peer.teleports, desc='harbor')
        await self.peer.confirm_arrival()
        await self.stop_loop()
        self.clock()
        return self.mgr.instance_for_player(self.role)

    async def test_movie_cutscene_protects_position_then_normal_pose_recovers(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        flow = inst.flow
        origin = (162.926529, -220.284866, 412.463226)
        await self.move_to(self.role, origin)
        self.peer.transforms.clear()
        row = flow.events[22]
        flow._emit_event(row['serial_id'], row)
        await flow.flush(self.world, inst, self.mgr)
        info = dict(cutscene_no=row['anim_id'], cutscene_id=flow.emitted_events[-1][1]['id'])
        await self.keyword_call(self.peer, 'rpc_start_cutscene', **info, skill_id_interrupted=0)
        await self.barrier()
        self.at(26962)
        self.assertTrue(self.role.air.playback is not None)
        before = self.server.counters['moves']
        tcount = len(self.peer.transforms)
        point = (origin[0] + 2., origin[1] + .0203, origin[2] + 1.)
        for delay in (19, 51):
            self.at(26962 + delay)
            await self.pose(point)
            self.assertEqual(self.role.actor.body.position, origin)
            self.assertEqual(self.server.counters['moves'], before)
            self.assertEqual(len(self.peer.transforms), tcount)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        await self.keyword_call(self.peer, 'rpc_stop_cutscene', **info, skip=0, save=1)
        await self.barrier()
        self.at(29000)
        async with self.role.lock:
            self.role.air.expire_playback(self.role, self.now())
        self.at(29100)
        await self.pose(point)
        self.assertLess(math.dist(self.role.actor.body.position, point), .001)
        self.assertEqual(len(self.peer.transforms), tcount)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertEqual(self.server.counters['rejected_moves'], 0)

    async def test_live_combat_begin_has_zero_commits_and_poses_apply(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        origin = (156.164047, -220.264526, 407.212036)
        dest = (156.007187, -220.264679, 401.64209)
        async with self.role.lock:
            target = inst.flow._station(self.world, inst, 70)
            target.body.position = dest
            await self.world.transform_locked(self.role, origin, -3.1147654, source='integration')
            await self.world.flush_owner(self.role)
        self.at(500)
        await self.pose(origin)
        begin = combat.Combat.begin

        async def delayed(state, *args, **kwargs):
            self.at(561.987)
            return await begin(state, *args, **kwargs)

        with patch.object(combat.Combat, 'begin', delayed):
            await self.cast(self.peer, self.role, 420, target.entity.wire_id)
        for ms, xyz in ((718.517, dest), (758.34, (dest[0], -220.265244, dest[2])),
                        (2849.886, origin), (2887.752, origin)):
            self.at(500 + ms)
            await self.pose(xyz)
            self.assertLess(math.dist(self.role.actor.body.position, xyz), .001)
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing'
                and r['rpc_name'] == 'combat_skill_begin']
        self.assertEqual([r['commit_ms'] for r in rows], [0])
        self.assertGreater(rows[0]['push_ms'], 0)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_two_jiangnan_mounted_local_moves_keep_mount_and_apply_poses(self):
        from hjyy.services import coach

        self.peer, self.role = await self.new_peer(0, level=129, school=4)
        await self.edit(self.role, lambda s: s['mounts_data']['has_mounts'].update({87: -1}))
        await self.arrive(self.peer, self.role, 5, (809.718628, -209.393555, 1255.990234))
        await self.pause_ticks(self.role)
        await self.peer.call('rpc_dress_mount_by_No', 87, 1)
        await self.peer.call('rpc_mount_ride')
        await self.peer.wait_for(lambda: self.peer.props['mount']['is_riding'], desc='coach rider')
        self.clock()
        for no, delay, origin, gap in ((8, 1202.327, (809.718628, -209.393555, 1255.990234), 13.223),
                                       (7, 1540.401, (809.567444, -209.393555, 1256.018921), .111)):
            await self.move_to(self.role, origin)
            row = self.tw.get('spaces.s5.transportation_npc', no)
            dest, _ = coach.coach_stand_point(row)
            self.at(self.ms + delay)
            await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
            await self.peer.wait_for(lambda: self.role.travel.local_moving)
            self.at(self.exact + gap)
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(dest), b=True)
            await self.barrier()
            self.assertFalse(self.role.travel.local_moving)
            # STOP never server-teleports a rider; client pose reports arrival.
            self.assertLess(math.dist(self.role.actor.body.position, origin), .001)
            self.at(self.exact + (36.184 if no == 8 else .099))
            await self.pose(dest)
            self.assertLess(math.dist(self.role.actor.body.position, dest), .001)
            self.assertTrue(self.peer.props['mount']['is_riding'])
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
