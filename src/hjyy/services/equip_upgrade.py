"""TW equipment growth on a detached character copy. See docs/tw_equip_upgrade.md."""
from bisect import bisect_right
from itertools import accumulate

from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.live import FieldError
from .tables import positive
from .task_items import NORMAL_BAG, item_entries

# hexm/common/consts/equip_attr_consts.py:50–75 and common/errcode.py.
SUCCEED, FAILED = 112026, 112027
OK, INVALID, LEVEL = 0, 3, 112009
NO_EQUIP, NO_MATERIAL, BAD_MATERIAL = 112011, 112012, 112013
NOT_ENHANCE, MAX_ENHANCE, LACK_GOLD = 112014, 112015, 112016


def find_item(state, raw_id):
    # Chapter rule validation also imports the equipment schema at startup.
    from .chapter import instance_key

    key = instance_key(raw_id)
    return state[WORN].get(key) or state[BAG].get(key)


def unlocked(state, tw, rule_id):
    rule = tw.get('gameplay_opening_rule', rule_id)
    return (rule['button_id'] == 'equip' and state['base']['level'] >= rule['level']
            and not rule.get('hide') and 'need_task' not in rule)


def pay(state, cost, materials):
    """Plan every debit before touching a stack. Bound aliases are distinct templates."""
    if state['base'].get('gold', 0) < cost:
        return LACK_GOLD
    bag = state[NORMAL_BAG]
    remaining, spends = materials.copy(), {}
    for key, stack in sorted(item_entries(bag), key=lambda entry: entry[1]['index']):
        no = stack['No']
        if remaining.get(no):
            taken = min(remaining[no], stack['wrap_count'])
            remaining[no] -= taken
            spends[key] = taken
    if any(remaining.values()):
        return NO_MATERIAL
    for key, taken in spends.items():
        bag[key]['wrap_count'] -= taken
        if not bag[key]['wrap_count']:
            del bag[key]
    if cost:
        state['base']['gold'] -= cost
    return OK


def _curve(tw, row):
    mode, cap = row.get('enhanced_mode'), row.get('enhanced_max')
    if not positive(mode) or not positive(cap):
        return ()
    exp = tw.get('equip_enhance_exp', mode)
    steps = tuple(exp.get(f'exp_{i}') for i in range(1, cap + 1))
    return tuple(accumulate(steps)) if all(map(positive, steps)) else ()


def saved_fields(item, tw, row):
    """Accept legacy instances without a roll. Reject impossible level/power pairs."""
    result = {}
    if 'power' in item or 'enhance_level' in item:
        power, level = item.get('power'), item.get('enhance_level')
        curve = _curve(tw, row)
        if (not curve or type(power) is not int or not 0 <= power <= curve[-1]
                or type(level) is not int or level != bisect_right(curve, power)):
            raise FieldError((BAG,), 'invalid_enhancement')
        result.update(power=power, enhance_level=level)
    return result


def enhance(state, tw, raw_id, material, count, *, multi=False):
    item = find_item(state, raw_id)
    if item is None:
        return NO_EQUIP
    if not unlocked(state, tw, 2):
        return LEVEL
    row = tw.get('equips', item['No'])
    curve = _curve(tw, row)
    if not curve:
        return NOT_ENHANCE
    bound = tw.get('equip_enhance_limit', state['base']['level'])['enhance_max_level']
    cap = min(len(curve), bound)
    power = item.get('power', 0)
    if not positive(cap) or power >= curve[cap - 1]:
        return MAX_ENHANCE

    allowed = tw.get('stuff_subtype_map', 3)['stuff_no_list'][2]
    if multi:
        # EquipEnhance._on_btn_sure_click:723–746 builds a list of distinct pairs.
        if (type(count) is not int or count != 1 or type(material) is not list
                or not 2 <= len(material) <= len(allowed)):
            return INVALID
        lines = material
    else:
        lines = [[material, count]]
    goods = {}
    cost = added = largest = 0
    for pair in lines:
        if type(pair) is not list or len(pair) != 2 or not all(map(positive, pair)):
            return INVALID
        no, amount = pair
        if no in goods:
            return INVALID
        source = tw.rows['stuff_items'].get(no)
        if not source:
            return BAD_MATERIAL
        if (no not in allowed or source.get('type') != 3 or source.get('subtype') != 2
                or not positive(source.get('enhance_exp')) or not positive(source.get('enhance_cost'))):
            return NOT_ENHANCE
        goods[no] = amount
        cost += source['enhance_cost'] * amount
        added += source['enhance_exp'] * amount
        largest = max(largest, source['enhance_exp'])

    # Client one-click rounds the final stone up. Pair order is not click order.
    # Never consume a whole extra stone or discard power at a character-level gate.
    if power + added - largest >= curve[-1] or (cap < len(curve) and power + added > curve[cap - 1]):
        return MAX_ENHANCE
    if err := pay(state, cost, goods):
        return err
    power = min(curve[-1], power + added)
    item.update(power=power, enhance_level=bisect_right(curve, power))
    from .beginner_treasury import record_action
    record_action(state, tw, 'strengthen_num')
    return OK
