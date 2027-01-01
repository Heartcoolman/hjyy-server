"""TW task item objectives, on a detached owner state inside the chapter transaction."""
from copy import deepcopy

from hjyy.sync import equipment
from hjyy.sync.live import FieldError, INSTANCE_ID
from .tables import TableError, positive
from hjyy.sync.p10_shenbing import entries as item_entries
from .task_items import BAG, NORMAL_BAG, NormalItems, TaskItems
from .item_routing import GRANT_BAGS, destination

# common/consts/task_const.py:14–68,133. ERR_BAG_TOO_FULL (30) belongs to a
# different error namespace. In finish_task_back 30 means unfinished poetry.
OK, MISSING, LEVEL, TOP, SCHOOL, STATE = 0, 1, 2, 3, 4, 5
NORMAL, SPECIAL, PRE, FINISHED, NPC, BAD_ITEMS = 8, 9, 13, 15, 18, 19
HAND, SELLER, MISMATCH, SPACE, COLLECT, REWARD = 25, 34, 36, 41, 55, 119
_BAGS = GRANT_BAGS
_MATERIALS = {'normal_stuffs_num': NORMAL, 'need_stuffs_num': SPECIAL, 'seller_stuff_num': SELLER}
_WORLD = 'need_collection_stuff_num'
_OBJECTIVES = {name.removesuffix('_num') + suffix for name in (*_MATERIALS, _WORLD)
               for suffix in ('_no', '_num')} | {'need_collection_stuff_no_cumulative'}


def has_objective(row):
    return not _OBJECTIVES.isdisjoint(row)


def _list(row, name, level=None):
    """Decode parallel sequences. Only an unambiguous choice is supported."""
    if name + '_no' not in row and name + '_num' not in row:
        return {}
    numbers, amounts = row.get(name + '_no'), row.get(name + '_num')

    def require(condition):
        if not condition:
            raise TableError('tasks', row['no'], name, 'invalid_materials')

    require(type(numbers) is type(amounts) is tuple and numbers and len(numbers) == len(amounts))
    if name == 'normal_stuffs':
        require('normal_stuffs_prop' not in row)
        slot = 0
        if 'normal_stuffs_by_level' in row:
            bands = row['normal_stuffs_by_level']
            require(type(bands) is tuple and len(bands) == len(numbers))
            require(all(type(b) is tuple and len(b) == 2 and all(map(positive, b))
                        and b[0] <= b[1] for b in bands))
            matches = [i for i, (low, high) in enumerate(bands) if low <= level <= high]
            require(len(matches) == 1)
            slot, = matches
        else:
            require(len(numbers) == 1)
        # 35015 is the only Lv1–129 school-change task with two packages.
        # SERVER_DRAFT_POLICY: choose the first TW package deterministically.
        # The projected requirement, hand-in and reconnect use the same item.
        size = 2 if row['no'] == 35015 else 1
        require(all(type(seq[slot]) is tuple and len(seq[slot]) == size
                    and type(seq[slot][0]) is tuple for seq in (numbers, amounts)))
        numbers, amounts = numbers[slot][0], amounts[slot][0]
    require(numbers and len(numbers) == len(amounts) and all(map(positive, numbers + amounts))
            and len(set(numbers)) == len(numbers))
    return dict(zip(numbers, amounts))


def _catalog(tw, no):
    # A normal_stuffs_no selector can also refer to task_stuffs (e.g. 4056).
    matches = [items for items in (NormalItems, TaskItems) if no in tw.rows[items.table]]
    if len(matches) != 1:
        raise TableError('tasks', field='stuff_no', reason='unsupported_bag')
    return matches[0]


def requirements(tw, number, level):
    """Targets for the current level. An empty mapping means no item objective."""
    row = tw.get('tasks', number)
    if (not positive(number) or row.get('no') != number or not positive(level)
            or 'need_collection_stuff_no_cumulative' in row):
        raise TableError('tasks', number, reason='unsupported_materials')
    from . import cycled_tasks
    result = {}
    for key in _MATERIALS:
        values = (cycled_tasks.supply_materials(tw, row, level)
                  if key == 'normal_stuffs_num' and cycled_tasks.is_school_supply(tw, row)
                  else _list(row, key.removesuffix('_num'), level))
        if values:
            for no in values:
                _catalog(tw, no).load(tw).limits(no)
            result[key] = values
    # No reviewed row needs multiple inventory objectives or multiple hand-in stages.
    # School paintings (e.g. 2306) have a finish NPC and no manual receiver.
    recycle = row.get('need_stuffs_recycle')
    if (recycle is None and row.get('task_type') == 3 and row.get('school_no')
            and row.get('finish_npc_no') and not row.get('receiver_id')):
        recycle = 1
    # A delivery to the finish NPC is settled with finish_task, not via
    # state_hand_in_item (task_checker._check_hand_in_item_finish: receiver_id).
    delivery = (row.get('need_stuffs_deliver') == 1 and row.get('finish_npc_no')
                and not row.get('receiver_id'))
    manual = ('normal_stuffs_num' in result
              or ('need_stuffs_num' in result and recycle == 0 and not delivery))
    if (len(result) > 1 or manual != bool(row.get('receiver_id'))
            or manual and not all(positive(row.get(key))
                                  for key in ('receiver_id', 'receiver_space_id'))
            or 'need_stuffs_num' in result and (type(recycle) is not int or recycle not in (0, 1))):
        raise TableError('tasks', number, reason='unsupported_hand_in')
    world = _list(row, 'need_collection_stuff')
    if world:
        result[_WORLD] = world
    return result


def permanent_offer(tw, row, no):
    """A seller unlock feeds an equip objective, never a second item debit."""
    if row.get('seller_stuff_no') != (no,) or row.get('seller_stuff_num') != (1,):
        return None
    stuff = tw.rows['stuff_items'].get(no, {})
    face = stuff.get('face_id')
    if not face or stuff.get('fast_use_flag') != 1 or len(row.get('post_task', ())) != 1:
        return None
    from .chapter_rules import PLAY_EVENTS
    child = tw.get('tasks', row['post_task'][0])
    if (child.get('task_play_finish') != (PLAY_EVENTS['E_EQUIP_CHARACTER_FACE'],)
            or child.get('task_play_finish_param') != (face,)
            or row['no'] not in child.get('pre_task', ())):
        return None
    offers = tw.rows['npcshop_stuffs'].get(no, {}).get('items_no', ())
    if len(offers) != 1:
        return None
    goods = tw.get('npcshop_items', offers[0])
    if (goods.get('prop_equip_no') == no and goods.get('limit_time') == 9999
            and goods.get('limit_max') == 1):
        return offers[0], face


def wearing(state, tw, row):
    from . import p8_mingge
    face, = row['task_play_finish_param']
    character = state.get('character', {})
    return (face in character.get('faces', {})
            and character.get('equip_faces', {}).get(p8_mingge.face_slot(tw, face)) == face)


def _held(state, tw, targets, row):
    """task_checker.py:279–300 iterates keys, including required items held at zero."""
    result = {}
    validated = set()
    for key, goal in targets.items():
        if key == _WORLD:
            continue  # Only a validated world collection event can advance it.
        counts = result[key] = {}
        for no in goal:
            name = destination(tw, no)
            if name not in validated:
                if name in (NORMAL_BAG, BAG):
                    _catalog(tw, no).load(tw).validate(state)
                validated.add(name)
            entries = item_entries(state.get(name, {}))
            count = sum(item['wrap_count'] for _, item in entries if item['No'] == no)
            if key == 'seller_stuff_num' and (offer := permanent_offer(tw, row, no)):
                goods, face = offer
                bought = state.get('npcshop_data', {}).get(goods, {}).get('count') == 1
                unlocked = face in state.get('character', {}).get('faces', {})
                count = int(bought or unlocked or count > 0)
            counts[no] = count
        if key == 'normal_stuffs_num':
            result['normal_stuffs_num_need'] = goal
    return result


def progress(state, tw, tid):
    """Refresh the owner's derived maps after acceptance, bag changes and level-up."""
    task = state['tasks_data'][tid]
    targets = requirements(tw, task['No'], state['base']['level'])
    return _held(state, tw, targets, tw.get('tasks', task['No']))


def _eligible(state, tw, tid):
    from .chapter import DOING
    from .cycled_tasks import SCHOOL_LOOPS

    if type(tid) is not str:
        return MISSING
    task = state['tasks_data'].get(tid)
    if not task or task.get('ID') != tid or not positive(task.get('No')):
        return MISSING
    if task.get('state') != DOING:
        return STATE
    done, base = state['tasks_finish_map'], state['base']
    cycle = None
    if not INSTANCE_ID.fullmatch(tid):
        # School loops reuse the short id. The current pointer replaces permanent
        # pre_task history, which is never written for individual ring steps.
        cycle = state.get('cycled_tasks_data', {}).get(tid)
        if (not cycle or cycle.get('ID') != tid or str(cycle.get('No')) != tid
                or cycle['No'] != SCHOOL_LOOPS.get(base['school'])
                or cycle.get('ring_task_no') != task['No']
                or task.get('cycle_number') != cycle['total_cnt'] + 1
                or tw.get('tasks', task['No']).get('task_type') != 3):
            return MISSING
    if task['No'] in done:
        return FINISHED
    row = tw.get('tasks', task['No'])
    if not positive(base.get('level')) or base['level'] < row.get('open_level', 0):
        return LEVEL
    if 'top_level' in row and base['level'] > row['top_level']:
        return TOP
    if 'school_no' in row and base['school'] not in row['school_no']:
        return SCHOOL
    if row.get('pre_task') and not cycle:
        # 15252 has one predecessor for each school. Never fabricate a missing branch.
        prior = [no for no in row['pre_task']
                 if base['school'] in tw.get('tasks', no).get('school_no', (base['school'],))]
        if len(prior) != 1 or done.get(prior[0]) is not True:
            return PRE
    return OK


def _inspect(state, tw, tid, *, submitting=False):
    try:
        error = _eligible(state, tw, tid)
        if error:
            return error, {}
        task = state['tasks_data'][tid]
        row = tw.get('tasks', task['No'])
        targets = requirements(tw, task['No'], state['base']['level'])
        handed = task.get('finish_hand_in_npc', False)
        normal = task.get('finish_hand_normal_stuffs', False)
        if (type(handed) is not bool or handed and not row.get('receiver_id')
                or normal is not (handed and 'normal_stuffs_num' in targets)):
            return MISMATCH, {}
        if submitting and (handed or not row.get('receiver_id')):
            return STATE, {}
        if _WORLD in targets:
            counts = task.get(_WORLD, {})
            if type(counts) is not dict or any(not positive(counts.get(no)) or counts[no] < amount
                                               for no, amount in targets[_WORLD].items()):
                return COLLECT, {}
        if handed:
            return OK, {}  # The hand-in already consumed those instances.
        have = _held(state, tw, targets, row)
        for key, code in _MATERIALS.items():
            if any(have[key][no] < amount for no, amount in targets.get(key, {}).items()):
                return code, {}
        if row.get('receiver_id') and not submitting:
            return HAND, {}
        return OK, targets
    except (FieldError, TableError):
        return MISMATCH, {}


def check(state, tw, tid):
    """Item conditions only. The chapter also checks NPC, trap, dialogue and other gates."""
    return _inspect(state, tw, tid)[0]


def _consume(draft, tw, targets, submitted=None):
    """Use exact player-selected stacks or debit automatic objectives in slot order."""
    goal = {no: n for key in _MATERIALS for no, n in targets.get(key, {}).items()}
    if submitted is None:
        submitted = {}
        for no, amount in goal.items():
            entries = item_entries(draft.get(destination(tw, no), {}))
            for iid, item in sorted(entries, key=lambda pair: pair[1]['index']):
                if item['No'] == no:
                    take = min(amount, item['wrap_count'])
                    submitted[iid] = {'No': no, 'count': take}
                    amount -= take
                    if not amount:
                        break
    for iid, value in submitted.items():
        if (type(iid) is not str or not INSTANCE_ID.fullmatch(iid)
                or type(value) is not dict or value.keys() != {'No', 'count'}
                or not positive(value['No']) or not positive(value['count'])):
            return False
        no, count = value['No'], value['count']
        if count > goal.get(no, 0):
            return False
        name = destination(tw, no)
        bag = draft.get(name, {})
        item = bag.get(iid)
        if (not item or item['No'] != no or item['wrap_count'] < count
                or any(iid in draft.get(k, {}) for k in (*_BAGS, equipment.BAG, equipment.WORN)
                       if k != name)):
            return False
        item['wrap_count'] -= count
        goal[no] -= count
        if not item['wrap_count']:
            del bag[iid]
    return not any(goal.values())


def _draft(state):
    return {**state, **{k: deepcopy(state[k]) for k in _BAGS if k in state}}


def take(state, tw, targets, stuffs):
    """Debit exactly the submitted stacks. False leaves state untouched."""
    draft = _draft(state)
    if not _consume(draft, tw, targets, stuffs):
        return False
    state.update({k: draft[k] for k in _BAGS if k in draft})
    return True


def hand_in(state, tw, tid, stuffs, *, scene, npc_no):
    """The caller supplies a visible nearby NPC and scene, never client assertions."""
    error, targets = _inspect(state, tw, tid, submitting=True)
    if error:
        return error
    task = state['tasks_data'][tid]
    row = tw.get('tasks', task['No'])
    if not positive(scene) or scene != row['receiver_space_id']:
        return SPACE
    if not positive(npc_no) or npc_no != row['receiver_id']:
        return NPC
    # state_hand_in_item.py:97–128 and 167–168. Quick item sends an empty map.
    normal = 'normal_stuffs_num' in targets
    if type(stuffs) is not dict or bool(stuffs) != normal:
        return BAD_ITEMS
    draft = _draft(state)
    if not _consume(draft, tw, targets, stuffs if normal else None):
        return BAD_ITEMS
    task.update(_held(draft, tw, targets, row), finish_hand_in_npc=True)
    if normal:
        task['finish_hand_normal_stuffs'] = True
    state.update({k: draft[k] for k in _BAGS if k in draft})
    return OK


def settle(state, tw, tid):
    """The caller removes the task and writes its completion in the same transaction."""
    error, targets = _inspect(state, tw, tid)
    if error:
        return error
    row = tw.get('tasks', state['tasks_data'][tid]['No'])
    # An acquisition step and a later hand-in can refer to the same stacks.
    # Check the former, debit the latter (4023→4024 and 4055→4056).
    if 'need_stuffs_num' in targets and len(row.get('post_task', ())) == 1:
        child = tw.get('tasks', row['post_task'][0])
        if (child.get('receiver_id') and row['no'] in child.get('pre_task', ())
                and child.get('normal_stuffs_no')
                and _list(child, 'normal_stuffs', state['base']['level']) == targets['need_stuffs_num']):
            targets = {k: v for k, v in targets.items() if k != 'need_stuffs_num'}
    # School purchases supply a following event (paper and brush) or a hand-in.
    if (row.get('task_type') == 3 and row.get('school_no') and row.get('post_task')
            or any(permanent_offer(tw, row, no) for no in targets.get('seller_stuff_num', ()))):
        targets = {k: v for k, v in targets.items() if k != 'seller_stuff_num'}
    if not targets and not any(k in row for k in ('reward_stuffs_no', 'reward_task_stuffs_no',
                                                   'reward_stuffs_num', 'reward_task_stuffs_num')):
        return OK
    draft = _draft(state)
    if not _consume(draft, tw, targets):
        return BAD_ITEMS
    try:
        for key, items in (('reward_stuffs', NormalItems), ('reward_task_stuffs', TaskItems)):
            for no, count in _list(row, key).items():
                # tasks[19053] awards 10320035, the bound form of 320035.
                binding = tw.rows.get('bind_items', {}).get(no)
                real = binding['related_real_stuff_id'] if binding else no
                if _catalog(tw, real) is not items or 'cycle_max_num' in tw.get(items.table, real):
                    return REWARD
                items.load(tw).grant(draft, real, count, bind=int(bool(binding)))
    except (FieldError, TableError):
        return REWARD
    state.update({k: draft[k] for k in _BAGS if k in draft})
    return OK
