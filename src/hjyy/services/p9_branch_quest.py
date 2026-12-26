"""TW 63.1.1.79 天下逸闻. server-only draft.

gameplay_opening_rule[106] opens the panel. YiwenService (yiwen_service.py
53,112,162,173) walks begin_quest -> post_task / debate, checks any finish_quest,
class1_type_forbiden, class1_type_open and chapter_open (1 level, 2 task).
AnecdoteTaskItem._btn_click_callback:59 sends the *chapter id*, with a task
number only to resume. _init_task_status:105 tests membership in
avatar/tasks.py:194 Tasks.yiwen_reward (CustomMapType, flags 10).
imp_tasks.py:404/409 forwards a single Int. common/errcode.py declares
YIWEN_TASK_FETCH_FAIL, YIWEN_TASK_REWARD_FAIL and YIWEN_TASK_REWARD_HAS_DONE.
"""
from collections.abc import Mapping

from . import story_engine
from .tables import positive

FETCH_FAILED, REWARD_FAILED, ALREADY_PAID = 123168, 123170, 123171
REWARDS = 'yiwen_reward'


def _complete(done, task):
    return done.get(task) is True if isinstance(done, Mapping) else task in done


def _condition(tw, rule, done, level):
    if not rule:
        return True
    kind, value = rule
    if kind == 1:
        return value <= level
    dependency = tw.rows['tasks'].get(value)
    return bool(kind == 2 and dependency and dependency.get('open_level', 1) <= level
                and _complete(done, value))


def available(tw, number, level, done):
    if (not positive(number) or not positive(level)
            or not tw.get('gameplay_opening_rule', 106)['level'] <= level <= 129):
        return False
    row = tw.rows['branch_task_data'].get(number)
    if not row or not _condition(tw, row.get('chapter_open'), done, level):
        return False
    kind = next((r for r in tw.rows['branch_task_type'].values()
                 if (r['class1_type_id'], r['class2_type_id']) ==
                 (row['class1_type_id'], row['class2_type_id'])), None)
    first = tw.rows['tasks'].get(row['begin_quest'])
    return bool(kind and first and not kind.get('class1_type_forbiden')
                and _condition(tw, kind.get('class1_type_open'), done, level)
                and first.get('open_level', 1) <= level
                and all(_complete(done, n) for n in first.get('pre_finish_task_list', ())))


def _chains(tw):
    """Only index reachable, non-forbidden encounters inside the cap."""
    result = {}
    for number, row in tw.rows.get('branch_task_data', {}).items():
        rule = row.get('chapter_open')
        if not available(tw, number, 129, {rule[1]} if rule and rule[0] == 2 else set()):
            continue
        todo = [row['begin_quest']]
        while todo:
            n = todo.pop()
            if n in result:
                continue
            task = tw.rows['tasks'].get(n)
            if (not task or task.get('adventure_task_group') != row.get('encounter_id')
                    or task.get('task_type') != 7 or task.get('open_level', 1) > 129):
                continue
            result[n] = number
            if n in row['finish_quest']:
                continue
            if task.get('post_task'):
                todo.extend(task['post_task'])
            else:
                for branch in story_engine.valid_debate_branches(tw, task.get('ques_argue_no')):
                    todo.extend(branch)
    return result


def chapters(tw):
    return story_engine._cached(tw, 'p9_yiwen', True, lambda: _chains(tw))


def frontier(tw, number, done):
    """YiwenService.get_yiwen_progress:208 stops at the first incomplete step.

    None means a hole, an orphan or incompatible branches. An empty tuple
    means a complete path through finish_quest. Only the next step can resume.
    """
    config = tw.rows['branch_task_data'].get(number) if positive(number) else None
    if not config:
        return None
    index = chapters(tw)
    remaining = {n for n in done if index.get(n) == number}
    options = (config['begin_quest'],)
    while options and all(index.get(n) == number for n in options):
        matched = remaining.intersection(options)
        if not matched:
            return None if remaining else options
        if len(matched) != 1:
            return None
        n = matched.pop()
        if not _complete(done, n):
            return None
        remaining.remove(n)
        if n in config['finish_quest']:
            return None if remaining else ()
        row = tw.get('tasks', n)
        options = row.get('post_task') or tuple(
            child for branch in story_engine.valid_debate_branches(tw, row.get('ques_argue_no'))
            for child in branch)
    return None


def ready(tw, number, done):
    return frontier(tw, number, done) == ()


def _active(tw, tasks, number):
    index = chapters(tw)
    return any(isinstance(item, dict) and index.get(item.get('No')) == number
               for item in tasks.values())


def fetch(state, tw, number, *resume):
    from . import chapter
    done = state[chapter.FINISHED]
    level = state['base']['level']
    if not available(tw, number, level, done):
        return FETCH_FAILED
    tasks = state[chapter.TASKS]
    if number in tasks.get(REWARDS, {}) or _active(tw, tasks, number):
        return FETCH_FAILED
    start = tw.get('branch_task_data', number)['begin_quest']
    if len(resume) > 1 or (resume and (not positive(resume[0]) or resume[0] == start)):
        return FETCH_FAILED
    target = resume[0] if resume else start
    if target not in (frontier(tw, number, done) or ()):
        return FETCH_FAILED
    row = tw.get('tasks', target)
    if (level < row.get('open_level', 1)
            or target != start and not any(_complete(done, n) and chapters(tw).get(n) == number
                                           for n in row.get('pre_task', ()))):
        return FETCH_FAILED
    chapter._start(tasks, target)
    return chapter.OK


def claim(state, world, number):
    """Called inside World.change_locked. Never mark a failed bag grant."""
    from . import chapter, chapter_rules
    tw = world.tw
    done = state[chapter.FINISHED]
    if not available(tw, number, state['base']['level'], done) or not ready(tw, number, done):
        return REWARD_FAILED
    tasks = state[chapter.TASKS]
    if number in tasks.get(REWARDS, {}):
        return ALREADY_PAID
    if _active(tw, tasks, number):
        return REWARD_FAILED
    reward_no = tw.get('branch_task_data', number)['reward_id']
    reward = tw.rows['rewards'].get(reward_no, {})
    # SERVER_DRAFT_POLICY: 14459 and the panel both reference rewards[51070].
    # Defer its single fixed grant to the button. token_type 22 / token_id
    # 65203 has no proven conversion to a balance; never credit 65203 points.
    # The owner route records this separate gap. Do not pay from reward_show.
    gold = reward.get('gold')
    if (reward.get('id') != reward_no or reward.get('is_random') != 0
            or reward.get('extra_reward_list') or reward.get('reward_level_limit')
            or not reward.get('fixed_stuff') or not isinstance(gold, tuple)
            or len(gold) != 2 or not positive(gold[0]) or gold[0] != gold[1]
            or any(not isinstance(stack, tuple) or len(stack) != 3
                   or not all(map(positive, stack)) or stack[1] != stack[2]
                   or stack[0] not in tw.rows['stuff_items']
                   for stack in reward['fixed_stuff'])):
        return REWARD_FAILED
    chapter_rules.award(state, world, {'reward_table_no': reward_no})
    # SERVER_DRAFT_POLICY: the UI only observes membership, store a bool.
    tasks.setdefault(REWARDS, {})[number] = True
    return chapter.OK
