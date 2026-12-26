"""Sect buildings, warehouse and disciple work on a detached character document. server-only draft.

Tables (TW 63.1.1.79): zongmen_building_main['<build>_<level>'] (str key) with pro_consume
((resource, count),), back_pro_consume, pro_limit ((build, level),), pro_time (seconds),
max_resource_add, link_work, link_work_num, total_work_people; zongmen_building_misc[1]
levelup_max=3, link_money_type=(3031,3028,3029,3030,3027); zongmen_work_strength_modify keys;
zongmen_work_content_conf; zongmen_card (disciple_no is the card id);
zongmen_miji_mapping[token].prop_equip_no (gongfa books held in the same stock).

Client evidence:
- common/zongmen_components/imp_zongmen_building.py: levels default to 0 except buildings 1 and 4;
  cangku {'stock', 'stock_limit'}; stock_limit sums max_resource_add of built buildings;
  add_resource_by_type caps link_money_type only, dec_resource_by_type fails when short.
- zongmen_gongfa_book_select_float.py:222 lists cangku.stock entries by gongfa item number.
- zongmen_building_main UI: L -> L+1 reads row '<b>_<L+1>'; countdown is
  start_up_time + pro_time - now; cancel refunds back_pro_consume[idx][1], else the full cost
  (REBACK_RATE=1.0), under the resource id of pro_consume[idx].
- zongmen_service.get_work_limit_num_by_build_no: link_work_num of the current level, default 10.

Inferences, not read from any client zongmen module: levelup_max caps concurrent upgrades and the
hall's total_work_people caps all workers. Short resources answer
ERR_ZONGMEN_WORK_LACK_RESOURCE. Production, consumption, mood and blood are not simulated.
"""
from hjyy.sync.zongmen import OBJ, ROOT, building_levels

# hexm/common/errcode.py
ERR_OK = 0
ERR_NAME_LENGTH = 1001
ERR_LACK_YUANBAO = 21
ERR_ZONGMEN_NO_ZONGMEN_DATA = 209797
ERR_ZONGMEN_ALREADY_HAS_ZONGMEN = 209798
ERR_ZONGMEN_NAME_SENSITIVE = 209799
ERR_LOW_LEVEL_CREATE_ZONGMEN = 209800
ERR_ZONGMEN_NAME_DUPLICATION = 209801
ERR_ZONGMEN_TASK_NOT_FINISH_CONDITION = 209832
ERR_ZONGMEN_BUILD_LEVEL_UPING = 209833
ERR_ZONGMEN_BUILD_PRO_LIMIT = 209834
ERR_ZONGMEN_BUILD_IS_LEVEL = 209835
ERR_ZONGMEN_BUILD_NOT_UPING = 209836
ERR_ZONGMEN_BUILD_UPING_MAX = 209837
ERR_ZONGMEN_WORK_DOING = 209846
ERR_ZONGMEN_WORK_NO_DOING = 209847
ERR_ZONGMEN_WORK_PEOPLE_LIMIT = 209848
ERR_ZONGMEN_WORK_STATE_ERR = 209849
ERR_ZONGMEN_WORK_ERR_STRENGTH = 209854
ERR_ZONGMEN_WORK_LACK_RESOURCE = 260312

HALL = 1  # zongmen_building_consts
DEFAULT_LINK_WORK_NUM = 10


class Refused(Exception):
    """A rejected request. code is the client errcode, or None when no verified reply exists."""

    def __init__(self, code, reason):
        super().__init__(reason)
        self.code, self.reason = code, reason


def misc(tw):
    return tw.rows['zongmen_building_misc'][1]


def config(tw, no, level):
    return tw.rows['zongmen_building_main'].get(f'{no}_{level}')


def sect(state):
    obj = state.get(OBJ)
    if not obj or not state.get(ROOT, {}).get('has_zongmen'):
        raise Refused(ERR_ZONGMEN_NO_ZONGMEN_DATA, 'no_zongmen')
    return obj


def level(obj, no):
    return obj['buildings'].get(no, {}).get('level', 0)


def _integers(*values):
    if any(type(value) is not int for value in values):
        raise Refused(None, 'invalid_request')


def _building_no(tw, no):
    _integers(no)
    if config(tw, no, 1) is None:
        raise Refused(None, 'unknown_building')


def stock_limits(tw, obj):
    limits = dict.fromkeys(misc(tw)['link_money_type'], 0)
    for no, info in obj['buildings'].items():
        if info['level'] > 0:
            for resource, amount in config(tw, no, info['level']).get('max_resource_add', ()):
                limits[resource] = limits.get(resource, 0) + int(amount)
    return limits


def add_resource(tw, obj, resource, count):
    held = obj['stock'].get(resource, 0)
    if resource in misc(tw)['link_money_type']:
        count = min(count, max(stock_limits(tw, obj).get(resource, 0) - held, 0))
    obj['stock'][resource] = held + count


def _mirror(state, obj):
    state[ROOT]['zongmen_building'] = building_levels(obj)


def upgrade(state, tw, no, next_level, now):
    obj = sect(state)
    _building_no(tw, no)
    _integers(next_level)
    current, info = level(obj, no), obj['buildings'].get(no, {})
    target = config(tw, no, next_level)
    if next_level <= current or target is None:
        raise Refused(ERR_ZONGMEN_BUILD_IS_LEVEL, 'level_reached')
    if info.get('up_ing'):
        raise Refused(ERR_ZONGMEN_BUILD_LEVEL_UPING, 'already_upgrading')
    if next_level != current + 1:
        raise Refused(ERR_ZONGMEN_BUILD_PRO_LIMIT, 'skipped_level')
    if sum(b.get('up_ing', 0) for b in obj['buildings'].values()) >= misc(tw)['levelup_max']:
        raise Refused(ERR_ZONGMEN_BUILD_UPING_MAX, 'upgrade_slots_full')
    if any(level(obj, other) < needed for other, needed in target.get('pro_limit', ())):
        raise Refused(ERR_ZONGMEN_BUILD_PRO_LIMIT, 'prerequisite')
    costs = target.get('pro_consume', ())
    if any(obj['stock'].get(resource, 0) < count for resource, count in costs):
        raise Refused(ERR_ZONGMEN_WORK_LACK_RESOURCE, 'lack_resource')
    for resource, count in costs:
        obj['stock'][resource] -= int(count)
    obj['buildings'].setdefault(no, {'level': 0}).update(up_ing=1, start_up_time=now)


def cancel(state, tw, no, next_level):
    obj = sect(state)
    _building_no(tw, no)
    _integers(next_level)
    info = obj['buildings'].get(no, {})
    if not info.get('up_ing') or info['level'] + 1 != next_level:
        raise Refused(ERR_ZONGMEN_BUILD_NOT_UPING, 'not_upgrading')
    target = config(tw, no, next_level)
    back = target.get('back_pro_consume', ())
    info.update(up_ing=0, start_up_time=0)
    for index, (resource, count) in enumerate(target.get('pro_consume', ())):
        add_resource(tw, obj, resource, int(back[index][1] if index < len(back) else count))


def due(tw, obj, now):
    """Building numbers whose pro_time has elapsed."""
    return sorted(
        no for no, info in obj.get('buildings', {}).items()
        if info.get('up_ing')
        and now >= info['start_up_time'] + config(tw, no, info['level'] + 1).get('pro_time', 0))


def finalize(state, tw, now):
    """Apply elapsed upgrades. Workers move to the new level's link_work (inference)."""
    obj = state.get(OBJ) or {}
    finished = due(tw, obj, now)
    for no in finished:
        info = obj['buildings'][no]
        info.update(level=info['level'] + 1, up_ing=0, start_up_time=0)
        job = config(tw, no, info['level']).get('link_work')
        if job is not None:
            for worker in info.get('worker', {}).values():
                worker['job'] = job
    if finished:
        _mirror(state, obj)
    return finished


def _strength(tw, strength):
    if type(strength) is not int or strength not in tw.rows['zongmen_work_strength_modify']:
        raise Refused(ERR_ZONGMEN_WORK_ERR_STRENGTH, 'invalid_strength')


def _worker(obj, no, disciple_no):
    worker = obj['buildings'].get(no, {}).get('worker', {}).get(disciple_no)
    if worker is None:
        raise Refused(ERR_ZONGMEN_WORK_NO_DOING, 'not_working')
    return worker


def add_work(state, tw, no, disciple_no, strength, now):
    obj = sect(state)
    _building_no(tw, no)
    _integers(disciple_no)
    current = level(obj, no)
    row = config(tw, no, current) if current else None
    job = row.get('link_work') if row else None
    if job is None or job not in tw.rows['zongmen_work_content_conf']:
        raise Refused(ERR_ZONGMEN_WORK_STATE_ERR, 'no_work_here')
    if disciple_no not in obj['disciples'] or disciple_no not in tw.rows['zongmen_card']:
        raise Refused(ERR_ZONGMEN_WORK_STATE_ERR, 'unknown_disciple')
    _strength(tw, strength)
    buildings = obj['buildings'].values()
    from hjyy.sync.b2_zongmen import occupied
    if disciple_no in occupied(obj):
        raise Refused(ERR_ZONGMEN_WORK_DOING, 'already_working')
    info = obj['buildings'][no]
    total = sum(len(b.get('worker', {})) for b in buildings)
    hall = config(tw, HALL, level(obj, HALL))
    if (len(info.get('worker', {})) >= row.get('link_work_num', DEFAULT_LINK_WORK_NUM)
            or total >= hall.get('total_work_people', 0)):
        raise Refused(ERR_ZONGMEN_WORK_PEOPLE_LIMIT, 'people_limit')
    info.setdefault('worker', {})[disciple_no] = dict(job=job, s_t=now, strength=strength, unwork=0)


def dec_work(state, tw, no, disciple_no):
    obj = sect(state)
    _building_no(tw, no)
    _integers(disciple_no)
    _worker(obj, no, disciple_no)
    del obj['buildings'][no]['worker'][disciple_no]


def change_strength(state, tw, no, disciple_no, strength):
    obj = sect(state)
    _building_no(tw, no)
    _integers(disciple_no)
    worker = _worker(obj, no, disciple_no)
    _strength(tw, strength)
    worker['strength'] = strength


def buildings_info(tw, obj):
    """The buildings_info shape of property_define _make_new_zongmen_raw_data."""
    result = {}
    for no, info in sorted(obj['buildings'].items()):
        entry = {'level': info['level']}
        if info.get('up_ing'):
            entry.update(up_ing=1, start_up_time=info['start_up_time'])
        if info.get('worker'):
            entry['worker'] = {key: dict(value) for key, value in info['worker'].items()}
        result[f'buildings_{no}'] = entry
    limits = stock_limits(tw, obj)
    stock = {resource: obj['stock'].get(resource, 0) for resource in misc(tw)['link_money_type']}
    stock.update((key, held) for key, held in obj['stock'].items() if key not in stock and held)
    result.update(timer_keys={}, cangku={'stock': stock, 'stock_limit': limits}, PD=[4],
                  is_reload=1)
    return result
