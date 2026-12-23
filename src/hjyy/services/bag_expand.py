"""TW stuff capacity expansion. See docs/tw_view_contract.md and stuffs.py:643-715."""
from collections.abc import Mapping

from .tables import TableError, positive

# common/errcode.py and common/consts/stuff_consts.py:417,1137.
OK, INVALID_PARA, LACK_GOLD, SPACE_LIMIT = 0, 3, 22, 30131
CAP_PER_EXPAND = 5

# Equip_Stuff_Type=1, Normal_Stuff_Type=3, Diamond_Stuff_Type=303.
# Each target: (stored bag root, stuff_config row, stuff_conf_expand column prefix).
TARGETS = {
    1: ('equip_stuffs_data', 1, 'equip'),
    3: ('normal_stuffs_data', 2, 'item'),
    303: ('diamond_stuffs_data', 6, 'item'),
}


def _config(tw, number):
    row = tw.get('stuff_config', number)
    if (not isinstance(row, Mapping) or row.get('no') != number
            or not positive(row.get('initial_num')) or not positive(row.get('num_cap'))
            or row['initial_num'] > row['num_cap']):
        raise TableError('stuff_config', number, reason='invalid_capacity')
    return row


def _unit(tw, number, prefix):
    rows = tw.rows.get('stuff_conf_expand')
    if not rows:
        raise TableError('stuff_conf_expand', reason='missing_expand')
    row = rows.get(number) or rows[max(rows)]
    if not isinstance(row, Mapping):
        raise TableError('stuff_conf_expand', number, reason='invalid_expand')
    unit = row.get(f'{prefix}_each_coin', 0)
    if type(unit) is not int or unit < 0:
        raise TableError('stuff_conf_expand', number, reason='invalid_expand')
    return unit


def expand(draft, tw, stuff_type, cap):
    """Apply one owner capacity purchase to a detached character draft."""
    target = TARGETS.get(stuff_type) if type(stuff_type) is int else None
    if target is None:
        return INVALID_PARA
    if type(cap) is not int or cap <= 0 or cap % CAP_PER_EXPAND:
        return INVALID_PARA
    bag_root, config_no, prefix = target
    cfg = _config(tw, config_no)
    bag = draft.get(bag_root)
    if type(bag) is not dict:
        return INVALID_PARA
    cur_cap = bag.get('capacity')
    init_cap, max_cap = cfg['initial_num'], cfg['num_cap']
    if (type(cur_cap) is not int or cur_cap < init_cap
            or (cur_cap - init_cap) % CAP_PER_EXPAND):
        return INVALID_PARA
    if cur_cap + cap > max_cap:
        return SPACE_LIMIT
    # stuffs.py:643-659,712-716,766: DiamondStuffs inherits NormalStuffs'
    # pricing base (stuff_config[2]), but its actual capacity uses row 6.
    price_base = _config(tw, 2)['initial_num'] if stuff_type == 303 else init_cap
    expand_num = (cur_cap - price_base) // CAP_PER_EXPAND
    steps = cap // CAP_PER_EXPAND
    cost = 0
    for i in range(1, steps + 1):
        cost += _unit(tw, expand_num + i, prefix) * CAP_PER_EXPAND
    base = draft.get('base')
    if type(base) is not dict:
        return INVALID_PARA
    gold = base.get('gold', 0)
    if type(gold) is not int or gold < cost:
        return LACK_GOLD
    base['gold'] = gold - cost
    bag['capacity'] = cur_cap + cap
    return OK
