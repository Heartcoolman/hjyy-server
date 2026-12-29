"""TW 63.1.1.79 沧海 opening. Strict contracts derive from the locked export."""
from collections.abc import Mapping

from . import story_engine
from .chapter_rules import END as PROLOGUE
from .tables import TableError, positive, position
from .tw_data import generation_index

SCHOOL, SCENE = 6, 23


def _route(tw):
    entry = tw.get('xinshou_info', SCHOOL)
    end = tw.get('tasks', PROLOGUE)
    choices = end.get('post_task')
    if (entry.get('school') != SCHOOL or entry.get('task_finish') != PROLOGUE
            or end.get('no') != PROLOGUE or type(choices) is not tuple or not all(map(positive, choices))):
        raise TableError('tasks', PROLOGUE, reason='invalid_island_branch')
    candidates = []
    for no in choices:
        schools = tw.get('tasks', no).get('school_no')
        if type(schools) is not tuple or not all(map(positive, schools)):
            raise TableError('tasks', no, 'school_no', 'invalid_school')
        if SCHOOL in schools:
            candidates.append(no)
    if len(candidates) != 1:
        raise TableError('tasks', PROLOGUE, reason='ambiguous_island_branch')
    # Local review boundary: first finish movie with an ordinary item.
    # Its reciprocal successor belongs to the generic main-story graph.
    chain = story_engine.linear_route(tw, candidates[0], PROLOGUE, until=lambda r:
                                      r.get('reward_stuffs_no') and 1 in r.get('animation_type', ()))
    for no in chain:
        row = tw.get('tasks', no)
        if (row.get('task_type') != 1 or row.get('school_no') != (SCHOOL,)
                or row.get('parallel_universes') != SCENE):
            raise TableError('tasks', no, reason='invalid_island_link')
    return chain


def route(tw, school):
    if type(school) is not int or school != SCHOOL:
        return ()
    return generation_index(tw, 'island.route', school, lambda: _route(tw))


def contains(tw, number):
    if type(number) is not int or SCHOOL not in tw.rows.get('xinshou_info', {}):
        return False
    return number in route(tw, SCHOOL)


def _local_dialogs(tw):
    dialogs = {}
    for number in route(tw, SCHOOL):
        npc = tw.get('tasks', number).get('finish_npc_no')
        if npc:
            dialogs[npc] = (*dialogs.get(npc, ()), number)
    return dialogs


def __getattr__(name):
    # imp_npc_dialog has no catalog argument for its two legacy constants.
    if name == 'END':
        return route(story_engine.locked_catalog(), SCHOOL)[-1]
    if name == 'LOCAL_DIALOGS':
        tw = story_engine.locked_catalog()
        return generation_index(tw, 'island.dialogs', SCHOOL, lambda: _local_dialogs(tw))
    raise AttributeError(name)


def _same(value, expected):
    """Preserve typed counts and coordinates: True and 1.0 are not int 1."""
    if value is expected:
        return True
    if isinstance(expected, Mapping):
        return (isinstance(value, Mapping) and value.keys() == expected.keys()
                and all(_same(value[k], v) for k, v in expected.items()))
    if type(value) is not type(expected):
        return False
    if type(value) is tuple:
        return len(value) == len(expected) and all(_same(a, b) for a, b in zip(value, expected))
    return value == expected


def _verify(tw):
    """Follow every reference once per generation, including cross-step NPC changes.

    A debug overlay cannot add a payout, replace a speaker, move a spawn,
    or change a template shared with the adjacent stage.
    """
    locked = story_engine.locked_catalog()
    chain = route(tw, SCHOOL)
    if chain != route(locked, SCHOOL):
        raise TableError('tasks', PROLOGUE, reason='invalid_island_link')

    def check(table, key, *, optional=False):
        expected = locked.rows[table].get(key)
        actual = tw.rows[table].get(key)
        if (expected is None and not optional) or not _same(actual, expected):
            raise TableError(table, key, reason='unverified_island_stage')
        return actual

    for number in chain:
        row = check('tasks', number)
        for table in ('pre_task_dialogs', 'finish_task_dialogs', 'slide_task_dialogs',
                      'task_hide_npcs', 'task_show_npcs', 'task_delete_npcs'):
            check(table, number, optional=True)
        if event := row.get('event_npc_no'):
            if check('npcs', event)['npc_id'] != row.get('need_event_no') or not position(row['event_npc_pos']):
                raise TableError('tasks', number, reason='invalid_island_event')
        if letter := row.get('letter_no'):
            check('task_letters_template', check('task_letters', letter)['type'])
        if trap := row.get('target_trap'):
            check(f"spaces.s{row['trap_space_no']}.trap", trap)
        for monster in row.get('kill_special_monsters_no', ()):
            check('monsters', monster)
        for group in row.get('reward_stuff_by_school_no', ()):
            for no in group:
                check('equips', no)
        for no in row.get('reward_stuffs_no', ()):
            check('stuff_items', no)
    table = f'spaces.s{SCENE}.npc'
    for npc in _local_dialogs(tw):
        check('npcs', npc)
        check('local_npc_with_task', npc, optional=True)
        points = [k for k, v in tw.rows[table].items() if v.get('npc_no') == npc]
        if len(points) != 1 or not position(check(table, points[0])['position']):
            raise TableError(table, npc, reason='invalid_island_npc')


def stage(tw, number):
    if not contains(tw, number):
        raise TableError('tasks', reason='outside_island_story')
    generation_index(tw, 'island.contract', SCHOOL, lambda: _verify(tw))
    return tw.get('tasks', number)
