"""TW skill hotbar order and owner-only notices, independent from learned levels."""
from uuid import uuid4

from hjyy.sync.equipment import WORN
from hjyy.sync.p9_equip_deep import iter_items
from hjyy.sync.schema import View

from .movement import movement_delivery
from .tables import positive

# function_unlock_service.py:20 and common/errcode.py.
SKILL_NOTICE = 100000
OK, INVALID, LOCKED = 0, 10100, 10101
# equip_workshop_main._change_to_tab -> gameplay_opening_service:173.
PURIFY = 114


def rows(tw, school):
    return sorted((slot, row) for (sid, slot), row in tw.rows['skill_panel'].items()
                  if sid == school and row['id'] == (school, slot) and row['school_id'] == sid)


def native(tw, school, no):
    return next((row for _, row in rows(tw, school) if row['default_skill'] == no), None)


def prologue_cast(tw, actor, panel):
    """Only the school-specific tutorial buttons bypass the normal level check."""
    entry = tw.rows['xinshou_info'].get(actor.body.school)
    if not entry or actor.body.spaceno not in entry['space_no']:
        return False
    slot = panel['skill_slot']
    button = 'Button_skill_ko' if slot == 'big_skill_1' else 'Button_' + slot
    if button not in entry['unlock_button_list'] or not actor.properties.has_root('tasks_finish_map'):
        return False
    finished = actor.properties.snapshot_root('tasks_finish_map', View.OWNER)
    return (finished.get(entry['unlock_task_no']) is True
            and not finished.get(entry['lock_task_no']))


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


async def purify_hint_locked(world, player):
    """Check the first tab acknowledgement or an older character's first load."""
    props = player.actor.properties
    if not props.has_root('gameplay_opening'):
        return
    opening = props.snapshot_root('gameplay_opening', View.STORE)
    if opening.get('purify_hint_sent') or not opening.get('has_open', {}).get(PURIFY):
        return
    rule = world.tw.get('gameplay_opening_rule', PURIFY)
    if (rule.get('hide') or rule['button_id'] != 'jinglian'
            or props.snapshot_root('base', View.OWNER)['level'] < rule['level']):
        return
    # EquipJinglian._seek_equips:350 only lists eligible *worn* items.
    worn = props.snapshot_root(WORN, View.OWNER)
    if any(world.tw.get('equips', item['No']).get('jinglian_mode')
           for _, item in iter_items(worn)):
        return

    # imp_notice:15 -> gui_service.pop_err_msg, text_msg[152216] = '{0}'.
    # Keep the normal tab acknowledgement even if this delivery fails.
    async with movement_delivery(player.session):
        await player.session.reply('rpc_notice_pop', 152216, ['請先穿戴100級以上的武器或首飾，再進行精煉。'])

    def remember(state):
        state['gameplay_opening']['purify_hint_sent'] = True
        return b'purify_hint'

    receipt = await world.change_locked(player, uuid4().hex, remember)
    await world.app.db.delivered(receipt)
