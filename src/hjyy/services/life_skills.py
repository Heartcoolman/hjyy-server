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
- mining.py:246–252 sends entity_server.id and str(tool_id). The interaction
  panel (interact_com.py:4610,4763) checks vitality, life_skill_type/level.
  interact_com_service.py:334 reads add_exp, power_consume and stuff_type.
  components[No_state] provides stuff_no=(template, quantity), tool wear and
  collect_stuff_no -> collection_stuffs.duration. Point IDs use scene serials
  internally, negative for interactSpStuffDetail.type_id -> interactSpStuff.
  Use the actor's wire ID on the network. Resource cooldowns are per character.
- life_skills_util:220 reads base.vitality and avatar_attrs.tili_max. Missing
  legacy vitality starts at that maximum once. No unverified regeneration.
- interact_compose_for_formula:686,773 and life_skills_create_to_use link
  com_formula to the station component and its durability. For an owned
  portable station charge wear instead of a rental fee. No weather/gear bonus.
  com_formula[3011,3021,3031] needs an owned 匠作炉 but has zero wear.
  [3071,4021] consume two points on 匠作炉/百炼炉. The output must match
  collection_tools or an authored life_skills_create_to_use station.
- Life bag capacity defaults to 30 (stuff_config[1].initial_num); bag indexes
  start at 0 like services/equipment._free.
- Water level is mirrored into life_attr_data.hum_suffer and persisted in
  life_attr_data.water_level; fetch_life_attrs refills hum_suffer from it.
- free_compose succeeds when rng.random() < rate; the level passed to
  day_play.roll is base.level (min 1).
- Every failure returns its error code without touching state.
"""
import math
import time
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass

from hjyy.protocol.prop_codec import decimal_int
from hjyy.services import day_play
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.item_routing import consume_material, grant_stacks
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
FISH_TIMEOUT = 103030  # errcode.ERR_INTERACT_COLLECT_FISH_TIMEOUT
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
    if current and current[1] < _table(tw, SKILL_TABLES[shown])[f'{skill_id}_{level}']['exp']:
        return LEARN_SKILL_FAIL, out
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


def _point(tw, scene, serial):
    """Resolve an authored placement, never a client-supplied template."""
    prefix = f'spaces.s{scene}.'
    if serial < 0:
        row = _table(tw, prefix + 'interactSpStuffDetail').get(-serial, {})
        group = _table(tw, prefix + 'interactSpStuff').get(row.get('type_id'), {})
        no, state = group.get('interact_id'), group.get('interact_state')
        cooldown = group.get('cd_timer')
    else:
        row = _table(tw, prefix + 'interactPointStuff').get(serial, {})
        if not row.get('is_loaded') or row.get('no_need_create') or row.get('weather_id'):
            return None
        no, state = row.get('No'), row.get('state')
        cooldown = row.get('re_show') or row.get('reborn') or row.get('create_cd')
    key = f'{no}_{state}'
    comp = _table(tw, 'components').get(key, {})
    kind = comp.get('stuff_type')
    mapping = _table(tw, 'life_skills_mapping_of_collect').get(kind, {})
    listed = mapping.get('id_list', {}).get(comp.get('stuff_level'), ())
    if (kind not in (1, 2, 3, 4) or key not in listed or not comp.get('collect')
            or not row.get('position') or not _positive_int(cooldown)):
        return None
    action = _table(tw, 'collection_stuffs').get(comp.get('collect_stuff_no'), {})
    if not action.get('duration') or not (comp.get('stuff_no') or
            kind == 4 and len(comp.get('pool_time_fish_group', ())) == 1):
        return None
    return row, comp, action, cooldown


def candidates(world, viewer, scene):
    """World.candidates ordinary-map branch, beside p10_scene.candidates."""
    from hjyy.services.p10_scene_seats import _spawn
    from hjyy.sync.p10_scene import INTERACT_ENTITY
    tw = world.tw
    if (viewer.actor.body.spaceno != scene
            or _table(tw, 'scene_info').get(scene, {}).get('space_type') != 0):
        return {}
    if getattr(world, '_life_generation', None) is not tw:
        world._life_generation, world._life_nodes = tw, {}
    if scene not in world._life_nodes:
        nodes = {}
        serials = list(_table(tw, f'spaces.s{scene}.interactPointStuff'))
        serials.extend(-k for k in _table(tw, f'spaces.s{scene}.interactSpStuffDetail'))
        for serial in serials:
            spec = _point(tw, scene, serial)
            if spec:
                row, comp, _, _ = spec
                actor = _spawn(world, 'InteractComEntity', comp['stuff_id'], serial,
                               row['position'], row.get('orientation', 0), INTERACT_ENTITY,
                               dict(No=comp['id'], com_serial_id=abs(serial)))
                nodes[actor.guid] = actor
        world._life_nodes[scene] = nodes
    return world._life_nodes[scene].copy()


@dataclass(frozen=True, slots=True)
class HarvestView:
    scene: int
    epoch: int
    nodes: dict
    position: tuple = ()


def harvest_view(player, tw):
    """Only authoritative, visible, in-range placements enter the SQLite operation."""
    if not getattr(player, 'view', None):
        return None
    body = player.actor.body
    nodes = {}
    for member in player.view.members.values():
        actor = member.actor
        if actor.entity.kind != 'InteractComEntity' or type(actor.placement) is not int:
            continue
        point = _point(tw, body.spaceno, actor.placement)
        if not point:
            continue
        row, comp, action, cooldown = point
        # collection_detection_manager:80, gui/consts/const.DEFAULT_COLLECTION_DETECTING_DISTANCE.
        radius = comp.get('interact_real_distance') or action.get('mining_distance') or 2.0
        if (actor.template == comp['stuff_id'] and tuple(actor.body.position) == tuple(row['position'])
                and math.dist(row['position'], body.position) <= radius):
            nodes[actor.entity.wire_id] = actor.placement, comp, action, cooldown
    return HarvestView(body.spaceno, player.view.epoch, nodes, tuple(body.position))


def _owned(state, iid):
    # stuff_item_no_to_type routes 348xxx, raw materials and stations to 341.
    for name in ('identity_stuffs_data', NORMAL_BAG):
        bag = state.get(name, {})
        if iid in bag:
            return bag[iid]
    return {}


def can_equip_tool(state, tw, no, iid):
    """CollectSkillManager:14 checks the tool's required gathering tier."""
    item = _owned(state, iid)
    stuff = _table(tw, 'stuff_items').get(no, {})
    kind = stuff.get('life_skill_type')
    skills = state.get('interactcom_skill', {}).get('collect_skill', {})
    entry = _normalized_skill(skills.get(kind))
    skill = _table(tw, 'com_collect_skill').get(f'{kind}_{entry[0]}') if entry else None
    maximum = stuff.get('tools_durability', 0)
    return (item.get('No') == no and _positive_int(item.get('wrap_count'))
            and not item.get('locked') and not item.get('is_lock')
            and _table(tw, 'life_equip_data').get(no, {}).get('collect_type') == 1
            and 0 < item.get('tools_durability', maximum) <= maximum
            and skill is not None and _positive_int(stuff.get('life_skill_level'))
            and skill['stuff_level'] >= stuff['life_skill_level'])


def _tool(state, tw, tool, comp):
    if tool in (b'-1', '-1', -1) and not comp.get('lect_tools_need'):
        return OK, '', -1
    iid = _text(tool)
    if not isinstance(iid, str) or not INSTANCE_ID.fullmatch(iid):
        return COLLECT_TOOL_INVALID, '', 0
    item = _owned(state, iid)
    no = item.get('No')
    row = _table(tw, 'stuff_items').get(no, {})
    if (not item.get('wrap_count') or item.get('locked') or item.get('is_lock')
            or row.get('life_skill_type') != comp['stuff_type']
            or row.get('life_skill_level', 0) < comp['stuff_level']
            or _table(tw, 'life_equip_data').get(no, {}).get('collect_type') != 1):
        return COLLECT_TOOL_INVALID, '', 0
    if item.get('tools_durability', row['tools_durability']) < comp.get('tools_durability_consume', 0):
        return COLLECT_TOOL_DUR, '', 0
    return OK, iid, no


def _wear(state, iid, maximum, cost):
    bag = state.get('identity_stuffs_data', {})
    if iid not in bag:
        bag = state[NORMAL_BAG]
    stack = bag[iid]
    left = stack.get('tools_durability', maximum)
    if not 0 < cost <= left <= maximum:
        return False
    if left > cost:
        stack['tools_durability'] = left - cost
    elif stack['wrap_count'] > 1:
        stack['wrap_count'] -= 1
        stack.pop('tools_durability', None)
    else:
        del bag[iid]
    return True


def _fish_point(tw, view, water_id):
    """InteractComUI:2681 indexes fishPoint by water_id, not by NPC serial.

    Water polygons stay on the client. Enforce the authored mining_distance
    from the pool reference position on both cast and reel. This is a coarse
    bound, not proof of being at the water's edge (server-only draft).
    """
    if not view or view.scene != 5 or not _positive_int(water_id) or len(view.position) != 3:
        return None
    row = _table(tw, 'spaces.s5.fishPoint').get(water_id)
    if not row or row.get('fish_space_signal') != water_id:
        return None
    key = f"{row['fish_interact_no']}_{row['fish_interact_state']}"
    comp = _table(tw, 'components').get(key, {})
    action = _table(tw, 'collection_stuffs').get(comp.get('collect_stuff_no'), {})
    windows = comp.get('pool_time_count', ())
    distance = math.dist(view.position, row['fish_interact_position'])
    if (not comp.get('collect') or comp.get('stuff_type') != 4 or not windows
            or len(windows) != len(comp.get('pool_time_fish_group', ()))
            or not 0 < sum(windows) == comp.get('pool_time') <= action.get('duration', 0)
            or not 0 <= distance <= action.get('mining_distance', 0)):
        return None
    return water_id, comp, action, 0


def _check(state, tw, view, wire, tool, now, *, water_id=None):
    if water_id is not None:
        point = _fish_point(tw, view, water_id)
    else:
        point = view.nodes.get(wire) if view and type(wire) is bytes else None
    if not point:
        return COLLECT_DATA_INVALID, None
    serial, comp, action, cooldown = point
    root = state['interactcom_skill']
    sid = comp['stuff_type']
    key = f'{view.scene}:{serial}'
    if water_id is None and root.get('harvest_until', {}).get(key, 0) > now:
        return INTER_COM_CAN_NOT_USE, None
    entry = _normalized_skill(root['collect_skill'].get(sid))
    skill = _table(tw, 'com_collect_skill').get(f'{sid}_{entry[0]}') if entry else None
    if not skill or skill.get('stuff_level', 0) < comp['stuff_level']:
        return NOT_COLLECTED_SKILL, None
    if state['base'].get('vitality', 0) < comp['power_consume']:
        return 109200, None
    code, iid, number = _tool(state, tw, tool, comp)
    if water_id is not None and code == OK:
        anqi = state.get('anqi_data', {})
        slot = anqi.get('slot_1', {})
        if (slot.get('ID') != iid or slot.get('No') != number or anqi.get('life_equip_no') != number
                or not can_equip_tool(state, tw, number, iid)):
            return COLLECT_TOOL_INVALID, None
    return code, (point, key, iid, number)


def start_collect(state, tw, entity_id, tool_id, *, view=None, now=None, water_id=None):
    now = time.time() if now is None else now
    code, details = _check(state, tw, view, entity_id, tool_id, now, water_id=water_id)
    if code:
        return code
    (serial, comp, action, _), _, iid, number = details
    root = state['interactcom_skill']
    active = root.get('collect', {})
    old = root.get('collect_wire')
    if (active.get('end_ms', 0) > now * 1000 and active.get('epoch') == view.epoch
            and active.get('scene') == view.scene and (old in view.nodes or active.get('water_id'))):
        return OK if (old == entity_id and root.get('collect_tool') == iid) else AVATAR_IN_COLLECTING
    root['collect'] = dict(entity_id=serial, skill_id=comp['stuff_type'], tool_id=number,
                           scene=view.scene, epoch=view.epoch, accelerate=0,
                           end_ms=math.ceil((now + action['duration']) * 1000))
    root.update(collect_wire=entity_id, collect_tool=iid)
    if water_id is not None:
        root['collect']['water_id'] = water_id
    return OK


def accelerate_collect(state, tw, collect_id, level):
    """Do not allow an unverified timing minigame result to skip the server timer."""
    root = state.get('interactcom_skill', {})
    valid = type(collect_id) is int or (type(collect_id) is bytes and len(collect_id) in (12, 16))
    out = {'collect_id': collect_id if valid else 0,
           'accelerate_level': _int_or(level)}
    active = root.get('collect', {})
    if not active.get('end_ms'):
        return ACCELERATE_NOT_START, out
    if root.get('collect_wire') != collect_id:
        return ACCELERATE_WRONG_TARGET, out
    if active.get('water_id'):
        return ACCELERATE_NOT_SUPPORT, out  # Water IDs are not interactPointStuff serials.
    comp = _point(tw, active['scene'], active['entity_id'])
    if type(level) is not int or level not in (0, 1) or not comp or not comp[1].get('support_speedup'):
        return ACCELERATE_NOT_SUPPORT, out
    if active.get('accelerate', 0) >= level + 1:
        return ACCELERATE_TOO_FAST, out
    active['accelerate'] = level + 1
    return OK, out


def _advance(state, tw, kind, sid, gain):
    skills = state['interactcom_skill'][SKILL_ROOTS[kind]]
    level, exp = skills[sid]
    exp += gain
    rows = tw.rows[SKILL_TABLES[kind]]
    while True:
        need = rows[f'{sid}_{level}'].get('exp')
        if not need or exp < need:
            break
        nxt = rows.get(f'{sid}_{level+1}')
        if not nxt or state['base']['level'] < nxt.get('player_level', 0):
            exp = need
            break
        exp -= need
        level += 1
        if kind == COLLECT:
            bonus = _table(tw, 'collect_skill_level_reward').get(f'{sid}_{level}', {})
            if bonus.get('add_exp'):
                state['base']['exp'] = state['base'].get('exp', 0) + bonus['add_exp']
    skills[sid] = [level, exp]
    return level, exp


def clear_collect(root):
    root['collect'] = {}
    root.pop('collect_tool', None)
    root.pop('collect_wire', None)


def finish_collect(state, tw, collect_id, *, view=None, now=None, rng=day_play.RANDOM):
    now = time.time() if now is None else now
    root = state.get('interactcom_skill', {})
    active = root.get('collect', {})
    water_id = active.get('water_id')
    if (not active.get('end_ms') or not view or root.get('collect_wire') != collect_id
            or active.get('epoch') != view.epoch or active.get('scene') != view.scene
            or water_id is None and now * 1000 < active['end_ms']):
        return COLLECT_DATA_INVALID, {}
    code, details = _check(state, tw, view, collect_id, root.get('collect_tool') or '-1', now,
                           water_id=water_id)
    if code:
        return code, {}
    (serial, comp, _, cooldown), key, iid, number = details
    sid = comp['stuff_type']
    if (serial, number, sid) != (active['entity_id'], active['tool_id'], active['skill_id']):
        return COLLECT_DATA_INVALID, {}
    if sid == 4:
        if water_id is None:
            pool, = comp['pool_time_fish_group']
        else:
            # interact_com:999,1087,4882 enables 起竿 after duration - pool_time.
            # Draft: match successive pool_time_count windows to the parallel
            # weighted groups. No bait bonus or secondary reward inferred.
            elapsed = now * 1000 - active['end_ms'] + comp['pool_time'] * 1000
            if elapsed < 0:
                return COLLECT_DATA_INVALID, {}
            for length, pool in zip(comp['pool_time_count'], comp['pool_time_fish_group'], strict=True):
                elapsed -= length * 1000
                if elapsed < 0:
                    break
            else:
                return FISH_TIMEOUT, {}
        no, qty, _ = rng.choices(pool, weights=[r[2] for r in pool])[0]
    else:
        no, qty = comp['stuff_no']
    if not _positive_int(no) or not _positive_int(qty):
        return COLLECT_DATA_INVALID, {}
    trial = deepcopy(state)
    wear = comp.get('tools_durability_consume')
    if wear and not _wear(trial, iid, tw.get('stuff_items', number)['tools_durability'], wear):
        return COLLECT_TOOL_DUR, {}
    trial['base']['vitality'] -= comp['power_consume']
    try:
        grant_stacks(trial, tw, [(no, qty)], bind=0)
    except FieldError:
        return BAG_FULL, {}
    level, exp = _advance(trial, tw, COLLECT, sid, comp['add_exp'])
    root = trial['interactcom_skill']
    if water_id is None:
        counts = root.setdefault('harvest_count', {})
        counts[key] = counts.get(key, 0) + 1
        if counts[key] >= comp.get('collect_max_times', 1):
            del counts[key]
            root['harvest_until'] = {k: t for k, t in root.get('harvest_until', {}).items() if t > now}
            root['harvest_until'][key] = math.ceil(now + cooldown)
    elif not _owned(trial, iid):
        trial['anqi_data'].update(slot_1={}, life_equip_no=0)
    clear_collect(root)
    _commit(state, trial)
    return OK, dict(skill_id=sid, skill_level=level, exp=exp, items={no: qty})


def learn_formula(state, tw, item_id):
    """stuff_items.recipe_id and both recipe reverse maps must agree."""
    iid = _text(item_id)
    if type(iid) is not str or not INSTANCE_ID.fullmatch(iid):
        return LACK_STUFF
    stack = state.get(NORMAL_BAG, {}).get(iid, {})
    no = stack.get('No')
    recipe = _table(tw, 'stuff_items').get(no, {}).get('recipe_id')
    if (not recipe or not stack.get('wrap_count') or stack.get('locked') or stack.get('is_lock')
            or _table(tw, 'recipe_to_stuff_no').get(recipe, {}).get('stuff_no') != no
            or _table(tw, 'formula_id_vs_item_mapping').get(recipe, {}).get('item_no') != no
            or recipe not in _table(tw, 'com_formula')):
        return CANNOT_FIND_SYNTHETIC
    root = state['interactcom_skill']
    if recipe in root.get('compose_formula_id_lst', ()) or recipe in tw.get(
            'com_formula_auto_learn', 1)['formula_id_lst']:
        return HAS_GET_FORMULA
    stack['wrap_count'] -= 1
    if not stack['wrap_count']:
        del state[NORMAL_BAG][iid]
    root.setdefault('compose_formula_id_lst', []).append(recipe)
    return OK


def craft_formula(state, tw, platform, number, entity, now, *, rng=None):
    """Owned workshop recipes. Same shape and refusal as b1_bag_daily.formula."""
    from . import shop, trade
    from .p10_inventory import require

    require(type(platform) is int and type(number) is int and entity in ('-1', b'-1'), shop.INVALID)
    row = tw.get('com_formula', number)
    station = tw.get('com_composing_table', platform)
    kind = row['type']
    root = state['interactcom_skill']
    if kind == 3:
        require(any(tool['stuff_no'] == row.get('stuff_no')
                    for tool in tw.rows['collection_tools'].values()), shop.FORBIDDEN)
    elif kind == 4:
        require(any(tw.rows['life_skills_use_to_stuff'].get(link['use_no'], {}).get('stuff_no')
                    == row.get('stuff_no') for link in tw.rows['life_skills_create_to_use'].values()),
                shop.FORBIDDEN)
    require(kind in (2, 3, 4) and station.get('plat_type') == kind and not station.get('borrow_fee')
            and any(k == kind and grade >= row['level'] for k, grade in zip(
                station['sample_type'], station['sample_level'], strict=True))
            and state['base']['school'] not in row.get('forbidden_school', ())
            and not (row.get('final_with') or row.get('time_all') or row.get('final_fail_stuff'))
            and not any(item.get('life_equip_suit_no') for _, item in
                        item_entries(state.get(LIFE_EQUIPS, {})) if isinstance(item, dict)),
            shop.FORBIDDEN)
    require(number in root.get('compose_formula_id_lst', ()) or
            number in tw.get('com_formula_auto_learn', 1)['formula_id_lst'], shop.FORBIDDEN)
    entry = _normalized_skill(root.get('compose_skill', {}).get(kind))
    skill = _table(tw, 'com_compose_skill').get(f'{kind}_{entry[0]}') if entry else None
    require(skill and skill['recipe_level'] >= row['level'], NOT_COLLECTED_SKILL)
    key = tw.get('life_skills_create_to_use', platform)['use_no']
    component = tw.get('components', key)
    tool = tw.get('life_skills_use_to_stuff', key)['stuff_no']
    require(component.get('use_para') == platform and
            tw.get('composing_item_vs_component_mapping', key)['item_no'] == tool, shop.FORBIDDEN)
    cost = row.get('description_power_consume')
    wear = row.get('description_durability_consume')
    require(_positive_int(cost) and type(wear) is int and wear >= 0
            and _positive_int(component.get('durability')) and _positive_int(row.get('stuff_count'))
            and _positive_int(row.get('stuff_no')) and row.get('stuff_id_list')
            and len(row['stuff_id_list']) == len(row.get('stuff_num_list', ()))
            and row.get('continue_time', 0) > 0 and row.get('add_exp') is not None
            and 0 <= row.get('rate', -1) <= 1, shop.FORBIDDEN)
    require(root.get('craft_until', 0) <= now, INTER_COM_CAN_NOT_USE)
    require(state['base'].get('vitality', 0) >= cost, 109200)
    trial = deepcopy(state)
    chosen = next((iid for bag in ('identity_stuffs_data', NORMAL_BAG)
                   for iid, obj in item_entries(trial.get(bag, {}))
                   if obj['No'] == tool and obj.get('wrap_count') and not obj.get('locked')
                   and not obj.get('is_lock') and obj.get('tools_durability', component['durability']) >= wear), None)
    require(chosen and (not wear or _wear(trial, chosen, component['durability'], wear)),
            COLLECT_TOOL_DUR)
    for no, amount in zip(row['stuff_id_list'], row['stuff_num_list'], strict=True):
        require(_positive_int(amount) and consume_material(trial, tw, no, amount), LACK_STUFF)
    trial['base']['vitality'] -= cost
    root = trial['interactcom_skill']
    root['craft_until'] = math.ceil(now + row['continue_time'])
    success = (rng or day_play.RANDOM).random() < row['rate']
    output = row['stuff_no'] if success else row.get('fail_stuff_no')
    if output:
        try:
            grant_stacks(trial, tw, [(output, row['stuff_count'] if success else 1)], bind=1)
        except FieldError:
            raise trade.Refused(BAG_FULL) from None
    _advance(trial, tw, COMPOSE, kind, row['add_exp'])
    _commit(state, trial)
    return dict(No=output or 0, formula_id=number)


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
    """Internal environment state. The GUI projection is attribute_panel.life_values."""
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
        if type(number) is str:
            number = decimal_int(number.strip())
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
    trial = deepcopy(state)
    for number, amount in supplied.items():
        if not consume_material(trial, tw, number, amount):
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
