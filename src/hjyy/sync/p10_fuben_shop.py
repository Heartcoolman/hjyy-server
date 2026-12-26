"""Private TW 63.1.1.79 dungeon shop fields. server-only draft.

hexm/common/property_define/avatar/__init__.py:941,1599 and player_base.py
declare money_limit_data, fuben_shop and the three wallets / two lists (10).
fuben_shop.ShopBag inherits common_shop_item.CommonShop; the client looks up
bag[shop_item_id].count and ShopBag.get_or_create:85 sets ID to this map key.
money_limit.MoneyLimitProp.get:32 reads bag, not the spendable wallet.
"""
from .avatar import PRIVATE, KEEP
from .schema import Rule

ROOT = 'fuben_shop'
OWN = PRIVATE | KEEP
_NUMBER = Rule(int, OWN)
_MAP = Rule(dict, OWN, keys=(int,), item=_NUMBER)
_LIST = Rule(list, OWN, item=_NUMBER)
_STAMPS = ('ts_refresh_day', 'ts_refresh_week', 'ts_refresh_month',
           'level_refresh_day', 'level_refresh_week', 'level_refresh_month', 'jf_level_up_time')
WALLETS = {55: 'fuben_low', 56: 'fuben_high', 57: 'fuben_share'}
BASE_FIELDS = {
    **{name: _NUMBER for name in WALLETS.values()},
    'fuben_market': _LIST,
    'fuben_token_rewards': _LIST,
}
ROOTS = {
    ROOT: Rule(dict, OWN, keys=(int,), children={
        **{name: _NUMBER for name in _STAMPS}, 'focus_items': _MAP,
    }, item=Rule(dict, OWN, children={'ID': _NUMBER, 'count': _NUMBER})),
    'money_limit_data': Rule(dict, OWN, children={'bag': _MAP}),
}
PERMISSIONS_GROUPS = {
    ROOT: ('avatar/common_shop_item.CommonShop', 'avatar/fuben_shop.ShopBag'),
    'money_limit_data': ('avatar/money_limit.MoneyLimitProp',),
}


def restore(data):
    base = data.setdefault('base', {})
    for name in WALLETS.values():
        base.setdefault(name, 0)
    base.setdefault('fuben_market', [])
    base.setdefault('fuben_token_rewards', [])
    data.setdefault('money_limit_data', {}).setdefault('bag', {})
    bag = data.setdefault(ROOT, {})
    bag.setdefault('focus_items', {})
    for name in _STAMPS:
        bag.setdefault(name, 0)
