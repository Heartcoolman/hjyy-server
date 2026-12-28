"""TW 63.1.1.79 server-only draft. Loopback Gate and disposable SQLite cold starts."""
import asyncio
from datetime import datetime, timedelta
from random import Random
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b1_bag_daily as daily, consumables, day_play, diamonds, equipment
from hjyy.services import equip_growth, equip_upgrade, p8_renwuzhi as rw, stacks, trade
from hjyy.services.item_routing import destination
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.storage import trade as store
from hjyy.sync.equipment import BAG
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.unit.test_wave8c_asset_protection import SWEEPS, VOUCHERS

BACK = 'rpc_stuff_operation_back'
DRAW = 'rpc_renwuzhi_draw_once'
RESULT = 'rpc_persona_drawcard_draw'


class Protection(Loopback):
    async def batch(self, peer, keys, counts):
        return (await self.rpc(peer, 'rpc_use_multi_stuffs', keys, counts, back=BACK))[1]

    async def repeat(self, peer, role, name, *args, back):
        # Dispatch the same decoded Gate frame again. Sending a second TCP
        # packet is a distinct order with a new server-side frame number.
        decoded, _ = decode_args(encode_args(args))
        await self.routes.by_name[name].handler(role.session, name, decoded)
        return await self.read_event(peer, back)

    async def test_socketed_equipment_and_hidden_binding_survive_restart(self):
        peer, role = await self.new_peer(0, school=1, level=109)
        ids = []

        def grant(s):
            ids.extend(equipment.grant(s, self.tw, n) for n in (101101, 103107, 101001))
            s[BAG][ids[1]]['mingzhui_slot'] = 3165003
            self.world.normal_items.grant(s, 303002, 1, bind=1)

        await self.edit(role, grant)
        sword, jade, plain = ids
        add = 'rpc_take_on_diamond'
        self.assertEqual((await self.rpc(peer, add, sword, 1, 303002, back=add+'_back'))[0], 112026)
        self.assertNotIn('_diamond_bind', peer.props[BAG][sword])
        before = self.snapshot(role)[BAG]
        notice = 'rpc_notice_pop'
        coop.IDX_MAP[calculate_rpc_index(notice)] = notice
        for key in (sword, jade):
            answer = await self.rpc(peer, 'rpc_decompose_stuff', key, 1, 0, back=BACK)
            self.assertEqual(answer[:2], [4, 105082])
            self.assertEqual((await self.read_event(peer, notice))[0], 152216)
        result = await self.rpc(peer, 'rpc_decompose_multi_stuffs', [plain, jade], back=BACK)
        self.assertEqual(result[:2], [18, 105082])
        self.assertEqual(self.snapshot(role)[BAG], before)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[BAG], before)
        self.assertNotIn('_diamond_bind', peer.props[BAG][sword])
        take = 'rpc_take_off_diamond'
        self.assertEqual((await self.rpc(peer, take, sword, 1, back=take+'_back'))[0], 112026)
        (_, entry), = item_entries(self.snapshot(role)[diamonds.BAG])
        self.assertEqual((entry['No'], entry['bind'], entry['wrap_count']), (303002, 1, 1))
        self.assertEqual((await self.rpc(peer, 'rpc_decompose_stuff', sword, 1, 0, back=BACK))[1], 0)

    async def test_enhance_receipt_and_inheritance_guards(self):
        peer, role = await self.new_peer(0, school=1, level=109)
        keys = []

        def prepare(s):
            s['base']['gold'] = 1_000_000
            keys.extend(equipment.grant(s, self.tw, n) for n in (101113, 101114, 100155))
            self.world.normal_items.grant(s, 302001, 4)
            self.world.normal_items.grant(s, 302002, 1)

        await self.edit(role, prepare)
        src, dst, other = keys
        name = 'rpc_enhance_equip'
        for method, args in ((name, (src, 302001, 1)),
                             (name + '_multi', (dst, [[302001, 1], [302002, 1]], 1))):
            first = await self.rpc(peer, method, *args, back=method+'_back')
            self.assertEqual(first, [112026, 0, 0])
            self.assertEqual(await self.repeat(peer, role, method, *args, back=method+'_back'), first)
            conflict = await self.repeat(peer, role, name, src, 302001, 2, back=name+'_back')
            self.assertEqual(conflict, [112027, equip_upgrade.INVALID, 0])
        gold = self.base(role)['gold']
        expected = sum(self.tw.get('stuff_items', n)['enhance_cost'] for n in (302001, 302001, 302002))
        self.assertEqual(gold, 1_000_000 - expected)
        gear = self.snapshot(role)[BAG]
        for target, code in ((dst, equip_growth.INHERIT_EMPTY), (other, equip_growth.INHERIT_SLOT)):
            fail = await self.rpc(peer, 'rpc_inherit_equip', src, target, True, False, False,
                                  [], [], src, back='rpc_inherit_equip_back')
            self.assertEqual(fail[:2], [112027, code])
        await self.restart()
        _, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[BAG], gear)
        self.assertEqual(self.base(role)['gold'], gold)
        self.assertEqual(self.item_count(role, 302001), 2)
        self.assertEqual(self.item_count(role, 302002), 0)

    async def test_signed_books_food_and_cross_stack_limit(self):
        peer, role = await self.new_peer(0, level=109)
        a, b, food, box = [await self.grant(role, n, 3) for n in (509036, 509037, 509058, 508930)]
        cap = self.tw.get('character_attr', 29)['up_limit']
        floor = self.tw.get('character_attr', 17)['down_limit']
        self.assertNotEqual(await self.batch(peer, [a, b], [2, 2]), 0)

        def prepare(s):
            s['character']['character_values'].update({29: cap - 1, 17: floor})
            self.world.normal_items.grant(s, 508930, 1, bind=1)

        await self.edit(role, prepare)
        second, = (k for k, v in item_entries(self.snapshot(role)[NORMAL_BAG])
                   if v['No'] == 508930 and v.get('bind'))
        self.assertEqual(await self.batch(peer, [box, second], [1, 1]), stacks.BAD_COUNT)
        self.assertEqual((await self.rpc(peer, 'rpc_use_stuff', box, back=BACK))[1], 6)
        self.assertEqual(await self.batch(peer, [second], [1]), 6)
        self.assertNotEqual((await self.rpc(peer, 'rpc_use_stuff', b, back=BACK))[1], 0)
        self.assertEqual((await self.rpc(peer, 'rpc_use_stuff_multi', food, 3, back=BACK))[1], 0)
        self.assertNotEqual(await self.batch(peer, [food], [2]), 0)
        await self.restart()
        _, role = await self.resume(0)
        state = self.snapshot(role)
        values = state['character']['character_values']
        self.assertEqual((values[17], values[29]), (floor, cap))
        self.assertEqual([state[NORMAL_BAG][k]['wrap_count'] for k in (a, b, food, box, second)],
                         [3, 3, 2, 3, 1])

    async def test_0500_pill_refresh_and_weekly_sword_box_budget(self):
        peer, role = await self.new_peer(0, level=129)
        pill = await self.grant(role, 500504, 520)
        chest = await self.grant(role, 503705, 24)
        tomorrow = day_play.game_day(self.tw, trade.clock()) + timedelta(days=1)
        boundary = int(datetime.combine(tomorrow, datetime.min.time(), day_play.TZ)
                       .replace(hour=5).timestamp())
        maximum = self.tw.get('player_max_exp', 129)['routine_exp_max_init']
        start = self.tw.level_start(129)

        def yesterday(s):
            s['base']['exp'] = start
            daily.refresh(s, self.tw, boundary - 1)
            s[daily.LOCAL].setdefault('events', {})['today_richang_exp'] = maximum

        await self.edit(role, yesterday)
        with patch.object(consumables, 'time', SimpleNamespace(time=lambda: boundary)):
            self.assertEqual((await self.rpc(peer, 'rpc_use_stuff_multi', pill, 260, back=BACK))[1], 0)
        await self.edit(role, lambda s: daily.refresh(s, self.tw, boundary + 1))
        with patch.object(trade, 'clock', return_value=boundary + 1):
            self.assertNotEqual(await self.batch(peer, [pill], [260]), 0)
        old = self.base(role).get('black_coin', 0)
        self.assertEqual((await self.rpc(peer, 'rpc_use_stuff', chest, back=BACK))[1], 0)
        self.assertEqual(await self.batch(peer, [chest], [22]), 0)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertNotEqual(await self.batch(peer, [chest], [1]), 0)
        self.assertEqual(self.item_count(role, 503705), 1)
        self.assertEqual(self.item_count(role, 500504), 260)
        self.assertEqual(self.base(role)['exp'], start + maximum)
        self.assertEqual(self.snapshot(role)[daily.LOCAL]['events']['today_richang_exp'], maximum)
        self.assertEqual(self.base(role)['black_coin'], old + 23 * 300)
        self.assertEqual(self.base(role)['festival_coins'][1017], 23 * 90)

    async def test_all_voucher_tabs_and_sweep_refusals(self):
        peer, role = await self.new_peer(0, level=129)
        expected = []
        for no in VOUCHERS:
            row = next(r for r in self.tw.rows['npcshop_items'].values()
                       if r.get('currency_type') == no and r['npcshop_np'] != 380)
            target, price = row['prop_equip_no'], row['price']
            await self.grant(role, no, price)
            args = row['npcshop_np'], target, 1, no, price
            event = await self.rpc(peer, 'npcshop_exchange', *args, back='rpc_npcshop')
            self.assertEqual(event[1], 0, (no, event))
            self.assertNotEqual((await self.rpc(peer, 'npcshop_exchange', *args, back='rpc_npcshop'))[1], 0)
            expected.append(day_play.split_bound(target, self.tw))
        for no in SWEEPS:
            key = await self.grant(role, no)
            self.assertEqual(await self.batch(peer, [key], [1]), 6)
            self.assertEqual((await self.rpc(peer, 'rpc_use_stuff', key, back=BACK))[1], 6)
        await self.restart()
        _, role = await self.resume(0)
        state = self.snapshot(role)
        for n, bind in expected:
            bag = state[destination(self.tw, n)]
            self.assertEqual(sum(v['wrap_count'] for _, v in item_entries(bag)
                                 if v['No'] == n and v.get('bind', 0) == bind), 1)
        for n in (*VOUCHERS, *SWEEPS):
            bag = state[destination(self.tw, n)]
            self.assertEqual(sum(v['wrap_count'] for _, v in item_entries(bag) if v['No'] == n),
                             int(n in SWEEPS))

    async def test_peddler_same_frame_charges_one_quote_even_after_sale_ends(self):
        seller_peer, seller = await self.new_peer(0, level=109)
        peer, buyer = await self.new_peer(1, level=109)
        no = 205047
        price = self.tw.get('peddler_items', no)['price']
        await self.edit(seller, lambda s: s['base'].update(gold=price * 10))
        await self.edit(buyer, lambda s: s['base'].update(silver=price * 4))
        key = await self.grant(seller, no, 2)
        now = trade.clock()
        method = 'peddler_batch_buy'
        with patch.object(trade, 'clock', lambda: now):
            _, code, sale = await self.rpc(seller_peer, 'peddler_sell', key, 2, price, {}, back='rpc_peddler')
            self.assertEqual(code, 0)
            now += trade.listing_delay(self.tw, trade.PEDDLER, no) + 1
            line = [seller.session.entity.wire_id, sale['ID'], 1, price]
            order = {no: [line]}
            for count in (1, 2):
                first = await self.rpc(peer, method, order, back='rpc_peddler')
                self.assertEqual(first[2]['results'][0]['errcode'], 0)
                self.assertEqual(await self.repeat(peer, buyer, method, order, back='rpc_peddler'), first)
                changed = {no: [[*line[:2], 2, price]]}
                failed = await self.repeat(peer, buyer, method, changed, back='rpc_peddler')
                self.assertEqual(failed[1], trade.ERR_SEARCH_PARAM)
                self.assertEqual(self.base(buyer)['silver'], price * (4-count))
        await self.restart()
        _, buyer = await self.resume(1)
        self.assertEqual(self.item_count(buyer, no), 2)
        self.assertEqual(self.base(buyer)['silver'], 2 * price)
        history = await self.server.db.chat(store.history, buyer.session.char.id, 'peddler', 'buy')
        self.assertEqual(len(history), 2)

    async def test_paid_draw_lost_before_reply_reuses_card_then_new_click_spends(self):
        peer, role = await self.new_peer(0, level=129)
        pool = self.tw.get('renwuzhi_draw_card', 1)
        tickets = {no: 2 * pool['consume'][0] for no in pool['stuff']}
        cost = sum(self.tw.get('renwuzhi_goods_price', no)['num'] * qty for no, qty in tickets.items())
        await self.edit(role, lambda s: s['base'].update(
            diamond=cost-2, free_diamond=1, festival_coins={2000: 1}))
        event, = await self.rpc(peer, 'rpc_renwuzhi_draw_buy_stuff', True, tickets, 1, back=RESULT)
        self.assertEqual(event['e_c'], 0)
        base = self.base(role)
        self.assertEqual((base['festival_coins'][2000], base['free_diamond'], base['diamond']), (0, 0, 0))
        lost = asyncio.Event()
        send = role.session.reply

        async def disconnect(name, *args):
            if name == RESULT:
                lost.set()
                raise ConnectionError('test: interrupt after SQLite commit')
            await send(name, *args)

        with patch.object(role.session, 'reply', disconnect):
            await peer.call(DRAW, 1, {})
            await asyncio.wait_for(lost.wait(), 5)
        pending = await self.server.db.pending(role.session.char.id)
        receipt, = [r for r in pending if r.operation.startswith('trade.') and DRAW.encode() in r.result]
        _, _, (saved, informs) = store.unpack(receipt.result)
        self.assertEqual(saved['e_c'], 0)
        await self.restart()
        peer, role = await self.resume(0)
        before = self.snapshot(role)
        obtain = 'rpc_renwuzhi_card_obtain_inform'
        coop.IDX_MAP[calculate_rpc_index(obtain)] = obtain
        result, = await self.rpc(peer, DRAW, 1, {}, back=RESULT)
        self.assertEqual(result, saved)
        for cid, no, count, new in informs:
            self.assertEqual(await self.read_event(peer, obtain), [cid.encode(), no, count, new])
        self.assertEqual(self.snapshot(role)[rw.CARDS_ROOT], before[rw.CARDS_ROOT])
        self.assertEqual(self.snapshot(role)[rw.DRAW_ROOT], before[rw.DRAW_ROOT])
        self.assertEqual(await self.repeat(peer, role, DRAW, 1, {}, back=RESULT), [saved])
        self.assertNotIn(receipt, await self.server.db.pending(role.session.char.id))
        self.assertTrue(all(rw._bag_count(self.snapshot(role), n) == pool['consume'][0] for n in tickets))
        result, = await self.rpc(peer, DRAW, 1, {}, back=RESULT)
        self.assertEqual(result['e_c'], 0)
        self.assertTrue(all(rw._bag_count(self.snapshot(role), n) == 0 for n in tickets))

    async def test_card_overflow_cannot_erase_source(self):
        peer, role = await self.new_peer(0, level=129)
        ids = []
        mode = self.tw.get('renwuzhi_card_enhance', 1)
        curve = self.tw.get('renwuzhi_card_enhance_exp', mode['enhance_exp_mode'])
        limit = mode['enhance_limit']
        maximum = sum(curve[f'exp_{i}'] for i in range(1, limit + 1))

        def prepare(s):
            obtained = []
            rw.obtain_cards(s, self.tw, {10011: 1, 10012: 1}, Random(1), obtained)
            ids.extend(v[0] for v in obtained)
            s[rw.CARDS_ROOT][ids[0]].update(power=maximum-1, enhance_level=limit-1)
            s[rw.CARDS_ROOT][ids[1]].update(power=curve['exp_1'], enhance_level=1)

        await self.edit(role, prepare)
        before = self.snapshot(role)[rw.CARDS_ROOT]
        name = 'rpc_renwuzhi_card_inherit'
        self.assertEqual(await self.rpc(peer, name, *ids, back=name+'_back'), [rw.ERR_INHERIT_TO_FULL_ENHANCE])
        await self.restart()
        _, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)[rw.CARDS_ROOT], before)
