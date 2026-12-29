"""TW 63.1.1.79 server-only draft. Real TCP, temporary SQLite, no Android writes.

Engine W2 P8515/P8528 give Y and XZ distances only. Project their XZ along
the next measured direction. Missing combat and portal samples are reconstructed
from the archive, not claimed as captured coordinates.
"""
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import actions, combat, dungeon_cues, movement, p9_guanshan, runtime
from hjyy.services.tw_contracts import sync_event
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as engine
from tests.integration import test_ew2b_hotfix_mobility as previous, test_wave1c_story as story
from tests.integration.lv129_support import Loopback


class Mobility(Loopback):
    clock = previous.Mobility.clock
    pose = previous.Mobility.pose
    replay = previous.Mobility.replay
    harbor = previous.Mobility.harbor
    barrier = previous.Mobility.barrier
    cast = engine.Realtime.cast
    records = engine.Realtime.records
    pause_ticks = engine.Realtime.pause_ticks
    checkpoint = story.Story.checkpoint

    def gameplay_time(self):
        start = time.time() - self.ms / 1000
        clock = SimpleNamespace(monotonic=self.now, time=lambda: start + self.ms / 1000)
        for module in (runtime, movement, combat):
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
        await self.replay([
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

    async def test_trap_portal_discards_only_old_poses_and_retries_once(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        row = inst.flow.traps[51]
        old, new = row['position'], row['chuansong_zuobiao']
        await self.move_to(self.role, old)
        self.ms = 120
        await self.pose(old, -2.196689)
        travel = self.role.travel
        self.assertEqual(travel.relocation.anchor, new)
        before = travel.updated, travel.remaining
        for _ in range(31):
            self.ms += 120
            await self.pose(old)
        self.assertEqual(self.role.actor.body.position, new)
        self.assertEqual(before, (travel.updated, travel.remaining))
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.ms += 2000
        async with self.role.lock:
            await self.role.air.tick(self.role, self.now())
        await self.pose(old)
        self.ms = 31934
        await self.pose(old)
        self.assertEqual(self.server.counters['position_corrections'], 1)
        await self.pose((150.482071, -220.297302, 430.572388), -2.504269)
        self.assertIsNone(travel.relocation)
        await self.pose(old)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        bad, = [r for r in self.records('protocol') if r['event'] == 'rejected_move']
        self.assertEqual(bad['mode'], 'ground')
        self.assertGreater(bad['distance'], bad['available'])

    async def harbor_cast(self, number, serial, start, yaw):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        async with self.role.lock:
            target = inst.flow._station(self.world, inst, serial)
            await self.world.transform_locked(self.role, start, yaw, source='integration')
            await self.world.flush_owner(self.role)
        self.ms = 500
        await self.pose(start, yaw)
        await self.cast(self.peer, self.role, number, target.entity.wire_id)
        return target

    async def test_backstep_uses_signed_translation_and_never_grants_forward_dash(self):
        start = (156.031525, -220.264526, 406.564362)
        yaw = -3.137602
        await self.harbor_cast(407, 70, start, yaw)
        for dt, x, z in ((46, 156.030106, 406.21069), (115, 156.029312, 406.01215),
                         (195, 156.029144, 405.96973), (235, 156.029144, 405.96973),
                         (635, 156.040878, 408.910614)):
            self.ms = 500 + dt
            await self.pose((x, start[1], z), yaw)
        self.ms = 1195
        offset = dungeon_cues.timeline(407, 1003)['trans'][-1][2][2]
        # P16863 is the last stationary pose before the model moves backwards.
        final = (156.029144+offset*math.sin(yaw), start[1], 405.96973+offset*math.cos(yaw))
        await self.pose(final, yaw)
        self.assertLess(math.dist(self.role.actor.body.position, final), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        await self.pose(start, yaw)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertLess(math.dist(self.role.actor.body.position, final), .001)

    async def test_target_dash_uses_visible_monster_and_skill_dest_pos_fix(self):
        start = (291.877106, -216.04071, 580.777344)
        yaw = .05221153
        target = await self.harbor_cast(420, 8, start, yaw)
        self.ms += 3
        await self.pose((291.894989, start[1], 581.119385), yaw)
        self.ms += 72
        await self.pose((291.89624, start[1], 581.14325), yaw)
        self.ms += 637
        dest = target.body.position
        dist = math.dist(start[::2], dest[::2])
        ratio = (dist + self.tw.get('skill', '420_1')['skill_dest_pos_fix']) / dist
        end = tuple(a + (b-a)*ratio for a, b in zip(start, dest))
        await self.pose(end, yaw)
        self.assertLess(math.dist(self.role.actor.body.position, end), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        await self.pose(dest, yaw)
        self.assertLess(math.dist(self.role.actor.body.position, end), .001)

    async def test_all_schools_live_roll_and_owner_debit(self):
        self.clock()
        self.gameplay_time()
        for index, school in enumerate(self.tw.rows['jump_resume']):
            with self.subTest(school=school):
                if school in self.tw.rows['second_school_base_config']:
                    # create_char hides secondary schools. Seed the formal
                    # switch in a disposable checkpoint before sending RPCs.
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
                    self.assertTrue(role.travel.roll.paid)
                    self.assertLess(peer.props['jump']['JP'], before)
                    self.ms += 40
                    await self.pose((start[0], start[1], start[2]+.554))
                    self.ms += 225
                    end = (start[0], start[1], start[2]+role.travel.roll.distance)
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
        self.ms += 120
        step = (393.508179, 62.347988, 381.18692)
        await self.pose(step)
        self.assertLess(math.dist(self.role.actor.body.position, step), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
