"""TW gemstone sockets and synthesis on detached owner state. server-only draft."""
from random import SystemRandom

from hjyy.sync.equipment import BAG
from hjyy.sync.live import FieldError
from . import diamonds
from .equip_upgrade import INVALID, LEVEL, NO_EQUIP, OK, find_item, pay, unlocked
from .tables import positive
from .task_items import NORMAL_BAG

# equip_attr_consts:78–101,118–121,163.
NOT_GEM, LEVEL_HIGH, SOCKET_LEVEL = 112017, 112018, 113835
FULL, WRONG_TYPE, BAD_RECIPE, NOT_ENOUGH = 112019, 112020, 112021, 112022
RAND_FAIL, RAND_ONE, MUST_PROTECT, PROTECTOR_NUM = 112085, 112086, 112087, 112088
RNG = SystemRandom()
LOCKED, BAD_SLOT = 260530, 260531
# DiamondSelectItem.on_btn_more_click:210–217 and common/errcode.py.
PROP_LOCKED = {115: 143109, 116: 143110}
UNAVAILABLE = 6
SLOTS = range(1, 7)


def _gem(tw, no):
    if diamonds.is_diamond(tw, no):
        return tw.get('stuff_items', no)


def _slot(tw, state, row, item, slot, no):
    if not positive(slot) or slot not in SLOTS:
        return BAD_SLOT
    mode = tw.rows['diamond_mode'].get(row.get('gem_mode'))
    if not mode:
        return BAD_SLOT
    level = state['base']['level']
    cap = row.get('enhanced_max', 1)
    valid = sum(mode.get(f'unlock_level_hole{i}', cap + 1) <= cap for i in SLOTS)
    holes = row.get('gem_hole_num', 0)
    if holes >= 6 and level < row.get('unlock_player_level_hole6', 0):
        holes -= 1
    if slot > min(valid, holes):
        return BAD_SLOT
    if item.get('enhance_level', 0) < mode[f'unlock_level_hole{slot}']:
        return LOCKED
    gem = _gem(tw, no)
    if not gem:
        return NOT_GEM
    prop = gem['gem_prop']
    if prop not in mode.get(f'gem_proplist_hole{slot}', ()):
        return WRONG_TYPE
    # IS_DMG_DC is the login query. Only DMG_DC_FIRST is persistent.
    if prop in PROP_LOCKED and state['attr'].get('DMG_DC_FIRST') != 1:
        return PROP_LOCKED[prop]
    if gem.get('stone_add_buff'):
        return UNAVAILABLE
    if gem['gem_level'] > row.get('gem_level_max', 8) and not gem.get('gem_level_skip'):
        return SOCKET_LEVEL
    return OK


def saved_fields(item, tw, row, state):
    if 'diamond_info' not in item:
        if '_diamond_bind' in item:
            raise FieldError((BAG,), 'invalid_diamond_bind')
        return {}
    slots = item['diamond_info']
    if (not unlocked(state, tw, 4) or type(slots) is not dict or len(slots) > len(SLOTS)
            or any(_slot(tw, state, row, item, i, no) for i, no in slots.items())):
        raise FieldError((BAG,), 'invalid_diamond')
    saved = {'diamond_info': slots}
    if '_diamond_bind' in item:
        bound = item['_diamond_bind']
        if (type(bound) is not dict or not bound or any(
                not positive(i) or i not in slots or type(v) is not int or v != 1
                for i, v in bound.items())):
            raise FieldError((BAG,), 'invalid_diamond_bind')
        saved['_diamond_bind'] = bound
    return saved


def _trial(state):
    # Consumption updates a stack in place. Until output capacity is known,
    # keep the old map and its entries intact, including during a replacement.
    return {**state, diamonds.BAG: {k: v.copy() if type(v) is dict else v
                                    for k, v in state[diamonds.BAG].items()}}


def _exchange(trial, bag, needs, output, count=1, *, output_bind=0, taken=None):
    remaining = needs.copy()
    entries = sorted(diamonds.item_entries(trial[diamonds.BAG]), key=lambda pair: pair[1]['index'])
    for key, stack in entries:
        no = stack['No']
        if remaining.get(no):
            used = min(remaining[no], stack['wrap_count'])
            if taken is not None:
                taken.setdefault(no, []).extend([stack.get('bind', 0)] * used)
            bag.consume(trial, key, used)
            remaining[no] -= used
    if any(remaining.values()):
        return NOT_ENOUGH
    if output:
        try:
            bag.grant(trial, output, count, bind=output_bind)
        except FieldError as exc:
            if exc.reason in ('bag_full', 'over_limit'):
                return FULL
            raise
    return OK


def socket(state, tw, raw_id, slot, no=None, *, remove=False):
    """Return error and callback arguments. Do not echo malformed wire values."""
    item = find_item(state, raw_id)
    if not item:
        return NO_EQUIP, (0, b'', 0)
    if not positive(slot) or slot not in SLOTS:
        return BAD_SLOT, (0, raw_id, 0)
    slots = item.get('diamond_info', {})
    old = slots.get(slot)
    gem = old if remove else no
    extra = (slot, raw_id, gem if positive(gem) else 0)
    if not unlocked(state, tw, 4):
        return LEVEL, extra
    if remove and not old:
        return BAD_SLOT, extra
    if err := _slot(tw, state, tw.get('equips', item['No']), item, slot, gem):
        return err, extra
    if not remove and old == no:
        # DiamondSelectFloat:352–379 offers every matching bag template. A
        # same-template exchange must not mint a new ID or destroy metadata.
        available = any(stack['No'] == no for _, stack in diamonds.item_entries(state[diamonds.BAG]))
        return (OK if available else NOT_ENOUGH), extra
    trial = _trial(state)
    needs = {} if remove else {no: 1}
    bound, taken = item.get('_diamond_bind', {}).copy(), {}
    if err := _exchange(trial, diamonds.DiamondItems.load(tw), needs, old,
                        output_bind=bound.pop(slot, 0), taken=taken):
        return err, extra
    if remove:
        del slots[slot]
    else:
        slots[slot] = no
        if taken[no][0]:
            bound[slot] = 1
    if bound:
        item['_diamond_bind'] = bound
    else:
        item.pop('_diamond_bind', None)
    state[diamonds.BAG] = trial[diamonds.BAG]
    if slots:
        item['diamond_info'] = slots
    else:
        item.pop('diamond_info', None)
    if not remove:
        from .beginner_treasury import record_action
        record_action(state, tw, 'set_gem_num')
    return OK, extra


def _ingredients(tw, base, target, *, protected=False):
    """Follow forward links like StuffService.get_max_level:993 and the compound UI."""
    prop, level = target['gem_prop'], target['gem_level']
    if target.get('sym_num') != 2:
        return BAD_RECIPE, {}
    ingredients = {}
    previous = None
    for i in range(1, level + 1):
        key = f'{prop}_{i}'
        entry = tw.rows['jewel_type_level'].get(key)
        row = entry and _gem(tw, entry['jewel_no'])
        if (not row or row['gem_level'] != i or row['gem_prop'] != prop
                or previous is not None and previous.get('syn_target_gem') != row['no']
                or protected and row.get('use_jewel_harmer_num')
                and (not previous or row.get('syn_material') != previous['no'])):
            return BAD_RECIPE, {}
        if (base['level'] < row.get('unlock_level', 0)
                or base.get('rebirth_level', 0) < row.get('unlock_rebirth_level', 0)):
            return LEVEL_HIGH, {}
        if i < level:
            ingredients[row['no']] = 2 ** (i - 1)
        previous = row
    if previous['no'] != target['no']:
        return BAD_RECIPE, {}
    # diamond_consts:5–7. All 54 high-level targets in this build use MUST=2.
    if protected:
        if (target.get('must_use_jewel_harmer') != 2
                or not 0 < target.get('success_probability', 0) <= 1
                or target.get('syn_material') not in ingredients):
            return BAD_RECIPE, {}
    elif target.get('must_use_jewel_harmer'):
        return MUST_PROTECT, {}
    elif target.get('success_probability') != 1.0:
        return BAD_RECIPE, {}
    return OK, ingredients


def _valid_amounts(request, ingredients, *, allow_zero=False):
    if type(request) is not dict or len(request) > len(ingredients):
        return False
    return all(positive(no) and no in ingredients
               and (positive(n) or allow_zero and type(n) is int and n == 0)
               for no, n in request.items())


def _buy(trial, tw, purchases, now):
    # DiamondShopService:31–40. Prices and remaining allowances come from the
    # same transaction path as direct chamber trades, never from the caller.
    from . import chamber
    from .task_items import NormalItems

    lines = []
    for no, qty in purchases.items():
        row = tw.rows['chamber_items'].get(no)
        if not row or row['type_id'] not in (10101, 10102, 10103):
            return chamber.MISSING
        lines.append(dict(No=no, count=qty, price=row['price']))
    err, _ = chamber.handle(trial, NormalItems.load(tw), 'batch_buy', (lines,), now)
    return err


def _protectors(tw, number):
    """equip_attr_manager:108–140, total boxes embedded in one gem."""
    total, scale = 0, 1
    row = tw.get('stuff_items', number)
    while row.get('use_jewel_harmer_num'):
        total += scale * row['use_jewel_harmer_num']
        scale *= 2
        row = tw.get('stuff_items', row['syn_material'])
    return total


def combine(state, tw, no, count, source, purchases=None, *, quick=False, now,
            protected=False, rng=RNG):
    """RAND_FAIL is a settled roll. All other errors leave both bags untouched."""
    from .chamber import BOOK

    if not unlocked(state, tw, 4):
        return LEVEL, {}
    target = _gem(tw, no)
    if not target:
        return NOT_GEM, {}
    # JewelCompoundFast._fast_compound:386–419 supplies literal 1. Only the
    # ordinary panel accepts the 1–499 quantity selector.
    if not positive(count) or count > (1 if quick else 499):
        return INVALID, {}
    err, ingredients = _ingredients(tw, state['base'], target, protected=protected)
    if err:
        return err, {}
    if protected and count != 1:
        return RAND_ONE, {}
    if quick:
        # Manual deselection can leave zeroes in _compound_dict, never in shop_dict.
        if (not _valid_amounts(source, ingredients, allow_zero=True)
                or not _valid_amounts(purchases, ingredients)):
            return BAD_RECIPE, {}
        # JewelCompoundFast:315,386,504 rounds up the last bag grade and
        # stops further clicks once full. The two maps carry no click order.
        required = 2 ** (target['gem_level'] - 1)
        selected = sum(qty * ingredients[n] for n, qty in source.items())
        bought = sum(qty * ingredients[n] for n, qty in purchases.items())
        if selected + bought < required:
            return NOT_ENOUGH, {}
        # Only selected bag gems can round up. The shop must fill the
        # actual shortfall, even if the request omitted available gems.
        if bought:
            held = sum(stack['wrap_count'] * ingredients.get(stack['No'], 0)
                       for _, stack in diamonds.item_entries(state[diamonds.BAG]))
            if bought > required - held or bought + selected > required:
                return INVALID, {}
        elif selected - max(ingredients[n] for n, qty in source.items() if qty) >= required:
            return INVALID, {}
    else:
        if (not positive(source) or source not in ingredients
                or tw.get('stuff_items', source)['syn_target_gem'] != no):
            return BAD_RECIPE, {}
        source = {source: target['sym_num'] * count}
        purchases = {}

    trial = _trial(state)
    bag = diamonds.DiamondItems.load(tw)
    # If the player supplied the preceding grade, reserve one original
    # stone until the roll. A failed roll keeps its ID and binding.
    previous = target.get('syn_material')
    reserved = {previous: 1} if protected and source.get(previous) else {}
    consumed = source.copy()
    if reserved:
        consumed[previous] -= 1
    if err := _exchange(trial, bag, consumed, None):
        return err, {}
    if purchases:
        trial['base'] = state['base'].copy()
        if err := _buy(trial, tw, purchases, now):
            return err, {}
    if err := _exchange(trial, bag, purchases, None):
        return err, {}
    result = OK
    if protected:
        # JewelCompoundMain and JewelCompoundFast read special_stuff_no
        # (龙栖匣), not the hammer in decompose_cost_stuff. No client quote.
        boxes = tw.get('diamond_compound_setting', 1)['special_stuff_no']
        due = _protectors(tw, no) - sum(qty * _protectors(tw, n)
                                        for group in (source, purchases) for n, qty in group.items())
        if not positive(due):
            return BAD_RECIPE, {}
        trial[NORMAL_BAG] = {k: v.copy() if type(v) is dict else v for k, v in state[NORMAL_BAG].items()}
        if pay(trial, 0, {boxes: due}):
            return PROTECTOR_NUM, {}
        # text_msg[112085] and jewel_compound_main.get_rand_fail_msg:18
        # return one gem of the preceding grade. Preflight both outcomes
        # before rolling so a full bag cannot selectively discard a loss.
        failed = _trial(trial)
        if not reserved:
            if err := _exchange(failed, bag, {}, previous):
                return err, {}
    if err := _exchange(trial, bag, reserved, no, count):
        return err, {}
    if protected:
        if rng.random() >= target['success_probability']:
            result, trial = RAND_FAIL, failed
        state[NORMAL_BAG] = trial[NORMAL_BAG]
    if purchases:
        state[BOOK] = trial[BOOK]
        state['base']['gold'] = trial['base']['gold']
    state[diamonds.BAG] = trial[diamonds.BAG]
    return result, {'des_No': no, 'des_count': count if result == OK else 0}
