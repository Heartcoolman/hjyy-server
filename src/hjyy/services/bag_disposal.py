"""TW 63.1.1.79 ordinary-bag discard and bulk recycling."""
from copy import deepcopy

from . import shop
from .chapter import instance_key
from .task_items import BAG, NORMAL_BAG

OK = 0
BAD_COUNT = 105077
BAD_INPUT = 105094
BAD_ID = 105096
BAD_ITEM = 105097
CANNOT_SELL = 105107
DISCARD, SELL, THROW = 2, 5, 9
BTN_DISCARD, BTN_SELL = 50, 16


def _has_button(tw, item_no, func_id):
    row = tw.rows.get('stuff_items', {}).get(item_no)
    cfg = (tw.rows.get('stuff_button_config', {}).get(row.get('click_button_config'))
           if row else None)
    return bool(cfg) and any(cfg.get(f'button{i}_function') == func_id for i in range(1, 7))


def _ordinary(state):
    bag = state.get(NORMAL_BAG)
    return bag if type(bag) is dict else None


def throw_one(state, tw, raw_id):
    key = instance_key(raw_id)
    bag = _ordinary(state)
    if (key is None or bag is None or key not in bag
            or key in state.get(BAG, {})):
        return BAD_ID
    stack = bag[key]
    if type(stack) is not dict or not _has_button(tw, stack.get('No'), BTN_DISCARD):
        return BAD_ITEM
    del bag[key]
    return OK


def throw_multi(state, tw, raw_ids):
    bag = _ordinary(state)
    capacity = bag.get('capacity', 40) if bag is not None else 40
    if type(raw_ids) is not list or not 0 < len(raw_ids) <= capacity:
        return BAD_COUNT, []
    keys, seen = [], set()
    for raw_id in raw_ids:
        key = instance_key(raw_id)
        if key is None or key in seen:
            return BAD_INPUT, []
        seen.add(key)
        keys.append(key)
    if bag is None:
        return BAD_ID, []
    for key in keys:
        if key not in bag or key in state.get(BAG, {}):
            return BAD_ID, []
        stack = bag[key]
        if type(stack) is not dict or not _has_button(tw, stack.get('No'), BTN_DISCARD):
            return BAD_ITEM, []
    for key in keys:
        del bag[key]
    return OK, [OK] * len(raw_ids)


def sell_multi(state, bag, entries):
    normal = _ordinary(state)
    capacity = normal.get('capacity', 40) if normal is not None else 40
    if type(entries) is not list or not 0 < len(entries) <= capacity:
        return BAD_COUNT, []
    parsed, seen = [], set()
    for entry in entries:
        if type(entry) not in (list, tuple) or len(entry) != 2:
            return BAD_INPUT, []
        raw_id, count = entry
        key = instance_key(raw_id)
        if key is None or key in seen:
            return BAD_INPUT, []
        if type(count) is not int or count <= 0:
            return BAD_COUNT, []
        seen.add(key)
        parsed.append((raw_id, count))
    if normal is None:
        return BAD_ID, []
    working = deepcopy(state)
    for raw_id, count in parsed:
        err = shop.sell(working, bag, raw_id, count)
        if err != OK:
            return err, []
    state.clear()
    state.update(working)
    return OK, [OK] * len(entries)
