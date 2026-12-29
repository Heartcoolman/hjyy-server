"""Sect-opening stage tasks (tasks[*].task_type 8) and their rewards. server-only draft.

Tables: zongmen_tasks_phase (13 phases, 133 link_task_no, finish_reward), tasks[no] with
reward_hand and kaizong_* conditions, rewards[id].

Client evidence: hexm/common zongmen_task_handler shows the first phase with a link_task_no missing
from zongmen.zongmen_finish_task; check_is_finished reads task_const
ZONGMEN_TASK_FINISH_CONDITION_NO numbers from the instance's kaizong_finish_game_play. Single claim
sends the task instance id; batch claim sends (task_type_list, current_stage). The client script
zongmen_task_condition is empty, so nothing passes without a server fact.

Alongside buildings and assignments, tasks[9309].kaizong_chouka counts accepted recruitment
rolls (zongmen_draw_card.accumulative_draw_count). tasks[9313].kaizong_pata_level checks all
three towers against saved wins only (imp_zongmen_tollgate:26,95). The isolated battle service
cannot yet produce these wins. Entering a tower, retries and sweeps never create one.
A gamescore number outside link_money_type is a gongfa token:
zongmen_miji_mapping[token].prop_equip_no goes into the sect
stock (50813 of task 9371 grants 1388 -> 3171002). An unmapped number refuses the whole reward.
"""
from copy import deepcopy

from hjyy.protocol.entity_id import new_id
from hjyy.sync.live import FieldError
from hjyy.sync.zongmen import OBJ, ROOT, TASK_FIELD
from hjyy.sync.zongmen_draw import DRAW
from .item_routing import GRANT_BAGS
from .zongmen_buildings import (ERR_ZONGMEN_TASK_NOT_FINISH_CONDITION, Refused, add_resource, level,
                                misc, sect, stock_limits)

STAGE_TYPE = 8
TASKS, CURRENT, DOING = 'tasks_data', 'current_task_id', 3  # services/chapter
# task_const.ZONGMEN_TASK_FINISH_CONDITION_NO, restricted to the provable keys.
CONDITION_NO = {'kaizong_build': 1, 'kaizong_build_level': 2, 'kaizong_chouka': 3,
                'kaizong_work_id': 4, 'kaizong_pata_level': 14}
_REWARD_COLUMNS = {'id', 'skip', 'is_random', 'gamescore', 'fixed_stuff', 'extra_reward_list',
                   'reward_level_limit'}


def phases(tw):
    return sorted(tw.rows['zongmen_tasks_phase'])


def links(tw, phase):
    return tw.rows['zongmen_tasks_phase'][phase]['link_task_no'] if phase is not None else ()


def current_phase(tw, finished):
    done = set(finished)
    return next((p for p in phases(tw) if any(n not in done for n in links(tw, p))), None)


def is_stage_task(tw, number):
    row = tw.rows['tasks'].get(number)
    return (row is not None and row.get('task_type') == STAGE_TYPE
            and any(number in links(tw, p) for p in phases(tw)))


def stage_instances(state, tw):
    return [(tid, item) for tid, item in state.get(TASKS, {}).items()
            if tid != CURRENT and is_stage_task(tw, item.get('No'))]


def _conditions(row):
    return [key for key in row if key.startswith('kaizong_') and key != 'kaizong_icon']


def _met(state, row):
    obj = state[OBJ]
    met = set()
    built = row.get('kaizong_build')
    if built is not None and level(obj, built) >= row.get('kaizong_build_level', 1):
        met.update(CONDITION_NO[k] for k in ('kaizong_build', 'kaizong_build_level') if k in row)
    jobs = row.get('kaizong_work_id')
    if jobs and any(worker['job'] in jobs for info in obj['buildings'].values()
                    for worker in info.get('worker', {}).values()):
        met.add(CONDITION_NO['kaizong_work_id'])
    draws = row.get('kaizong_chouka')
    if draws and obj.get('recruit_count', state.get(DRAW, {}).get('accumulative_draw_count', 0)) >= draws:
        met.add(CONDITION_NO['kaizong_chouka'])
    towers = row.get('kaizong_pata_level')
    if towers and all(obj.get('towers', {}).get(no, {}).get('passed', 0) >= floor
                      for no, floor in towers):
        met.add(CONDITION_NO['kaizong_pata_level'])
    return met


def complete(row, marks):
    keys = _conditions(row)
    return bool(keys) and all(CONDITION_NO.get(key) in marks for key in keys)


def offer(state, tw):
    """Add the unfinished tasks of the current phase. Returns [(instance id, number)]."""
    tasks = state.setdefault(TASKS, {})
    finished = state[ROOT]['zongmen_finish_task']
    present = {item['No'] for _, item in stage_instances(state, tw)}
    offered = []
    for number in links(tw, current_phase(tw, finished)):
        if number not in present and number not in finished:
            tid = new_id().hex()
            tasks[tid] = {'ID': tid, 'No': number, 'state': DOING, TASK_FIELD: []}
            offered.append((tid, number))
    return offered


def mark(state, tw):
    """Record conditions that hold now. A recorded condition is never withdrawn."""
    obj = state.get(OBJ)
    if not obj:
        return []
    changed = []
    for tid, item in stage_instances(state, tw):
        old = item.get(TASK_FIELD, [])
        new = sorted(set(old) | _met(state, tw.rows['tasks'][item['No']]))
        if new != sorted(old):
            item[TASK_FIELD] = new
            changed.append((tid, item['No']))
    return changed


def parse_reward(tw, number):
    """([(resource, count)], [(stuff, count)]) for a fully fixed reward, else None."""
    row = tw.rows['rewards'].get(number)
    if (row is None or set(row) - _REWARD_COLUMNS or row.get('is_random')
            or row.get('extra_reward_list') or row.get('reward_level_limit')):
        return None
    entries = {}
    for column in ('gamescore', 'fixed_stuff'):
        values = row.get(column, ())
        if any(low != high for _, low, high in values):
            return None
        entries[column] = [(key, low) for key, low, _ in values if low]
    money = misc(tw)['link_money_type']
    mapping = tw.rows.get('zongmen_miji_mapping', {})
    resources = []
    for resource, count in entries['gamescore']:
        if resource not in money:
            if resource not in mapping:
                return None
            resource = mapping[resource]['prop_equip_no']
        resources.append((resource, count))
    return resources, entries['fixed_stuff']


def grant(state, tw, number, normal_items):
    """Resources and gongfa books go to the sect stock, items to the matching character bag."""
    parsed = parse_reward(tw, number)
    if parsed is None:
        raise Refused(None, 'unverified_reward')
    resources, items = parsed
    obj = sect(state)
    # imp_zongmen_building.add_resource_by_type clamps production to
    # stock_limit. A one-time task award must fit in its entirety.
    limits = stock_limits(tw, obj)
    projected = obj['stock'].copy()
    for resource, count in resources:
        projected[resource] = projected.get(resource, 0) + count
        if resource in misc(tw)['link_money_type'] and projected[resource] > limits.get(resource, 0):
            raise Refused(103009, 'stock_full')  # text_msg[103009] 仓库已满
    for resource, count in resources:
        add_resource(tw, obj, resource, count)
    if items and normal_items is None:
        raise Refused(None, 'item_catalog_required')
    try:
        for stuff, count in items:
            normal_items.grant(state, stuff, count)
    except FieldError as exc:
        raise Refused(None, exc.reason) from None


def _claim(state, tw, tid, normal_items):
    root = state[ROOT]
    finished = root['zongmen_finish_task']
    phase = current_phase(tw, finished)
    item = state.get(TASKS, {}).get(tid) if tid != CURRENT else None
    if item is None or item.get('No') not in links(tw, phase) or item['No'] in finished:
        raise Refused(ERR_ZONGMEN_TASK_NOT_FINISH_CONDITION, 'unknown_task')
    number = item['No']
    row = tw.rows['tasks'][number]
    if not complete(row, item.get(TASK_FIELD, ())):
        raise Refused(ERR_ZONGMEN_TASK_NOT_FINISH_CONDITION, 'condition_not_met')
    grant(state, tw, row['reward_hand'], normal_items)
    finished.append(number)
    del state[TASKS][tid]
    if state[TASKS].get(CURRENT) == tid:
        del state[TASKS][CURRENT]
    if any(n not in finished for n in links(tw, phase)):
        return number, []
    grant(state, tw, tw.rows['zongmen_tasks_phase'][phase]['finish_reward'], normal_items)
    root['zongmen_task_finish_phase'].append(phase)
    return number, offer(state, tw)


def claim(state, tw, tid, normal_items):
    sect(state)
    return _settle(state, tw, [tid], normal_items)


def _settle(state, tw, tids, normal_items):
    # The last claim may also give finish_reward and offer the next phase.
    # Stage everything, including routed stacks, before changing any task.
    # Keep live worker and building objects shared. The only sect fields
    # touched here are stock and its fractional carry.
    obj = state[OBJ]
    trial = {**state, OBJ: {**obj, 'stock': obj['stock'].copy()},
             ROOT: deepcopy(state[ROOT]), TASKS: deepcopy(state[TASKS])}
    if 'stock_remainder' in obj:
        trial[OBJ]['stock_remainder'] = obj['stock_remainder'].copy()
    for bag in GRANT_BAGS:
        if bag in state:
            trial[bag] = deepcopy(state[bag])
    claimed, offered = [], []
    for tid in tids:
        number, new = _claim(trial, tw, tid, normal_items)
        claimed.append(number)
        offered.extend(new)
    mark(trial, tw)
    obj.update(trial.pop(OBJ))
    state.update(trial)
    return {'claimed': claimed, 'offered': offered}


def claim_batch(state, tw, task_types, stage, normal_items):
    sect(state)
    if (type(task_types) not in (list, tuple) or len(task_types) != 1
            or type(task_types[0]) is not int or task_types[0] != STAGE_TYPE
            or type(stage) is not int):
        raise Refused(None, 'invalid_request')
    phase = current_phase(tw, state[ROOT]['zongmen_finish_task'])
    if stage != phase:
        raise Refused(None, 'stale_stage')
    ready = []
    for tid, item in stage_instances(state, tw):
        row = tw.rows['tasks'][item['No']]
        if item['No'] in links(tw, phase) and complete(row, item.get(TASK_FIELD, ())):
            ready.append((item['No'], tid))
    if not ready:
        raise Refused(ERR_ZONGMEN_TASK_NOT_FINISH_CONDITION, 'nothing_to_claim')
    return _settle(state, tw, [tid for _, tid in sorted(ready)], normal_items)


def validate_instance(data, tw, tid):
    """For chapter.validate_offer: accept only a current-phase instance with provable marks."""
    item = data[TASKS][tid]
    finished = data.get(ROOT, {}).get('zongmen_finish_task', [])
    number = item.get('No')
    if (not data.get(OBJ) or not data[ROOT].get('has_zongmen') or item.get('ID') != tid
            or item.get('state') != DOING or set(item) - {'ID', 'No', 'state', TASK_FIELD}
            or number in finished or number not in links(tw, current_phase(tw, finished))
            or sum(other.get('No') == number for _, other in stage_instances(data, tw)) != 1):
        raise FieldError((TASKS,), 'invalid_zongmen_task')
    row = tw.rows['tasks'][number]
    allowed = {CONDITION_NO[key] for key in _conditions(row) if key in CONDITION_NO}
    marks = item.get(TASK_FIELD, ())
    if (len(set(marks)) != len(marks) or not set(marks) <= allowed
            or 'kaizong_work_id' not in row and not set(marks) <= _met(data, row)):
        raise FieldError((TASKS,), 'invalid_zongmen_task')
