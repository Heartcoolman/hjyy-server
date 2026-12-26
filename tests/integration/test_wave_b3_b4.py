"""TW 63.1.1.79, server-only draft. Disposable SQLite and real loopback peers."""
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.protocol.rpc_router import resolve
from hjyy.services import item_routing
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import INDEX


# face_util:292–356. The first head and hair entries for male body type 1.
FACE = b'\xff\x02' + b'\x00'.join([b'', b'', b'1', b'1', b'1', b'0', b'\x01' * 3])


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
        face = dict(face_info=FACE, face_info_version=2, face=1, hair=1)
        nick = '望江月'
        async with self.client() as raw:
            await raw.login(self.config.users[0])
            await raw.call('insert_chat_face_info', {}, nick)
            self.assertEqual(await raw._receive_rpc('insert_chat_face_info_back', 2), [0, nick.encode()])
            await raw.call(calculate_rpc_index('account_reset_face_info'), face)
            await raw.call('get_chat_face_info')
            self.assertEqual(await raw._receive_rpc('get_chat_face_info_back', 1), [face])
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

    async def test_npc_token_collections_and_level_reward_are_durable(self):
        peer, role = await self.new_peer(0)
        token = self.tw.get('npc_token', 15)
        npc, costs = token['belong_to'], token['unlock_stuff']
        await self.supply(role, *costs)
        result, = await self.rpc(peer, 'rpc_unlock_npc_token', token['id'], back='npc_token_do_event')
        self.assertEqual((result['event'], result['errcode']), (1, 0))
        self.assertEqual(self.item_count(role, costs[0][0]), 0)
        result, = await self.rpc(peer, 'rpc_unlock_npc_token', token['id'], back='npc_token_do_event')
        self.assertNotEqual(result['errcode'], 0)
        result, = await self.rpc(peer, 'qingyi_level_up', npc, back='rpc_qingyi_back')
        self.assertEqual(result['errcode'], 0)
        self.assertEqual(self.item_count(role, 3140506), 1)
        await self.restart()
        peer, role = await self.resume(0)
        for kind, number in [('chat', 1), ('expression', 2)]:
            result, = await self.rpc(peer, 'npc_collections_find', str(npc), [kind],
                                     back='rpc_npc_collect_do_event')
            self.assertEqual(result['npc_no'], npc)
            self.assertIn(number, result['data'][kind])
        self.assertEqual(self.item_count(role, 3140506), 1)

    async def test_adventure_vote_requires_a_server_round_and_two_members(self):
        (lead, leader, _), [(peer, partner)] = await self.make_team(0, (1,))
        method, back = 'adventure_team_vote_choice', 'adventure_do_event'
        self.watch(back)
        trigger = self.tw.get('adventure', 377)['enter_trap_news_no']
        xyz = next(row['position'] for row in self.tw.rows['spaces.s5.trap'].values()
                   if row.get('news_no') == trigger)
        await self.arrive(peer, partner, 5, xyz)
        self.assertFalse(peer.has_rpc(back, lambda args: args[0]['event'] == 5))
        # Fix only the 30% roll. Both landings are confirmed over TCP.
        with patch('hjyy.services.p9_jianghu_adventure.SystemRandom') as draw:
            draw.return_value.random.return_value = 0.
            await self.arrive(lead, leader, 5, xyz)
            await lead.wait_for(lambda: lead.has_rpc(back, lambda args: args[0]['event'] == 5))
        for client in (lead, peer):
            await client.wait_rpc(back, lambda args: args[0]['event'] == 5)
        await lead.call(method, 377, 1)
        await peer.wait_rpc(back, lambda args: args[0]['event'] == 6)
        self.assertFalse(peer.has_rpc(back, lambda args: args[0]['event'] == 7))
        await peer.call(method, 377, 1)
        for client in (lead, peer):
            result, = await client.wait_rpc(back, lambda args: args[0]['event'] == 7)
            self.assertEqual(result['errcode'], 1)

    async def test_renwuzhi_rename_duplicate_rollback_and_restart(self):
        peer, role = await self.new_peer(0)
        other, rival = await self.new_peer(1)
        await peer.call('rpc_renwuzhi_card_interact_operation', {'type': 2})
        await peer.wait_for(lambda: self.snapshot(role)['b3_collect_look'].get(
            'interactions', {}).get(2) == 1)
        card = self.tw.get('nickname_change_config', 1)['card_id']
        await self.supply(role, (card, 1))
        await self.supply(rival, (card, 1))
        method = 'base_change_nickname'
        name = '白鹭归'
        for client, candidate, success in [
            (peer, self.tw.get('name_block', 1)['name'], False),
            (peer, name, True), (other, name, False)
        ]:
            result, = await self.rpc(client, method, candidate, back=method + '_back')
            self.assertEqual(result['errcode'] == 0, success, result)
        self.assertEqual(self.item_count(role, card), 0)
        self.assertEqual(self.item_count(rival, card), 1)
        self.assertNotEqual(self.base(rival)['nickname'], name)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(role.session.char.nickname, name)
        self.assertEqual(self.snapshot(role)['b3_collect_look']['interactions'][2], 1)
        _, rival = await self.resume(1)
        self.assertEqual(self.item_count(rival, card), 1)

    async def test_makeup_sharing_hair_color_and_upgraded_style_after_restart(self):
        peer, role = await self.new_peer(0)
        observer, _ = await self.new_peer(1)
        upgrade = self.tw.get('cloth_upgrade', 830)

        def setup(state):
            equip = state['equip_views']
            equip['has_views'].update({1550: -1, upgrade['id']: -1})
            equip['dress_views'][1550] = dict(index=self.tw.get('equip_views', 1550)['view_type'])
            state['base']['diamond'] = 50

        await self.edit(role, setup)
        await self.supply(role, (397818, 10), *upgrade['props'][0])
        await peer.call('rpc_view_level_up', upgrade['id'])
        await peer.call('rpc_hair_dyeing_unlock', 1550, 1, False)
        await peer.call('rpc_hair_dyeing_use', 1550, 1)
        await observer.wait_for(lambda: observer.nearby.get(role.actor.guid, {}).get(
            'equip_views', {}).get('1550', {}).get('hair_cur_plan') == 1)
        self.assertEqual(self.item_count(role, 397818), 0)
        face = FACE
        back = 'rpc_makeup_event_back'
        await self.rpc(peer, 'rpc_makeup_buy_plan', 1, back=back)
        self.assertEqual(self.base(role)['diamond'], 0)
        await self.rpc(peer, 'rpc_makeup_save_face_info', dict(face_info_version=2, face_info=face), 1,
                       back=back)
        self.assertEqual(self.base(role)['face_info'], face)
        public = observer.nearby[role.actor.guid]
        self.assertNotIn('face_info', public['base'])
        self.assertNotIn('hair_dyeing', public['equip_views'])
        ok, code, _ = await self.rpc(peer, 'face_info_share', face, back='face_info_share_back')
        self.assertTrue(ok)
        await self.restart()
        peer, role = await self.resume(0)
        data, = await self.rpc(peer, 'face_info_fetch_data', code, '', back='face_info_fetch_data_back')
        self.assertEqual(data['No_1'], face)
        self.assertEqual(self.base(role)['face_info'], face)
        self.assertEqual(peer.props['appearance']['expand_plan'], 1)
        saved = self.snapshot(role)['equip_views']
        self.assertEqual(saved['hair_dyeing'][1550]['used_dyeing_plan'], 1)
        self.assertIn(upgrade['cloth_id'][0], saved['has_views'])

    async def test_mount_dance_visible_and_horse_training_charged_once(self):
        from hjyy.services.task_items import item_entries
        peer, role = await self.new_peer(0)
        observer, _ = await self.new_peer(1)
        ride = self.tw.get('ride_data', 83)
        await self.edit(role, lambda data: data['mounts_data']['has_mounts'].update({83: -1}))
        await peer.call('rpc_dress_mount_by_No', 83, ride['riding_type'][0])
        result, = await self.rpc(peer, 'rpc_mount_start_dancing', 83, b'', back='equips_do_event')
        self.assertEqual(result['event'], 24)
        await observer.wait_for(lambda: 83 in observer.nearby.get(role.actor.guid, {}).get(
            'mounts_data', {}).get('action_states', {}))
        result, = await self.rpc(peer, 'rpc_mount_end_dancing', 83, back='equips_do_event')
        self.assertEqual(result['event'], 25)
        await self.supply(role, (355001, 1), (301200, 1))
        key = next(k for k, v in item_entries(self.snapshot(role)['normal_stuffs_data'])
                   if v['No'] == 355001)
        train = 'tame_horse_tame'
        back = 'rpc_tame_horse_tame_back'
        self.assertEqual(await self.rpc(peer, train, key, back=back), [0, key.encode()])
        self.assertNotEqual((await self.rpc(peer, train, key, back=back))[0], 0)
        self.assertEqual(self.item_count(role, 301200), 0)
        self.assertNotIn('tame_horse', observer.nearby[role.actor.guid])
        await self.restart()
        peer, role = await self.resume(0)
        await peer.wait_for(lambda: self.item_count(role, 206001) == 1, timeout=10)
        self.assertEqual(self.item_count(role, 355001), 0)
        self.assertNotIn(key, self.snapshot(role)['tame_horse'])

    async def test_same_scene_anchor_rejects_cross_map_shortcut(self):
        peer, role = await self.new_peer(0)
        anchor = self.tw.get('teleport_info', 4)
        first = role.actor.pose
        await peer.call('teleport_in_same_space', anchor['teleport_no'])
        await peer.call('time_sync', 0)
        await peer.wait_rpc('client_sync', lambda args: args[0] == 900001)
        self.assertEqual(role.actor.pose, first)
        point = anchor['teleport_position']
        start = (point[0] + anchor['teleport_radius'] / 2, *point[1:])
        await self.arrive(peer, role, anchor['space_no'], start)
        await peer.call('teleport_in_same_space', anchor['teleport_no'])
        await peer.wait_for(lambda: role.actor.body.position == point)
        self.assertEqual(role.actor.body.spaceno, anchor['space_no'])

    async def test_swimming_and_assist_setting_keep_private_fields_private(self):
        peer, role = await self.new_peer(0)
        observer, _ = await self.new_peer(1)
        await observer.wait_for(lambda: role.actor.guid in observer.nearby)
        method = 'rpc_set_space_data_zhuli_transport_switch'
        self.assertEqual(await self.rpc(peer, method, False, back=method + '_back'), [0, False])
        await peer.call('rpc_jump_chg_water', 2, role.actor.body.spaceno)
        await peer.raw.send(peer.raw.movement(*role.actor.body.position,
                                              speed=self.tw.get('move_speed', 1)['swim']))
        cost = self.tw.get('swim_config', 1)['swim_cost']
        await peer.wait_for(lambda: peer.props['jump']['JP_resume_speed'] == -cost)
        await observer.wait_for(lambda: observer.nearby[role.actor.guid]['jump'].get('InDeepWater'))
        public = observer.nearby[role.actor.guid]
        self.assertNotIn('JP_resume_speed', public['jump'])
        self.assertNotIn('instance_data', public)
        await peer.call('rpc_jump_chg_water', 1, role.actor.body.spaceno)
        await peer.wait_for(lambda: not peer.props['jump']['InDeepWater'])
        self.assertFalse(self.snapshot(role)['instance_data']['zhuli_transport_switch'])
