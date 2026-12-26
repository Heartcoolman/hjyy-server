"""TW owner-only gifts through the real registry, codec and temporary checkpoints."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.unit.test_daily_p4b import Harness, TW, at, character, count, fill


class Gifts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'gifts.db'
        self.now = int(at(2026, 12, 24))

    def start(self, full=False):
        from hjyy.services import gifts
        state = character()
        if full:
            fill(state)
        gifts.login(state, self.now)
        game = Harness(self.path, state=state)
        self.addCleanup(lambda: game.db.__exit__())
        return game

    async def call(self, game, name, *args, elapsed=0):
        with patch('time.time', return_value=self.now + elapsed):
            return await game.call(name, *args)

    async def test_free_box_once_per_cooldown_and_never_paid(self):
        game = self.start()
        verify_permissions(game.schema)
        self.assertNotIn('mall_data', game.state(View.OBSERVER))
        for key in (1, 2, 3):
            row = TW.get('mall_items_gift', key)
            result = await self.call(game, 'mall_fetch_gift', key)
            end = self.now + row['free_cooldown']
            self.assertEqual(result, [('rpc_mall', [b'fetch_gift', 0, {key: {'ts_gift_fetch': end}}])])
            game.relog()
            self.assertEqual(await self.call(game, 'mall_fetch_gift', key),
                             [('rpc_mall', [b'fetch_gift', 116049, {}])])
            self.assertEqual(count(game.state(), row['stuff_no']), 1)
        self.assertEqual(await self.call(game, 'mall_fetch_gift', 4),
                         [('rpc_mall', [b'fetch_gift', 116052, {}])])
        self.assertEqual(count(game.state(), 500048), 0)
        self.assertEqual(await self.call(game, 'mall_try_refresh', elapsed=86400), [])
        self.assertEqual(set(game.state()['mall_data']['ts_gift_fetch']), {2, 3})

    async def test_online_minutes_and_repeat_claim(self):
        game = self.start()
        self.assertEqual(await self.call(game, 'online_gift_fetch', 1, elapsed=599),
                         [('rpc_online_gift', [b'fetch', 20301, {}])])
        self.assertEqual(await self.call(game, 'online_gift_refresh', elapsed=600),
                         [('rpc_online_gift', [b'refresh', 0, {}])])
        self.assertEqual(game.state()['online_gift_data']['online_time'], 600)
        self.assertEqual(await self.call(game, 'online_gift_fetch', 1, elapsed=600),
                         [('rpc_online_gift', [b'fetch', 0, {}])])
        game.relog()
        self.assertEqual(await self.call(game, 'online_gift_fetch', 1, elapsed=601),
                         [('rpc_online_gift', [b'fetch', 20302, {}])])
        self.assertEqual(count(game.state(), 302003), 10)
        self.assertNotIn('online_gift_data', game.state(View.OBSERVER))

    async def test_refresh_limits_and_funded_accounts_across_five_without_relogin(self):
        game = self.start()

        def setup(state):
            state['base']['silver'] = 5000
            state['silver_bank_data'].update(principal=1000000, principal_jy=2000000,
                                             open_jieyuan_fund=True)

        await game.server_event('fund', setup)
        self.assertEqual((await self.call(game, 'mall_buy', 0, 241, 1))[0][1][1], 0)
        await self.call(game, 'silver_bank_refresh')
        boundary = int(at(2026, 12, 25, 5)) - self.now
        await self.call(game, 'mall_try_refresh', elapsed=boundary - 1)
        self.assertEqual(game.state()['mall_data']['buy_count_normal'], {241: 1})
        await self.call(game, 'mall_try_refresh', elapsed=boundary)
        self.assertEqual(game.state()['mall_data']['buy_count_normal'], {})
        for i in range(2):
            expected_jy = ([('rpc_jieyuan_fund_back', [{'event': b'jieyuan_fund_refresh',
                                                        'errcode': 0, 'data': {}}])]
                           if i == 0 else [])
            self.assertEqual(await self.call(game, 'jieyuan_fund_refresh', elapsed=boundary),
                             expected_jy)
            # jieyuan_fund_refresh already rolled both clocks forward to today.
            self.assertEqual(await self.call(game, 'silver_bank_refresh', elapsed=boundary), [])
            bank = game.state()['silver_bank_data']
            self.assertEqual((bank['interest'], bank['interest_jy']), (82, 164))
            game.relog()

    async def test_missing_source_and_invalid_requests_cannot_grant_a_box(self):
        from hjyy.services.tw_data import TwData
        game = self.start()
        before = game.state()
        game.tw = TwData(rows={})
        self.assertEqual(await self.call(game, 'mall_fetch_gift', 1),
                         [('rpc_mall', [b'fetch_gift', 6, {}])])
        self.assertEqual(game.gaps[-1], ('mall_fetch_gift', 'missing_mall_items_gift'))
        self.assertEqual(await self.call(game, 'online_gift_fetch', b'1'), [])
        self.assertEqual(await game.call('get_auction_bid_with_flag', 3), [])
        self.assertEqual(game.state(), before)

    async def test_full_bag_claims_keep_markers_and_inventory(self):
        game = self.start(full=True)
        before = game.state()
        for name in ('mall_fetch_gift', 'online_gift_fetch'):
            result = await self.call(game, name, 1, elapsed=600)
            self.assertEqual(result[0][1][1], 30)
        state = game.state()
        self.assertFalse(state['mall_data']['ts_gift_fetch'])
        self.assertFalse(state['online_gift_data']['fetched_gifts'])
        self.assertEqual(before['normal_stuffs_data'], state['normal_stuffs_data'])

    async def test_logout_and_reset_do_not_credit_absence(self):
        from hjyy.services import gifts
        game = self.start()
        await game.server_event('logout', gifts.logout_change(game.player, self.now + 120))
        state = game.state()
        gifts.login(state, self.now + 3600)
        self.assertEqual(state['online_gift_data']['online_time'], 120)
        gifts.login(state, self.now + 86400)
        self.assertEqual(state['online_gift_data']['online_time'], 0)
        await self.call(game, 'online_gift_refresh', elapsed=12 * 3600 + 1)
        self.assertEqual(game.state()['online_gift_data']['online_time'], 1)
        await self.call(game, 'online_gift_refresh', elapsed=17 * 3600 + 1)
        self.assertEqual(game.state()['online_gift_data']['online_time'], 5 * 3600 + 1)

    async def test_legacy_login_starts_at_zero_and_offline_relog_keeps_claim(self):
        from hjyy.services import gifts
        game = self.start()
        self.assertEqual(game.state()['online_gift_data']['online_time'], 0)
        await self.call(game, 'online_gift_fetch', 1, elapsed=600)
        state = game.state()
        gifts.login(state, self.now + 3600)
        self.assertEqual(state['online_gift_data']['online_time'], 600)
        self.assertIn(1, state['online_gift_data']['fetched_gifts'])
        gifts.login(state, self.now + 12 * 3600)
        self.assertEqual(state['online_gift_data']['online_time'], 0)
        self.assertFalse(state['online_gift_data']['fetched_gifts'])

    async def test_legacy_partial_roots_keep_claims_without_offline_credit(self):
        from hjyy.services import gifts
        state = character()
        state.update(online_gift_data={}, hongbao={})
        gifts.login(state, self.now)
        self.assertEqual(state['online_gift_data']['online_time'], 0)
        self.assertEqual(state['hongbao']['hongbao_refresh_time'], 0)
        self.assertEqual(state['hongbao']['hongbao_current_get'], {})
        game = Harness(self.path, state=state)
        self.addCleanup(lambda: game.db.__exit__())
        seconds = TW.get('online_gifts', 1)['online_time'] * 60
        await self.call(game, 'online_gift_fetch', 1, elapsed=seconds)
        await self.call(game, 'hongbao_refresh_ts', elapsed=seconds)
        def legacy(data):
            del data['online_gift_data']['ts_day_refresh']
            del data['hongbao']['hongbao_current_send']
        await game.server_event('legacy', legacy)
        game.relog()
        await game.server_event('login', lambda data: gifts.login(data, self.now + seconds * 2))
        self.assertEqual(game.state()['online_gift_data']['online_time'], seconds)
        self.assertEqual(game.state()['hongbao']['hongbao_refresh_time'], self.now + seconds)
        self.assertEqual(game.state()['hongbao']['hongbao_current_send'], {})
        self.assertEqual(await self.call(game, 'online_gift_fetch', 1, elapsed=seconds * 2),
                         [('rpc_online_gift', [b'fetch', 20302, {}])])
        self.assertEqual(count(game.state(), 302003), 10)
        await game.server_event('next_day', lambda data: gifts.login(data, self.now + 86400))
        self.assertEqual(game.state()['online_gift_data']['fetched_gifts'], {})

    async def test_local_queries_match_client_event_envelopes(self):
        game = self.start()
        self.assertEqual(await game.call('get_auction_bid_with_flag', b'gold_box'),
                         [('auction_rpc_event', [0, {'event': 3, 'data': {'flag': b'gold_box',
                                                                         'auctions': []}}])])
        self.assertEqual(await game.call('hongbao_get_current_visible'),
                         [('hongbao_do_event', [{'event': 5, 'errcode': 0, 'data': {}}])])
        self.assertEqual(await game.call('silver_bank_refresh'),
                         [('rpc_silver_bank', [b'refresh', 0, {}])])
        # Same-day repeated refresh stays silent to stop bag_main's 5Hz echo loop.
        self.assertEqual(await game.call('silver_bank_refresh'), [])
        self.assertEqual(await game.call('jieyuan_fund_refresh'), [])
        self.assertEqual(await game.call('rpc_trader_stock_pull_info'),
                         [('stock_trade_do_event', [2, 0, {}])])
        self.assertEqual(await self.call(game, 'hongbao_refresh_ts'), [])
        self.assertEqual(game.state()['hongbao']['hongbao_refresh_time'], self.now)
