"""TW 63.1.1.79. Shared rpc_shop_buy remains owned by imp_mall.

fuben_shop.py:578 sends (16, product_id, count); :377 iterates [id, n]
pairs. imp_shops.py:17,25,33 declares (Int,Int,List), (Str,Int,List)
and (Int,Bool); common_shop_service.py:148,159 dispatches success only.
fuben_shop_manager.py:53,170-179 sends ([ids], 0/1 [, is_origin]).
"""
import time

from hjyy.services import day_play, p10_fuben_shop as shop
from hjyy.sync.daily import supports_bound_items
from .registry import Method


async def buy(session, name, args):
    if len(args) == 3 and type(args[0]) is int and args[0] == shop.SHOP:
        await handle(session, name, args)


async def handle(session, name, args):
    async with day_play.owner(session, shop.ROOT, name) as player:
        if player is None:
            return
        tw, now = session.app.world.tw, int(time.time())
        bound = supports_bound_items(player.actor.properties.schema)
        # PropValue encodes Bool using ivalue (0/1) on this wire.
        is_flag = len(args) == 3 and type(args[2]) in (bool, int) and args[2] in (0, 1)
        origin = bool(args[2]) if is_flag else False

        def operate(data):
            if name == 'rpc_shop_buy':
                return shop.buy(data, tw, args[1], args[2], now, bound=bound)
            if name == 'rpc_fuben_shop_attention_item':
                if len(args) == 3 and not is_flag:
                    return shop.INVALID
                return shop.attention(data, tw, args[0], args[1])
            if name == 'rpc_fuben_shop_try_refresh':
                return shop.refresh_market(data, tw, now)
            return shop.claim(data, tw, args[0], bound=bound)

        def replies(err, state):
            if name == 'rpc_shop_buy':
                return [(name, err, shop.SHOP, [] if err else [[args[1], args[2]]])]
            if name == 'rpc_fuben_shop_attention_item':
                return [('rpc_fuben_shop_attention_item_back', err, origin)]
            event = 'try_refresh' if name == 'rpc_fuben_shop_try_refresh' else 'get_reward'
            return [('fuben_shop_rpc_back', event, err, [])]

        await day_play.transact(session, player, name, lambda d: shop.refresh(d, tw, now),
                                operate, replies)


ROUTES = {
    'rpc_fuben_shop_attention_item': Method(handle, (2, 3), 'catalog'),
    'rpc_fuben_shop_try_refresh': Method(handle, (0,), 'catalog'),
    'fuben_shop_get_fuben_token_reward': Method(handle, (1,), 'catalog'),
}
