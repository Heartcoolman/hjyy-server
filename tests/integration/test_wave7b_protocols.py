"""TW 63.1.1.79 server-only draft. Disposable SQLite, loopback TCP/Protobuf."""
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import equipment, item_routing, lunjian_battle, p10_fuben_shop as market
from hjyy.services.task_items import NORMAL_BAG, item_entries
from tests.integration import test_dungeon_coop as coop, test_wave3b_pvp
from tests.integration.lv129_support import Loopback


class Protocols(Loopback):
    swing = test_wave3b_pvp.Battles.swing
    exchange = test_wave3b_pvp.Battles.exchange

    async def test_live_duel_does_not_invent_a_four_team_bracket_or_settle_the_match(self):
        peer, _, other, _, battle = await test_wave3b_pvp.Battles.open_duel(self, 45)
        coop.IDX_MAP[calculate_rpc_index('arena_do_event')] = 'arena_do_event'
        await peer.call('arena_get_result')
        response, = await peer.wait_rpc('arena_do_event', lambda v: v[0]['event'] == 16)
        self.assertEqual(response, dict(event=16, errcode=1, data={}))
        self.assertEqual(battle.state, lunjian_battle.FIGHTING)
        self.assertIsNone(battle.winner)
        await peer.call('arena_battle_end')
        await other.wait_for(lambda: battle.state == lunjian_battle.SETTLED)
        for client, position in ((peer, 1), (other, 0)):
            result, = await self.rpc(client, 'rpc_get_rank_by_key', 'arena', client.raw.entity.id,
                                     back='rpc_get_rank_by_key_back')
            self.assertEqual((result['rank_name'], result['rank']), (b'arena', position))

    async def test_guide_initial_request_satisfies_both_retry_guards_at_low_level(self):
        peer, _ = await self.new_peer(0, level=1)
        for mode, expected in (('zongshi', [2042, 2070, 2092, 2082]), ('juejing', [2084])):
            method = f'rpc_instance_get_{mode}_inst_no'
            ids, = await self.rpc(peer, method, back=method + '_back')
            # InstanceGuideMain.mode_valid:638,644 tests truth before it
            # schedules the next 0.1 s retry. The simulator has no GUI timer.
            self.assertTrue(ids)
            self.assertEqual(ids, expected)
        self.assertFalse(self.mgr.instances)

    async def test_homeland_refused_then_ordinary_invite_over_same_connection(self):
        a, _ = await self.new_peer(0)
        b, _ = await self.new_peer(1)
        host, pid = self.config.server_id, b.raw.entity.id
        await a.call('team_create', 5)
        await a.wait_rpc('team_event', lambda x: x[:2] == [6, 1])
        await a.call('team_invite', pid, host, 'homeland_xiayuan')
        self.assertEqual(await a.wait_rpc('team_event', lambda x: x[0] == 1001), [1001, 21, {}])
        self.assertFalse(self.world.teams.invitations)
        await a.call('team_invite', pid, host)
        self.assertEqual(await a.wait_rpc('team_event', lambda x: x[0] == 1001),
                         [1001, 1, dict(to_pid=pid)])
        invite = await b.wait_rpc('team_event', lambda x: x[0] == 3001)
        self.assertEqual(invite[2]['invite']['pid'], a.raw.entity.id)

    async def test_common_shop_order_and_paid_market_separation(self):
        peer, role = await self.new_peer(0, level=129)
        offer = self.tw.get('collection_shop_items', 1)
        buy = 'rpc_shop_buy_ex'
        first = await self.rpc(peer, buy, 13, [1, 1], back='rpc_shop_buy')
        self.assertNotEqual(first[0], 0)
        self.assertEqual(first[1:], [13, []])
        await self.grant(role, offer['currency_no'], offer['price'])
        self.assertEqual(await self.rpc(peer, buy, 13, [1, 1], back='rpc_shop_buy'), [0, 13, [[1, 1]]])
        self.assertEqual(self.item_count(role, offer['stuff_no']), offer['stuff_num'])
        self.assertEqual(self.item_count(role, offer['currency_no']), 0)
        cfg = self.tw.get('fuben_shops_common', 1)
        wallet = market.WALLETS[cfg['bm_coin']]
        price = self.tw.get('fuben_shops_items', 41)['price']
        await self.edit(role, lambda d: d['base'].update({wallet: cfg['bm_cost'] + price}))
        before = self.base(role)
        for _ in range(2):
            reply = await self.rpc(peer, 'rpc_shop_try_refresh', 16, back='rpc_shop_refresh')
            self.assertEqual(reply, [0, 16, []])
        self.assertEqual(self.base(role)[wallet], before[wallet])
        self.assertEqual(self.base(role)['fuben_market'], before['fuben_market'])
        bad = await self.rpc(peer, 'rpc_shop_try_refresh', 20, back='rpc_shop_refresh')
        self.assertNotEqual(bad[0], 0)
        self.assertEqual(bad[1:], [20, []])
        self.assertEqual(await self.rpc(peer, buy, 16, [41, 1], back='rpc_shop_buy'), [0, 16, [[41, 1]]])
        self.assertEqual(self.base(role)[wallet], cfg['bm_cost'])
        paid = await self.rpc(peer, 'rpc_fuben_shop_try_refresh', back='fuben_shop_rpc_back')
        self.assertEqual(paid, [b'try_refresh', 0, []])
        self.assertEqual(self.base(role)[wallet], 0)
        self.assertEqual(len(self.base(role)['fuben_market']), cfg['bm_stuff_num'])

    async def test_frozen_furniture_and_limited_box_leave_inventory_and_wallet_intact(self):
        peer, role = await self.new_peer(0, level=109)
        key = await self.grant(role, self.tw.get('gadget_no2stuff', 1)['no'])
        self.assertIn(key, self.snapshot(role)['homeworld_stuffs_data'])
        offer = self.tw.get('tlshop_items', 20004)
        self.assertEqual((offer['stuff_no'], offer['real_price']), (500669, 1080))
        await self.edit(role, lambda d: d['base'].update(diamond=1080, free_diamond=0))
        self.assertEqual(await self.rpc(peer, 'rpc_tlshop_open', '20004', back='rpc_tlshop_refresh'), [])
        before = self.snapshot(role)
        method = 'rpc_gadget_trans_from_stuff'
        self.assertEqual(await self.rpc(peer, method, key, 1, back=method), [168038, []])
        self.assertEqual(await self.rpc(peer, method, key, 2, back=method), [3, []])
        code, items = await self.rpc(peer, 'rpc_tlshop_buy', '20004', 1, back='rpc_tlshop_buy')
        self.assertNotEqual(code, 0)
        self.assertFalse(items)
        self.assertEqual(self.snapshot(role), before)

    async def test_sparse_recipe_read_only_eligibility_then_exact_cost_once(self):
        peer, role = await self.new_peer(0, level=109)
        back = 'rpc_stuff_operation_back'
        recipe = self.tw.get('com_formula', 10001)
        scroll = self.tw.get('recipe_to_stuff_no', recipe['id'])['stuff_no']
        key = await self.grant(role, scroll, 2)
        use = await self.rpc(peer, 'rpc_use_stuff', key, back=back)
        self.assertEqual(use, [1, 0, {'No': scroll}])
        costs = [(n, c) for n, c in zip(recipe['stuff_id_list'], recipe['stuff_num_list'], strict=True) if c]
        self.assertEqual(len(costs), 4)
        await self.edit(role, lambda d: item_routing.grant_stacks(d, self.tw, costs, bind=1))
        before = self.snapshot(role)
        version = role.actor.properties.revision
        one, two = 'rpc_onekey_formula_synthetic_one', 'rpc_onekey_formula_synthetic_two'
        for _ in range(2):
            action, code, extra = await self.rpc(peer, one, key, back=back)
            self.assertEqual((action, code, extra['formula_id']), (15, 0, 10001))
            self.assertTrue(extra['interact_id'])
        self.assertEqual(role.actor.properties.revision, version)
        self.assertEqual(self.snapshot(role), before)
        bad = await self.rpc(peer, two, 28, 10001, '-1', back=back)
        self.assertEqual(bad[0], 13)
        self.assertNotEqual(bad[1], 0)
        self.assertEqual(self.snapshot(role), before)
        self.assertEqual(await self.rpc(peer, two, 27, extra['formula_id'], extra['interact_id'], back=back),
                         [13, 0, dict(No=recipe['stuff_no'], formula_id=10001)])
        after = self.snapshot(role)
        self.assertEqual(after[NORMAL_BAG], before[NORMAL_BAG])
        self.assertTrue(all(self.item_count(role, no) == 0 for no, _ in costs))
        outputs = [v for _, v in item_entries(after['homeworld_stuffs_data']) if v['No'] == recipe['stuff_no']]
        self.assertEqual([(v['wrap_count'], v['bind']) for v in outputs], [(1, 1)])
        again = await self.rpc(peer, two, 27, 10001, '-1', back=back)
        self.assertNotEqual(again[1], 0)
        self.assertEqual(self.snapshot(role), after)

    async def test_mentor_selected_instance_rank_and_unlisted_team_or_damijing(self):
        peer, role = await self.new_peer(0, level=109)
        effect = self.tw.get('mentor_chuangong_effect', 1)['stuff_num'][0]
        await self.grant(role, effect, 2)
        keys = [k for k, v in item_entries(self.snapshot(role)[NORMAL_BAG]) if v['No'] == effect]
        self.assertEqual(len(keys), 2)
        method = 'mentor_unlock_chuangong_effect'
        back = 'mentor_show_errcode_tip'
        ack = 'mentor_equip_chuangong_effect_back'
        coop.IDX_MAP[calculate_rpc_index(ack)] = ack
        self.assertEqual(await self.rpc(peer, method, keys[1], back=back), [107069])
        self.assertEqual(peer.take(ack), [[]])
        saved = self.snapshot(role)
        self.assertEqual(saved['mentor']['unlock_effects'], {1: 1})
        self.assertIn(keys[0], saved[NORMAL_BAG])
        self.assertNotIn(keys[1], saved[NORMAL_BAG])
        self.assertEqual(await self.rpc(peer, method, keys[1], back=back), [107064])
        self.assertEqual(await self.rpc(peer, method, keys[0], back=back), [107066])
        self.assertEqual(self.snapshot(role), saved)
        method = 'rpc_get_rank_by_key'
        for board, target, expected in (('wei_total', peer.raw.entity.id, 0),
                                        ('jpjy_audition', b'', -1),
                                        ('damijing_school1', peer.raw.entity.id, -1)):
            data, = await self.rpc(peer, method, board, target, back=method + '_back')
            self.assertEqual((data['rank_name'], data['rank']), (board.encode(), expected))

    async def test_eight_panel_requests_are_owner_only_and_do_not_mutate(self):
        peer, role = await self.new_peer(0, level=109)
        other, _ = await self.new_peer(1)
        await self.edit(role, lambda d: equipment.grant(d, self.tw, 1011106))
        before = self.snapshot(role)
        unknown = self.server.counters['unknown_rpc']
        cases = (
            ('get_tianji_equips', (), 'rpc_get_tianji_equips_back', [{1011106: 1}]),
            ('arena_get_result', (), 'arena_do_event', [dict(event=16, errcode=6, data={})]),
            ('rpc_mobile_binding_get_binding_status', (), 'rpc_mobile_binding_event',
             [dict(event=1, errcode=0, data=dict(status=0, mobile_num=b''))]),
            ('rpc_get_self_skill_detail', (0, b''), 'rpc_get_self_skill_detail', [{}]),
            ('rpc_shangzong_animation_play', (), 'rpc_notice_pop', [109097, []]),
            *((n, (), n + '_back', [109097, b'', {}]) for n in (
                'rpc_wumen_get_init_attach', 'rpc_get_shangzong_num', 'rpc_wumen_get_cleaning_attach')),
        )
        for name, args, back, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(await self.rpc(peer, name, *args, back=back), expected)
        self.assertEqual(self.snapshot(role), before)
        self.assertEqual(self.server.counters['unknown_rpc'], unknown)
        self.assertEqual(await self.rpc(other, 'get_tianji_equips', back='rpc_get_tianji_equips_back'), [{}])

    async def test_disabled_buttons_reply_without_payment_or_unknown_rpc(self):
        peer, role = await self.new_peer(0, level=129)
        key = await self.grant(role, 301012, 10)  # single_treasure_low_multi[301012]
        before = self.snapshot(role)
        unknown = self.server.counters['unknown_rpc']
        cases = (
            ('rpc_jm_enhance_attr', (1, 1001, [301705]), 'rpc_jm_enhance_attr', [118592, {}]),
            ('rpc_jm_enhance_attr_confirm', (1, 1001), 'rpc_jm_enhance_attr_confirm', [118592, {}]),
            ('rpc_confirm_cuifeng', (key, 1), 'rpc_confirm_cuifeng_back', [112027, 127104, 1]),
            ('rpc_equip_mold_lock', (key, 1), 'rpc_on_equip_mold_lock', [181323, key.encode(), 1]),
            ('rpc_equip_mold_take_off', (key,), 'rpc_on_equip_mold_take_off', [181323, key.encode()]),
            ('rpc_equip_mold_enhance', (key, []), 'rpc_stuff_operation_back', [23, 181323, {}]),
            ('rpc_couple_jump_set_auto_forbid', (1,), 'rpc_notice_pop', [109097, []]),
            ('rpc_set_zongshi_mutex_spaceno', (1, 2087), 'rpc_set_zongshi_mutex_spaceno_back', [109097]),
            ('rpc_cancel_zongshi_mutex_spaceno', (1,), 'rpc_cancel_zongshi_mutex_spaceno_back', [109097]),
            ('rpc_competition_recommend', (b'',), 'rpc_competition_recommend_back', [109097, []]),
            ('treasure_single_low_multi_use', (301012, 10), 'treasure_single_event',
             [b'treasure_single_multi_use', 109097, {}]),
        )
        for name, args, back, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(await self.rpc(peer, name, *args, back=back), expected)
        actions = {1: 'level_up', 2: 'enhance', 3: 'refine', 4: 'confirm_refine', 5: 'activate',
                   6: 'switch_skill', 7: 'equip', 8: 'unequip', 9: 'skill_level_up', 10: 'skill_level_revert',
                   12: 'get_benefit_event_reward', 13: 'get_npc_pos_index', 15: 'gouxuan_activate',
                   16: 'gouxuan_level_up', 17: 'gouxuan_enhance', 18: 'gouxuan_zhixi_refresh',
                   19: 'change_school_prop'}
        for event, suffix in actions.items():
            name = 'rpc_formation_' + suffix
            with self.subTest(name=name):
                args = {3: (1, 1, 0, 1), 4: (1, 1, 1), 6: (1, 1), 13: (), 18: ()}.get(event, (1,))
                self.assertEqual(await self.rpc(peer, name, *args, back='rpc_formation_operation_back'),
                                 [event, 121669 if event == 9 else 121706, {}])
        self.assertEqual(await peer.wait_rpc('rpc_notice_pop'), [109097, []])
        self.assertEqual(self.snapshot(role), before)
        self.assertEqual(self.server.counters['unknown_rpc'], unknown)
