"""Local TW 63.1.1.79 RPC checks on a disposable server. server-only draft."""
import time

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b2_xingdang_jail as jail, p8_mentor as mentor
from hjyy.storage import guild
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.unit import test_p10b_dungeons_129 as raid


class Safety(Loopback):
    async def test_refusals_reach_clients_without_charging_party_or_solo_guild(self):
        rescue = self.tw.get('jieyu_data', 1)
        size = self.tw.get('scene_info', rescue['scene'])['team_min_num']
        leader = await raid.RaidSockets.group(self, size, 5)
        captive, prisoner = await self.new_peer(size, level=129)
        target = prisoner.session.entity.wire_id
        jail_cfg = self.tw.get('jail_data', 1)
        await self.edit(prisoner, lambda d: jail._sentence(
            d, int(time.time()), jail_cfg['time'] * 60, jail_cfg['non_rescue_time'][1] * 60))
        await self.acknowledge_transfer([captive], [prisoner])
        self.assertEqual(prisoner.actor.body.spaceno, jail_cfg['scene'])
        scene = 2044
        fee = self.tw.get('guild_fuben_data', scene)['open_fee']
        gid = await self.found_guild(self.players[:1], funds=fee)
        amount = self.tw.get('assassination_pvp', 1)['least_award']
        for role in self.players:
            await self.edit(role, lambda d: d['base'].update(gold=rescue['real_money'], silver=amount))
        order = dict(task_lv=20, target_id=target, award=amount)
        for _ in range(2):
            pub, = await self.rpc(leader, 'assassination_publish_task', order,
                                  back='assassination_do_event')
            self.assertEqual(pub, dict(event=5, errcode=3, data={}))
            res, = await self.rpc(leader, 'jieyu_start_jieyu', target, back='rpc_jieyu_event')
            self.assertEqual((res['event'], res['errcode']), (2, 116743))
            self.assertGreater(res['data']['left_time'], 0)
            code, method, info = await self.rpc(leader, 'rpc_guild_open_fuben', scene,
                                                back='rpc_guild_open_fuben_back')
            self.assertEqual((code, method, info['__para__']),
                             (10408, b'rpc_guild_open_fuben_back', {'fuben_no': scene}))
        await self.restart()
        for i in range(size):
            _, role = await self.resume(i)
            state = self.snapshot(role)
            self.assertEqual((state['base']['gold'], state['base']['silver']),
                             (rescue['real_money'], amount))
            self.assertFalse(state['assassination'].get('published'))
            self.assertFalse(state['jieyu']['in_jieyu'])
        self.assertEqual((await self.server.db.chat(guild.assets, gid))[0], fee)

    async def test_both_clients_see_the_same_acceptance_and_removal_after_restart(self):
        basic = self.tw.get('mentor_basic', 1)
        teacher, master = await self.new_peer(0, level=basic['master_level'])
        pupil, student = await self.new_peer(1, level=basic['apprentice_level_floor'])
        m, s = master.session.entity.wire_id, student.session.entity.wire_id
        back = 'mentor_do_event'
        coop.IDX_MAP[calculate_rpc_index(back)] = back

        async def relation(peer, command):
            data, = await peer.wait_rpc(back, lambda args: args[0]['event'] == mentor.E_MODIFY_RELATION_NOTIFY)
            self.assertEqual(data['errcode'], 0)
            self.assertEqual((data['data']['relation_cmd'], data['data']['master_id'],
                              data['data']['student_id']), (command, m, s))

        await pupil.call('student_apply_master', m, '')
        await teacher.wait_rpc(back, lambda args: args[0]['event'] == mentor.E_APPLY_MASTER_NOTIFY)
        await teacher.call('master_tackle_application', s, True)
        for peer in (teacher, pupil):
            await relation(peer, mentor.ADD_RELATION_CMD)
        await self.restart()
        teacher, master = await self.resume(0)
        pupil, student = await self.resume(1)
        self.assertEqual(self.snapshot(master)['mentor']['my_students'], {s: 0})
        self.assertEqual(self.snapshot(student)['mentor']['my_master'], m)
        await teacher.call('mentor_request_delete_relation', s, False)
        await pupil.wait_rpc(back, lambda args: args[0]['event'] == mentor.E_DELETE_RELATION_REQUEST)
        await pupil.call('mentor_confirm_delete_relation_request', m)
        for peer in (teacher, pupil):
            await relation(peer, mentor.DELETE_RELATION_CMD)
        await self.restart()
        _, master = await self.resume(0)
        _, student = await self.resume(1)
        self.assertEqual(self.snapshot(master)['mentor']['my_students'], {})
        self.assertEqual(self.snapshot(student)['mentor']['my_master'], b'')
