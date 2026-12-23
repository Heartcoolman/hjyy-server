"""TW 沧海 opening. Validate server-side task data before chapter_rules.award."""
from collections.abc import Mapping

from .chapter_rules import END as PROLOGUE
from .tables import TableError, positive, position

SCHOOL, SCENE = 6, 23
TALK, GUARD = 15404, 15227
START, FIGHT, END = 15400, 15405, 15410

# LocalNpcManager on scene 23 owns these template NPCs. A dialog notice is
# accepted only while one of its tasks is active or after that task finishes.
LOCAL_DIALOGS = {GUARD: (TALK,), 15228: (15406, 15407), 15229: (15408, 15410)}

# Only presentation fields can vary independently of the reviewed conditions.
_DISPLAY = {'defined_show_type', 'scene_name', 'task_name', 'task_desc_str', 'task_target_str',
            'task_change_weather', 'play_music'}
_SHARED = dict(task_type=1, task_level=1, open_level=1, school_no=(SCHOOL,), parallel_universes=SCENE,
               change_weather_space_no=(SCENE,), skip=1, init_cancel=1, invalid_deal=2, exp=70, gold=1700)
_TARGETS = {
    START: dict(animation_no=(START,), animation_type=(1,), fetch_space_no=SCENE,
                fetch_space_position=position),
    15401: dict(event_npc_no=515104, need_event_no=515104, event_npc_world=SCENE,
                event_npc_type=1, event_npc_time=300.0, event_npc_yaw=1.5505, event_npc_pos=position),
    15402: dict(letter_no=259),
    15403: dict(trap_space_no=SCENE, target_trap=1, trap_necessary=1, trap_type=2, trap_state=0,
                target_position=position, target_space=SCENE, auto_go=1),
    15404: dict(task_npc_world=SCENE, finish_npc_no=15227),
    FIGHT: dict(special_monsters_world=SCENE, create_monster_level_mode=1, special_monsters_type=(1,),
                special_monsters_no=((24050,),), special_monsters_num=((1,),),
                special_monsters_live_time=(600,), special_monsters_pos=((position,),),
                special_monsters_yaw=((0.2867,),), kill_special_monsters_no=(24050,),
                kill_special_monsters_num=(1,)),
    15406: dict(task_npc_world=SCENE, finish_npc_no=15228),
    15407: dict(task_npc_world=SCENE, finish_npc_no=15228),
    15408: dict(trap_space_no=SCENE, target_trap=4, trap_necessary=1, trap_type=1, trap_state=0,
                auto_go=1, task_npc_world=SCENE, finish_npc_no=15229),
    15409: dict(event_npc_no=515105, need_event_no=515105, event_npc_world=SCENE,
                event_npc_type=1, event_npc_time=300.0, event_npc_yaw=1.5505, event_npc_pos=position),
    15410: dict(task_npc_world=SCENE, finish_npc_no=15229, animation_no=(15408,),
                animation_type=(1,), reward_stuffs_no=(830600,), reward_stuffs_num=(1,)),
}
_GEAR = {15401: (101601, 1), FIGHT: (105601, 5), 15409: (104601, 4)}
_GEAR_KEYS = {'reward_stuff_by_school_no', 'reward_stuff_by_school_num'}
_STUFFS = {15410: (830600, 8, 2, 99)}  # no, type, subtype, wraplimit
_DIALOGS = (('pre_task_dialogs', 1, (15401,)),
            ('finish_task_dialogs', 2, (15402, 15404, 15406, 15407, 15408, 15410)),
            ('slide_task_dialogs', 3, (15403,)))
# 15406 is the argument between 颜笙 and 苏慕晚, without the narrator.
_DIALOG_SPEAKERS = {15406: {15227, 15228}}


def _matches(value, expected):
    """Preserve the typed export, including nested counts (True must not match 1)."""
    if expected is position:
        return position(value)
    if type(value) is not type(expected):
        return False
    if type(value) is tuple:
        return len(value) == len(expected) and all(_matches(a, b) for a, b in zip(value, expected))
    return value == expected


def _link(tw, number):
    if type(number) is not int or not START <= number <= END:
        raise TableError('tasks', reason='outside_island_story')
    row = tw.get('tasks', number)
    previous = PROLOGUE if number == START else number - 1
    if (not isinstance(row, Mapping) or not _matches(row.get('no'), number)
            or not _matches(row.get('pre_task'), (previous,))
            or not _matches(row.get('post_task'), (number + 1,))
            or not all(_matches(row.get(k), v) for k, v in _SHARED.items())):
        raise TableError('tasks', number, reason='invalid_island_link')
    return row


def route(tw, school):
    """Only follow the prologue's branches and these island links. No table scans."""
    if type(school) is not int or school != SCHOOL:
        return ()
    entry, end = tw.get('xinshou_info', school), tw.get('tasks', PROLOGUE)
    choices = end.get('post_task')
    if (entry.get('school') != school or entry.get('task_finish') != PROLOGUE
            or end.get('no') != PROLOGUE or type(choices) is not tuple or not all(map(positive, choices))):
        raise TableError('tasks', PROLOGUE, reason='invalid_island_branch')
    candidates = []
    for no in choices:
        schools = tw.get('tasks', no).get('school_no')
        if type(schools) is not tuple or not all(map(positive, schools)):
            raise TableError('tasks', no, 'school_no', 'invalid_school')
        if school in schools:
            candidates.append(no)
    if candidates != [START]:
        raise TableError('tasks', PROLOGUE, reason='ambiguous_island_branch')
    chain, number = [], START
    while number <= END:
        row = _link(tw, number)
        chain.append(number)
        number, = row['post_task']
    return tuple(chain)


def _gear(tw, row):
    expected, slot = _GEAR[row['no']]
    items = row.get('reward_stuff_by_school_no')
    if (type(items) is not tuple or len(items) != SCHOOL or items[SCHOOL - 1] != (expected,)
            or not _matches(row.get('reward_stuff_by_school_num'), ((1,),) * SCHOOL)):
        return False
    for school, group in enumerate(items, 1):
        if type(group) is not tuple or len(group) != 1 or not positive(group[0]):
            return False
        template = tw.get('equips', group[0])
        fields = dict(id=group[0], type=1, subtype=slot, school_require=school,
                      level_require=1, wraplimit=1, bind_type=2)
        if not all(_matches(template.get(k), v) for k, v in fields.items()):
            return False
    return True


def _dialogs(tw, number, row):
    for table, kind, expected in _DIALOGS:
        if number not in expected:
            if number in tw.rows[table]:
                return False
            continue
        dialog = tw.get(table, number)
        pages = dialog.get('talk_content')
        speakers = _DIALOG_SPEAKERS.get(number, {0, row.get('finish_npc_no', 0)})
        if (dialog.get('id') != number or dialog.get('task_no') != number
                or not _matches(dialog.get('type'), kind) or type(pages) is not tuple
                or (kind == 3 and not _matches(dialog.get('slide'), 1))
                or not all(isinstance(p, Mapping) and type(p.get('npc_no')) is int for p in pages)
                or {p['npc_no'] for p in pages} != speakers):
            return False
    return True


def _npc_point(tw, serial, npc_no):
    point = tw.get('spaces.s23.npc', serial)
    return (point.get('serial_id') == serial and point.get('npc_no') == npc_no
            and point.get('is_loaded') == 1 and position(point.get('position')))


def _npc(tw, npc_no, shown, first, second):
    npc = tw.get('npcs', npc_no)
    return (npc.get('npc_id') == npc_no and npc.get('npc_show') == shown
            and npc.get('chang_task_1') == (first,) and npc.get('chang_task_2') == (second,)
            and npc_no not in tw.rows['local_npc_with_task'])


def _npc_list(tw, table, number, expected):
    return tw.get(table, number).get('npc_list') == expected


def _references(tw, number, row):
    if number in (START, 15401):
        event = tw.get('tasks', 15401)
        return (tw.get('tasks', START).get('fetch_space_position') == event.get('event_npc_pos')
                and tw.get('npcs', event.get('event_npc_no')).get('npc_id') == event.get('need_event_no'))
    if number == 15402:
        letter = tw.get('task_letters', row['letter_no'])
        return (letter.get('no') == row['letter_no'] and letter.get('type') == 3
                and tw.get('task_letters_template', letter['type']).get('type_no') == letter['type'])
    if number == 15403:
        trap = tw.get('spaces.s23.trap', row['target_trap'])
        return (trap.get('serial_id') == row['target_trap'] and position(trap.get('position'))
                and trap['position'] != row['target_position']
                and _matches(trap.get('radius'), 5.0) and _matches(trap.get('height'), 1.0))
    if number == TALK:
        return (_npc_point(tw, 116, GUARD) and _npc(tw, GUARD, 1, TALK, FIGHT)
                and GUARD in tw.get('task_hide_npcs', TALK)['npc_list']
                and GUARD in tw.get('task_show_npcs', FIGHT)['npc_list'])
    if number == FIGHT:
        point = tw.get('spaces.s23.npc', 116)
        if not _npc_point(tw, 116, GUARD):
            return False
        monster, = row['kill_special_monsters_no']
        return (row['special_monsters_pos'] == ((point['position'],),)
                and tw.get('monsters', monster).get('No') == monster)
    if number in (15406, 15407):
        if not (_npc_point(tw, 117, 15228) and _npc(tw, 15228, 0, FIGHT, 15407)):
            return False
        if number == 15406:
            return _npc_list(tw, 'task_hide_npcs', 15406, (GUARD,))
        return (_npc_list(tw, 'task_hide_npcs', 15407, (15228,))
                and _npc_list(tw, 'task_show_npcs', 15407, (15229,))
                and _npc(tw, 15229, 0, 15407, 15413))
    if number == 15408:
        trap = tw.get('spaces.s23.trap', row['target_trap'])
        return (_npc_point(tw, 118, 15229) and _npc(tw, 15229, 0, 15407, 15413)
                and trap.get('serial_id') == row['target_trap'] and position(trap.get('position'))
                and _matches(trap.get('radius'), 5.0) and _matches(trap.get('height'), 1.0))
    if number == 15409:
        return tw.get('npcs', 515105).get('npc_id') == 515105
    if number == 15410:
        no, kind, subtype, wraplimit = _STUFFS[number]
        template = tw.get('stuff_items', no)
        return (_npc_point(tw, 118, 15229) and _npc(tw, 15229, 0, 15407, 15413)
                and all(_matches(template.get(k), v) for k, v in
                        dict(no=no, type=kind, subtype=subtype, wraplimit=wraplimit).items()))
    raise TableError('tasks', number, reason='unverified_island_stage')


def stage(tw, number):
    """Reject new costs, objectives and payout channels. Return the original row."""
    row = _link(tw, number)
    fields = _TARGETS[number]
    allowed = _DISPLAY | _SHARED.keys() | fields.keys() | {'no', 'pre_task', 'post_task'}
    if number in _GEAR:
        allowed.update(_GEAR_KEYS)
    if (row.keys() - allowed or not all(_matches(row.get(k), v) for k, v in fields.items())
            or (number in _GEAR and not _gear(tw, row))
            or not _dialogs(tw, number, row) or not _references(tw, number, row)):
        raise TableError('tasks', number, reason='unverified_island_stage')
    return row
