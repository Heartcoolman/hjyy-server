"""Trade and auction property roots. server-only draft.

`auction` follows common/property_define/avatar/auction.AuctionProp:12, whose
fields are all OWN_CLIENT|PERSISTENT.

`peddler_data` / `market_data` follow property_define/avatar/sale.SaleProp:156
(a bag of SaleItem keyed by sale id, plus named history and favor lists). They
are views of the SQLite trade tables, so they are owner-only and not persisted
in the character document. Wiring them is optional for the integrator.
"""
import re
from types import MappingProxyType

from .avatar import KEEP, PRIVATE
from .schema import Rule

# SaleServiceBase:58,66,74,112,177,181,192,209,217,446 builds these names
# from MODULE_NAME. Keep the reviewed signatures independent of hot-reloaded
# handlers. find_by_no uses skip/limit/sort keywords in the archived client.
SALE_SIGNATURES = MappingProxyType({
    f'{prefix}_{event}': frozenset(shapes)
    for prefix in ('peddler', 'market')
    for event, shapes in {
        'sell': ((3, 0), (4, 0)), 'buy': ((5, 0), (6, 0)),
        'multi_buy': ((3, 0),), 'unsell': ((1, 0),), 'resell': ((2, 0),),
        'find_by_no': ((1, 0), (2, 0), (3, 0), (4, 0), (1, 3)),
        'find_nos_info': ((1, 0),), 'get_favors': ((0, 0),),
        'set_favor': ((2, 0),), 'draw_money': ((1, 0),),
    }.items()
})

SALE_ID = re.compile(r'[0-9a-f]{24}')
_OWN = PRIVATE | KEEP


def _int(flags):
    return Rule(int, flags)


def _str_list(flags):
    return Rule(list, flags, item=Rule(str, flags))


# AuctionProp.append_auction_buy_history:33 / sell_history:39 keep 20 records.
# player_auction_record reads No, price and money_type.
_RECORD = Rule(dict, _OWN, children={
    key: _int(_OWN) for key in ('No', 'price', 'money_type', 'count', 'ts')})
_HISTORY = Rule(list, _OWN, item=_RECORD)
_ID_MAP = Rule(dict, _OWN, keys=(int, str), item=_int(_OWN))

ROOTS = {'auction': Rule(dict, _OWN, children={
    **{name: _str_list(_OWN) for name in (
        'attention_ids', 'history_bid', 'auction_ids', 'sale_attention_ids',
        'world_boss_attention_ids', 'cs1_sale_attention_ids')},
    'gold_box_reward': _ID_MAP,
    'buy_history': _HISTORY,
    'sell_history': _HISTORY,
    'has_auction_estate_need_link': _int(_OWN),
    'link_infos': _ID_MAP,
    'has_auction_estate_need_relink': _int(_OWN),
    'relink_infos': _ID_MAP,
})}

_LIST_FIELDS = tuple(name for name, rule in ROOTS['auction'].children.items() if rule.kind is list)
_AUCTION_INTS = ('has_auction_estate_need_link', 'has_auction_estate_need_relink')


def _attribute_rules():
    """Equipment instance attributes, as carried in SaleItem.extra."""
    from .equipment import ATTRS
    number = Rule(int, PRIVATE)
    pair = Rule(list, PRIVATE, item=number)
    refine = Rule(dict, PRIVATE, keys=(int,), item=pair)
    return {
        **{name: number for name in (
            'No', 'bind', 'durability', 'durability_max', 'base_attr_initialized', 'power',
            'enhance_level', 'stage', 'limit_refine_count', 'limit_refine_last_ts')},
        'refine_info': refine,
        'refine_info_new': refine,
        'diamond_info': Rule(dict, PRIVATE, keys=(int,), item=number),
        'BASE_ATTR': Rule(dict, PRIVATE, children={
            **{name: number for name in ATTRS},
            **{name + '_rat': Rule(float, PRIVATE) for name in ATTRS}}),
        'BASE_ATTR_RATE': Rule(dict, PRIVATE, keys=(str,), item=Rule(float, PRIVATE)),
    }


# SaleItem.create:85 and SaleItem.serialize:73.
_SALE_ITEM = Rule(dict, PRIVATE, children={
    'ID': Rule(str, PRIVATE),
    'sid': Rule(str, PRIVATE),
    **{name: _int(PRIVATE) for name in (
        'No', 'wc', 'price', 'count', 'money', 'heat', 'ts', 'delay', 'up_all', 'last_deal_ts')},
    'extra': Rule(dict, PRIVATE, children=_attribute_rules()),
})
# Client buy/sell history rows. Their exact keys are not client-verified.
_SALE_RECORD = Rule(dict, PRIVATE, children={
    key: _int(PRIVATE) for key in ('No', 'wc', 'price', 'money', 'money_type', 'ts')})


def _sale_root(*, peddler):
    fields = {
        'is_ready': Rule(bool, PRIVATE),
        'buy_history': Rule(list, PRIVATE, item=_SALE_RECORD),
        'sell_history': Rule(list, PRIVATE, item=_SALE_RECORD),
        'favors_id': _str_list(PRIVATE),
        'multi_buy_res': Rule(dict, PRIVATE, keys=(int, str), item=_int(PRIVATE)),
        'pub_purchase': Rule(dict, PRIVATE, keys=(int, str), item=_int(PRIVATE)),
        'pub_sells': Rule(dict, PRIVATE, keys=(int, str), item=_int(PRIVATE)),
    }
    if peddler:  # PeddlerProp:247 favours item numbers, MarketProp favours sale ids.
        fields['favors_no'] = Rule(list, PRIVATE, item=_int(PRIVATE))
    return Rule(dict, PRIVATE, children=fields, keys=(str,), string_key=SALE_ID, item=_SALE_ITEM)


OPTIONAL_ROOTS = {'peddler_data': _sale_root(peddler=True),
                  'market_data': _sale_root(peddler=False)}


def initialize(data, tw=None):
    """Add missing roots and fields without replacing stored values."""
    auction = data.setdefault('auction', {})
    for name, rule in ROOTS['auction'].children.items():
        if name not in auction:
            auction[name] = [] if name in _LIST_FIELDS else 0 if name in _AUCTION_INTS else {}
    for name in OPTIONAL_ROOTS:
        data.setdefault(name, {})
