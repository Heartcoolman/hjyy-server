"""TW 63.1.1.79, server-only draft. TCP peers and disposable SQLite only."""
from dataclasses import replace
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.gateway import session
from hjyy.services import actions, equipment, p10_scene_fall, p9_guanshan, qinggong
from tests.integration import test_ew3b_mobility_v2 as motion, test_ew3d_profile_dispatch_sync as profile
from tests.integration.lv129_support import Loopback


# Engine W3 main-protocol: line, nearest placement, cast origin, last checked
# yaw, rejected horizontal distance, checked samples, (ms from cast, delta Y).
# No rejected packet contained absolute XYZ or the target ID. Reconstruct its
# direction from the last yaw. Do not use the correction as the destination.
DASHES = (
    (3952, 11, (293.971985, -216.026855, 580.397949), -0.9425751, 13.078016,
     ((5, (293.971985, -216.026855, 580.397949)),
      (40, (293.971985, -216.026855, 580.397949))),
     ((717, 0.0151), (757, 0.0065))),
    (4781, 86, (142.096878, -223.164291, 501.672974), 2.17746854, 10.54266,
     ((2, (142.386566, -223.224304, 501.471924)),
      (37, (142.40657, -223.234482, 501.458038)),
      (76, (142.40657, -223.234482, 501.458038))),
     ((717, -0.2704), (759, -0.2866), (798, -0.3196), (878, -0.3327), (917, -0.3327))),
    (5450, 70, (156.05426, -220.264526, 412.220459), -3.13760209, 10.46038,
     ((9, (156.053345, -220.264526, 411.990082)),
      (31, (156.053345, -220.264526, 411.990082))),
     ((709, 0.0), (747, -0.0002))),
    (5936, 70, (155.808319, -220.264526, 408.792603), 3.11356354, 7.128105,
     ((3, (155.811951, -220.264526, 408.662964)),
      (39, (155.811951, -220.264526, 408.662964))),
     ((722, -0.0), (762, -0.0002))),
    (6281, 70, (155.823105, -220.264526, 408.584534), 3.11488366, 7.049399,
     (),
     ((711, -0.0), (751, -0.0002))),
    (6499, 70, (155.838348, -220.264526, 408.01474), 3.1148324, 6.442034,
     (),
     ((709, -0.0001), (750, -0.0004))),
    (6809, 70, (155.710358, -220.264526, 412.787567), 3.11480618, 10.559696,
     (),
     ((711, 0.0), (752, 0.0))),
    (6973, 70, (155.700485, -220.264542, 413.143646), 3.11477661, 10.527833,
     ((2, (155.710861, -220.264526, 412.756836)),
      (38, (155.710892, -220.264526, 412.755707))),
     ((715, 0.0), (754, 0.0))),
    (7109, 70, (155.710892, -220.264526, 412.755707), 3.11477661, 9.957834,
     ((2, (155.726181, -220.264526, 412.185913)),
      (37, (155.726181, -220.264526, 412.185913))),
     ((713, 0.0), (752, 0.0))),
    (7556, 70, (155.741547, -220.264526, 411.608063), 3.11476326, 9.319791,
     (),
     ((715, 0.0), (755, 0.0))),
    (7709, 70, (155.741547, -220.264526, 411.608063), 3.11476326, 9.319791,
     (),
     ((710, 0.0), (750, 0.0))),
    (7863, 70, (155.756836, -220.264526, 411.038269), 3.11476302, 8.749792,
     (),
     ((712, 0.0), (752, 0.0))),
    (7971, 70, (155.756836, -220.264526, 411.038269), 3.11476278, 8.179793,
     ((2, (155.772125, -220.264526, 410.468475)),
      (33, (155.772125, -220.264526, 410.468475))),
     ((709, 0.0), (748, 0.0))),
    (8137, 80, (155.772125, -220.264526, 410.468475), 3.11476278, 5.371746,
     (),
     ((706, 0.0), (749, 0.0))),
    (8292, 80, (155.371307, -220.306641, 415.256653), 3.06614399, 10.497363,
     ((2, (155.386993, -220.306671, 415.049194)),
      (38, (155.386993, -220.306671, 415.049194))),
     ((714, 0.0421), (753, 0.0421))),
    (8436, 80, (155.429962, -220.306747, 414.480804), 3.06614447, 9.927351,
     (),
     ((722, 0.0422), (762, 0.0422))),
    (8564, 80, (155.472931, -220.306824, 413.912415), 3.0661447, 9.357339,
     (),
     ((713, 0.0423), (751, 0.0423))),
    (8908, 80, (155.5159, -220.271484, 413.344025), 3.06614399, 8.217347,
     ((3, (155.558853, -220.264526, 412.775665)),
      (39, (155.558853, -220.264526, 412.775665))),
     ((719, 0.0), (761, 0.0))),
)


class Wire(Loopback):
    lookup = profile.PublicProfile.lookup
    pause_ticks = motion.Mobility.pause_ticks
    pose = motion.Mobility.pose
    barrier = motion.Mobility.barrier
    harbor = motion.Mobility.harbor
    gameplay_time = motion.Mobility.gameplay_time
    cast = motion.Mobility.cast

    def clock(self):
        motion.Mobility.clock(self)
        for module in (actions, session):
            self.enterContext(patch.object(module, 'time', qinggong.time))

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, id_format='base64')

    def score(self, item):
        # hexm/common/misc.py:2787. No strengthening, refine, gem or
        # character XIUWEI term enters this particular comparison label.
        template = self.tw.get('equips', item['No'])
        values = item.get('BASE_ATTR', {})
        total = sum(values[row['prop_name_en']] * row.get('prop_cal_param', 0)
                    for row in self.tw.rows['attr_name_consts'].values()
                    if values.get(row.get('prop_name_en'), -1) > 0)
        return math.ceil(.1 * total * template.get('force', 1))

    async def test_two_players_compare_actual_equipped_weapons(self):
        players = []
        for index, no in enumerate((101101, 101401)):
            row = self.tw.get('equips', no)
            self.assertEqual(row['subtype'], 1)
            peer, role = await self.new_peer(index, school=row['school_require'])
            keys = []
            await self.edit(role, lambda state: keys.extend(equipment.grant(state, self.tw, no)
                                                            for _ in range(2)))
            key = keys[0]
            self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', key, back='rpc_stuff_operation_back'),
                             [3, 0, {}])
            players.append((peer, key))
        for (viewer, _), (owner, key) in (players, players[::-1]):
            pid = owner.raw.entity.id
            panel = (await self.lookup(viewer, pid))[pid.decode()]
            self.assertNotIn(equipment.WORN, panel)
            shown = await self.lookup(viewer, pid, gear=True)
            self.assertEqual(set(shown), {key})
            item = owner.props[equipment.WORN][key]
            self.assertEqual(shown[key]['BASE_ATTR'], item['BASE_ATTR'])
            self.assertGreater(self.score(item), 0)
            self.assertEqual(self.score(shown[key]), self.score(item))
            self.assertFalse({'BASE_ATTR_RATE', 'REBUILD_BASE_ATTR', 'refine_info_cand',
                              'refine_info_new', 'index', 'bind'} & shown[key].keys())

    async def test_harbor_18_casts_39_coalesced_poses(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        skill = self.tw.get('skill', '420_1')
        count = 0
        for line, serial, start, yaw, horizontal, poses, frames in DASHES:
            with self.subTest(line=line):
                self.ms += int(1000 * skill['cd'])
                when = self.ms
                async with self.role.lock:
                    target = inst.flow._station(self.world, inst, serial)
                    # The second boss moves. P8137 and P8292–8908 infer two
                    # distinct centres from yaw and range. No live AI runs
                    # under this test clock. Other targets use table spawns.
                    if line >= 8137:
                        x, z = (155.9162, 405.0987) if line == 8137 else (156.1783, 404.5817)
                        target.body.position = (x, target.body.position[1], z)
                    await self.world.transform_locked(self.role, start, yaw, source='integration')
                    await self.world.flush_owner(self.role)
                await self.pose(start, yaw)
                await self.cast(self.peer, self.role, skill['id'], target.entity.wire_id)
                await self.keyword_call(self.peer, 'combat_skill_start_cd', skill_id=[skill['id']])
                for dt, pos in poses:
                    self.ms = when + dt
                    await self.pose(pos, yaw)
                x, y, z = self.role.actor.body.position
                for dt, dy in frames:
                    self.ms = when + dt
                    end = x + math.sin(yaw)*horizontal, y + dy, z + math.cos(yaw)*horizontal
                    if line in (3952, 4781, 5450):
                        self.assertLess(math.dist(target.body.position[::2], end[::2]), .0001)
                    await self.pose(end, yaw)
                    self.assertLess(math.dist(self.role.actor.body.position, end), .001)
                    count += 1
                await self.peer.call('rpc_combat_skill_end', [skill['id'], 0, self.role.combat.last_tid + 1])
                await self.barrier()
        self.assertEqual(count, 39)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_all_schools_three_paid_stages_and_drop_combo(self):
        self.clock()
        self.gameplay_time()
        for index, school in enumerate(self.tw.rows['jump_resume']):
            with self.subTest(school=school):
                if school in self.tw.rows['second_school_base_config']:
                    peer, role = await self.new_peer(index, level=89, school=1)
                    await self.edit(role, lambda state: p9_guanshan.switch_school(
                        state, self.tw, school, time.time()))
                else:
                    peer, role = await self.new_peer(index, level=89, school=school)
                self.peer, self.role = peer, role
                await self.pause_ticks(role)
                body = role.actor.body
                x, y, z = home = body.position
                self.ms += 1000
                await self.pose(home)
                for stage in range(1, 4):
                    code = qinggong.FAST | qinggong.JUMP | qinggong.START | stage
                    await peer.call('rpc_jump_state_change', code, list(home), y)
                    if stage == 1:
                        await peer.call('jump_change_land_state', 0)
                    self.ms += 300
                    y += .5
                    await self.pose((x, y, z))
                    self.assertEqual(role.air.jump_state, code)
                    self.assertAlmostEqual(role.actor.body.position[1], y, places=4)
                await peer.call('rpc_jump_state_change', 0, list(home), y)
                await self.barrier()
                drop = self.tw.get('jump_cost', f'{school}_drop_1')
                await self.cast(peer, role, drop['id'])
                self.ms += 100
                await self.pose(home)
                self.assertAlmostEqual(role.actor.body.position[1], home[1], places=4)
                await self.cast(peer, role, drop['combo'])
                await peer.call('jump_change_land_state', 1)
                self.ms += 50
                await self.pose(home)
                self.assertFalse(role.air.active)
                self.assertIsNone(role.travel.landing)
        self.assertEqual(self.server.counters['rejected_moves'], 0)

    async def test_checked_landing_report_is_consumed_once_and_teleport_cannot_rearm_it(self):
        self.peer, self.role = await self.new_peer(0, level=89, school=4)
        await self.arrive(self.peer, self.role, 17)
        await self.pause_ticks(self.role)
        self.clock()
        self.enterContext(patch.object(p10_scene_fall, 'time', SimpleNamespace(
            time=time.time, monotonic=self.now)))
        start = (129.36644, 40.123657, 101.323235)
        peak = (129.192047, 47.153713, 95.686142)
        floor = (129.043106, 33.930832, 85.363365)
        await self.move_to(self.role, start)
        # Q360–388, same plateau and contact ordering as Engine E1.
        await self.pose(start)
        await self.peer.call('rpc_jump_state_change', 401, list(floor), start[1])
        await self.peer.call('jump_change_land_state', 0)
        for i in range(1, 3):
            self.ms = i * 240
            await self.pose(tuple(a + (b-a)*i/2 for a, b in zip(start, peak)))
        await self.peer.call('rpc_jump_state_change', 1169, list(floor), peak[1])
        for i in range(1, 5):
            self.ms = 540 + i * 240
            await self.pose(tuple(a + (b-a)*i/4 for a, b in zip(peak, floor)))
        await self.peer.call('rpc_jump_state_change', 2177, list(floor), floor[1])
        self.ms += 50
        await self.pose(floor)
        self.assertFalse(self.role.air.active)
        self.assertIsNotNone(self.role.travel.landing)
        height = int(peak[1] - floor[1])
        self.assertEqual(int(self.role.travel.landing.height), height)
        await self.peer.call('jump_change_land_state', 1)
        await self.barrier()
        self.assertFalse(self.role.air.active)
        self.assertIsNotNone(self.role.travel.landing)

        async def report():
            event, = await self.rpc(self.peer, 'fall_report_distance', height, False, back='fall_do_event')
            return event['errcode']

        self.assertEqual(await report(), p10_scene_fall.OK)
        self.assertEqual(await report(), p10_scene_fall.INVALID)
        await self.move_to(self.role, peak)
        await self.pose(peak)
        await self.move_to(self.role, floor)
        await self.pose(floor)
        self.assertEqual(await report(), p10_scene_fall.INVALID)

    async def test_navigation_stop_without_interior_sample_does_not_land_or_damage(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        point = inst.flow.navipoints[50]
        start, end = point['position'], point['qinggong_coordinate']
        await self.move_to(self.role, start)
        await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        await self.barrier()
        await self.peer.wait_for(lambda: self.role.travel.local_moving)
        self.ms += 2000
        await self.keyword_call(self.peer, 'stop_local_move', pos=list(end), b=True)
        await self.barrier()
        self.assertFalse(self.role.travel.local_moving)
        self.assertEqual(self.role.actor.body.position, start)
        self.assertIsNone(self.role.travel.landing)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
