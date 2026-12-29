"""TW 63.1.1.79 server-only draft. Local TCP, disposable SQLite and isolated RPC clocks."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_p10_fuben_shop
from hjyy.services import (chamber, economy_core as economy, equipment, equip_upgrade,
                           mall, money_exchange, new_identity, p8_achieve_book as book,
                           p10_fuben_shop as fuben, shop, trade)
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync import mall as mall_sync
from tests.integration.lv129_support import Loopback


class Economy(Loopback):
    async def at(self, stamp, peer, name, *args, back):
        handler = self.routes.by_name[name].handler
        if name == 'rpc_shop_buy' and args[0] == fuben.SHOP:
            # The shared mall handler dispatches to the dungeon module.
            handler = imp_p10_fuben_shop.handle
        with patch.dict(handler.__globals__, time=SimpleNamespace(time=lambda: stamp)):
            return await self.rpc(peer, name, *args, back=back)

    async def test_six_clocks_preserve_spending_through_rollback_restart_and_catch_up(self):
        peer, player = await self.new_peer(0, level=129, school=1)
        # Monday and month start coincide. A real login between orders runs
        # with the earlier wall clock, including all normal restore hooks.
        boundary = datetime(datetime.now(economy.TZ).year + 1, 1, 1, 5, tzinfo=economy.TZ)
        while boundary.weekday() != 0:
            boundary = (boundary + timedelta(days=32)).replace(day=1)
        edge = int(boundary.timestamp())
        first = edge - 1
        earlier = int((boundary - timedelta(days=40)).timestamp())
        npc = self.tw.get('npcshop_items', 197)
        quote = self.tw.get('chamber_items', 315000)['price']
        month = self.tw.get('yayun_shop_item', 1032)
        week = self.tw.get('fuben_shops_items', 1)
        document = mall.unit_price(self.tw.get('mall_items_normal', 235))

        def fund(state):
            state['base'].update(gold=(npc['price'] + quote) * 4, silver=10_000,
                                 diamond=document * 2, fuben_low=week['price'] * 4,
                                 festival_coins={month['currency_no']: month['price'] * 4})

        await self.edit(player, fund)

        async def switch(stamp, identity, kind, expected):
            event, = await self.at(stamp, peer, 'new_identity_confirm_identity', identity, kind,
                                   back='new_identity_do_event')
            self.assertEqual(event['error'], expected)

        async def order(stamp, total, error):
            result = await self.at(stamp, peer, 'npcshop_buy', npc['goods_no'], 1, back='rpc_npcshop')
            self.assertEqual(result[1], shop.OK)
            result = await self.at(stamp, peer, 'chamber_buy', 315000, 1, quote, back='chamber_event')
            self.assertEqual(result[1], chamber.OK)
            self.assertEqual(result[2]['already_buy'], total)
            result = await self.at(stamp, peer, 'mall_buy', 0, 235, 1, back='rpc_mall')
            self.assertEqual(result[1], error)
            for kind, row in ((mall.SHOP_TYPE_YAYUN, month), (fuben.SHOP, week)):
                result = await self.at(stamp, peer, 'rpc_shop_buy', kind, row['id'], 1, back='rpc_shop_buy')
                self.assertEqual(result, [0, kind, [[row['id'], 1]]])

        def check(total, last):
            data = self.snapshot(player)
            self.assertEqual(data[shop.SHOP][npc['goods_no']],
                             dict(ID=npc['goods_no'], count=total, ts_refresh=last))
            self.assertEqual(data[chamber.BOOK]['ts_refresh'], last)
            self.assertEqual(data[chamber.BOOK]['315000']['buy_count_day'], total)
            self.assertEqual(data[mall_sync.MALL]['buy_count_normal'][235], 1)
            self.assertEqual(data[book.SHOP][month['id']]['count'], total)
            self.assertEqual(data[fuben.ROOT][week['id']]['count'], total)
            self.assertEqual(data['identity']['new_identity_change_cd'],
                             economy.next_reset(self.tw, last, economy.WEEK))

        await switch(first, 1, new_identity.FREE, 0)
        await switch(first, 2, new_identity.MONEY, 0)
        await order(first, 1, 0)
        check(1, first)
        await self.restart()
        peer, player = await self.resume(0)
        check(1, first)
        await switch(earlier, 3, new_identity.MONEY, new_identity.IN_CD)
        await order(earlier, 2, mall.BUY_LIMIT)
        check(2, first)
        await self.restart()
        peer, player = await self.resume(0)
        await switch(first, 3, new_identity.MONEY, new_identity.IN_CD)
        await order(first, 3, mall.BUY_LIMIT)
        check(3, first)
        await switch(edge, 3, new_identity.MONEY, 0)
        await order(edge, 1, 0)
        check(1, edge)
        await self.restart()
        peer, player = await self.resume(0)
        check(1, edge)
        base = self.base(player)
        self.assertEqual((base['gold'], base['diamond'], base['fuben_low'], base['festival_coins'][2000]),
                         (0, 0, 0, 0))

    async def test_npc_exchange_keeps_weekly_quota_across_rollback_and_restart(self):
        peer, player = await self.new_peer(0, level=120, school=1)
        row = self.tw.get('npcshop_items', 2158)
        key, price = row['goods_no'], row['price']
        self.assertEqual(row['limit_time'], 7)
        # Use a future Monday so login's real clock cannot expire the test week.
        edge = economy.next_reset(self.tw, trade.clock(), economy.WEEK) + 7 * 86400
        first = edge - 1
        await self.edit(player, lambda state: state['base'].update(weapon_coins=4 * price))

        async def exchange(stamp, count=1, expected=shop.OK):
            # npcs[21026].button_2 opens the iron token shop.
            with patch.object(trade, 'clock', return_value=stamp):
                result = await self.rpc(peer, 'npcshop_exchange', 21026, row['prop_equip_no'],
                                        count, row['currency_type'], count * price, back='rpc_npcshop')
            self.assertEqual(result, [b'exchange', expected, {}])

        def check(total, stamp, spent):
            state = self.snapshot(player)
            self.assertEqual(state[shop.SHOP][key], dict(ID=key, count=total, ts_refresh=stamp))
            self.assertEqual(state['base']['weapon_coins'], (4 - spent) * price)

        await exchange(first)
        await exchange(first - 7 * 86400)
        check(2, first, 2)
        await self.restart()
        peer, player = await self.resume(0)
        check(2, first, 2)
        await exchange(first, row['limit_max'] - 1, shop.LIMIT)
        check(2, first, 2)
        await exchange(first)
        check(3, first, 3)
        await exchange(edge)
        check(1, edge, 4)
        await self.restart()
        peer, player = await self.resume(0)
        check(1, edge, 4)

    async def test_failed_currency_and_multistack_orders_leave_inventory_intact(self):
        peer, player = await self.new_peer(0, level=39, school=1)
        lines = [[302001, 1], [302002, 1]]
        cost = sum(self.tw.get('stuff_items', n)['enhance_cost'] * count for n, count in lines)
        ids = []

        def fund(state):
            state['base'].update(diamond=1, free_diamond=1, gold=cost)
            ids.append(equipment.grant(state, self.tw, 101172))
            self.world.normal_items.grant(state, lines[0][0], 1)

        await self.edit(player, fund)

        def assets():
            data = self.snapshot(player)
            return (data[NORMAL_BAG], data[equipment.BAG][ids[0]],
                    [data['base'].get(k) for k in ('diamond', 'gold', 'free_diamond', 'festival_coins')])

        before = assets()
        result = await self.rpc(peer, 'rpc_money_exchange', 2000, 0, 2, back='rpc_money_exchange_back')
        self.assertEqual(result, [money_exchange.ERR_LACK_YUANBAO, {}])
        name = 'rpc_enhance_equip_multi'
        result = await self.rpc(peer, name, ids[0].encode(), lines, 1, back=name + '_back')
        self.assertEqual(result, [equip_upgrade.FAILED, equip_upgrade.NO_MATERIAL, 0])
        self.assertEqual(assets(), before)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(assets(), before)
        await self.grant(player, lines[1][0], 1)
        result = await self.rpc(peer, name, ids[0].encode(), lines, 1, back=name + '_back')
        self.assertEqual(result, [equip_upgrade.SUCCEED, 0, 0])
        self.assertEqual(self.base(player)['gold'], 0)
        for no, _ in lines:
            self.assertEqual(self.item_count(player, no), 0)

    async def test_reback_refuses_missing_permanent_or_previous_themes_across_restart(self):
        peer, player = await self.new_peer(0, level=50, school=1)
        name = 'rpc_yayun_reback_event'
        stamp = book._parse_ts(self.tw.get('yayun_reback_open_index', 1)['time'][0]) + 1
        views = [self.tw.get('stuff_items', no)['meshes'] for no in (205257, 205420, 205362, 205291)]

        def unlock(state):
            owned = state['equip_views']['has_views']
            owned.update(dict.fromkeys(views[:-1], -1))
            owned[views[-1]] = int((datetime.now(economy.TZ) + timedelta(days=1)).timestamp())

        await self.edit(player, unlock)
        for theme, err in ((1, book.REBACK_REWARD_ERR), (2, book.REBACK_UNLOCK_ERR)):
            payload = dict(event=book.REBACK_EVENT, theme_id=theme)
            result = await self.at(stamp, peer, name, payload, back=name)
            self.assertEqual(result, [err, dict(payload, event=book.REBACK_EVENT.encode(), err=err)])
        self.assertEqual(self.server.gaps.counts['p8c', name, 'reback_incomplete'], 1)
        self.assertEqual(self.server.gaps.counts['p8c', name, 'reback_previous_locked'], 1)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(self.snapshot(player)['activity_info']['yayun_reback_info']['reward_theme'], [])
        for no in (3105246, 205900):
            self.assertEqual(self.item_count(player, no), 0)
        await self.edit(player, lambda s: s['equip_views']['has_views'].update({views[-1]: -1}))
        payload = dict(event=book.REBACK_EVENT, theme_id=1)
        self.assertEqual((await self.at(stamp, peer, name, payload, back=name))[0], 0)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual((await self.at(stamp, peer, name, payload, back=name))[0], book.REBACK_REWARDED_ERR)
        self.assertEqual(self.item_count(player, 3105246), 1)
