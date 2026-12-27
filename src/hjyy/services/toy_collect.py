"""TW story_collect ToyStuffs. Server-only draft, invariant under the character lock."""
import time
from collections.abc import Mapping
from uuid import uuid4

from hjyy.sync import equipment
from . import diamonds, item_routing
from .task_items import BAG as TASK_BAG, NORMAL_BAG, item_entries

# common/consts/story_collect_consts.py.
E_COLLECT_TOY = 4
ERR_OK = 1
ERR_ALREADY = 2
ERR_NOT_HAS_TOY_IN_BAG = 3
ERR_HAS_TOY_IN_TIANJI = 4
ERR_TOY_SYSD_ERROR = 6

TOYS = 'toy_stuffs_data'
STORY = 'story_collect'
TOY_CONFIG = 7
ID_ATTEMPTS = 16
_BAGS = (NORMAL_BAG, TOYS, TASK_BAG, diamonds.BAG, equipment.BAG, equipment.WORN)


def _toy_capacity(tw):
    row = tw.get('stuff_config', TOY_CONFIG)
    capacity = row.get('initial_num') if isinstance(row, Mapping) else None
    return capacity if type(capacity) is int and capacity > 0 else None


def _new_key(draft):
    used = set()
    for root in _BAGS:
        bag = draft.get(root)
        if type(bag) is dict:
            used.update(key for key in bag if key != 'capacity')
    for _ in range(ID_ATTEMPTS):
        key = uuid4().hex[:24]
        if key not in used:
            return key
    return None


def collect(draft, tw, stuff_no):
    """Move one collected toy from the ordinary bag into ToyStuffs, atomically."""
    rows = tw.rows.get('toy_items', {})
    row = rows.get(stuff_no) if type(stuff_no) is int else None
    if not isinstance(row, Mapping) or not row.get('toy_type'):
        return ERR_TOY_SYSD_ERROR
    toy_cap = _toy_capacity(tw)
    if toy_cap is None:
        return ERR_TOY_SYSD_ERROR
    raw_toys = draft.get(TOYS)
    if raw_toys is not None and type(raw_toys) is not dict:
        return ERR_TOY_SYSD_ERROR
    raw_story = draft.get(STORY)
    if raw_story is not None and type(raw_story) is not dict:
        return ERR_TOY_SYSD_ERROR
    if any(isinstance(item, Mapping) and item.get('No') == stuff_no
           for key, item in (raw_toys or {}).items() if key != 'capacity'):
        return ERR_HAS_TOY_IN_TIANJI
    collected = (raw_story or {}).get('toy_collected', {})
    if type(collected) is not dict:
        return ERR_TOY_SYSD_ERROR
    if stuff_no in collected:
        return ERR_HAS_TOY_IN_TIANJI
    notify = (raw_story or {}).get('toy_collect_notify')
    if notify is not None and type(notify) is not dict:
        return ERR_TOY_SYSD_ERROR
    bag = draft.get(NORMAL_BAG)
    if type(bag) is not dict:
        return ERR_NOT_HAS_TOY_IN_BAG
    stacks = [(key, item) for key, item in item_entries(bag)
              if isinstance(item, Mapping) and item.get('No') == stuff_no
              and type(item.get('wrap_count')) is int and item['wrap_count'] >= 1]
    if not stacks:
        return ERR_NOT_HAS_TOY_IN_BAG
    stacks.sort(key=lambda pair: pair[1].get('index', 0))
    bag_key, stack = stacks[0]
    capacity = (raw_toys or {}).get('capacity', toy_cap)
    if type(capacity) is not int or capacity <= 0:
        return ERR_TOY_SYSD_ERROR
    used = {item.get('index') for key, item in (raw_toys or {}).items()
            if key != 'capacity' and isinstance(item, Mapping)}
    slot = next((index for index in range(1, capacity + 1) if index not in used), None)
    if slot is None:
        return ERR_TOY_SYSD_ERROR
    new_key = _new_key(draft)
    if new_key is None:
        return ERR_TOY_SYSD_ERROR
    root = item_routing.destination(tw, stuff_no, collect=True)
    toys = draft.setdefault(root, {'capacity': toy_cap})
    toys.setdefault('capacity', toy_cap)
    story = draft.setdefault(STORY, {'toy_collected': {}, 'toy_collect_notify': {}})
    story.setdefault('toy_collected', {})
    story.setdefault('toy_collect_notify', {})
    stack['wrap_count'] -= 1
    if not stack['wrap_count']:
        del bag[bag_key]
    toys[new_key] = {'No': stuff_no, 'index': slot, 'wrap_count': 1,
                     'stuff_add_ts': int(time.time())}
    story['toy_collected'][stuff_no] = 1
    story['toy_collect_notify'][stuff_no] = 1
    return ERR_OK


def clear_notify(draft, tw, toy_nos):
    """Remove red-dot entries; return whether any persisted key was deleted."""
    if (type(toy_nos) is not list or not 1 <= len(toy_nos) <= 200
            or any(type(no) is not int for no in toy_nos)):
        return False
    story = draft.get(STORY)
    if type(story) is not dict:
        return False
    notify = story.get('toy_collect_notify')
    if type(notify) is not dict:
        return False
    changed = False
    for no in toy_nos:
        if no in notify:
            del notify[no]
            changed = True
    return changed


def placement(tw, toys, story, key):
    """stuff_func.put_interact_com_in_water:1163-1184 sends toyID, not No.

    A collection entry and a live ToyStuffs instance must refer to the same
    reusable toy. Never fall back to the ordinary bag or mint a replacement.
    """
    stack = toys.get(key)
    if not isinstance(stack, Mapping) or stack.get('wrap_count') != 1:
        return None
    no = stack.get('No')
    toy = tw.rows['toy_items'].get(no, {})
    item = tw.rows['stuff_items'].get(no, {})
    if (toy.get('toy_type') and story.get('toy_collected', {}).get(no)
            and item.get('if_deduct') and item.get('CD', 0) > 0
            and item.get('interact_stuff_no')
            and toy.get('interact_stuff_no') == item['interact_stuff_no']):
        return stack
