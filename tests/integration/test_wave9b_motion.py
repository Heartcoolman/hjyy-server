"""TW 63.1.1.79 server-only draft. Reproduce the logged sequences over loopback."""
from dataclasses import replace
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.gateway import session as gateway_session
from hjyy.services import actions, battle_range, chapter, qinggong, story_navigation
from tests.integration import test_dungeon_coop as coop, test_wave1c_story as story
from tests.integration.lv129_support import Loopback


class Motion(Loopback):
    _stop_dungeon_loop = coop.DungeonCoop._stop_dungeon_loop
    _flow_step = coop.DungeonCoop._flow_step
    _flow_trap = coop.DungeonCoop._flow_trap
    _flow_kill_wait = coop.DungeonCoop._flow_kill_wait
    _reach_first_xianyu_wave = coop.DungeonCoop._reach_first_xianyu_wave

    async def harbor(self):
        peer, role = await self.new_peer(0, level=69, school=3)
        await peer.call('team_create', 5)
        await peer.call('apply_enter_space', 2040, b'', {'call_from_client': True})
        await peer.wait_for(lambda: peer.teleports, desc='enter harbor')
        await peer.confirm_arrival()
        return peer, role, self.mgr.instance_for_player(role)

    def start_clock(self):
        self.tick = 0
        start = time.monotonic() + 1
        clock = SimpleNamespace(monotonic=lambda: start + self.tick / 1000, time=time.time)
        for module in (gateway_session, actions, player_avatar, qinggong, story_navigation):
            self.enterContext(patch.object(module, 'time', clock))

    async def barrier(self, peer):
        await peer.call('time_sync', self.tick)
        await peer.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == self.tick)

    async def pose(self, peer, tick, xyz):
        self.tick = tick
        await peer.raw.send(peer.raw.movement(*xyz, yaw=0., speed=0))
        await self.barrier(peer)

    async def test_roof_run_can_cross_two_eaves_without_a_rollback(self):
        peer, role, inst = await self.harbor()
        await self.stop_loop()
        # 2040 P3997–4096. Only positions recorded by the original Android
        # logger are used. Omit a spuriously corrected excursion at P4047.
        start = (315.69061, -200.44342, 568.80682)
        await self.move_to(role, start)
        self.start_clock()
        rows = [
            (0, 4352), (50, (315.18, -200.31, 568.99)), (70, False),
            (108, (314.35, -201.12, 569.50)), (148, True), (148, 5120),
            (230, (313.31, -201.82, 570.19)), (270, 6144), (347, False),
            (348, (312.19, -203.04, 570.99)), (468, (311.42, -204.24, 571.56)),
            (509, 0), (669, (311.05, -204.73, 571.85)), (870, (310.28, -205.62, 572.49)),
            (912, 4352), (989, (309.75, -206.61, 572.95)), (1068, 5120),
            (1108, (308.81, -209.80, 573.78)), (1148, True), (1189, False),
            (1228, 6144), (1468, 0), (1628, False), (1669, 4352),
            (1707, (308.43, -209.96, 574.10)), (1829, 5120),
            (1830, (307.56, -211.98, 574.87)), (1948, (306.72, -214.37, 575.61)),
            (2030, True), (2071, 6144), (2072, (305.79, -215.70, 576.45)),
            (2193, (304.85, -216.00, 577.31)), (2314, 0), (2394, (304.69, -216.00, 577.45)),
        ]
        for tick, op in rows:
            self.tick = tick
            if type(op) is tuple:
                await self.pose(peer, tick, op)
                if tick == 1108:
                    # Try to spend the later P4088 horizontal step at the
                    # same instant. A fall must not accelerate the player.
                    accepted = role.actor.body.position
                    await self.pose(peer, tick, (305.79, -215.70, 576.45))
                    self.assertEqual(role.actor.body.position, accepted)
                    self.assertEqual(self.server.counters['rejected_moves'], 1)
                continue
            if type(op) is bool:
                await peer.call('jump_change_land_state', int(op))
            else:
                xyz = role.actor.body.position
                await peer.call('rpc_jump_state_change', op, list(xyz), xyz[1])
            await self.barrier(peer)
        self.assertFalse(role.air.active)
        self.assertLess(math.dist(role.actor.body.position, rows[-1][1]), .001)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertNotIn('action_rejected', (self.root / 'logs/protocol.jsonl').read_text())
        await self.restart()
        peer, role = await self.resume(0)
        self.assertFalse(role.air.active)
        self.assertNotEqual(role.actor.body.spaceno, inst.spaceno)

    async def test_wait_kill_11_chases_but_never_grants_a_remote_strike(self):
        peer, role, inst = await self.harbor()
        await self._reach_first_xianyu_wave(inst)
        await self._flow_kill_wait(inst, 4)
        flow = inst.flow
        guard = inst.by_serial[30]
        await self.approach(peer, role, guard)
        await peer.wait_for(lambda: role.actor.guid in guard.body.hate)
        await self._flow_step(inst)
        self.assertIn(11, flow.armed)
        # Recreate W2521–2529 (guards reset) and P6442 (nine deaths).
        # No target is moved or damaged by the skill before a legal hit.
        stop = (181.7841034, -221.779114, 557.031738)
        await self.move_to(role, inst.entrance)
        await peer.wait_for(lambda: not any(m.body.hate or m.body.returning
                                            for m in inst.by_serial.values()), timeout=6)
        async with role.lock:
            for i in flow.armed[11]['monsters_id_detected']:
                if i not in (30, 31, 38):
                    inst.by_serial[i].body.died = time.time()
            flow.sweep_kills(self.world, inst)
        await self._flow_step(inst)
        self.assertEqual(flow.quest, 4)
        await self.move_to(role, stop)
        mob = inst.by_serial[31]
        skill = self.tw.get('skill', '301_1')
        eid = mob.entity.wire_id
        self.assertFalse(battle_range.in_reach(self.tw, role.actor, mob, skill))
        pose = [0., list(stop), b'', 0, eid, b'', 0, 1, 301, 1, [], b'', []]
        self.assertEqual(await self.rpc(peer, 'combat_skill_begin', pose,
                                        back='rpc_combat_skill_begin_error'), [{}])
        await peer.wait_for(lambda: battle_range.in_reach(self.tw, role.actor, mob, skill),
                            desc='linked guard enters attack range')
        self.assertLess(math.dist(stop, mob.body.position), 11)
        self.assertEqual(role.actor.body.position, stop)
        # Use the same last-hit fixture as lv129_raids.swing, only after
        # each real cast succeeds. The player stays at the recorded stop.
        for tid, serial in enumerate((31, 38), 2):
            target = inst.by_serial[serial]
            await peer.wait_for(lambda: battle_range.in_reach(self.tw, role.actor, target, skill)
                                and not target.body.resolving
                                and time.time() >= role.combat.deadlines.get(301, 0))
            eid = target.entity.wire_id
            pose[4], pose[9] = eid, tid
            self.assertEqual(await self.rpc(peer, 'combat_skill_begin', pose,
                                            back='rpc_combat_skill_begin_succ'), [{'skill_tid': tid}])
            target.body.attrs['HP'] = 1
            with patch('hjyy.services.formula.random.random', return_value=.5):
                await peer.call('combat_hit', tid + 1, [301, 30101, list(stop), 0., [[eid]], eid],
                                dict(client_hit_ts=0, discard_entities_data=[]))
                await peer.wait_for(lambda: target.body.died is not None)
            await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[301])
            await peer.call('rpc_combat_skill_end', [301, 0, tid + 1])
            await peer.wait_for(lambda: role.combat.cast is None)
            await self._flow_step(inst)
        self.assertIn(11, flow.fired)
        self.assertEqual(flow.quest, 5)
        self.assertEqual(role.actor.body.position, stop)
        self.assertEqual(self.server.gaps.counts['combat', 'combat_skill_begin', 'cast_out_of_reach'], 1)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertIsNone(role.combat.cast)
        self.assertIsNone(self.mgr.instance_for_player(role))


class Ship(Loopback):
    checkpoint = story.Story.checkpoint
    start_clock = Motion.start_clock
    barrier = Motion.barrier
    pose = Motion.pose

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def test_first_50608_after_canghai_dash_arrives_once(self):
        peer, role = await self.checkpoint(6, 50608, 1)
        tid = self.active(role, 50608)
        # Pure P6238–6248, P6362–6399. Same heading and cast, then the
        # delayed tail after the cutscene. No server teleport to nav 31.
        origin = (37.3653259, -26.01698, 68.25589)
        await self.move_to(role, origin)
        self.start_clock()
        begin = [0., list(origin), b'', 0, b'', b'', 0, 1, 605, 1, [], b'', []]
        await self.rpc(peer, 'combat_skill_begin', begin, back='rpc_combat_skill_begin_succ')
        await self.pose(peer, 200, (37.3653259, -26.01705, 71.06372))
        await self.pose(peer, 405, (37.3653259, -26.05593, 73.86101))
        await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[605])
        await peer.call('rpc_combat_skill_end', [605, 0, 2])
        await self.barrier(peer)
        # The former task-specific residual is gone. Split the unobserved
        # 332 s gap into ordinary, speed-bounded steps along the logged chord.
        await self.pose(peer, 332195, (origin[0], -26.05593, (73.86101 + 79.032) / 2))
        for tick, xyz in [
                (332795, (37.3653, -26.2587, 79.032)), (333079, (38.4179, -26.3412, 78.4557)),
                (333481, (40.1721, -26.5364, 77.4951)), (333923, (42.1017, -26.6411, 76.4385)),
                (334328, (43.7817, -27.0568, 76.7491)), (334802, (45.7384, -27.1297, 78.1389)),
                (335206, (47.369, -27.136, 79.297))]:
            await self.pose(peer, tick, xyz)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        nav = self.tw.get('spaces.s74.navipoint', 31)
        end = nav['qinggong_coordinate']
        school = self.tw.get('school_show', 6)
        model = school['model_id_2'][school['bodytype'].index(role.actor.body.body_type)]
        info = dict(graph=self.tw.get('model', model)['navigation_fly_graph'],
                    flag=nav['qinggong_choice'], anim_name='qfly', dest=list(end))
        self.tick = 335406
        await self.keyword_call(peer, 'start_local_move', space_id=peer.raw.space_id)
        await self.keyword_call(peer, 'call_other_clients', rpc_name='client_sync',
                                args=[], kwargs=dict(event=20, data=[info]))
        await peer.call('jump_change_land_state', 0)
        await self.barrier(peer)
        self.assertTrue(role.roof.announced)
        # P6398 omitted XYZ. The accepted last ground is a lower bound on
        # progress. P6399, P6452, P6501 and the charted endpoint follow.
        await self.pose(peer, 335446, role.actor.body.position)
        await self.pose(peer, 335648, (48.9224, -23.3822, 80.6931))
        await self.pose(peer, 341538, (61.5869, -10.396, 96.0812))
        await self.pose(peer, 346001, end)
        self.assertTrue(role.roof.passed)
        self.tick = 347500
        await self.keyword_call(peer, 'stop_local_move', pos=end, b=True)
        await self.barrier(peer)
        self.assertEqual(role.actor.body.position, self.tw.get('tasks', 50608)['target_position'])
        # A late airborne Y is not a second takeoff from the checked floor.
        ground = role.actor.body.position
        await self.pose(peer, 347572, (77.93, -15.4837, 116.06))
        self.assertEqual(role.actor.body.position, ground)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        await self.pose(peer, 347692, ground)
        await self.objective(peer, tid, 'finish_task_position', chapter.rules.DESTINATION)
        await self.finish(peer, tid)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertTrue(self.snapshot(role)[chapter.FINISHED][50608])
        self.assertTrue(self.active(role, 15246))
