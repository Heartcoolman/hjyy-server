"""TW 63.1.1.79 server-only draft. Local TCP gate and a temporary SQLite database."""
from hjyy.services import day_play, identity_work, item_routing
from hjyy.services.task_items import item_entries
from tests.integration.lv129_support import Loopback


class TableDrivenRestart(Loopback):
    async def test_talent_work_and_rank_queries_survive_cold_restart(self):
        peer, role = await self.new_peer(0, level=68)
        talent = self.tw.get('identity_work_talent', 1)
        cost = self.tw.get('identity_work_upgrade', talent['level_up_token_exp'])['level_1']
        count = self.tw.get('identity_work_upgrade', talent['level_up_exp'])['level_1']
        await self.edit(role, lambda data: data['base'].update(gold=cost))
        await self.grant(role, talent['level_up_stuff_id'], count)
        reply = await self.rpc(peer, 'rpc_identity_work_talent_upgrade', talent['id'],
                               back='identity_work_do_event')
        self.assertEqual(reply, [0, identity_work.E_TALENT_UPGRADE,
                                 {'talent_id': talent['id'], 'talent_level': 1}])
        work = next(k for k, v in self.tw.rows['offline_work_stories'].items() if v['if_stuff'])
        self.assertEqual(await self.rpc(peer, 'rpc_receive_offline_work', work, 1,
                                        back='rpc_receive_offline_work_back'), [0, {'work_mode_no': work}])
        await self.restart()
        peer, role = await self.resume(0)
        state = self.snapshot(role)
        self.assertEqual(state['identity_work']['talent'], {talent['id']: 1})
        self.assertEqual(state['offline_work']['work_mode_no'], work)
        self.assertEqual(state['base']['gold'], 0)
        self.assertEqual(self.item_count(role, talent['level_up_stuff_id']), 0)
        for number in (14, 23, 191, 231):
            for name in self.tw.get('rank_data', number)['real_sub_tag']:
                result, = await self.rpc(peer, 'rank_get_ranklist', name, 1, back='rank_rpc_get_ranklist')
                self.assertEqual(result, dict(r=1, rank_name=name.encode(), page=1,
                                              rank=[], my_rank=-1, my_data={}))
        self.assertFalse([k for k in self.server.gaps.counts if k[0] == 'xiuwei_rank'])

    async def test_two_voucher_price_uses_shop_cost_and_rejects_duplicate(self):
        peer, role = await self.new_peer(0, level=129)
        row = next(v for v in self.tw.rows['npcshop_items'].values()
                   if v.get('currency_type') == 3130127 and v['price'] == 2)
        voucher = row['currency_type']
        target = row['prop_equip_no']
        await self.grant(role, voucher, row['price'])
        args = row['npcshop_np'], target, 1, voucher

        async def exchange(cost):
            return (await self.rpc(peer, 'npcshop_exchange', *args, cost, back='rpc_npcshop'))[1]

        self.assertNotEqual(await exchange(1), 0)
        self.assertEqual(await exchange(row['price']), 0)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertNotEqual(await exchange(row['price']), 0)
        real, bind = day_play.split_bound(target, self.tw)
        bag = self.snapshot(role)[item_routing.destination(self.tw, real)]
        self.assertEqual([(v['No'], v.get('bind', 0), v['wrap_count']) for _, v in item_entries(bag)
                          if v['No'] in (real, voucher)], [(real, bind, 1)])
