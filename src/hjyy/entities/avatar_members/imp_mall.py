"""TW 63.1.1.79 mall RPC handlers (mall_buy, rpc_shop_buy). server-only draft.

Client contract (TW archive 63.1.1.79)
- hexm/client/service/mall/mall_service.py:122 sends mall_buy(type_no, No,
  count); :125 coupon_buy sends rpc_shop_buy(SHOP_TYPE_BIND_DIAMOND, item_id,
  count). Both have three positional int arguments in the rpc catalog.
- S2C rpc_mall(event: Str, err: Int, d: Dict) -> MallService.on_server_event
  -> rpc_buy(err, d), which assigns d['errcode'] = err, so every reply here
  carries a dict, even on errors.
- imp_shops:17 -> CommonShopService.on_buy_stuff_return:148. The shared
  rpc_shop_buy(err: Int, shop_no: Int, ldata: List) uses the same successful
  [[item_id, count]] list as shop 16. Failures carry no purchased items.

mall_fetch_gift and mall_try_refresh already live in imp_gifts.py and are
never redeclared here.
"""
import time

from hjyy.services import day_play, mall, trade
from hjyy.services.tables import TableError
from hjyy.sync.daily import supports_bound_items
from hjyy.sync.gifts import MALL
from .registry import Method


async def handle_buy(session, name, args):
    """mall_buy: refresh and purchase succeed or roll back together."""
    async with day_play.owner(session, MALL, name) as player:
        if player is None:
            return
        tw, now = session.app.world.tw, int(time.time())
        bound = supports_bound_items(player.actor.properties.schema)
        seen = []

        def operate(data):
            if len(args) != 3:
                seen.append('invalid_argument')
                return mall.INVALID, {}
            return mall.buy(data, tw, *args, now, bound=bound, gaps=seen)

        def replies(code, payload):
            result = [('rpc_mall', 'buy', code, payload)]
            if code and seen and (seen[-1].startswith('appearance_') or seen[-1] in (
                    'off_sale', 'unsupported_furniture', 'unsupported_realpet', 'unsupported_shared_duration')):
                # imp_notice:15, text_msg[152216] substitutes one string.
                tip = {
                    'off_sale': '此商品不在販售期間。',
                    'unsupported_furniture': '暫未開放家具擺放，無法購買。',
                    'unsupported_realpet': '暫未開放寵物培育，無法購買。',
                    'unsupported_shared_duration': '暫未開放公共時間續期，無法購買。',
                    'appearance_off_sale': '此商品不在販售期間。',
                    'appearance_already_unlocked': '已擁有此外觀，無需重複購買。',
                    'appearance_duplicate_view': '請先使用背包中的外觀道具，每次只能購買一件。',
                    'appearance_unsupported_duration': '暫不支援此外觀的使用期限。',
                }.get(seen[-1], '目前角色無法啟用此外觀，請確認體型、門派及商品。')
                result.append(('rpc_notice_pop', 152216, [tip]))
            return result

        try:
            receipts, code, payload = await trade.settle_wallet_locked(player, name, args, operate)
        except (day_play.Unsupported, TableError) as exc:
            day_play.gap(session, name, str(exc))
            return
        await trade.deliver(session, player, receipts, replies(code, payload))
        for reason in seen:
            day_play.gap(session, name, reason)


async def handle_shop_buy(session, name, args):
    """Shop IDs select distinct tables even when product IDs coincide."""
    from . import imp_p10_fuben_shop
    if args and type(args[0]) is int and args[0] == imp_p10_fuben_shop.shop.SHOP:
        return await imp_p10_fuben_shop.buy(session, name, args)
    async with day_play.owner(session, MALL, name) as player:
        if player is None:
            return
        shop_no = args[0] if args and type(args[0]) is int and 0 <= args[0] < 2**31 else 0
        tw, now = session.app.world.tw, int(time.time())
        bound = supports_bound_items(player.actor.properties.schema)
        seen = []

        def operate(data):
            if len(args) != 3:
                seen.append('invalid_argument')
                return mall.INVALID, {}
            return mall.buy(data, tw, *args, now, bound=bound, gaps=seen, shop=True)

        receipts, code, payload = await trade.settle_wallet_locked(player, name, args, operate)
        items = [] if code else [[payload['No'], payload['count']]]
        await trade.deliver(session, player, receipts, [('rpc_shop_buy', code, shop_no, items)])
        for reason in seen:
            day_play.gap(session, name, reason)


ROUTES = {
    'mall_buy': Method(handle_buy, (3,), 'catalog'),
    'rpc_shop_buy': Method(handle_shop_buy, (2, 3), 'catalog'),
}
