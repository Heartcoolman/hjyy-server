"""命格属性 / 天分 / 脸谱 / 灵犀 pure rules for TW 63.1.1.79. server-only draft.

Client evidence (TW 63.1.1.79 archive, exported under tw-typed-p8-mingge):
- hexm/common/consts/character_const.py: EVENT_* (0..19), local E_ERR_* codes,
  ABILITY_TYPE=0, MERIT_TYPE=2, TARGET_STATE_*.
- hexm/common/errcode.py: wire ERR_CHARACTER_* / ERR_SOUL_AVATAR_FORBID /
  ERR_HW_AVATAR_FORBID and the HINT_MSG table mapping wire codes to E_ERR_*.
  rpc_character_event looks error_code up in HINT_MSG, so every wire error
  that has a HINT_MSG entry uses that wire code; local-only codes (talent,
  face, reset, swap, yushe-not-new/already-set, zidingyi-same) are sent as the
  TW local E_ERR_* value.
- hexm/client/service/character/character_service.py:
  * rpc_character_event reads event/error_code/data; it never aborts on a
    non-zero code, so every reply keeps event + data shape.
  * EVENT_TALENT_UNLOCK data is the unlocked talent id (int).
  * EVENT_SET_ZIDINGYI carries the envelope (only error_code is read).
  * EVENT_FACE_EQUIP / EVENT_TALENT_EQUIP / EVENT_TALENT_SWAP /
    EVENT_CHARACTER_RESET / EVENT_SHOW_FACES refresh from owner properties;
    their data is informational only.
- hexm/client/gui/controller/mingge/character_*.py:
  * character_reset._refresh_ui lists character_attr rows with type == 2 and
    show_type != 0 (IDs 17..22), charging reset_item_num bands on
    abs(character_values[attr_id]).
  * character_talent reads talent as {pos: talent_id}, unlock_talent as a set
    of talent ids, validates position tuple, unlock_param / equip_param
    thresholds, and the server-owned group exclusion (the GUI does not check
    group).
  * character_face uses equip_faces as {slot 1..6: face_id}; -1 unequips;
    show_faces toggles character.show_faces.
  * character_target_zidingyi / character_target_float send
    (target_str, target_idx); empty target_str is valid (preset target).
- hexm/client/.../npc_lover_service.py + imp_npc_token.py: npc_token_do_event
  reads top-level event/errcode/data and first shows a tip for non-zero
  errcode; event 8 data is the applicant dict read through .values()[0].base,
  event 9 data has nickname / errcode / npc_id.
- Tables (data/tw/supplements/tw-typed-p8-mingge/tables/): character_attr,
  character_attr2core, character_attr2talent, character_talent,
  character_talent_effect, character_core_attr, npc_follow_lingxi, buffs.

SERVER_DRAFT_POLICY (unverified server behavior, never claimed as TW server):
- add_ability_point argument shape: the TW archive only shows the
  character_service.py wrapper call; _parse_add_data accepts an attribute id
  (int), {attr_id/count} records, {attr_id: count} maps and lists of those,
  merging duplicate attribute entries. Up_limit, down_limit and all cost
  tables come from TW rows; absent up_limit means unbounded.
- reset_ability_point charges character_ability_reset[1].xiaohao_yuanbao
  (published client data row is 1000; world.tw does not load this client data
  table, so ABILITY_RESET_COST=1000 is the documented fallback). Free diamonds
  are spent before paid diamonds; an empty used_ability_points is a no-op
  reply that never charges.
- reset_value refuses value 0 (E_ERR_RESET_VAL_ERROR), deducts reset_item from
  normal_stuffs_data by index order (same stack rules as the normal bag),
  deletes emptied stacks and sets character_values[attr_id] to 0.
- confirm_yushe checks character_yushe_data. Finished targets return E_ERR_YUSHE_NOT_NEW and
  an already set target returns E_ERR_YUESHE_HAS_ALREADY_SET.
- confirm_zidingyi caps custom text at TARGET_TEXT_MAX=64 characters and does
  not run a sensitive-word table (none is loaded); invalid text/id uses the
  client SHIBIE wire code.
- finish_new_progress flips character.new_progress_state 0 -> 1 once and
  replies EVENT_CHARACTER_CHANGE with is_reward=True and an empty attr delta.
- unlock_talent requires unlock_param, rejects a duplicate unlock with
  E_ERR_TALENT_HAS_USED and a non-empty unlock_quest column with
  E_ERR_TALENT_TASK_ERROR (no TW talent row has unlock_quest today).
- equip_talent requires unlock_talent membership and both unlock_param and
  equip_param; a slot may be overwritten by a different-group talent (the
  client drags a fresh talent onto an occupied slot and only sends
  rpc_character_equip_talent). Same talent/group in another slot is rejected
  with E_ERR_TALENT_HAS_USED; -1 unequips.
- swap_talent validates both moved talents' position tuples and rejects pos
  outside 1..5 or equal positions; an empty slot can be the destination.
- talent_attr_bonus returns integer percentage points: every numeric buff
  fraction v becomes round(v * 100) keyed by its field name (DRUG_ADD_PERCENT,
  FOOD_ADD_PERCENT, ENDURE_REDUCE_PERCENT, ENDURE_DIE_PERCENT,
  EXP_ADD_PERCENT, ADVENTURE_PERCENTAGE, QP_RECOVERY_RATE,
  SPD_RIDE_FAST_RATE); forces_id/forces_value pairs become FORCES_<id>.
  Groups are mutually exclusive; if corrupted state repeats a group the first
  equipped slot (sorted by pos) wins. other_effect_id/other_effect_param and
  skill_id effects carry no numeric attribute and are omitted.
  Merger growth hook (server-only draft):
      for field, points in talent_attr_bonus(state, tw).items():
          leaf = 'BUFF_' + field
          if leaf in inputs:
              inputs[leaf] = inputs.get(leaf, 0.0) + points / 100.0
  In the current player formulas only BUFF_QP_RECOVERY_RATE and
  BUFF_SPD_RIDE_FAST_RATE are read; other fields are for gameplay systems.
- face equip verifies character.faces, character_face and the tutorial's
  character_face_resource.position (character_face.py:388-393); duplicates in
  another slot return E_ERR_FACE_HAS_USED.
- Lingxi contract is an in-process pending table (single-machine / LAN main
  server): npc_follow_lingxi row 1 supplies respond_time/send_request_time/
  interact_time/interact_distance; respond_time bounds the pending request.
  The optional world.lingxi_owners mapping (npc_id -> owner player guid or
  player object) lets a LAN owner receive event 8; when absent or when the NPC
  is not mapped, the applicant owns the NPC and answers through the same
  session (event 7 then event 9). send_request_time/interact_time/
  interact_distance are exposed through lingxi_config for the world layer.
"""
from collections.abc import Mapping
from copy import deepcopy
import math
import time

from hjyy.protocol.prop_codec import decimal_int
from hjyy.sync.p8_mingge import ROOT, defaults

# hexm/common/consts/character_const.py EVENT_*
EVENT_SET_YUESHE = 0
EVENT_SET_ZIDINGYI = 1
EVENT_COMMIT_TAG = 2
EVENT_TAG_CHANGE = 3
EVENT_SYNTHESIZE = 4
EVENT_ADD_ABILITY_POINT = 5
EVENT_CHARACTER_CHANGE = 6
EVENT_ABILITY_RESET = 7
EVENT_TALENT_EQUIP = 8
EVENT_FACE_EQUIP = 9
EVENT_CHARACTER_RESET = 10
EVENT_OBTAIN_FACE = 11
EVENT_TALENT_UNLOCK = 12
EVENT_TALENT_SWAP = 13
EVENT_SHOW_FACES = 14
EVENT_CHARACTER_TILI = 15
EVENT_TARGET_FINISH = 16
EVENT_GET_CORE_ATTR = 17
EVENT_MEET_TAG_INVITE = 18
EVENT_SET_CP_EFFECT_SWITCH_STATUS = 19

# Local result codes from character_const.py.
E_OK = 0
E_ERR_YUSHE_FAIL = 1
E_ERR_ZIDINGYI_SENSITIVE = 2
E_ERR_ZIDINGYI_OVERTIME = 3
E_ERR_ZIDINGYI_SHIBIE = 4
E_ERR_TAG_LOCK = 5
E_ERR_NAME_NOT_IN_TABLE = 6
E_ERR_WORD_NOT_IN_TABLE = 7
E_ERR_VALUE_NOT_ENOUGH = 8
E_ERR_TAG_NOT_IN_TABLE = 9
E_ERR_ABILITY_NOT_ABILITY = 10
E_ERR_ABILITY_POINT_NOT_ENOUGH = 11
E_ERR_ABILITY_UP_LIMIT = 12
E_ERR_ABILITY_RESET_NOT_ENOUGH_DIAMOND = 13
E_ERR_TALENT_NOT_IN_TABLE = 14
E_ERR_TALENT_POS_ERROR = 15
E_ERR_TALENT_TASK_ERROR = 16
E_ERR_TALENT_VAL_ERROR = 17
E_ERR_TALENT_HAS_USED = 18
E_ERR_FACE_NOT_IN_TABLE = 14
E_ERR_FACE_HAS_USED = 15
E_ERR_FACE_POS_ERROR = 16
E_ERR_FACE_NOT_OBTAIN = 17
E_ERR_RESET_CANNOT = 18
E_ERR_RESET_VAL_ERROR = 19
E_ERR_RESET_STUFF_NUM_NOT_ENOUGH = 20
E_ERR_SWAP_TALENT_POS_ERROR = 21
E_ERR_ZIDINGYI_FACE_POS_DUPLICATE = 22
E_ERR_YUSHE_NOT_NEW = 23
E_ERR_ZIDINGYI_SAME_TARGET = 24
E_ERR_ZIDINGYI_BEFORE_ERROR = 25
E_ERR_YUESHE_HAS_ALREADY_SET = 26
E_ERR_ZIDINGYI_HAS_FINISH = 27
E_ERR_ZIDINGYI_ALL_FINISH = 28
E_ERR_JIEYUAN_CP_CHARACTER_EFFECT_NOT_PERMIT = 29
E_ERR_CHARACTER_CHANGED_BY_CP = 30
E_ERR_SOUL = 31
E_ERR_HW = 32

# Wire errcodes from hexm/common/errcode.py (keys of HINT_MSG in the client).
ERR_CHARACTER_YUSHE_FAIL = 800034
ERR_CHARACTER_ZIDINGYI_SENSITIVE = 115028
ERR_CHARACTER_ZIDINGYI_OVERTIME = 800036
ERR_CHARACTER_ZIDINGYI_SHIBIE = 800037
ERR_CHARACTER_TAG_LOCK = 800038
ERR_CHARACTER_NAME_NOT_IN_TABLE = 800039
ERR_CHARACTER_WORD_NOT_IN_TABLE = 800048
ERR_CHARACTER_VALUE_NOT_ENOUGH = 800040
ERR_CHARACTER_TAG_NOT_IN_TABLE = 800041
ERR_CHARACTER_ABILITY_NOT_ABILITY = 800042
ERR_CHARACTER_ABILITY_POINT_NOT_ENOUGH = 800043
ERR_CHARACTER_ABILITY_UP_LIMIT = 800044
ERR_CHARACTER_ABILITY_RESET_NOT_ENOUGH_DIAMOND = 800045
ERR_CHARACTER_ZIDINGYI_HAS_FINISH = 115027
ERR_JIEYUAN_CP_CHARACTER_EFFECT_NOT_PERMIT = 129182
ERR_CHARACTER_CHANGED_BY_CP = 129146
ERR_SOUL_AVATAR_FORBID = 150381
ERR_HW_AVATAR_FORBID = 152745

# character_const.py values (kept for protocol/constant parity).
ABILITY_TYPE = 0
MERIT_TYPE = 2
# character_attr.type column: character_main.py:53-54 declares TALENT_TYPE = 1
# and CHARACTER_TYPE = 2; character_reset.py declares CHARACTER_TYPE = 2.
# Rows 1..16,26..29 (basic attributes that carry talents) have type 1; rows
# 17..25 (personality merit attributes, reset with reset_item) have type 2.
ATTR_TALENT_TYPE = 1
ATTR_CHARACTER_TYPE = 2
TARGET_STATE_NO_YUSHE = 0
TARGET_STATE_YUSHE_UNREACHED = 1
TARGET_STATE_NO_ZIDINGYI = 2
TARGET_STATE_ZIDINGYI_DEFINED = 3

TARGET_TEXT_MAX = 64
ABILITY_RESET_COST = 1000
TALENT_POSITIONS = (1, 2, 3, 4, 5)
FACE_POSITIONS = (1, 2, 3, 4, 5, 6)
TALENT_BUFF_FIELDS = (
    'DRUG_ADD_PERCENT',
    'FOOD_ADD_PERCENT',
    'ENDURE_REDUCE_PERCENT',
    'ENDURE_DIE_PERCENT',
    'EXP_ADD_PERCENT',
    'ADVENTURE_PERCENTAGE',
    'QP_RECOVERY_RATE',
    'SPD_RIDE_FAST_RATE',
)

# npc_token_consts / errcode.py for 灵犀.
LINGXI_OK = 0
LINGXI_EVENT_APPLY_TO_LINGXI = 7
LINGXI_EVENT_RECEIVE_LINGXI_APPLY = 8
LINGXI_EVENT_RECEIVE_LINGXI_REPLY = 9
ERR_NPC_TOKEN_BEEN_APPLIED_TO_LINGXI = 219101
ERR_NPC_TOKEN_OWNER_BEEN_APPLIED_BY_OTHERS = 219102
ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT = 219103
ERR_NPC_TOKEN_REJECT_TO_LINGXI = 219104
ERR_NPC_TOKEN_INTERACT_TIME_OVER = 219105
ERR_NPC_TOKEN_CONFIRM_APPLY_TO_LINGXI = 219106
ERR_NPC_TOKEN_BE_CLOSE_TO_NPC_TO_INTERACT = 219107

# In-process pending Lingxi applications: npc_id -> record.
_pending = {}


def ready(player):
    """True when the live schema exposes the character property root."""
    props = getattr(getattr(player, 'actor', None), 'properties', None)
    schema = getattr(props, 'schema', None)
    if schema is None:
        return False
    return ROOT in getattr(schema, 'children', ())


def _table(tw, name):
    rows = getattr(tw, 'rows', None)
    if not isinstance(rows, Mapping):
        return None
    table = rows.get(name)
    return table if isinstance(table, Mapping) else None


def _rows(tw, name):
    return _table(tw, name) or {}


def attributes(tw):
    return _rows(tw, 'character_attr')


def talents(tw):
    return _rows(tw, 'character_talent')


def talent_effects(tw):
    return _rows(tw, 'character_talent_effect')


def attr2talent(tw):
    return _rows(tw, 'character_attr2talent')


def attr2core(tw):
    return _rows(tw, 'character_attr2core')


def core_attrs(tw):
    return _rows(tw, 'character_core_attr')


def buffs(tw):
    return _rows(tw, 'buffs')


def _payload(event, error_code, data=None):
    return {'event': event, 'error_code': error_code,
            'data': {} if data is None else data}


def _lingxi_payload(event, errcode, data=None, **extra):
    payload = {'event': event, 'errcode': errcode,
               'data': {} if data is None else data}
    payload.update(extra)
    return payload


def _view_root(state):
    if not isinstance(state, dict):
        return {}
    root = state.get(ROOT)
    return root if isinstance(root, dict) else {}


def _ensure_root(state):
    root = state.get(ROOT)
    if not isinstance(root, dict):
        root = state[ROOT] = defaults()
        return root
    for name, value in defaults().items():
        if name not in root:
            root[name] = deepcopy(value) if type(value) in (dict, list) else value
    return root


def _map(root, name):
    value = root.get(name)
    if not isinstance(value, dict):
        value = root[name] = {}
    return value


def _as_map(value):
    return value if isinstance(value, dict) else {}


def _int_or_zero(value):
    return value if type(value) is int else 0


# ---------------------------------------------------------------- ability points

def _int_key(key):
    # character_service.py:102 sends add_data. Only positive attribute
    # indices are accepted by _parse_add_items.
    if type(key) is int:
        return key
    return decimal_int(key) if type(key) is str and key.isascii() else None


def _parse_add_items(raw, depth=0):
    if depth > 4:
        return None
    if type(raw) is int:
        return [(raw, 1)] if raw > 0 else None
    if type(raw) is dict:
        if not raw:
            return None
        for attr_key in ('attr', 'attr_id', 'id', 'ability'):
            if attr_key in raw:
                attr = raw[attr_key]
                if isinstance(attr, (dict, list, tuple)):
                    return _parse_add_items(attr, depth + 1)
                count = 1
                for key in ('num', 'count', 'add', 'value', 'point', 'points'):
                    if key in raw:
                        count = raw[key]
                        break
                if type(attr) is int and attr > 0 and type(count) is int and count > 0:
                    return [(attr, count)]
                return None
        if len(raw) == 1:
            only = next(iter(raw))
            if only in ('attrs', 'points', 'ability_points'):
                return _parse_add_items(raw[only], depth + 1)
        result = []
        for key, value in raw.items():
            attr = _int_key(key)
            if attr is None or attr <= 0:
                return None
            if isinstance(value, dict):
                count = None
                for name in ('num', 'count', 'add', 'value'):
                    if name in value:
                        count = value[name]
                        break
            else:
                count = value
            if type(count) is not int or count <= 0:
                return None
            result.append((attr, count))
        return result or None
    if type(raw) in (list, tuple):
        if not raw:
            return None
        result = []
        for value in raw:
            if type(value) is int:
                if value <= 0:
                    return None
                result.append((value, 1))
            elif (type(value) in (list, tuple) and len(value) == 2
                  and all(type(v) is int for v in value)):
                attr, count = value
                if attr <= 0 or count <= 0:
                    return None
                result.append((attr, count))
            elif type(value) is dict:
                parsed = _parse_add_items(value, depth + 1)
                if not parsed:
                    return None
                result.extend(parsed)
            else:
                return None
        return result
    return None


def parse_add_data(raw):
    """Parse SERVER_DRAFT_POLICY add-data shapes into [(attr_id, count)]."""
    items = _parse_add_items(raw)
    if not items:
        return None
    merged = {}
    for attr, count in items:
        merged[attr] = merged.get(attr, 0) + count
    return list(merged.items())


def add_ability_point(state, tw, add_data):
    items = parse_add_data(add_data)
    if items is None:
        return _payload(EVENT_ADD_ABILITY_POINT, ERR_CHARACTER_ABILITY_NOT_ABILITY)
    attrs = attributes(tw)
    root = _view_root(state)
    values = _as_map(root.get('character_values'))
    plan = []
    total = 0
    for attr, count in items:
        row = attrs.get(attr)
        if not isinstance(row, Mapping) or row.get('type') != ATTR_TALENT_TYPE:
            return _payload(EVENT_ADD_ABILITY_POINT, ERR_CHARACTER_ABILITY_NOT_ABILITY)
        current = _int_or_zero(values.get(attr, 0))
        new_value = current + count
        limit = row.get('up_limit')
        if type(limit) is int and new_value > limit:
            return _payload(EVENT_ADD_ABILITY_POINT, ERR_CHARACTER_ABILITY_UP_LIMIT)
        plan.append((attr, count, new_value))
        total += count
    available = _int_or_zero(root.get('ability_points', 0))
    if total > available:
        return _payload(EVENT_ADD_ABILITY_POINT, ERR_CHARACTER_ABILITY_POINT_NOT_ENOUGH)
    root = _ensure_root(state)
    values = dict(_map(root, 'character_values'))
    used = dict(_map(root, 'used_ability_points'))
    for attr, count, new_value in plan:
        values[attr] = new_value
        used[attr] = _int_or_zero(used.get(attr, 0)) + count
    root['character_values'] = values
    root['used_ability_points'] = used
    root['ability_points'] = available - total
    delta = {attr: count for attr, count, _ in plan}
    return _payload(EVENT_ADD_ABILITY_POINT, 0, {'attr': delta})


def _deduct_diamonds(base, amount):
    if type(amount) is not int or amount < 0:
        return False
    if amount == 0:
        return True
    if not isinstance(base, dict):
        return False
    free = base.get('free_diamond', 0)
    paid = base.get('diamond', 0)
    if type(free) is not int or type(paid) is not int or free < 0 or paid < 0:
        return False
    if free + paid < amount:
        return False
    use_free = min(free, amount)
    base['free_diamond'] = free - use_free
    base['diamond'] = paid - (amount - use_free)
    return True


def ability_reset_cost(tw):
    table = _table(tw, 'character_ability_reset')
    if table is not None:
        row = table.get(1, table.get('1'))
        if isinstance(row, Mapping):
            value = row.get('xiaohao_yuanbao')
            if type(value) is int and value >= 0:
                return value
    return ABILITY_RESET_COST


def reset_ability_point(state, tw):
    root = _view_root(state)
    attrs = attributes(tw)
    used = _as_map(root.get('used_ability_points'))
    values = _as_map(root.get('character_values'))
    plan = []
    total = 0
    for attr, count in used.items():
        if type(attr) is not int or type(count) is not int or count <= 0:
            continue
        row = attrs.get(attr)
        if not isinstance(row, Mapping) or row.get('type') != ATTR_TALENT_TYPE:
            continue
        plan.append((attr, count, row))
        total += count
    if not plan:
        return _payload(EVENT_ABILITY_RESET, 0, {'attr': {}})
    cost = ability_reset_cost(tw)
    base = state.get('base') if isinstance(state, dict) else None
    if not _deduct_diamonds(base, cost):
        return _payload(EVENT_ABILITY_RESET,
                        ERR_CHARACTER_ABILITY_RESET_NOT_ENOUGH_DIAMOND)
    root = _ensure_root(state)
    values = dict(_map(root, 'character_values'))
    used_map = dict(_map(root, 'used_ability_points'))
    delta = {}
    for attr, count, row in plan:
        old = _int_or_zero(values.get(attr, 0))
        down = row.get('down_limit')
        floor = down if type(down) is int else 0
        new_value = max(floor, old - count)
        values[attr] = new_value
        used_map.pop(attr, None)
        delta[attr] = new_value - old
    root['character_values'] = values
    root['used_ability_points'] = used_map
    root['ability_points'] = _int_or_zero(root.get('ability_points', 0)) + total
    return _payload(EVENT_ABILITY_RESET, 0, {'attr': delta})


def _deduct_normal_bag(bag, number, amount):
    """Return a copy of normal_stuffs_data after spending, or None."""
    if (not isinstance(bag, dict) or type(number) is not int or number <= 0
            or type(amount) is not int or amount < 1):
        return None
    stacks = []
    for key, item in bag.items():
        if key in ('capacity', 'count'):
            continue
        if type(item) is not dict:
            return None
        if item.get('No') == number:
            count, index = item.get('wrap_count'), item.get('index')
            if type(count) is not int or count < 1 or type(index) is not int:
                return None
            stacks.append((key, item))
    if sum(item['wrap_count'] for _, item in stacks) < amount:
        return None
    trial = deepcopy(bag)
    remaining = amount
    for key, item in sorted(stacks, key=lambda pair: pair[1]['index']):
        target = trial[key]
        take = min(target['wrap_count'], remaining)
        target['wrap_count'] -= take
        remaining -= take
        if target['wrap_count'] == 0:
            del trial[key]
        if remaining == 0:
            break
    return trial


def _reset_band_cost(bands, value):
    if not isinstance(bands, (tuple, list)):
        return None
    magnitude = abs(value)
    for entry in bands:
        if (isinstance(entry, (tuple, list)) and len(entry) == 3
                and all(type(part) is int for part in entry)):
            low, high, count = entry
            if low <= magnitude <= high:
                return count if count > 0 else None
    return None


def reset_value(state, tw, attr_idx):
    if type(attr_idx) is not int:
        return _payload(EVENT_CHARACTER_RESET, E_ERR_RESET_CANNOT)
    row = attributes(tw).get(attr_idx)
    if (not isinstance(row, Mapping) or row.get('type') != ATTR_CHARACTER_TYPE
            or type(row.get('reset_item')) is not int or row['reset_item'] <= 0):
        return _payload(EVENT_CHARACTER_RESET, E_ERR_RESET_CANNOT)
    root = _view_root(state)
    values = _as_map(root.get('character_values'))
    current = values.get(attr_idx, 0)
    if type(current) is not int or current == 0:
        return _payload(EVENT_CHARACTER_RESET, E_ERR_RESET_VAL_ERROR)
    cost = _reset_band_cost(row.get('reset_item_num'), current)
    if cost is None:
        return _payload(EVENT_CHARACTER_RESET, E_ERR_RESET_VAL_ERROR)
    bag = state.get('normal_stuffs_data') if isinstance(state, dict) else None
    new_bag = _deduct_normal_bag(bag, row['reset_item'], cost)
    if new_bag is None:
        return _payload(EVENT_CHARACTER_RESET,
                        E_ERR_RESET_STUFF_NUM_NOT_ENOUGH)
    state['normal_stuffs_data'] = new_bag
    root = _ensure_root(state)
    values = dict(_map(root, 'character_values'))
    values[attr_idx] = 0
    root['character_values'] = values
    used = root.get('used_ability_points')
    if isinstance(used, dict) and attr_idx in used:
        used = dict(used)
        used.pop(attr_idx, None)
        root['used_ability_points'] = used
    return _payload(EVENT_CHARACTER_RESET, 0,
                    {'attr': {attr_idx: -current}, 'attr_id': attr_idx, 'value': 0})


# ---------------------------------------------------------------- core formula

def core_attr_cal(tw, key, character_values):
    """TW client character_core_attr_cal(key, avatar) exact formula."""
    row = core_attrs(tw).get(key)
    if not isinstance(row, Mapping):
        return 0
    values = character_values if isinstance(character_values, Mapping) else {}
    a = row.get('param_a') or 0
    b = row.get('param_b') or 0
    n = row.get('param_n')
    mp = row.get('param_mp')
    attr1 = row.get('char_attri_1')
    attr2 = row.get('char_attri_2')
    v1 = values.get(attr1, 0) if attr1 else 0
    v2 = values.get(attr2, 0) if attr2 else 0
    try:
        return math.atan(math.sqrt(abs(a * v1) + abs(b * v2)) / n) * mp
    except (TypeError, ZeroDivisionError):
        return 0


def core_attr_values(tw, character_values):
    """Raw client formula values for every core row carrying prop_name_value."""
    result = {}
    for key, row in core_attrs(tw).items():
        if isinstance(row, Mapping) and row.get('prop_name_value'):
            result[row['prop_name_value']] = core_attr_cal(tw, key, character_values)
    return result


# ---------------------------------------------------------------- yushe / zidingyi

def _yushe_table(tw):
    table = _table(tw, 'character_yushe_data')
    return table if table else None


def _in_table(table, key):
    return key in table or (type(key) is int and str(key) in table)


def _guide_choice(state, tw, idx, text):
    """CharacterSelect:181 and CharacterTargetZidingyi:656 both submit the tid.

    SERVER_DRAFT_POLICY: keep the selected route immutable through its final
    task. Outside the new-player flow retain the independent P8 target editor.
    """
    from . import p9_jianghu_adventure as adventure
    if adventure.TASKS not in state:
        return True
    owner = state.get('adventure', {})
    first = adventure.SELECTION
    current = _view_root(state)
    closed = owner.get('finally_finished', {})
    if first in closed:
        return any(n in closed for n in adventure.presets(tw).values())
    if first not in owner.get('finished', {}):
        return (not adventure._guide_id(state)
                and state['base']['level'] >= tw.get('tasks', 2730)['open_level'])
    if not adventure._guide_id(state) or idx not in adventure.presets(tw):
        return False
    # A custom caption does not pick a different adventure. Known names
    # must agree with their character_yushe_str.target_idx.
    named = tw.rows['character_yushe_str'].get(text)
    if named and named['target_idx'] != idx:
        return False
    return not current.get('targets')


def confirm_yushe(state, tw, idx):
    if type(idx) is not int or idx < 1:
        return _payload(EVENT_SET_YUESHE, ERR_CHARACTER_YUSHE_FAIL)
    table = _yushe_table(tw)
    if table is not None and not _in_table(table, idx):
        return _payload(EVENT_SET_YUESHE, ERR_CHARACTER_YUSHE_FAIL)
    root = _view_root(state)
    finish = _as_map(root.get('target_finish_map'))
    if idx in finish:
        return _payload(EVENT_SET_YUESHE, E_ERR_YUSHE_NOT_NEW)
    targets = root.get('targets')
    if isinstance(targets, list) and targets:
        return _payload(EVENT_SET_YUESHE, E_ERR_YUESHE_HAS_ALREADY_SET)
    if not _guide_choice(state, tw, idx, ''):
        return _payload(EVENT_SET_YUESHE, ERR_CHARACTER_YUSHE_FAIL)
    root = _ensure_root(state)
    root['targets'] = [idx]
    root['target_zidingyi'] = ''
    return _payload(EVENT_SET_YUESHE, 0,
                    {'tid': idx, 'targets': [idx], 'target_zidingyi': ''})


def confirm_zidingyi(state, tw, target_str, target_idx):
    if type(target_str) is not str or len(target_str) > TARGET_TEXT_MAX or '\x00' in target_str:
        return _payload(EVENT_SET_ZIDINGYI, ERR_CHARACTER_ZIDINGYI_SHIBIE)
    if type(target_idx) is not int or target_idx < 1:
        return _payload(EVENT_SET_ZIDINGYI, ERR_CHARACTER_ZIDINGYI_SHIBIE)
    table = _yushe_table(tw)
    if table is not None and not _in_table(table, target_idx):
        return _payload(EVENT_SET_ZIDINGYI, ERR_CHARACTER_ZIDINGYI_SHIBIE)
    root = _view_root(state)
    finish = _as_map(root.get('target_finish_map'))
    if target_idx in finish:
        return _payload(EVENT_SET_ZIDINGYI, ERR_CHARACTER_ZIDINGYI_HAS_FINISH)
    targets = root.get('targets')
    current_text = root.get('target_zidingyi', '')
    current_text = current_text if isinstance(current_text, str) else ''
    if targets == [target_idx] and current_text == target_str:
        return _payload(EVENT_SET_ZIDINGYI, E_ERR_ZIDINGYI_SAME_TARGET)
    if not _guide_choice(state, tw, target_idx, target_str):
        return _payload(EVENT_SET_ZIDINGYI, E_ERR_ZIDINGYI_BEFORE_ERROR)
    root = _ensure_root(state)
    root['targets'] = [target_idx]
    root['target_zidingyi'] = target_str
    if target_str:
        bg = dict(_as_map(root.get('target_zidingyi_bg')))
        bg[target_str] = target_idx
        root['target_zidingyi_bg'] = bg
    return _payload(EVENT_SET_ZIDINGYI, 0,
                    {'tid': target_idx, 'targets': [target_idx],
                     'target_zidingyi': target_str})


def finish_new_progress(state, tw):
    from . import p9_jianghu_adventure as adventure
    root = _view_root(state)
    data = {'is_reward': True, 'attr': {}}
    if _int_or_zero(root.get('new_progress_state', 0)) != 0:
        return _payload(EVENT_CHARACTER_CHANGE, 0, data)
    if (adventure.TASKS in state and adventure.SELECTION not in state.get(
            'adventure', {}).get('finally_finished', {})
            and (adventure._guide_id(state) or state['base']['level'] < tw.get('tasks', 2730)['open_level'])):
        return _payload(EVENT_CHARACTER_CHANGE, ERR_CHARACTER_YUSHE_FAIL, data)
    root = _ensure_root(state)
    root['new_progress_state'] = 1
    return _payload(EVENT_CHARACTER_CHANGE, 0, dict(data))


# ---------------------------------------------------------------- talents

def _talent_row(tw, talent_id):
    if type(talent_id) is not int:
        return None
    row = talents(tw).get(talent_id)
    if not isinstance(row, Mapping) or row.get('id') != talent_id:
        return None
    return row


def _talent_effect(tw, row):
    ref = row.get('effect') if isinstance(row, Mapping) else None
    if not isinstance(ref, (tuple, list)) or len(ref) != 1 or type(ref[0]) is not int:
        return None
    effect = talent_effects(tw).get(ref[0])
    return effect if isinstance(effect, Mapping) else None


def _talent_attr_id(tw, talent_id):
    for attr_id, row in attr2talent(tw).items():
        if not isinstance(row, Mapping):
            continue
        ids = row.get('talent_ids')
        if isinstance(ids, (tuple, list)) and talent_id in ids and type(attr_id) is int:
            return attr_id
    return None


def _thresholds_ok(row, key, values):
    params = row.get(key)
    if params is None:
        return True
    if type(params) not in (tuple, list):
        return False
    for pair in params:
        if type(pair) not in (tuple, list) or len(pair) != 2:
            return False
        attr, threshold = pair
        if type(attr) is not int or type(threshold) is not int:
            return False
        value = values.get(attr, 0)
        if type(value) is not int or value < threshold:
            return False
    return True


def unlock_talent(state, tw, talent_id):
    data = talent_id if type(talent_id) is int else 0
    row = _talent_row(tw, talent_id)
    if (row is None or _talent_effect(tw, row) is None
            or _talent_attr_id(tw, talent_id) is None):
        return _payload(EVENT_TALENT_UNLOCK, E_ERR_TALENT_NOT_IN_TABLE, data)
    root = _view_root(state)
    unlocked = _as_map(root.get('unlock_talent'))
    if talent_id in unlocked:
        return _payload(EVENT_TALENT_UNLOCK, E_ERR_TALENT_HAS_USED, data)
    if row.get('unlock_quest'):
        return _payload(EVENT_TALENT_UNLOCK, E_ERR_TALENT_TASK_ERROR, data)
    values = _as_map(root.get('character_values'))
    if not _thresholds_ok(row, 'unlock_param', values):
        return _payload(EVENT_TALENT_UNLOCK, E_ERR_TALENT_VAL_ERROR, data)
    root = _ensure_root(state)
    mapping = dict(_map(root, 'unlock_talent'))
    mapping[talent_id] = 1
    root['unlock_talent'] = mapping
    return _payload(EVENT_TALENT_UNLOCK, 0, talent_id)


def equip_talent(state, tw, pos, talent_id):
    data = {'pos': pos, 'talent_id': talent_id}
    if type(pos) is not int or pos not in TALENT_POSITIONS:
        return _payload(EVENT_TALENT_EQUIP, E_ERR_TALENT_POS_ERROR, dict(data))
    root = _view_root(state)
    if type(talent_id) is int and talent_id == -1:
        equipped = _as_map(root.get('talent'))
        if pos in equipped:
            root = _ensure_root(state)
            mapping = dict(_map(root, 'talent'))
            mapping.pop(pos, None)
            root['talent'] = mapping
        return _payload(EVENT_TALENT_EQUIP, 0, dict(data))
    row = _talent_row(tw, talent_id)
    if (row is None or _talent_effect(tw, row) is None
            or _talent_attr_id(tw, talent_id) is None):
        return _payload(EVENT_TALENT_EQUIP, E_ERR_TALENT_NOT_IN_TABLE, dict(data))
    positions = row.get('position')
    if not isinstance(positions, (tuple, list)) or pos not in positions:
        return _payload(EVENT_TALENT_EQUIP, E_ERR_TALENT_POS_ERROR, dict(data))
    unlocked = _as_map(root.get('unlock_talent'))
    if talent_id not in unlocked or row.get('unlock_quest'):
        return _payload(EVENT_TALENT_EQUIP, E_ERR_TALENT_TASK_ERROR, dict(data))
    values = _as_map(root.get('character_values'))
    if (not _thresholds_ok(row, 'unlock_param', values)
            or not _thresholds_ok(row, 'equip_param', values)):
        return _payload(EVENT_TALENT_EQUIP, E_ERR_TALENT_VAL_ERROR, dict(data))
    equipped = _as_map(root.get('talent'))
    if equipped.get(pos) == talent_id:
        return _payload(EVENT_TALENT_EQUIP, 0, dict(data))
    group = row.get('group')
    for slot, other_id in equipped.items():
        if slot == pos:
            continue
        if other_id == talent_id:
            return _payload(EVENT_TALENT_EQUIP, E_ERR_TALENT_HAS_USED, dict(data))
        other_row = _talent_row(tw, other_id)
        if other_row is not None and group is not None and other_row.get('group') == group:
            return _payload(EVENT_TALENT_EQUIP, E_ERR_TALENT_HAS_USED, dict(data))
    root = _ensure_root(state)
    mapping = dict(_map(root, 'talent'))
    mapping[pos] = talent_id
    root['talent'] = mapping
    return _payload(EVENT_TALENT_EQUIP, 0, dict(data))


def swap_talent(state, tw, pos1, pos2):
    data = {'pos1': pos1, 'pos2': pos2}
    if (type(pos1) is not int or type(pos2) is not int
            or pos1 not in TALENT_POSITIONS or pos2 not in TALENT_POSITIONS
            or pos1 == pos2):
        return _payload(EVENT_TALENT_SWAP, E_ERR_SWAP_TALENT_POS_ERROR, dict(data))
    root = _view_root(state)
    equipped = _as_map(root.get('talent'))
    tid1, tid2 = equipped.get(pos1), equipped.get(pos2)
    if tid1 is None and tid2 is None:
        return _payload(EVENT_TALENT_SWAP, 0, dict(data))
    rows = {}
    for tid in {tid for tid in (tid1, tid2) if tid is not None}:
        row = _talent_row(tw, tid)
        if row is None or _talent_effect(tw, row) is None:
            return _payload(EVENT_TALENT_SWAP, E_ERR_TALENT_NOT_IN_TABLE, dict(data))
        rows[tid] = row
    if tid1 is not None and tid2 is not None and tid1 == tid2:
        return _payload(EVENT_TALENT_SWAP, E_ERR_TALENT_HAS_USED, dict(data))
    for tid, destination in ((tid1, pos2), (tid2, pos1)):
        if tid is None:
            continue
        positions = rows[tid].get('position')
        if not isinstance(positions, (tuple, list)) or destination not in positions:
            return _payload(EVENT_TALENT_SWAP, E_ERR_SWAP_TALENT_POS_ERROR, dict(data))
    if tid1 is not None and tid2 is not None:
        if rows[tid1].get('group') == rows[tid2].get('group'):
            return _payload(EVENT_TALENT_SWAP, E_ERR_TALENT_HAS_USED, dict(data))
    moving = [tid for tid in (tid1, tid2) if tid is not None]
    for slot, other in equipped.items():
        if slot in (pos1, pos2):
            continue
        if other in moving:
            return _payload(EVENT_TALENT_SWAP, E_ERR_TALENT_HAS_USED, dict(data))
        other_row = _talent_row(tw, other)
        if other_row is None:
            continue
        for tid in moving:
            if rows[tid].get('group') == other_row.get('group'):
                return _payload(EVENT_TALENT_SWAP, E_ERR_TALENT_HAS_USED, dict(data))
    root = _ensure_root(state)
    mapping = dict(_map(root, 'talent'))
    if tid2 is None:
        mapping.pop(pos1, None)
    else:
        mapping[pos1] = tid2
    if tid1 is None:
        mapping.pop(pos2, None)
    else:
        mapping[pos2] = tid1
    root['talent'] = mapping
    return _payload(EVENT_TALENT_SWAP, 0, dict(data))


def _character_root(state):
    if not isinstance(state, dict):
        return {}
    root = state.get(ROOT)
    if isinstance(root, dict):
        return root
    return state


def talent_attr_bonus(state, tw):
    """Equipped talent numeric bonuses as integer percentage points.

    See the module SERVER_DRAFT_POLICY for the keys and the growth hook.
    Accepts either a full avatar state ({'character': ...}) or the character
    root mapping directly. Pure: never mutates state or tables.
    """
    root = _character_root(state)
    equipped = _as_map(root.get('talent'))
    seen_groups = set()
    result = {}
    buff_rows = buffs(tw)
    for pos in sorted(slot for slot in equipped if type(slot) is int):
        tid = equipped[pos]
        row = _talent_row(tw, tid)
        if row is None:
            continue
        group = row.get('group')
        if group is not None:
            if group in seen_groups:
                continue
            seen_groups.add(group)
        effect = _talent_effect(tw, row)
        if effect is None:
            continue
        buff_id = effect.get('effect_id')
        if type(buff_id) is not int:
            continue
        buff = buff_rows.get(f'{buff_id}_1')
        if not isinstance(buff, Mapping):
            continue
        for field in TALENT_BUFF_FIELDS:
            value = buff.get(field)
            if type(value) in (int, float):
                points = int(round(value * 100))
                if points:
                    result[field] = result.get(field, 0) + points
        force_ids, force_values = buff.get('forces_id'), buff.get('forces_value')
        if (isinstance(force_ids, (tuple, list)) and isinstance(force_values, (tuple, list))
                and len(force_ids) == len(force_values)):
            for force_id, value in zip(force_ids, force_values):
                if type(force_id) is int and type(value) in (int, float):
                    points = int(round(value * 100))
                    if points:
                        key = f'FORCES_{force_id}'
                        result[key] = result.get(key, 0) + points
    return {key: value for key, value in result.items() if value}


# ---------------------------------------------------------------- faces

def face_slot(tw, face_id):
    face = tw.get('character_face', face_id)
    return tw.get('character_face_resource', face['pic_id'])['position']


def grant_goal_rewards(state, tw, task):
    """rewards[55141..55145] grant signed character_attr values, including hidden axes."""
    from hjyy.sync.p9_jianghu import FAVOR
    root = _ensure_root(state)
    if key := task.get('reward_table_no'):
        values = root['character_values']
        for attr, delta in tw.get('rewards', key)['zhijie_zengjia_guding_xingge']:
            limits = tw.get('character_attr', attr)
            total = values.get(attr, 0) + delta
            values[attr] = max(limits['down_limit'], min(total, limits.get('up_limit', total)))
    for pattern, delta in task.get('like_value', ()):
        setting = tw.get('npc_favor_setting', 1)
        favor = state.setdefault(FAVOR, {}).setdefault('favors', {}).setdefault(pattern, {})
        favor['favor'] = min(setting['ending_of_love'], favor.get('favor', 0) + delta)
    # CharacterService:490, CharacterTargetZidingyi:523–531 read completed
    # target IDs mapped to timestamps. CharacterHandler:80 reads data[-1].
    end = tw.rows['character_yushe_finish'].get(task['no'])
    if end:
        tid, = end['yushe_target']
        root['target_finish_map'][tid] = int(time.time())
        root['targets'] = []
        root['target_zidingyi'] = ''


def equip_face(state, tw, pos, face_id):
    data = {'pos': pos, 'face_id': face_id}
    if type(pos) is not int or pos not in FACE_POSITIONS:
        return _payload(EVENT_FACE_EQUIP, E_ERR_FACE_POS_ERROR, dict(data))
    root = _view_root(state)
    if type(face_id) is int and face_id == -1:
        equipped = _as_map(root.get('equip_faces'))
        if pos in equipped:
            root = _ensure_root(state)
            mapping = dict(_map(root, 'equip_faces'))
            mapping.pop(pos, None)
            root['equip_faces'] = mapping
        return _payload(EVENT_FACE_EQUIP, 0, dict(data))
    if type(face_id) is not int or face_id <= 0:
        return _payload(EVENT_FACE_EQUIP, E_ERR_FACE_NOT_IN_TABLE, dict(data))
    face_table = _table(tw, 'character_face')
    if face_table is not None and not _in_table(face_table, face_id):
        return _payload(EVENT_FACE_EQUIP, E_ERR_FACE_NOT_IN_TABLE, dict(data))
    faces = _as_map(root.get('faces'))
    if face_id not in faces or not isinstance(faces[face_id], Mapping):
        return _payload(EVENT_FACE_EQUIP, E_ERR_FACE_NOT_OBTAIN, dict(data))
    equipped = _as_map(root.get('equip_faces'))
    if equipped.get(pos) == face_id:
        return _payload(EVENT_FACE_EQUIP, 0, dict(data))
    for slot, other in equipped.items():
        if slot != pos and other == face_id:
            return _payload(EVENT_FACE_EQUIP, E_ERR_FACE_HAS_USED, dict(data))
    if (any(row.get('type') == 1 and row.get('face_character') == face_id
            for row in _rows(tw, 'character_yushe_data').values())
            and pos != face_slot(tw, face_id)):
        return _payload(EVENT_FACE_EQUIP, E_ERR_FACE_POS_ERROR, dict(data))
    root = _ensure_root(state)
    mapping = dict(_map(root, 'equip_faces'))
    mapping[pos] = face_id
    root['equip_faces'] = mapping
    return _payload(EVENT_FACE_EQUIP, 0, dict(data))


def show_faces(state, tw):
    root = _view_root(state)
    new_value = not bool(root.get('show_faces', False))
    root = _ensure_root(state)
    root['show_faces'] = new_value
    return _payload(EVENT_SHOW_FACES, 0, {'show_faces': new_value})


# ---------------------------------------------------------------- lingxi

def clear_pending():
    """Clear the in-process pending Lingxi application table."""
    _pending.clear()


def pending_applications():
    return deepcopy(_pending)


def lingxi_config(tw):
    rows = _table(tw, 'npc_follow_lingxi')
    if not rows:
        return None
    row = rows.get(1, rows.get('1'))
    if not isinstance(row, Mapping):
        return None
    config = {}
    for name in ('respond_time', 'send_request_time', 'interact_time', 'interact_distance'):
        value = row.get(name)
        if type(value) is not int or value < 0:
            return None
        config[name] = value
    return config


def _now():
    return time.monotonic()


def _expire_locked(config, now):
    timeout = config['respond_time']
    for npc_id in list(_pending):
        record = _pending.get(npc_id)
        created = record.get('created') if isinstance(record, dict) else None
        if type(created) not in (int, float) or now - created > timeout:
            _pending.pop(npc_id, None)


def lingxi_apply(tw, npc_id, applicant_guid, applicant_nick='', owner_guid=None, now=None):
    if type(npc_id) is not int or npc_id <= 0:
        return {'errcode': ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT,
                'payload': _lingxi_payload(LINGXI_EVENT_APPLY_TO_LINGXI,
                                           ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT)}
    config = lingxi_config(tw)
    if config is None:
        return {'errcode': ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT,
                'payload': _lingxi_payload(LINGXI_EVENT_APPLY_TO_LINGXI,
                                           ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT)}
    current = _now() if now is None else now
    _expire_locked(config, current)
    if npc_id in _pending:
        return {'errcode': ERR_NPC_TOKEN_BEEN_APPLIED_TO_LINGXI,
                'payload': _lingxi_payload(LINGXI_EVENT_APPLY_TO_LINGXI,
                                           ERR_NPC_TOKEN_BEEN_APPLIED_TO_LINGXI)}
    nick = applicant_nick if isinstance(applicant_nick, str) else ''
    owner = owner_guid if type(owner_guid) is int else applicant_guid
    record = {'npc_id': npc_id, 'applicant_guid': applicant_guid,
              'owner_guid': owner, 'applicant_nickname': nick, 'created': current}
    _pending[npc_id] = record
    payload = _lingxi_payload(LINGXI_EVENT_APPLY_TO_LINGXI, LINGXI_OK,
                              {'npc_id': npc_id}, npc_id=npc_id)
    owner_payload = None
    if owner != applicant_guid:
        owner_payload = _lingxi_payload(
            LINGXI_EVENT_RECEIVE_LINGXI_APPLY, LINGXI_OK,
            {str(applicant_guid): {'base': {'nickname': nick}}}, npc_id=npc_id)
    return {'errcode': LINGXI_OK, 'record': deepcopy(record),
            'payload': payload, 'owner_payload': owner_payload}


def _parse_lingxi_reply(data):
    npc_id, accept = None, None
    if type(data) is int:
        npc_id, accept = data, True
    elif type(data) in (list, tuple):
        if len(data) >= 1:
            npc_id = data[0]
        if len(data) >= 2:
            decision = data[1]
            if type(decision) is bool:
                accept = decision
            elif type(decision) is int:
                accept = decision != 0
    elif type(data) is dict:
        for key in ('npc_id', 'id', 'npcId'):
            if key in data:
                npc_id = data[key]
                break
        if 'errcode' in data:
            value = data['errcode']
            if type(value) is int:
                accept = value == LINGXI_OK
            else:
                return None
        else:
            for key in ('accept', 'agree', 'ok', 'result', 'status'):
                if key in data:
                    value = data[key]
                    if type(value) is bool:
                        accept = value
                    elif type(value) is int:
                        accept = value != 0
                    else:
                        return None
                    break
            if accept is None:
                accept = True
    else:
        return None
    if type(npc_id) is not int or npc_id <= 0:
        return None
    return npc_id, bool(accept)


def lingxi_reply(tw, data, replier_guid, replier_nick='', now=None):
    parsed = _parse_lingxi_reply(data)
    config = lingxi_config(tw)
    if parsed is None or config is None:
        return {'errcode': ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT,
                'payload': _lingxi_payload(LINGXI_EVENT_RECEIVE_LINGXI_REPLY,
                                           ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT)}
    npc_id, accept = parsed
    current = _now() if now is None else now
    record = _pending.get(npc_id)
    if record is not None:
        created = record.get('created')
        if type(created) not in (int, float) or current - created > config['respond_time']:
            _pending.pop(npc_id, None)
            return {'errcode': ERR_NPC_TOKEN_INTERACT_TIME_OVER,
                    'payload': _lingxi_payload(
                        LINGXI_EVENT_RECEIVE_LINGXI_REPLY,
                        ERR_NPC_TOKEN_INTERACT_TIME_OVER)}
    _expire_locked(config, current)
    if record is None:
        return {'errcode': ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT,
                'payload': _lingxi_payload(LINGXI_EVENT_RECEIVE_LINGXI_REPLY,
                                           ERR_NPC_TOKEN_APPLY_TO_LINGXI_CONTENT)}
    if record.get('owner_guid') != replier_guid:
        return {'errcode': ERR_NPC_TOKEN_OWNER_BEEN_APPLIED_BY_OTHERS,
                'payload': _lingxi_payload(
                    LINGXI_EVENT_RECEIVE_LINGXI_REPLY,
                    ERR_NPC_TOKEN_OWNER_BEEN_APPLIED_BY_OTHERS)}
    _pending.pop(npc_id, None)
    reply_code = LINGXI_OK if accept else ERR_NPC_TOKEN_REJECT_TO_LINGXI
    nick = replier_nick if isinstance(replier_nick, str) else ''
    payload = _lingxi_payload(
        LINGXI_EVENT_RECEIVE_LINGXI_REPLY, LINGXI_OK,
        {'nickname': nick, 'errcode': reply_code, 'npc_id': npc_id})
    applicant_guid = record.get('applicant_guid')
    ack = None
    if applicant_guid != replier_guid:
        ack = _lingxi_payload(LINGXI_EVENT_APPLY_TO_LINGXI, LINGXI_OK,
                              {'npc_id': npc_id}, npc_id=npc_id)
    return {'errcode': LINGXI_OK, 'applicant_guid': applicant_guid,
            'reply_code': reply_code, 'accepted': accept,
            'payload': payload, 'ack': ack}
