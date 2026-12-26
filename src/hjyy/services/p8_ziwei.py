"""紫微斗数 (ziwei doushu) core rules at TW 63.1.1.79. server-only draft.

Client evidence (hexm/client/gui/controller/zwds/):
- zwds_util.get_lvup_cost / get_lvup_material: one upgrade costs
  ziwei_upgrade_cost[1].spend_dis[daily] of level_up_item_num[0]=3 x 3118022
  and level_up_bronze=10000 for the first spend_times=2 upgrades of the day;
  afterwards full price. ``int(dis * n)`` floors both values and the item
  count has a floor of 1.
- zwds_util.insert_exp: exp is consumed step by step from
  ziwei_upgrade_exp_cost[level_up_exp]['level_<lv+1>'] until the node reaches
  min(ziwei_upgrade_base[key].level, level_all=60); the remainder stays on the
  final level, excess at the cap is dropped.
- zwds_util.check_can_break: outer break (破招) requires every active node at
  its base level and base.level >= ziwei_break_limit[stage+1].start_level,
  and is blocked once all nodes reach level_all. zwds_util.check_inner_break:
  inner break requires every node at its base level; cost is looked up from
  the current node level in ziwei_break_inner_limit.
- zwds_util.get_attr_str: each node adds ziwei_upgrade_prop_add[mode]
  ['level_<lv>'] * ziwei_level_factor[base.level].collect_factor, floored via
  int(value * factor + 0.5) with a minimum of 1 for positive values.
- net/entities/avatar_members/imp_ziwei_doushu.py reads ziwei_do_event's
  {errcode, event, data}; E_ZIWEI_UPGRADE data raises the per-node line effect
  from mingpu_dict values (mingpu_no, exp) and E_ZIWEI_BREAK reads
  data.inner_break. zwds_peiyang.on_lvup only animates when some exp > 0.

SERVER_DRAFT_POLICY:
- Daily discount counter resets at the client refresh time (05:00 local,
  ziwei_upgrade_cost[1].spend_dis/spend_times) using the hidden
  ``daily_reset_day`` day index ``(now - 5*3600)//86400``; the client property
  itself has no timestamp.
- Upgrade applies item_exp * times to every node that is below its base level
  cap. Nodes already at cap receive exp 0 in mingpu_dict. If all four nodes are
  capped the request is rejected with ERR_NO_MINGPU_CAN_UPGRADE (143151) before
  any cost is taken. The reported exp is the amount fed into the node, matching
  the client's line animation and multi-upgrade tip.
- Outer break keeps level/exp and moves every ``d_3_s`` node to ``d_1_<s+1>``
  (stage+1, order reset to 1), which lands on the next stage's unlock_level
  exactly as ziwei_upgrade_base's unlock ladder (0/5/11/20/25/31/40/45/51)
  implies. Inner break moves ``d_o_s`` to ``d_{o+1}_s``. A break whose target
  node does not exist (e.g. inner break at order 3 / max level 60) is rejected
  with ERR_CURRENT_LEVEL_CANNOT_BREAK (143156).
- Costs are checked in order: upgrade stuff (143152), upgrade gold (143153);
  outer break stuff (143154), outer break gold (143155); inner break uses the
  same 143154/143155 codes. Failed checks leave state untouched.
- ziwei_attr_bonus only returns non-zero attributes; the Merger may add them to
  the avatar's collect attributes later.
"""
import copy

from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.sync.p8_xingzhen import ZIWEI_DIRECTIONS, ZIWEI_ORDER, ZIWEI_ROOT

ROOT = ZIWEI_ROOT
DIRECTIONS = ZIWEI_DIRECTIONS
ORDER = ZIWEI_ORDER
LEVEL_ALL = 60
DAY_RESET_HOURS = 5
ERR_OK = 0
ERR_INVALID_PARA = 3
ERR_NO_MINGPU_CAN_UPGRADE = 143151
ERR_NO_STUFF_UPGRADE = 143152
ERR_NO_GOLD_UPGRADE = 143153
ERR_NO_STUFF_BREAK = 143154
ERR_NO_GOLD_BREAK = 143155
ERR_CURRENT_LEVEL_CANNOT_BREAK = 143156
EVENT_UPGRADE = 'e_ziwei_upgrade'
EVENT_BREAK = 'e_ziwei_break'
MAX_UPGRADE_TIMES = 1000

DEFAULT_NODES = {f'{d}_1_0': {'level': 0, 'exp': 0} for d in DIRECTIONS}


class ZiweiError(Exception):
    """FieldError-free validation marker for tests (not used by handlers)."""


def _result(event, errcode, data=None):
    return {'errcode': errcode, 'event': event, 'data': data if data is not None else {}}


def _error(event, errcode):
    return _result(event, errcode, {})


def day_index(now):
    return (int(now) - DAY_RESET_HOURS * 3600) // 86400


def reset_daily(root, now):
    day = day_index(now)
    if root.get('daily_reset_day') != day:
        root['daily_reset_day'] = day
        root['upgrade_daily_times'] = 0
        root['dunwu_daily_times'] = 0
    return root


def ensure_root(root=None):
    """Return a working copy of ziwei_info filled with client defaults."""
    result = copy.deepcopy(root) if root else {}
    result.setdefault('stage', 0)
    levels = result.get('level')
    if not isinstance(levels, dict):
        levels = {}
        result['level'] = levels
    if not levels:
        for direction in DIRECTIONS:
            levels[f'{direction}_1_0'] = {'level': 0, 'exp': 0}
    result.setdefault('upgrade_daily_times', 0)
    result.setdefault('dunwu_daily_times', 0)
    result.setdefault('daily_reset_day', 0)
    return result


def ensure(state):
    """Initialise ziwei_info in place (used by restore-like flows)."""
    state[ROOT] = ensure_root(state.get(ROOT))
    return state[ROOT]


def lvup_cost(tw, daily_times, times=1):
    """(stuff_count, bronze) for ``times`` upgrades at ``daily_times`` spent today."""
    row = tw.rows['ziwei_upgrade_cost'][1]
    spend_times = row['spend_times']
    item_num = row['level_up_item_num'][0]
    bronze = row['level_up_bronze']
    if daily_times > spend_times:
        return item_num * times, bronze * times
    spend_dis = row['spend_dis']
    left = spend_times - daily_times
    stuff_cnt = 0
    gold = 0
    if left < times:
        for i in range(left):
            dis = spend_dis[daily_times + i]
            stuff_cnt += max(int(dis * item_num), 1)
            gold += int(dis * bronze)
        rest = times - left
        stuff_cnt += rest * item_num
        gold += rest * bronze
    else:
        for i in range(times):
            dis = spend_dis[daily_times + i]
            stuff_cnt += max(int(dis * item_num), 1)
            gold += int(dis * bronze)
    return stuff_cnt, gold


def insert_exp(entry, exp, base_row, exp_cost):
    """Apply ``exp`` to one node in place following zwds_util.insert_exp."""
    start_level = entry.get('level', 0)
    start_exp = entry.get('exp', 0)
    limit = min(base_row.get('level', 0), LEVEL_ALL)
    if start_level >= limit:
        entry['exp'] = start_exp
        entry['level'] = start_level
        return index_level(entry)
    table = exp_cost.get(base_row.get('level_up_exp', 1), {})
    level = start_level
    remain = table.get(f'level_{level + 1}', 10000) - start_exp
    budget = max(int(exp), 0)
    steps = 0
    while budget >= remain and remain > 0 and level < LEVEL_ALL:
        budget -= remain
        level += 1
        steps += 1
        if level + 1 <= limit:
            remain = table.get(f'level_{level + 1}', 10000)
        else:
            budget = 0
            break
        if steps > 10000:
            break
    if start_level != level:
        entry['exp'] = budget
    else:
        entry['exp'] = start_exp + budget
    entry['level'] = level
    return index_level(entry)


def index_level(entry):
    return entry.get('level', 0)


def _bag_count(state, number):
    bag = state.get(NORMAL_BAG) or {}
    return sum(item.get('wrap_count', 0) for _, item in item_entries(bag)
               if item.get('No') == number)


def _bag_take(state, number, amount):
    """Remove ``amount`` of ``number`` from the normal bag, keeping it valid."""
    bag = state.setdefault(NORMAL_BAG, {})
    left = amount
    for key, item in sorted(item_entries(bag), key=lambda pair: pair[1].get('index', 0)):
        if left <= 0:
            break
        if item.get('No') != number:
            continue
        take = min(item['wrap_count'], left)
        item['wrap_count'] -= take
        left -= take
        if item['wrap_count'] <= 0:
            del bag[key]
    return left == 0


def _spend_gold(state, amount):
    base = state.get('base')
    if not isinstance(base, dict) or base.get('gold', 0) < amount:
        return False
    base['gold'] = base.get('gold', 0) - amount
    return True


def can_break(tw, root):
    """Mirror zwds_util.check_can_break -> (can_outer_break, reach_max)."""
    levels = root.get('level') or {}
    stage = root.get('stage', 0)
    base_table = tw.rows['ziwei_upgrade_base']
    level_all = tw.rows['ziwei_upgrade_limit'][1]['level_all']
    start_row = tw.rows['ziwei_break_limit'].get(stage + 1) or {}
    start_level = start_row.get('start_level')
    can_tupo = bool(levels)
    reach_max = bool(levels)
    for key, entry in levels.items():
        level = entry.get('level', 0)
        if level < level_all:
            reach_max = False
        base = base_table.get(key)
        if base is None:
            can_tupo = False
            continue
        if base.get('tp_level', 0) > stage:
            continue
        max_lv = base.get('level', 0)
        if (level < max_lv or start_level is None or max_lv < start_level):
            can_tupo = False
    if reach_max:
        can_tupo = False
    return can_tupo, reach_max


def can_inner_break(tw, root):
    """Mirror zwds_util.check_inner_break."""
    levels = root.get('level') or {}
    if not levels:
        return False
    base_table = tw.rows['ziwei_upgrade_base']
    for key, entry in levels.items():
        base = base_table.get(key)
        if base is None or entry.get('level', 0) < base.get('level', 0):
            return False
    return True


def _outer_break_row(tw, stage):
    return tw.rows['ziwei_break_limit'].get(stage + 1)


def _inner_break_row(tw, level):
    return tw.rows['ziwei_break_inner_limit'].get(level)


def _first_level(root):
    levels = root.get('level') or {}
    for entry in levels.values():
        return entry.get('level', 0)
    return 0


def _migrate_outer(levels, base_table):
    """d_3_s -> d_1_(s+1); returns False if any target node does not exist."""
    migrated = {}
    for key, entry in levels.items():
        parts = key.split('_')
        if len(parts) != 3:
            return None
        d, o, s = parts
        target = f'{d}_1_{int(s) + 1}'
        if target not in base_table:
            return None
        migrated[target] = entry
    return migrated


def _migrate_inner(levels, base_table):
    """d_o_s -> d_(o+1)_s; returns None if the next order does not exist."""
    migrated = {}
    for key, entry in levels.items():
        parts = key.split('_')
        if len(parts) != 3:
            return None
        d, o, s = parts
        if int(o) >= ORDER[-1]:
            return None
        target = f'{d}_{int(o) + 1}_{s}'
        if target not in base_table:
            return None
        migrated[target] = entry
    return migrated


def upgrade(state, tw, times, now, rng=None):
    """rpc_ziwei_doushu_upgrade(times) -> ziwei_do_event payload."""
    if type(times) is not int or not 1 <= times <= MAX_UPGRADE_TIMES:
        return _error(EVENT_UPGRADE, ERR_INVALID_PARA)
    root = ensure_root(state.get(ROOT))
    reset_daily(root, now)
    base_table = tw.rows['ziwei_upgrade_base']
    exp_cost = tw.rows['ziwei_upgrade_exp_cost']
    cost_row = tw.rows['ziwei_upgrade_cost'][1]
    levels = root['level']
    active = []
    for key, entry in levels.items():
        base_row = base_table.get(key)
        if base_row is None:
            continue
        if entry.get('level', 0) < min(base_row.get('level', 0), LEVEL_ALL):
            active.append((key, entry, base_row))
    if not active:
        return _error(EVENT_UPGRADE, ERR_NO_MINGPU_CAN_UPGRADE)
    stuff_no = cost_row['level_up_item'][0]
    stuff_cnt, gold = lvup_cost(tw, root.get('upgrade_daily_times', 0), times)
    if _bag_count(state, stuff_no) < stuff_cnt:
        return _error(EVENT_UPGRADE, ERR_NO_STUFF_UPGRADE)
    if (state.get('base') or {}).get('gold', 0) < gold:
        return _error(EVENT_UPGRADE, ERR_NO_GOLD_UPGRADE)
    item_exp = cost_row['item_exp']
    gained = item_exp * times
    mingpu = {}
    for key, entry, base_row in active:
        insert_exp(entry, gained, base_row, exp_cost)
        mingpu[key] = {'mingpu_no': key, 'level': entry['level'], 'exp': gained}
    for key, entry in levels.items():
        if key not in mingpu:
            mingpu[key] = {'mingpu_no': key, 'level': entry.get('level', 0), 'exp': 0}
    if not _bag_take(state, stuff_no, stuff_cnt):
        return _error(EVENT_UPGRADE, ERR_NO_STUFF_UPGRADE)
    if not _spend_gold(state, gold):
        return _error(EVENT_UPGRADE, ERR_NO_GOLD_UPGRADE)
    root['upgrade_daily_times'] = root.get('upgrade_daily_times', 0) + times
    state[ROOT] = root
    return _result(EVENT_UPGRADE, ERR_OK, {'mingpu_dict': mingpu, 'count': times})


def break_piece(state, tw, now):
    """rpc_ziwei_doushu_break() -> ziwei_do_event payload."""
    root = ensure_root(state.get(ROOT))
    reset_daily(root, now)
    base_table = tw.rows['ziwei_upgrade_base']
    stage = root.get('stage', 0)
    outer, _reach_max = can_break(tw, root)
    if outer:
        row = _outer_break_row(tw, stage)
        if not row:
            return _error(EVENT_BREAK, ERR_CURRENT_LEVEL_CANNOT_BREAK)
        migrated = _migrate_outer(root.get('level') or {}, base_table)
        if migrated is None:
            return _error(EVENT_BREAK, ERR_CURRENT_LEVEL_CANNOT_BREAK)
        stuff_no = row['level_up_item'][0]
        stuff_cnt = row['level_up_item_num'][0]
        gold = row['level_up_bronze']
        if _bag_count(state, stuff_no) < stuff_cnt:
            return _error(EVENT_BREAK, ERR_NO_STUFF_BREAK)
        if (state.get('base') or {}).get('gold', 0) < gold:
            return _error(EVENT_BREAK, ERR_NO_GOLD_BREAK)
        if not _bag_take(state, stuff_no, stuff_cnt) or not _spend_gold(state, gold):
            return _error(EVENT_BREAK, ERR_NO_STUFF_BREAK)
        root['level'] = migrated
        root['stage'] = stage + 1
        state[ROOT] = root
        return _result(EVENT_BREAK, ERR_OK, {'inner_break': False})
    if can_inner_break(tw, root):
        level = _first_level(root)
        row = _inner_break_row(tw, level)
        if not row:
            return _error(EVENT_BREAK, ERR_CURRENT_LEVEL_CANNOT_BREAK)
        migrated = _migrate_inner(root.get('level') or {}, base_table)
        if migrated is None:
            return _error(EVENT_BREAK, ERR_CURRENT_LEVEL_CANNOT_BREAK)
        stuff_no = row['level_up_item'][0]
        stuff_cnt = row['level_up_item_num'][0]
        gold = row['level_up_bronze']
        if _bag_count(state, stuff_no) < stuff_cnt:
            return _error(EVENT_BREAK, ERR_NO_STUFF_BREAK)
        if (state.get('base') or {}).get('gold', 0) < gold:
            return _error(EVENT_BREAK, ERR_NO_GOLD_BREAK)
        if not _bag_take(state, stuff_no, stuff_cnt) or not _spend_gold(state, gold):
            return _error(EVENT_BREAK, ERR_NO_STUFF_BREAK)
        root['level'] = migrated
        state[ROOT] = root
        return _result(EVENT_BREAK, ERR_OK, {'inner_break': True})
    return _error(EVENT_BREAK, ERR_CURRENT_LEVEL_CANNOT_BREAK)


def ziwei_attr_bonus(state, tw):
    """Aggregate ziwei collect attributes for the avatar at its current level.

    Mirrors zwds_util.get_attr_str for every node in ziwei_info.level. The
    avatar level comes from state['base'].get('level', 160); the factor table is
    ziwei_level_factor[level].collect_factor (default 1). Only positive values
    are reported, rounded with int(value * factor + 0.5) and floored at 1.
    """
    info = state.get(ROOT) or {}
    levels = info.get('level') or {}
    if not levels:
        return {}
    avatar_level = (state.get('base') or {}).get('level', 160)
    factor_row = tw.rows['ziwei_level_factor'].get(avatar_level) or {}
    factor = factor_row.get('collect_factor', 1)
    base_table = tw.rows['ziwei_upgrade_base']
    prop_add = tw.rows['ziwei_upgrade_prop_add']
    bonus = {}
    for key, entry in levels.items():
        base_row = base_table.get(key)
        if not base_row:
            continue
        level = entry.get('level', 0)
        for name in base_row.get('valid_attrs', ()):
            mode = base_row.get(f'{name}_GET')
            if mode is None:
                continue
            value = (prop_add.get(mode) or {}).get(f'level_{level}', 0)
            if value > 0:
                bonus[name] = bonus.get(name, 0) + max(int(value * factor + 0.5), 1)
    return {name: value for name, value in bonus.items() if value}


# NormalItems is re-exported for symmetry with p8_renwuzhi callers/tests.
__all__ = [
    'ROOT', 'DIRECTIONS', 'ORDER', 'LEVEL_ALL', 'EVENT_UPGRADE', 'EVENT_BREAK',
    'ERR_OK', 'ERR_INVALID_PARA', 'ERR_NO_MINGPU_CAN_UPGRADE',
    'ERR_NO_STUFF_UPGRADE', 'ERR_NO_GOLD_UPGRADE', 'ERR_NO_STUFF_BREAK',
    'ERR_NO_GOLD_BREAK', 'ERR_CURRENT_LEVEL_CANNOT_BREAK',
    'day_index', 'reset_daily', 'ensure_root', 'ensure', 'lvup_cost', 'insert_exp',
    'can_break', 'can_inner_break', 'upgrade', 'break_piece', 'ziwei_attr_bonus',
    'NormalItems',
]
