"""TW 63.1.1.79 equipment durability repair and wear.

Client evidence:
- common/consts/equip_consts: REPAIR_TYPE_NORMAL=0, REPAIR_TYPE_SPECIAL=1.
- common/errcode: ERR_LACK_GOLD=22, ERR_EQUIP_REPAIR_FAIL=17002,
  ERR_EQUIP_REPAIR_CANNOT_NORMAL=17003.
- common/misc.get_repair_sys_d:265 takes the first equip_repair_cost row whose
  equip_star, equip_level_min..max and equip_subtype cover the equip.
- bag_new/repair_handler._repair_one prices one unit (repair_requireprop_amount of
  repair_requireprop_no plus specialrepair_cost) and sends repair_all=False.
- repair_handler.equip_repair_all/_real_repair_all calls equip_repair(eid, 1, True)
  once per worn item for int((equips.durability - item.durability) / add) units,
  so a true flag with an eid covers that worn item only. An empty eid covers all.
The stock client never sends type 0; its rules follow the locked tables only.
"""
from collections import Counter
import random

from . import equipment
from .chapter import instance_key
from .task_items import NORMAL_BAG

OK = 0
LACK_GOLD = 22
FAIL = 17002
CANNOT_NORMAL = 17003
NORMAL, SPECIAL = 0, 1


def get_repair_sys_d(tw, equip_row):
    subtype, star = equip_row.get('subtype'), equip_row.get('star')
    level = equip_row.get('level_require', 0)
    for row in tw.rows['equip_repair_cost'].values():
        if (star in row['equip_star']
                and row['equip_level_min'] <= level <= row['equip_level_max']
                and subtype in row['equip_subtype']):
            return row
    return {}


def _units(template, item, add, repair_all):
    missing = item['durability_max'] - item['durability']
    if missing <= 0:
        return 0
    if not repair_all:
        return 1
    # The client counts from the template value. Never charge for more units
    # than a lowered durability_max can still take.
    return min((template - item['durability']) // add, (missing + add - 1) // add)


def _targets(state, eid, repair_all):
    bag, worn = state.get(equipment.BAG, {}), state.get(equipment.WORN, {})
    if eid in (b'', ''):
        return [item for _, item in equipment.iter_items(worn)] if repair_all else []
    key = instance_key(eid)
    if key in worn and key not in equipment.EQUIPS_DATA_CHILDREN:
        return [worn[key]]
    if not repair_all and key is not None and key != 'capacity' and key in bag:
        return [bag[key]]
    return []


def _stacks(state, number):
    bag = state.get(NORMAL_BAG, {})
    return sorted((key for key, item in bag.items() if key != 'capacity' and item['No'] == number),
                  key=lambda key: (bag[key].get('index', 0), key))


def _consume(state, number, count):
    bag = state[NORMAL_BAG]
    for key in _stacks(state, number):
        taken = min(count, bag[key]['wrap_count'])
        if taken == bag[key]['wrap_count']:
            del bag[key]
        else:
            bag[key]['wrap_count'] -= taken
        count -= taken
        if not count:
            return


def repair(state, tw, eid, repair_type, repair_all, *, rng=None):
    """Repair detached `state`; it is left untouched unless the code is OK."""
    if (type(repair_type) is not int or repair_type not in (NORMAL, SPECIAL)
            or type(repair_all) not in (bool, int) or repair_all not in (0, 1)):
        return FAIL, {}
    config = tw.get('equip_repair', 1)
    plan = []
    for item in _targets(state, eid, repair_all):
        template = tw.get('equips', item['No'])
        recipe = get_repair_sys_d(tw, template)
        if not recipe:
            continue
        units = _units(template['durability'], item, recipe['repair_add_durability'], repair_all)
        if (repair_type == NORMAL and (units or not repair_all)
                and item['durability_max'] <= config['durability_need_special']):
            return CANNOT_NORMAL, {}
        if units:
            plan.append((item, recipe, units))
    if not plan:
        return FAIL, {}

    gold, materials = 0, Counter()
    for _, recipe, units in plan:
        if repair_type == NORMAL:
            gold += units * recipe['repair_cost']
            continue
        amount = units * recipe['repair_requireprop_amount']
        materials[recipe['repair_requireprop_no']] += amount
        # repair_handler._try_load_confirm_float: specialrepair_cost per material.
        gold += amount * recipe['specialrepair_cost']
    if state['base'].get('gold', 0) < gold:
        return LACK_GOLD, {}
    bag = state.get(NORMAL_BAG, {})
    for number, count in materials.items():
        if sum(bag[key]['wrap_count'] for key in _stacks(state, number)) < count:
            return FAIL, {}

    rng = rng or random
    state['base']['gold'] = state['base'].get('gold', 0) - gold
    for number, count in materials.items():
        _consume(state, number, count)
    for item, recipe, units in plan:
        for _ in range(units):
            if repair_type == NORMAL and rng.random() < config['broken_rate']:
                item['durability_max'] = max(1, item['durability_max'] - config['broken_value'])
            item['durability'] = min(item['durability_max'],
                                     item['durability'] + recipe['repair_add_durability'])
    return OK, {}


def apply_combat_wear(state, tw, *, died=False, rng=None):
    """Wear worn equipment and return the changed keys. Combat does not call this yet.

    equip_repair[1] carries one rate and amount and no death-specific value, so
    `died` changes nothing until client or server evidence supplies one.
    """
    config, rng = tw.get('equip_repair', 1), rng or random
    changed = []
    for key, item in equipment.iter_items(state.get(equipment.WORN, {})):
        if item['durability'] > 0 and rng.random() < config['durability_decrease_rate']:
            item['durability'] = max(0, item['durability'] - config['durability_decrease_num'])
            changed.append(key)
    return changed
