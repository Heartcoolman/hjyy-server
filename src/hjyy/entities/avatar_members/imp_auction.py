"""Player auction RPCs (寄售拍賣). server-only draft.

Arities are the sampled TW call sites. get_auction_bid_with_flag belongs to
imp_gifts and is not declared here. Replies are auction_rpc_event(err, data).
"""
from functools import partial

from hjyy.services import auction, p10_scene, trade
from .registry import Method


async def _serve(event, operate, session, name, args):
    await auction.request(session, event, lambda call: operate(call, *args))


def _route(event, arity, operate):
    return Method(partial(_serve, event, operate), (arity,), 'catalog')


async def auction_get_last_gold_box_info(session, name, args):
    # AuctionService:599 -> imp_auction:13 -> auction_service:125,309,
    # EVENT_AUCTION_GOLD_BOX_GET_LAST=10. auction_skill_box:148,251 reads
    # data.info or {}. There is no previous gold box on this isolated server.
    async with trade.actor(session) as player:
        if player is not None:
            await p10_scene.deliver(player, 'auction_rpc_event', auction.OK,
                                    dict(event=10, data=dict(info={})))


_CALL = auction.Call
ROUTES = {
    'auction_get_last_gold_box_info': Method(auction_get_last_gold_box_info, (0,), 'catalog'),
    'auction_sale_sell': _route(auction.SELL_STUFFS, 3, _CALL.sell),
    'auction_sale_try_get_my_sales': _route(auction.GET_MY_AUCTIONS, 0, _CALL.my_sales),
    'auction_sale_try_get_my_hold_auctions': _route(
        auction.GET_MY_HOLD_AUCTIONS, 0, _CALL.my_holds),
    'auction_sale_get_all_auctions_info': _route(
        auction.GET_ALL_AUCTIONS_INFO, 0, _CALL.all_info),
    'auction_sale_get_single_auction_info': _route(
        auction.GET_SINGLE_AUCTION_INFO, 1, _CALL.single),
    'auction_sale_get_all_attentions': _route(auction.GET_MY_ATTENTIONS, 1, _CALL.attentions),
    'auction_find_by_no': _route(auction.FIND_BY_NO, 5, _CALL.find),
    'auction_cancel_sale_attention': _route(
        auction.CANCEL_SALE_ATTENTION, 1, _CALL.cancel_attention),
    'auction_bid': _route(auction.BID, 5, _CALL.bid),
    'auction_attention': _route(auction.ATTENTION, 1, _CALL.attention),
    'auction_cancel_attention': _route(auction.CANCEL_ATTENTION, 1, _CALL.cancel_attention),
    'auction_refresh_attention': _route(auction.REFRESH_ATTENTION, 0, _CALL.refresh_attention),
    'auction_refresh_history_bid': _route(
        auction.REFRESH_HISTORY_BID, 1, _CALL.refresh_history_bid),
}
