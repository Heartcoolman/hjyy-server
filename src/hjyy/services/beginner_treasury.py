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
- BeginnerTreasuryService.is_beginner_task_finished_one:146 checks the final
  quest and adventure_task_to_idx against server-owned completion maps.
- GrowUpJHZL._onClick_reward:259 sends stage, 0, reward_id; TaskItem._onClick_get:458
  sends stage, task, task_reward. Both require the matching green_hand_consts status.
- guider_activity_tab, guider_activity_task_data, guider_activity_task_complete:
  level and login gates, task groups, progress and rewards.
- BeginnerTreasuryService.is_beginner_task_on_going:161 follows post_task
  from initiating_task to ending_task. get_unlock_task_id:91 checks school,
  open_level and adventure.level_change.

SERVER_DRAFT_POLICY: only reciprocal, independent type-2 chains can be started
here. External prerequisites, private scenarios, instance verdicts, adventures
and unresolved branches remain intent-only. No client request can manufacture
quest progress. Green hand stages finish after every
listed task is finished or claimed. Unsupported counters require a saved
server completion. There is no generic client credit endpoint.
"""
from copy import deepcopy
from types import MappingProxyType

from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.p9_equip_deep import iter_items
from hjyy.sync.welfare import GREEN_HAND, LOGIN, TREASURY, project_treasury
from . import day_play
from .tables import TableError, positive
from .tw_data import generation_index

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
ACCEPTED, FINISHED, CLAIMED = 1, 2, 3
# green_hand_consts
STAGE_NOT_EXIST, GREEN_HAND_NOT_EXIST = 1, 2
STAGE_NOT_FINISHED, GREEN_HAND_ALREADY = 3, 4
_REWARD_COLUMNS = frozenset(('id', 'skip', 'is_random', 'gamescore',
                             'extra_reward_list', 'reward_level_limit'))
RANDOM = day_play.RANDOM


def _trace(tasks, entry):
    """Stop at the handbook boundary even if the quest has a later sequel."""
    if entry.get('adventure_trigger'):
        return ()
    number, end = entry.get('initiating_task'), entry.get('ending_task')
    path = []
    while positive(number) and number not in path:
        row = tasks.get(number)
        if (not row or row.get('no') != number or row.get('task_type') != 2
                or row.get('chapter_no') or row.get('parallel_universes')
                or row.get('is_instance_over_as_complete') or row.get('pre_finish_task_list')
                or row.get('pre_task', ()) != tuple(path[-1:])):
            return ()
        path.append(number)
        if number == end:
            return tuple(path)
        following = row.get('post_task', ())
        if type(following) is not tuple or len(following) != 1:
            return ()
        number, = following
    return ()


def _index(tw):
    def build():
        paths, owners = {}, {}
        tasks = tw.rows.get('tasks', {})
        for key, entry in tw.rows.get('beginner_treasury_task', {}).items():
            path = _trace(tasks, entry)
            if path and entry.get('id') == key:
                if owners.keys() & set(path):
                    raise TableError('beginner_treasury_task', key, reason='ambiguous_guide')
                paths[key] = path
                owners.update(dict.fromkeys(path, key))
        return MappingProxyType(paths), MappingProxyType(owners)
    return generation_index(tw, 'beginner_treasury', None, build)


def chains(tw):
    return _index(tw)[0]


def guides(tw):
    return _index(tw)[1]


def _guide_row(tw, number):
    if number not in guides(tw):
        raise TableError('tasks', number, reason='invalid_treasury_chain')
    return tw.get('tasks', number)


def story_view(data, tw):
    """Validate only represented guide families, then hide them from main history."""
    from . import chapter

    owners = guides(tw)
    keys = {owners[n] for n in owners.keys() & data[chapter.FINISHED].keys()}
    for _, item in chapter.instances(data[chapter.TASKS]):
        if item.get('No') in owners:
            keys.add(owners[item['No']])
    for key in keys:
        data = _without_guide(data, tw, key, chains(tw)[key])
    return data


def _without_guide(data, tw, key, chain):
    from . import chapter, chapter_rules, story_engine

    tasks, history = data[chapter.TASKS], data[chapter.FINISHED]
    done = set(chain).intersection(history)
    active = [(tid, item) for tid, item in chapter.instances(tasks) if item.get('No') in chain]
    if not active and not done:
        return data
    # Pre-existing unlock checkpoints can contain a guide prefix without
    # an instance. A live handbook run must always have its exact next step.
    legacy = not active and not data.get(TREASURY, {}).get('tasks', {}).get(key)
    if (done != set(chain[:len(done)]) or any(history[n] is not True for n in done)
            or not legacy and len(active) != int(len(done) < len(chain))):
        raise FieldError((chapter.FINISHED,), 'invalid_treasury_chain')
    if active:
        tid, item = active[0]
        row = _guide_row(tw, chain[len(done)])
        if (type(tid) is not str or not INSTANCE_ID.fullmatch(tid) or item.get('ID') != tid
                or item['No'] != row['no'] or item.get('state') != chapter.DOING
                or data['base']['level'] < (row.get('open_level') or 1)
                or row.get('school_no') and data['base']['school'] not in row['school_no']):
            raise FieldError((chapter.TASKS,), 'invalid_treasury_instance')
        chapter_rules.validate(tw, item, row)
        # DebatePanel type 0/-1 records an empty branch before hand-in.
        # Only that terminal can resume the linear post_task path.
        if chapter_rules.DEBATE in item or chapter_rules.AFTER_TASKS in item:
            if (item.get(chapter_rules.DEBATE) is not True or item.get(chapter_rules.AFTER_TASKS) != []
                    or () not in story_engine.valid_debate_branches(tw, row.get('ques_argue_no'))):
                raise FieldError((chapter.TASKS,), 'invalid_treasury_debate')
        tasks = {k: v for k, v in tasks.items() if k != tid and not (k == chapter.CURRENT and v == tid)}
    return {**data, chapter.TASKS: tasks, chapter.FINISHED: {k: v for k, v in history.items() if k not in done}}


def _start(data, tw, number, track=False):
    from . import chapter

    _guide_row(tw, number)
    tasks = data[chapter.TASKS]
    tid = chapter._offer(tasks, number)
    tasks[tid]['state'] = chapter.DOING
    if track or chapter.CURRENT not in tasks:
        tasks[chapter.CURRENT] = tid
    return tid


def after_finish(data, tw, number, tracked):
    chain = chains(tw)[guides(tw)[number]]
    index = chain.index(number) + 1
    if index < len(chain):
        _start(data, tw, chain[index], tracked)


def mowen_complete(tw, root):
    # tasks[50402].task_target_str requires any 莫问 ending. As in
    # renwuzhi_task_service.py:245, test story.finish_task against unlock_task,
    # including both types 3 and 4 (persona_task_end.py:58,84).
    story = tw.get('renwuzhi_task_story', 1)
    completed = root.get('stories', {}).get(story['id'], {}).get('finish_task', ())
    return any(n in completed for n in story['unlock_task'])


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


def _finished(tw, data, row):
    # Early drafts used status 2 on fetch. Never use it as completion evidence.
    if data.get('tasks_finish_map', {}).get(row['ending_task']):
        return True
    links = tw.rows['adventure_task_to_idx'].get(row['initiating_task'], {})
    completed = data.get('adventure', {}).get('finished', {})
    return any(idx in completed for idx in links.get('id_list', ()))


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
    # A welfare-only projection has no task container. Preserve its intent
    # until the complete character is loaded, without a phantom INSERT.
    chain = chains(tw).get(task_id) if 'tasks_data' in data and 'tasks_finish_map' in data else None
    if chain:
        from . import chapter
        # A previous draft may have saved ACCEPTED without an instance.
        # Only repair that empty case, never restart an active or paid step.
        if (any(n in data[chapter.FINISHED] for n in chain)
                or any(item['No'] in chain for _, item in chapter.instances(data[chapter.TASKS]))):
            return ERR_TASK_HAS_BEEN_FETCH, {}
    elif state['tasks'].get(task_id):
        return ERR_TASK_HAS_BEEN_FETCH, {}
    taken = {**state['rewarded'], **state['tasks']}
    if any(other != task_id and other in taken for other in _group(tw, row)):
        return ERR_HAS_TASK, {}
    if chain:
        _start(data, tw, row['initiating_task'])
    state['tasks'][task_id] = ACCEPTED
    project_treasury(data, tw)
    return OK, {'idx': task_id, 'task_no': row['initiating_task']}


def get_reward(data, tw, task_id, *, bound, rng=RANDOM):
    row = tw.rows.get('beginner_treasury_task', {}).get(task_id)
    if row is None:
        return ERR_NOT_XIN_SHOU_TASK, {}
    state = _state(data)
    if state['rewarded'].get(task_id):
        return ERR_HAS_GET, {}
    if any(other != task_id and other in state['rewarded'] for other in _group(tw, row)):
        return ERR_HAS_GET, {}
    if _gate(tw, data, row) != OK or not _finished(tw, data, row):
        return ERR_NOT_FINISH_TASK, {}
    gain, items = _score_reward(tw, row['added_reward'], rng)
    if items:
        try:
            day_play.grant(data, tw, items, bound=bound)
        except FieldError:
            return BAG_FULL, {}
    state['integral'] = state['integral'] + gain
    state['rewarded'][task_id] = 1
    project_treasury(data, tw)
    return OK, {'idx': task_id, 'gain': gain}


def get_all_reward(data, tw, *, bound, rng=RANDOM):
    state = _state(data)
    table = tw.rows.get('beginner_treasury_task', {})
    claimed, items, gain = [], {}, 0
    for task_id in sorted(table):
        row = table[task_id]
        if state['rewarded'].get(task_id) or not _finished(tw, data, row) or _gate(tw, data, row) != OK:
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
    project_treasury(data, tw)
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
    project_treasury(data, tw)
    return OK, {'reward_id': reward_id, 'reward_no': row['cumulative_reward_id']}


def _progress(data, cond):
    """Only inspect data that already exists on this server."""
    # guider_activity_task_complete: condition IDs 1,8,15,37,52,58 require
    # an exact scene. finished_inst_no contains a clear stamp (legacy value 1),
    # not the number of runs. A boss drop or practice room alone cannot count.
    if 'instance_jh_fin' in cond:
        _, scene = cond['instance_jh_fin']
        return int(bool(data.get('instance_data', {}).get('finished_inst_no', {}).get(scene)))
    # SERVER_DRAFT_POLICY: old committed totals count towards permanent tasks.
    # Group 9 explicitly lists the four professions, whereas 19 names 烽火/逐鹿.
    totals = data.get(day_play.DAY_PLAY, {}).get('total_play_times', {})
    if 'hd_fin' in cond:
        return sum(totals.get(play, 0) >= count for play, count in cond['hd_fin'])
    if 'boss_num' in cond:
        return totals.get(7, 0)
    if 'zch_num' in cond:
        return totals.get(25, 0) + totals.get(272, 0)
    if 'bq_num' in cond:
        return totals.get(14, 0)
    if 'mentor_num' in cond:
        mentor = data.get('mentor', {})
        return int(bool(mentor.get('my_master') or mentor.get('my_students')))
    if 'jieyi_num' in cond:
        return int(bool(data.get('jieyi_data', {}).get('jid')))
    if 'join_job' in cond:
        return int(bool(data.get('identity', {}).get('new_identity')))
    if 'join_gang' in cond:
        return int(bool(data.get('guild', {}).get('gid')))
    if 'chapter_qzc_no' in cond:
        _, number = cond['chapter_qzc_no']
        return int(bool(data.get('tasks_finish_map', {}).get(number)))
    if 'xiuwei' in cond:
        return int(data.get('attr', {}).get('XIUWEI', 0) >= cond['xiuwei'])
    if 'improve_gangskill_lv' in cond:
        _, number = cond['improve_gangskill_lv']
        skills = data.get('guild', {}).get('guild_skill_level', {})
        return skills.get(number, 0) if number else max(skills.values(), default=0)
    if 'equip_strengthen_num' in cond or 'equip_gem_num' in cond or 'quip_xl_num' in cond:
        equipment = [item for key in ('equips_data', 'equip_stuffs_data')
                     for _, item in iter_items(data.get(key, {})) if isinstance(item, dict)]
        if 'equip_strengthen_num' in cond:
            _, level = cond['equip_strengthen_num']
            return sum(item.get('enhance_level', 0) >= level for item in equipment)
        if 'quip_xl_num' in cond:
            return sum(bool(item.get('refine_info')) for item in equipment)
        return sum(any(item.get('diamond_info', {}).values()) for item in equipment)
    return 0


def _unlocked(data, tab):
    return (data.get('base', {}).get('level', 0) >= tab['level']
            and data.get(LOGIN, {}).get('login_days', 0) >= tab['days_login'])


def record_action(data, tw, event):
    """One trusted server action inside the owning character transaction.

    guider_activity_task_complete[4/5/7/11/14/49] are action counters,
    not a snapshot of gold, inventory, or number of logged-in clients.
    SERVER_DRAFT_POLICY: count one successful operation, never a quoted
    price, failed attempt, unchanged socket, or individual material consumed.
    """
    if GREEN_HAND not in data or event not in (
            'strengthen_num', 'set_gem_num', 'message_world_times',
            'task_gang_num', 'chat_num', 'equip_upgrade'):
        return
    refresh_green_hand(data, tw, event=event)


def refresh_green_hand(data, tw, *, event=None):
    """Recompute progress from authoritative state. Never relock a claimed reward."""
    green = data[GREEN_HAND]
    for number, tab in tw.rows['guider_activity_tab'].items():
        if not _unlocked(data, tab):
            continue
        stage = green['task_stage'].setdefault(number, dict(
            stage_id=number, task={}, stage_status=ACCEPTED))
        statuses = []
        for key, task in tw.rows['guider_activity_task_data'].items():
            if task['group_task'] != tab['reward_group_task']:
                continue
            record = stage['task'].setdefault(key, dict(id=key, status=ACCEPTED, exec_progress=0))
            target = task['task_progress']
            if green['received'].get(task['task_reward']) or number in green['all_finished_stages']:
                record['status'] = CLAIMED
            if record['status'] < FINISHED:
                cond = tw.get('guider_activity_task_complete', task['task_finish_condition'])
                count = record['exec_progress'] + int(event is not None and event in cond)
                progress = max(count, _progress(data, cond))
                record['exec_progress'] = min(target, progress)
                if progress >= target:
                    record['status'] = FINISHED
            if record['status'] >= FINISHED:
                record['exec_progress'] = target
            statuses.append(record['status'])
        if green['received'].get(tab['reward_id']) or number in green['all_finished_stages']:
            stage['stage_status'] = CLAIMED
        elif statuses and min(statuses) >= FINISHED and stage['stage_status'] < FINISHED:
            stage['stage_status'] = FINISHED
        if (stage['stage_status'] == CLAIMED and statuses and min(statuses) == CLAIMED
                and number not in green['all_finished_stages']):
            green['all_finished_stages'].append(number)


def green_hand_receive(data, tw, stage_no, task_no, reward_no, *, bound, rng=RANDOM):
    tab = tw.rows['guider_activity_tab'].get(stage_no)
    if not tab:
        return STAGE_NOT_EXIST, {}
    if task_no:
        task = tw.rows['guider_activity_task_data'].get(task_no)
        if (not task or task['group_task'] != tab['reward_group_task']
                or task['task_reward'] != reward_no):
            return GREEN_HAND_NOT_EXIST, {}
    elif tab['reward_id'] != reward_no:
        return GREEN_HAND_NOT_EXIST, {}
    if not _unlocked(data, tab):
        return STAGE_NOT_FINISHED, {}
    green = data[GREEN_HAND]
    if green['received'].get(reward_no):
        return GREEN_HAND_ALREADY, {}
    # Compute pending status changes on a copy: a failed grant must leave even
    # freshly observed progress unchanged until the next refresh.
    draft = dict(data)
    draft[GREEN_HAND] = deepcopy(green)
    refresh_green_hand(draft, tw)
    stage = draft[GREEN_HAND]['task_stage'][stage_no]
    if task_no:
        if stage['task'][task_no]['status'] != FINISHED:
            return GREEN_HAND_ALREADY, {}
    elif stage['stage_status'] != FINISHED:
        return STAGE_NOT_FINISHED, {}
    items = day_play.roll(tw, reward_no, data['base']['level'], rng)
    if not items:
        raise TableError('rewards', reward_no, reason='missing_reward')
    try:
        day_play.grant(data, tw, items, bound=bound)
    except FieldError:
        return BAG_FULL, {}
    data[GREEN_HAND] = draft[GREEN_HAND]
    data[GREEN_HAND]['received'][reward_no] = 1
    refresh_green_hand(data, tw)
    return OK, {'stage_no': stage_no, 'task_no': task_no, 'reward_no': reward_no}
