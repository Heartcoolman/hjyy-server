"""TW 63.1.1.79 server-only draft. Loopback TCP, disposable SQLite and cold restart."""
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import diamonds, equipment, level_cap, mail, p10_shenbing, p8_renwuzhi as rw, trade
from hjyy.services import zongmen_buildings, zongmen_tasks
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.storage import emails as mail_store, guild
from hjyy.sync.b1_bag_daily import LOCAL
from hjyy.sync.equipment import BAG
from hjyy.sync.welfare import GREEN_HAND, LOGIN
from hjyy.sync.zongmen import OBJ
from hjyy.sync.zongmen_draw import DRAW
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback

BACK = 'rpc_stuff_operation_back'


class Inventory(Loopback):
    async def use(self, peer, key, count=None):
        if count is None:
            return (await self.rpc(peer, 'rpc_use_stuff', key, back=BACK))[1]
        return (await self.rpc(peer, 'rpc_use_stuff_multi', key, count, back=BACK))[1]

    async def batch(self, peer, keys, counts):
        return (await self.rpc(peer, 'rpc_use_multi_stuffs', keys, counts, back=BACK))[1]

    async def test_both_exp_limits_and_zero_value_mail_survive_restart(self):
        peer, role = await self.new_peer(0, level=109)
        key = await self.grant(role, 500504, 10)
        maximum = self.tw.get('player_max_exp', 109)['routine_exp_max_init']
        await self.edit(role, lambda s: s[LOCAL].setdefault('events', {}).update(
            today_richang_exp=maximum - 10000))
        old = self.base(role)['exp']
        self.assertEqual(await self.use(peer, key, 10), 0)
        self.assertEqual(self.base(role)['exp'], old + 10000)
        self.assertNotEqual(await self.batch(peer, [key], [9]), 0)
        self.assertEqual(self.item_count(role, 500504), 9)
        ceiling = level_cap.exp_ceiling(self.tw, 129)

        def near_limit(state):
            state['base'].update(level=129, exp=ceiling - 10001)
            state[LOCAL]['events']['today_richang_exp'] = 0
            self.world.normal_items.grant(state, 500504, 3, bind=1)

        await self.edit(role, near_limit)
        second, = [k for k, v in item_entries(self.snapshot(role)[NORMAL_BAG])
                   if v['No'] == 500504 and k != key]
        self.assertEqual(await self.batch(peer, [key, second], [1, 3]), 0)
        self.assertEqual(self.base(role)['exp'], ceiling)
        self.assertEqual(self.snapshot(role)[LOCAL]['events']['today_richang_exp'], 10001)
        self.assertNotEqual(await self.use(peer, key, 1), 0)
        pid = role.session.char.id
        eid = await mail.send_mail(self.server, pid, title='经验', content='经验心丹',
                                   reward={'exp': self.tw.get('rewards', 61530)['exp'][0]})
        result = await self.rpc(peer, 'rpc_email_receive_multi_emails_reward', 3, [eid, eid],
                                back='rpc_email_receive_email_reward_back')
        self.assertEqual(result[0], mail.ERR_EMAIL_RECEIVE_REWARD_FAILED)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.item_count(role, 500504), 10)
        self.assertEqual(self.base(role)['exp'], ceiling)
        row = await self.server.db.chat(mail_store.get_email, pid.hex(), eid)
        self.assertFalse(row['is_claimed'])

    async def test_festival_eligibility_and_combined_ledger(self):
        peer, role = await self.new_peer(0, level=109)
        first = await self.grant(role, 500063)
        other = await self.grant(role, 531702)
        self.assertNotEqual(await self.batch(peer, [first], [1]), 0)
        self.assertNotEqual(await self.batch(peer, [other], [1]), 0)
        engine = self.world.festivals
        now = engine.now()
        await engine.publish('spring', 1, festival_id=1, modes=[1, 3, 4, 6, 7, 8, 9],
                             start_ts=now, end_ts=now + 86400, exchange_until=now + 2 * 86400)
        ordinary = await self.grant(role, 504003)
        self.assertNotEqual(await self.batch(peer, [first, ordinary], [1, 1]), 0)
        await self.edit(role, lambda s: self.world.normal_items.grant(s, 500063, 1, bind=1))
        sources = [k for k, v in item_entries(self.snapshot(role)[NORMAL_BAG]) if v['No'] == 500063]
        self.assertEqual(len(sources), 2)
        self.assertEqual(await self.batch(peer, sources, [1, 1]), 0)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.item_count(role, 500063), 0)
        for no in (504003, 531702):
            self.assertEqual(self.item_count(role, no), 1)
        engine = self.world.festivals
        async with engine.lock:
            (_, ledger), = await engine._ledgers(role.session.char.id, engine.now())
        self.assertEqual(ledger.get('box', 500063), 2)

    async def test_read_equip_custom_and_choose_valid_rewards(self):
        peer, role = await self.new_peer(0, school=6, level=109)
        for no in (830600, 830100, 830243):
            self.assertEqual(await self.use(peer, await self.grant(role, no)), 0)
            await peer.call('rpc_finish_read_book', no)
            await peer.wait_for(lambda: self.snapshot(role)['book_read_got'].get(no), desc='read book')
        coop.IDX_MAP[calculate_rpc_index('chat_do_event')] = 'chat_do_event'
        for no, key in ((3105167, 'touxiang'), (3105039, 'liaotiankuang')):
            self.assertEqual(await self.use(peer, await self.grant(role, no)), 0)
            event, = await self.read_event(peer, 'chat_do_event')
            self.assertEqual(event['data']['stuff_no'], no)
            custom = self.tw.get('chat_custom_stuffs', no)['custom_no']
            event, = await self.rpc(peer, 'chat_use_custom_show', key, custom, back='chat_do_event')
            self.assertEqual((event['event'], event['errcode']), (11, 0))
        key = await self.grant(role, 533524, 10)
        name = 'rpc_use_stuff_multi_by_choose_reward'
        self.assertNotEqual((await self.rpc(peer, name, key, 1, {9: 1}, back=BACK))[1], 0)
        self.assertEqual((await self.rpc(peer, name, key, 9, dict.fromkeys(range(9), 1), back=BACK))[1], 0)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.item_count(role, 533524), 1)
        state = self.snapshot(role)
        for no in (830600, 830100, 830243):
            self.assertTrue(state['book_stuffs_got'][no] and state['book_read_got'][no])
            self.assertNotIn(no, state['book_reward_got'])
        self.assertEqual(state['chat']['custom_show']['touxiang'], 137)
        self.assertEqual(state['chat']['custom_show']['liaotiankuang'], 30)

    async def test_school_card_character_vitality_and_guild_funds(self):
        peer, role = await self.new_peer(0, school=1, level=109)
        await self.edit(role, lambda s: s['base'].update(vitality=0))
        bank = await self.grant(role, 503063, 2)
        before = self.base(role).get('gold', 0)
        self.assertNotEqual(await self.use(peer, bank), 0)
        self.assertEqual(self.base(role).get('gold', 0), before)
        gid = await self.found_guild([role], funds=0)
        self.assertEqual(await self.use(peer, bank), 0)
        self.assertEqual(await self.batch(peer, [bank], [1]), 0)
        for no in (501064, 505334):
            self.assertEqual(await self.use(peer, await self.grant(role, no), 1), 0)
        keys = [await self.grant(role, n) for n in (509030, 509053, 509058, 500079, 507322)]
        self.assertEqual(await self.batch(peer, keys, [1] * len(keys)), 0)
        await self.restart()
        peer, role = await self.resume(0)
        state = self.snapshot(role)
        self.assertEqual(state['base']['vitality'], 300)
        self.assertEqual(state['base']['gold'] - before, 200000)
        self.assertEqual((await self.server.db.chat(guild.assets, gid))[0], 200000)
        self.assertEqual(self.item_count(role, 301601), 1)
        values = state['character']['character_values']
        self.assertEqual([values[n] for n in (5, 28, 29)], [5, 1, 3])
        (_, card), = rw._iter_cards(state[rw.CARDS_ROOT])
        self.assertIn(card['No'], {k for k, _, _ in self.tw.get('rewards', 92400)['random_card']})

    async def test_replayed_draw_keeps_one_result_and_one_debit(self):
        peer, role = await self.new_peer(0, level=109)
        pool = self.tw.get('renwuzhi_draw_card', 1)
        for no in pool['stuff']:
            await self.grant(role, no, pool['consume'][0])
        settle = trade.settle_wallet_locked
        results = []

        async def redeliver(player, name, args, operate):
            # Repeat the same transport frame while the owner lock is held.
            first = await settle(player, name, args, operate)
            second = await settle(player, name, args, operate)
            results.extend((first, second))
            return second

        with patch.object(trade, 'settle_wallet_locked', redeliver):
            reply, = await self.rpc(peer, 'rpc_renwuzhi_draw_once', 1, {},
                                    back='rpc_persona_drawcard_draw')
        self.assertEqual(reply['e_c'], 0)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        await self.restart()
        peer, role = await self.resume(0)
        state = self.snapshot(role)
        for no in pool['stuff']:
            self.assertEqual(rw._bag_count(state, no), 0)
        self.assertEqual(sum(card['namesake'] + 1 for _, card in rw._iter_cards(state[rw.CARDS_ROOT])), 1)

    async def test_refused_weapon_and_stars_then_claim_one_fragment(self):
        peer, role = await self.new_peer(0, school=1, level=109)
        await self.grant(role, 3167001)
        event, = await self.rpc(peer, 'rpc_shenbing_build', 3167001, 1, 0, back='shenbing_do_event')
        self.assertEqual(event['errcode'], 0)
        weapon = event['data']['ID']
        self.assertNotEqual((await self.rpc(peer, 'rpc_decompose_multi_stuffs', [weapon], [1],
                                           back=BACK))[1], 0)
        with patch('hjyy.services.consumables._randint', side_effect=lambda low, high: low):
            self.assertEqual(await self.use(peer, await self.grant(role, 507322, 2), 2), 0)
        (cid, card), = rw._iter_cards(self.snapshot(role)[rw.CARDS_ROOT])
        self.assertEqual(card['namesake'], 1)
        await self.grant(role, 3154104, 20)
        name = 'rpc_renwuzhi_card_enhance'
        self.assertEqual(await self.rpc(peer, name, cid, {3154104: 20}, back=name + '_back'), [129269])
        self.assertEqual(await self.rpc(peer, name, cid, {3154104: 1}, back=name + '_back'), [0])
        name = 'rpc_renwuzhi_card_resolve'
        self.assertEqual(await self.rpc(peer, name, {cid: 1}, back=name + '_back'), [0])
        await self.restart()
        peer, role = await self.resume(0)
        state = self.snapshot(role)
        self.assertIn(weapon.decode() if isinstance(weapon, bytes) else weapon, state[p10_shenbing.BAG])
        self.assertEqual(state[rw.CARDS_ROOT][cid]['namesake'], 0)
        self.assertEqual(rw._bag_count(state, 3154104), 19)
        self.assertEqual(rw._bag_count(state, 3154203), 1)

    async def test_equipment_progress_and_rejected_overbuy(self):
        peer, role = await self.new_peer(0, level=109, school=1)
        row = self.tw.get('equips', 101115)

        def prepare(state):
            state['base']['gold'] = 1000000
            state[LOGIN]['login_days'] = self.tw.get('guider_activity_tab', 7)['days_login']
            equipment.grant(state, self.tw, 101115)
            for no, qty in zip(row['upgrade_material_no'], row['upgrade_material_amount'], strict=True):
                self.world.normal_items.grant(state, no, qty)
            self.world.normal_items.grant(state, 302001, 1)
            diamonds.DiamondItems.load(self.tw).grant(state, 303002, 3)

        await self.edit(role, prepare)
        key, = self.snapshot(role)[BAG].keys() - {'capacity'}
        for name, args in [('rpc_enhance_equip', (key, 302001, 1)),
                           ('rpc_take_on_diamond', (key, 1, 303002)),
                           ('rpc_upgrade_equip', (key,))]:
            result = await self.rpc(peer, name, *args, back=name + '_back')
            self.assertEqual(result[0], 112026, (name, result))
        name = 'rpc_quick_sym_diamond'
        gold = self.base(role)['gold']
        self.assertEqual(await self.rpc(peer, name, 303020, 1, {303002: 1}, {303002: 1},
                                        back=name + '_back'), [112027, 3, {}])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.base(role)['gold'], gold)
        state = self.snapshot(role)
        self.assertEqual(state[BAG][key]['No'], row['upgrade_target_equip_no'])
        for stage, condition in ((1, 4), (1, 5), (7, 49)):
            record = state[GREEN_HAND]['task_stage'][stage]['task'][condition]
            self.assertEqual(record['exec_progress'], 1, condition)

    async def test_sect_full_reward_and_stale_flag_after_restart(self):
        peer, role = await self.new_peer(0, level=64)
        create = 'rpc_zongmen_create_zongmen'
        self.assertEqual((await self.rpc(peer, create, '山水宗', back=create + '_back'))[0], 0)
        event = 'zong_meng_draw_card_do_event'

        async def place(positions):
            return (await self.rpc(peer, 'rpc_zongmen_draw_card_multi', 1, positions, 3171046,
                                   False, 1, back=event))[0]

        async def collect(flag):
            return (await self.rpc(peer, 'rpc_zongmen_draw_card_get_card', 1, [flag], 1, back=event))[0]

        self.assertNotEqual(await place([[1., 2.], [1., 2.]]), 0)
        self.assertEqual(await place([[1., 2.]]), 0)
        self.assertEqual(await collect(1), 0)

        def full(state):
            obj = state[OBJ]
            zongmen_buildings.upgrade(state, self.tw, 6, 1, 0)
            zongmen_buildings.finalize(state, self.tw, 6)
            zongmen_tasks.mark(state, self.tw)
            obj['stock'].update(zongmen_buildings.stock_limits(self.tw, obj))

        await self.edit(role, full)
        before = self.snapshot(role)['tasks_data']
        answer = await self.rpc(peer, 'rpc_batch_try_fetch_zongmen_task_reward', [8], 1, back='rpc_notice_pop')
        self.assertEqual(answer, [103009, []])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)['tasks_data'], before)
        self.assertEqual(await place([[1., 2.]]), 0)
        self.assertNotEqual(await collect(1), 0)
        self.assertIn(2, self.snapshot(role)[DRAW]['season_to_part_id_to_card'][1][1])
        self.assertEqual(await collect(2), 0)

    async def test_peddler_duplicates_and_stale_second_row(self):
        seller_peer, seller = await self.new_peer(0, level=109)
        buyer_peer, buyer = await self.new_peer(1, level=109)
        no = 205047
        price = self.tw.get('peddler_items', no)['price']
        await self.edit(seller, lambda s: s['base'].update(gold=price * 10))
        await self.edit(buyer, lambda s: s['base'].update(silver=price * 3))
        key = await self.grant(seller, no, 3)
        now = trade.clock()
        rows = []
        with patch.object(trade, 'clock', lambda: now):
            for count in (2, 1):
                _, code, data = await self.rpc(seller_peer, 'peddler_sell', key, count, price, {},
                                                back='rpc_peddler')
                self.assertEqual(code, 0, data)
                rows.append([seller.session.entity.wire_id, data['ID'], 1, price])
            now += trade.listing_delay(self.tw, trade.PEDDLER, no) + 1
            first, second = rows
            stale = [*second[:3], price + 1]
            _, _, data = await self.rpc(buyer_peer, 'peddler_batch_buy', {no: [first, stale]},
                                        back='rpc_peddler')
            self.assertTrue(all(r['errcode'] for r in data['results']))
            self.assertEqual(self.base(buyer)['silver'], price * 3)
            _, _, data = await self.rpc(buyer_peer, 'peddler_batch_buy', {no: [first, first, second]},
                                        back='rpc_peddler')
            self.assertEqual([r['errcode'] for r in data['results']], [0, 0])
        await self.restart()
        peer, role = await self.resume(1)
        self.assertEqual(self.item_count(role, no), 2)
        self.assertEqual(self.base(role)['silver'], price)

    async def test_quick_drug_padding_and_map_query(self):
        peer, role = await self.new_peer(0, level=109)
        name = 'rpc_set_quick_drug'
        await self.grant(role, 315000)
        await self.grant(role, 316001)
        self.assertEqual(await self.rpc(peer, name, [315000, 316001, 0], back=name + '_back'), [0, 0])
        self.assertNotEqual((await self.rpc(peer, name, [-1, -1, 315000], back=name + '_back'))[1], 0)
        query = 'rpc_interactcom_get_spaceno_multi'
        key = next(iter(self.tw.rows['components']))
        self.assertEqual((await self.rpc(peer, query, [key], back=query + '_back'))[0], 0)
        await self.restart()
        peer, role = await self.resume(0)
        settings = self.snapshot(role)['player_setting_data']
        self.assertEqual((settings['drug_blood_1'], settings['drug_magic_1']), (315000, 316001))
