"""TW 63.1.1.79 gift, bank and login requests. See docs/tw_gifts.md (server-only draft)."""
import time
from uuid import uuid4

from hjyy.services import day_play, gifts, silver_bank, xingdang_specials
from hjyy.services.movement import movement_delivery
from hjyy.services.tables import TableError
from hjyy.sync.daily import supports_bound_items
from hjyy.sync.gifts import BANK, MALL, ONLINE, RED
from hjyy.sync import mall
from hjyy.sync.schema import View
from .registry import Method


async def gift(session, name, args):
    root = MALL if name.startswith('mall_') else ONLINE
    fetch = name in ('mall_fetch_gift', 'online_gift_fetch')
    if fetch and (len(args) != 1 or type(args[0]) is not int or not 0 < args[0] < 2**31):
        day_play.gap(session, name, 'invalid_argument')
        return
    async with day_play.owner(session, root, name) as player:
        if player is None:
            return
        tw, now = session.app.world.tw, int(time.time())
        bound = supports_bound_items(player.actor.properties.schema)
        missing = []

        def prepare(data):
            if root == ONLINE:
                gifts.advance(data[ONLINE], now)

        def operate(data):
            if not fetch:
                return 0
            try:
                return gifts.claim(data, tw, root, args[0], now, bound=bound)
            except (day_play.Unsupported, TableError) as exc:
                missing.append(str(exc))
                return gifts.FORBIDDEN

        def replies(code, state):
            if root == ONLINE:
                return [('rpc_online_gift', 'fetch' if fetch else 'refresh', code, {})]
            key, = args
            result = {} if code else {key: {'ts_gift_fetch': state[MALL]['ts_gift_fetch'][key]}}
            return [('rpc_mall', 'fetch_gift', code, result)]

        await day_play.transact(session, player, name, prepare, operate, replies)
        for reason in missing:
            day_play.gap(session, name, reason)


async def refresh(session, name, args):
    """Property-only requests have no corresponding event in the TW members."""
    root = MALL if name == 'mall_try_refresh' else RED
    async with day_play.owner(session, root, name) as player:
        if player is None:
            return
        world, now = session.app.world, int(time.time())
        current = player.actor.properties.snapshot_root(root, View.OWNER)
        if root == MALL:
            expired = [key for key, end in current['ts_gift_fetch'].items() if now >= end]
            # MallService.get_next_refresh_time reads daily limits here and
            # weekly/monthly boundaries on MallPropNew, independent of free gifts.
            due = any(current.get('shop_data', {}).get(key, 0) <= now for key in mall.STAMPS)
            if not expired and not due:
                return
        elif (day_play.game_day(world.tw, current['hongbao_refresh_time'])
              >= day_play.game_day(world.tw, now)):
            return

        def apply(state):
            if root == MALL:
                mall.refresh(state, world.tw, now)
                for key in expired:
                    del state[MALL]['ts_gift_fetch'][key]
            else:
                state[RED].update(hongbao_refresh_time=now, hongbao_current_get={},
                                  hongbao_current_send={})
            return name.encode('ascii')

        receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            await world.flush_owner(player)
        await session.app.db.delivered(receipt)


async def query(session, name, args):
    async with day_play.owner(session, BANK, name) as player:
        if player is None:
            return
        props = player.actor.properties
        receipt = None
        if name == 'get_auction_bid_with_flag':
            flag, = args
            team = props.snapshot_root('team', View.OWNER)['team_id'] if props.has_root('team') else b''
            if flag not in (b'gold_box', b'sys', b'homeworld_', b'world_boss_') and not (
                    team and flag == b'fuben_' + team):
                day_play.gap(session, name, 'unsupported_auction_flag')
                return
            # These flags are separate from player consignments (auction_sale_*).
            auctions = []
            if flag == b'world_boss_':
                world = session.app.world
                if getattr(world, 'p11_pve', None):
                    await world.p11_pve.start()
                if getattr(world, 'world_boss', None):
                    auctions = world.world_boss.auction_entries()
            reply = 'auction_rpc_event', 0, {'event': 3, 'data': {'flag': flag, 'auctions': auctions}}
        elif name == 'hongbao_get_current_visible':
            reply = 'hongbao_do_event', {'event': 5, 'errcode': 0, 'data': {}}
        elif name == 'rpc_trader_stock_pull_info':
            updates, stock_replies = xingdang_specials.build_stock_pull_info(
                {'identity': props.snapshot_root('identity', View.STORE)}
                if props.has_root('identity') else {},
                session.app.world.tw, int(time.time()))
            if stock_replies[0][2] == xingdang_specials.ERR_STOCK_UNKNOWN:
                day_play.gap(session, name, 'incomplete_stock_account')
            if updates:
                receipt = await session.app.world.change_locked(
                    player, uuid4().hex,
                    lambda state: (state['identity'].update(updates) or name.encode('ascii')))
            reply = None
        else:
            # SilverBankProp keeps separate clocks for personal and joint balances.
            world = session.app.world
            now = int(time.time())
            today = day_play.game_day(world.tw, now)
            bank = props.snapshot_root(BANK, View.OWNER)

            def refresh_bank(state):
                silver_bank.begin(state, world.tw, now)
                return name.encode('ascii')

            if any(not bank.get(key) or day_play.game_day(world.tw, bank[key]) < today
                   for key in ('ts_day_refresh', 'ts_day_refresh_jy')):
                receipt = await world.change_locked(player, uuid4().hex, refresh_bank)
            if receipt is None:
                # bag_main.py:387,808,1341 loops on refresh echo replies when unchanged.
                reply = None
            elif name == 'silver_bank_refresh':
                reply = 'rpc_silver_bank', 'refresh', 0, {}
            else:
                reply = 'rpc_jieyuan_fund_back', {'event': name, 'errcode': 0, 'data': {}}
        async with movement_delivery(session):
            await session.app.world.flush_owner(player)
            if name == 'rpc_trader_stock_pull_info':
                for stock_reply in stock_replies:
                    await session.reply(*stock_reply)
            elif reply is not None:
                await session.reply(*reply)
        if receipt is not None:
            await session.app.db.delivered(receipt)


ROUTES = {
    'mall_fetch_gift': Method(gift, (1,), 'catalog'),
    'mall_try_refresh': Method(refresh, (0,), 'catalog'),
    'online_gift_fetch': Method(gift, (1,), 'catalog'),
    'online_gift_refresh': Method(gift, (0,), 'catalog'),
    'jieyuan_fund_refresh': Method(query, (0,), 'catalog'),
    'silver_bank_refresh': Method(query, (0,), 'catalog'),
    'rpc_trader_stock_pull_info': Method(query, (0,), 'catalog'),
    'get_auction_bid_with_flag': Method(query, (1,), 'catalog'),
    'hongbao_get_current_visible': Method(query, (0,), 'catalog'),
    'hongbao_refresh_ts': Method(refresh, (0,), 'catalog'),
}
