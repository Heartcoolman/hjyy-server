"""TW 63.1.1.79 天坑现·关中惊梦. server-only draft.

world_common_trigger_info[1008] -> process[1994] -> function[1965]
sets djh_zytk and starts the level-40 scene-21 chain; tasks and
finish_task_dialogs supply objectives, the terminal reward_table_no the payout.
SERVER_DRAFT_POLICY: a temporary talk with no static speaker must stay at
the last authenticated encounter (soldier above, target_position below).
"""
import math

from hjyy.sync.live import INSTANCE_ID, FieldError
from hjyy.sync.p9_jianghu import WORLD
from . import chapter, chapter_rules as rules, story_engine
from .p9_jianghu import Rejected
from .tables import TableError, positive
from .tw_data import generation_index

TASKS, DONE, CURRENT = chapter.TASKS, chapter.FINISHED, chapter.CURRENT
KEY = 'djh_zytk'


def _entry(tw):
    functions = [row for row in tw.rows['world_common_function_info'].values()
                 if row.get('player_attribute') == (KEY,) and row.get('player_attribute_change') == (1,)
                 and positive(row.get('fetch_task_no'))]
    if len(functions) != 1:
        raise TableError('world_common_function_info', reason='ambiguous_world_guide')
    function, = functions
    triggers = [row['trigger'] for row in tw.rows['world_common_process_info'].values()
                if function['id'] in row.get('function', ())]
    if len(triggers) != 1:
        raise TableError('world_common_process_info', reason='ambiguous_world_guide')
    scenes = tw.get('world_common_trigger_info', triggers[0])['scene_in']
    if len(scenes) != 1:
        raise TableError('world_common_trigger_info', triggers[0], reason='ambiguous_world_guide')
    return story_engine.linear_route(tw, function['fetch_task_no']), scenes[0]


def _guide(tw):
    return generation_index(tw, 'jianghu.guide', KEY, lambda: _entry(tw))


def chain(tw):
    return _guide(tw)[0]


def __getattr__(name):
    if name == 'CHAIN':
        return chain(story_engine.locked_catalog())
    raise AttributeError(name)


def _eligible(state, tw):
    base = state['base']
    return (tw.get('tasks', chain(tw)[0])['open_level'] <= base['level'] <= 129
            and not base.get('rebirth_level') and state.get('attr', {}).get('HP', 1) > 0)


def _definition(tw, number):
    steps, scene = _guide(tw)
    row = tw.get('tasks', number)
    goals = tuple(rules.requirements(tw, row))
    reward = row.get('reward_table_no')
    if (number not in steps or row.get('task_type') != 1
            or row.get('open_level') != tw.get('tasks', steps[0])['open_level']
            or row.get('task_npc_world', row.get('target_space')) != scene
            or bool(reward) != (number == steps[-1])
            or reward and tw.get('rewards', reward).get('id') != reward
            or goals not in ((rules.DIALOG,), (rules.DESTINATION,))
            or rules.DIALOG in goals and row['finish_npc_no'] not in {
                page.get('npc_no') for page in tw.get('finish_task_dialogs', number)['talk_content']}):
        raise FieldError((TASKS,), 'unverified_world_task')
    return row, goals[0]


def offer(data, tw, seen, number):
    steps, scene = _guide(tw)
    if (number != steps[0] or seen.scene != scene or not _eligible(data, tw)
            or data.get(WORLD, {}).get('attr', {}).get(KEY) != 1
            or set(data[DONE]).intersection(steps)
            or any(entry.get('No') in steps for _, entry in chapter.instances(data[TASKS]))):
        raise Rejected('invalid_world_guide_entry')
    for step in steps:
        _definition(tw, step)
    tasks = data[TASKS]
    previous = tasks.get(CURRENT)
    chapter._start(tasks, number)
    if previous in tasks:
        tasks[CURRENT] = previous


def story_view(data, tw):
    steps = chain(tw)
    tasks = data[TASKS]
    active = {k: entry for k, entry in chapter.instances(tasks) if entry.get('No') in steps}
    done = data[DONE].keys() & set(steps)
    flag = data.get(WORLD, {}).get('attr', {}).get(KEY)
    if not active and not done and not flag:
        return data
    if (flag != 1 or done != set(steps[:len(done)]) or len(active) != int(len(done) < len(steps))
            or any(data[DONE][i] is not True for i in done)):
        raise FieldError((TASKS,), 'invalid_world_guide_history')
    for tid, item in active.items():
        if (item.get('No') != steps[len(done)] or item.get('ID') != tid or not INSTANCE_ID.fullmatch(tid)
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
    steps = chain(tw)
    for previous in reversed(steps[:steps.index(number)]):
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
