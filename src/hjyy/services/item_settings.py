"""TW food/medicine preferences. Setting a priority never consumes the item."""
from hashlib import sha256
import json
from struct import pack, unpack
from types import MappingProxyType

from hjyy.config import ROOT
from .tables import BUILD, _freeze, positive

_raw = (ROOT / 'data/tw_item_settings.json').read_bytes()
if sha256(_raw).hexdigest() != '63939dcfdf630c53c58d88629a73a6a38e3605e25c609da6d73de6dcffb29b74':
    raise ValueError('Changed TW item setting evidence')
EVIDENCE = _freeze(json.loads(_raw))
if EVIDENCE['build'] != BUILD:
    raise ValueError('Invalid item setting build')
CALLS = EVIDENCE['c2s']
SIGNATURE = (EVIDENCE['n_pos'], EVIDENCE['n_kw'])
DATA = 'player_setting_data'
SLOTS = EVIDENCE['slots']
TYPES = (bool, float) + (int,) * SLOTS
# avatar/player_setting.py:17–46,115–144,167–174. All groups have four
# ordered item numbers. Missing slots, including gaps, have the sentinel -1.
_SUFFIXES = ('auto', 'rat', *(str(i+1) for i in range(SLOTS)))
FIELDS = MappingProxyType({
    name: tuple(row['prefix'] + '_' + key for key in _SUFFIXES)
    for name, row in CALLS.items()
})
# AutoFoodSetting._init_counter:312–336 and AutoFoodSettingData.write:102–108.
# Accept exactly the slider's eleven positions in either PropValue float format.
_RATES = {i / 10.0: i / 10.0 for i in range(11)}
_RATES.update({unpack('<f', pack('<f', v))[0]: v for v in _RATES})


class SettingError(ValueError):
    """Log only a fixed reason, never the supplied preferences."""


def _eligible(tw, group, no, level):
    entry = tw.rows['stuff_items'].get(no)
    if not entry or entry.get('no') != no or entry.get('type') != EVIDENCE['firsttype']:
        return False
    required = entry.get('level_require', 1)
    if not positive(required) or required > level:
        return False
    # AutoFoodSetting.get_food_list_for_subtype:476–494 uses a separate list
    # for food. It includes displayable dishes outside the usual food subtype.
    if 'medicine' in group:
        return no in group['medicine'] and entry.get('subtype') == group['subtype']
    kind = 1 if group['subtype'] == 13 else 2
    foods = tw.get('stuff_mp_hp_food', kind)['stuff_no_list']
    return entry.get('food_display') == 1 and no in foods


def _values(tw, name, level, auto, ratio, slots):
    if type(auto) not in (int, bool) or auto not in (0, 1):
        raise SettingError('invalid_auto')
    if type(ratio) is not float or ratio not in _RATES:
        raise SettingError('invalid_ratio')
    if type(slots) is not list or len(slots) > SLOTS:
        raise SettingError('invalid_slots')
    seen = set()
    for no in slots:
        if type(no) is int and no == -1:
            continue
        if not positive(no) or no in seen or not _eligible(tw, CALLS[name], no, level):
            raise SettingError('invalid_choice')
        seen.add(no)
    values = [bool(auto), _RATES[ratio], *slots, *([-1] * (SLOTS - len(slots)))]
    return dict(zip(FIELDS[name], values, strict=True))


def updated(tw, name, args, level, held, current):
    values = _values(tw, name, level, *args)
    # AutoFoodSelectionList.item_selected:695 and one-key selection:538–548
    # need a held item. An old configured slot may be out of stock on re-entry.
    previous = {current.get(key) for key in FIELDS[name][2:]}
    if any(no != -1 and no not in held and no not in previous for no in args[2]):
        raise SettingError('missing_item')
    return current | values


def validate(state, tw):
    """A legacy character can have no groups. Every saved group must be complete."""
    if DATA not in state:
        return
    from hjyy.sync.live import FieldError

    values = state[DATA]
    try:
        for name, fields in FIELDS.items():
            if any(key in values for key in fields):
                auto, ratio, *slots = (values[key] for key in fields)
                _values(tw, name, state['base']['level'], auto, ratio, slots)
    except (KeyError, SettingError):
        raise FieldError((DATA,), 'invalid_item_setting') from None
