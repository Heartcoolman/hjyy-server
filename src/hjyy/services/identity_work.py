"""TW 63.1.1.79 identity_work (市井百业天赋) events. server-only draft.

Client contract (TW 63.1.1.79 archive):
- Six C2S requests all answer S2C identity_work_do_event(Int err, Int event, Dict data).
  peiyuan_pro_service.rpc_do_event: err != 0 shows errcode.get_msg_from_code(err) and
  returns; otherwise event maps to a GUI event:
  E_TALENT_UPGRADE=1, E_SKILL_ACTIVATE=2, E_TALENT_INLAY=3, E_TALENT_INLAY_OFF=4,
  E_TALENT_REFRESH=6 (also used for authenticate), E_CLEAN_READ_POINT=7.
  The detail GUI reads data['talent_id'] on upgrade/inlay/inlay_off, data['skill_id']
  on skill activate, and data['talent_id_list'] (list) on red point clean.
- talent: identity_work.talent {talent_id: level}. identity_work_talent rows:
  level_up_limit 10 (stage 1-2) / 15 (stage 3-4); enhance_condition 10/15;
  open_condition (prev_talent, prev_limit) on every talent except 1, 6, 11, 16;
  first talent of a stage opens when base.level >= identity_work_stage_ui_name[stage].unlock_level
  (30/90/110/140) and the previous stage is fully trained (client check_stage_unlock).
- upgrade cost: gold row identity_work_upgrade[talent.level_up_token_exp]
  (token_id 3 = 铜币 = base.gold), item row identity_work_upgrade[talent.level_up_exp],
  both columns keyed 'level_{cur+1}'. Item is talent.level_up_stuff_id (3188044) from
  normal_stuffs_data. Errors: ERR_MAX_LEVEL 143339, ERR_PRE_TALENT_NOT_LEVEL 143341,
  ERR_NOT_AVATAR_LEVEL 143370, ERR_NOT_ENOUGH_STUFF 143343, ERR_PRE_TALENT_NOT_STAGE 143359.
- inlay: elite_chef_stuffs_data item ID (24 hex key) moved into identity_work.inlay[talent_id];
  client get_talent_cur_inlay_stuff reads No, ID and extra.cost_stuff_up. Pair must exist in
  identity_work_talent_inlay['{talent_id}_{stuff_no}']. Talent level must reach
  enhance_condition. Errors 143349 NOT_HAS_STUFF, 143351 TALENT_LEVEL_NOT_ENOUGH,
  143352 NOT_INLAY_STUFF, 143354 NOT_HAS_INLAY, 143358 NOT_ENOUGH_BAG_SPACE.
- inlay_off returns the item to elite_chef_stuffs_data (no `extra` field there).
- authenticate: rpc_identity_work_talent_authenticate(item ID). Item No must be 3188045;
  identity_work_authenticate['{3188045}_{new_identity}_{idx}'] final_stuff_id weights
  pick the new No (hd_id = identity.new_identity 1..4; idx = item.cost_stuff_up clamped
  to 0..4). The old item is replaced in the elite bag by a fresh item with cost_stuff_up 0.
  Errors: 143356 NOT_HAS_STUFF_DURING_AUTHENTICATE, 143357 NOT_A_AUTHENTICATE_STUFF.
- talent_skill: identity_work_talent_skill[skill_id] needs stage_name (stage, total
  talent level) over identity_work_stage_to_talent[stage].id_list and stuff_id
  (3188044, count) from normal_stuffs_data. Errors HAS_SKILL 143344,
  ERR_TALENT_LEVEL_NOT_ENOUGH 143351, ERR_NOT_ENOUGH_STUFF 143343.
- clean_read_point: rpc_identity_work_clean_read_point(talent_id_list); clears
  identity_work.red_point entries; always OK (event 7).

SERVER_DRAFT_POLICY (draft choices without client/server evidence):
- Failed events answer (err, 0, {}).
- Elite bag indexes are 1-based like the normal stuff bag; capacity defaults to 100
  (stuff_config[18].initial_num).
- authenticate outputs a fresh item keeping bind/wrap_count, with cost_stuff_up 0.
- upgrade_talent pays gold then consumes the item stacks (bound stacks last); the
  talent level is stored as an int level (no per-level exp).
- Authentication and item rolls use day_play.RANDOM unless an rng is passed.
- Every failure returns its error code without touching state.
"""
from collections.abc import Mapping
from copy import deepcopy

from hjyy.protocol.entity_id import new_id
from hjyy.services import day_play
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync import p7_life_craft
from hjyy.sync.live import FieldError

INSTANCE_ID = p7_life_craft.INSTANCE_ID
IDENTITY_WORK = p7_life_craft.IDENTITY_WORK
ELITE_CHEF = p7_life_craft.ELITE_CHEF

OK = 0
E_TALENT_UPGRADE = 1
E_SKILL_ACTIVATE = 2
E_TALENT_INLAY = 3
E_TALENT_INLAY_OFF = 4
E_TALENT_AUTHENTICATE = 5
E_TALENT_REFRESH = 6
E_CLEAN_READ_POINT = 7

ERR_MAX_LEVEL = 143339
ERR_NOT_STUFF = 143340
ERR_PRE_TALENT_NOT_LEVEL = 143341
ERR_NOT_AVATAR_LEVEL = 143370
ERR_NOT_ENOUGH_LEVEL = 143342
ERR_NOT_ENOUGH_STUFF = 143343
HAS_SKILL = 143344
ERR_NOT_IDENTITY = 143345
ERR_NOT_HAS_STUFF = 143349
ERR_HAS_INLAY = 143350
ERR_TALENT_LEVEL_NOT_ENOUGH = 143351
ERR_NOT_INLAY_STUFF = 143352
ERR_NOT_HAS_INLAY = 143354
ERR_BAG_IS_FULL = 143355
ERR_NOT_HAS_STUFF_DURING_AUTHENTICATE = 143356
ERR_NOT_A_AUTHENTICATE_STUFF = 143357
ERR_NOT_ENOUGH_BAG_SPACE = 143358
ERR_PRE_TALENT_NOT_STAGE = 143359
LACK_GOLD = 22

AUTHENTICATE_STUFF = 3188045
LEVEL_UP_STUFF = 3188044
AUTHENTICATE_STAGES = 5  # idx 0..4: tf_level (0,1) (1,2) (2,3) (3,99) (3,99)
IDENTITY_RANGE = (1, 2, 3, 4)  # hd_id / new_identity values


def inlay_key(talent_id, stuff_no):
    return f'{talent_id}_{stuff_no}'


def authenticate_key(stuff_no, new_identity, idx):
    return f'{stuff_no}_{new_identity}_{idx}'


def _commit(state, trial):
    state.clear()
    state.update(trial)


def _int_or(value, default=0):
    return value if type(value) is int else default


def _dict(value):
    return value if type(value) is dict else {}


def _table(tw, name):
    value = tw.rows.get(name)
    return value if isinstance(value, Mapping) else {}


def _text(value):
    """Wire strings arrive as UTF-8 bytes (prop_codec)."""
    if type(value) is bytes:
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError:
            return None
    return value


def _talent_row(tw, talent_id):
    if type(talent_id) is not int:
        return None
    row = _table(tw, 'identity_work_talent').get(talent_id)
    return row if isinstance(row, Mapping) else None


def _elite_keys(bag):
    return sorted(key for key, item in bag.items()
                  if type(key) is str and INSTANCE_ID.fullmatch(key) and type(item) is dict)


def _elite_free_index(bag, tw):
    used = {bag[key]['index'] for key in _elite_keys(bag) if type(bag[key].get('index')) is int}
    capacity = bag.get('capacity')
    if type(capacity) is not int or capacity <= 0:
        row = _table(tw, 'stuff_config').get(18)
        capacity = row.get('initial_num') if isinstance(row, Mapping) \
            and type(row.get('initial_num')) is int else p7_life_craft.ELITE_CHEF_CAPACITY
    for index in range(1, capacity + 1):
        if index not in used:
            return index
    return None


def _normal_bag(data):
    bag = data.get(NORMAL_BAG)
    return bag if type(bag) is dict else {}


def _normal_count(state, number):
    total = 0
    for key, item in item_entries(_normal_bag(state)):
        if type(item) is dict and item.get('No') == number:
            total += _int_or(item.get('wrap_count'))
    return total


def _consume(data, number, amount):
    """Remove `amount` of item `number` from normal stacks; bound stacks last."""
    bag = data.get(NORMAL_BAG)
    if type(bag) is not dict:
        return amount == 0
    stacks = [(key, item) for key, item in item_entries(bag)
              if type(item) is dict and item.get('No') == number]
    stacks.sort(key=lambda pair: (-_int_or(pair[1].get('bind')), _int_or(pair[1].get('index'))))
    for key, item in stacks:
        if amount <= 0:
            break
        take = min(amount, _int_or(item.get('wrap_count')))
        item['wrap_count'] -= take
        amount -= take
        if item['wrap_count'] <= 0:
            del bag[key]
    return amount == 0


def upgrade_talent(state, tw, talent_id):
    """rpc_identity_work_talent_upgrade -> (err, event, data)."""
    row = _talent_row(tw, talent_id)
    if row is None:
        return ERR_NOT_STUFF, 0, {}
    root = _dict(state.get(IDENTITY_WORK))
    talents = _dict(root.get('talent'))
    cur = _int_or(talents.get(talent_id))
    limit = _int_or(row.get('level_up_limit'), 10)
    if cur >= limit:
        return ERR_MAX_LEVEL, 0, {}
    if cur == 0:
        condition = row.get('open_condition')
        if condition:
            if not isinstance(condition, (tuple, list)) or len(condition) != 2:
                return ERR_PRE_TALENT_NOT_LEVEL, 0, {}
            prev_tid, prev_level = condition
            if _int_or(talents.get(prev_tid)) < _int_or(prev_level):
                return ERR_PRE_TALENT_NOT_LEVEL, 0, {}
        else:
            stage = _int_or(row.get('stage_name'), 1)
            ui = _table(tw, 'identity_work_stage_ui_name').get(stage)
            unlock = _int_or(ui.get('unlock_level')) if isinstance(ui, Mapping) else 0
            base = _dict(state.get('base'))
            if _int_or(base.get('level')) < unlock:
                return ERR_NOT_AVATAR_LEVEL, 0, {}
            if stage > 1:
                prev = _table(tw, 'identity_work_stage_to_talent').get(stage - 1)
                ids = prev.get('id_list', ()) if isinstance(prev, Mapping) else ()
                for other in ids:
                    other_row = _table(tw, 'identity_work_talent').get(other)
                    other_limit = _int_or(other_row.get('level_up_limit'), 10) \
                        if isinstance(other_row, Mapping) else 10
                    if _int_or(talents.get(other)) < other_limit:
                        return ERR_PRE_TALENT_NOT_STAGE, 0, {}
    upgrades = _table(tw, 'identity_work_upgrade')
    column = f'level_{cur + 1}'
    gold_row = upgrades.get(row.get('level_up_token_exp'))
    gold_cost = _int_or(gold_row.get(column)) if isinstance(gold_row, Mapping) else 0
    item_row = upgrades.get(row.get('level_up_exp'))
    item_count = _int_or(item_row.get(column)) if isinstance(item_row, Mapping) else 0
    stuff_id = _int_or(row.get('level_up_stuff_id'), LEVEL_UP_STUFF)
    gold = _int_or(_dict(state.get('base')).get('gold'))
    if gold < gold_cost:
        return LACK_GOLD, 0, {}
    if _normal_count(state, stuff_id) < item_count:
        return ERR_NOT_ENOUGH_STUFF, 0, {}
    trial = deepcopy(state)
    if gold_cost:
        tbase = trial.get('base')
        if type(tbase) is not dict:
            tbase = trial['base'] = {}
        tbase['gold'] = gold - gold_cost
    if item_count and not _consume(trial, stuff_id, item_count):
        return ERR_NOT_ENOUGH_STUFF, 0, {}
    troot = p7_life_craft.ensure(trial, IDENTITY_WORK)
    ttalent = troot.get('talent')
    if type(ttalent) is not dict:
        ttalent = troot['talent'] = {}
    ttalent[talent_id] = cur + 1
    _commit(state, trial)
    return OK, E_TALENT_UPGRADE, {'talent_id': talent_id, 'talent_level': cur + 1}


def inlay_stuff(state, tw, talent_id, stuff_id):
    """rpc_identity_work_talent_inlay -> (err, event, data)."""
    row = _talent_row(tw, talent_id)
    if row is None:
        return ERR_NOT_STUFF, 0, {}
    root = _dict(state.get(IDENTITY_WORK))
    level = _int_or(_dict(root.get('talent')).get(talent_id))
    if level < _int_or(row.get('enhance_condition'), 10):
        return ERR_TALENT_LEVEL_NOT_ENOUGH, 0, {}
    elite = _dict(state.get(ELITE_CHEF))
    stuff_id = _text(stuff_id)
    if type(stuff_id) is not str or stuff_id not in _elite_keys(elite):
        return ERR_NOT_HAS_STUFF, 0, {}
    item = elite[stuff_id]
    no = item.get('No')
    if type(no) is not int or inlay_key(talent_id, no) not in _table(tw, 'identity_work_talent_inlay'):
        return ERR_NOT_INLAY_STUFF, 0, {}
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, IDENTITY_WORK)
    bag_t = p7_life_craft.ensure(trial, ELITE_CHEF)
    old = _dict(troot.get('inlay')).get(talent_id)
    new_item = dict(bag_t.pop(stuff_id))
    entry = dict(new_item)
    entry['extra'] = {'cost_stuff_up': _int_or(new_item.get('cost_stuff_up'))}
    entry['cost_stuff_up'] = _int_or(new_item.get('cost_stuff_up'))
    entry['ID'] = stuff_id
    if type(old) is dict:
        old_extra = _dict(old.get('extra'))
        back = dict(old)
        back.pop('extra', None)
        back['cost_stuff_up'] = _int_or(old.get('cost_stuff_up'),
                                        _int_or(old_extra.get('cost_stuff_up')))
        free = _elite_free_index(bag_t, tw)
        if free is None:
            return ERR_NOT_ENOUGH_BAG_SPACE, 0, {}
        new_key = new_id().hex()
        back['ID'] = new_key
        back['index'] = free
        bag_t[new_key] = back
    tinlay = troot.get('inlay')
    if type(tinlay) is not dict:
        tinlay = troot['inlay'] = {}
    tinlay[talent_id] = entry
    _commit(state, trial)
    return OK, E_TALENT_INLAY, {'talent_id': talent_id, 'stuff_id': stuff_id}


def inlay_off(state, tw, talent_id):
    """rpc_identity_work_talent_inlay_off -> (err, event, data)."""
    if _talent_row(tw, talent_id) is None:
        return ERR_NOT_STUFF, 0, {}
    root = _dict(state.get(IDENTITY_WORK))
    old = _dict(root.get('inlay')).get(talent_id)
    if type(old) is not dict:
        return ERR_NOT_HAS_INLAY, 0, {}
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, IDENTITY_WORK)
    bag_t = p7_life_craft.ensure(trial, ELITE_CHEF)
    free = _elite_free_index(bag_t, tw)
    if free is None:
        return ERR_NOT_ENOUGH_BAG_SPACE, 0, {}
    item = dict(old)
    item.pop('extra', None)
    new_key = new_id().hex()
    item['ID'] = new_key
    item['index'] = free
    bag_t[new_key] = item
    troot['inlay'].pop(talent_id, None)
    _commit(state, trial)
    return OK, E_TALENT_INLAY_OFF, {'talent_id': talent_id}


def _locate_elite_item(elite, stuff_id):
    if type(stuff_id) is str:
        return stuff_id if stuff_id in _elite_keys(elite) else None
    if type(stuff_id) is int:
        for key in _elite_keys(elite):
            if elite[key].get('No') == stuff_id:
                return key
    return None


def authenticate(state, tw, stuff_id, *, rng=None):
    """rpc_identity_work_talent_authenticate -> (err, event, data).

    Success reports E_TALENT_REFRESH (6) with the new elite bag key.
    """
    elite = _dict(state.get(ELITE_CHEF))
    stuff_id = _text(stuff_id)
    key = _locate_elite_item(elite, stuff_id)
    if key is None:
        if type(stuff_id) in (str, int):
            return ERR_NOT_HAS_STUFF_DURING_AUTHENTICATE, 0, {}
        return ERR_NOT_A_AUTHENTICATE_STUFF, 0, {}
    item = elite[key]
    if item.get('No') != AUTHENTICATE_STUFF:
        return ERR_NOT_A_AUTHENTICATE_STUFF, 0, {}
    new_identity = _dict(state.get('identity')).get('new_identity')
    if type(new_identity) is not int or new_identity not in IDENTITY_RANGE:
        return ERR_NOT_A_AUTHENTICATE_STUFF, 0, {}
    stage = max(0, min(AUTHENTICATE_STAGES - 1, _int_or(item.get('cost_stuff_up'))))
    row = _table(tw, 'identity_work_authenticate').get(
        authenticate_key(AUTHENTICATE_STUFF, new_identity, stage))
    if not isinstance(row, Mapping):
        return ERR_NOT_A_AUTHENTICATE_STUFF, 0, {}
    table = row.get('final_stuff_id') or ()
    numbers = [entry[0] for entry in table if isinstance(entry, (tuple, list)) and len(entry) == 2]
    weights = [entry[1] for entry in table if isinstance(entry, (tuple, list)) and len(entry) == 2]
    if not numbers or sum(weights) <= 0:
        return ERR_NOT_A_AUTHENTICATE_STUFF, 0, {}
    rng = day_play.RANDOM if rng is None else rng
    new_no = rng.choices(numbers, weights=weights)[0]
    trial = deepcopy(state)
    bag_t = p7_life_craft.ensure(trial, ELITE_CHEF)
    old_item = dict(bag_t.pop(key))
    free = _elite_free_index(bag_t, tw)
    if free is None:
        return ERR_NOT_ENOUGH_BAG_SPACE, 0, {}
    new_key = new_id().hex()
    fresh = dict(old_item)
    fresh['No'] = new_no
    fresh['ID'] = new_key
    fresh['index'] = free
    fresh['cost_stuff_up'] = 0
    fresh['bind'] = _int_or(fresh.get('bind'))
    fresh['wrap_count'] = fresh.get('wrap_count') if type(fresh.get('wrap_count')) is int else 1
    fresh['stuff_add_ts'] = _int_or(fresh.get('stuff_add_ts'))
    bag_t[new_key] = fresh
    _commit(state, trial)
    return OK, E_TALENT_REFRESH, {'stuff_id': key, 'new_stuff_no': new_no, 'new_stuff_id': new_key}


def activate_talent_skill(state, tw, skill_id):
    """rpc_identity_work_talent_skill_activate -> (err, event, data)."""
    row = _table(tw, 'identity_work_talent_skill').get(skill_id) if type(skill_id) is int else None
    if not isinstance(row, Mapping):
        return ERR_NOT_STUFF, 0, {}
    root = _dict(state.get(IDENTITY_WORK))
    skills = _dict(root.get('talent_skill'))
    if _int_or(skills.get(skill_id)):
        return HAS_SKILL, 0, {}
    stage_name = row.get('stage_name') or (0, 0)
    stage, need = _int_or(stage_name[0]), _int_or(stage_name[1])
    ids_row = _table(tw, 'identity_work_stage_to_talent').get(stage)
    ids = ids_row.get('id_list', ()) if isinstance(ids_row, Mapping) else ()
    talents = _dict(root.get('talent'))
    total = sum(_int_or(talents.get(tid)) for tid in ids)
    if total < need:
        return ERR_TALENT_LEVEL_NOT_ENOUGH, 0, {}
    stuff = row.get('stuff_id') or (0, 0)
    stuff_no, count = _int_or(stuff[0]), _int_or(stuff[1])
    if _normal_count(state, stuff_no) < count:
        return ERR_NOT_ENOUGH_STUFF, 0, {}
    trial = deepcopy(state)
    if count and not _consume(trial, stuff_no, count):
        return ERR_NOT_ENOUGH_STUFF, 0, {}
    troot = p7_life_craft.ensure(trial, IDENTITY_WORK)
    tskills = troot.get('talent_skill')
    if type(tskills) is not dict:
        tskills = troot['talent_skill'] = {}
    tskills[skill_id] = 1
    _commit(state, trial)
    return OK, E_SKILL_ACTIVATE, {'skill_id': skill_id}


def _point_ids(slot_or_id):
    if type(slot_or_id) is int:
        raw = [slot_or_id]
    elif isinstance(slot_or_id, Mapping):
        raw = list(slot_or_id.keys())
    elif isinstance(slot_or_id, (list, tuple, set)):
        raw = list(slot_or_id)
    else:
        raw = []
    ids = []
    for item in raw:
        if type(item) is int and item > 0 and item not in ids:
            ids.append(item)
    return ids


def clean_read_point(state, tw, slot_or_id):
    """rpc_identity_work_clean_read_point -> (err, event, data). Idempotent OK."""
    ids = _point_ids(slot_or_id)
    root = _dict(state.get(IDENTITY_WORK))
    red = _dict(root.get('red_point'))
    clear = [tid for tid in ids if tid in red]
    if clear:
        trial = deepcopy(state)
        troot = p7_life_craft.ensure(trial, IDENTITY_WORK)
        tred = troot.get('red_point')
        if type(tred) is not dict:
            tred = troot['red_point'] = {}
        for tid in clear:
            tred.pop(tid, None)
        _commit(state, trial)
    return OK, E_CLEAN_READ_POINT, {'talent_id': ids[0] if ids else 0, 'talent_id_list': list(ids)}
