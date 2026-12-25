"""Peddler (擺攤) and market (黑市) RPCs. server-only draft.

SaleServiceBase builds the C2S names from the module prefix, so the dynamic
peddler_* / market_* routes are declared here for both modules. Arities follow
client/service/sale/*. Replies are rpc_<module>(event, err, data).
"""
from functools import partial

from hjyy.services import trade
from .registry import Method

_PAGING = ('skip', 'limit', 'sort')  # find_by_no sends these as keywords.


async def _serve(kind, event, operate, success, session, name, args):
    await trade.request(session, kind, event, lambda call: operate(call, *args), success=success)


def _route(kind, event, arity, operate, *, success=None, keywords=(), alternatives=()):
    return Method(partial(_serve, kind, event, operate, success), arity, 'catalog',
                  keywords, alternatives)


def _sale_routes(kind):
    cls = trade.Call
    paging = {'alternatives': ((1, _PAGING),)}
    routes = {
        'sell': _route(kind, 'sell', (3, 4), cls.sell),
        'buy': _route(kind, 'buy', (5, 6), cls.buy, success='real_buy'),
        'multi_buy': _route(kind, 'multi_buy', (3,), cls.multi_buy),
        'unsell': _route(kind, 'unsell', (1,), cls.unsell),
        'resell': _route(kind, 'resell', (2,), cls.resell),
        'find_by_no': _route(kind, 'find_by_no', (1, 2, 3, 4), cls.find_by_no, **paging),
        'find_nos_info': _route(kind, 'find_nos_info', (1,), cls.find_nos_info),
        'get_favors': _route(kind, 'get_favors', (0,), cls.get_favors),
        'set_favor': _route(kind, 'set_favor', (2,), cls.set_favor),
        'draw_money': _route(kind, 'draw_money', (1,), cls.draw_money),
    }
    return {f'{kind.name}_{suffix}': method for suffix, method in routes.items()}


async def _publicity(call, *args):
    return await call.find_by_no(*args, publicity=True)


async def _publicity_info(call, numbers):
    return await call.find_nos_info(numbers, publicity=True)


async def _publicity_favors(call):
    favorites = (await call.get_favors())['_favors']
    return {'_favors': {key: value for key, value in favorites.items()
                        if value['type'] == trade.STATE_PUBLICITY}}


ROUTES = {
    **_sale_routes(trade.PEDDLER),
    **_sale_routes(trade.MARKET),
    'peddler_find_by_nos': _route(trade.PEDDLER, 'find_by_nos', (1,), trade.Call.find_by_nos),
    'peddler_batch_buy': _route(trade.PEDDLER, 'batch_buy', (1,), trade.Call.batch_buy),
    'market_find_publicity_by_no': _route(  # The one sampled shape: keywords only.
        trade.MARKET, 'find_publicity_by_no', (1,), _publicity, keywords=_PAGING),
    'market_find_publicity_nos_info': _route(
        trade.MARKET, 'find_publicity_nos_info', (1,), _publicity_info),
    'market_get_publicity_favors': _route(
        trade.MARKET, 'get_publicity_favors', (0,), _publicity_favors),
}
