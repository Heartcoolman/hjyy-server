"""TW com.hjyy.clx 63.1.1.79 personal storage. server-only draft.

avatar/bank.py:23,97,161 BankProp is a zero-based list of BankStuffs.
bag_new/repository.py:123,500 selects five pages and reads ID, No, wc and
index. stuff_config[4] initial_num=25, lock_warehouse=4, num_cap=50.
avatar/temp_bag.py:21,44,50,65 gives capacity 12 (OWN_CLIENT only), count
and insertion time as index. common/util/common_utility.py:391 identifies
detail_stuff2dict_extra's six top-level keys. daily_buy_main.py:245,261,558
reads activity_info.shopping_cart.sale_map and last_sales by integer sale ID.

SERVER_DRAFT_POLICY: retain the typed original item and source bag under
one private key per stored stack. Project the client detail shape only to
its owner. Neither the source bag key nor hidden roll data goes on the wire.
"""
from dataclasses import replace

from . import equipment, p7_xingdang, p10_shenbing as artifact
from .avatar import ITEM, KEEP, PRIVATE, SERVER
from .schema import Rule, View

BANK, TEMP = 'bank_data', 'temp_bag_data'
NORMAL, GEM = 'normal_stuffs_data', 'diamond_stuffs_data'
# avatar/__init__.py:494, avatar/stuffs.py:928,932,938. ZhenFaStuff
# inherits StuffBase. BAG_CONF_ZHENFA = 23, initial_num=50, num_cap=2000.
FORMATION = 'zhenfa_stuffs_data'
PAGES, INITIAL, TEMP_CAP = 5, 25, 12
_OWNER, _HIDDEN = PRIVATE | KEEP, SERVER | KEEP
_INT = Rule(int, _OWNER)
_MAP = Rule(dict, _OWNER, keys=(int,), item=_INT)
_ITEM = replace(ITEM, children={**ITEM.children, 'bind': _INT})
SOURCES = {
    NORMAL: replace(_ITEM, children={**_ITEM.children, **p7_xingdang.ITEM_FIELDS}),
    GEM: _ITEM, FORMATION: _ITEM,
    equipment.BAG: equipment.roots(artifact.INSTANCE)[equipment.BAG].item,
    artifact.BAG: artifact.ARTIFACT_ITEM,
    artifact.DIAMONDS: artifact.DIAMOND_ITEM,
}


def detail(slot):
    """The one original item, preserving the original bag even for old saves."""
    origins = SOURCES.keys() & slot.keys()
    if len(origins) != 1:
        raise ValueError('Expected one stored item')
    origin, = origins
    return origin, slot[origin]


class _Container(Rule):
    def _visible(self, value, view):
        result = super()._visible(value, view)
        if view is View.OWNER:
            count = 0
            for key, slot in artifact.entries(value):
                source, raw = detail(slot)
                item = SOURCES[source]._visible(raw, view)
                if source == artifact.BAG:
                    item = artifact.project_item(key, item, in_bag=False)
                item.pop('ID', None)
                item.pop('index', None)
                wc = item.pop('wc', item.pop('wrap_count', 1))
                result[key] = dict(ID=key, No=item.pop('No'), wc=wc, index=slot['index'],
                                   bind=item.pop('bind', 0), extra=item)
                if 'ts_sale_lock' in item:
                    result[key]['ts_sale_lock'] = item.pop('ts_sale_lock')
                count += 1
            # TempBag:44 declares count. BankStuffs:97 only has capacity
            # and is_unlocked alongside the item entries.
            if 'count' in self.children:
                result['count'] = count
        return result


class _StackBag(Rule):
    def _visible(self, value, view):
        result = super()._visible(value, view)
        if view is View.OWNER:
            items = {key: artifact.project_item(key, item, in_bag=True)
                     for key, item in artifact.entries(result)}
            # StuffsBagBase:490 declares capacity. Item.ID/index/wc are
            # supplied by the item container, not separate Property flags.
            result.update(items)
        return result


_SLOT = Rule(dict, _OWNER, children={
    'index': _INT, **{bag: replace(rule, flags=_HIDDEN) for bag, rule in SOURCES.items()}})
_PAGE = _Container(dict, _OWNER, keys=(str,), string_key=artifact.INSTANCE, item=_SLOT,
                   children={'is_unlocked': _INT, 'capacity': _INT})
# TW stuff_consts:37–55,636–676,785–860,983–1019. avatar/__init__:470–511
# marks these bags OWN_CLIENT|PERSISTENT. avatar/stuffs:769–826,1005–1055,
# 2524–2537,3016–3039 inherit NormalStuffs or StuffsBagBase. These routes
# only store unmodified stacks. No pet, housing or other feature is enabled.
STAR_BAG = 'renwuzhi_stuffs_data'
STACK_TABS = {
    # avatar/__init__:501, stuffs:1415-1416,1966-1978. CanBingStuff is a
    # plain stack, distinct from CanBingCard:1436. fuben_shops_items[294]
    # grants bound 3190998 here, with capacity from stuff_config[34].
    3190: ('canbing_stuffs_data', 34),
    3154: (STAR_BAG, 25), 3118: ('saodang_fuben_stuffs_data', 38),
    3140: ('npc_token_stuffs_data', 21), 3130: ('hj_stuffs_data', 20),
    390: ('dzp_stuffs_data', 22), 3112: ('cantie_stuffs_data', 16),
    3129: ('pet_stuffs_data', 19), -1: ('homeworld_stuffs_data', 15),
    3191: ('tianyan_stuffs_data', 35), 392: ('wuji_stuffs_data', 8),
}
_STACK = _StackBag(dict, _OWNER, keys=(str,), string_key=artifact.INSTANCE,
                    item=_ITEM, children={'capacity': _INT})
ROOTS = {
    **{root: _STACK for root, _ in STACK_TABS.values()},
    FORMATION: _STACK,
    BANK: Rule(list, _OWNER, item=_PAGE),
    TEMP: _Container(dict, _OWNER, keys=(str,), string_key=artifact.INSTANCE, item=_SLOT,
                     children={'capacity': Rule(int, PRIVATE), 'count': _INT}),
}
PERMISSIONS_GROUPS = {
    # Resolve the concrete root from avatar/__init__ in tw_permissions.
    # StuffsBagBase alone loses subclass VALUE_TYPE and its inherited fields.
    FORMATION: ('avatar/stuffs.ZhenFaStuffs', 'avatar/stuffs.StuffsBagBase'),
    BANK: ('avatar/bank.BankStuffs',),
    TEMP: ('avatar/temp_bag.TempBag',),
}
ACTIVITY_CHILDREN = {
    'shopping_cart': Rule(dict, _OWNER, children={
        'sale_map': _MAP, 'last_sales': _MAP, '_refresh_ts': Rule(int, _HIDDEN)})
}


def restore(data):
    """Initialize missing data and transient capacity without resetting old pages."""
    data.setdefault(FORMATION, {}).setdefault('capacity', 50)
    pages = data.setdefault(BANK, [])
    while len(pages) < PAGES:
        pages.append({})
    for i, page in enumerate(pages):
        page.setdefault('is_unlocked', int(i == 0))
        page.setdefault('capacity', INITIAL)
    temp = data.setdefault(TEMP, {})
    temp.setdefault('capacity', TEMP_CAP)
    temp.setdefault('count', sum(1 for _ in artifact.entries(temp)))
    cart = data.setdefault('activity_info', {}).setdefault('shopping_cart', {})
    cart.setdefault('sale_map', {})
    cart.setdefault('last_sales', {})
    return data
