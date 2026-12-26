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
from . import story_engine
from .tables import positive

FETCH_FAILED, REWARD_FAILED, ALREADY_PAID = 123168, 123170, 123171
REWARDS = 'yiwen_reward'


def _condition(tw, rule, done, level):
    if not rule:
        return True
    kind, value = rule
    if kind == 1:
        return value <= level
    dependency = tw.rows['tasks'].get(value)
    return bool(kind == 2 and dependency and dependency.get('open_level', 1) <= level
                and value in done)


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
                and all(n in done for n in first.get('pre_finish_task_list', ())))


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


def ready(tw, number, done):
    row = tw.get('branch_task_data', number)
    return any(n in done and chapters(tw).get(n) == number for n in row['finish_quest'])


def fetch(state, tw, number, *resume):
    from . import chapter
    done = state[chapter.FINISHED]
    level = state['base']['level']
    if not available(tw, number, level, done) or ready(tw, number, done):
        return FETCH_FAILED
    index = chapters(tw)
    tasks = state[chapter.TASKS]
    if any(index.get(v['No']) == number for _, v in chapter.instances(tasks)):
        return FETCH_FAILED
    start = tw.get('branch_task_data', number)['begin_quest']
    if len(resume) > 1 or (resume and not positive(resume[0])):
        return FETCH_FAILED
    target = resume[0] if resume else start
    if index.get(target) != number or target in done:
        return FETCH_FAILED
    row = tw.get('tasks', target)
    if (level < row.get('open_level', 1)
            or target != start and not any(n in done and index.get(n) == number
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
    reward_no = tw.get('branch_task_data', number)['reward_id']
    reward = tw.get('rewards', reward_no)
    # 51070 is both the last task reward and the panel reward. The last task
    # defers this fixed payout to this RPC. reward_show is display data only.
    if (reward.get('is_random') or reward.get('extra_reward_list')
            or any(lo != hi or no not in tw.rows['stuff_items']
                   for no, lo, hi in reward.get('fixed_stuff', ()))):
        return REWARD_FAILED
    chapter_rules.award(state, world, {'reward_table_no': reward_no})
    # SERVER_DRAFT_POLICY: the UI only observes membership, store a bool.
    tasks.setdefault(REWARDS, {})[number] = True
    return chapter.OK
