"""TW 63.1.1.79 server-only draft. Real TCP/Protobuf peers, temporary SQLite, port 0."""
import asyncio
from datetime import datetime, timedelta
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b2_zongmen as sect, item_routing, zongmen, zongmen_buildings
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.zongmen import OBJ
from hjyy.sync.zongmen_draw import BAG
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class WaveB2(Loopback):
    def count(self, role, root, number):
        return sum(v['wrap_count'] for _, v in item_entries(self.snapshot(role)[root])
                   if v['No'] == number)

    async def test_sect_shop_study_event_and_resume(self):
        peer, role = await self.new_peer(0, level=80)
        other, _ = await self.new_peer(1, level=80)

        async def submit(action, *args):
            name = 'rpc_zongmen_' + action
            code, _, info = await self.rpc(peer, name, *args, back=name + '_back')
            self.assertEqual(code, 0, action)
            return info['__cc_zongmen__']

        await submit('create_zongmen', '暮雨')
        row = self.tw.get('zongmen_npc_shop_items_stuff_id', 3171001)
        book = row['prop_equip_no']

        def prepare(data):
            obj = data[OBJ]
            obj['disciples'][1001] = {'level': self.tw.get('disciple_prop_misc', 1)['book_level'][0]}
            for hall, level in row['build_level']:
                obj['buildings'][hall] = {'level': level}
            obj['stock'].update(zongmen_buildings.stock_limits(self.tw, obj))

        await self.edit(role, prepare)
        buy = (row['npcshop_np'], row['goods_no'], 2)
        raw = await submit('npcshop_buy', *buy)
        self.assertEqual(raw['buildings_info']['cangku']['stock'][book], 2)
        self.assertEqual(self.count(role, BAG, book), 2)
        self.assertEqual(self.count(role, NORMAL_BAG, book), 0)
        before = self.snapshot(role)
        code, *_ = await self.rpc(peer, 'rpc_zongmen_npcshop_buy', *buy[:2], row['limit_max'],
                                  back='rpc_zongmen_npcshop_buy_back')
        self.assertEqual(code, 209839)
        self.assertEqual(before, self.snapshot(role))
        raw = await submit('disciple_study_book', 1001, book, 0)
        task = raw['book']['study_task'][0]
        self.assertEqual(self.count(role, BAG, book), 1)
        self.assertEqual(raw['disciples_info']['disciple_1001']['state'], 7)
        self.assertNotIn(OBJ, other.props)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.count(role, BAG, book), 1)
        self.assertEqual(self.snapshot(role)[OBJ]['study'][0]['task_id'].encode(), task['task_id'])
        # Move only the isolated sect clock to tomorrow's first table-defined resource window.
        start = self.tw.get('zongmen_random_events', 1)['refresh_start_time'][0][0]
        tomorrow = datetime.now(zongmen.TW_ZONE) + timedelta(days=1)
        noon = tomorrow.replace(hour=int(start), minute=1, second=0, microsecond=0)
        with patch.object(sect, 'clock', return_value=int(noon.timestamp())):
            raw = await submit('refresh_random_event', [], 0)
            books = raw['disciples_info']['disciple_1001']['book_data']
            self.assertEqual(books['book_exp_data'][book], task['study_exp'])
            events = raw['random_event']['events']
            self.assertEqual(len(events), self.tw.get('zongmen_random_events_limit', 1)['max'])
            eid = next(iter(events))
            await submit('ignore_random_event', eid)
            code, *_ = await self.rpc(peer, 'rpc_zongmen_ignore_random_event', eid,
                                      back='rpc_zongmen_ignore_random_event_back')
            self.assertEqual(code, sect.CLOSED)
            raw = await submit('pull_stub_data', 'panel')
            self.assertEqual(raw['buildings_info']['cangku']['stock'][book], 1)
            self.assertEqual(raw['random_event']['events'][eid]['state'], 2)

    async def test_jail_debit_offline_work_and_bowl(self):
        peer, role = await self.new_peer(0, level=80)
        cfg = self.tw.get('jail_data', 1)
        minutes = cfg['non_rescue_time'][1]
        price = minutes * cfg['buy_out_money']

        def sentence(state):
            state['jail'].update(is_in_jail=True, evil=cfg['crime_1'], jail_start_time=int(time.time()),
                                 jail_exist_time=minutes * 60, non_rescue_time=0)
            state['base']['gold'] = price - 1

        await self.edit(role, sentence)
        await self.read_event(peer, 'on_teleport_in')
        await peer.confirm_arrival()
        await peer.wait_for(lambda: not role.pending and role.actor.body.spaceno == cfg['scene'],
                            desc='enter jail')
        before = self.snapshot(role)
        refused, = await self.rpc(peer, 'jail_buy_out', back='rpc_jail_event')
        self.assertNotEqual(refused['error_code'], 0)
        self.assertEqual(self.snapshot(role)['jail'], before['jail'])
        self.assertEqual(self.base(role)['gold'], price - 1)
        await self.edit(role, lambda s: s['base'].update(gold=price))
        success, = await self.rpc(peer, 'jail_buy_out', back='rpc_jail_event')
        self.assertEqual((success['event'], success['error_code']), (0, 0))
        self.assertEqual(self.base(role)['gold'], 0)
        self.assertFalse(self.snapshot(role)['jail']['is_in_jail'])
        await self.read_event(peer, 'on_teleport_in')
        await peer.confirm_arrival()
        await peer.wait_for(lambda: not role.pending and role.actor.body.spaceno == cfg['out_map'],
                            desc='leave jail')
        repeat, = await self.rpc(peer, 'jail_buy_out', back='rpc_jail_event')
        self.assertNotEqual(repeat['error_code'], 0)
        work = 'rpc_receive_offline_work'
        self.assertEqual(await self.rpc(peer, work, 5, 1, back=work + '_back'),
                         [0, {'work_mode_no': 5}])
        self.assertNotEqual((await self.rpc(peer, work, 5, 1, back=work + '_back'))[0], 0)

        def bowl(state):
            item_routing.grant_stacks(state, self.tw, [(301741, 1)], bind=1)
            for _, item in item_entries(state[NORMAL_BAG]):
                if item['No'] == 301741:
                    item['stuff_add_ts'] = int(time.time())

        await self.edit(role, bowl)
        key = next(k for k, item in item_entries(self.snapshot(role)[NORMAL_BAG]) if item['No'] == 301741)
        status, data = await self.rpc(peer, 'rpc_online_work_use_stuff', key,
                                      back='rpc_online_work_enter_beg')
        self.assertEqual(status, 0)
        self.assertTrue(data['interactive_com_bowl_id'])
        await peer.call('rpc_online_work_leave_beg')
        await peer.wait_for(lambda: not self.snapshot(role)['online_work']['is_in_begging'],
                            desc='leave begging')
        await self.restart()
        _, role = await self.resume(0)
        state = self.snapshot(role)
        self.assertEqual(state['offline_work']['work_mode_no'], 5)
        self.assertFalse(state['jail']['is_in_jail'])
        self.assertEqual(self.count(role, NORMAL_BAG, 301741), 1)
        # Advance just the saved logout timestamp past one TW daily boundary.
        def prior_day(data):
            work = data['offline_work']
            self.assertTrue(work['batch_work_begin_time'])
            work['batch_work_begin_time'] -= 24 * 3600

        await self.edit(role, prior_day)
        await self.restart()
        peer, role = await self.resume(0)
        work = self.snapshot(role)['offline_work']
        reward = work['reward_to_be_received_map'][5]
        pool = self.tw.get('rewards', reward)['random_stuff_list'][0]
        possible = {n for n, _, _ in pool}
        self.assertEqual({item_routing.destination(self.tw, n) for n in possible},
                         {'offline_work_stuffs_data'})
        claim = 'rpc_get_offline_work_reward'
        callback = 'rpc_receive_offline_work_back'
        self.assertEqual((await self.rpc(peer, claim, 5, back=callback))[0], 0)
        saved = self.snapshot(role)
        root = 'offline_work_stuffs_data'
        won, = [v['No'] for _, v in item_entries(saved[root])]
        self.assertIn(won, possible)
        self.assertEqual(self.count(role, NORMAL_BAG, won), 0)
        self.assertFalse(saved['offline_work']['work_mode_saving'][5]['has_reward'])
        self.assertNotEqual((await self.rpc(peer, claim, 5, back=callback))[0], 0)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[root], saved[root])
        self.assertEqual(peer.props[root]['count'], 1)
        self.assertNotIn(5, self.snapshot(role)['offline_work']['reward_to_be_received_map'])

    async def test_guild_mall_concurrent_purchases_force_and_closed_battle(self):
        a, first = await self.new_peer(0, level=80)
        b, second = await self.new_peer(1, level=80)
        await self.found_guild([first, second], funds=0)
        row = self.tw.get('guild_mall_prop', 1101)
        price, dkp = row['price1'][1], row['price2'][1]
        for role in (first, second):
            await self.edit(role, lambda d: d['base'].update(guild_dkp=dkp, gold=price))
        method = 'rpc_guild_buy_stuff'
        back = method + '_back'
        coop.IDX_MAP[calculate_rpc_index(back)] = back

        async def buy(peer):
            await self.keyword_call(peer, method, num=1, prop_id=row['id'])
            return (await self.read_event(peer, back))[0]

        self.assertEqual(await asyncio.gather(buy(a), buy(b)), [0, 0])
        self.assertNotEqual(await buy(a), 0)
        bag = item_routing.destination(self.tw, row['prop_id'])
        self.assertEqual(bag, 'diamond_stuffs_data')
        for role in (first, second):
            self.assertEqual((self.base(role)['gold'], self.base(role)['guild_dkp']), (0, 0))
            self.assertEqual(self.count(role, bag, row['prop_id']), 1)
            self.assertEqual(self.count(role, NORMAL_BAG, row['prop_id']), 0)
        events, = await self.rpc(a, 'get_all_cur_event', back='get_all_cur_event')
        self.assertIsInstance(events, dict)
        task = self.tw.get('force_richang_task', 1)
        force, = task['forces']
        panel, = await self.rpc(a, 'get_force_data', force, back='get_force_data')
        self.assertIn(task['id'], panel['force_task'])
        for expected in ([True, 0], [False, 116040]):
            self.assertEqual(await self.rpc(a, 'request_fetch_force_task', force, task['id'],
                                            back='rpc_request_fetch_force_task_back'), expected)
        tid = str(task['task'])
        self.assertIn(tid, self.snapshot(first)['tasks_data'])
        roster, = await self.rpc(a, 'rpc_guild_get_force_battle2_player_list',
                                 back='rpc_guild_battle_do_event')
        self.assertEqual((roster['errcode'], roster['data']['players']), (109280, []))
        self.assertEqual(await self.rpc(a, 'navigate_guild_force_battle_to_pos', back='rpc_notice_pop'),
                         [109280, []])
        await self.restart()
        a, first = await self.resume(0)
        self.assertEqual(self.count(first, bag, row['prop_id']), 1)
        self.assertIn(tid, self.snapshot(first)['tasks_data'])
        self.assertEqual(self.snapshot(first)['guild']['item_times'][row['id']], 1)

    async def test_team_application_approval_rename_and_relogin(self):
        leader, first = await self.new_peer(0, level=80)
        member, second = await self.new_peer(1, level=80, school=2)
        for peer, role in ((leader, first), (member, second)):
            await self.arrive(peer, role, 5)
        config = self.tw.get('battle_team_config', 1)
        funds = config['money_num'] + config['change_name_money_num']
        await self.edit(first, lambda d: d['base'].update(gold=funds))
        back = 'battle_team_event'
        formed = await self.rpc(leader, 'battle_team_create', dict(type='3v3', name='望月'), back=back)
        self.assertEqual(formed[:2], [6, 1])
        tid = formed[2]['team_id']
        apply = await self.rpc(member, 'battle_team_apply', tid, back=back)
        self.assertEqual(apply[:2], [7, 1])
        await leader.call('battle_team_deal_apply', second.session.entity.wire_id, '0')
        await leader.wait_rpc(back, lambda a: a[:2] == [8, 1])
        await leader.call('battle_team_change_name', '3v3', '望川')
        await leader.wait_rpc(back, lambda a: a[:2] == [22, 1])
        self.assertEqual(self.base(first)['gold'], 0)
        await self.restart()
        second_peer, _ = await self.resume(1)
        self.assertEqual(second_peer.props['battle_team']['battle_team_3v3']['team_id'], tid)

    async def test_local_duel_observer_only_sees_public_fields(self):
        from hjyy.services import p11_fair_lunjian as fair
        room = await self.arena_entry(fair.SINGLE)
        peer, viewer = await self.new_peer(2, level=80)
        await self.arrive(peer, viewer, 5)
        watch = 'battle_watching_do_event'
        one, two = [m.wire for m in self.members]
        args = [room.scene, self.server.codec.wire(room.raw), [], b'', [], [one], [two]]
        host = self.config.server_id
        rejected, = await self.rpc(peer, 'battle_watching_enter', *args, [host + 1], back=watch)
        self.assertNotEqual(rejected['errcode'], 1)
        self.assertFalse(self.snapshot(viewer)['battle_watching'])
        entered, = await self.rpc(peer, 'battle_watching_enter', *args, [host, host], back=watch)
        self.assertEqual((entered['event'], entered['errcode']), (1, 1))
        people = entered['data']['players']
        self.assertEqual(len(people), 2)
        for profile in people.values():
            self.assertTrue(profile.keys() <= {'nickname', 'school', 'level', 'body_type'})
            self.assertIn('nickname', profile)
        left, = await self.rpc(peer, 'battle_watching_leave', back=watch)
        self.assertEqual((left['event'], left['errcode']), (2, 1))
        self.assertFalse(self.snapshot(viewer)['battle_watching'])

    async def test_huashan_seat_and_bail_replay(self):
        peer, role = await self.new_peer(0, level=80)
        cfg = self.tw.get('huashan_chuangong_config', 1)
        await self.arrive(peer, role, cfg['space_no'])
        await self.move_to(role, cfg['npc_pos'])
        for action in ('get_target_pos', 'start_dazuo', 'sync_dazuo', 'stop_dazuo'):
            if action == 'sync_dazuo':
                await peer.call('rpc_huashan_chuangong_sync_dazuo')
                continue  # The TW client has no heartbeat success callback.
            event, = await self.rpc(peer, 'rpc_huashan_chuangong_' + action,
                                    back='huashan_chuangong_do_event')
            self.assertEqual(event['e_c'], 0)
            if action == 'get_target_pos':
                self.assertIn(tuple(event['data']['pos']), cfg['pos'])
                await self.move_to(role, event['data']['pos'])

        def muted(state):
            now = int(time.time())
            state['chat'].update(is_chat_forbiden=1, forbid_count=1, last_forbid_begin_time=now - 9 * 3600,
                                 forbid_end_time=now + 3600)
            state['base']['diamond'] = 50

        await self.edit(role, muted)
        notice = await self.rpc(peer, 'chat_send_message', {'c': 'world', 'msg': '传功'},
                                back='rpc_notice_pop')
        self.assertEqual(notice, [112074, []])
        paid, = await self.rpc(peer, 'chat_forbid_bail', back='chat_do_event')
        self.assertEqual((paid['event'], paid['errcode']), (6, 0))
        self.assertEqual(self.base(role)['diamond'], 0)
        repeat, = await self.rpc(peer, 'chat_forbid_bail', back='chat_do_event')
        self.assertEqual(repeat['errcode'], 118209)
        await self.restart()
        _, role = await self.resume(0)
        self.assertFalse(self.snapshot(role)['chat']['is_chat_forbiden'])
        self.assertEqual(self.base(role)['diamond'], 0)
