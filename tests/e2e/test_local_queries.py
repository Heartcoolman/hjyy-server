"""Jinling Android wire shapes. No claim of active auctions, seasons or feeds."""
from dataclasses import replace

from generated import common_pb2 as pb
from hjyy.services.tw_contracts import sync_event
from tests.simulator.protocol import frame
from . import test_wave_p4
from .world_case import WorldCase


class LocalQueries(WorldCase):
    share = False
    request = test_wave_p4.WaveP4.request

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def test_empty_local_and_external_feeds_no_rewards_or_payment(self):
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            revision = player.actor.properties.revision
            for name, args, reply, expected in (
                ('life_attr_fetch_attrs', (), 'life_attr_fetch_attrs_back',
                 [dict(temp_orig=0, temp_extra=0, temp_suffer=0, temp_is_lock=0,
                       hum_extra=0, hum_suffer=0, hum_is_lock=0)]),
                ('force_get_hof_data', (), 'rpc_force_get_hof_back', [{}]),
                ('rank_get_shilizhan_season_data', (), 'rank_rpc_get_shilizhan_season_data', [{}]),
                ('rpc_get_next_guild_competition_info', (b'',), 'rpc_get_next_guild_competition_info_back', [{}]),
                ('rpc_get_next_guild_battle2_competition_info', (), 'rpc_get_next_guild_battle2_competition_info_back', [{}]),
                ('rpc_request_airdrop_info', (), 'rpc_request_airdrop_info_back', [{}]),
                ('get_recommand_cc_hoster', (), 'rpc_get_recommand_cc_hoster_back', [[]]),
                ('get_recommand_luntan_red', (), 'rpc_get_recommand_luntan_red_back', [{}]),
                ('rpc_yigui_fetch_friend_event', (), 'rpc_yigui_fetch_friend_event_back', [0, []]),
                ('radio_attention_fetch_rooms', (), 'radio_attention_fetch_rooms_back', [0, []]),
                ('radio_get_room_info', (), 'radio_rpc_event', [110280, dict(event=20, data={})]),
                ('rpc_get_privateparam', (b'h42hmt.60yuanbao',), 'rpc_charge', [b'privateparam', 259180, {}]),
                ('rpc_get_privateparam', (b'',), 'rpc_charge', [b'privateparam', 259180, {}]),
                ('world_event_query_curr_stage_progress', (), 'rpc_world_event_query_curr_stage_progress', [0, {}]),
                ('big_home_get_lottery_status', (), 'home2022_do_event', [2038, 0, dict(estate_id=b'')]),
                ('rpc_formation_get_all_benefit_event', (0, 0), 'rpc_formation_operation_back',
                 [11, 0, dict(eid=0, benefit_events={})]),
            ):
                with self.subTest(method=name):
                    self.assertEqual((await self.request(c, name, *args))[reply], expected)
            sales = (await self.request(c, 'big_home_get_sale_info'))['home2022_do_event']
            self.assertEqual(sales[:2], [2031, 0])
            self.assertEqual(sales[2]['auction'], {})
            info = await self.request(c, 'rpc_guild_home_world_stop_offline_work')
            self.assertEqual(info['rpc_guild_home_world_stop_offline_work_back'][2], {})
            for mode in ('lunjian', 'fair_lunjian'):
                result = await self.request(c, f'post_season_get_{mode}_data')
                self.assertEqual(result[f'rpc_get_{mode}_post_season_teams_back'][0]['team_results'], {})
            mentor = await self.request(c, 'mentor_pull_recruitment', {})
            self.assertEqual(mentor['mentor_do_event'][0]['data'], {})
            npc = await self.request(c, 'npc_find_all_collections')
            self.assertEqual(npc['rpc_npc_collect_do_event'][0]['data'], dict(local={}, database={}))
            for event in (b'cloakroom_get_showrooms', b'sync_cloakroom_data'):
                room = await self.request(c, 'rpc_cloakroom_event', dict(event=event, data={}))
                self.assertEqual(room['rpc_cloakroom_event_back'], [dict(event=event, e_c=157271, data={})])
            room = await self.request(c, 'rpc_cloakroom_event', dict(event=b'cloakroom_create', data={}))
            self.assertEqual(room['rpc_notice_pop'], [168038, []])
            self.assertNotIn('rpc_cloakroom_event_back', room)
            info = await self.request(c, 'weather_get_all_spaces_data', callback_id=-1)
            # weather_service:109,130,200,275. Only selector 0 requests event 1.
            packet, = info['weather_do_event']
            self.assertEqual(set(packet), {'data'})
            self.assertEqual(set(packet['data']), {'weather'})
            weather = packet['data']['weather']
            rows = self.world.tw.rows
            choices = {no: ({row.get('weather_type'), *row.get('weather_id', ())}
                            & rows['weather_info'].keys())
                       for no, row in rows['scene_info'].items() if row.get('is_weather_displayed')}
            self.assertTrue(weather)
            self.assertEqual(set(weather), {no for no, valid in choices.items() if valid})
            for no, value in weather.items():
                self.assertIn(value, choices[no])
            self.assertEqual(revision, player.actor.properties.revision)
            self.assertFalse(player.session.unknown_counts)

    async def test_task_message_board_is_empty_and_checks_key(self):
        await self.start()
        async with self.client() as c:
            await self.enter(c)
            for key, err in ((b'fenzhi_task6020', 0), (b'fenzhi_taskx', 109097), (b'', 109097)):
                info = await self.request(c, 'message_board_get_msg', key)
                data = dict(message_key=key, msg_data=[]) if not err else {}
                self.assertEqual(info['rpc_message_board_event'], [dict(event=2, errcode=err, data=data)])

    async def test_private_telemetry_and_timing_echo(self):
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            await c.send(frame(7, pb.TraceRoute(sclient=100, sgate=77).SerializeToString()))
            self.assertEqual(await c.expect(15, pb.TraceRoute), pb.TraceRoute(sclient=100))
            await self.request(c, 'report_running_process', b'private')
            await self.request(c, 'rpc_sa_logger_fps', 30, b'private', 0)
            await self.request(c, 'rpc_us_welfare_page_recomend_salog', {})
            await self.request(c, 'rpc_bigjianghu_enter_space', c.map_no)
            self.assertEqual(self.server.counters['offline_telemetry_dropped'], 3)
            self.assertFalse(player.session.unknown_counts)

    async def test_other_clients_cannot_set_server_pose_or_forward_arbitrary_calls(self):
        await self.start()
        async with self.client() as c:
            player = await self.enter(c)
            actor = player.actor
            pose = actor.pose

            async def sync(target, kind):
                await self.request(c, 'call_other_clients', rpc_name=target, args=[],
                                   kwargs=dict(event=sync_event(kind), data=[dict(pos=[0, 0, 0])]))
            await sync(b'client_sync', 'ChangePos')
            emitted = actor.stream.events[-1]
            self.assertFalse(emitted.owner)
            self.assertEqual(emitted.data['pos'], list(pose[:3]))
            for kind in ('Run', 'RunStop'):
                await sync(b'client_sync', kind)
                self.assertEqual(actor.stream.events[-1].number, sync_event(kind))
            await self.request(c, 'gesture_sync', b'relax_long_action', dict(mode=b'relax_long_action', seed=3))
            self.assertEqual(actor.stream.events[-1].number, sync_event('Gesture'))
            self.assertFalse(actor.stream.events[-1].owner)
            await self.request(c, 'gesture_sync', b'relax_long_action_end', {})
            self.assertEqual(actor.stream.events[-1].number, sync_event('GestureEnd'))
            await self.request(c, 'call_other_clients', rpc_name=b'client_sync', args=[],
                               kwargs=dict(event=sync_event('Gesture'), data=[dict(
                                   mode=b'special_idle', seed=1, ris_graph=b'', ris_anim=b'')]))
            self.assertEqual(actor.stream.events[-1].data, dict(mode=b'special_idle', seed=1))
            cursor = actor.stream.cursor
            for data in ({'No': 44}, {'No': 44, 'pos': list(pose[:3])}, {'No': 44.0}):
                await self.request(c, 'call_other_clients', rpc_name=b'client_sync', args=[],
                                   kwargs=dict(event=sync_event('Levelup'), data=[data]))
                self.assertEqual(cursor, actor.stream.cursor)
            await self.request(c, 'gesture_sync', b'other', dict(mode=b'other', seed=3))
            await self.request(c, 'gesture_sync', b'relax_long_action', dict(mode=b'other', seed=3))
            await sync(b'client_sync', 'Die')
            await sync(b'other', 'Run')
            self.assertEqual(cursor, actor.stream.cursor)
            self.assertEqual(actor.pose, pose)
