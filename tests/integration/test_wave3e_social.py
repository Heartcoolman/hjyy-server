"""TW 63.1.1.79, server-only draft. Local sockets and temporary characters."""
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import chat_contract
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class Social(Loopback):
    make_team = coop.DungeonCoop.make_team

    async def test_offline_leader_approves_visible_pending_application(self):
        lead, leader = await self.new_peer(0)
        guest, applicant = await self.new_peer(1)
        event = 'team_event'
        await self.rpc(lead, 'team_create', 5, back=event)
        tid = lead.props['team']['team_id']
        await lead.close()
        self.open_peers.remove(lead)
        await guest.wait_for(lambda: leader.session.char.id not in self.server.space.occupants)
        boards = await self.rpc(guest, 'team_find_teams', '0', back=event)
        self.assertIn(tid, [r['tid'] for r in boards[2]['team_list']])
        self.assertEqual((await self.rpc(guest, 'team_apply_teams', [tid], [], '0', back=event))[:2],
                         [7, 1])
        lead, _ = await self.resume(0)
        await lead.wait_rpc(event, lambda args: args[0] == 2007)
        pending = lead.props['team']['apply_data']
        self.assertEqual(pending['ids'], [applicant.session.entity.wire_id])
        await lead.call('team_deal_apply', pending['ids'][0], '0')
        await guest.wait_rpc(event, lambda args: args[0] == 9)
        self.assertEqual(guest.props['team']['team_id'], tid)
        await lead.wait_for(lambda: not lead.props['team']['apply_data']['ids'])

    async def test_team_school_and_sworn_chat_cannot_cross_rosters(self):
        (a, first, _), [(b, second)] = await self.make_team(0, (1,))
        c, third = await self.new_peer(2, school=1)
        receive = 'chat_rpc_receive_chat_message'
        coop.IDX_MAP[calculate_rpc_index(receive)] = receive

        async def send(channel, target, outsider):
            await a.call('chat_send_message', dict(c=channel, msg='江湖见', pid=third.session.entity.wire_id))
            for peer in (a, target):
                body, = await peer.wait_rpc(receive)
                self.assertEqual((body['c'], body['entity_id']), (channel.encode(), first.session.entity.wire_id))
            await outsider.drain(.06)
            self.assertFalse(outsider.seen(receive))

        await send('team', b, c)
        await send('school', c, b)
        event = 'rpc_jieyi_event'
        await self.rpc(a, 'jieyi_create_team', back=event)
        await a.call('jieyi_invite')
        invite, = await b.wait_rpc(event, lambda args: args[0]['event'] == 9)
        self.assertEqual(invite['data']['leader'], first.session.entity.wire_id)
        self.assertFalse(c.seen(event))
        await b.call('jieyi_vote_reply', 1)
        await b.wait_rpc(event, lambda args: args[0]['event'] == 2)
        await send('jieyi', b, c)
        seed = self.tw.get('jieyi_config', 1)['prop_id']
        for _ in range(2):
            await a.call('jieyi_get_seed')
            await a.wait_rpc(event, lambda args: args[0]['event'] == 3)
            self.assertEqual(self.item_count(first, seed), 1)
        await self.restart()
        a, first = await self.resume(0)
        b, second = await self.resume(1)
        c, third = await self.resume(2)
        await send('jieyi', b, c)
        self.assertEqual(self.item_count(first, seed), 1)

    async def test_client_rejection_codes_and_group_editor_refresh(self):
        a, first = await self.new_peer(0)
        b, second = await self.new_peer(1)
        first.session.is_simulator = False
        for channel, expected in (('team', 123025), ('zhaomu', 110400), ('battle_team', 126089),
                                  ('jieyi', 116928), ('guild', 116076), ('school_unknown', 110400)):
            body, = await self.rpc(a, 'chat_send_message', dict(c=channel, msg='寻人'), back='chat_do_event')
            self.assertEqual(body, dict(event=chat_contract.SEND_MESSAGE, errcode=expected, data={}))
        event = 'friend_do_event'
        aid, bid = a.raw.entity.id, b.raw.entity.id
        await self.rpc(a, 'friend_send_friend_request', bid, self.config.server_id, back=event)
        await b.wait_rpc(event, lambda args: args[0]['event'] == 28)
        await b.call('friend_add_friend', aid)
        await a.wait_rpc(event, lambda args: args[0]['event'] == 5)
        await self.rpc(a, 'friend_add_group', '同门', back=event)
        for remove, add, code in (([], [bid], 15), ([bid], [], 16)):
            result, = await self.rpc(a, 'friend_edit_group', remove, add, 0, back=event)
            self.assertEqual((result['event'], result['errcode']), (code, 1))
            self.assertEqual(a.props['friends']['groups'][0]['members'], add)

    async def test_linked_mentor_channels_and_faction_boundaries(self):
        teacher, master = await self.new_peer(0, level=62)
        pupil, student = await self.new_peer(1, level=50)
        outside, other = await self.new_peer(2, level=62)
        receive = 'chat_rpc_receive_chat_message'
        coop.IDX_MAP[calculate_rpc_index(receive)] = receive
        await self.rpc(teacher, 'master_recruit_student', pupil.raw.entity.id, '', back='mentor_do_event')
        await pupil.call('student_tackle_recruitment', teacher.raw.entity.id, True)
        await pupil.wait_for(lambda: pupil.props['mentor']['my_master'] == teacher.raw.entity.id)
        for author, channel in ((teacher, 'student'), (pupil, 'master')):
            await author.call('chat_send_message', dict(c=channel, msg='师门相见'))
            for peer, tag in ((teacher, b'student'), (pupil, b'master')):
                body, = await peer.wait_rpc(receive)
                self.assertEqual((body['c'], body['entity_id']), (tag, author.raw.entity.id))
        await self.found_guild([master], funds=0, seq=1, force=1)
        await self.found_guild([student], funds=0, seq=2, force=1)
        await self.found_guild([other], funds=0, seq=3, force=2)
        await teacher.call('chat_send_message', dict(c='force', msg='同一势力'))
        for peer in (teacher, pupil):
            body, = await peer.wait_rpc(receive)
            self.assertEqual(body['c'], b'force')
        await outside.drain(.06)
        self.assertFalse(outside.seen(receive))

    async def test_zongmen_requires_an_actual_sect(self):
        a, _ = await self.new_peer(0, level=80)
        b, _ = await self.new_peer(1, level=80)
        outsider, _ = await self.new_peer(2, level=80)
        create = 'rpc_zongmen_create_zongmen'
        for peer, name in ((a, '暮雨'), (b, '清风')):
            code, _, _ = await self.rpc(peer, create, name, back=create + '_back')
            self.assertEqual(code, 0)
        receive = 'chat_rpc_receive_chat_message'
        coop.IDX_MAP[calculate_rpc_index(receive)] = receive
        await a.call('chat_send_message', dict(c='zongmen', msg='宗师相见'))
        for peer in (a, b):
            msg, = await peer.wait_rpc(receive)
            self.assertEqual((msg['c'], msg['server_id']), (b'zongmen', self.config.server_id))
        await outsider.drain(.06)
        self.assertFalse(outsider.seen(receive))
