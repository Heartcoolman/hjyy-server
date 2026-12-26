"""TW 63.1.1.79 天坑现·关中惊梦. server-only draft.

world_common_trigger_info[1008] -> process[1994] -> function[1965]
sets djh_zytk and starts the level-40 scene-21 chain; tasks and
finish_task_dialogs supply its nine objectives, rewards[211045] the payout.
SERVER_DRAFT_POLICY: a temporary talk with no static speaker must stay at
the last authenticated encounter (soldier above, target_position below).
"""
import math

from hjyy.sync.live import INSTANCE_ID, FieldError
from hjyy.sync.p9_jianghu import WORLD
from . import chapter, chapter_rules as rules, story_engine
from .p9_jianghu import Rejected

CHAIN = (87523, 87524, 87531, 87525, 87526, 87527, 87528, 87529, 87530)
TASKS, DONE, CURRENT = chapter.TASKS, chapter.FINISHED, chapter.CURRENT
KEY, SCENE = 'djh_zytk', 21


def _eligible(state, tw):
    base = state['base']
    return (tw.get('tasks', CHAIN[0])['open_level'] <= base['level'] <= 129
            and not base.get('rebirth_level') and state.get('attr', {}).get('HP', 1) > 0)


def _definition(tw, number):
    i = CHAIN.index(number)
    row = tw.get('tasks', number)
    goals = tuple(rules.requirements(tw, row))
    if (row['no'] != number or row.get('task_type') != 1 or row.get('open_level') != 40
            or row.get('pre_task', ()) != CHAIN[max(0, i-1):i] or row.get('post_task', ()) != CHAIN[i+1:i+2]
            or row.get('task_npc_world', row.get('target_space')) != SCENE
            or row.get('reward_table_no') != (211045 if number == CHAIN[-1] else None)
            or goals not in ((rules.DIALOG,), (rules.DESTINATION,))
            or rules.DIALOG in goals and row['finish_npc_no'] not in {
                page.get('npc_no') for page in tw.get('finish_task_dialogs', number)['talk_content']}):
        raise FieldError((TASKS,), 'unverified_world_task')
    return row, goals[0]


def offer(data, tw, seen, number):
    if (number != CHAIN[0] or seen.scene != SCENE or not _eligible(data, tw)
            or data.get(WORLD, {}).get('attr', {}).get(KEY) != 1
            or set(data[DONE]).intersection(CHAIN)
            or any(entry.get('No') in CHAIN for _, entry in chapter.instances(data[TASKS]))):
        raise Rejected('invalid_world_guide_entry')
    for step in CHAIN:
        _definition(tw, step)
    tasks = data[TASKS]
    previous = tasks.get(CURRENT)
    chapter._start(tasks, number)
    if previous in tasks:
        tasks[CURRENT] = previous


def story_view(data, tw):
    tasks = data[TASKS]
    active = {k: entry for k, entry in chapter.instances(tasks) if entry.get('No') in CHAIN}
    done = data[DONE].keys() & set(CHAIN)
    flag = data.get(WORLD, {}).get('attr', {}).get(KEY)
    if not active and not done and not flag:
        return data
    if (flag != 1 or done != set(CHAIN[:len(done)]) or len(active) != int(len(done) < len(CHAIN))
            or any(data[DONE][i] is not True for i in done)):
        raise FieldError((TASKS,), 'invalid_world_guide_history')
    for tid, item in active.items():
        if (item.get('No') != CHAIN[len(done)] or item.get('ID') != tid or not INSTANCE_ID.fullmatch(tid)
                or item.get('state') != chapter.DOING or rules.AFTER_TASKS in item):
            raise FieldError((TASKS,), 'invalid_world_guide_instance')
        rules.validate(tw, item, _definition(tw, item['No'])[0])
    world = {**data[WORLD], 'attr': {k: v for k, v in data[WORLD]['attr'].items() if k != KEY}}
    return {**data, WORLD: world,
            TASKS: {k: v for k, v in tasks.items() if k not in active and not (k == CURRENT and v in active)},
            DONE: {k: v for k, v in data[DONE].items() if k not in done}}


def _near(tw, number, scene, xyz):
    row, goal = _definition(tw, number)
    if not story_engine.in_range_generic(tw, row, goal, scene, xyz):
        return False
    if goal == rules.DESTINATION or story_engine.npc_points(tw, scene, row['finish_npc_no']):
        return True
    for previous in reversed(CHAIN[:CHAIN.index(number)]):
        other = tw.get('tasks', previous)
        if other.get('target_position'):
            return math.dist(xyz, other['target_position']) <= rules.NPC_RADIUS
        points = story_engine.npc_points(tw, scene, other.get('finish_npc_no'))
        if points:
            return any(math.dist(xyz, point) <= rules.NPC_RADIUS for point in points)
    return False


def progress(state, tw, scene, xyz, name, tid, cap):
    from .p9_jianghu_adventure import _award
    tasks = state[TASKS]
    item = tasks[tid]
    number = item['No']
    story_view(state, tw)
    if not _eligible(state, tw) or not _near(tw, number, scene, xyz):
        return None
    row, key = _definition(tw, number)
    if name != 'finish_task':
        if rules.REQUESTS.get(name) != key or item.get(key):
            return None
        item[key] = True
        return chapter.MODIFY, (key,), None
    if not item.get(key):
        return None
    _award(state, tw, row, cap)
    state[DONE][number] = True
    previous = tasks.get(CURRENT)
    del tasks[tid]
    if row.get('post_task'):
        chapter._start(tasks, row['post_task'][0])
        if previous in tasks:
            tasks[CURRENT] = previous
    elif previous == tid:
        tasks.pop(CURRENT, None)
    return chapter.DELETE, (), None
