"""TW 63.1.1.79 meridian (经脉) progression on detached character copies.

Entry is distinct from these progression operations. JingMaiService.check_open
(:75–80) checks check_wanfa_forbid and looks up button_id='jingmai'. The only
gameplay_opening_rule (also indexed in gameplay_opening_btn_rule) is 105,
level 160, hide 0, no task. GameplayOpeningService:80–88,117–142,154–160
requires avatar.base.level >= level. has_open only marks notices (:165–171).
UnlockService:31,185–187,268–274 uses a local override, set by GMPanel:3681
or SkipGuildMgr:38–73 debug_init_data. No ordinary Lv129 entry was found.
BagMain:423, CharacterPropertyInfo:197, CharacterPropertyPlus:217, PlanSetMain:1417,
YunJinMain:221, EquipFumo:184, MujuMain:340 and ThemeTagMain:204 all call check_open.
Direct offline service/RPC tests do not demonstrate access from a TW client.
"""
from collections.abc import Mapping

from .tables import TableError, positive
from .task_items import _Items, item_entries

DATA = 'jingmai_data'
BAG = 'jingmai_stuffs_data'
KIND = 3103
CONFIG = 31

# hexm/common/errcode.py:17386-17455 and common/errcode.py:45,476-478.
ERR_OK = 0
ERR_INVALID = 3
ERR_FORBIDDEN = 6
ERR_LACK_GOLD = 22
ERR_LACK_STUFF = 31
ERR_JM_POINT_LOCKED = 118475
ERR_JM_POINT_CANNOT_UPGRADE = 118476
ERR_JM_UNLOCK_LACK_EXP = 118477
ERR_JM_UNLOCK_LACK_COND = 118478
ERR_JM_POINT_UPGRADE_PARENT_LIMIT = 118479
ERR_JM_LINE_EXP_ALREADY_MAX = 118483
ERR_JM_BAD_CONDITION = 260378

# The exact 20 AP_* leaves in runtime/HJYY-Dev/tw-formulas.json.
AP_ATTRS = frozenset((
    'CON', 'CRI', 'CRI_RE', 'END', 'GUA', 'HIT', 'HIT_RE',
    'HP_MAX', 'MP_MAX', 'M_ATK_MAX', 'M_ATK_MIN', 'M_DEF',
    'PVP_DMG_RE', 'PVP_DMG_UP', 'P_ATK_MAX', 'P_ATK_MIN', 'P_DEF',
    'STR', 'VQI', 'XIUWEI',
))

PLANS = tuple(range(1, 11))


def is_jingmai(tw, number):
    if not positive(number):
        return False
    rows = getattr(tw, 'rows', tw)
    route = rows.get('stuff_item_no_to_type', {}).get(number)
    return bool(route and route.get('stuff_no') == number and route.get('stuff_type') == KIND)


class JingmaiBag(_Items):
    __slots__ = ()
    bag = BAG
    table = 'stuff_items'
    config = CONFIG

    def _template(self, number):
        row = super()._template(number)
        if (not is_jingmai(self.data, number)
                or row.get('type') != 3 or row.get('subtype') != 103):
            raise TableError(self.table, number, reason='not_jingmai')
        return row


JingmaiItems = JingmaiBag


def _blank_data(tw):
    rows = getattr(tw, 'rows', tw)
    plans = sorted(k for k in rows['jingmai_data'] if type(k) is int)
    return {n: dict(ID=n, No=n, points={}, lines={}) for n in plans}


def _root(state, tw):
    data = state.get(DATA)
    if data is None:
        return _blank_data(tw), True
    if type(data) is not dict:
        return None, False
    return data, False


def _plan_row(tw, plan_id):
    if type(plan_id) is not int or plan_id not in PLANS:
        return None
    rows = getattr(tw, 'rows', tw)
    row = rows.get('jingmai_data', {}).get(plan_id)
    return row if isinstance(row, Mapping) else None


def _plan(data, plan_id):
    if type(plan_id) is not int or plan_id not in PLANS:
        return None
    plan = data.get(plan_id)
    if (not isinstance(plan, dict) or not isinstance(plan.get('points'), dict)
            or not isinstance(plan.get('lines'), dict)):
        return None
    return plan


def _graph_row(tw, xuewei_id):
    if type(xuewei_id) is not int:
        return None
    rows = getattr(tw, 'rows', tw)
    return rows.get('jingmai_graph', {}).get(xuewei_id)


def _point_row(tw, xuewei_id):
    if type(xuewei_id) is not int:
        return None
    rows = getattr(tw, 'rows', tw)
    return rows.get('jingmai_point', {}).get(xuewei_id)


def _owns_point(tw, plan_id, xuewei_id):
    graph = _graph_row(tw, xuewei_id)
    return bool(graph is not None and _point_row(tw, xuewei_id) is not None
                and graph.get('jingmai_plan_id') == plan_id)


def _group_locked(data, tw, plan_id):
    row = _plan_row(tw, plan_id)
    if row is None:
        return True
    unlock_class = row.get('unlock_class', 1)
    rows = getattr(tw, 'rows', tw)
    group = rows.get('jingmai_unlock_group', {}).get(unlock_class)
    if not group or not group.get('unlock_case'):
        return False
    status = data.get('jm_group_lock_status')
    return not (isinstance(status, dict) and status.get(unlock_class))


def _active(plan, xuewei_id):
    point = plan['points'].get(xuewei_id)
    return bool(isinstance(point, dict) and point.get('is_unlocked') == 1
                and point.get('is_active') == 1)


def _condition_met(state, rows, point):
    """JingMaiService.check_active_condition:102–106 reads the decimal string key."""
    condition = point.get('xuewei_unlock_condition_id')
    if not condition:
        return True
    rule = rows.get('jingmai_upgrade_cost', {}).get(condition, {})
    aid = rule.get('require_finish_achievement')
    if not positive(aid):
        return False
    entries = (state.get('achievement') or {}).get('achievements') or {}
    return entries.get(str(aid), {}).get('finish') == 1


def sync_unlock_achievements(state, tw, now):
    """Observe the positive character thresholds required by meridian points.

    achievement[9030103] 千面玲珑 requires all five character_id values
    to reach their paired character_num. Persist completion independently
    of claiming the reward or attempting to unlock a point.
    """
    values = state.get('character', {}).get('character_values')
    if not values or 'achievement' not in state:
        return
    from .p8_achieve_book import finish_achievement
    for rule in tw.rows['jingmai_upgrade_cost'].values():
        aid = rule.get('require_finish_achievement')
        row = tw.rows['achievement'].get(aid, {})
        ids, thresholds = row.get('character_id', ()), row.get('character_num', ())
        if (row.get('type') == 9 and ids and len(ids) == len(thresholds)
                and all(positive(n) and values.get(k, 0) >= n for k, n in zip(ids, thresholds))):
            finish_achievement(state, tw, aid, now)


def _normalize_costs(costs):
    if not isinstance(costs, (tuple, list)):
        return None
    result = {}
    for pair in costs:
        if type(pair) not in (tuple, list) or len(pair) != 2:
            return None
        number, amount = pair
        if not positive(number) or not positive(amount):
            return None
        result[number] = result.get(number, 0) + amount
    return result


def _available(state, need):
    if not need:
        return True
    bag = state.get(BAG)
    if type(bag) is not dict:
        return False
    totals = {}
    for key, item in bag.items():
        if key == 'capacity' or type(item) is not dict:
            continue
        number, count = item.get('No'), item.get('wrap_count')
        if type(number) is int and type(count) is int and count > 0:
            totals[number] = totals.get(number, 0) + count
    return all(totals.get(number, 0) >= count for number, count in need.items())


def _take(state, need):
    if not need:
        return True
    if not _available(state, need):
        return False
    bag = state[BAG]
    for number, required in need.items():
        candidates = sorted(
            ((key, item) for key, item in bag.items()
             if key != 'capacity' and type(item) is dict and item.get('No') == number
             and type(item.get('wrap_count')) is int and item['wrap_count'] > 0),
            key=lambda pair: (pair[1].get('index', 0), str(pair[0])))
        remaining = required
        for key, item in candidates:
            if remaining <= 0:
                break
            amount = min(item['wrap_count'], remaining)
            item['wrap_count'] -= amount
            remaining -= amount
            if item['wrap_count'] == 0:
                del bag[key]
        if remaining:
            return False
    return True


def _recalculate(state, tw):
    base = state.get('base')
    if (not isinstance(base, dict) or not isinstance(state.get('attr'), dict)
            or not isinstance(state.get('skills'), dict)
            or not isinstance(state.get('equips_data'), dict)
            or not {'level', 'exp', 'school'} <= base.keys()
            or not hasattr(tw, 'rows')):
        return
    from . import growth
    growth.recalculate(state, tw)


def line_exp_by_stuff(state, tw, plan_id, edge_id, stuff_no, num):
    """rpc_jm_line_exp_by_stuff: pour meridian exp with jingluo_ma bottles."""
    if not positive(num):
        return ERR_INVALID
    data, fresh = _root(state, tw)
    if data is None:
        return ERR_INVALID
    plan = _plan(data, plan_id)
    if plan is None:
        return ERR_INVALID
    if _group_locked(data, tw, plan_id):
        return ERR_FORBIDDEN
    rows = getattr(tw, 'rows', tw)
    line_row = (rows.get('jingmai_line_exp', {}).get(edge_id)
                if type(edge_id) is int else None)
    if (line_row is None or not _owns_point(tw, plan_id, edge_id)):
        return ERR_INVALID
    prepoint_id = line_row.get('prepoint_id')
    if not _active(plan, prepoint_id):
        return ERR_JM_POINT_LOCKED
    setting = rows.get('jingmai_setting', {}).get(1, {})
    bottles = setting.get('jingluo_item', ())
    per_bottle = None
    if isinstance(bottles, (tuple, list)):
        for pair in bottles:
            if (type(pair) in (tuple, list) and len(pair) == 2
                    and pair[0] == stuff_no and positive(pair[1])):
                per_bottle = pair[1]
                break
    if per_bottle is None or not positive(stuff_no):
        return ERR_INVALID
    line = plan['lines'].get(edge_id)
    if line is not None and not isinstance(line, dict):
        return ERR_INVALID
    current = line.get('exp', 0) if isinstance(line, dict) else 0
    if type(current) is not int or current < 0:
        return ERR_INVALID
    exp_max = line_row.get('exp_max') or 0
    if type(exp_max) is not int or exp_max <= current:
        return ERR_JM_LINE_EXP_ALREADY_MAX
    needed = (exp_max - current + per_bottle - 1) // per_bottle
    consume = min(num, needed)
    if consume <= 0:
        return ERR_JM_LINE_EXP_ALREADY_MAX
    need = {stuff_no: consume}
    if not _available(state, need):
        return ERR_LACK_STUFF
    if not _take(state, need):
        return ERR_LACK_STUFF
    new_exp = min(exp_max, current + consume * per_bottle)
    if isinstance(line, dict):
        line['ID'] = edge_id
        line['exp'] = new_exp
    else:
        plan['lines'][edge_id] = dict(ID=edge_id, exp=new_exp)
    state[DATA] = data
    _recalculate(state, tw)
    return ERR_OK


def unlock(state, tw, plan_id, xuewei_id):
    """rpc_jm_unlock: consume all unlock materials and create an active point."""
    data, fresh = _root(state, tw)
    if data is None:
        return ERR_INVALID
    plan = _plan(data, plan_id)
    if plan is None or not _owns_point(tw, plan_id, xuewei_id):
        return ERR_INVALID
    if _group_locked(data, tw, plan_id):
        return ERR_JM_UNLOCK_LACK_COND
    point_row = _point_row(tw, xuewei_id)
    if point_row.get('xuewei_hide'):
        return ERR_JM_BAD_CONDITION
    existing = plan['points'].get(xuewei_id)
    if isinstance(existing, dict) and existing.get('is_unlocked') == 1:
        return ERR_JM_BAD_CONDITION
    rows = getattr(tw, 'rows', tw)
    plan_row = _plan_row(tw, plan_id)
    is_start = xuewei_id == plan_row.get('start_pos_id')
    if not is_start:
        line_row = rows.get('jingmai_line_exp', {}).get(xuewei_id)
        if line_row is None:
            return ERR_JM_UNLOCK_LACK_COND
        prepoint_id = line_row.get('prepoint_id')
        if not _active(plan, prepoint_id):
            return ERR_JM_UNLOCK_LACK_COND
        graph = _graph_row(tw, xuewei_id)
        if graph.get('branch_level') == 1:
            line = plan['lines'].get(xuewei_id)
            exp = line.get('exp', 0) if isinstance(line, dict) else 0
            exp_max = line_row.get('exp_max') or 0
            if type(exp) is not int or exp < exp_max:
                return ERR_JM_UNLOCK_LACK_EXP
    if not _condition_met(state, rows, point_row):
        return ERR_JM_UNLOCK_LACK_COND
    need = _normalize_costs(point_row.get('xuewei_unlock_cost_item', ()))
    if need is None:
        return ERR_JM_BAD_CONDITION
    if not _available(state, need):
        return ERR_LACK_STUFF
    # Same switch group keeps at most one active point.
    group = point_row.get('switch_valid_group')
    active = 1
    if group:
        for other_id, other in plan['points'].items():
            other_row = _point_row(tw, other_id)
            if (isinstance(other, dict) and other.get('is_unlocked') == 1
                    and other.get('is_active') == 1 and other_row is not None
                    and other_row.get('switch_valid_group') == group):
                active = 0
                break
    if not _take(state, need):
        return ERR_LACK_STUFF
    plan['points'][xuewei_id] = dict(
        ID=xuewei_id, is_unlocked=1, stage=1, is_active=active)
    state[DATA] = data
    _recalculate(state, tw)
    return ERR_OK


def _upgrade_costs(tw, xuewei_id, stage):
    """jm_misc.get_point_upgrade_costs(point_id, v)."""
    if stage <= 1:
        return {}
    point_row = _point_row(tw, xuewei_id)
    if point_row is None:
        return None
    mode = point_row.get('xuewei_shengchong_cost_mode_id')
    rows = getattr(tw, 'rows', tw)
    conf = rows.get('jingmai_lvup_cost', {}).get(mode, {})
    if not isinstance(conf, Mapping):
        return None
    stuff_conf = conf.get('xuewei_shengchong_cost_item', ())
    index = stage - 2
    if not isinstance(stuff_conf, (tuple, list)) or index < 0 or index >= len(stuff_conf):
        return None
    result = {'stuffs': stuff_conf[index]}
    gold_conf = conf.get('xuewei_shengchong_cost_coin', ())
    if isinstance(gold_conf, (tuple, list)) and index < len(gold_conf):
        result['gold'] = gold_conf[index]
    return result


def _has_effect(tw, xuewei_id, stage, school):
    rows = getattr(tw, 'rows', tw)
    table = rows.get('jingmai_lvup_effect', {})
    return bool(table.get(f'{xuewei_id}_{stage}_{school}')
                or table.get(f'{xuewei_id}_{stage}_0'))


def upgrade(state, tw, plan_id, xuewei_id):
    """rpc_jm_upgrade: raise an unlocked point by one stage."""
    data, fresh = _root(state, tw)
    if data is None:
        return ERR_INVALID
    plan = _plan(data, plan_id)
    if plan is None or not _owns_point(tw, plan_id, xuewei_id):
        return ERR_INVALID
    point = plan['points'].get(xuewei_id)
    if (not isinstance(point, dict) or point.get('is_unlocked') != 1):
        return ERR_JM_POINT_LOCKED
    stage = point.get('stage', 0)
    if type(stage) is not int or stage < 1:
        return ERR_JM_POINT_CANNOT_UPGRADE
    next_stage = stage + 1
    costs = _upgrade_costs(tw, xuewei_id, next_stage)
    if costs is None:
        return ERR_JM_POINT_CANNOT_UPGRADE
    base = state.get('base')
    school = base.get('school', 0) if isinstance(base, dict) else 0
    if not _has_effect(tw, xuewei_id, next_stage, school):
        return ERR_JM_POINT_CANNOT_UPGRADE
    stuffs = costs.get('stuffs', ())
    need = _normalize_costs(stuffs)
    if need is None:
        return ERR_JM_POINT_CANNOT_UPGRADE
    gold = costs.get('gold', 0)
    if type(gold) is not int or gold < 0:
        return ERR_JM_POINT_CANNOT_UPGRADE
    if not _available(state, need):
        return ERR_LACK_STUFF
    if gold and (not isinstance(base, dict) or base.get('gold', 0) < gold):
        return ERR_LACK_GOLD
    if not _take(state, need):
        return ERR_LACK_STUFF
    if gold:
        base['gold'] = base.get('gold', 0) - gold
    point['stage'] = next_stage
    state[DATA] = data
    _recalculate(state, tw)
    return ERR_OK


def switch(state, tw, plan_id, xuewei_t, xuewei_f):
    """rpc_jm_switch: target xuewei_t is activated and from xuewei_f deactivated."""
    data, fresh = _root(state, tw)
    if data is None:
        return ERR_INVALID
    plan = _plan(data, plan_id)
    if (plan is None or type(xuewei_t) is not int or type(xuewei_f) is not int
            or xuewei_t == xuewei_f or not _owns_point(tw, plan_id, xuewei_t)
            or not _owns_point(tw, plan_id, xuewei_f)):
        return ERR_INVALID
    if _group_locked(data, tw, plan_id):
        return ERR_FORBIDDEN
    target = plan['points'].get(xuewei_t)
    source = plan['points'].get(xuewei_f)
    if (not isinstance(target, dict) or target.get('is_unlocked') != 1
            or not isinstance(source, dict) or source.get('is_unlocked') != 1):
        return ERR_JM_POINT_LOCKED
    target_row = _point_row(tw, xuewei_t)
    source_row = _point_row(tw, xuewei_f)
    group_t = target_row.get('switch_valid_group')
    group_f = source_row.get('switch_valid_group')
    if (not group_t or group_t != group_f or target.get('is_active') != 0
            or source.get('is_active') != 1):
        return ERR_JM_BAD_CONDITION
    cost = target_row.get('switch_valid_xuewei_cost_item')
    if cost is None:
        return ERR_JM_BAD_CONDITION
    if type(cost) not in (tuple, list) or len(cost) != 2:
        return ERR_JM_BAD_CONDITION
    need = _normalize_costs((cost,))
    if need is None:
        return ERR_JM_BAD_CONDITION
    if not _available(state, need):
        return ERR_LACK_STUFF
    if not _take(state, need):
        return ERR_LACK_STUFF
    source['is_active'] = 0
    target['is_active'] = 1
    state[DATA] = data
    _recalculate(state, tw)
    return ERR_OK


def check_group_lock_status(state, tw, group_id):
    """rpc_jm_check_group_lock_status: verify unlock_case and persist success."""
    if type(group_id) is not int:
        return ERR_INVALID
    rows = getattr(tw, 'rows', tw)
    group = rows.get('jingmai_unlock_group', {}).get(group_id)
    if not isinstance(group, Mapping):
        return ERR_INVALID
    data, fresh = _root(state, tw)
    if data is None:
        return ERR_INVALID
    case = group.get('unlock_case')
    if case:
        for pair in case:
            if type(pair) not in (tuple, list) or len(pair) != 2:
                return ERR_JM_UNLOCK_LACK_COND
            plan_id, xuewei_id = pair
            plan = _plan(data, plan_id)
            if plan is None or not _active(plan, xuewei_id):
                return ERR_JM_UNLOCK_LACK_COND
    status = data.get('jm_group_lock_status')
    if status is None:
        status = {}
    elif not isinstance(status, dict):
        return ERR_INVALID
    status[group_id] = 1
    data['jm_group_lock_status'] = status
    state[DATA] = data
    return ERR_OK


def bonuses(state, tw):
    """Additive AP_* contributions from unlocked, active meridian points."""
    base = state.get('base')
    base = base if isinstance(base, dict) else {}
    school = base.get('school', 0)
    old_school = base.get('old_school', 0)
    rows = getattr(tw, 'rows', tw)
    summary = rows.get('school_attrs_summary', {})
    source = old_school if school in rows.get('second_school_base_config', {}) else school
    atk_type = summary.get(source, {}).get('atk_type', 1)
    is_magic = atk_type == 2
    totals = {}
    table = rows.get('jingmai_lvup_effect', {})
    data = state.get(DATA)
    if not isinstance(data, dict):
        return totals
    for plan_id in PLANS:
        plan = data.get(plan_id)
        if not isinstance(plan, dict) or not isinstance(plan.get('points'), dict):
            continue
        for key, point in plan['points'].items():
            if not isinstance(point, dict):
                continue
            if (point.get('is_unlocked') != 1 or point.get('is_active') != 1):
                continue
            stage = point.get('stage', 0)
            if type(stage) is not int or stage < 1:
                continue
            xuewei_id = point.get('ID', key)
            if type(xuewei_id) is not int:
                continue
            effect = (table.get(f'{xuewei_id}_{stage}_{school}')
                      or table.get(f'{xuewei_id}_{stage}_0'))
            if not effect or not isinstance(effect, Mapping):
                continue
            for attr, value in effect.items():
                if type(value) not in (int, float):
                    continue
                if attr == 'xiuwei':
                    totals['XIUWEI'] = totals.get('XIUWEI', 0) + value
                elif attr == 'MAIN_ATK_MIN':
                    key = 'M_ATK_MIN' if is_magic else 'P_ATK_MIN'
                    totals[key] = totals.get(key, 0) + value
                elif attr == 'MAIN_ATK_MAX':
                    key = 'M_ATK_MAX' if is_magic else 'P_ATK_MAX'
                    totals[key] = totals.get(key, 0) + value
                elif attr in AP_ATTRS:
                    totals[attr] = totals.get(attr, 0) + value
    return totals
