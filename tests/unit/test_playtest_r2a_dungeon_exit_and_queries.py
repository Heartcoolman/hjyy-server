"""Live playtest R2-A: team-dungeon exit deadlock, monster entrance report, live queries."""
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services.team_contract import Event
from tests.e2e.support import OfflineTest
from tests.integration import test_dungeon_coop as coop

REPLIES = {
    'rpc_instance_get_juejing_inst_no': ('rpc_instance_get_juejing_inst_no_back', [[2084]]),
    'rpc_instance_get_zongshi_inst_no': ('rpc_instance_get_zongshi_inst_no_back', [[2042, 2070, 2092, 2082]]),
    'rpc_get_all_shoutong_info': ('rpc_get_all_shoutong_info_back', [{}, 0]),
    'rpc_get_cs_team_task_info': ('rpc_get_cs_team_task_info_back', [{}, 0]),
    'rpc_team_add_is_team_has_add': ('rpc_team_add_is_team_has_add_back', [0, {}]),
    'mingjian_xunyou_get_vehicle_positions': ('rpc_mingjian_xunyou_do_event', [
        dict(event=b'e_mingjian_xunyou_get_vehicle_pos', e_c=0, data=[])]),
    'rpc_xy_parade_get_vehicle_positions': ('rpc_xy_parade_client', [
        b'xy_parade_get_vehicle_positions_back', dict(args=[[]], kwargs={})]),
}
MAP_BACK = 'rpc_interactcom_get_spaceid_pos_multi_back'
coop.IDX_MAP.update({calculate_rpc_index(name): name
                     for name in [MAP_BACK, *(reply for reply, _ in REPLIES.values())]})


class PlaytestR2A(OfflineTest):
    # Borrow the loopback helpers without inheriting (and rerunning) the coop tests.
    asyncSetUp = coop.DungeonCoop.asyncSetUp
    asyncTearDown = coop.DungeonCoop.asyncTearDown
    open_peers = coop.DungeonCoop.open_peers
    new_peer = coop.DungeonCoop.new_peer
    make_team = coop.DungeonCoop.make_team
    _stop_dungeon_loop = coop.DungeonCoop._stop_dungeon_loop
    _flow_step = coop.DungeonCoop._flow_step
    _flow_trap = coop.DungeonCoop._flow_trap

    async def enter_2040(self, leader, members=()):
        await leader.call('apply_enter_space', 2040, b'', {})
        if members:
            vid, = await leader.wait_rpc('rpc_start_fuben_vote')
            for peer, _ in members:
                await peer.wait_rpc('rpc_start_fuben_vote')
                await peer.call('rpc_fuben_vote_result', vid, 'a')
        for peer in (leader, *(peer for peer, _ in members)):
            await peer.wait_rpc('on_teleport_in')
            await peer.confirm_arrival()
            peer.inbox.clear()
            peer.teleports.clear()

    async def assert_ejected(self, peer, player, inst):
        await peer.wait_rpc('on_teleport_in')
        await peer.confirm_arrival()
        self.assertNotEqual(player.actor.body.spaceno, 2040)
        self.assertIsNone(self.mgr.instance_for_player(player))
        self.assertIn(player.session.entity.wire_id, inst.departed)
        self.assertNotIn(player.session.entity.wire_id, self.world.teams.by_member)

    async def test_member_and_leader_leaving_the_team_leave_the_dungeon(self):
        (leader, lp, _), members = await self.make_team(0, [1])
        (member, mp), = members
        await self.enter_2040(leader, members)
        inst = self.mgr.instance_for_player(mp)
        await member.call('team_leave')
        await self.assert_ejected(member, mp, inst)
        self.assertIs(self.mgr.instance_for_player(lp), inst)
        self.assertFalse(leader.teleports)
        await leader.call('team_leave')
        await self.assert_ejected(leader, lp, inst)

    async def test_kick_moves_only_the_kicked_member_out(self):
        (leader, lp, _), members = await self.make_team(0, [1])
        (member, mp), = members
        await self.enter_2040(leader, members)
        inst = self.mgr.instance_for_player(mp)
        # A rejected kick removes nobody.
        await member.call('team_kick', lp.session.entity.wire_id)
        await member.drain()
        self.assertFalse(leader.teleports or member.teleports)
        await leader.call('team_kick', mp.session.entity.wire_id)
        await self.assert_ejected(member, mp, inst)
        self.assertIs(self.mgr.instance_for_player(lp), inst)
        self.assertFalse(leader.teleports)

    async def test_leaving_a_team_outside_a_dungeon_does_not_teleport(self):
        (leader, _, _), [(member, mp)] = await self.make_team(0, [1])
        await member.call('team_leave')
        await member.drain()
        self.assertNotIn(mp.session.entity.wire_id, self.world.teams.by_member)
        self.assertFalse(member.teleports or leader.teleports)

    async def test_apply_exit_space_leaves_a_team_dungeon_even_without_a_team(self):
        (leader, lp, _), _ = await self.make_team(0, [])
        await leader.call('apply_exit_space')
        await leader.drain()
        self.assertFalse(leader.teleports)
        await self.enter_2040(leader)
        inst = self.mgr.instance_for_player(lp)
        # The state the old team_leave left behind: inside, with no team.
        self.world.teams.leave(self.world.teams.by_member[lp.session.entity.wire_id],
                               lp.session.entity.wire_id, Event.LEAVE)
        await leader.call('apply_exit_space')
        await self.assert_ejected(leader, lp, inst)

    async def test_entrance_reports_complete_each_monster_once_and_keep_server_pose(self):
        (leader, lp, _), _ = await self.make_team(0, [])
        await self.enter_2040(leader)
        inst = self.mgr.instance_for_player(lp)
        await coop.DungeonCoop._reach_first_xianyu_wave(self, inst)
        entering = {serial: actor for serial, actor in inst.by_serial.items()
                    if actor.body.point.template.get('enter_action')}
        self.assertEqual(sorted(entering), list(range(3, 12)))
        first = entering[3]
        pose = first.body.position, first.body.yaw
        for bad in ((b'unknown', list(pose[0]), 0.0),
                    (first.entity.wire_id, [1.0, 2.0], 0.0),
                    (first.entity.wire_id, list(pose[0]), float('nan'))):
            await leader.call('report_enter_action_end', *bad)
        await leader.drain()
        self.assertFalse(inst.entered)
        for actor in entering.values():
            await leader.call('report_enter_action_end', actor.entity.wire_id,
                              [v + 1.0 for v in actor.body.position], 1.5)
        await leader.call('report_enter_action_end', first.entity.wire_id, [0.0, 0.0, 0.0], 0.0)
        await leader.wait_for(lambda: len(inst.entered) == 9, desc='nine entrance reports')
        await leader.drain()
        self.assertEqual(inst.entered, set(range(3, 12)))
        self.assertEqual((first.body.position, first.body.yaw), pose)
        session = lp.session
        self.assertIsNone(self.mgr.finish_enter_action(
            session, first.entity.wire_id, list(pose[0]), 0.0))
        # The actors without enter_action do not exist until RELEASE 5.
        await coop.DungeonCoop._flow_kill_wait(self, inst, 4)
        other = next(a for s, a in inst.by_serial.items() if s not in entering)
        self.assertFalse(other.body.point.template.get('enter_action'))
        await leader.call('report_enter_action_end', other.entity.wire_id, list(pose[0]), 0.0)
        await leader.call('rpc_team_add_is_team_has_add')
        await leader.wait_rpc('rpc_team_add_is_team_has_add_back')
        self.assertEqual(inst.entered, set(range(3, 12)))

    async def test_team_reports_share_one_marker_without_changing_combat(self):
        (leader, lp, _), members = await self.make_team(0, [1])
        await self.enter_2040(leader, members)
        member, mp = members[0]
        inst = self.mgr.instance_for_player(lp)
        await coop.DungeonCoop._reach_first_xianyu_wave(self, inst)
        actor = inst.by_serial[3]
        before = (inst.stage_index, inst.boss_in_combat, actor.body.attrs['HP'])
        for peer in (leader, member):
            await peer.call('report_enter_action_end', actor.entity.wire_id,
                            list(actor.body.position), actor.body.yaw)
            await peer.call('rpc_team_add_is_team_has_add')
            await peer.wait_rpc('rpc_team_add_is_team_has_add_back')
        self.assertEqual(inst.entered, {3})
        self.assertIs(self.mgr.instance_for_player(mp), inst)
        self.assertEqual((inst.stage_index, inst.boss_in_combat, actor.body.attrs['HP']), before)

    async def test_live_queries_answer_the_client_shapes(self):
        peer, _ = await self.new_peer(0)
        for name, (reply, expected) in REPLIES.items():
            with self.subTest(name=name):
                await peer.call(name)
                self.assertEqual(await peer.wait_rpc(reply), expected)
        await peer.call('rpc_interactcom_get_spaceid_pos_multi', 5, [11, 22])
        self.assertEqual(await peer.wait_rpc(MAP_BACK), [0, {'data': {11: {}, 22: {}}}])
        peer.inbox.clear()
        await peer.call('rpc_interactcom_get_spaceid_pos_multi', 5, ['11'])
        await peer.call('jieyuan_fake_decouple_get_team_info')
        await peer.call('rpc_bigjianghu_enter_range', peer.raw.entity.id, 10)
        await peer.call('report_enter_action_end', b'open-world', [0.0, 0.0, 0.0], 0.0)
        await peer.drain()
        self.assertFalse([name for name, _ in peer.inbox if name.startswith('rpc_')])
        # The connection is still served after the callback-free notices.
        await peer.call('rpc_team_add_is_team_has_add')
        await peer.wait_rpc('rpc_team_add_is_team_has_add_back')
