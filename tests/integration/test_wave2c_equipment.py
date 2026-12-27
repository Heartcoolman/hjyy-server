"""TW 63.1.1.79 server-only draft. Temporary SQLite characters on real loopback TCP."""
from datetime import datetime, timedelta
from random import Random
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b1_equip_combat as gear, beginner_treasury as treasury
from hjyy.services import chapter_rules as rules, equipment, equip_upgrade
from hjyy.services import consumables, p10_shenbing as artifacts
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.p12_growth_trade import XINDE
from hjyy.sync.equipment import BAG, WORN
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class Equipment(Loopback):
    async def exchange(self, peer, key):
        name, back = 'rpc_exchange_equip_jinwu', 'rpc_helper_from_server'
        self.assertEqual(self.routes.by_index[1521359418], name)
        coop.IDX_MAP[calculate_rpc_index(back)] = back
        await self.keyword_call(peer, name, key, callback_id=1)
        callback, result = await self.read_event(peer, back)
        self.assertEqual(callback, 1)
        return result

    async def test_jinwu_deficit_worn_full_bag_and_retry(self):
        peer, role = await self.new_peer(0, school=1, level=70)
        target, fee, costs = gear.gold_recipe(self.tw, 102103)
        def prepare(data):
            data['base']['gold'] = fee
            equipment.grant(data, self.tw, 102103)
            for no, qty in costs:
                self.world.normal_items.grant(data, no, qty - int(no == costs[-1][0]))
        await self.edit(role, prepare)
        key, = self.snapshot(role)[BAG].keys() - {'capacity'}
        before = self.snapshot(role)
        self.assertEqual(await self.exchange(peer, key), {'r': False, 'err': equip_upgrade.NO_MATERIAL})
        self.assertEqual(self.snapshot(role), before)
        await self.grant(role, costs[-1][0])
        await peer.call('rpc_equip_stuff', key)
        await peer.wait_for(lambda: key in self.snapshot(role)[WORN], desc='wear source')
        worn = self.snapshot(role)
        def fill(data):
            for _ in range(data[BAG]['capacity']):
                equipment.grant(data, self.tw, 102103)
        await self.edit(role, fill)
        full = self.snapshot(role)
        self.assertEqual(await self.exchange(peer, key), {'r': False, 'err': gear.growth.BAG_TOO_FULL})
        self.assertEqual(self.snapshot(role), full)
        # Wearing another item returns the first to the same slot in a full bag.
        replacement = next(k for k in full[BAG] if k != 'capacity')
        await peer.call('rpc_equip_stuff', replacement)
        await peer.wait_for(lambda: key in self.snapshot(role)[BAG], desc='swap weapons')
        result = await self.exchange(peer, key)
        self.assertTrue(result['r'])
        self.assertEqual((result['stuffs'], result['gold']), ({}, 0))
        new = result['equip_id'].decode()
        saved = self.snapshot(role)
        self.assertNotIn(key, saved[BAG])
        self.assertNotIn(key, saved[WORN])
        self.assertNotEqual(new, key)
        self.assertEqual(saved[BAG][new]['No'], target)
        self.assertEqual(saved[BAG][new]['bind'], 1)
        self.assertEqual(saved['base']['gold'], 0)
        self.assertEqual([self.item_count(role, n) for n, _ in costs], [0, 0])
        self.assertEqual(await self.exchange(peer, key), {'r': False, 'err': equip_upgrade.NO_EQUIP})
        self.assertEqual(self.snapshot(role), saved)
        await peer.call('rpc_equip_stuff', new)
        await peer.wait_for(lambda: new in self.snapshot(role)[WORN], desc='wear converted weapon')
        final = self.snapshot(role)
        self.assertGreater(final['attr']['STR'], worn['attr']['STR'])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[WORN], final[WORN])
        self.assertEqual(self.snapshot(role)['attr']['STR'], final['attr']['STR'])
        self.assertNotIn(key, peer.props[BAG])

    async def test_jinwu_real_stage_refund(self):
        peer, role = await self.new_peer(0, school=1, level=70)
        target, fee, costs = gear.gold_recipe(self.tw, 102103)
        stage = self.tw.get('equip_stage', 102)
        refunds = dict(zip(stage['cost_stuff_no_list'], stage['cost_stuff_num_list'], strict=True))
        def prepare(data):
            data['base']['gold'] = fee + stage['cost_coin']
            equipment.grant(data, self.tw, 102103)
            for no, qty in (*costs, *refunds.items()):
                self.world.normal_items.grant(data, no, qty)
        await self.edit(role, prepare)
        key, = self.snapshot(role)[BAG].keys() - {'capacity'}
        await peer.call('rpc_equip_stuff', key)
        await peer.wait_for(lambda: key in self.snapshot(role)[WORN], desc='wear source')
        await self.rpc(peer, 'rpc_upstage_equip', key, back='rpc_upstage_equip_back')
        self.assertEqual(self.snapshot(role)[WORN][key]['stage'], 2)
        result = await self.exchange(peer, key)
        self.assertEqual(result['stuffs'], refunds)
        self.assertEqual(result['gold'], stage['cost_coin'])
        self.assertEqual(self.base(role)['gold'], stage['cost_coin'])
        for no, count in refunds.items():
            self.assertEqual(self.item_count(role, no), count)
        item = self.snapshot(role)[BAG][result['equip_id'].decode()]
        self.assertEqual((item['No'], item['stage']), (target, 1))
        self.assertNotIn(key, self.snapshot(role)[WORN])

    async def shenji_until_last_dialog(self):
        peer, role = await self.new_peer(0, level=108)
        back = 'rpc_beginner_treasury_do_event'
        async def handbook(action):
            return await self.rpc(peer, 'rpc_beginner_treasury_' + action, 27, back=back)
        self.assertEqual((await handbook('fetch_task'))[1], treasury.ERR_NOT_XIN_SHOU_TASK)
        await self.level(role, 109)
        event = 'task_event_from_server'
        coop.IDX_MAP[calculate_rpc_index(event)] = event
        self.assertEqual(await handbook('fetch_task'), [4, 0, {'idx': 27, 'task_no': 31336}])
        first = self.active(role, 31336)
        inserted = await peer.wait_rpc(event, lambda args: args[0] == first.encode())
        self.assertEqual(inserted[1:], [{'task_no': 31336}, 7970002, []])
        premature = await self.rpc(peer, 'finish_task', first, back='finish_task_back')
        self.assertFalse(premature[0])
        self.assertEqual((await handbook('fetch_task'))[1], treasury.ERR_TASK_HAS_BEEN_FETCH)
        self.assertEqual((await handbook('get_reward'))[1], treasury.ERR_NOT_FINISH_TASK)
        for number in range(31336, 31341):
            tid = self.active(role, number)
            row = self.tw.get('tasks', number)
            goal, = rules.requirements(self.tw, row)
            xyz, scene = rules.destination(self.tw, row, goal)
            await self.arrive(peer, role, scene, xyz)
            request = next(k for k, v in rules.REQUESTS.items() if v == goal)
            await self.objective(peer, tid, request, goal)
            if number == 31340:
                return peer, role, tid, handbook
            await self.finish(peer, tid)
            if number == 31338:
                await self.restart()
                peer, role = await self.resume(0)

    async def test_shenji_full_diamond_tab_rolls_back_completion_and_money(self):
        peer, role, tid, handbook = await self.shenji_until_last_dialog()
        slots = self.snapshot(role)[artifacts.DIAMONDS]['capacity']
        await self.grant(role, 3168002, slots * self.tw.get('stuff_items', 3168002)['wraplimit'])
        before = self.snapshot(role)
        reply = await self.rpc(peer, 'finish_task', tid, back='finish_task_back')
        self.assertEqual(reply[:2], [False, 119])
        self.assertEqual(self.snapshot(role), before)
        self.assertEqual((await handbook('get_reward'))[1], treasury.ERR_NOT_FINISH_TASK)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, 31340), tid)
        self.assertNotIn(31340, self.snapshot(role)['tasks_finish_map'])

    async def test_shenji_dialog_event_binding_and_claim(self):
        peer, role, tid, handbook = await self.shenji_until_last_dialog()
        await self.finish(peer, tid)
        self.assertEqual((await handbook('get_reward'))[:2], [1, 0])
        self.assertEqual((await handbook('get_reward'))[1], treasury.ERR_HAS_GET)
        await self.restart()
        peer, role = await self.resume(0)
        state = self.snapshot(role)
        for i in range(31336, 31341):
            self.assertTrue(state['tasks_finish_map'][i])
        self.assertEqual(peer.props['beginner_treasury_reward']['total_token'], 25)
        for root, no, count in [('shenbing_stuffs_data', 3167006, 1), ('dragon_diamond_stuffs_data', 3168001, 3)]:
            item, = [r for _, r in artifacts.entries(state[root]) if r['No'] == no]
            self.assertEqual(item['wrap_count'], count)
            if no == 3168001:
                self.assertEqual(item['bind'], 1)

    async def test_armory_from_gifts_and_zero_iron(self):
        peer, role = await self.new_peer(0, school=2, level=120)
        self.assertEqual(self.base(role).get('weapon_coins', 0), 0)
        self.assertEqual(self.base(role).get('silver', 0), 0)
        self.assertFalse(list(item_entries(self.snapshot(role)[XINDE])))
        async def use(no):
            key = next(k for k, r in item_entries(self.snapshot(role)[NORMAL_BAG]) if r.get('No') == no)
            reply = await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
            self.assertEqual(reply[1], 0, reply)

        # Advance only these two handler clocks. 90 minutes online unlocks
        # gift 5 (6005 -> 501005 -> 5006), three 1000-silver bags in all.
        today = datetime.now(ZoneInfo('Asia/Taipei'))
        monday = (today + timedelta(days=7 - today.weekday())).replace(hour=12, minute=0)
        clock = SimpleNamespace(time=lambda: now)
        for action in ('signin_signin', 'online_gift_fetch'):
            self.enterContext(patch.dict(self.routes.by_name[action].handler.__globals__, time=clock))
        # Fixed random stream through the real weighted item_box pools 140024/140025.
        with patch.object(consumables, 'randint', Random(0).randint):
            for day in range(30):
                now = int((monday + timedelta(days=day)).timestamp())
                if day < 3:
                    event, = await self.rpc(peer, 'signin_signin', back='signin_do_event')
                    self.assertEqual(event['errcode'], 0)
                    gift = await self.rpc(peer, 'online_gift_fetch', 5, back='rpc_online_gift')
                    self.assertEqual(gift[1], 0)
                    await use(501005)
                if day == 2:
                    event, = await self.rpc(peer, 'signin_week_reward', back='signin_do_event')
                    self.assertEqual(event['errcode'], 0)
                for offer in ((1, 2) if day % 3 == 0 else (1,)):
                    result = await self.rpc(peer, 'mall_fetch_gift', offer, back='rpc_mall')
                    self.assertEqual(result[1], 0)
                    await use(self.tw.get('mall_items_gift', offer)['stuff_no'])
                if day >= 2 and self.item_count(role, 301772) >= 8:
                    break
        acquired = self.item_count(role, 301772)
        self.assertGreaterEqual(acquired, 8)
        self.assertEqual(self.base(role)['silver'], 3000)
        for shop, offer, qty in [(0, 261, 10), (2, 24, 3)]:
            purchased = await self.rpc(peer, 'mall_buy', shop, offer, qty, back='rpc_mall')
            self.assertEqual(purchased[1], 0, purchased)
        self.assertEqual(self.base(role)['silver'], 3000 - 1360 - 900)
        async def smith(*args):
            return (await self.rpc(peer, 'npcshop_exchange', 21026, *args, back='rpc_npcshop'))[1]
        self.assertNotEqual(await smith(3113001, 2, 33, 10), 0)
        self.assertEqual(await smith(13113018, 8, 301772, 8), 0)
        def note(no):
            return next(k for k, r in item_entries(self.snapshot(role)[XINDE]) if r.get('No') == no)
        key = note(3113018)
        back = 'rpc_stuff_operation_back'
        sale = await self.rpc(peer, 'rpc_exchange_stuff2money', 1, key, 1, back=back)
        self.assertEqual(sale[:2], [19, 0])
        self.assertEqual(sale[2]['money'], 5)
        self.assertEqual(self.base(role)['weapon_coins'], 5)
        before = self.snapshot(role)
        bulk = 'rpc_multi_exchange_stuff2money'
        self.assertNotEqual((await self.rpc(peer, bulk, 1, {key: 1, note(3113001): 1}, back=back))[1], 0)
        self.assertEqual(self.snapshot(role), before)
        self.assertEqual((await self.rpc(peer, bulk, 1, {key: 1}, back=back))[:2], [19, 0])
        self.assertEqual(self.base(role)['weapon_coins'], 10)
        self.assertEqual(await smith(3113001, 2, 33, 10), 0)
        self.assertEqual(self.base(role)['weapon_coins'], 0)
        for name, args in [('rpc_bqk_unlock_jianpu', (2, 203, 0)), ('rpc_bqk_unlock_point', (2, 203, 1, 203101))]:
            result = await self.rpc(peer, name, *args, back='rpc_bqk_back')
            self.assertEqual(result[1], 0, result)
        self.assertFalse(list(item_entries(self.snapshot(role)[XINDE])))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props['bqk_data'][2][203][1]['point_data'][203101]['unlocked'], 1)
        self.assertEqual(self.base(role)['weapon_coins'], 0)
        self.assertEqual(self.item_count(role, 301772), acquired - 8)

    async def test_local_seller_forge_withdraw_sale_and_taxed_draw(self):
        from hjyy.entities.avatar_members import imp_p10_shenbing as seller_api
        from hjyy.services import trade
        from hjyy.storage import trade as store
        import time

        seller, owner = await self.new_peer(0, level=109)
        buyer, customer = await self.new_peer(1, level=109)
        cfg = self.tw.get('shenbing_shop_config', 1)
        price = cfg['price_min']
        now = int(time.time())
        self.enterContext(patch.object(trade, 'clock', lambda: now))
        back = 'rpc_shenbing_sale'
        coop.IDX_MAP[calculate_rpc_index(back)] = back
        for verb in ('sell', 'unsell', 'draw_money'):
            self.assertNotIn('shenbing_sale_' + verb, self.routes.by_name)
        async def local(verb, *args, code=0):
            await getattr(seller_api, verb)(owner.session, *args)
            event, err, data = await self.read_event(seller, back)
            self.assertEqual((event, err), (verb.encode(), code), data)
            return data

        async def craft(peer, method, *args):
            event, = await self.rpc(peer, method, *args, back='shenbing_do_event')
            self.assertEqual(event['errcode'], 0, event)
            return event['data']

        # Only raw materials and wallets are fixtures. Both final items
        # and all 20 qualifying buyer crafts must pass the workshop RPC.
        book = self.tw.get('dragon_diamond_forge', 1)
        forge = ('rpc_dragon_diamond_build', book['book_id'], book['stone_id'])
        for player, qty in ((owner, 1), (customer, cfg['shop_limit_num'])):
            await self.grant(player, book['book_id'], qty)
            await self.grant(player, book['stone_id'], book['stone_num'] * qty)
        await self.grant(owner, 3168043)
        await self.edit(owner, lambda s: s['base'].update(gold=2 * cfg['tanweifei_lower']))
        await self.edit(customer, lambda s: s['base'].update(diamond=price))
        gem = (await craft(seller, *forge))['ID']
        await local('sell', gem, 1, price, code=150168)
        await craft(seller, 'rpc_dragon_diamond_dianhua', 3168043, gem)
        listing = await local('sell', gem, 1, price)
        await local('unsell', listing['ID'])
        await local('unsell', listing['ID'], code=150127)
        returned, = [k for k, r in artifacts.entries(self.snapshot(owner)[artifacts.DIAMONDS])
                     if r['No'] == listing['No']]
        listing = await local('sell', returned, 1, price)
        self.assertEqual(self.base(owner)['gold'], 0)
        sid = listing['ID']
        async def buy(code):
            result = await self.rpc(buyer, 'shenbing_sale_try_buy', owner.session.entity.wire_id,
                                    self.config.server_id, sid, 1, price, listing['No'], back=back)
            self.assertEqual(result[:2], [b'try_buy', code], result)
        await buy(150087)
        # No natural reputation writer is present in this branch. Check
        # the actual refusal above, then isolate the later eligibility gates.
        await self.edit(customer, lambda s: s[artifacts.REPUTATION].update(score=cfg['honesty_limit']))
        await buy(150196)
        now += cfg['gongshi_time'] * 3600
        await buy(150129)
        for _ in range(cfg['shop_limit_num']):
            await craft(buyer, *forge)
        await self.restart()
        seller, owner = await self.resume(0)
        buyer, customer = await self.resume(1)
        await buy(0)
        self.assertEqual(self.base(customer)['diamond'], 0)
        await buy(150127)
        await local('unsell', sid, code=150127)
        await local('draw_money', sid, code=150132)
        now += cfg['price_get_time'] * 3600
        income = price - price * cfg['rate'] // 1000
        self.assertEqual((await local('draw_money', sid))['money'], income)
        await local('draw_money', sid, code=150127)
        await self.restart()
        seller, owner = await self.resume(0)
        buyer, customer = await self.resume(1)
        self.assertEqual(self.base(owner)['festival_coins'][2000], income)
        acquired = [r for k, r in artifacts.entries(self.snapshot(customer)[artifacts.DIAMONDS])
                    if r.get('ts_sale_lock', 0) > now]
        self.assertEqual([r['No'] for r in acquired], [listing['No']])
        for role, side in ((owner, 'sell'), (customer, 'buy')):
            history = await self.server.db.chat(store.history, role.session.char.id, artifacts.SHOP, side)
            self.assertEqual(len(history), 1)

    async def test_new_book_fair_slots_and_unearned_skills(self):
        from hjyy.services import secret_book
        from hjyy.sync.b1_skills_wuxue import ACU

        peer, role = await self.new_peer(0, level=109)
        result = await self.rpc(peer, 'get_level_gift_bag', 60, back='rpc_get_level_gift')
        self.assertEqual(result[0], 0)
        back = 'rpc_secret_book_operation_back'
        self.assertEqual(await self.rpc(peer, 'rpc_secret_book_activate', 320034, back=back),
                         [1, 30101, {}])
        before = self.snapshot(role)
        key, = secret_book._book_items(before[secret_book.BOOK_ROOT])
        fair = 'rpc_secret_book_fair_lunjian_equip'
        self.assertEqual(await self.rpc(peer, fair, {key: 1}, back=fair + '_back'), [0])
        for invalid in ({320034: 1}, {key: 0}, {key: 6}):
            self.assertNotEqual(await self.rpc(peer, fair, invalid, back=fair + '_back'), [0])
        for name, args in (('rpc_secret_book_swap_book_with_No', (key, 320001)),
                           ('rpc_secret_book_refine', (key,)), ('rpc_secret_book_comfirm_refine', (key,))):
            self.assertNotEqual((await self.rpc(peer, name, *args, back=back))[1], 30101)
        self.assertNotEqual((await self.rpc(peer, 'rpc_anqi_equip', 1, 902001, key, back='anqi_equip'))[0], 0)
        self.assertNotEqual((await self.rpc(peer, 'acupoint_unlock', 1, back='rpc_acupoint'))[1], 0)
        await self.restart()
        peer, role = await self.resume(0)
        after = self.snapshot(role)
        self.assertEqual(after['fair_lunjian']['battle_secret_books'], {key: 1})
        self.assertEqual(after[secret_book.BOOK_ROOT], before[secret_book.BOOK_ROOT])
        self.assertEqual(after[ACU], {})
        self.assertNotIn(ACU, peer.props)

    async def test_protected_routes_cannot_bypass_recipe_or_realm_gate(self):
        from hjyy.services import equip_gems

        peer, role = await self.new_peer(0, level=129)
        before = self.snapshot(role)
        for name, args, code in (
                ('rpc_sym_diamond_protected', (303161, 1, 303141), equip_gems.LEVEL_HIGH),
                ('rpc_quick_sym_diamond_protected', (303161, 1, {303141: 2}, {}), equip_gems.LEVEL_HIGH),
                ('rpc_sym_diamond_protected', (303020, 1, 303002), equip_gems.BAD_RECIPE)):
            back = name.removesuffix('_protected') + '_back'
            self.assertEqual(await self.rpc(peer, name, *args, back=back), [equip_upgrade.FAILED, code, {}])
            self.assertEqual(self.snapshot(role), before)
