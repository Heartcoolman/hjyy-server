"""TW gemstone sockets and ordinary synthesis on detached owner state."""
from hjyy.sync.equipment import BAG
from hjyy.sync.live import FieldError
from . import diamonds
from .equip_upgrade import INVALID, LEVEL, NO_EQUIP, OK, find_item, unlocked
from .tables import positive

# equip_attr_consts:78–101,118–121,163.
NOT_GEM, LEVEL_HIGH, SOCKET_LEVEL = 112017, 112018, 113835
FULL, WRONG_TYPE, BAD_RECIPE, NOT_ENOUGH = 112019, 112020, 112021, 112022
LOCKED, BAD_SLOT = 260530, 260531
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
    if prop in (115, 116) and not state['attr'].get('IS_DMG_DC'):
        return LOCKED
    if gem['gem_level'] > row.get('gem_level_max', 8) and not gem.get('gem_level_skip'):
        return SOCKET_LEVEL
    return OK


def saved_fields(item, tw, row, state):
    if 'diamond_info' not in item:
        return {}
    slots = item['diamond_info']
    if (not unlocked(state, tw, 4) or type(slots) is not dict or len(slots) > len(SLOTS)
            or any(_slot(tw, state, row, item, i, no) for i, no in slots.items())):
        raise FieldError((BAG,), 'invalid_diamond')
    return {'diamond_info': slots}


def _trial(state):
    # Consumption updates a stack in place. Until output capacity is known,
    # keep the old map and its entries intact, including during a replacement.
    return {**state, diamonds.BAG: {k: v.copy() if type(v) is dict else v
                                    for k, v in state[diamonds.BAG].items()}}


def _exchange(trial, bag, needs, output, count=1):
    remaining = needs.copy()
    entries = sorted(diamonds.item_entries(trial[diamonds.BAG]), key=lambda pair: pair[1]['index'])
    for key, stack in entries:
        no = stack['No']
        if remaining.get(no):
            used = min(remaining[no], stack['wrap_count'])
            bag.consume(trial, key, used)
            remaining[no] -= used
    if any(remaining.values()):
        return NOT_ENOUGH
    if output:
        try:
            bag.grant(trial, output, count)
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
        return INVALID, extra
    trial = _trial(state)
    needs = {} if remove else {no: 1}
    if err := _exchange(trial, diamonds.DiamondItems.load(tw), needs, old):
        return err, extra
    if remove:
        del slots[slot]
    else:
        slots[slot] = no
    state[diamonds.BAG] = trial[diamonds.BAG]
    item['diamond_info'] = slots
    return OK, extra
