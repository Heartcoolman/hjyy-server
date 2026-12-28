"""TW 63.1.1.79, server-only draft. Real local TCP, temporary SQLite, cold restart."""
import asyncio
import json
from math import ceil
import time
from unittest.mock import patch

from hjyy.gm import GmServer, GmService
from hjyy.gm.security import TOKEN_HEADER
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import life_skills as life, xingdang_specials as chef
from hjyy.services.console import Console
from hjyy.services.item_routing import destination
from hjyy.sync.schema import View
from scripts.emulator_report import catalog_summary, world_report
from tests.integration.lv129_support import Loopback
from tests.integration.test_dungeon_coop import IDX_MAP
from tests.integration.test_gm_http import raw_http
from tests.unit.test_wave3d1_tables import process
from tests.unit.test_wave9c_contracts import with_fish_points


class Wave9C(Loopback):
    async def test_board_followups_and_last_box_before_and_after_restart(self):
        peer, player = await self.new_peer(0)
        for attempt in range(2):
            if attempt:
                await self.restart()
                peer, player = await self.resume(0)
            for name in ('rank_king', 'rank_plantinum', 'rank_gold', 'chip_win_week',
                         'chip_exchange', 'force2', 'rank_shenchu_week'):
                result, = await self.rpc(peer, 'rank_get_ranklist', name, 1, back='rank_rpc_get_ranklist')
                self.assertEqual(result, dict(r=1, rank_name=name.encode(), page=1,
                                              rank=[], my_rank=-1, my_data={}))
            request = player.session.entity.wire_id
            self.assertEqual(await self.rpc(peer, 'rank_get_my_data', 'chip_win', request,
                                             back='rank_rpc_get_my_data'),
                             [dict(my_rank=-1, my_data={}), request])
            self.assertEqual(await self.rpc(peer, 'rank_get_rank_index', 'rank_gold', request,
                                             back='rank_rpc_get_rank_idx'), [b'rank_gold', request, -1])
            self.assertEqual(await self.rpc(peer, 'auction_get_last_gold_box_info',
                                             back='auction_rpc_event'), [0, dict(event=10, data=dict(info={}))])
            self.assertFalse([k for k in self.server.gaps.counts if k[0] in ('xiuwei_rank', 'rpc')])

    async def test_tomato_listing_discovered_quoted_and_bought_once(self):
        async def shop(peer, action, event, *args, code=0):
            result, = await self.rpc(peer, 'rpc_elite_chef_shop_' + action, *args,
                                     back='rpc_elite_chef_shop_do_event')
            self.assertEqual((result['event'], result['e_c']), (event, code))
            return result['data']

        cook, seller = await self.new_peer(0)
        customer, buyer = await self.new_peer(1)
        await self.rpc(cook, 'new_identity_confirm_identity', 1, 0, back='new_identity_do_event')
        dish = 3158242
        goods = self.tw.get('chef_commerce_shop_goods', dish)
        price = goods['price']
        setting = self.tw.get('chef_commerce_shop_setting', 1)
        fee = min(round(price * setting['on_sale_fee']), setting['on_sale_fee_max'])
        await self.edit(seller, lambda d: d['base'].update(gold=fee))
        await self.edit(buyer, lambda d: d['base'].update(silver=price))
        await self.grant(seller, 3158910)
        cooked, = await self.rpc(cook, 'rpc_elite_chef_cook', process(), back='rpc_elite_chef_cook_back')
        self.assertEqual((cooked['errcode'], cooked['data']['stuff_no']), (0, dish))
        self.assertEqual(self.base(seller)['new_hangdang_token'], 3)
        self.assertNotIn('new_hangdang_token', seller.actor.properties.snapshot(View.OBSERVER)['base'])
        self.assertEqual(await shop(cook, 'find_by_no', 9, dish), {'items': {}})
        listed = await shop(cook, 'sell', 1, cooked['data']['stuff_id'], price, [])
        self.assertEqual(self.base(seller)['gold'], 0)
        self.assertNotIn(('daily', 'rpc_elite_chef_cook', 'unsupported_gamescore.54'), self.server.gaps.counts)
        self.assertEqual(await shop(cook, 'get_recommend', 6), {})
        self.assertEqual(self.item_count(seller, dish), 0)
        self.assertTrue(await shop(customer, 'get_recommend', 6))
        await self.restart()
        customer, buyer = await self.resume(1)
        self.assertEqual(await shop(customer, 'get_recommend', 6), {})
        cook, seller = await self.resume(0)
        self.assertEqual(self.base(seller)['new_hangdang_token'], 3)
        (pid, stall), = (await shop(customer, 'get_recommend', 6)).items()
        if isinstance(pid, str):
            pid = pid.encode()
        self.assertEqual(pid, seller.session.entity.wire_id)
        self.assertEqual(stall['hostnum'], self.config.server_id)
        self.assertEqual(stall['no_to_price'], {dish: [price, price]})
        self.assertEqual(set(stall['player_info']['base']), {'nickname', 'school', 'body_type'})
        sid = listed['sid'].decode()
        quotes = await shop(customer, 'find_by_no', 9, dish)
        self.assertEqual(quotes['items'], {sid: dict(No=dish, price=price, price_type=goods['currency_no'])})
        offer = (await shop(customer, 'get_item_by_pid', 7, pid))[sid]
        self.assertEqual(offer, dict(No=dish, price=price, sid=listed['sid']))
        before = self.base(seller)['silver']
        await shop(customer, 'buy', 3, pid, offer['sid'], price-1, dish, code=chef.ERR_NOT_PARAM)
        self.assertEqual(self.base(buyer)['silver'], price)
        order = (pid, offer['sid'], offer['price'], offer['No'])
        await shop(customer, 'buy', 3, *order)
        await shop(customer, 'buy', 3, *order, code=chef.ERR_NOT_ITEM)
        self.assertEqual(await shop(customer, 'get_recommend', 6), {})
        self.assertEqual(await shop(customer, 'find_by_no', 9, dish), {'items': {}})
        self.assertEqual(await shop(customer, 'get_item_by_pid', 7, pid), {})
        await self.restart()
        _, seller = await self.resume(0)
        _, buyer = await self.resume(1)
        self.assertEqual(self.item_count(buyer, dish), 1)
        self.assertEqual(self.base(buyer)['silver'], 0)
        self.assertEqual(self.base(seller)['silver'], before + price - ceil(price * goods['fee']))
        self.assertFalse(self.snapshot(seller)[chef.SHOP])

    async def test_jiangnan_rod_cast_reel_and_tool_wear(self):
        peer, player = await self.new_peer(0)
        tw = with_fish_points(self.tw)
        water = tw.get('spaces.s5.fishPoint', 46)
        comp = tw.get('components', '16000_1')
        rod = 348003
        iid = await self.grant(player, rod)
        bag = destination(tw, rod)
        fee = tw.get('com_collect_skill', '4_1')['learn_fee']
        await self.edit(player, lambda data: data['base'].update(gold=fee))
        learned = await self.rpc(peer, 'interact_com_learn_skill', 0, 4, 1, back='interact_com_learn_skill_back')
        self.assertEqual(learned[0], 0)
        await self.arrive(peer, player, 5, water['fish_interact_position'])
        await peer.call('rpc_life_equip_unequip')
        await peer.call('rpc_life_equip_close_umbrella')
        self.assertEqual(await self.rpc(peer, 'rpc_anqi_equip', 1, rod, iid, back='anqi_equip'), [0, {}])
        await peer.call('rpc_life_equip_equip', rod)
        await peer.wait_for(lambda: peer.props['anqi_data'].get('life_equip_no') == rod, desc='rod equipped')
        self.assertEqual(peer.props['anqi_data']['slot_1']['ID'], iid.encode())
        before = self.base(player)['vitality']
        IDX_MAP[calculate_rpc_index('rpc_hide_collect_bar')] = 'rpc_hide_collect_bar'
        with patch.object(self.world, 'tw', tw):
            cast = ('rpc_interactcom_fish_pool_collect', water['id'], iid)
            no, wire = await self.rpc(peer, *cast, back='rpc_start_show_collect_bar')
            self.assertEqual(no, str(water['fish_interact_no']).encode())
            self.assertEqual(await self.rpc(peer, *cast, back='rpc_interactcom_collect_back'),
                             [life.AVATAR_IN_COLLECTING])
            back = 'rpc_interactcom_finish_collect_back'
            self.assertEqual(await self.rpc(peer, 'rpc_ahead_finish_collect', wire, back=back),
                             [life.COLLECT_DATA_INVALID])
            end = self.snapshot(player)['interactcom_skill']['collect']['end_ms'] / 1000
            await asyncio.sleep(max(0, end - comp['pool_time'] - time.time() + .1))
            self.assertEqual(await self.rpc(peer, 'rpc_ahead_finish_collect', wire, back=back), [0])
            await self.read_event(peer, 'rpc_hide_collect_bar')
            self.assertEqual(await self.rpc(peer, 'rpc_ahead_finish_collect', wire, back=back),
                             [life.COLLECT_DATA_INVALID])
            # The previous timer must not finish the new cast. Without 起竿
            # the full duration ends in a timeout, no wear, loot or skill XP.
            _, next_wire = await self.rpc(peer, *cast, back='rpc_start_show_collect_bar')
            self.assertNotEqual(wire, next_wire)
            self.assertEqual(await self.read_event(peer, back, timeout=18), [life.FISH_TIMEOUT])
            await self.read_event(peer, 'rpc_hide_collect_bar')
        await self.restart()
        _, player = await self.resume(0)
        saved = self.snapshot(player)
        self.assertFalse(saved['interactcom_skill']['collect'])
        self.assertEqual(saved['interactcom_skill']['collect_skill'][4], [1, comp['add_exp']])
        self.assertEqual(saved[bag][iid]['tools_durability'],
                         tw.get('stuff_items', rod)['tools_durability'] - comp['tools_durability_consume'])
        self.assertEqual(self.base(player)['vitality'], before - comp['power_consume'])
        fish = {no for group in comp['pool_time_fish_group'] for no, _, _ in group}
        self.assertEqual(sum(self.item_count(player, no) for no in fish), 1)

    async def test_live_gm_and_report_with_session_only_events(self):
        peer, player = await self.new_peer(0)
        for attempt in range(2):
            if attempt:
                await self.restart()
                peer, player = await self.resume(0)
            svc = GmService(app=self.server, console=Console(self.world), mode='catalog-copy', repo_root=self.root)
            async with GmServer(svc, port=0) as gm:
                await svc.get_catalog()
                player.actor.moved_without_speed(time.monotonic())
                status, _, body = await raw_http(gm.port, 'GET', '/api/players',
                                                headers={TOKEN_HEADER: gm.auth.launch_token})
                self.assertEqual(status, 200)
                entry, = json.loads(body)['data']['players']
                self.assertIsNone(entry['speed'])
            self.assertEqual(await self.rpc(peer, 'rpc_formation_activate', 1,
                                            back='rpc_formation_operation_back'), [5, 121706, {}])
            logs = self.config.runtime / 'logs'
            summary = world_report(logs, player.session.session_id)
            self.assertEqual(summary['world']['events']['frozen_feature_rejected'], 1)
            self.assertEqual(len(catalog_summary(logs)['sessions']), attempt+1)
