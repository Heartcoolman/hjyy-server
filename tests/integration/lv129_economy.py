"""Growth and cross-wallet tests. Only starting resources and listings are fixtures."""
import asyncio
import time
from uuid import uuid4

from hjyy.entities.avatar_members import imp_p9_zongpai as school
from hjyy.services import diamonds, equipment, jingmai, life_skills, secret_book
from hjyy.services import p9_zongpai as zp, p10_shenbing as artifact, p12_growth_trade_gaps as offers
from hjyy.services.task_items import item_entries
from hjyy.storage import trade as ledger
from hjyy.sync.equipment import WORN
from hjyy.sync.p12_growth_trade import XINDE
from tests.integration.lv129_support import Loopback


class Economy(Loopback):
    async def test_s3_six_suits_npc_iron_and_concurrent_wallet_exhaustion(self):
        clients = [await self.new_peer(i, level=120) for i in range(2)]
        peer, role = clients[0]
        action = 'rpc_life_equips_open_suit_fangan'
        for slot, cost in enumerate((0, 100000, 150000, 250000, 400000, 500000), 1):
            self.assertEqual(self.tw.get('life_suit_unlock_cost', slot).get('fee', 0), cost)
            if cost:
                await self.edit(role, lambda d: d['base'].update(gold=cost - 1))
                before = self.snapshot(role)
                self.assertEqual(await self.rpc(peer, action, back=action + '_back'), [life_skills.FANGAN_NO_GOLD])
                self.assertEqual(self.snapshot(role), before)
            await self.edit(role, lambda d: d['base'].update(gold=cost))
            self.assertEqual(await self.rpc(peer, action, back=action + '_back'), [0])
            self.assertEqual(self.base(role)['gold'], 0)
            self.assertEqual(self.snapshot(role)['life_equips_data']['life_equip_suit_open'], slot)
        self.assertEqual(await self.rpc(peer, action, back=action + '_back'), [life_skills.FANGAN_LIMIT])

        async def exhaust(client, player):
            await self.edit(player, lambda d: d['base'].update(gold=0, diamond=100, silver=10, weapon_coins=10))
            await self.grant(player, 301172, 10)
            # npcshop_items 486 / 2158. Only the paid stack can be refunded.
            for args in ((60, 509030, 1, 301172, 10), (21026, 3113001, 2, 33, 10)):
                self.assertEqual(await self.rpc(client, 'npcshop_exchange', *args, back='rpc_npcshop'),
                                 [b'exchange', 0, {}])
            key, = (k for k, row in item_entries(self.snapshot(player)[XINDE]) if row['No'] == 3113001)
            for name, args, reply, offset in (
                ('mall_buy', (0, 3, 1), 'rpc_mall', 1),
                ('rpc_exchange_silver_to', (3, 2, 10), 'rpc_money_exchange_back', 0),
                ('rpc_multi_exchange_stuff2money', (1, {key: 2}), 'rpc_stuff_operation_back', 1),
            ):
                # Pipeline two requests before reading either result.
                await asyncio.gather(client.call(name, *args), client.call(name, *args))
                self.assertEqual((await self.read_event(client, reply))[offset], 0)
                self.assertNotEqual((await self.read_event(client, reply))[offset], 0)
        from tests.integration import test_dungeon_coop as coop
        coop.IDX_MAP.update(self.server.gaps.names)
        await asyncio.gather(*(exhaust(*pair) for pair in clients))
        await self.restart()
        for i in range(2):
            peer, player = await self.resume(i)
            self.assertEqual([self.base(player)[k] for k in ('gold', 'silver', 'diamond', 'weapon_coins')],
                             [1000, 0, 0, 10])
            self.assertEqual([self.item_count(player, n) for n in (301172, 509030, 501001)], [0, 1, 1])
            self.assertEqual(peer.props['npcshop_data'][2158]['count'], 2)
            self.assertEqual(peer.props['mall_data']['buy_count_normal'][3], 1)
            if not i:
                self.assertEqual(peer.props['life_equips_data']['life_equip_suit_open'], 6)

    async def test_s3_two_sellers_same_unit_and_partial_order_cancel(self):
        client, buyer = await self.new_peer(0, level=109)
        sellers = [await self.new_peer(i, level=109) for i in (1, 2)]
        # SaleServiceBase:91–110. Both markets use the same weekly counter.
        await self.edit(buyer, lambda d: d['base'].update(gold=20000, black_coin=1000, silver=20000))
        for kind, number, price, currency, quantity in (
                ('market', 301742, 1000, 'black_coin', 1), ('peddler', 301005, 10000, 'silver', 2)):
            async def order(peer, verb, *args):
                event, code, data = await self.rpc(peer, kind + '_' + verb, *args, back='rpc_' + kind)
                self.assertEqual(event, verb.encode())
                return code, data

            rc, order_info = await order(client, 'pub_purchase', number, quantity, price, {'pub_days': 1})
            self.assertEqual(rc, 0)
            self.assertEqual(self.base(buyer)[currency], 0)
            req = order_info['req_id']
            calls = []
            for peer, seller in sellers[:3 - quantity]:
                key = await self.grant(seller, number)
                calls.append(order(peer, 'pub_sell', key, 1, price, buyer.session.entity.wire_id,
                                   self.config.server_id, {'req_id': req}))
            outcomes = await asyncio.gather(*calls)
            self.assertCountEqual([code for code, _ in outcomes], [0, offers.OUT] if quantity == 1 else [0])
            self.assertEqual(sum(self.item_count(p, number) for _, p in sellers), 2 - quantity)
            self.assertEqual(sum(self.base(p).get(currency, 0) for _, p in sellers), price * 92 // 100)
            self.assertEqual((await order(client, 'get_pub_reward', req))[0], 0)
            if quantity == 2:
                self.assertEqual((await order(client, 'end_pub_purchase', req, {'is_unpub': 1}))[0], 0)
                self.assertEqual(self.base(buyer)[currency], price)
        await self.restart()
        client, buyer = await self.resume(0)
        self.assertEqual([self.base(buyer)[k] for k in ('black_coin', 'silver', 'gold')], [0, 10000, 0])
        self.assertEqual([self.item_count(buyer, n) for n in (301742, 301005)], [1, 1])
        self.assertEqual(await self.scalar('SELECT count(*) FROM p12_purchase_fill WHERE claimed=1'), 2)
        restored = [(await self.resume(i))[1] for i in (1, 2)]
        for k, income in (('silver', 9200), ('black_coin', 920)):
            self.assertEqual(sum(self.base(p).get(k, 0) for p in restored), income)

    async def test_s3_artifact_gate_forge_socket_equip_favorite_restart(self):
        peer, player = await self.new_peer(0, level=108)
        _, seller = await self.new_peer(1, level=109)
        for n, amount in ((3167001, 1), (3168002, 1), (3168001, 3)):
            await self.grant(player, n, amount)
        await self.edit(player, lambda d: d['base'].update(gold=1000000, silver=1000000))

        async def action(name, *args, code=0):
            event, = await self.rpc(peer, name, *args, back='shenbing_do_event')
            self.assertEqual(event['errcode'], code, event)
            return event['data']

        before = self.snapshot(player)
        await action('rpc_shenbing_build', 3167001, 1, 0, code=150184)
        self.assertEqual(self.snapshot(player), before)
        await self.level(player, 109)
        weapon = (await action('rpc_shenbing_build', 3167001, 1, 0))['ID']
        stone = (await action('rpc_dragon_diamond_build', 3168002, 3168001))['ID']
        await action('rpc_shenbing_take_on_diamond', weapon, 1, stone)
        self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', weapon, back='rpc_stuff_operation_back'),
                         [3, 0, {}])
        # Seller posting has no locked C2S. Seed only the pre-existing SQLite
        # listing; ArtifactShopService:399–418 must re-read it for the favorite.
        sid, no = uuid4().hex[:24], 3188058
        row = self.tw.get('shenbing_sale_items', no)
        listing = dict(sale_id=sid, module=artifact.SHOP, seller=seller.session.char.id,
                       seller_name=seller.session.char.nickname, stuff_no=no, kind=artifact.NORMAL_BAG,
                       item=ledger.pack(dict(No=no)), count=1, wc=1, price=1000, money=0,
                       money_type=row['get_price_kind'], up_all=0, ts=int(time.time()), delay=0,
                       heat=0, last_deal_ts=0)
        await self.server.db.chat(ledger.immediate, ledger.add_listing, listing)
        _, code, info = await self.rpc(peer, 'shenbing_sale_set_favor', sid, 1,
                                       {'hostnum': self.config.server_id}, back='rpc_shenbing_sale')
        self.assertEqual((code, info['_favor_add']['No']), (0, no))
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(peer.props['shenbing_sale_data']['favors_id'], [info['sale_id']])
        state = self.snapshot(player)
        self.assertEqual(state[artifact.WORN]['dragon_diamonds_info'][1]['d_id'], stone.decode())
        self.assertNotIn(stone.decode(), state[artifact.DIAMONDS])

    async def test_s3_worn_gear_refinement_books_meridians_and_armory(self):
        peer, role = await self.new_peer(0, level=100, school=1)
        keys = []

        def materials(state):
            state['base'].update(gold=10000000, silver=1000000)
            for number in (101172, 103107):
                keys.append(equipment.grant(state, self.tw, number))
            for bag, number in ((diamonds.DiamondItems, 303002), (jingmai.JingmaiBag, 301705),
                                (secret_book.SecretBookBag, 320001)):
                bag.load(self.tw).grant(state, number, 1)

        await self.edit(role, materials)
        weapon, armor = keys
        for key in keys:
            self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', key, back='rpc_stuff_operation_back'),
                             [3, 0, {}])
        for number, count in ((302001, 1), (304001, 6), (305001, 1), (304003, 2),
                              (310002, 100), (322002, 1)):
            await self.grant(role, number, count)
        gem = await self.grant(role, 3165003)

        async def operate(name, *args):
            return await self.rpc(peer, name, *args, back=name + '_back')

        self.assertEqual(await operate('rpc_enhance_equip', weapon, 302001, 1), [112026, 0, 0])
        self.assertEqual(await operate('rpc_refine_equip', weapon, 1, -1, [], 0), [112026, 0])
        self.assertEqual(await operate('rpc_confirm_refine', weapon, 1, 0), [112026, 0])
        self.assertEqual(await operate('rpc_refine_enhance_equip', weapon, 304003), [112026, 0])
        self.assertEqual((await operate('rpc_take_on_diamond', weapon, 1, 303002))[:2], [112026, 112026])
        self.assertEqual(await operate('rpc_equip_mingzhui_unlock_slot', armor), [112026])
        self.assertEqual(await operate('rpc_equip_mingzhui_take_on', armor, gem), [112026])
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_activate', 320001,
                                        back='rpc_secret_book_operation_back'), [1, 30101, {}])
        self.assertEqual(await self.rpc(peer, 'rpc_jm_unlock', 1, 1001, back='rpc_jm_unlock'), [0, [1, 1001]])
        equip_plan = {k: dict(refine_plan=0, teji_no=v.get('passive_skill', -1))
                      for k, v in self.snapshot(role)[WORN].items()}
        plan = dict(potential_no=0, secret_plan_no=1, equip_plan=equip_plan, dragon_diamond_plan={})
        for slot, code in ((1, 181222), (0, 0)):
            reply = await self.rpc(peer, 'numerical_plan_set_attr', 1, dict(plan, diamond_fangan_no=slot), back='rpc_numerical_plan_back')
            self.assertEqual(reply[1], code)
        for lv, code in ((119, self.tw.get('bingqiku', 1)['unopen_level_text']), (120, zp.B_CLOSED)):
            await self.level(role, lv)
            self.assertEqual((await self.rpc(peer, 'rpc_bqk_canwu', [], back='rpc_bqk_back'))[1], code)
        await self.restart()
        peer, role = await self.resume(0)
        state = self.snapshot(role)
        self.assertEqual(state[WORN][weapon]['diamond_info'], {1: 303002})
        self.assertEqual(state[WORN][weapon]['refine_enhance_level'], 1)
        self.assertEqual(state[WORN][armor]['mingzhui_slot'], 3165003)
        self.assertEqual(state[jingmai.DATA][1]['points'][1001]['is_active'], 1)
        self.assertEqual(peer.props['numerical_plan'][1]['diamond_fangan_no'], 0)

    async def test_s3_zongpai_decipher_replay_and_breakthrough(self):
        from hjyy.services import tasks
        from tests.unit.test_p9b_zongpai_cap129 import advance, paths
        peer, player = await self.new_peer(0, level=69, school=1)

        def unlock(state):
            for i in zp.WUXUE_SLOTS:
                skills = state['skills']
                skills[skills['slot'][i]]['_level'] = 69
            self.world.normal_items.grant(state, 395003, 2)

        await self.edit(player, unlock)
        await peer.call(school.JOIN)
        await peer.wait_for(lambda: 28061 in tasks._active(self.snapshot(player)['tasks_data']))
        branch = next(p for p in paths(1, zp.ZONG) if p[-1][0] == 28073)
        await self.edit(player, lambda s: self.assertTrue(advance(s, branch)))
        self.assertEqual(await self.rpc(peer, school.DECIPHER, [115], back=school.DECIPHER), [0, []])
        await self.level(player, 129)
        before = self.snapshot(player)
        self.assertEqual(await self.rpc(peer, school.DECIPHER, [115], back=school.DECIPHER), [zp.DECIPHERED, []])
        event, = await self.rpc(peer, school.UPGRADE, 115, -1, back='rpc_zongpai_client_back')
        self.assertEqual(event['e_c'], 107220)
        self.assertEqual(self.snapshot(player), before)
        _, player = await self.reconnect(peer, player)
        self.assertEqual(self.snapshot(player)['zongpai'], before['zongpai'])

    async def test_s3_gem_transfer_updates_only_the_active_plan(self):
        # pick_stuff:252–273, avatar/diamond_fangan:26–36,55–62.
        from tests.integration import test_dungeon_coop as coop
        from hjyy.sync.equipment import BAG
        peer, role = await self.new_peer(0, level=109)
        keys = []

        def fixture(s):
            keys.extend(equipment.grant(s, self.tw, 101172) for _ in range(2))
            diamonds.DiamondItems.load(self.tw).grant(s, 303002, 1)
            s['diamond_fangan']['current_fangan'] = 1

        await self.edit(role, fixture)
        src, dst = keys
        self.assertEqual(await self.rpc(peer, 'rpc_equip_stuff', dst, back='rpc_stuff_operation_back'),
                         [3, 0, {}])
        self.assertEqual((await self.rpc(peer, 'rpc_take_on_diamond', src, 1, 303002,
                                         back='rpc_take_on_diamond_back'))[:2], [112026, 112026])
        coop.IDX_MAP.update(self.server.gaps.names)
        for callback, code in ((1, 112026), (2, 112027)):
            await self.keyword_call(peer, 'rpc_transfer_diamond_equip', src, dst, {}, callback_id=callback)
            self.assertEqual(await self.read_event(peer, 'rpc_helper_from_server'), [callback, {'err': code}])
        peer, role = await self.reconnect(peer, role)
        self.assertNotIn('diamond_info', self.snapshot(role)[BAG][src])
        self.assertEqual(peer.props[WORN][dst]['diamond_info'], {1: 303002})
        slot = self.tw.get('equips', 101172)['subtype']
        row = self.tw.get('stuff_items', 303002)
        self.assertEqual(peer.props['diamond_fangan'][1][slot][1],
                         dict(diamond_type=row['gem_prop'], diamond_level=row['gem_level']))
