"""TW 63.1.1.79 server-only draft. Real TCP, temporary SQLite, no Android writes."""
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.gateway import session as gateway_session
from generated import common_pb2 as pb
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import actions, combat, movement, mounts, p9_guanshan, qinggong, runtime
from hjyy.services.tw_contracts import sync_event
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as engine
from tests.integration import test_wave1c_story as story
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import game_frame


class Mobility(Loopback):
    cast = engine.Realtime.cast
    records = engine.Realtime.records
    pause_ticks = engine.Realtime.pause_ticks
    checkpoint = story.Story.checkpoint

    def clock(self):
        self.ms = 0
        base = time.monotonic() + 60

        def mono():
            return base + self.ms / 1000

        clock_ns = SimpleNamespace(monotonic=mono, time=lambda: mono())
        for module in (gateway_session, actions, player_avatar, qinggong, mounts):
            self.enterContext(patch.object(module, 'time', clock_ns, create=True))
        fn = self.routes.by_name.get('rpc_start_cutscene')
        if fn is not None:
            self.enterContext(patch.dict(fn.handler.__globals__, time=clock_ns))
        self.now = mono

    async def barrier(self):
        stamp = time.monotonic()
        await self.peer.call('time_sync', stamp)
        await self.peer.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == stamp)

    async def pose(self, xyz, yaw=0.):
        info = pb.PositionInfo(pos=pb.Position(x=xyz[0], y=xyz[1], z=xyz[2]),
                               dir=pb.Direction(yaw=yaw), stamp=int(time.monotonic() * 1000),
                               sextra=b'')
        msg = pb.ForwardPosInfo(entityid=self.peer.raw.entity.id, pos=info)
        await self.peer.raw.send(game_frame(7, msg))
        await self.barrier()

    async def replay(self, rows):
        start = self.ms
        last = None
        for elapsed, value in rows:
            self.ms = start + elapsed
            if isinstance(value, tuple):
                xyz, yaw = value[:3], value[3]
                await self.pose(xyz, yaw)
                self.assertLess(math.dist(self.role.actor.body.position, xyz), .001, (elapsed, value))
                last = xyz
            elif isinstance(value, bool):
                await self.peer.call('jump_change_land_state', int(value))
                await self.barrier()
            else:
                xyz = self.role.actor.body.position
                await self.peer.call(actions.JUMP, value, list(xyz), xyz[1])
                await self.barrier()
        return last

    async def harbor(self):
        self.peer, self.role = await self.new_peer(0, level=129, school=4)
        await self.peer.call('team_create', 5)
        await self.peer.call('apply_enter_space', 2040, b'', {})
        await self.peer.wait_for(lambda: self.peer.teleports, desc='harbor')
        await self.peer.confirm_arrival()
        await self.stop_loop()
        self.clock()
        return self.mgr.instance_for_player(self.role)

    def gameplay_time(self):
        start = time.time() - self.ms / 1000
        clock = SimpleNamespace(monotonic=self.now, time=lambda: start + self.ms / 1000)
        for module in (runtime, combat):
            self.enterContext(patch.object(module, 'time', clock))
        fn = self.routes.by_name['combat_skill_begin'].handler
        self.enterContext(patch.dict(fn.__globals__, time=clock))

    async def test_tower_coalesced_rise_and_fall(self):
        self.peer, self.role = await self.new_peer(0, school=4)
        await self.arrive(self.peer, self.role, 7)
        await self.pause_ticks(self.role)
        self.clock()
        yaw = -3.113437
        x, z = -849.984802, -148.189957
        origin = (x, -4.995116, z, yaw)
        await self.move_to(self.role, origin[:3])

        def toward(a, b, distance, height):
            ratio = distance / math.dist(a[::2], b[::2])
            return (a[0]+(b[0]-a[0])*ratio, height, a[2]+(b[2]-a[2])*ratio, yaw)

        def interpolate(a, b, t):
            return tuple(left + (right-left)*t for left, right in zip(a, b))

        rise = (-849.955627, 2.7239, -148.090744, yaw)
        peak = (-849.926147, 6.00154, -148.001526, yaw)
        fall = (-850.001587, 2.694578, -148.075806, yaw)
        land = (-850.004578, -4.995116, -148.181015, yaw)
        up = toward(rise, peak, .123971, 4.7448)
        down = toward(fall, land, .040361, -.7965)
        final = await self.replay([
            (0, origin), (0, 305), (84, True), (84, False),
            (84, (x, -3.906017, z, yaw)), (190, (x, -2.720996, z, yaw)),
            (310, (x, -2.505966, z, yaw)), (431, (x, -2.898225, z, yaw)),
            (553, (x, -3.921813, z, yaw)), (595, 306), (674, (x, -4.075734, z, yaw)),
            (795, (x, -1.397673, z, yaw)), (912, (x, -.269188, z, yaw)),
            (1034, (x, .081032, z, yaw)), (1154, (x, .147708, z, yaw)), (1235, 307),
            (1628, (-849.959961, .207991, -148.083344, yaw)), (1628, rise),
            (1628, up), (1638, interpolate(up, peak, 10/250)),
            (1759, interpolate(up, peak, 131/250)), (1878, peak),
            (1998, (-849.974976, 6.030269, -147.921494, yaw)),
            (2116, (-850.03595, 5.770175, -147.960373, yaw)),
            (2236, (-850.019958, 5.081273, -148.03952, yaw)), (2355, 1075),
            (2417, fall), (2474, down), (2595, interpolate(down, land, 121/291)),
            (2636, True), (2716, 2083), (2765, land), (2766, land),
        ])
        self.assertEqual(final, land[:3])
        self.assertLess(math.dist(self.role.actor.body.position, land[:3]), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)

    async def test_trap_portal_teleports_and_following_poses_apply(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        row = inst.flow.traps[51]
        old, new = row['position'], row['chuansong_zuobiao']
        self.peer.transforms.clear()
        await self.move_to(self.role, old)
        self.peer.transforms.clear()
        await self.pose(old, -2.196689)
        self.assertTrue(self.peer.transforms)
        self.assertLess(math.dist(self.peer.transforms[-1][0], new), 2.)
        point = (150.482071, -220.297302, 430.572388)
        transforms = len(self.peer.transforms)
        await self.pose(point, -2.504269)
        self.assertLess(math.dist(self.role.actor.body.position, point), .001)
        self.assertEqual(len(self.peer.transforms), transforms)
        rejected = self.server.counters['rejected_moves']
        await self.pose((point[0]+.2, point[1], point[2]), math.tau + 1.)
        self.assertEqual(self.server.counters['rejected_moves'], rejected + 1)
        self.assertLess(math.dist(self.role.actor.body.position, point), .001)
        self.assertEqual(len(self.peer.transforms), transforms)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_all_schools_live_roll_and_owner_debit(self):
        self.clock()
        self.gameplay_time()
        for index, school in enumerate(self.tw.rows['jump_resume']):
            with self.subTest(school=school):
                if school in self.tw.rows['second_school_base_config']:
                    self.peer, self.role = await self.new_peer(index, school=1, level=89)
                    await self.edit(self.role, lambda state: p9_guanshan.switch_school(
                        state, self.tw, school, time.time()))
                else:
                    self.peer, self.role = await self.new_peer(index, school=school)
                await self.pause_ticks(self.role)
                role, peer = self.role, self.peer
                row = self.tw.get('jump_cost', f'{school}_roll_1')
                start = role.actor.body.position
                before = peer.props['jump']['JP']
                with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
                    await self.cast(peer, role, row['id'])
                    await self.rpc(peer, actions.ROLL_COST, back='rpc_client_jump_on_syn_info')
                    self.assertLess(peer.props['jump']['JP'], before)
                    self.assertTrue(role.travel._skill is None or role.travel._skill.paid)
                    point = (start[0], start[1], start[2]+.554)
                    await self.pose(point)
                    end = (start[0], start[1], start[2]+1.108)
                    await self.pose(end)
                    self.assertLess(math.dist(role.actor.body.position, end), .001)
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing'
                and r['rpc_name'] == actions.ROLL_COST]
        self.assertEqual(len(rows), 10)
        self.assertTrue(all(r['commit_ms'] == 0 and r['push_ms'] > 0 for r in rows))

    async def test_tutorial_drop_single_revive_and_resume_without_healing(self):
        coop.IDX_MAP[calculate_rpc_index('sync_by_id')] = 'sync_by_id'
        self.peer, self.role = await self.checkpoint(6, 15240, 1)
        await self.pause_ticks(self.role)
        self.clock()
        start = (393.501923, 62.348354, 381.179047)
        await self.move_to(self.role, start)
        await self.edit(self.role, lambda data: data['attr'].update(HP=data['attr']['HP_MAX']//2))
        await self.pose(start, -2.469938)
        before = self.role.actor.properties.snapshot_root('attr', View.OWNER)
        for _ in range(2):
            await self.peer.call('rpc_xinshou_drop_die')
        await self.barrier()
        events = [a for a in self.peer.seen('sync_by_id') if a[1] == sync_event('Revive')]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][1], 11)
        self.assertLess(math.dist(events[0][2][0]['pos'], start), .001)
        self.assertEqual(before, self.role.actor.properties.snapshot_root('attr', View.OWNER))
        self.assertFalse(self.role.combat.dead)
        step = (393.508179, 62.347988, 381.18692)
        await self.pose(step)
        self.assertLess(math.dist(self.role.actor.body.position, step), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
