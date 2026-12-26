"""TW 63.1.1.79 owner fields. server-only draft.

avatar/__init__.py:638,895,1072,1482 and avatar/{sale:156–164,600,
fair_lunjian:43–45,diamond_fangan:81–83,npc_alarm_clock:107,144–147}.
The two stall roots and ShenBingProp are private views, not stored Avatar
roots. SQLite owns purchase escrow. SERVER_DRAFT_POLICY: only a private
checkpoint list backs local ShenBingProp.favors_id. No durable movement input.
"""
from dataclasses import replace

from .avatar import ITEM, KEEP, PRIVATE, SERVER
from .schema import Rule, View
from .trade import SALE_ID

OWN = PRIVATE | KEEP
HIDDEN = SERVER | KEEP
ALARM = 'npc_alarm_clock'
FAVORS = 'shenbing_sale_data'
PLANS = 'diamond_fangan'
LOCAL = 'p12_growth_trade'
XINDE = 'xinde_stuffs_data'
_INT = Rule(int, OWN)
_PRIVATE_INT = Rule(int, PRIVATE)
_BOOKS = Rule(dict, OWN, keys=(str,), item=_INT)

# avatar/diamond_fangan.py:18–19,26–36,55–62.
_SLOT = Rule(dict, OWN, children={'diamond_type': _INT, 'diamond_level': _INT})
_GEM_PLAN = Rule(dict, OWN, keys=(int,), item=Rule(dict, OWN, keys=(int,), item=_SLOT))


class _MissCount(Rule):
    # avatar/stuffs:2019–2045 reads baodi_times[hole][level]. Preserve the
    # original P10 checkpoint's integer counters. Only grade 4 has a
    # documented guarantee in text_msg[304057,304059].
    def _visible(self, value, view):
        return {4: value} if view is View.OWNER else value


# market_qiugou_tab:75–104 / peddler_qiugou_tab:168–200 consume the
# request keyed by req_id. SaleServiceBase:558–563 sums buy_sales[].count.
_PURCHASE = Rule(dict, PRIVATE, keys=(str,), string_key=SALE_ID, children={
    'pub_times': _PRIVATE_INT,
}, item=Rule(dict, PRIVATE, children={
    'req_id': Rule(str, PRIVATE),
    **{k: _PRIVATE_INT for k in ('No', 'wc', 'price', 'ts', 'pub_days', 'delay')},
    'buy_sales': Rule(list, PRIVATE, item=Rule(dict, PRIVATE, children={'count': _PRIVATE_INT})),
}))


# avatar/__init__:491, avatar/stuffs:1020–1034, stuff_consts:657,825,1000.
# XinDeStuffs extends NormalStuffs. Only capacity and entries are declared.
# Keep purchase provenance in the checkpoint, never in the owner item.
class _Notes(Rule):
    def _visible(self, value, view):
        result = super()._visible(value, view)
        if view is View.OWNER:
            for key, entry in result.items():
                if key != 'capacity':
                    entry.update(ID=key, wc=entry.pop('wrap_count'), index=entry['index'] - 1)
        return result


_NOTE = replace(ITEM, children={
    **ITEM.children, 'bind': _INT,
    **{k: Rule(int, HIDDEN) for k in ('_paid_npc', '_goods', '_price', '_paid_count')},
})

ROOTS = {
    XINDE: _Notes(dict, OWN, children={'capacity': _INT}, keys=(str,), string_key=SALE_ID, item=_NOTE),
    ALARM: Rule(dict, OWN, children={
        'switch': _INT, 'alarm_clock_info': Rule(dict, OWN, children={'custom_switch': _INT})}),
    FAVORS: Rule(dict, PRIVATE, children={
        'favors_id': Rule(list, PRIVATE, item=Rule(str, PRIVATE))}),
    PLANS: Rule(dict, OWN, keys=(int,), item=_GEM_PLAN, children={
        'current_fangan': _INT, 'max_fangan': _INT, 'last_swich_ts': Rule(int, KEEP)}),
    LOCAL: Rule(dict, HIDDEN, children={
        'favors': Rule(list, HIDDEN, item=Rule(str, HIDDEN)),
    }),
}
PERMISSIONS_GROUPS = {
    XINDE: ('avatar/stuffs.StuffsBagBase',),
    ALARM: ('avatar/npc_alarm_clock.NpcAlarmClockProp',),
    FAVORS: ('avatar/sale.SaleProp', 'avatar/sale.ShenBingProp'),
    PLANS: ('avatar/diamond_fangan.DiamondFangAnProp',),
}


def extend(schema):
    children = dict(schema.children, **ROOTS)
    for key, fields in (
        # money_consts:46,227, avatar/player_base:154. Only the owner sees token 33.
        ('base', {'weapon_coins': _INT}),
        ('market_data', {'pub_purchase': _PURCHASE}),
        ('peddler_data', {'pub_purchase': _PURCHASE}),
        ('fair_lunjian', {'battle_secret_books': _BOOKS, 'has_set_secret_book': _INT}),
    ):
        if key in children:
            rule = children[key]
            children[key] = replace(rule, children={**rule.children, **fields})
    for key in ('shenbing_stuffs_data', 'shenbing_data'):
        if key in children:
            root = children[key]
            item = root.item if key == 'shenbing_stuffs_data' else root
            counts = Rule(dict, OWN, keys=(int,), item=_MissCount(int, OWN))
            updated = replace(item, children={**item.children, 'baodi_times': counts})
            children[key] = replace(root, item=updated) if root.item else updated
    return replace(schema, children=children)


def restore(data):
    # stuff_config[17].initial_num=50. Preserve an existing expanded bag.
    data.setdefault(XINDE, {}).setdefault('capacity', 50)
    if 'base' in data:
        data['base'].setdefault('weapon_coins', 0)
    alarm = data.setdefault(ALARM, {})
    alarm.setdefault('switch', 1)
    alarm.setdefault('alarm_clock_info', {}).setdefault('custom_switch', 1)
    plans = data.setdefault(PLANS, {})
    plans.setdefault('max_fangan', 1)
    plans.setdefault('current_fangan', 0)
    plans.setdefault('last_swich_ts', 0)
    private = data.setdefault(LOCAL, {})
    favorites = private.setdefault('favors', [])
    data.setdefault(FAVORS, {})['favors_id'] = list(favorites)
    if 'fair_lunjian' in data:
        fair = data['fair_lunjian']
        fair.setdefault('battle_secret_books', {})
        fair.setdefault('has_set_secret_book', 0)
    return data
