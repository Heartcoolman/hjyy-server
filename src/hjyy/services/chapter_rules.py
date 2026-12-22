"""Deterministic TW story selection and checks. See docs/tw_chapter.md."""
import math

from hjyy.sync.live import FieldError
from . import equipment
from .tables import TableError, positive, position

START, NEXT, END, SHIP = 15229, 15251, 15250, 74
ENTERED = 'finish_enter_trap'
DESTINATION = 'finish_target_position'
EVENT = 'finish_task_event'
CUTSCENE = 'finish_animation'
LETTER = 'finish_open_letter'
DIALOG = 'finish_dialog'
KILLS = 'kill_special_monsters_num'
NORMAL = 'normal_monsters_num'
# npc_manager.py:20,405–423. The interaction check uses squared 3D distance.
NPC_RADIUS = 5
REQUESTS = {'finish_task_position': DESTINATION, 'try_finish_task_event': EVENT,
            'finish_task_animation': CUTSCENE, 'finish_npc_dialog': DIALOG,
            'finish_task_open_letter': LETTER}
# common/consts/task_const.py:14–63.
REQUIRED = {ENTERED: 24, DESTINATION: 26, EVENT: 20, CUTSCENE: 32, DIALOG: 10,
            KILLS: 7, NORMAL: 6, LETTER: 50}


def route(tw, school):
    """Validate both edges of each school branch and stop at the chapter boundary."""
    entry = tw.rows['xinshou_info'].get(school)
    if not entry:
        # Manual two-trap trials predate school-dependent progression.
        return (START, NEXT)
    start, end = entry['task_start'], entry['task_finish']
    if ((start, end) != (START, END) or tw.get('chapter_task_end_no', end)['task_start'] != start
            or entry['school'] != school):
        raise TableError('xinshou_info', school, reason='chapter_bounds')
    chain, number = [], start
    while True:
        row = tw.get('tasks', number)
        if (row['no'] != number or number in chain or row.get('parallel_universes') != SHIP
                or row.get('chapter_no') != 1 or row.get('task_type') != 1
                or school not in row.get('school_no', (school,))
                or (chain and chain[-1] not in row.get('pre_task', ()))
                or (not chain and row.get('pre_task'))):
            raise TableError('tasks', number, reason='invalid_story_link')
        chain.append(number)
        if number == end:
            return tuple(chain)
        options = [n for n in row.get('post_task', ()) if school in
                   tw.get('tasks', n).get('school_no', (school,))]
        if len(options) != 1:
            raise TableError('tasks', number, reason='ambiguous_story_branch')
        number = options[0]


def school_landing(tw, school):
    """Use the next main task's fetch point without accepting that task."""
    options = [n for n in tw.get('tasks', END).get('post_task', ())
               if school in tw.get('tasks', n).get('school_no', ())]
    if len(options) != 1 or school not in tw.rows['xinshou_info']:
        raise TableError('tasks', END, reason='ambiguous_school_exit')
    number, = options
    task = tw.get('tasks', number)
    scene, xyz = task.get('fetch_space_no'), task.get('fetch_space_position')
    if (task.get('no') != number or task.get('pre_task') != (END,)
            or task.get('task_type') != 1 or task.get('school_no') != (school,)
            or not positive(scene) or scene in (19, SHIP) or not position(xyz)):
        raise TableError('tasks', number, reason='invalid_school_exit')
    return scene, xyz


def quotas(row, field=KILLS):
    name = 'kill_special_monsters_no' if field == KILLS else 'normal_monsters_no'
    return dict(zip(row.get(name, ()), row.get(field, ()), strict=True))


def requirements(tw, row):
    if row.get('letter_no'):
        # StateOpenLetter:40–61 and TaskLetter:235–240. Only ordinary letters
        # are supported. The hawk branch uses a different client panel.
        number = row['letter_no']
        letter = tw.get('task_letters', number)
        kind = letter.get('type', 1)
        if (row.get('hawk') or letter.get('no') != number
                or tw.get('task_letters_template', kind).get('type_no') != kind):
            raise TableError('task_letters', number, reason='unsupported_letter')
        yield LETTER
    if row.get('target_trap'):
        yield ENTERED
    if row.get('target_position'):
        yield DESTINATION
    if row.get('event_npc_no'):
        yield EVENT
    for key in (KILLS, NORMAL):
        if row.get(key):
            yield key
    # TaskService:1146–1161 and NpcTalk:819–843 also report the monologue
    # after opening a letter. A trap slide is a separate type of dialog.
    if row.get('finish_npc_no') or row.get('letter_no'):
        dialog = tw.rows['finish_task_dialogs'].get(row['no'])
        if dialog and dialog.get('type') == 2:
            yield DIALOG
    if 1 in row.get('animation_type', ()):
        yield CUTSCENE


def missing(tw, row, item):
    for key in requirements(tw, row):
        if key in (KILLS, NORMAL):
            if any(item.get(key, {}).get(no, 0) < count for no, count in quotas(row, key).items()):
                yield key
        elif not item.get(key):
            yield key


def validate(tw, item, row):
    fields = set(item) - {'No', 'ID', 'state'}
    objectives = tuple(requirements(tw, row))
    if (not fields <= set(objectives) or fields and item['state'] != 3
            or any(item[k] is not True for k in fields - {EVENT, KILLS, NORMAL})
            or EVENT in fields and item[EVENT] != 1):
        raise FieldError(('tasks_data',), 'invalid_objective')
    # StateNavigate:363,405,656,776. Island saves resume after the letter
    # or the trap, never with only the following objective marked complete.
    if row.get('parallel_universes') == 23 and fields != set(objectives[:len(fields)]):
        raise FieldError(('tasks_data',), 'out_of_order_objective')
    for field in fields & {KILLS, NORMAL}:
        target = quotas(row, field)
        if any(n not in target or not 0 < done <= target[n] for n, done in item[field].items()):
            raise FieldError(('tasks_data',), 'invalid_kill_count')


def destination(tw, row, key):
    """Only use coordinates from the exact active row or its linked table."""
    if key == ENTERED:
        trap = tw.get(f"spaces.s{row['trap_space_no']}.trap", row['target_trap'])
        return trap['position'], row['trap_space_no']
    if key == DESTINATION:
        return row['target_position'], row['target_space']
    if key == EVENT:
        no = row['event_npc_no']
        if no == row.get('need_event_no') and tw.get('npcs', no)['npc_id'] == no:
            return row['event_npc_pos'], row['event_npc_world']
    if key == DIALOG and row.get('finish_npc_no'):
        scene = row['task_npc_world']
        hits = [v['position'] for v in tw.rows[f'spaces.s{scene}.npc'].values()
                if v.get('npc_no') == row['finish_npc_no']]
        if len(hits) == 1:
            return hits[0], scene
    raise TableError('tasks', row['no'], reason='no_unambiguous_location')


def in_range(tw, row, key, scene, xyz):
    target, space = destination(tw, row, key)
    radius = NPC_RADIUS if key in (EVENT, DIALOG) else tw.get('npc_navigate', 1)['find_npc_radius']
    return scene == space and position(target) and math.dist(xyz, target) <= radius


def award(state, world, row):
    """Caller owns a detached transaction. Never mark completion before all grants succeed."""
    tw, base = world.tw, state['base']
    if 'gold' in row:
        base['gold'] = base.get('gold', 0) + row['gold']
    if 'exp' in row:
        tw.grant_exp(base, row['exp'])
    for number, amount in zip(row.get('reward_stuffs_no', ()), row.get('reward_stuffs_num', ()),
                              strict=True):
        world.normal_items.grant(state, number, amount)
    if 'reward_stuff_by_school_no' in row:
        i = base['school'] - 1
        for no, qty in zip(row['reward_stuff_by_school_no'][i],
                           row['reward_stuff_by_school_num'][i], strict=True):
            if not positive(qty) or no not in tw.rows['equips']:
                raise TableError('tasks', row['no'], reason='invalid_school_grant')
            for _ in range(qty):
                equipment.grant(state, tw, no)
    if 'reward_table_no' in row:
        key = row['reward_table_no']
        reward = tw.get('rewards', key)
        if (key != 112094 or reward['id'] != key or reward['is_random'] or reward['extra_reward_list']
                or reward['reward_level_limit'] or reward['fixed_stuff'] != ((3391049, 1, 1),)):
            raise TableError('rewards', key, reason='unsupported_reward')
        for no, amount, _ in reward['fixed_stuff']:
            world.normal_items.grant(state, no, amount)
