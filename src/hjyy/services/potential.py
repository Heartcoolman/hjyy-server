"""TW free potential allocation, plans, washing and experience exchange."""
from .task_items import NORMAL_BAG, item_entries

# potential_consts.py and character_property_plus.py/character_property_use_exp.py.
E_ALLOCATE_POTENTIAL = 1
E_EXP_TO_POTENTIAL = 2
E_OPEN_POTENTIAL_PLAN = 3
E_USE_POTENTIAL_PLAN = 4
E_WASH_POTENTIAL_PLAN = 5

ERR_OTHER = 0
ERR_OK = 1
ERR_ERROR_PLAN = 2
ERR_ERROR_ATTR = 3
ERR_MORE_THAN_POTENTIAL = 4
ERR_ERROR_LEVEL = 5
ERR_LACK_EXP = 6
ERR_LACK_GOLD = 7
ERR_LACK_DIAMOND = 8
ERR_LACK_ITEM = 9
ERR_HAS_NOT_ALLOCATED = 10
ERR_EXP_TO_POTENTIAL_LIMIT = 11

ATTRS = ('CON', 'STR', 'VQI', 'END', 'GUA')


def sync_points(state, tw):
    """Recompute total/remaining points while preserving valid plan allocations."""
    if 'potential' not in tw.rows:
        return
    base = state['base']
    base.setdefault('used_potential_plan', 0)
    base.setdefault('last_potential_plan', -1)
    base.setdefault('wash_time', 0)
    base.setdefault('exp_potential', 0)
    base.setdefault('open_potential_plan', {})
    base.setdefault('potential_plan', {})
    base.setdefault('potential_point', {})
    from .growth import school_keys
    level_key, rebirth_key = school_keys(tw, base)
    base_points = tw.get('avatar_attrs', level_key).get('ATTR_POINT', 0)
    rebirth_level = base.get('rebirth_level', 0)
    rebirth_points = (tw.get('avatar_rebirth_attrs', rebirth_key).get('ATTR_POINT', 0)
                      if rebirth_level > 0 else 0)
    total = base_points + rebirth_points + base.get('exp_potential', 0)
    open_map = base['open_potential_plan']
    for idx in [key for key, value in open_map.items() if value is not True]:
        del open_map[idx]
    opened = {0} | {key for key, value in open_map.items() if value is True}
    if base['used_potential_plan'] not in opened:
        base['used_potential_plan'] = 0
    plans, points = base['potential_plan'], base['potential_point']
    for idx in opened:
        plan = plans.setdefault(idx, {})
        if sum(plan.values()) > total:
            plan = plans[idx] = {}
        points[idx] = total - sum(plan.values())
    for idx in list(plans):
        if idx not in opened:
            del plans[idx]
    for idx in list(points):
        if idx not in opened:
            del points[idx]
    base['total_potential_point'] = total


def bonuses(state):
    """Return the active plan's FREE_ADD_* contributions."""
    base = state['base']
    plan = base.get('potential_plan', {}).get(base.get('used_potential_plan', 0), {})
    return {key: plan.get(key, 0) for key in ATTRS}


def _plan_opened(base, idx):
    return type(idx) is int and idx in (0, 1, 2) and (
        idx == 0 or base.get('open_potential_plan', {}).get(idx) is True)


def allocate(draft, tw, plan, attrs):
    base = draft['base']
    if not _plan_opened(base, plan):
        return ERR_ERROR_PLAN
    if type(attrs) is not dict or not attrs:
        return ERR_ERROR_ATTR
    delta = {key: 0 for key in ATTRS}
    for raw, value in attrs.items():
        if type(raw) is str:
            key = raw
        elif type(raw) is bytes:
            try:
                key = raw.decode('ascii')
            except UnicodeDecodeError:
                return ERR_ERROR_ATTR
        else:
            return ERR_ERROR_ATTR
        if key not in ATTRS or type(value) is not int or value < 0:
            return ERR_ERROR_ATTR
        delta[key] += value
    total = sum(delta.values())
    if total == 0:
        return ERR_ERROR_ATTR
    if total > base['potential_point'][plan]:
        return ERR_MORE_THAN_POTENTIAL
    target = base['potential_plan'][plan]
    for key, value in delta.items():
        if value > 0:
            target[key] = target.get(key, 0) + value
    base['potential_point'][plan] -= total
    return ERR_OK


def _deduct_diamonds(base, amount):
    free, diamond = base.get('free_diamond', 0), base.get('diamond', 0)
    if free + diamond < amount:
        return False
    used = min(free, amount)
    base['free_diamond'] = free - used
    base['diamond'] = diamond - (amount - used)
    return True


def open_plan(draft, tw, idx):
    base = draft['base']
    opened = base.get('open_potential_plan', {})
    if type(idx) is not int or idx not in (1, 2) or opened.get(idx):
        return ERR_ERROR_PLAN
    cfg = tw.get('potential', 1)
    if idx == 1:
        cost = cfg['unlock_second_plan_cost']
        if base.get('gold', 0) < cost:
            return ERR_LACK_GOLD
        base['gold'] = base.get('gold', 0) - cost
    else:
        cost = cfg['unlock_third_plan_cost']
        if not _deduct_diamonds(base, cost):
            return ERR_LACK_DIAMOND
    base.setdefault('open_potential_plan', {})[idx] = True
    base.setdefault('potential_plan', {})[idx] = {}
    base.setdefault('potential_point', {})[idx] = base['total_potential_point']
    return ERR_OK


def use_plan(draft, tw, idx):
    base = draft['base']
    if not _plan_opened(base, idx):
        return ERR_ERROR_PLAN
    base['last_potential_plan'] = base['used_potential_plan']
    base['used_potential_plan'] = idx
    return ERR_OK


def wash_plan(draft, tw, idx):
    base = draft['base']
    if not _plan_opened(base, idx):
        return ERR_ERROR_PLAN
    total = base['total_potential_point']
    plan = base['potential_plan'][idx]
    if base['potential_point'][idx] >= total or sum(plan.values()) == 0:
        return ERR_HAS_NOT_ALLOCATED
    wash_time = base.get('wash_time', 0)
    if wash_time >= 1:
        cfg = tw.get('potential', 1)
        item_no = cfg['renew_pp_item']
        need_num = cfg.get('renew_pp_items_num_add', 1) * wash_time
        price = cfg.get('renew_stuff_price', 50)
        bag = draft.get(NORMAL_BAG, {})
        stacks = sorted(
            ((key, stack) for key, stack in item_entries(bag)
             if stack.get('No') == item_no),
            key=lambda pair: pair[1].get('index', 0))
        have = sum(stack.get('wrap_count', 0) for _, stack in stacks)
        if have < need_num:
            short = need_num - have
            need_diamond = short * price
            if base.get('free_diamond', 0) + base.get('diamond', 0) < need_diamond:
                return ERR_LACK_DIAMOND
            for key, _ in stacks:
                del bag[key]
            _deduct_diamonds(base, need_diamond)
        else:
            remaining = need_num
            for key, stack in stacks:
                if not remaining:
                    break
                take = min(stack['wrap_count'], remaining)
                stack['wrap_count'] -= take
                remaining -= take
                if stack['wrap_count'] == 0:
                    del bag[key]
    base['potential_plan'][idx] = {}
    base['potential_point'][idx] = total
    base['wash_time'] = wash_time + 1
    return ERR_OK


def floor_exp(tw, base):
    """Experience below the character's current level is not convertible."""
    level, rlevel = base['level'], base.get('rebirth_level', 0)
    if rlevel > 0:
        floor = tw.rows['player_exp_level'].get(level - 1, {}).get('total_need_exp', 0) if level > 1 else 0
        floor += tw.rows['player_exp_level'].get(level, {}).get('need_exp', 0)
        floor += sum(tw.rows['rebirth_exp_level'].get(i, {}).get('need_exp', 0)
                     for i in range(1, rlevel))
        return floor
    return 0


def exchange_exp(draft, tw, num):
    base = draft['base']
    if type(num) is not int or num <= 0:
        return ERR_OTHER
    cfg = tw.get('exp_potential_open_config', 1)
    rlevel = base.get('rebirth_level', 0)
    if (base.get('level', 0) < cfg['unlock_level']
            or rlevel < cfg['unlock_rebirth_level']):
        return ERR_ERROR_LEVEL
    rows = tw.rows['exp_potential']
    cur = base.get('exp_potential', 0)
    target = cur + num
    if (cur > 0 and cur not in rows or target not in rows
            or rows[target].get('unlock_rebirth_level', 0) > rlevel):
        return ERR_EXP_TO_POTENTIAL_LIMIT
    prev_exp = rows[cur]['pp_exp'] if cur > 0 else 0
    exp_need = rows[target]['pp_exp'] - prev_exp
    if exp_need <= 0 or base.get('exp', 0) - floor_exp(tw, base) < exp_need:
        return ERR_LACK_EXP
    base['exp'] = base.get('exp', 0) - exp_need
    base['exp_potential'] = target
    sync_points(draft, tw)
    return ERR_OK
