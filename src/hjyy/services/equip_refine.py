"""Ordinary TW equipment refinement. A preview spends materials exactly once."""
from collections import Counter, defaultdict
from random import randint, random

from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.live import FieldError
from .equip_upgrade import BAD_MATERIAL, INVALID, LEVEL, NO_EQUIP, OK, find_item, pay, unlocked
from .tables import positive

# equip_attr_consts.py:164–168,241 and EquipRefine._on_refine_click:535.
COUNTS = ('one_item_weight', 'two_items_weight', 'three_items_weight',
          'four_items_weight', 'five_items_weight')
INDICES = range(1, 31)
IN_BATTLE, DAILY_LIMIT, PLAN_LOCKED = 235255, 209041, 260036
CURRENT, PREVIEW = 'refine_info', 'refine_info_new'
LAST, TIMES = 'limit_refine_last_ts', 'limit_refine_count'


def _pick(weights):
    """common_utility.get_random_weight:80. Preserve the original index order."""
    roll = random() * sum(weights.values())
    total = 0
    for index, weight in weights.items():
        total += weight
        if total > roll:
            return index
    return None


def _value(row, index, fate, param):
    # common_utility.get_refine_attr_range_by_fate:411–439 (Python 2 divisions).
    low, high = row[f'item_min_{index}'], row[f'item_max_{index}']
    if low == high:
        return low
    a, b, c = param
    fx = a * fate - b
    x, y, z = row[f'item_step_weight_{index}']
    ratios = (x * (1 - fx), y + x * fx * c, z + x * fx * (1 - c))
    width = high - low + 1
    idx = _pick({i: int(max(0, v) * 100000) for i, v in enumerate(ratios[:width])})
    if idx is not None:
        if width == 2:
            return low + idx
        high = low + width * (idx + 1) // 3 - 1
        low += width * idx // 3
    return randint(low, high)


def _roll(tw, mode, detail, kept, *, fate=0):
    # EquipAttrManager.get_refine_attr_info_lst:455–512. Locked entries precede
    # newly rolled entries. Only new indices are sampled without replacement.
    choices = {i: mode[k] for i, k in enumerate(COUNTS, 1) if i > len(kept) and k in mode}
    count = _pick(choices) or len(kept)
    ignore = kept[0][0] if len(kept) == 3 and len({p for p, _ in kept}) == 1 else None
    weights = {i: detail[f'item_weight_{i}'] for i in INDICES
               if f'item_weight_{i}' in detail and detail[f'item_prop_{i}'] != ignore}
    config = tw.get('refine_hudong', 1)
    low, high = config['range']
    fate = max(low, min(fate, high))  # avatar/equips.Equips.refine_fate:1196
    result = {i: pair.copy() for i, pair in enumerate(kept, 1)}
    for i in range(len(kept) + 1, count + 1):
        index = _pick(weights)
        del weights[index]
        result[i] = [detail[f'item_prop_{index}'], _value(detail, index, fate, config['param'])]
    return result


def _detail(tw, equip, mode):
    level = equip.get('level_require')
    if positive(level):
        return tw.rows['refine_data'].get(1000 * mode + level)


def _valid_info(entries, limits):
    if (type(entries) is not dict or len(entries) > len(COUNTS)
            or not all(map(positive, entries)) or set(entries) != set(range(1, len(entries) + 1))):
        return False
    repeats = Counter()
    for pair in entries.values():
        if type(pair) is not list or len(pair) != 2 or not all(map(positive, pair)):
            return False
        prop, value = pair
        repeats[prop] += 1
        if repeats[prop] > 3 or not any(low <= value <= high for low, high in limits[prop]):
            return False
    return True


def saved_fields(item, tw, row):
    result = {k: item[k] for k in (CURRENT, PREVIEW, LAST, TIMES) if k in item}
    if not result:
        return result
    # A retained line may have come from a different grade of stone.
    limits = defaultdict(list)
    for mode in tw.rows['refine_attr']:
        if detail := _detail(tw, row, mode):
            for i in INDICES:
                if detail.get(f'item_weight_{i}'):
                    limits[detail[f'item_prop_{i}']].append((detail[f'item_min_{i}'], detail[f'item_max_{i}']))
    if (not positive(result.get(LAST)) or not positive(result.get(TIMES))
            or not _valid_info(result.get(PREVIEW), limits)
            or not _valid_info(result.get(CURRENT, {}), limits)):
        raise FieldError((BAG,), 'invalid_refinement')
    return result


def preview(state, tw, raw_id, mode, mold, locks, plan, *, now, created, in_battle=False):
    # Share the TW daily boundary without importing the shop / chapter graph at startup.
    from .shop import _day

    if positive(plan):
        from . import b1_equip_combat
        return b1_equip_combat.refine_preview(state, tw, raw_id, mode, mold, locks, plan,
                                              now=now, created=created, in_battle=in_battle)
    item = find_item(state, raw_id)
    if item is None:
        return NO_EQUIP
    if not unlocked(state, tw, 6):
        return LEVEL
    if in_battle:
        return IN_BATTLE
    if type(plan) is not int or plan != 0:
        return PLAN_LOCKED
    if not positive(mode) or mode not in tw.rows['refine_attr']:
        return BAD_MATERIAL
    spec = tw.get('refine_attr', mode)
    detail = _detail(tw, tw.get('equips', item['No']), mode)
    if not detail:
        return INVALID
    goods = {spec['refining_material_no']: spec['material_num']}
    current = item.get(CURRENT, {})
    if (type(mold) is not int or type(locks) is not list or len(locks) > len(current)
            or any(not positive(i) or i not in current for i in locks) or len(set(locks)) != len(locks)):
        return INVALID
    if mold == -1:
        if locks:
            return INVALID
    else:
        seal = next((s for s in tw.rows['refine_args'].values() if s['modle_no'] == mold), None)
        if not seal or len(locks) != seal['attr_amount']:
            return INVALID
        goods[mold] = seal['modle_amount']
    limit = tw.get('banshu_refine_limit', 1)
    today = _day(tw, now)
    count = item[TIMES] if LAST in item and _day(tw, item[LAST]) == today else 0
    if (today - _day(tw, created)).days <= limit['time'] and count >= limit['times_max']:
        return DAILY_LIMIT
    if err := pay(state, spec['cost_refining'], goods):
        return err
    item[PREVIEW] = _roll(tw, spec, detail, [current[i] for i in locks],
                          fate=state[WORN].get('refine_fate', 0))
    item[LAST], item[TIMES] = now, count + 1
    return OK


def confirm(state, tw, raw_id, accept, plan):
    if positive(plan):
        from . import b1_equip_combat
        return b1_equip_combat.refine_confirm(state, tw, raw_id, accept, plan)
    item = find_item(state, raw_id)
    if item is None:
        return NO_EQUIP
    if not unlocked(state, tw, 6):
        return LEVEL
    if type(plan) is not int or plan != 0:
        return PLAN_LOCKED
    if type(accept) not in (bool, int) or accept not in (0, 1) or not item.get(PREVIEW):
        return INVALID
    if accept:
        item[CURRENT] = item[PREVIEW]
    item[PREVIEW] = {}
    return OK
