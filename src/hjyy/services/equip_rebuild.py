"""TW equipment rebuild (重铸) and heirloom conversion (传世). server-only draft.

Client evidence:
- equip_studio_service.equip_rebuild(equip_id, use_protector) / equip_rebuild_confirm(equip_id);
  gameplay_opening_rule[58] (equip_consts.EQUIP_REBUILD_GAME_ID); equips columns
  can_rebuild, rebuild_cost_*, rebuild_protecter_*; stuff_items[359001].describe_str says
  the protector keeps attributes from dropping and always improves them. The client reads
  the pending roll from item.REBUILD_BASE_ATTR (equip_rebuild.py:223,348).
- equip_attr_service.equip_chuanshi → rpc_cs_equip(equip_id);
  gameplay_opening_rule[65] (equip_consts.EQUIP_CHUANSHI); equips.cs_no is the target
  (equip_chuanshi.py:262 uses sys_d['cs_no']), cs_cost/cs_gold the price, and
  equip_chuanshi.py:520 _get_upgrade_prop_value maps the attributes.

SERVER_DRAFT_POLICY: the roll distribution (uniform, as Equip.init_base_attr) and keeping
power/refine/diamonds/stage across 传世 are server rules the client does not show.

The item schema (sync/equipment.py) declares REBUILD_BASE_ATTR(_RATE) with the
TW flags, and equipment.validate accepts them through ``saved_fields``. A
preview stores the pending roll without touching BASE_ATTR; confirm replaces
BASE_ATTR(_RATE) with it, clears both pending fields and charges nothing more.
"""
from bisect import bisect_right
import math
import random

from hjyy.sync.equipment import ATTRS, BAG, WORN
from hjyy.sync.live import FieldError
from . import equipment, equip_growth as growth, equip_upgrade as upgrade
from .tables import positive
from .task_items import NORMAL_BAG, item_entries

# equip_attr_consts.
OK, INVALID = 0, 3
LEVEL_NOT_OPEN, NO_EQUIP, NO_MATERIAL, NO_MATERIAL_INFO = 112009, 112011, 112012, 112013
NOT_ENOUGH_GOLD, EQUIP_LEVEL_GT = 112016, 112025
CAN_NOT_REBUILD, REBUILD_STUFF, REBUILD_NO_ATTRS, REBUILD_PROTECTOR = 112318, 112319, 112320, 112321
REBUILD_ATTRS_FULL = 113345

REBUILD_RULE, CHUANSHI_RULE = 58, 65
PENDING, PENDING_RATE = 'REBUILD_BASE_ATTR', 'REBUILD_BASE_ATTR_RATE'


def _open(state, tw, rule_id):
    # Both rows use button_id 'making', not the 'equip' tab of the older features.
    return growth.unlocked_rule(state, tw, rule_id, 'making')


def _bounds(row, key, rolled):
    """EquipAttrManager._equip_attr_restrict:780, as equipment._attributes applies it."""
    low, high = row.get(key + '_MIN'), row.get(key + '_MAX')
    if not low or not high:
        return None
    if key in ('P_ATK_MAX', 'M_ATK_MAX'):
        low = max(low, rolled.get(key[:-3] + 'MIN', low))
    return tuple(sorted((low, high)))


def saved_fields(item, tw, row):
    """Accept an instance without a pending roll. Reject one outside the template."""
    if PENDING not in item and PENDING_RATE not in item:
        return {}
    pending = item.get(PENDING)
    if not row.get('can_rebuild') or type(pending) is not dict:
        raise FieldError((BAG,), 'invalid_rebuild')
    if not pending and not item.get(PENDING_RATE):
        return {PENDING: {}, PENDING_RATE: {}}
    attrs, rates = equipment._attributes(row, pending)
    return {PENDING: attrs, PENDING_RATE: rates}


def _roll(row, current, protected, rng):
    """One new BASE_ATTR. Returns None when the protector has nothing left to raise."""
    desired, room = {}, []
    for key in ATTRS:
        bounds = _bounds(row, key, desired)
        if bounds is None:
            continue
        low, high = bounds
        if protected:
            low = min(high, max(low, current.get(key, low)))
            if current.get(key, 0) < high:
                room.append(key)
        desired[key] = rng.randint(low, high)
    if protected:
        if not room:
            return None
        if not any(desired[key] > current.get(key, 0) for key in room):
            key = rng.choice(room)
            high = _bounds(row, key, desired)[1]
            desired[key] = rng.randint(max(desired[key], current.get(key, 0) + 1), high)
    return desired


def preview(state, tw, raw_id, use_protector, *, rng=random):
    """Charge one rebuild and store the pending roll. ``state`` is untouched on any error."""
    if type(use_protector) not in (bool, int) or use_protector not in (0, 1):
        return INVALID
    if not _open(state, tw, REBUILD_RULE):
        return LEVEL_NOT_OPEN
    found = growth._locate(state, raw_id)
    if found is None:
        return NO_EQUIP
    key, item, container = found
    row = growth._row(tw, item)
    if not row or not row.get('can_rebuild'):
        return CAN_NOT_REBUILD

    stuff = (row.get('rebuild_cost_stuff_no'), row.get('rebuild_cost_stuff_num'))
    guard = (row.get('rebuild_protecter_no'), row.get('rebuild_protecter_num'))
    coin = row.get('rebuild_cost_coin') or 0
    if (not all(map(positive, stuff)) or type(coin) is not int or coin < 0
            or use_protector and not all(map(positive, guard))):
        return CAN_NOT_REBUILD
    # Check the two material kinds apart: the client has one message for each.
    held = {}
    for _key, stack in item_entries(state.get(NORMAL_BAG) or {}):
        held[stack['No']] = held.get(stack['No'], 0) + stack['wrap_count']
    if held.get(stuff[0], 0) < stuff[1]:
        return REBUILD_STUFF
    if use_protector and held.get(guard[0], 0) < guard[1]:
        return REBUILD_PROTECTOR
    goods = dict([stuff])
    if use_protector:
        goods[guard[0]] = goods.get(guard[0], 0) + guard[1]

    desired = _roll(row, item.get('BASE_ATTR') or {}, use_protector, rng)
    if desired is None:
        return REBUILD_ATTRS_FULL
    bound = growth._uses_bound_material(state, tw, goods)
    trial = growth._trial(state)
    target = trial[container][key]
    try:
        target[PENDING], target[PENDING_RATE] = equipment._attributes(row, desired)
        if bound:
            target['bind'] = 1
        # Fails while the schema cannot hold a pending roll, before anything is paid.
        equipment.validate(trial, tw)
    except FieldError:
        return CAN_NOT_REBUILD
    err = upgrade.pay(trial, coin, goods)
    if err:
        return NOT_ENOUGH_GOLD if err == upgrade.LACK_GOLD else err
    growth._commit(state, trial)
    return OK


def confirm(state, tw, raw_id):
    """Replace BASE_ATTR with the pending roll."""
    found = growth._locate(state, raw_id)
    if found is None:
        return NO_EQUIP
    key, item, container = found
    if not item.get(PENDING) or not item.get(PENDING_RATE):
        return REBUILD_NO_ATTRS
    trial = growth._trial(state)
    target = trial[container][key]
    target['BASE_ATTR'], target['BASE_ATTR_RATE'] = target[PENDING], target[PENDING_RATE]
    target[PENDING], target[PENDING_RATE] = {}, {}
    try:
        equipment.validate(trial, tw)
    except FieldError:
        return CAN_NOT_REBUILD
    growth._commit(state, trial)
    return OK


def converted_attrs(old_row, new_row, current):
    """equip_chuanshi.py:520 _get_upgrade_prop_value: keep each attribute's percentile."""
    desired = {}
    for key in ATTRS:
        bounds = _bounds(new_row, key, desired)
        if bounds is None:
            continue
        value = current.get(key, 0)
        old_low = old_row.get(key + '_MIN', value)
        old_high = old_row.get(key + '_MAX', value + 1)
        rate = (value - old_low) * 100.0 / (old_high - old_low) if old_high > old_low else 0
        new_low, new_high = new_row[key + '_MIN'], new_row[key + '_MAX']
        # Python 2 round() is half-up for the non-negative values that survive the clamp.
        scaled = int(math.floor(new_low + (new_high - new_low) * rate / 100.0 + 0.5))
        desired[key] = min(bounds[1], max(bounds[0], scaled))
    return desired


def chuanshi(state, tw, raw_id):
    """Turn one owned cs source into its equips.cs_no heirloom, keeping the instance ID."""
    if not _open(state, tw, CHUANSHI_RULE):
        return LEVEL_NOT_OPEN
    found = growth._locate(state, raw_id)
    if found is None:
        return NO_EQUIP
    key, item, container = found
    row = growth._row(tw, item)
    if not row:
        return NO_EQUIP
    target_no, pairs, coin = row.get('cs_no'), row.get('cs_cost'), row.get('cs_gold')
    if not positive(target_no) or type(pairs) not in (list, tuple) or not positive(coin):
        return NO_MATERIAL_INFO
    goods = growth._pair_goods(pairs)
    if not goods:
        return NO_MATERIAL_INFO
    try:
        target_row = equipment._template(tw, target_no)
    except FieldError:
        return NO_MATERIAL_INFO
    if target_row.get('subtype') != row.get('subtype'):
        return INVALID
    base = state['base']
    school = target_row.get('school_require', 0)
    if container == WORN and (base['level'] < target_row.get('level_require', 0)
                              or school > 0 and school != base.get('school')):
        return EQUIP_LEVEL_GT

    bound = growth._uses_bound_material(state, tw, goods)
    trial = growth._trial(state)
    new = trial[container][key]
    try:
        new['No'] = target_no
        new['durability_max'] = target_row['durability']
        new['durability'] = min(item.get('durability', target_row['durability']),
                                target_row['durability'])
        new['BASE_ATTR'], new['BASE_ATTR_RATE'] = equipment._attributes(
            target_row, converted_attrs(row, target_row, item.get('BASE_ATTR') or {}))
        if 'power' in item or 'enhance_level' in item:
            curve = upgrade._curve(tw, target_row)
            if curve:
                new['power'] = min(curve[-1], max(0, item.get('power', 0)))
                new['enhance_level'] = bisect_right(curve, new['power'])
            else:
                new.pop('power', None)
                new.pop('enhance_level', None)
        if any(k in new for k in growth._REFINE_KEYS):
            limits = growth._refine_limits(tw, target_row)
            current = growth._clamp_refine(new.get('refine_info') or {}, limits)
            pending = growth._clamp_refine(new.get('refine_info_new') or {}, limits)
            if current is None or pending is None:
                return EQUIP_LEVEL_GT
            new['refine_info'], new['refine_info_new'] = current, pending
        if 'stage' in new:
            new['stage'] = min(new['stage'], max(1, target_row.get('upstep_num') or 1))
        # A pending rebuild roll belongs to the old template.
        new.pop(PENDING, None)
        new.pop(PENDING_RATE, None)
        if target_row.get('bind_type') == 2 or bound:
            new['bind'] = 1
        equipment.validate(trial, tw)
    except FieldError:
        return NO_MATERIAL_INFO
    err = upgrade.pay(trial, coin, goods)
    if err:
        return NOT_ENOUGH_GOLD if err == upgrade.LACK_GOLD else err
    growth._commit(state, trial)
    return OK
