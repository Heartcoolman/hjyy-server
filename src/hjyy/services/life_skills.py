"""TW 63.1.1.79 life skills, collect / occupy / life equipment and free compose. server-only draft.

Client contract (TW 63.1.1.79 archive):
- interact_com_learn_skill(title, skill_id, skill_level): client sends
  INTERACTCOM_COLLECT_SKILL=0 for '採集技能' and INTERACTCOM_COMPOSE_SKILL=1 for
  '合成技能'. S2C interact_com_learn_skill_back(e_c, data) expects
  data['data'] as a 2-item list (skill_type, skill_id); e_c != 0 shows
  errcode.get_msg_from_code(e_c).
- Skill store: interactcom_skill.collect_skill / compose_skill are
  {skill_id: [level, exp]} (life_util.get_skill_level). Need exp for the next
  level is com_collect_skill / com_compose_skill[f'{skill_id}_{skill_level}'].exp.
- rpc_interactcom_collect(entity_id, tool_id_str) -> _back(e_c). Tool ids are
  life_equip_data rows with collect_type == 1 (348003..348022). Error codes:
  ERR_COLLECT_DATA_INVALID 109306, ERR_NOT_COLLECTED_SKILL 109308,
  ERR_COLLECT_TOOL_INVALID 109310, ERR_AVATAR_IN_COLLECTING 109304.
- rpc_interactcom_collect_accelerate(collect_id, accelerate_level) with
  accelerate_level = result - 1 (0 or 1) -> _back(e_c, data). Codes: 152511
  FAILED, 152512 NOT_START, 152513 NOT_SUPPORT, 152514 WRONG_TARGET,
  152515 TOO_FAST.
- rpc_ahead_finish_collect(collect_id) -> rpc_interactcom_finish_collect_back(e_c).
- rpc_interactcom_occupy_use(entity_id) -> _back(e_c);
  rpc_interactcom_release_use(entity_id) sends no reply. ERR_AVATAR_IN_USEING 109320.
- rpc_interactcom_get_build_interactcom_info(comp_list) -> _back(e_c, data);
  the client GUI reads data['data']. Returns (0, {'data': {}}).
- life_attr_hum_modify_water_level(lv), no reply; lv in WATER_LEVELS.
- rpc_life_equips_open_suit_fangan() -> _back(e_c). The client opens
  suit_no = life_equip_suit_open + 1 up to 6. life_equip_panel.py:257–272 reads
  life_suit_unlock_cost[suit_no].fee. Only row 1 omits the fee.
  Codes 109507 NO_EXISTS, 109508 LIMIT, 109509 NO_GOLD.
- rpc_life_equips_equip_stuff(equip_id, suit_no) -> _back(e_c). The client
  checks equip_stuffs_data, level_require and has_repeat_life_equip: another
  life equip of the same suit_type (suit//100) and part (type) in a different
  suit shows a confirm dialog; the request is still sent. Same-suit same-part
  is a slot replacement.
- rpc_life_equip_active_suit_fangan(suit_no, is_no), no reply.
- rpc_life_equip_clear_destroy_record(), no reply.
- rpc_life_equip_equip(item_no), no reply; anqi_data.life_equip_no.
- rpc_life_equip_open_umbrella(), no reply; only interact_func == (1,) umbrella
  rows (348033..348037) open; anqi_data.life_equip_open_umbrella.

SERVER_DRAFT_POLICY (no client/server evidence, draft choices):
- The active collection is kept in interactcom_skill.collect (server-only,
  persisted): {entity_id, tool_id, skill_id, accelerate}.
- Occupied entities live in interactcom_skill.occupy {entity_id: 1}.
- A collect run picks the highest learned collect skill, starts at
  accelerate=0 and gains max(1, need_exp * (10 + rate) // 100) skill exp on
  finish, where rate is collect_skill_exp_reward[f'{sid}_{level}'].rate.
  Level-up rewards come from collect_skill_level_reward.add_exp and are added
  to base.exp. com_collect_skill.reward is rolled with day_play.roll; rows
  whose rewards table has unsupported columns (55074..55079) drop nothing.
- life_equip_suit_open starts at 0 for an uninitialized character.
- Life bag capacity defaults to 30 (stuff_config[1].initial_num); bag indexes
  start at 0 like services/equipment._free.
- Water level is mirrored into life_attr_data.hum_suffer and persisted in
  life_attr_data.water_level; fetch_life_attrs refills hum_suffer from it.
- free_compose succeeds when rng.random() < rate; the level passed to
  day_play.roll is base.level (min 1).
- Every failure returns its error code without touching state.
"""
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy

from hjyy.services import day_play
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync import p7_life_craft
from hjyy.sync.equipment import BAG as EQUIP_BAG
from hjyy.sync.live import FieldError

INSTANCE_ID = p7_life_craft.INSTANCE_ID

OK = day_play.OK
BAG_FULL = day_play.BAG_FULL  # 30 ERR_BAG_TOO_FULL
LACK_STUFF = 31  # ERR_LACK_STUFF
LACK_GOLD = 22  # ERR_LACK_GOLD
LACK_LEVEL = 112006  # ERR_LACK_LEVEL
LEARN_SKILL_FAIL = 103008  # ERR_LEARN_SKILL_FAIL
NO_EQUIP = 112011  # NO_EQUIP (equip_attr_consts)
LIFE_WEAPON_BAG_FULL = 109457  # ERR_BAG_TOO_FULL_LIFE_WEAPON
FANGAN_NO_EXISTS = 109507  # ERR_LIFE_EQUIPS_FANGAN_NO_EXISTS
FANGAN_LIMIT = 109508  # ERR_LIFE_EQUIPS_FANGAN_LIMIT
FANGAN_NO_GOLD = 109509  # ERR_LIFE_EQUIPS_FANGAN_NO_GOLD
COLLECT_DATA_INVALID = 109306  # ERR_COLLECT_DATA_INVALID
NOT_COLLECTED_SKILL = 109308  # ERR_NOT_COLLECTED_SKILL
COLLECT_TOOL_INVALID = 109310  # ERR_COLLECT_TOOL_INVALID
COLLECT_TOOL_DUR = 109311  # ERR_COLLECT_TOOL_DUR_NOT_ENOUGH (client side)
AVATAR_IN_COLLECTING = 109304  # ERR_AVATAR_IN_COLLECTING
INTER_COM_CAN_NOT_USE = 109314  # ERR_INTER_COM_CAN_NOT_USE
AVATAR_IN_USEING = 109320  # ERR_AVATAR_IN_USEING
INTERACT_OWN_BY_OTHER = 109217  # ERR_INTERACT_OWN_BY_OTHER
ACCELERATE_FAILED = 152511
ACCELERATE_NOT_START = 152512
ACCELERATE_NOT_SUPPORT = 152513
ACCELERATE_WRONG_TARGET = 152514
ACCELERATE_TOO_FAST = 152515
CANNOT_FIND_SYNTHETIC = 109463  # ERR_INTER_COM_CAN_NOT_FIND_SYNTHETIC
HAS_GET_FORMULA = 109355  # ERR_HAS_GET_FORMULA

COLLECT, COMPOSE = 0, 1
SKILL_TABLES = {COLLECT: 'com_collect_skill', COMPOSE: 'com_compose_skill'}
SKILL_ROOTS = {COLLECT: 'collect_skill', COMPOSE: 'compose_skill'}
TITLES = {'採集技能': COLLECT, '采集技能': COLLECT, '合成技能': COMPOSE}

LIFE_ATTR_FIELDS = ('temp_orig', 'temp_extra', 'temp_suffer', 'temp_is_lock',
                    'hum_extra', 'hum_suffer', 'hum_is_lock')
WATER_LEVELS = (0, 1, 2, 4, 5)  # WATER_HUM_TYPE0..4 on the client
FANGAN_MAX = 6  # life equip GUI MAX_FANGAN
UMBRELLA_FUNC = (1,)
LIFE_EQUIPS = p7_life_craft.LIFE_EQUIPS


def _commit(state, trial):
    state.clear()
    state.update(trial)


def _positive_int(value):
    return type(value) is int and value > 0


def _int_or(value, default=0):
    return value if type(value) is int else default


def _dict(value):
    return value if type(value) is dict else {}


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _text(value):
    """Wire strings arrive as UTF-8 bytes (prop_codec)."""
    if type(value) is bytes:
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError:
            return None
    return value


def _table(tw, name):
    return _mapping(tw.rows.get(name))


def _stuff_initial(tw, number, fallback):
    row = _table(tw, 'stuff_config').get(number)
    if isinstance(row, Mapping) and _positive_int(row.get('initial_num')):
        return row['initial_num']
    return fallback


def _held(bag, number):
    bag = _dict(bag)
    total = 0
    for key, item in item_entries(bag):
        if type(item) is dict and item.get('No') == number:
            total += _int_or(item.get('wrap_count'))
    return total


def _consume_materials(bag, wanted):
    """Remove {number: count} from stack items, bound stacks last. Mutates `bag`."""
    for number in sorted(wanted):
        amount = wanted[number]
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
        if amount > 0:
            return False
    return True


def _normalized_skill(entry):
    """[level, exp] only when stored as a 2-int list."""
    if type(entry) is list and len(entry) == 2 and all(type(v) is int for v in entry):
        return entry
    return None


def parse_title(title):
    """Map interact_com_learn_skill type to 0 collect / 1 compose. None if unknown."""
    if type(title) is int and title in TITLES.values():
        return title
    title = _text(title)
    if type(title) is str:
        return TITLES.get(title.strip())
    return None


def learn_skill(state, tw, title, skill_id, skill_level):
    """interact_com_learn_skill -> (err, {'data': [skill_type, skill_id]})."""
    shown = parse_title(title)
    out = {'data': [shown if shown is not None else COLLECT, skill_id if type(skill_id) is int else 0]}
    if shown is None or type(skill_id) is not int or type(skill_level) is not int \
            or skill_level < 1:
        return LEARN_SKILL_FAIL, out
    row = _table(tw, SKILL_TABLES[shown]).get(f'{skill_id}_{skill_level}')
    if not isinstance(row, Mapping) or row.get('skill_id') != skill_id \
            or row.get('skill_level') != skill_level:
        return LEARN_SKILL_FAIL, out
    root = _dict(state.get(p7_life_craft.INTERACTCOM_SKILL))
    skills = _dict(root.get(SKILL_ROOTS[shown]))
    current = _normalized_skill(skills.get(skill_id))
    level = current[0] if current is not None else 0
    if (skill_level == 1 and level != 0) or (skill_level > 1 and level != skill_level - 1):
        return LEARN_SKILL_FAIL, out
    base = _dict(state.get('base'))
    if _int_or(base.get('level')) < _int_or(row.get('player_level')):
        return LACK_LEVEL, out
    fee = _int_or(row.get('learn_fee'))
    gold = _int_or(base.get('gold'))
    if fee > 0 and gold < fee:
        return LACK_GOLD, out
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.INTERACTCOM_SKILL)
    tskills = troot.get(SKILL_ROOTS[shown])
    if type(tskills) is not dict:
        tskills = troot[SKILL_ROOTS[shown]] = {}
    tskills[skill_id] = [skill_level, 0]
    if fee > 0:
        tbase = trial.get('base')
        if type(tbase) is not dict:
            tbase = trial['base'] = {}
        tbase['gold'] = gold - fee
    _commit(state, trial)
    return OK, out


def _tool_number(tool_id):
    if type(tool_id) is int and tool_id > 0:
        return tool_id
    tool_id = _text(tool_id)
    if type(tool_id) is str and tool_id.strip().isdigit():
        return int(tool_id.strip())
    return None


def start_collect(state, tw, entity_id, tool_id):
    """rpc_interactcom_collect -> err."""
    if not _positive_int(entity_id):
        return COLLECT_DATA_INVALID
    number = _tool_number(tool_id)
    row = _table(tw, 'life_equip_data').get(number) if number is not None else None
    if not isinstance(row, Mapping) or row.get('collect_type') != 1:
        return COLLECT_TOOL_INVALID
    root = _dict(state.get(p7_life_craft.INTERACTCOM_SKILL))
    active = _dict(root.get('collect'))
    if active:
        return OK if active.get('entity_id') == entity_id else AVATAR_IN_COLLECTING
    skills = _dict(root.get('collect_skill'))
    learned = [sid for sid, entry in skills.items()
               if type(sid) is int and _normalized_skill(entry) is not None and entry[0] >= 1]
    if not learned:
        return NOT_COLLECTED_SKILL
    sid = max(learned, key=lambda item: (skills[item][0], -item))
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.INTERACTCOM_SKILL)
    troot['collect'] = {'entity_id': entity_id, 'tool_id': number, 'skill_id': sid, 'accelerate': 0}
    _commit(state, trial)
    return OK


def accelerate_collect(state, tw, collect_id, level):
    """rpc_interactcom_collect_accelerate -> (err, data)."""
    out = {'collect_id': collect_id if type(collect_id) is int else 0,
           'accelerate_level': level if type(level) is int else 0}
    root = _dict(state.get(p7_life_craft.INTERACTCOM_SKILL))
    active = _dict(root.get('collect'))
    if _int_or(active.get('entity_id')) <= 0:
        return ACCELERATE_NOT_START, out
    if type(collect_id) is not int or active.get('entity_id') != collect_id:
        return ACCELERATE_WRONG_TARGET, out
    if type(level) is not int or level not in (0, 1):
        return ACCELERATE_NOT_SUPPORT, out
    if _int_or(active.get('accelerate')) >= level + 1:
        return ACCELERATE_TOO_FAST, out
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.INTERACTCOM_SKILL)
    collect = troot.get('collect')
    if type(collect) is not dict:
        collect = troot['collect'] = {}
    collect['accelerate'] = level + 1
    _commit(state, trial)
    return OK, out


def finish_collect(state, tw, collect_id):
    """rpc_ahead_finish_collect -> (err, data). Clears the active collect on success."""
    root = _dict(state.get(p7_life_craft.INTERACTCOM_SKILL))
    active = _dict(root.get('collect'))
    if _int_or(active.get('entity_id')) <= 0 or type(collect_id) is not int \
            or active.get('entity_id') != collect_id:
        return COLLECT_DATA_INVALID, {}
    sid = active.get('skill_id')
    entry = _normalized_skill(_dict(root.get('collect_skill')).get(sid)) if type(sid) is int else None
    if entry is None or entry[0] < 1:
        return NOT_COLLECTED_SKILL, {}
    level, exp = entry
    rows = _table(tw, 'com_collect_skill')
    row = rows.get(f'{sid}_{level}')
    if not isinstance(row, Mapping):
        return COLLECT_DATA_INVALID, {}
    need = row.get('exp')
    if not _positive_int(need):
        need = 1
    rate_row = _table(tw, 'collect_skill_exp_reward').get(f'{sid}_{level}')
    rate = _int_or(rate_row.get('rate')) if isinstance(rate_row, Mapping) else 0
    gain = max(1, need * (10 + rate) // 100)
    level_rows = _table(tw, 'collect_skill_level_reward')
    new_level, new_exp, player_exp = level, exp + gain, 0
    while True:
        need_lv = _int_or((rows.get(f'{sid}_{new_level}') or {}).get('exp'))
        if need_lv <= 0:
            need_lv = 1
        if new_exp < need_lv:
            break
        if not isinstance(rows.get(f'{sid}_{new_level + 1}'), Mapping):
            new_exp = need_lv  # capped at the last level
            break
        new_exp -= need_lv
        new_level += 1
        reward = level_rows.get(f'{sid}_{new_level}')
        if isinstance(reward, Mapping) and _positive_int(reward.get('add_exp')):
            player_exp += reward['add_exp']
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.INTERACTCOM_SKILL)
    skills = troot.get('collect_skill')
    if type(skills) is not dict:
        skills = troot['collect_skill'] = {}
    skills[sid] = [new_level, new_exp]
    if player_exp:
        tbase = trial.get('base')
        if type(tbase) is not dict:
            tbase = trial['base'] = {}
        tbase['exp'] = _int_or(tbase.get('exp')) + player_exp
    items = {}
    reward_id = row.get('reward')
    if _positive_int(reward_id):
        try:
            items = day_play.roll(tw, reward_id, level, day_play.RANDOM, {})
        except TableError:
            items = {}
    if items:
        if type(trial.get(NORMAL_BAG)) is not dict:
            trial[NORMAL_BAG] = {'capacity': _stuff_initial(tw, 2, 40)}
        try:
            day_play.grant(trial, tw, items, bound=True)
        except FieldError:
            return BAG_FULL, {}
    troot['collect'] = {}
    _commit(state, trial)
    return OK, {'skill_id': sid, 'skill_level': new_level, 'exp': new_exp, 'items': dict(items)}


def occupy_use(state, tw, entity_id):
    """rpc_interactcom_occupy_use -> err."""
    if not _positive_int(entity_id):
        return COLLECT_DATA_INVALID
    root = _dict(state.get(p7_life_craft.INTERACTCOM_SKILL))
    occupy = _dict(root.get('occupy'))
    if entity_id in occupy:
        return OK
    if occupy:
        return AVATAR_IN_USEING
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.INTERACTCOM_SKILL)
    if type(troot.get('occupy')) is not dict:
        troot['occupy'] = {}
    troot['occupy'][entity_id] = 1
    _commit(state, trial)
    return OK


def release_use(state, tw, entity_id):
    """rpc_interactcom_release_use -> err (no reply). Idempotent."""
    if not _positive_int(entity_id):
        return COLLECT_DATA_INVALID
    root = _dict(state.get(p7_life_craft.INTERACTCOM_SKILL))
    occupy = _dict(root.get('occupy'))
    if entity_id not in occupy:
        return OK
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.INTERACTCOM_SKILL)
    troot['occupy'].pop(entity_id, None)
    _commit(state, trial)
    return OK


def build_interactcom_info(state, tw, comp_list):
    """rpc_interactcom_get_build_interactcom_info -> (err, data)."""
    return OK, {'data': {}}


def fetch_life_attrs(state):
    """Client-side life_attr_fetch_attrs_back payload (life_attr.LifeAttrData)."""
    root = _dict(state.get(p7_life_craft.LIFE_ATTR))
    result = {name: _int_or(root.get(name)) for name in LIFE_ATTR_FIELDS}
    if result['hum_suffer'] == 0 and _int_or(root.get('water_level')):
        result['hum_suffer'] = root['water_level']
    return result


def modify_water_level(state, tw, lv):
    """life_attr_hum_modify_water_level -> err (no reply)."""
    if type(lv) is not int or lv not in WATER_LEVELS:
        return INTER_COM_CAN_NOT_USE
    root = _dict(state.get(p7_life_craft.LIFE_ATTR))
    if root.get('hum_suffer') == lv and root.get('water_level') == lv:
        return OK
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.LIFE_ATTR)
    troot['hum_suffer'] = lv
    troot['water_level'] = lv
    _commit(state, trial)
    return OK


def _suit_type(row):
    suit = row.get('suit')
    return (suit if type(suit) is int else 100) // 100


def _free_equip_index(bag, tw):
    used = {item['index'] for key, item in bag.items()
            if key != 'capacity' and type(item) is dict and type(item.get('index')) is int}
    capacity = bag.get('capacity')
    if not _positive_int(capacity):
        capacity = _stuff_initial(tw, 1, 30)
    for index in range(capacity):
        if index not in used:
            return index
    return None


def _free_life_index(life, tw):
    used = set()
    for key, item in life.items():
        if type(key) is str and INSTANCE_ID.fullmatch(key) and type(item) is dict:
            if type(item.get('index')) is int:
                used.add(item['index'])
    capacity = life.get('capacity')
    if not _positive_int(capacity):
        capacity = _stuff_initial(tw, 1, p7_life_craft.LIFE_EQUIP_CAPACITY)
    for index in range(capacity):
        if index not in used:
            return index
    return None


def equip_stuff(state, tw, equip_id, suit_no):
    """rpc_life_equips_equip_stuff -> err. Moves or reassigns a life equip suit."""
    equip_id = _text(equip_id)
    if type(equip_id) is not str or not INSTANCE_ID.fullmatch(equip_id):
        return NO_EQUIP
    if type(suit_no) is not int or not 1 <= suit_no <= FANGAN_MAX:
        return FANGAN_NO_EXISTS
    life = _dict(state.get(LIFE_EQUIPS))
    opened = _int_or(life.get('life_equip_suit_open'))
    if suit_no > opened:
        return FANGAN_NO_EXISTS
    bag = _dict(state.get(EQUIP_BAG))
    in_bag = type(bag.get(equip_id)) is dict
    in_life = type(life.get(equip_id)) is dict
    if not in_bag and not in_life:
        return NO_EQUIP
    item = bag[equip_id] if in_bag else life[equip_id]
    rows = _table(tw, 'equips')
    row = rows.get(item.get('No'))
    if not isinstance(row, Mapping) or row.get('is_life') != 1:
        return NO_EQUIP
    base = _dict(state.get('base'))
    if _int_or(row.get('level_require')) > _int_or(base.get('level')):
        return LACK_LEVEL
    trial = deepcopy(state)
    life_t = p7_life_craft.ensure(trial, p7_life_craft.LIFE_EQUIPS)
    equip_t = trial.get(EQUIP_BAG)
    if type(equip_t) is not dict:
        equip_t = trial[EQUIP_BAG] = {'capacity': _stuff_initial(tw, 1, 30)}
    part, suit_type = row.get('type'), _suit_type(row)
    moved = None
    if in_bag:
        # Leave the equip bag first so a same-suit swap reuses its freed slot.
        moved = dict(equip_t.pop(equip_id))
    displaced = []
    for key, other in life_t.items():
        if key == equip_id or type(key) is not str or not INSTANCE_ID.fullmatch(key) \
                or type(other) is not dict:
            continue
        orow = rows.get(other.get('No'))
        if isinstance(orow, Mapping) and orow.get('type') == part \
                and _suit_type(orow) == suit_type and other.get('life_equip_suit_no') == suit_no:
            displaced.append(key)
    for key in sorted(displaced):
        back = dict(life_t.pop(key))
        back.pop('life_equip_suit_no', None)
        free = _free_equip_index(equip_t, tw)
        if free is None:
            return BAG_FULL
        back['index'] = free
        equip_t[key] = back
    if in_bag:
        free = _free_life_index(life_t, tw)
        if free is None:
            return LIFE_WEAPON_BAG_FULL
        moved['index'] = free
        moved['life_equip_suit_no'] = suit_no
        life_t[equip_id] = moved
    else:
        current = dict(life_t[equip_id])
        current['life_equip_suit_no'] = suit_no
        life_t[equip_id] = current
    _commit(state, trial)
    return OK


def open_suit_fangan(state, tw):
    """rpc_life_equips_open_suit_fangan -> err."""
    life = _dict(state.get(LIFE_EQUIPS))
    opened = _int_or(life.get('life_equip_suit_open'))
    if opened < 0:
        opened = 0
    if opened >= FANGAN_MAX:
        return FANGAN_LIMIT
    cost = _table(tw, 'life_suit_unlock_cost').get(opened + 1)
    if not isinstance(cost, Mapping) or cost.get('id') != opened + 1:
        return FANGAN_NO_EXISTS
    fee = 0 if opened == 0 else cost.get('fee')
    if opened and not _positive_int(fee):
        return FANGAN_NO_EXISTS
    gold = _int_or(_dict(state.get('base')).get('gold'))
    if gold < fee:
        return FANGAN_NO_GOLD
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.LIFE_EQUIPS)
    troot['life_equip_suit_open'] = opened + 1
    if fee > 0:
        tbase = trial.get('base')
        if type(tbase) is not dict:
            tbase = trial['base'] = {}
        tbase['gold'] = gold - fee
    _commit(state, trial)
    return OK


def active_suit_fangan(state, tw, suit_no, is_no):
    """rpc_life_equip_active_suit_fangan -> err (no reply)."""
    if type(suit_no) is not int or not 1 <= suit_no <= FANGAN_MAX:
        return FANGAN_NO_EXISTS
    if type(is_no) is bool:
        flag = int(is_no)
    elif type(is_no) is int and is_no in (0, 1):
        flag = is_no
    else:
        return FANGAN_NO_EXISTS
    life = _dict(state.get(LIFE_EQUIPS))
    fangan = _dict(life.get('fangan_open_by_user'))
    if fangan.get(suit_no) == flag:
        return OK
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.LIFE_EQUIPS)
    if type(troot.get('fangan_open_by_user')) is not dict:
        troot['fangan_open_by_user'] = {}
    troot['fangan_open_by_user'][suit_no] = flag
    _commit(state, trial)
    return OK


def clear_destroy_record(state, tw):
    """rpc_life_equip_clear_destroy_record -> err (no reply)."""
    life = _dict(state.get(LIFE_EQUIPS))
    if not life.get('life_equip_destroy_record'):
        return OK
    trial = deepcopy(state)
    troot = p7_life_craft.ensure(trial, p7_life_craft.LIFE_EQUIPS)
    troot['life_equip_destroy_record'] = {}
    _commit(state, trial)
    return OK


def equip_life_weapon(state, tw, item_no):
    """rpc_life_equip_equip -> err (no reply); anqi_data.life_equip_no."""
    if type(item_no) is not int or item_no not in _table(tw, 'life_equip_data'):
        return INTER_COM_CAN_NOT_USE
    anqi = _dict(state.get('anqi_data'))
    if anqi.get('life_equip_no') == item_no:
        return OK
    trial = deepcopy(state)
    tanqi = trial.get('anqi_data')
    if type(tanqi) is not dict:
        tanqi = trial['anqi_data'] = {}
    tanqi['life_equip_no'] = item_no
    tanqi['life_equip_open_umbrella'] = 0
    _commit(state, trial)
    return OK


def open_umbrella(state, tw):
    """rpc_life_equip_open_umbrella -> err (no reply)."""
    anqi = _dict(state.get('anqi_data'))
    number = anqi.get('life_equip_no')
    row = _table(tw, 'life_equip_data').get(number) if type(number) is int else None
    func = row.get('interact_func') if isinstance(row, Mapping) else None
    if not isinstance(func, (tuple, list)) or tuple(func) != UMBRELLA_FUNC:
        return INTER_COM_CAN_NOT_USE
    if anqi.get('life_equip_open_umbrella') == 1:
        return OK
    trial = deepcopy(state)
    tanqi = trial.get('anqi_data')
    if type(tanqi) is not dict:
        tanqi = trial['anqi_data'] = {}
    tanqi['life_equip_open_umbrella'] = 1
    _commit(state, trial)
    return OK


def _normalize_materials(materials):
    """Accept {number: count}, [(number, count), ...] or [number, ...] -> {int: int} or None."""
    if isinstance(materials, Mapping):
        pairs = list(materials.items())
    elif isinstance(materials, (list, tuple)):
        pairs = []
        for entry in materials:
            if type(entry) is int:
                pairs.append((entry, 1))
            elif isinstance(entry, (list, tuple)) and len(entry) == 2:
                pairs.append((entry[0], entry[1]))
            else:
                return None
    else:
        return None
    supplied = {}
    for number, count in pairs:
        if type(number) is str and number.strip().isdigit():
            number = int(number.strip())
        if not _positive_int(number) or not _positive_int(count):
            return None
        supplied[number] = supplied.get(number, 0) + count
    return supplied


def free_compose(state, tw, formula_id, materials, *, rng=None):
    """com_free_compose_data check -> (err, {item_number: count}).

    key_stuff_min is a per-entry lower bound: repeated key_stuff entries add up
    and a zero minimum still only admits the number as an ingredient.
    all_stuff_total_min bounds the sum of supplied counts.
    """
    rows = _table(tw, 'com_free_compose_data')
    if type(formula_id) is not int or formula_id not in rows:
        return CANNOT_FIND_SYNTHETIC, {}
    row = rows[formula_id]
    if not isinstance(row, Mapping):
        return CANNOT_FIND_SYNTHETIC, {}
    supplied = _normalize_materials(materials)
    if supplied is None:
        return INTER_COM_CAN_NOT_USE, {}
    key_stuff = tuple(row.get('key_stuff') or ())
    key_min = tuple(row.get('key_stuff_min') or ())
    if len(key_stuff) != len(key_min):
        return INTER_COM_CAN_NOT_USE, {}
    allowed, required = set(), {}
    for number, minimum in zip(key_stuff, key_min):
        if type(number) is not int or type(minimum) is not int or minimum < 0:
            return INTER_COM_CAN_NOT_USE, {}
        allowed.add(number)
        if minimum > 0:
            required[number] = required.get(number, 0) + minimum
    if any(number not in allowed for number in supplied):
        return INTER_COM_CAN_NOT_USE, {}
    if any(supplied.get(number, 0) < count for number, count in required.items()):
        return LACK_STUFF, {}
    if sum(supplied.values()) < _int_or(row.get('all_stuff_total_min')):
        return LACK_STUFF, {}
    bag = _dict(state.get(NORMAL_BAG))
    held = Counter()
    for key, item in item_entries(bag):
        if type(item) is dict and type(item.get('No')) is int and type(item.get('wrap_count')) is int:
            held[item['No']] += item['wrap_count']
    if any(held.get(number, 0) < count for number, count in supplied.items()):
        return LACK_STUFF, {}
    trial = deepcopy(state)
    bag_t = trial.get(NORMAL_BAG)
    if type(bag_t) is not dict:
        bag_t = trial[NORMAL_BAG] = {'capacity': _stuff_initial(tw, 2, 40)}
    if not _consume_materials(bag_t, supplied):
        return LACK_STUFF, {}
    rng = day_play.RANDOM if rng is None else rng
    rate = row.get('rate')
    rate = rate if type(rate) in (int, float) else 0
    success = rng.random() < rate
    reward_ids = (row.get('final_suc_stuff') if success else row.get('final_fail_stuff')) or ()
    level = _int_or(_dict(state.get('base')).get('level'))
    level = level if level > 0 else 1
    items = {}
    for reward_id in reward_ids:
        day_play.roll(tw, reward_id, level, rng, items)
    if items:
        if type(trial.get(NORMAL_BAG)) is not dict:
            trial[NORMAL_BAG] = {'capacity': _stuff_initial(tw, 2, 40)}
        try:
            day_play.grant(trial, tw, items, bound=True)
        except FieldError:
            return BAG_FULL, {}
    _commit(state, trial)
    return OK, dict(items)
