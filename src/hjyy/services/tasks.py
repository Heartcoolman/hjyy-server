"""TW 63.1.1.79 late chapter transitions, shared by task settlement and login.

chapter_task_end_no is keyed by task_finish, not id. tasks.task_type=1 for
chapters 8..13, 2 for 57..59, 7 for branch_task_data encounters. Use actual
pre_task / pre_task_num (notably six branches for 88460) and debate_idx
type_1 choices. The six role cursors and the unlock tasks come from the
fenxi_role_play_order, fenxi_chapter_unlock_system and fenxi_tasks tables.
See fenxi_task_service.py:_task_event_back and chapter_rules for wire events
and objectives. No client code runs here. server-only draft.
"""
from collections import defaultdict

from hjyy.sync.live import FieldError, INSTANCE_ID
from . import chapter_rules as rules, fenxi, p9_branch_quest as yiwen, story_engine
from .tables import positive

MAIN = range(8, 14)
EXTRA = (57, 58, 59)
TASKS = 'tasks_data'
DONE = 'tasks_finish_map'
CURRENT = 'current_task_id'


def _index(tw):
    reverse = defaultdict(list)
    late = set()
    for number, row in tw.rows['tasks'].items():
        if ((row.get('chapter_no') in MAIN and row.get('task_type') == 1)
                or (row.get('chapter_no') in EXTRA and row.get('task_type') == 2)):
            late.add(number)
            for parent in row.get('pre_task', ()):
                reverse[parent].append(number)
    return frozenset(late), {n: tuple(sorted(v)) for n, v in reverse.items()}


def index(tw):
    return story_engine._cached(tw, 'p9_chapters', True, lambda: _index(tw))


def is_task(tw, number):
    if not positive(number):
        return False
    row = tw.rows['tasks'].get(number)
    return bool(row and (row.get('task_type') == 2 and row.get('chapter_no') in EXTRA
                         or row.get('task_type') == 7 and number in yiwen.chapters(tw)))


def _open(row, done, school, level):
    if (row.get('open_level', 1) > min(129, level) or row['no'] in done
            or row.get('school_no') and school not in row['school_no']):
        return False
    needed = row.get('pre_task', ())
    if needed and len(done.intersection(needed)) < row.get('pre_task_num', 1):
        return False
    previous = row.get('pre_finish_task_list')
    return not previous or not done.isdisjoint(previous)


def _choices(tw, row):
    return {n for branch in story_engine.valid_debate_branches(tw, row.get('ques_argue_no'))
            for n in branch}


def successors(tw, row, done, school, level, chosen=()):
    """Resolve an explicit debate before considering a reverse edge.

    TW has nonreciprocal forward edges (42088 -> 23217) so post_task is
    authoritative whenever present. A valid chosen edge must also belong to
    this question. Never silently take the other alternative on failure.
    """
    number = row['no']
    done = set(done)
    if number not in done:
        return ()
    branches = _choices(tw, row)
    if chosen or branches:
        if (not chosen or any(not positive(n) for n in chosen)
                or tuple(chosen) not in story_engine.valid_debate_branches(tw, row.get('ques_argue_no'))):
            return ()
        edges = chosen
    else:
        edges = row.get('post_task') or index(tw)[1].get(number, ())
    result = []
    for n in edges:
        child = tw.rows['tasks'].get(n)
        if child is None or child.get('task_type') != row.get('task_type'):
            continue
        if row.get('task_type') == 7:
            if not yiwen.chapters(tw).get(n) or yiwen.chapters(tw)[n] != yiwen.chapters(tw).get(number):
                continue
        elif n not in index(tw)[0]:
            continue
        elif row.get('task_type') == 2 and child.get('chapter_no') != row.get('chapter_no'):
            continue
        if _open(child, done, school, level):
            result.append(n)
    # SERVER_DRAFT_POLICY: keep the main strand tracked alongside the
    # independent instance objective (23412 -> 23414 and 23413/2085).
    if row.get('task_type') == 1:
        result.sort(key=lambda n: bool(tw.get('tasks', n).get('instance_id')))
    return tuple(result)


def main_frontier(tw, done, school, level):
    """Resume a late main chain at its frontier, never an unchosen sibling."""
    if not done.intersection(index(tw)[0]):
        return None
    rows = tw.rows['tasks']
    last = [n for n in done if n in index(tw)[0] and rows[n]['chapter_no'] in MAIN
            and not rows[n].get('instance_id')]
    if not last:
        return None
    options = []
    for n in sorted(last):
        row = rows[n]
        if not done.isdisjoint(row.get('post_task', ())) or not done.isdisjoint(_choices(tw, row)):
            continue
        options.extend(successors(tw, row, done, school, level))
    return [n for n in dict.fromkeys(options) if not rows[n].get('instance_id')]


def instance_objectives(tw, number, done):
    """Both 25272 (2090) and 23413 (2085) have an independent instance_id."""
    return tuple(n for n in index(tw)[1].get(number, ())
                 if n not in done and tw.get('tasks', n).get('instance_id'))


def _role_segments(tw):
    """Map tasks between two listed steps to the same role (e.g. 88022/23)."""
    rows = tw.rows['tasks']
    segments = {}
    owners = {}
    for role, config in fenxi.roles(tw).items():
        for part in config['chapter_id_order']:
            order = fenxi.chapters(tw)[part]['chapter_task_order']
            members = set(order)
            for n in order:
                parents = rows[n].get('pre_task', ())
                while (len(parents) == 1 and parents[0] not in members
                       and parents[0] not in fenxi.tasks(tw)
                       and rows[parents[0]].get('chapter_no') == fenxi.FENXI_CHAPTER):
                    members.add(parents[0])
                    parents = rows[parents[0]].get('pre_task', ())
            start = order[0]
            while len(rows[start].get('pre_task', ())) == 1 and rows[start]['pre_task'][0] in members:
                start = rows[start]['pre_task'][0]
            segments[part] = start, frozenset(members)
            for n in members:
                owners[n] = role
    return segments, owners


def role_segments(tw):
    return story_engine._cached(tw, 'p9_roles', True, lambda: _role_segments(tw))


def _role_cursor(tw, npc, done, pending=()):
    """Walk one role's chosen path. Skipped alternatives are never marked done."""
    segments, _ = role_segments(tw)
    completed = []
    for part in fenxi.roles(tw)[npc]['chapter_id_order']:
        need = fenxi.chapters(tw)[part].get('chapter_unlock_task')
        if need and need not in done:
            return part, 0, completed
        number, members = segments[part]
        seen = set()
        while number in members:
            if number not in done:
                return part, number, completed
            if number in seen:
                raise FieldError((fenxi.ROOT,), 'cyclic_chapter')
            seen.add(number)
            row = tw.get('tasks', number)
            choices = _choices(tw, row)
            if choices:
                # Some choices are successive steps (92143 -> 92144).
                options = choices.intersection(done) or choices.intersection(pending)
                if not options:
                    return part, 0, completed
                number = min(options, key=fenxi.chapters(tw)[part]['chapter_task_order'].index)
            else:
                edges = row.get('post_task') or index(tw)[1].get(number, ())
                number = next((v for v in edges if v in members), 0)
        completed.append(part)
    return completed[-1], 0, completed


def _active(tasks):
    return {item['No']: tid for tid, item in tasks.items()
            if tid not in (CURRENT, yiwen.REWARDS)}


def refresh_roles(state, tw, *, pending=()):
    """Synchronize the P7 role selector and the actual task instances."""
    root = fenxi.ensure(state, tw)
    done = set(state[DONE])
    active = set(_active(state[TASKS])).union(pending)
    events = []
    for npc, line in root['story_bag'].items():
        if line['state'] != fenxi.STATE_UNLOCK:
            continue
        part, number, completed = _role_cursor(tw, npc, done, active)
        for key in completed:
            if key not in line['finished_chapters']:
                events.append(dict(event=fenxi.FENXI_FINISH_CHAPTER, errcode=fenxi.ERR_OK,
                                   finished_chapter=key, finished_npc=npc, npc_id=npc))
        if number and not line['cur_task']:
            need = fenxi.chapters(tw)[part].get('chapter_unlock_task')
            if need:
                events.append(dict(event=fenxi.FENXI_CAN_UNLOCK_STORY, errcode=fenxi.ERR_OK,
                                   unlock_task=need, npc_id=npc, chapter_id=part, cur_task=number))
        line.update(cur_chapter=part, cur_task=number, finished_chapters=completed)
        if len(completed) == len(fenxi.roles(tw)[npc]['chapter_id_order']):
            line['state'] = fenxi.STATE_FINISH
            events.append(dict(event=fenxi.FENXI_FINISH_LINE, errcode=fenxi.ERR_OK,
                               finished_npc=npc, npc_id=npc))
    if events and all(v['state'] == fenxi.STATE_FINISH for v in root['story_bag'].values()):
        events.append(dict(event=fenxi.FENXI_FINISH, errcode=fenxi.ERR_OK))
    return events


def _start(state, tw, number, *, track=True):
    from . import chapter
    tasks = state[TASKS]
    tid = _active(tasks).get(number)
    if tid is not None:
        if track:
            tasks[CURRENT] = tid
        return tid
    row = tw.get('tasks', number)
    if not _open(row, set(state[DONE]), state['base']['school'], state['base']['level']):
        return None
    tracked = tasks.get(CURRENT)
    tid = chapter._start(tasks, number)
    if not track and tracked:
        tasks[CURRENT] = tracked
    chapter._refresh_material_progress(state, tw, tid)
    return tid


def resume_role(state, tw):
    """Select an unlocked line through the existing rpc_fenxi_change_story_line."""
    root = state[fenxi.ROOT]
    line = root['story_bag'].get(root['selected_npc'])
    if not line or line['state'] != fenxi.STATE_UNLOCK:
        return None
    refresh_roles(state, tw)
    number = line['cur_task']
    if not number:
        return None
    return _start(state, tw, number)


def entries(state, tw):
    """Independent Lv89 starts, gated by the actual chapter table and task rows."""
    starts = {}
    done = set(state[DONE])
    active = _active(state[TASKS])
    base = state['base']
    for row in tw.rows['chapter_task_end_no'].values():
        n = row.get('task_start')
        task = tw.rows['tasks'].get(n)
        if (task and task.get('chapter_no') in EXTRA and task.get('task_type') == 2
                and n not in active and row['task_finish'] not in done
                and _open(task, done, base['school'], base['level'])):
            starts[task['chapter_no']] = n
    return starts


def start_available(state, tw):
    """SERVER_DRAFT_POLICY: offer independent side chapters without stealing tracking."""
    from . import chapter
    created = []
    for section, number in sorted(entries(state, tw).items()):
        if section == fenxi.FENXI_CHAPTER:
            # The role panel starts tasks for the chosen NPC. A P7 character
            # may already have selected the player line before reaching Lv89.
            root = fenxi.ensure(state, tw)
            if root['selected_npc'] != fenxi.FENXI_LINE_PLAYER:
                continue
            tid = resume_role(state, tw)
        else:
            tid = chapter._offer(state[TASKS], number)
        if tid:
            created.append((tid, number))
    return created


def after_finish(state, tw, number, chosen):
    """Called after the task has been removed and DONE updated in the same write."""
    row = tw.get('tasks', number)
    base = state['base']
    following = successors(tw, row, state[DONE], base['school'], base['level'], chosen)
    if _choices(tw, row) and not following:
        raise FieldError((TASKS,), 'debate_branch')
    if row.get('chapter_no') != fenxi.FENXI_CHAPTER:
        # 88372 has six independent children. 88460 requires six distinct
        # completions, including only one of the 88451 debate alternatives.
        for pos, n in enumerate(following):
            _start(state, tw, n, track=not pos)
        return []
    npc = role_segments(tw)[1].get(number)
    root = fenxi.ensure(state, tw)
    line = root['story_bag'].get(npc)
    if (not line or line['state'] != fenxi.STATE_UNLOCK
            or line['cur_task'] != number or root['selected_npc'] != npc):
        raise FieldError((fenxi.ROOT,), 'wrong_role')
    line['finished_tasks'].append(number)
    events = refresh_roles(state, tw, pending=following)
    for key, other in root['story_bag'].items():
        if (other['state'] == fenxi.STATE_CAN_UNLOCK
                and fenxi.roles(tw)[key].get('npc_unlock_task') == number):
            events.append(dict(event=fenxi.FENXI_CAN_UNLOCK_NPC, errcode=fenxi.ERR_OK,
                               unlock_npc=key, npc_id=key, unlock_task=number))
    if line['cur_task']:
        _start(state, tw, line['cur_task'])
    return events


def reward_row(tw, row):
    """Do not pay the same 51070 at task retirement and again at the Yiwen button."""
    reward = row.get('reward_table_no')
    if not reward:
        return row
    branch = yiwen.chapters(tw).get(row['no'])
    if branch:
        config = tw.get('branch_task_data', branch)
        if row['no'] in config['finish_quest'] and reward == config['reward_id']:
            return {k: v for k, v in row.items() if k != 'reward_table_no'}
    # SERVER_DRAFT_POLICY: 47 chapter 57 rows reference 350112, absent from
    # rewards (HD/bin_table/index9#0), rewards_switch and rewards_old.
    # Grant only the separately declared fields. The caller logs this gap.
    if (row.get('chapter_no') == fenxi.FENXI_CHAPTER and reward == 350112
            and reward not in tw.rows['rewards']):
        return {k: v for k, v in row.items() if k != 'reward_table_no'}
    return row


def _validate_role_paths(data, tw, done, active):
    """Reject abandoned alternatives and jumps, including cross-role skips."""
    segments, actors = role_segments(tw)
    root = data.get(fenxi.ROOT, {})
    for npc, role in fenxi.roles(tw).items():
        history = {n for n in done if actors.get(n) == npc}
        current = {n for n in active if actors.get(n) == npc}
        if not history and not current:
            continue
        line = root.get('story_bag', {}).get(npc, {})
        if (line.get('state') not in (fenxi.STATE_UNLOCK, fenxi.STATE_FINISH)
                or history != set(line.get('finished_tasks', ()))
                or len(current) > 1 or current and line.get('cur_task') not in current):
            raise FieldError((fenxi.ROOT,), 'invalid_history')
        part, task, complete = _role_cursor(tw, npc, done, active)
        if (part != line.get('cur_chapter') or task != line.get('cur_task')
                or complete != line.get('finished_chapters')):
            raise FieldError((fenxi.ROOT,), 'invalid_cursor')
        for key in role['chapter_id_order']:
            if key not in complete and key != part and not history.isdisjoint(segments[key][1]):
                raise FieldError((fenxi.ROOT,), 'skipped_chapter')


def story_view(data, tw):
    """Validate late side quests separately; keep legacy prefix verification intact."""
    tasks, history = data[TASKS], data[DONE]
    done = {n for n in history if is_task(tw, n)}
    active = {}
    seen = set()
    level = data['base']['level']
    for tid, item in tasks.items():
        if tid in (CURRENT, yiwen.REWARDS) or not is_task(tw, item.get('No')):
            continue
        n = item['No']
        if (not INSTANCE_ID.fullmatch(tid) or item.get('ID') != tid or n in history or n in seen
                or item.get('state') not in (2, 3)
                or tasks.get(CURRENT) == tid and item.get('state') != 3):
            raise FieldError((TASKS,), 'invalid_offer')
        row = tw.get('tasks', n)
        rules.validate(tw, item, row)
        if rules.AFTER_TASKS in item and (not item.get(rules.DEBATE)
                or tuple(item[rules.AFTER_TASKS]) not in
                story_engine.valid_debate_branches(tw, row.get('ques_argue_no'))):
            raise FieldError((TASKS,), 'debate_branch')
        active[tid] = n
        seen.add(n)
    if not done and not active and yiwen.REWARDS not in tasks:
        return data
    actual = set(history)
    all_ids = done | seen
    for n in all_ids:
        row = tw.get('tasks', n)
        if (n in done and history[n] is not True or level < row.get('open_level', 1)
                or len(actual.intersection(row.get('pre_task', ()))) <
                row.get('pre_task_num', int(bool(row.get('pre_task'))))):
            raise FieldError((DONE,), 'invalid_history')
        branch = yiwen.chapters(tw).get(n)
        if branch and not yiwen.available(tw, branch, level, actual):
            raise FieldError((DONE,), 'unavailable_yiwen')
        if row.get('chapter_no') == fenxi.FENXI_CHAPTER and n not in role_segments(tw)[1]:
            raise FieldError((DONE,), 'invalid_history')
        taken = _choices(tw, row) & all_ids
        if len(taken) > 1 and not any(taken - {a} <= set(tw.get('tasks', a).get('post_task', ()))
                                      for a in taken):
            raise FieldError((DONE,), 'debate_branch')
    if any(tw.get('tasks', n).get('chapter_no') == fenxi.FENXI_CHAPTER for n in all_ids):
        _validate_role_paths(data, tw, done, seen)
    for n, paid in tasks.get(yiwen.REWARDS, {}).items():
        if (paid is not True or not yiwen.available(tw, n, level, actual)
                or not yiwen.ready(tw, n, actual)):
            raise FieldError((TASKS,), 'invalid_yiwen_reward')
    return {**data, DONE: {n: flag for n, flag in history.items() if n not in done},
            TASKS: {tid: v for tid, v in tasks.items() if tid != yiwen.REWARDS
                    and tid not in active and not (tid == CURRENT and v in active)}}
