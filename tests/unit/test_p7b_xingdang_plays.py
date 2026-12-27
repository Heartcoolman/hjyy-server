"""P7-B 行当专属玩法 and 聚义平冤. server-only draft.

Shares the harness of test_p7b_xingdang_growth: real member handlers, RPC codec,
property schema, SQLite checkpoints and the locked TW 63.1.1.79 rows.
"""
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.entities.avatar_members import imp_xingdang_growth, imp_xingdang_plays
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import assassination, xingdang_growth as growth
from hjyy.services import xingdang_specials as specials, xingshang_yabiao as trade
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync import p7_xingdang as p7
from hjyy.sync.schema import View
from tests.unit.test_p7b_xingdang_growth import (
    Flow, Harness, LIVE, RPCS, TW, character, count, put)

DISHES = 'elite_chef_stuffs_data'


class Contract(unittest.TestCase):
    def test_routes_are_new_and_match_client_calls(self):
        ours = {**imp_xingdang_growth.ROUTES, **imp_xingdang_plays.ROUTES}
        self.assertEqual((len(imp_xingdang_growth.ROUTES), len(imp_xingdang_plays.ROUTES)), (15, 65))
        self.assertEqual(len(ours), 80)
        for name in ('new_identity_confirm_identity', 'identity_get_all_count',
                     'rpc_trader_stock_pull_info'):
            self.assertNotIn(name, ours)
        current = Registry(catalog=RPCS).current
        for module in ('imp_xingdang_growth', 'imp_xingdang_plays'):
            self.assertIn(module, current.modules)
        for name, method in ours.items():
            self.assertEqual(current.by_name[name].arity, method.arity, name)
            self.assertIn('C2S', RPCS.by_name[name].directions, name)


class Play(Flow):
    async def reply(self, game, name, *args):
        sent = await game.call(name, *args)
        self.assertEqual(len(sent), 1, (name, sent, game.gaps))
        return sent[0]

    async def body(self, game, reply, name, *args):
        """The single dict argument of the only reply."""
        got, values = await self.reply(game, name, *args)
        self.assertEqual(got, reply)
        return values[0]


class Hunt(Play):
    async def hunt(self, game, event, name, *args):
        data = await self.body(game, 'assassination_do_event', name, *args)
        self.assertEqual(data['event'], event)
        return data['errcode'], data['data']

    async def test_page_filter_accepts_signed_selector_without_repeated_signs(self):
        game = self.harness(character())
        for raw, expected in (('--1', assassination.ERR_TASK_LEVEL), ('²', assassination.ERR_TASK_LEVEL),
                              (str(assassination.SELF_PUBLISH), assassination.OK)):
            result = await self.hunt(game, assassination.E_GET_TASKS,
                                     'assassination_get_tasks_by_page', [raw], 0, 1)
            self.assertEqual(result[0], expected)

    async def test_accept_finish_and_bee(self):
        game = self.harness(character(gold=1000, yueli=1000))
        put(game.defaults, 323004, 2)
        game.relog()
        code, data = await self.hunt(game, assassination.E_GET_TASKS,
                                     'assassination_get_tasks_by_page', [1], 0, 1)
        self.assertEqual(code, assassination.OK)
        task_id = data['tasks'][0]['task']['ID'].decode()
        code, _ = await self.hunt(game, assassination.E_RELEASE_BEE, 'assassination_release_bee')
        self.assertEqual(code, assassination.ERR_NO_TASK)
        code, data = await self.hunt(game, assassination.E_PICKUP_TASK,
                                     'assassination_pickup_task', '1', task_id, 0)
        self.assertEqual(code, assassination.OK)
        code, _ = await self.hunt(game, assassination.E_PICKUP_TASK,
                                  'assassination_pickup_task', '1', task_id, 0)
        self.assertEqual(code, assassination.ERR_HAS_TASK)
        for expected in (assassination.OK, assassination.ERR_TIME_CD):
            code, _ = await self.hunt(game, assassination.E_RELEASE_BEE,
                                      'assassination_release_bee')
            self.assertEqual(code, expected)
        code, data = await self.hunt(game, assassination.E_UPGRADE_BEE, 'assassination_upgrade_bee')
        self.assertEqual((code, data['bee_skill_level']), (assassination.OK, 2))
        game.relog()
        self.assertEqual(game.state()['assassination']['current_task']['task_id'], task_id)
        code, _ = await self.hunt(game, assassination.E_FINISH_TASK,
                                  'assassination_finish_task', '1', task_id)
        self.assertEqual(code, assassination.OK)
        saved = game.state()
        self.assertEqual(count(saved, 323004), 1)
        self.assertEqual(saved['assassination']['current_task'], {})
        code, data = await self.hunt(game, assassination.E_GET_TASKS,
                                     'assassination_get_tasks_by_page', [1], 0, 1)
        self.assertNotIn(task_id, [row['task']['ID'].decode() for row in data['tasks']])

    async def test_paid_publication_rejected_before_any_debit_or_checkpoint(self):
        # A paid listing used to count as success despite having no settlement path.
        game = self.harness(character(silver=TW.get('assassination_pvp', 1)['most_award']))
        before = game.state()
        for tier, row in TW.rows['assassination_pvp'].items():
            order = dict(task_lv=assassination.PVP_OFFSET + tier, target_id='target-1',
                         award=row['least_award'])
            for _ in range(2):
                self.assertEqual(await self.hunt(game, 5, 'assassination_publish_task', order), (3, {}))
                game.relog()
                self.assertEqual(game.state(), before)
                self.assertEqual(game.player.actor.properties.revision, 0)
                self.assertEqual(await game.chat(assassination.public_orders), {})
        code, _ = await self.hunt(game, assassination.E_ENTER_PVP,
                                  'assassination_enter_pvp', 'target-1')
        self.assertEqual(code, assassination.ERR_NO_TASK)

    async def test_disconnect_and_retry_do_not_reserve_silver(self):
        amount = TW.get('assassination_pvp', 1)['least_award']
        publisher = self.harness(character(silver=amount))
        publisher.session.conn = Mock()
        order = dict(task_lv=20, target_id='target-1', award=amount)
        before = publisher.state()
        with patch.object(publisher.session, 'reply', new=AsyncMock(side_effect=ConnectionError)):
            with self.assertRaises(ConnectionError):
                await publisher.call('assassination_publish_task', order)
        publisher.session.conn.abort.assert_called_once()
        publisher.relog()
        self.assertEqual(await self.hunt(publisher, 5, 'assassination_publish_task', order), (3, {}))
        self.assertEqual(publisher.state(), before)
        self.assertEqual(await publisher.chat(assassination.public_orders), {})

    async def test_legacy_listing_is_read_only_after_restart(self):
        publisher = self.harness(character(silver=3000))
        paid = 'a' * 24
        row = TW.get('assassination_pvp', 1)
        legacy = dict(task_lv=20, target='target-1', price=row['least_award'],
                      ts=publisher.now, money_type=row['money_type'])
        await publisher.server_event('legacy', lambda data: data['assassination'].update(
            published={paid: legacy}))
        publisher.relog()
        before = publisher.state()
        order = dict(task_lv=20, target_id=legacy['target'], award=legacy['price'])
        self.assertEqual(await self.hunt(publisher, 5, 'assassination_publish_task', order), (3, {}))
        self.assertEqual(publisher.state(), before)
        code, data = await self.hunt(publisher, 4, 'assassination_get_tasks_by_page', [-2], 0, 1)
        self.assertEqual((code, data['tasks'][0]['task']['ID']), (1, paid.encode()))
        with patch('tests.unit.test_p7b_xingdang_growth.ENTITY', b'p7b-hang-002'):
            second = Harness(publisher.path, character())
            self.addCleanup(second.db.__exit__)
            code, data = await self.hunt(second, 4, 'assassination_get_tasks_by_page', [20], 0, 1)
            self.assertEqual(code, assassination.OK)
            (visible,) = data['tasks']
            self.assertEqual(visible['task']['ID'], paid.encode())
            self.assertEqual(visible['task']['award'], legacy['price'])
            self.assertEqual(second.state()['assassination']['published'], {})
            before = second.state()
            self.assertEqual(await self.hunt(second, 1, 'assassination_pickup_task', 20, paid, 0), (3, {}))
            self.assertEqual(second.state(), before)
        publisher.relog()
        self.assertEqual(publisher.state()['assassination']['published'], {paid: legacy})
        self.assertEqual(publisher.state()['base']['silver'], 3000)
        isolated = self.harness(character())
        self.assertEqual(await isolated.chat(assassination.public_orders), {})


class Escort(Play):
    async def step(self, game, reply, event, name, *args):
        data = await self.body(game, reply, name, *args)
        self.assertEqual(data['event'], event)
        return data['errcode'], data['data']

    async def test_partial_escort_receipt_cannot_grant_rewards_or_consume_cargo(self):
        game = self.harness(character())
        put(game.defaults, TW.get('yabiao_mache_normal', 1)['need_goods'])
        game.relog()
        await game.call('yabiao_request')
        await game.server_event('legacy', lambda data: data['yabiao']['run'].pop('milestone'))
        game.relog()
        before = game.state()
        for name in ('yabiao_arrive_milestone', 'yabiao_finish_xingshang'):
            self.assertEqual(await game.call(name), [])
            self.assertEqual(game.gaps[-1], (name, 'incomplete_escort_receipt'))
            self.assertEqual(game.state(), before)

    async def test_one_player_can_run_the_special_escort(self):
        game = self.harness(character())
        put(game.defaults, 323009, 2)
        game.relog()

        async def escort(event, name, *args):
            return await self.step(game, 'yabiao_do_event', event, name, *args)

        async def market(event, name, *args):
            return await self.step(game, 'xingshang_do_event', event, name, *args)

        quota = TW.rows['xingshang_advance_config'][1]['guild_money_exchange_quota']
        self.assertEqual((await escort(trade.E_TASK, 'yabiao_request'))[0], trade.YABIAO_OK)
        self.assertEqual(game.state()['base']['yinbing'], quota)
        self.assertEqual((await escort(trade.E_CHANGE_DEST, 'yabiao_change_dest', 1))[0],
                         trade.YABIAO_OK)
        self.assertEqual((await escort(trade.E_ARRIVE_MILESTONE, 'yabiao_arrive_milestone'))[0],
                         trade.YABIAO_OK)
        code, data = await market(trade.E_NPC_INVENTORY, 'xingshang_get_npc_inventory', 1, 1)
        self.assertEqual((code, data['buy_price'][409505]), (trade.OK, 134))
        code, _ = await market(trade.E_BUY_GOODS, 'xingshang_buy_goods', 1, 409505, 10, 1, 1, 0)
        self.assertEqual(code, trade.ERR_PRICE_CHANGED)
        code, data = await market(trade.E_BUY_GOODS, 'xingshang_buy_goods', 1, 409505, 10, 134, 1, 0)
        self.assertEqual((code, data['remain_count'], data['get_count']), (trade.OK, 20, 10))
        game.relog()
        self.assertEqual(game.state()['xingshang']['goods'], {409505: 10})
        self.assertEqual(game.state()['yabiao']['run']['dest'], 1)
        self.assertEqual(game.state()['base']['yinbing'], quota - 1340)
        code, data = await market(trade.E_NPC_INVENTORY, 'xingshang_get_npc_inventory', 1, 1)
        self.assertEqual(data['goods_count'][409505], 20)
        code, data = await escort(trade.E_XINGSHANG_FINISH, 'yabiao_finish_xingshang')
        self.assertEqual(code, trade.ERR_INVENTORY_NOT_EMPTY)
        await escort(trade.E_CHANGE_DEST, 'yabiao_change_dest', 8)
        await escort(trade.E_ARRIVE_MILESTONE, 'yabiao_arrive_milestone')
        game.relog()
        for key in ('²', '1' * 5000):
            code, _ = await market(trade.E_SELL_GOODS, 'xingshang_sell_goods', 8, {key: 10}, 263, 1, 0)
            self.assertEqual(code, trade.ERR_INVALID_ARGS)
            self.assertEqual(game.state()['xingshang']['goods'], {409505: 10})
        code, _ = await market(trade.E_SELL_GOODS, 'xingshang_sell_goods', 8, {409505: 10}, 263, 1,
                               0)
        self.assertEqual(code, trade.OK)
        money = quota - 134 * 10 + 263 * 10
        self.assertEqual(game.state()['base']['yinbing'], money)
        code, data = await escort(trade.E_XINGSHANG_FINISH, 'yabiao_finish_xingshang')
        self.assertEqual((code, data['yinbing']), (trade.YABIAO_OK, money))
        saved = game.state()
        self.assertEqual(saved['day_play']['play_times'][33], 1)
        self.assertEqual((saved['base']['yinbing'], saved['yabiao']['reward_count'],
                          saved['yabiao']['run']), (0, 1, {}))
        self.assertEqual((await escort(trade.E_TASK, 'yabiao_request'))[0],
                         trade.ERR_QUOTA_EXCEED)
        self.assertEqual(count(game.state(), 323009), 1)

    async def test_ordinary_market_and_unknown_rules_are_gaps(self):
        game = self.harness(character())
        before = game.state()
        for name, args, reason in (
                ('xingshang_get_npc_inventory', (1, 0), 'paoshang_price_base_not_loaded'),
                ('xingshang_weibi_npc', (), 'weibi_rules_unknown'),
                ('yabiao_accelerate_vote_ack', (1,), 'accelerate_vote_rules_unknown'),
                ('antique_give_up_dig', (), 'no_other_player_antiques')):
            self.assertEqual(await game.call(name, *args), [])
            self.assertEqual(game.gaps[-1], (name, reason))
        self.assertEqual(game.state(), before)


class Antiques(Play):
    async def antique(self, game, event, name, *args):
        got, values = await self.reply(game, name, *args)
        self.assertEqual((got, values[1]['event']), ('antique_rpc_event', event))
        return values[0], values[1]['data']

    async def test_bury_take_back_hand_in_and_daily_material(self):
        state = character(identity=2)
        put(state, 357016)
        put(state, 357021, slot=2)
        game = self.harness(state)
        code, data = await self.antique(game, specials.E_BURY, 'antique_bury', 357016, 1, '', 0)
        self.assertEqual(code, specials.OK)
        bury_id = data['bury_id'].decode()
        self.assertEqual(count(game.state(), 357016), 0)
        game.relog()
        code, _ = await self.antique(game, specials.E_TRY_TO_GET_BACK, 'antique_try_to_get_back',
                                     bury_id)
        self.assertEqual((code, game.state()['antique']['target_antique']), (specials.OK, bury_id))
        code, _ = await self.antique(game, specials.E_GET_BACK, 'antique_get_back', bury_id)
        self.assertEqual((code, count(game.state(), 357016)), (specials.OK, 1))
        gold = game.state()['base']['gold']
        code, _ = await self.antique(game, specials.E_GET_REWARD,
                                     'antique_hand_antique_get_reward', {357021: 1})
        saved = game.state()
        self.assertEqual((code, count(saved, 357021), count(saved, 506174),
                          saved['base']['gold'] - gold), (specials.OK, 0, 1, 50000))
        for expected in (specials.OK, specials.ERR_ANTIQUE_HAVE_GET_DAILY_MATERIAL):
            data = await self.body(game, 'rpc_antique_dunhuang_do_event',
                                   'antique_dunhuang_get_daily_material')
            self.assertEqual(data['e_c'], expected)

    async def test_appraisal_takes_silver_and_ends_in_a_product(self):
        stuff = TW.rows['mojin_antique_stuff'][3155001]
        total = sum(stuff.get(f'cost{step}', stuff['cost_final']) for step in range(1, 7))
        state = character(identity=2, silver=total)
        item_id = put(state, 3155001)
        game = self.harness(state)

        async def evaluate():
            data = await self.body(game, 'rpc_rob_tomb_do_event', 'rpc_rob_antique_evaluate',
                                   item_id)
            self.assertEqual(data['event'], specials.E_EVAL_ROB_ANTIQUE)
            return data['code'], data['data']

        for step in range(1, 7):
            code, data = await evaluate()
            self.assertEqual((code, data['step']), (specials.OK, step))
        product = data['res_id']
        self.assertIn(product, TW.rows['mojin_antique_s2p'][3155001]['products_no'])
        saved = game.state()
        self.assertEqual((saved['base']['silver'], saved[NORMAL_BAG][item_id]['No']), (0, product))
        game.relog()
        self.assertEqual(game.state()[NORMAL_BAG][item_id]['antique_appraisal']['step'], 6)
        self.assertEqual((await evaluate())[0], specials.ERR_NO_ANTIQUE_STUFF)

    async def test_collection_reward_needs_every_piece_and_pays_once(self):
        game = self.harness(character(identity=2))

        async def obtain():
            data = await self.body(game, 'rpc_rob_tomb_do_event',
                                   'rpc_rob_antique_obtain_collection_reward')
            return data['code']

        self.assertEqual(await obtain(), specials.ERR_COL_RWD_NOT_MATCH)
        wanted = {number: 1 for number, row in TW.rows['mojin_antique_product'].items()
                  if row.get('collection')}
        await game.server_event('collect', lambda s: s['identity'].update(
            grave_antique_collection=wanted))
        self.assertEqual(await obtain(), specials.OK)
        self.assertEqual(await obtain(), specials.ERR_COL_RWD_ALREADY_OBTAIN)


class Chef(Play):
    async def shop(self, game, event, name, *args):
        data = await self.body(game, 'rpc_elite_chef_shop_do_event', name, *args)
        self.assertEqual(data['event'], event)
        return data['e_c'], data['data']

    async def test_list_and_withdraw_a_dish(self):
        state = character(identity=1, silver=1000)
        item_id = put(state, 3158001, bag=DISHES)
        game = self.harness(state)
        price = TW.rows['chef_commerce_shop_goods'][3158001]['price_lower_limit']
        code, _ = await self.shop(game, specials.E_SHOP_SELL, 'rpc_elite_chef_shop_sell',
                                  item_id, price - 1, [])
        self.assertEqual(code, specials.ERR_NOT_PARAM)
        code, data = await self.shop(game, specials.E_SHOP_SELL, 'rpc_elite_chef_shop_sell',
                                     item_id, price, [])
        self.assertEqual(code, specials.OK)
        sid = data['sid'].decode()
        saved = game.state()
        self.assertNotIn(item_id, saved[DISHES])
        self.assertLess(saved['base']['silver'], 1000)
        game.relog()
        code, _ = await self.shop(game, specials.E_SHOP_BUY, 'rpc_elite_chef_shop_buy',
                                  'someone', sid, 1, price)
        self.assertEqual(code, specials.ERR_NOT_BUY_SELF)
        code, _ = await self.shop(game, specials.E_SHOP_UNSELL, 'rpc_elite_chef_shop_unsell', sid)
        self.assertEqual((code, count(game.state(), 3158001, DISHES)), (specials.OK, 1))
        code, _ = await self.shop(game, specials.E_SHOP_UNSELL, 'rpc_elite_chef_shop_unsell', sid)
        self.assertEqual(code, specials.ERR_NOT_ITEM_WHEN_UNSELL)
        code, data = await self.shop(game, specials.E_SHOP_RECOMMEND,
                                     'rpc_elite_chef_shop_get_recommend')
        self.assertEqual((code, data), (specials.OK, {}))

    async def test_cooking_has_no_client_recipe(self):
        other = self.harness(character(identity=2))
        data = await self.body(other, 'rpc_elite_chef_cook_back', 'rpc_elite_chef_cook', [])
        self.assertEqual(data['errcode'], specials.ERR_NOT_ELITE_CHEF)
        chef = self.harness(character(identity=1))
        self.assertEqual(await chef.call('rpc_elite_chef_cook', []), [])
        self.assertEqual(chef.gaps[-1],
                         ('rpc_elite_chef_cook', 'dish_recipe_resolution_unknown'))


class Stocks(Play):
    async def test_pull_with_legacy_identity_number_and_new_trader(self):
        # b2_xingdang_jail.restore adds an integer identity *inside* the root.
        from hjyy.sync import b2_xingdang_jail
        for role in (1, specials.TRADER):
            state = character(identity=role)
            b2_xingdang_jail.restore(state)
            game = self.harness(state, post_restore=p7.initialize)
            for _ in range(2):
                with patch('time.time', return_value=game.now):
                    self.assertEqual(await game.call('rpc_trader_stock_pull_info'),
                                     [('stock_trade_do_event', [specials.E_PULL_INFO, specials.OK, {}])])
                game.relog()
                saved = game.state()['identity']
                self.assertEqual(saved['identity'], 0)
                if role == specials.TRADER:
                    self.assertEqual(saved['stock_account']['invest_fund'],
                                     TW.get('trader_stock_config', 1)['money_start'])
                else:
                    self.assertNotIn('stock_account', saved)

    async def trade(self, game, name, *args):
        sent = await game.call(name, *args)
        self.assertEqual({reply for reply, _ in sent}, {'stock_trade_do_event'}, game.gaps)
        return [values for _, values in sent]

    async def test_partial_stock_account_cannot_receive_starting_funds_twice(self):
        price = int(TW.get('trader_stock_info', 1)['price_initial'])
        for saved, money in (({'stock_has_inited': 1}, 0), ({'invest_fund': price}, price)):
            state = character(identity=specials.TRADER)
            state['identity']['stock_account'] = saved
            game = self.harness(state, post_restore=p7.initialize)
            for _ in range(2):
                self.assertEqual(await self.trade(game, 'rpc_trader_stock_pull_info'),
                                 [[specials.E_PULL_INFO, specials.OK, {}]])
                game.relog()
                account = game.state()['identity']['stock_account']
                self.assertEqual((account['invest_fund'], account['freeze_fund']), (money, 0))
            (_, code, _), = await self.trade(game, 'rpc_trader_stock_pend_order', 1, price)
            self.assertEqual(code, specials.OK if money else specials.ERR_INVEST_FUND_NOT_ENOUGH)

    async def test_partial_pending_order_cannot_settle_buy_or_refund(self):
        price = int(TW.get('trader_stock_info', 1)['price_initial'])
        for missing in ('freeze_fund', 'invest_fund', 'pend_ts', 'underpriced', 'unreserved'):
            game = self.harness(character(identity=specials.TRADER), post_restore=p7.initialize)
            (_, code, payload), = await self.trade(game, 'rpc_trader_stock_pend_order', 1, price)
            self.assertEqual(code, specials.OK)
            key = payload['order_id'].decode()

            def damage(data):
                ledger = data['identity']['stock_account']
                if missing == 'underpriced':
                    ledger['invest_order'][key]['stock_value'] = ledger['freeze_fund'] = price - 1
                elif missing == 'unreserved':
                    ledger['freeze_fund'] = 0
                elif missing == 'pend_ts':
                    del ledger['invest_order'][key][missing]
                else:
                    del ledger[missing]

            await game.server_event('legacy', damage)
            game.relog()
            before = game.state()
            game.now += specials.SETTLE_SECONDS
            for rpc, args in (('rpc_trader_stock_pull_info', ()), ('rpc_trader_stock_discard_order', (key,)),
                              ('rpc_trader_stock_pend_order', (1, price)), ('rpc_trader_stock_sell_out', (1, 1))):
                (_, code, _), = await self.trade(game, rpc, *args)
                self.assertEqual(code, specials.ERR_STOCK_UNKNOWN)
                self.assertEqual(game.gaps[-1], (rpc, 'incomplete_stock_account'))
                self.assertEqual(game.state(), before)

    async def test_pending_sale_needs_positive_quantity_and_combined_holdings(self):
        price = int(TW.get('trader_stock_info', 1)['price_initial'])
        game = self.harness(character(identity=specials.TRADER), post_restore=p7.initialize)
        await self.trade(game, 'rpc_trader_stock_pend_order', 1, price * 2)
        game.now += specials.SETTLE_SECONDS
        for _ in range(2):
            (_, code, _), = (await self.trade(game, 'rpc_trader_stock_sell_out', 1, 1))[-1:]
            self.assertEqual(code, specials.OK)
        account = game.state()['identity']['stock_account']
        self.assertEqual(len(account['invest_order']), 2)
        for key, edit in (('no_shares', lambda a: a.pop('stock_info')),
                          ('overbooked', lambda a: a['stock_info'][1].update(num=1)),
                          ('zero', lambda a: next(iter(a['invest_order'].values())).update(sell_num=0))):
            with self.subTest(key=key):
                state = character(identity=specials.TRADER)
                fresh = game.state()['identity']['stock_account']
                edit(fresh)
                state['identity']['stock_account'] = fresh
                trial = self.harness(state, post_restore=p7.initialize)
                trial.now = game.now + specials.SETTLE_SECONDS
                (_, code, _), = await self.trade(trial, 'rpc_trader_stock_pull_info')
                self.assertEqual(code, specials.ERR_STOCK_UNKNOWN)
                self.assertEqual(trial.state()['identity']['stock_account'], fresh)

    async def test_orders_settle_after_the_delay_and_the_account_survives_login(self):
        game = self.harness(character(identity=3), post_restore=p7.initialize)
        money = TW.rows['trader_stock_config'][1]['money_start']
        price = int(TW.rows['trader_stock_info'][1]['price_initial'])

        (event, code, data), = await self.trade(game, 'rpc_trader_stock_pend_order', 1, price * 10)
        self.assertEqual((event, code), (specials.E_PEND_ORDER, specials.OK))
        stored = game.state()['identity']
        self.assertNotIn('invest_fund', stored)
        self.assertEqual(stored['stock_account']['freeze_fund'], price * 10)
        shown = game.state(View.OWNER)['identity']
        self.assertEqual((shown['invest_fund'], shown['freeze_fund']), (money, price * 10))
        self.assertNotIn('stock_account', shown)
        game.relog()
        self.assertEqual(game.state(View.OWNER)['identity']['freeze_fund'], price * 10)

        game.now += specials.SETTLE_SECONDS
        settled, answer = await self.trade(game, 'rpc_trader_stock_discard_order', 'absent')
        self.assertEqual(settled[0], specials.E_ORDER_SETTLE)
        self.assertEqual(answer[:2], [specials.E_DISCARD_ORDER, specials.ERR_ORDER_NOT_EXIST])
        account = game.state()['identity']['stock_account']
        self.assertEqual((account['invest_fund'], account['freeze_fund'],
                          account['stock_info'][1]['num']), (money - price * 10, 0, 10))

        (_, code, data), = await self.trade(game, 'rpc_trader_stock_sell_out', 1, 11)
        self.assertEqual(code, specials.ERR_NOT_ENOUGH_STOCK)
        await self.trade(game, 'rpc_trader_stock_sell_out', 1, 10)
        game.now += specials.SETTLE_SECONDS
        replies = await self.trade(game, 'rpc_trader_stock_pend_order', 1, price)
        self.assertEqual([values[0] for values in replies],
                         [specials.E_ORDER_SETTLE, specials.E_PEND_ORDER])
        tax = int(price * 10 * TW.rows['trader_upgrade'][1]['tax_deal'])
        account = game.state()['identity']['stock_account']
        self.assertEqual((account['invest_fund'], account['stock_info'][1]['num']),
                         (money - tax, 0))
        self.assertEqual(len(account['order_records']), 2)

        order_id = replies[-1][2]['order_id'].decode()
        (event, code, _), = await self.trade(game, 'rpc_trader_stock_discard_order', order_id)
        self.assertEqual((code, game.state()['identity']['stock_account']['freeze_fund']),
                         (specials.OK, 0))
        self.assertEqual(await game.call('rpc_trader_stock_notify_tip'), [])
        self.assertEqual(game.state()['identity']['last_stock_tip_ts'], game.now)

    async def test_closed_market_and_pull_info_replacement(self):
        game = self.harness(character(identity=3))
        game.now += 10 * 3600
        self.assertEqual(await game.call('rpc_trader_stock_pend_order', 1, 800), [])
        self.assertEqual(game.gaps[-1], ('rpc_trader_stock_pend_order', 'stock_market_closed'))
        self.assertNotIn('stock_account', game.state()['identity'])

        state = game.state()
        updates, replies = specials.build_stock_pull_info(state, TW, game.now)
        self.assertEqual(state, game.state())
        self.assertEqual(replies, [('stock_trade_do_event', specials.E_PULL_INFO, specials.OK, {})])
        self.assertEqual(updates['invest_fund'],
                         TW.rows['trader_stock_config'][1]['money_start'])
        self.assertEqual(updates['stock_account']['invest_fund'], updates['invest_fund'])
        self.assertEqual(specials.build_stock_pull_info(character(identity=1), TW, game.now)[0], {})


class Turtle(Play):
    async def turtle(self, game, event, name, *args):
        got, values = await self.reply(game, name, *args)
        self.assertEqual((got, values[0]), ('trader_turtle_do_event', event))
        return values[1]

    async def test_raise_and_dress_the_turtle(self):
        state = character(identity=3)
        put(state, 3188002)
        put(state, 3188019, 30, slot=2)
        game = self.harness(state)
        self.assertEqual(await self.turtle(game, specials.E_FEED_TURTLE,
                                           'rpc_trader_turtle_daily_feed'),
                         specials.ERR_NOT_TURTLE)
        self.assertEqual(await self.turtle(game, specials.E_GAIN_TURTLE,
                                           'rpc_trader_turtle_gain', '歸歸'), specials.OK)
        self.assertEqual(await self.turtle(game, specials.E_FEED_TURTLE,
                                           'rpc_trader_turtle_daily_feed'), specials.OK)
        self.assertEqual(await game.call('rpc_trader_turtle_daily_feed'), [])
        self.assertEqual(game.gaps[-1],
                         ('rpc_trader_turtle_daily_feed', 'turtle_already_fed_today'))
        self.assertEqual(await self.turtle(game, specials.E_SELECT_MESH,
                                           'rpc_trader_turtle_select_mesh', {1: 2}),
                         specials.ERR_TURTLE_MESH_NO_UNLOCK)
        self.assertEqual(await self.turtle(game, specials.E_UNLOCK_MESH,
                                           'rpc_trader_turtle_unlock_mesh', 2), specials.OK)
        self.assertEqual(await self.turtle(game, specials.E_SELECT_MESH,
                                           'rpc_trader_turtle_select_mesh', {1: 2}), specials.OK)
        self.assertEqual(await self.turtle(game, specials.E_CHANGE_VISIBLE,
                                           'rpc_trader_turtle_change_visible'), specials.OK)
        self.assertEqual(await self.turtle(game, specials.E_CHANGE_NAME,
                                           'rpc_trader_turtle_change_name', '龜丞相'), specials.OK)
        self.assertEqual(await self.turtle(game, specials.E_TOUCH_TURTLE,
                                           'rpc_trader_turtle_touch', 'other'),
                         specials.ERR_TURTLE_NOT_EXIST)
        game.relog()
        saved = game.state()
        turtle = saved['identity']['trader_turtle']
        self.assertEqual((turtle['name'], turtle['select_mesh'][1], turtle['progress'],
                          saved['identity']['turtle_visible']), ('龜丞相', 2, 30, 0))
        self.assertEqual((count(saved, 3188002), count(saved, 3188019)), (0, 3))


class Haoxia(Play):
    async def test_drinking_contest_runs_to_a_result(self):
        game = self.harness(character(identity=4))
        with patch.object(growth.RANDOM, 'choice', lambda values: values[0]), \
                patch.object(growth.RANDOM, 'random', lambda: 0.99):
            sent = await game.call('rpc_request_drink_task', 1)
            self.assertEqual([values[0] for _, values in sent],
                             [specials.REQUEST_TASK, specials.START_DRINK, specials.PHASE_START])
            events = []
            for turn in range(60):
                sent = await game.call('rpc_handle_drink_phase', turn % 3, 1)
                self.assertTrue(sent, game.gaps)
                events = [values for _, values in sent]
                if events[-1][0] == specials.GAME_RESULT:
                    break
        self.assertEqual(events[-1][0], specials.GAME_RESULT)
        self.assertNotEqual(events[-1][1]['win_pid'], specials.NPC_KEY.encode())
        saved = game.state()['haoxia']
        self.assertEqual((saved['task_num_today'], saved['drink'], saved['last_win_ts']),
                         (1, {}, game.now))
        sent = await game.call('rpc_handle_drink_phase', 0, 1)
        self.assertEqual(sent, [])

    async def test_quit_punish_and_drunk_limit(self):
        game = self.harness(character(identity=4))
        await game.call('rpc_request_drink_task', 1)
        for name, args, event in (('rpc_quit_drink_game', (), specials.QUIT_GAME),
                                  ('rpc_turn_haoxia_punish', (1,), specials.SWITCH_PVP_PUNISH)):
            got, values = await self.reply(game, name, *args)
            self.assertEqual((got, values[0]), ('haoxia_drink_event', event))
        self.assertIs(game.state()['haoxia']['punish_switch'], True)
        limit = TW.rows['haoxia_config'][1]['drunk_max']
        await game.server_event('drunk', lambda s: s['haoxia'].update(drunk_level=limit))
        got, values = await self.reply(game, 'rpc_request_drink_task', 1)
        self.assertEqual(values[1]['err'], specials.ERR_DRINK_FULL_JIULIANG)
        got, values = await self.reply(game, 'rpc_request_drink_task', 2)
        self.assertEqual(values[1]['err'], specials.ERR_DRINK_DIFFICULY_LOCK)
        top = max(row for row, value in TW.rows['haoxia_cultivate'].items()
                  if value['unlock_difficulty'] == 5)
        await game.server_event('level', lambda s: (s['identity'].update(haoxia_level=top),
                                                    s['haoxia'].update(drunk_level=0)))
        self.assertEqual(await game.call('rpc_request_drink_task', 4), [])
        self.assertEqual(game.gaps[-1],
                         ('rpc_request_drink_task', 'drink_factor_missing_for_difficulty'))

    async def test_talisman_is_drawn_confirmed_and_granted(self):
        state = character(identity=4)
        state['chivalrous']['xiayi'] = 100
        game = self.harness(state)

        async def symbol(event, name, *args):
            got, values = await self.reply(game, name, *args)
            self.assertEqual(got, 'haoxia_symbol_event')
            self.assertEqual(values[0], event)
            return values[1]

        data = await symbol(specials.START_DRAW, 'rpc_choose_huafu_hard', 2)
        self.assertEqual(data['err'], specials.ERR_HUAFU_HARD_LEVEL)
        data = await symbol(specials.START_DRAW, 'rpc_choose_huafu_hard', 1)
        row = TW.rows['haoxia_huafu'][1]
        self.assertIn(data['quest_id'], row['id_question'])
        game.relog()
        self.assertEqual((await symbol(specials.SYNC_QUESTION, 'rpc_start_draw_symbol'))[
            'question_id'], data['quest_id'])
        await symbol(specials.SUBMIT_DRAW, 'rpc_finish_draw_symbol', 'u', 0)
        await symbol(specials.HUAFU_CONFIRM, 'rpc_confirm_symbol', 0)
        self.assertEqual(count(game.state(), row['stuffid']), 0)
        await symbol(specials.SUBMIT_DRAW, 'rpc_finish_draw_symbol', 'u', 0)
        await symbol(specials.HUAFU_CONFIRM, 'rpc_confirm_symbol', 1)
        saved = game.state()
        self.assertEqual((count(saved, row['stuffid'], DISHES), saved['chivalrous']['xiayi'],
                          saved['haoxia']['symbol']), (1, 100 - row['cost'], {}))
        await symbol(specials.START_DRAW, 'rpc_choose_huafu_hard', 1)
        await symbol(specials.BREAK_DRAW, 'rpc_break_draw_symbol')
        self.assertEqual(game.state()['haoxia']['symbol'], {})


class Bounty(Play):
    async def test_publish_cancel_and_refusals(self):
        state = character()
        put(state, specials.TOKEN_LOW, 18)
        put(state, specials.TOKEN_HIGH, 18, slot=2)
        game = self.harness(state)

        async def back(name, *args):
            got, values = await self.reply(game, name, *args)
            self.assertEqual(got, f'{name}_back')
            return values

        self.assertEqual(await back('rpc_xuanshang_publish', 33, 1, 17, 1),
                         [specials.ERR_XUANSHANG_STUFF_COST_NUM])
        self.assertEqual(await back('rpc_xuanshang_publish', 33, 1, 18, 1), [specials.OK])
        self.assertEqual(await back('rpc_xuanshang_publish', 33, 1, 18, 1),
                         [specials.ERR_XUANSHANG_DAY_PLAY_NUM])
        saved = game.state()
        item_id = next(key for key in saved['xuanshang']
                       if key not in ('num_map', 'instance_num_map'))
        self.assertEqual((count(saved, specials.TOKEN_LOW), count(saved, specials.TOKEN_HIGH),
                          saved['xuanshang']['num_map']), (0, 18, {33: 1}))
        game.relog()
        self.assertEqual((await back('rpc_xuanshang_fetch', item_id, 1))[0],
                         specials.ERR_XUANSHANG_CANNOT_FETCH_SELF)
        self.assertEqual((await back('rpc_xuanshang_fetch', 'absent', 1))[0],
                         specials.ERR_XUANSHANG_FETCH_CANNOT_FIND_IN_STUB)
        self.assertEqual(await back('rpc_xuanshang_cancel', item_id), [specials.OK])
        saved = game.state()
        self.assertEqual((count(saved, specials.TOKEN_LOW), saved['xuanshang']['num_map']),
                         (18, {}))
        got, values = await self.reply(game, 'rpc_xuanshang_get_total_num_by_play_index')
        self.assertEqual((got, values), ('rpc_reward_classfify_fetch_back', [{}]))
        data = await self.body(game, 'rpc_xuanshang_fetch_data_back', 'rpc_xuanshang_fetch_data',
                               {'page_index': 0, 'play_index': 33})
        self.assertEqual((data['total_task_num'], data['data']), (0, []))


class NotIntegrated(Play):
    async def test_live_schema_has_p7_roots(self):
        from hjyy.sync.live import CATALOG
        self.assertTrue(set(p7.ROOTS) <= set(CATALOG.children))
        self.assertTrue(set(p7.IDENTITY_FIELDS) <= set(CATALOG.children['identity'].children))


if __name__ == '__main__':
    unittest.main()
