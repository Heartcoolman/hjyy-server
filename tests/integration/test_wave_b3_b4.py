"""TW 63.1.1.79, server-only draft. Disposable SQLite and real loopback peers."""
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.protocol.rpc_router import resolve
from hjyy.services import item_routing
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import INDEX


class WaveB3B4(Loopback):
    make_team = coop.DungeonCoop.make_team

    def watch(self, *names):
        coop.IDX_MAP.update({calculate_rpc_index(n): n for n in names})

    async def supply(self, role, *stacks):
        await self.edit(role, lambda state: item_routing.grant_stacks(state, self.tw, stacks, bind=1))

    async def test_offline_account_before_selection_survives_restart_and_is_private(self):
        self.open_peers.clear()
        self.assertEqual((self.config.host, self.config.port), ('127.0.0.1', 0))
        names = ('fetch_used_names', 'get_chat_nickname', 'get_chat_face_info', 'set_chat_nickname')
        self.enterContext(patch.dict(INDEX, {m: calculate_rpc_index(m) for n in names
                                              for m in (n, n + '_back')}))
        for n in names:
            for owner, state in [('Account', 'WAIT_LOGIN'), ('PlayerAvatar', 'IN_GAME')]:
                with self.assertRaises(ValueError):
                    resolve(owner, state, INDEX[n], members=self.routes)
        face = {'face_info': b''}
        nick = '望江月'
        async with self.client() as raw:
            await raw.login(self.config.users[0])
            await raw.call('insert_chat_face_info', face, nick)
            self.assertEqual(await raw._receive_rpc('insert_chat_face_info_back', 2), [0, nick.encode()])
            await raw.call('set_chat_nickname', self.tw.get('name_block', 1)['name'])
            self.assertNotEqual((await raw._receive_rpc('set_chat_nickname_back', 2))[0], 0)
            await raw.call('get_chat_nickname')
            self.assertEqual(await raw._receive_rpc('get_chat_nickname_back', 1), [nick.encode()])
            await raw.call('set_chat_nickname', '如烟')
            self.assertEqual(await raw._receive_rpc('set_chat_nickname_back', 2), [0, '如烟'.encode()])
            await raw.create(nick)
            await raw.call('fetch_used_names')
            self.assertEqual(await raw._receive_rpc('fetch_used_names_back', 2), [True, [nick.encode()]])
        await self.restart()
        for user in (0, 1):
            async with self.client() as raw:
                await raw.login(self.config.users[user])
                await raw.call('get_chat_face_info')
                self.assertEqual(await raw._receive_rpc('get_chat_face_info_back', 1), [face if not user else {}])
                await raw.call('get_chat_nickname')
                self.assertEqual(await raw._receive_rpc('get_chat_nickname_back', 1),
                                 ['如烟'.encode() if not user else b''])

    async def test_commands_team_only_clear_and_private_likes(self):
        (lead, leader, _), [(peer, member)] = await self.make_team(0, (1,))
        outside, _ = await self.new_peer(2)
        pid = member.session.entity.wire_id
        await lead.wait_for(lambda: member.actor.guid in lead.nearby)
        event = 'conduct_do_event'
        denied, = await self.rpc(peer, 'conduct_team', 'gather', back=event)
        self.assertEqual(denied['errcode'], 2)
        for method, args, action in [
            ('conduct_team', ('gather',), b'e_conduct_team'),
            ('conduct_target', ('follow', pid), b'e_conduct_target'),
            ('conduct_clean_target', (pid,), b'e_clean_target'),
            ('conduct_clean_all_targets', (), b'e_clean_all_targets'),
        ]:
            result, = await self.rpc(lead, method, *args, back=event)
            self.assertEqual((result['event'], result['errcode']), (action, 1))
            self.assertEqual(await self.read_event(peer, event), [result])
            if method == 'conduct_target':
                self.assertEqual(result['data']['target'], pid)
                self.assertEqual(leader.actor.properties.snapshot_root('conduct', View.OWNER)
                                 ['target_id'], {pid: 'follow'})
        back = 'rpc_check_cutscene_in_team_back'
        self.watch(back)
        await self.keyword_call(lead, 'rpc_check_cutscene_in_team', cutscene_no=15250)
        self.assertEqual(await self.read_event(lead, back), [False])
        task = next(iter(self.tw.rows['team_task']))
        await lead.call('rpc_add_team_like_tag', task)
        await lead.wait_for(lambda: lead.props['team_tag']['like_list'] == [task])
        self.assertFalse(outside.seen(event))
        for key in ('team_tag', 'conduct'):
            self.assertNotIn(key, peer.nearby[leader.actor.guid])
        await self.restart()
        lead, leader = await self.resume(0)
        self.assertEqual(lead.props['team_tag']['like_list'], [task])
        await lead.call('rpc_delete_team_like_tag', task)
        await lead.wait_for(lambda: not lead.props['team_tag']['like_list'])

    async def test_waiting_room_exit_and_scene_directory(self):
        peer, role = await self.new_peer(0)
        for scene in (10, 810):
            layer = 'interactPointStuff'
            rows = self.tw.rows[f'spaces.s{scene}.{layer}']
            self.assertEqual(self.world.scenes.layers(scene)[layer], len(rows))
            serial = next(k for k, row in rows.items() if row.get('is_loaded')
                          and row.get('No') and not row.get('no_need_create'))
            self.assertIn(serial, self.world.scenes.at_position(scene, layer, rows[serial]['position']))
        scene, rule = next(iter(self.tw.rows['waiting_match_param'].items()))
        await self.arrive(peer, role, scene)
        peer.take('on_teleport_in')
        key = next(k for k, row in self.tw.rows['match_param'].items()
                   if row.get('gameplay_id') == rule['gameplay_id'])
        await self.edit(role, lambda state: state['match'].update(
            match_waiting_scene={scene: rule['wait_match_state_id']}, match_dict={key: 1}))
        await peer.call('match_waiting_quit')
        await self.acknowledge_transfer([peer], [role])
        self.assertEqual(role.actor.body.spaceno, self.tw.get('scene_info', scene)['out_space_no'])
        match = role.actor.properties.snapshot_root('match', View.OWNER)
        self.assertFalse(match['match_waiting_scene'])
        self.assertNotIn(key, match['match_dict'])
