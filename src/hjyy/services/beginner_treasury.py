"""Beginner treasury (newbie handbook) and green hand (jianghu road). server-only draft.

TW evidence:
- beginner_treasury_common[1]: xinshou_number=(19, 74), integral_id=1363.
- beginner_treasury_reward (5 tiers: cumulative_integral 10/45/120/210/305,
  cumulative_reward_id 508796..508800 -> stuff_items boxes).
- beginner_treasury_task (47 rows: initiating_task, ending_task, added_reward,
  classify, exclusion_group, adventure_trigger, task_scheduling).
- beginner_treasury_group (groups 1 and 11 list mutually exclusive task ids).
- rewards 113070..113075 carry only `gamescore` rows of token 1363; the day_play
  roller has no gamescore column, so the parser below handles it.
- green hand: the server archive has no stage table (the client-only
  guider_activity_tab lists the 9 reward ids 105043..105051, each a fixed_stuff
  rewards row). Only those reviewed ids are accepted; stage_no/task_no are
  echoed to the client.

SERVER_DRAFT_POLICY:
- The offline server has no quest-chain engine. Fetching a task records it as
  finished (status 2) so its reward can be claimed once; a task whose
  ending_task already appears in the main-controller tasks_finish_map also
  counts as finished. tasks_finish_map is never written here because
  chapter.validate_offer pins its keys to the main story chain.
- Two tasks in the same beginner_treasury_group.exclusion_group can never both
  be claimed.
- The green hand stage gate (client GREEN_HAND_OPEN_LEVEL=40) and the already
  claimed error code are local: duplicate claims return 4 (not in finished
  state), unknown reward ids return 2 (task not exist).
"""
from hjyy.sync.live import FieldError
from hjyy.sync.welfare import GREEN_HAND, TREASURY
from . import day_play
from .tables import TableError

OK, BAG_FULL, INVALID = day_play.OK, day_play.BAG_FULL, 3
# hexm/common/guide_treasury_consts.py
ERR_NOT_FINISH_TASK = 157248
ERR_NOT_XIN_SHOU_TASK = 157251
ERR_HAS_TASK = 157252
ERR_HAS_GET = 157253
ERR_HAS_ALL_GET = 157254
ERR_NOT_ENOUGH_TOKEN = 157255
ERR_HAS_GET_TOKEN_REWARD = 157256
ERR_TASK_HAS_BEEN_FETCH = 157257
ERR_TASK_FETCH_ERROR = 157258
EVENT_GET_REWARD, EVENT_GET_ALL_REWARD, EVENT_GET_TOKEN_REWARD, EVENT_FETCH_TASK = 1, 2, 3, 4
STATUS_FINISHED = 2  # green_hand_consts.FINISHED
# green_hand_consts
GREEN_HAND_NOT_EXIST = 2
GREEN_HAND_ALREADY = 4
GREEN_HAND_REWARDS = frozenset(range(105043, 105052))
_REWARD_COLUMNS = frozenset(('id', 'skip', 'is_random', 'gamescore',
                             'extra_reward_list', 'reward_level_limit'))
RANDOM = day_play.RANDOM


def _state(data):
    state = data.setdefault(TREASURY, {})
    for key in ('tasks', 'rewarded', 'token_rewarded'):
        state.setdefault(key, {})
    state.setdefault('integral', 0)
    return state


def _gate(tw, data, row):
    task = tw.rows.get('tasks', {}).get(row['initiating_task'])
    if task is None:
        return ERR_TASK_FETCH_ERROR
    base = data.get('base', {})
    school_no = task.get('school_no')
    if school_no and base.get('school', 0) not in school_no:
        return ERR_NOT_XIN_SHOU_TASK
    open_level = task.get('open_level') or 1
    adventure = row.get('adventure_trigger')
    if adventure:
        change = (tw.rows.get('adventure', {}).get(adventure) or {}).get('level_change')
        if change:
            open_level = max(open_level, change[0])
    if base.get('level', 0) < open_level:
        return ERR_NOT_XIN_SHOU_TASK
    return OK


def _group(tw, row):
    group_no = row.get('exclusion_group')
    if not group_no:
        return ()
    group = tw.rows.get('beginner_treasury_group', {}).get(group_no)
    return tuple(group['id']) if group else ()


def _finished(data, state, task_id, row):
    if state['tasks'].get(task_id) == STATUS_FINISHED:
        return True
    # Read-only signal from the main controller; never written back here.
    return bool((data.get('tasks_finish_map') or {}).get(row['ending_task']))


def _score_reward(tw, reward_id, rng=RANDOM):
    """Parse a gamescore-only rewards row into (integral_gain, {item: count})."""
    row = tw.get('rewards', reward_id)
    if (set(row) - _REWARD_COLUMNS or row.get('is_random')
            or row.get('extra_reward_list') or row.get('reward_level_limit')):
        raise TableError('rewards', reward_id, reason='unsupported_reward')
    token = tw.get('beginner_treasury_common', 1)['integral_id']
    items, gain = {}, 0
    for entry in row.get('gamescore', ()):
        if len(entry) != 3 or any(type(value) is not int for value in entry):
            raise TableError('rewards', reward_id, reason='unsupported_reward')
        number, low, high = entry
        if number <= 0 or low <= 0 or high < low:
            raise TableError('rewards', reward_id, reason='unsupported_reward')
        count = low if low == high else rng.randint(low, high)
        if number == token:
            gain += count
        else:
            items[number] = items.get(number, 0) + count
    if not gain and not items:
        raise TableError('rewards', reward_id, reason='missing_reward')
    return gain, items


def fetch_task(data, tw, task_id):
    row = tw.rows.get('beginner_treasury_task', {}).get(task_id)
    if row is None:
        return ERR_NOT_XIN_SHOU_TASK, {}
    code = _gate(tw, data, row)
    if code != OK:
        return code, {}
    state = _state(data)
    if state['rewarded'].get(task_id):
        return ERR_HAS_GET, {}
    if state['tasks'].get(task_id):
        return ERR_TASK_HAS_BEEN_FETCH, {}
    taken = {**state['rewarded'], **state['tasks']}
    if any(other != task_id and other in taken for other in _group(tw, row)):
        return ERR_HAS_TASK, {}
    state['tasks'][task_id] = STATUS_FINISHED
    return OK, {'idx': task_id, 'task_no': row['initiating_task']}


def get_reward(data, tw, task_id, *, bound, rng=RANDOM):
    row = tw.rows.get('beginner_treasury_task', {}).get(task_id)
    if row is None:
        return ERR_NOT_XIN_SHOU_TASK, {}
    state = _state(data)
    if state['rewarded'].get(task_id):
        return ERR_HAS_GET, {}
    if not _finished(data, state, task_id, row):
        return ERR_NOT_FINISH_TASK, {}
    if any(other != task_id and other in state['rewarded'] for other in _group(tw, row)):
        return ERR_HAS_GET, {}
    gain, items = _score_reward(tw, row['added_reward'], rng)
    if items:
        try:
            day_play.grant(data, tw, items, bound=bound)
        except FieldError:
            return BAG_FULL, {}
    state['integral'] = state['integral'] + gain
    state['rewarded'][task_id] = 1
    return OK, {'idx': task_id, 'gain': gain}


def get_all_reward(data, tw, *, bound, rng=RANDOM):
    state = _state(data)
    table = tw.rows.get('beginner_treasury_task', {})
    claimed, items, gain = [], {}, 0
    for task_id in sorted(table):
        row = table[task_id]
        if state['rewarded'].get(task_id) or not _finished(data, state, task_id, row):
            continue
        group = _group(tw, row)
        if any(other in state['rewarded'] or other in claimed
               for other in group if other != task_id):
            continue
        task_gain, task_items = _score_reward(tw, row['added_reward'], rng)
        gain += task_gain
        for number, count in task_items.items():
            items[number] = items.get(number, 0) + count
        claimed.append(task_id)
    if not claimed:
        return ERR_HAS_ALL_GET, {}
    if items:
        try:
            day_play.grant(data, tw, items, bound=bound)
        except FieldError:
            return BAG_FULL, {}
    for task_id in claimed:
        state['rewarded'][task_id] = 1
    state['integral'] = state['integral'] + gain
    return OK, {'ids': claimed, 'gain': gain}


def get_token_reward(data, tw, reward_id, *, bound):
    row = tw.rows.get('beginner_treasury_reward', {}).get(reward_id)
    if row is None:
        return INVALID, {}
    state = _state(data)
    if state['token_rewarded'].get(reward_id):
        return ERR_HAS_GET_TOKEN_REWARD, {}
    if state['integral'] < row['cumulative_integral']:
        return ERR_NOT_ENOUGH_TOKEN, {}
    items = {row['cumulative_reward_id']: 1}
    try:
        day_play.grant(data, tw, items, bound=bound)
    except FieldError:
        return BAG_FULL, {}
    state['token_rewarded'][reward_id] = 1
    return OK, {'reward_id': reward_id, 'reward_no': row['cumulative_reward_id']}


def green_hand_receive(data, tw, stage_no, task_no, reward_no, *, bound, rng=RANDOM):
    if reward_no not in GREEN_HAND_REWARDS or reward_no not in tw.rows.get('rewards', {}):
        return GREEN_HAND_NOT_EXIST, {}
    received = data.setdefault(GREEN_HAND, {}).setdefault('received', {})
    if received.get(reward_no):
        return GREEN_HAND_ALREADY, {}
    level = data.get('base', {}).get('level', 1)
    items = day_play.roll(tw, reward_no, level, rng)
    if not items:
        raise TableError('rewards', reward_no, reason='missing_reward')
    try:
        day_play.grant(data, tw, items, bound=bound)
    except FieldError:
        return BAG_FULL, {}
    received[reward_no] = 1
    return OK, {'stage_no': stage_no, 'task_no': task_no, 'reward_no': reward_no}
