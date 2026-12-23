"""TW skill hotbar order and owner-only notices, independent from learned levels."""
from .tables import positive

# function_unlock_service.py:20 and common/errcode.py.
SKILL_NOTICE = 100000
OK, INVALID, LOCKED = 0, 10100, 10101


def rows(tw, school):
    return sorted((slot, row) for (sid, slot), row in tw.rows['skill_panel'].items()
                  if sid == school and row['id'] == (school, slot) and row['school_id'] == sid)


def native(tw, school, no):
    return next((row for _, row in rows(tw, school) if row['default_skill'] == no), None)


def slot_error(tw, base, current, requested, *, restoring=False):
    """SkillForceEquipOp moves existing unlocked martial arts by swapping IDs."""
    if (type(requested) is not list or len(requested) != len(current)
            or not all(type(no) is int for no in requested)):
        return INVALID
    required = 0
    for slot, no in enumerate(requested):
        panel = tw.rows['skill_panel'].get((base['school'], slot))
        if panel is None:
            # Non-panel indices are placeholders and cannot hold a skill.
            if no != 0 or current[slot] != 0:
                return INVALID
            continue
        if not positive(no):
            return INVALID
        if current[slot] == no:
            continue
        if not panel.get('change') or not panel['skill_slot'].startswith('skill_'):
            return INVALID
        skill = tw.get('avatar_skill_base', no)
        if skill.get('school') != base['school'] or skill.get('main_skill'):
            return INVALID
        required = max(required, panel['level'], skill.get('learn_level', 0))
    if sorted(current) != sorted(requested):
        return INVALID
    return LOCKED if not restoring and base['level'] < required else OK


def can_acknowledge(tw, state, key):
    if not positive(key) or state.get('gameplay_opening', {}).get('has_open', {}).get(key):
        return False
    base = state['base']
    if key > SKILL_NOTICE:
        no = key - SKILL_NOTICE
        panel = native(tw, base['school'], no)
        return bool(panel and 0 < panel['level'] <= base['level'] and no in state['skills'])
    rule = tw.rows['gameplay_opening_rule'].get(key)
    if (not rule or rule.get('hide') == 1 or rule.get('start_time') or rule.get('end_time')
            or base['level'] < rule.get('level', 0)):
        return False
    task = rule.get('need_task')
    return not task or bool(state.get('tasks_finish_map', {}).get(task))
