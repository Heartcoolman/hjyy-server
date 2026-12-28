"""TW 1-69 equipment inherit, upgrade, compound and upstage. server-only draft.

Every entry point validates and applies its changes on a private trial copy first
and writes back only after both ``equipment.validate`` and ``equip_upgrade.pay``
succeed, so a rejected RPC leaves the caller's state byte-identical.
"""
from bisect import bisect_right
from collections import Counter
from copy import deepcopy
from random import randint

from hjyy.sync.equipment import ATTRS, BAG, WORN
from hjyy.sync.p9_equip_deep import EQUIPS_DATA_CHILDREN
from hjyy.sync.live import FieldError
from . import equipment, equip_refine as refine, equip_upgrade as _enhance
from .tables import positive
from .task_items import NORMAL_BAG, item_entries

# hexm/common/consts/equip_attr_consts.py:122-150,60-67 and equip_attr_manager.py:40.
SUCCEED, FAILED = 112026, 112027
OK, INVALID = 0, 3
LEVEL, LEVEL_NOT_OPEN = 112009, 112009
BAG_NOT_ENOUGH = 112010
NO_EQUIP, NO_MATERIAL, NO_MATERIAL_INFO = 112011, 112012, 112013
NOT_ENHANCE, ENHANCE_TOO_HIGH, NOT_ENOUGH_GOLD = 112014, 112015, 112016
BAG_TOO_FULL = 112019
INHERIT_EMPTY, EQUIP_LEVEL_GT = 112024, 112025
INHERIT_SLOT = 118686  # text_msg: 部位不同，无法进行继承
EQUIP_MAX_STAGE = 112085
# equip_attr_consts.INHERIT_INDEX_LIMIT == 11 and get_inherit_cost:40 (xrange(1, 12)).
INHERIT_INDEX_LIMIT = 11

_REFINE_KEYS = ('refine_info', 'refine_info_new', 'limit_refine_last_ts', 'limit_refine_count')


def unlocked_rule(state, tw, rule_id, expected_button='equip'):
    rule = tw.rows.get('gameplay_opening_rule', {}).get(rule_id)
    level = state.get('base', {}).get('level') if type(state) is dict else None
    return bool(rule and rule.get('button_id') == expected_button and type(level) is int
                and level >= rule.get('level', 0) and not rule.get('hide') and 'need_task' not in rule)


def unlocked(state, tw, rule_id, expected_button='equip'):
    return unlocked_rule(state, tw, rule_id, expected_button)


def _key_of(raw):
    """Match stored instance keys from wire bytes, base64 IDs, or direct test keys."""
    if type(raw) is str:
        return raw if raw != 'capacity' else None
    if type(raw) is bytes:
        try:
            text = raw.decode('ascii')
        except UnicodeDecodeError:
            return None
        return text if text and text != 'capacity' else None
    return None


def _locate(state, raw_id):
    key = _key_of(raw_id)
    if key is None or key in EQUIPS_DATA_CHILDREN:
        return None
    for container_name in (WORN, BAG):
        container = state.get(container_name)
        if type(container) is dict and key in container and type(container[key]) is dict:
            return key, container[key], container_name
    return None


def _trial(state):
    trial = dict(state)
    trial['base'] = dict(state['base'])
    for name in (BAG, WORN, NORMAL_BAG):
        if name in state and type(state[name]) is dict:
            trial[name] = {k: v.copy() if type(v) is dict else deepcopy(v)
                           for k, v in state[name].items()}
    # Nested dicts mutated by item writes (refine_info, BASE_ATTR, BASE_ATTR_RATE)
    # must never alias the caller's item dictionaries.
    for name in (BAG, WORN):
        for k, v in trial.get(name, {}).items():
            if type(v) is dict:
                trial[name][k] = deepcopy(v)
    return trial


def _commit(state, trial, *, add_key=None):
    """Copy only bag/worn/gold and changed normal-bag stacks back in place."""
    for name in (BAG, WORN):
        target, source = state[name], trial[name]
        for key in list(target):
            if key != 'capacity' and key not in source:
                del target[key]
        for key, value in source.items():
            if key == 'capacity':
                continue
            if key not in target or key in EQUIPS_DATA_CHILDREN:
                target[key] = deepcopy(value)
            else:
                target[key].clear()
                target[key].update(deepcopy(value))
    if 'gold' in trial['base']:
        state['base']['gold'] = trial['base']['gold']
    old, new = state.get(NORMAL_BAG), trial.get(NORMAL_BAG)
    if type(old) is dict and type(new) is dict:
        for key in list(old):
            if key not in ('capacity', 'count') and key not in new:
                del old[key]
        for key, stack in item_entries(new):
            if key in old:
                old[key]['wrap_count'] = stack['wrap_count']
            else:
                old[key] = deepcopy(stack)


def _row(tw, item):
    return tw.rows.get('equips', {}).get(item.get('No'))


def _uses_bound_material(state, tw, goods):
    """Preview the exact stacks ``pay`` consumes. Preview-only stacks with
    ``bind == 1`` or TW ``bind_on_gift == 1`` templates propagate binding."""
    remaining = dict(goods)
    bag = state.get(NORMAL_BAG, {})
    if type(bag) is not dict:
        return False
    bound = False
    for _key, stack in sorted(item_entries(bag), key=lambda entry: entry[1].get('index', 0)):
        if type(stack) is not dict:
            continue
        no = stack.get('No')
        need = remaining.get(no, 0)
        have = stack.get('wrap_count', 0)
        if need and type(have) is int and have > 0:
            template = tw.rows.get('stuff_items', {}).get(no) or {}
            if stack.get('bind') == 1 or template.get('bind_on_gift') == 1:
                bound = True
            remaining[no] -= min(need, have)
    return bound


def _pair_goods(pairs):
    goods = Counter()
    for no, amount in pairs:
        if not positive(no) or not positive(amount):
            return None
        goods[no] += amount
    return dict(goods)


def _curve_cap(tw, state, row):
    curve = _enhance._curve(tw, row)
    if not curve:
        return curve, 0
    limit = tw.rows.get('equip_enhance_limit', {}).get(state['base']['level']) or {}
    bound = limit.get('enhance_max_level', state['base']['level'])
    cap = max(1, min(len(curve), bound)) if positive(bound) else len(curve)
    return curve, cap


def _refine_limits(tw, row):
    limits = {}
    for mode in tw.rows.get('refine_attr', {}):
        detail = refine._detail(tw, row, mode)
        if detail:
            for i in range(1, 31):
                if detail.get(f'item_weight_{i}'):
                    prop = detail[f'item_prop_{i}']
                    limits.setdefault(prop, []).append((detail[f'item_min_{i}'], detail[f'item_max_{i}']))
    return limits


def _clamp_refine(entries, limits):
    """Clamp line values into the target template's legal intervals.

    All ``refine_attr`` modes aggregate to contiguous intervals per property
    (verified across all 22 ``refine_data`` level rows); unknown properties
    cannot be placed on the target at all.
    """
    if not limits:
        return deepcopy(entries) if entries else {}
    result = {}
    for slot, pair in entries.items():
        prop, value = pair
        if prop not in limits:
            return None
        best = None
        for lo, hi in limits[prop]:
            cand = min(max(value, lo), hi)
            if best is None or abs(cand - value) < abs(best - value):
                best = cand
        result[slot] = [prop, best]
    return result


# ---------------------------------------------------------------------------
# Lv22 Equipment Inherit: gameplay_opening_rule[7], rpc_inherit_equip
# ---------------------------------------------------------------------------

def inherit(state, tw, *args):
    """8 args: (ID_old, ID_new, power, refine, refine_enhance, old_slots, new_slots, inherit_id).
    12 args: (..., power, refine, refine_enhance, purify, jingzhuo, old_plan, new_plan,
              old_slots, new_slots, inherit_id).
    arg0 is always the source (old equipment, ``_equip2`` in EquipInherit:947)
    and arg1 is the target (new equipment, ``_equip1``).
    """
    if len(args) == 8:
        old_id, new_id, power, do_refine, refine_enhance, old_slots, new_slots, _inherit_id = args
        purify, jingzhuo, old_plan, new_plan = False, False, 0, 0
    elif len(args) == 12:
        (old_id, new_id, power, do_refine, refine_enhance, purify, jingzhuo,
         old_plan, new_plan, old_slots, new_slots, _inherit_id) = args
    else:
        return INVALID
    if not unlocked_rule(state, tw, 7, 'equip'):
        return LEVEL_NOT_OPEN
    if type(old_slots) not in (list, tuple) or type(new_slots) not in (list, tuple):
        return INVALID
    flags = (power, do_refine, refine_enhance, purify, jingzhuo)
    if any(type(f) not in (bool, int) or f not in (0, 1, True, False) for f in flags):
        return INVALID
    if type(old_plan) is not int or type(new_plan) is not int:
        return INVALID

    found_old, found_new = _locate(state, old_id), _locate(state, new_id)
    if found_old is None or found_new is None:
        return NO_EQUIP
    old_key, old_item, _ = found_old
    new_key, new_item, _ = found_new
    if old_key == new_key:
        return INHERIT_EMPTY

    # 1-69 does not open teji/purify/refine-enhance/jingzhuo inheritance. Never
    # charge for them and never claim to transfer skills we do not model.
    if old_slots or new_slots or refine_enhance or purify or jingzhuo:
        return INHERIT_EMPTY

    old_row, new_row = _row(tw, old_item), _row(tw, new_item)
    if old_row is None or new_row is None:
        return NO_EQUIP
    if old_row['subtype'] != new_row['subtype']:
        return INHERIT_SLOT

    transfer_power = bool(power)
    transfer_refine = bool(do_refine)
    if not transfer_power and not transfer_refine:
        return INHERIT_EMPTY
    if transfer_refine and (old_plan != 0 or new_plan != 0):
        return INVALID

    old_power = old_item.get('power', 0)
    if transfer_power:
        if type(old_power) is not int or old_power <= 0:
            # check_inherit_valid:355 marks power_valid=False when power == 0.
            return INHERIT_EMPTY
        new_curve, cap = _curve_cap(tw, state, new_row)
        if not new_curve:
            return EQUIP_LEVEL_GT
        new_power = min(new_curve[cap - 1], old_power)
        # EquipInherit.on_inherit_confirm:1001 supplies flags, no approval
        # to discard a stronger target. Compare after the target curve cap.
        if new_power <= new_item.get('power', 0):
            return INHERIT_EMPTY

    refine_info = old_item.get('refine_info') or {}
    refine_new = old_item.get('refine_info_new') or {}
    if transfer_refine:
        if type(refine_info) is not dict or not refine_info or old_plan != 0:
            return INHERIT_EMPTY
        if not _refine_limits(tw, new_row):
            return EQUIP_LEVEL_GT
        limits = _refine_limits(tw, new_row)
        mapped = _clamp_refine(refine_info, limits)
        if mapped is None:
            return EQUIP_LEVEL_GT
        mapped_new = _clamp_refine(refine_new, limits) if type(refine_new) is dict else None
        if mapped_new is None:
            mapped_new = {}

    trial = _trial(state)
    t_old = trial[WORN].get(old_key) or trial[BAG].get(old_key)
    t_new = trial[WORN].get(new_key) or trial[BAG].get(new_key)

    if transfer_power:
        t_old.pop('power', None)
        t_old.pop('enhance_level', None)
        t_new['power'] = new_power
        t_new['enhance_level'] = bisect_right(new_curve, new_power)
    if transfer_refine:
        # inherit_refine:283 moves refine_info + refine_info_new and clears source.
        t_new['refine_info'] = mapped
        t_new['refine_info_new'] = mapped_new
        t_new['limit_refine_last_ts'] = int(t_old.get('limit_refine_last_ts') or 1)
        t_new['limit_refine_count'] = int(t_old.get('limit_refine_count') or 1)
        if t_new['limit_refine_last_ts'] <= 0:
            t_new['limit_refine_last_ts'] = 1
        if t_new['limit_refine_count'] <= 0:
            t_new['limit_refine_count'] = 1
        t_old['refine_info'] = {}
        t_old['refine_info_new'] = {}
        t_old['limit_refine_last_ts'] = max(1, int(t_old.get('limit_refine_last_ts') or 1))
        t_old['limit_refine_count'] = max(1, int(t_old.get('limit_refine_count') or 1))

    if old_item.get('bind') == 1:
        t_new['bind'] = 1

    level = new_row.get('level_require', 1)
    cost_row = None
    for idx in range(1, INHERIT_INDEX_LIMIT + 1):
        row = tw.rows.get('inherit_cost', {}).get(idx) or {}
        if row.get('level_min', 0) <= level <= row.get('level_max', 0):
            cost_row = row
            break
    if cost_row is None:
        return INVALID
    cost = ((cost_row.get('inherit_enhance_cost', 0) if transfer_power else 0)
            + (cost_row.get('inherit_refining_cost', 0) if transfer_refine else 0))

    try:
        equipment.validate(trial, tw)
    except FieldError:
        return EQUIP_LEVEL_GT
    err = _enhance.pay(trial, cost, {})
    if err == _enhance.LACK_GOLD:
        return NOT_ENOUGH_GOLD
    if err:
        return err
    _commit(state, trial)
    return OK


# ---------------------------------------------------------------------------
# Lv28 Equipment Upgrade: gameplay_opening_rule[8], rpc_upgrade_equip
# ---------------------------------------------------------------------------

def _rerolled_attrs(target_row, old_item):
    """Keep BASE_ATTR_RATE factors (Equip.init_base_attr:190) on the new template."""
    old_rates = old_item.get('BASE_ATTR_RATE') or {}
    old_attrs = old_item.get('BASE_ATTR') or {}
    desired = {}
    for key in ATTRS:
        low, high = target_row.get(key + '_MIN'), target_row.get(key + '_MAX')
        if not low or not high:
            continue
        if key in ('P_ATK_MAX', 'M_ATK_MAX'):
            low = max(low, desired.get(key[:-3] + 'MIN', low))
        low, high = sorted((low, high))
        factor = old_rates.get(key, old_rates.get(key + '_rat'))
        if type(factor) in (int, float) and 0.0 <= factor <= 1.0:
            # equip_random_attr_value:750 uses round(min + (max - min) * factor).
            value = min(high, max(low, int(round(low + (high - low) * factor))))
        else:
            prev = old_attrs.get(key)
            value = min(high, max(low, prev)) if type(prev) is int else randint(low, high)
        desired[key] = value
    attrs, rates = equipment._attributes(target_row, desired)
    return attrs, rates


def upgrade(state, tw, raw_id):
    if not unlocked_rule(state, tw, 8, 'equip'):
        return LEVEL_NOT_OPEN
    found = _locate(state, raw_id)
    if found is None:
        return NO_EQUIP
    key, item, container_name = found
    row = _row(tw, item)
    target_no = row.get('upgrade_target_equip_no') if row else None
    if not positive(target_no):
        return NO_EQUIP
    try:
        target_row = equipment._template(tw, target_no)
    except FieldError:
        return NO_EQUIP
    if target_row.get('subtype') != row.get('subtype'):
        return INVALID
    base = state['base']
    school = row.get('school_require', 0)
    target_school = target_row.get('school_require', 0)
    if (base.get('level', 0) < target_row.get('level_require', 1)
            or (school not in (0, None) and school != base.get('school'))
            or target_school not in (0, None) and target_school != base.get('school')):
        return EQUIP_LEVEL_GT

    mat_nos = row.get('upgrade_material_no') or ()
    mat_nums = row.get('upgrade_material_amount') or ()
    if type(mat_nos) is int:
        mat_nos = (mat_nos,)
    if type(mat_nums) is int:
        mat_nums = (mat_nums,)
    if type(mat_nos) not in (list, tuple) or type(mat_nums) not in (list, tuple) or len(mat_nos) != len(mat_nums):
        return NO_MATERIAL_INFO
    goods = _pair_goods(zip(mat_nos, mat_nums))
    if goods is None:
        return NO_MATERIAL_INFO
    cost = row.get('upgrade_cost') or 0
    if type(cost) is not int or cost < 0:
        return NO_MATERIAL_INFO

    trial = _trial(state)
    t_item = trial[container_name][key]
    new_curve = _enhance._curve(tw, target_row)
    attrs, rates = _rerolled_attrs(target_row, item)
    t_item['No'] = target_no
    t_item['durability_max'] = target_row['durability']
    t_item['durability'] = min(item.get('durability', target_row['durability']), target_row['durability'])
    t_item['BASE_ATTR'], t_item['BASE_ATTR_RATE'] = attrs, rates
    if 'power' in item or 'enhance_level' in item:
        if not new_curve:
            t_item.pop('power', None)
            t_item.pop('enhance_level', None)
        else:
            power = min(new_curve[-1], max(0, item.get('power', 0)))
            t_item['power'] = power
            t_item['enhance_level'] = bisect_right(new_curve, power)
    # Refine values were rolled for the old level band; clamp them into the new
    # level's legal intervals so equip_refine.saved_fields stays satisfied.
    if any(k in t_item for k in _REFINE_KEYS):
        limits = _refine_limits(tw, target_row)
        cur = _clamp_refine(t_item.get('refine_info') or {}, limits)
        pre = _clamp_refine(t_item.get('refine_info_new') or {}, limits)
        if cur is None or pre is None:
            return EQUIP_LEVEL_GT
        t_item['refine_info'], t_item['refine_info_new'] = cur, pre
        t_item['limit_refine_last_ts'] = max(1, int(t_item.get('limit_refine_last_ts') or 1))
        t_item['limit_refine_count'] = max(1, int(t_item.get('limit_refine_count') or 1))
    # Preserve diamond_info and stage; saved_fields on the target revalidates them.
    if target_row.get('bind_type') == 2 or item.get('bind') == 1 or _uses_bound_material(state, tw, goods):
        t_item['bind'] = 1

    try:
        equipment.validate(trial, tw)
    except FieldError:
        return INVALID
    err = _enhance.pay(trial, cost, goods)
    if err == _enhance.LACK_GOLD:
        return NOT_ENOUGH_GOLD
    if err:
        return err
    _commit(state, trial)
    from .beginner_treasury import record_action
    record_action(state, tw, 'equip_upgrade')
    return OK


# ---------------------------------------------------------------------------
# Lv54 Equipment Compound: gameplay_opening_rule[15], rpc_compound_equip
# ---------------------------------------------------------------------------

def compound(state, tw, e_no):
    if not unlocked_rule(state, tw, 15, 'making'):
        return LEVEL_NOT_OPEN
    school = state.get('base', {}).get('school')
    compose = tw.rows.get('equip_compose', {}).get(school) if type(school) is int else None
    whitelist = tuple(compose.get('equip_list') or ()) if compose else ()
    if type(e_no) is not int or e_no not in whitelist:
        return NO_EQUIP
    try:
        row = equipment._template(tw, e_no)
    except FieldError:
        return NO_EQUIP

    mat_no, mat_num = row.get('compound_material_no'), row.get('compound_material_amount')
    pairs = []
    if type(mat_no) in (list, tuple):
        nums = mat_num if type(mat_num) in (list, tuple) else ()
        if len(mat_no) != len(nums):
            return NO_MATERIAL_INFO
        pairs.extend(zip(mat_no, nums))
    else:
        pairs.append((mat_no, mat_num))
    paper_no, paper_num = row.get('compound_paper_no'), row.get('compound_paper_amount')
    if paper_no or paper_num:
        if not positive(paper_no) or not positive(paper_num):
            return NO_MATERIAL_INFO
        pairs.append((paper_no, paper_num))
    goods = _pair_goods(pairs)
    if not goods or mat_no is None or mat_num is None:
        return NO_MATERIAL_INFO
    cost = row.get('compound_cost') or 0
    if type(cost) is not int or cost < 0:
        return NO_MATERIAL_INFO

    trial = _trial(state)
    try:
        equipment._free(trial[BAG])
    except FieldError:
        return BAG_TOO_FULL
    err = _enhance.pay(trial, cost, goods)
    if err == _enhance.LACK_GOLD:
        return NOT_ENOUGH_GOLD
    if err:
        return err
    try:
        key = equipment.grant(trial, tw, e_no)
    except FieldError:
        return BAG_TOO_FULL
    if _uses_bound_material(state, tw, goods):
        trial[BAG][key]['bind'] = 1
    try:
        equipment.validate(trial, tw)
    except FieldError:
        return INVALID
    _commit(state, trial)
    return OK


# ---------------------------------------------------------------------------
# Lv55 Equipment Upstage: gameplay_opening_rule[14], rpc_upstage_equip
# ---------------------------------------------------------------------------

def upstage(state, tw, raw_id):
    if not unlocked_rule(state, tw, 14, 'making'):
        return LEVEL_NOT_OPEN
    found = _locate(state, raw_id)
    if found is None:
        return NO_EQUIP
    key, item, container_name = found
    row = _row(tw, item)
    if row is None:
        return NO_EQUIP
    mode = row.get('upstep_mode') or 0
    max_stage = row.get('upstep_num') or 0
    if not positive(mode) or not positive(max_stage) or max_stage <= 1 or row.get('upstepable') != 1:
        return EQUIP_MAX_STAGE
    cur_stage = item.get('stage', 1)
    if type(cur_stage) is not int or cur_stage < 1 or cur_stage >= max_stage:
        return EQUIP_MAX_STAGE
    next_stage = cur_stage + 1
    stage_row = tw.rows.get('equip_stage', {}).get(mode * 100 + next_stage)
    if not stage_row:
        return EQUIP_MAX_STAGE
    nos = stage_row.get('cost_stuff_no_list') or ()
    nums = stage_row.get('cost_stuff_num_list') or ()
    if type(nos) not in (list, tuple) or type(nums) not in (list, tuple) or len(nos) != len(nums):
        return NO_MATERIAL_INFO
    goods = _pair_goods(zip(nos, nums)) if nos else {}
    if goods is None:
        return NO_MATERIAL_INFO
    cost = stage_row.get('cost_coin') or 0
    if type(cost) is not int or cost < 0:
        return NO_MATERIAL_INFO

    trial = _trial(state)
    t_item = trial[container_name][key]
    t_item['stage'] = next_stage
    if _uses_bound_material(state, tw, goods):
        t_item['bind'] = 1
    try:
        equipment.validate(trial, tw)
    except FieldError:
        return INVALID
    err = _enhance.pay(trial, cost, goods)
    if err == _enhance.LACK_GOLD:
        return NOT_ENOUGH_GOLD
    if err:
        return err
    _commit(state, trial)
    return OK
