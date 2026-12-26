"""TW 63.1.1.79 low 宗派, change-school tasks and 兵器库 access. server-only draft.

Evidence read from the supplied TW archive before implementation:
* school_change_service.py:127-154 checks cooldown and force_task, then sends
  fetch_change_school_task() or try_to_get_zongpai_task(). Level and story
  roots come from school_change_data and zongpai_task_base. zongpai_skill_base
  binds a terminal join_task to a school and zongpai_id, not an arbitrary No.
  All join routes specify skill_level=69. text_msg[107197] requires trained
  skills. avatar/skills.py:108 counts eight ALL_WUXUE_SKILLS_SLOT levels.
* skill_zongpai_preview.py:130,164-185 uses the full ID and min(count+1,
  len(zongpai_switch_cost)); token 3 is 铜钱. skill_lingwu_float.py:29,79-121
  uses one book from zongpai_misc.py:13, a single [skill_id], and the book
  level. All 160 shenru rows lack item; there is no sr_effect in this build.
  skill_zongpai_xiulian.py:471-472 sends (skill_id, pill_no). zongpai_consts
  explicitly requires skill 160, rebirth and max skill. There is no legal
  low-tier training roll. Never spend materials on this out-of-scope action.
* avatar/zongpai.py:55-112, avatar/skill_item.py:190,216 and
  common/combat/skill_misc.py:25,60,118,185,236 determine skill effects.
* school_body_change/body_change.py:82,94 and face_service.py:860-908 send
  (school, body, face_info, hair, face, cloth). common/util/face_util.py:116
  packs the version and the same appearance IDs into the face bytes.
  school_body_change.py:139 reads school_can_change[0]. text_msg[107177]
  says to consume exactly one 破立丹 before the client returns to login.
* homeland_armory_service.py:246-266,383-425 checks level, public_home_info
  and gadget subtype. avatar/bingqiku.py:91,189 and bqk_consts.py:66 give
  the attribute keys and school substitution. No home/weapon is fabricated.

SERVER_DRAFT_POLICY: check all eight slots for the quest skill_level. Count
unique decoded skill IDs in now_school_zongpai (only length is read by
avatar/zongpai.require_zongpai:112). Pay bound stacks first. Keep the inactive branch in
last_zongpai_status and reset counts at the TW daily refresh. Reject simultaneous
school quests. A finished join cannot pay out again, even after a round trip.
Only successful school changes complete the change_school marker. Non-core
home construction, undocumented armory prices, high-tier training, rebirth and
all 130+ activities remain closed. No combat or rating multipliers are guessed.
"""
from copy import deepcopy
from datetime import datetime
import json
from zoneinfo import ZoneInfo

from generated.common_pb2 import PropItem
from hjyy.protocol.area_props import assignments
from hjyy.protocol.prop_codec import decode, encode
from hjyy.storage.models import appearance_fields
from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.p9_zongpai import restore
from . import chapter, chapter_rules, day_play, potential, story_engine
from .level_cap import HARD_CAP
from .tables import TableError, positive
from .task_items import NORMAL_BAG, item_entries
from .zongmen_buildings import Refused  # runtime._commit_locked handles this rejection.

# common/errcode.py, common/consts/zongpai_consts.py, skill_lingwu_float:111.
OK, INVALID = 0, 3
LEVEL = 109053
INVALID_ID, INVALID_SCHOOL, DUPLICATE = 107180, 107181, 107182
NOT_JOINED, INVALID_SKILL, INVALID_PILL = 107184, 107185, 107186
OTHER_SCHOOL, SKILL_LEVEL = 107194, 107197
DECIPHERED, NO_ZONGPAI, SKILL_160 = 107199, 107201, 107220
NO_MATERIAL, NO_MONEY = 150425, 150426
NOT_REBIRTH, NOT_MAX_SKILL = 304127, 304128
NOT_SHENRU, IN_BATTLE, UNAVAILABLE = 127535, 127547, 127552
# TW text_msg 115043/115045 distinguish the conversion marker and main prerequisite.
SCHOOL_CD, SCHOOL_REQUIRED, MAIN_REQUIRED = 115042, 115043, 115045
SCHOOL_DOING, NO_TASK, SCHOOL_SPACE = 115046, 115047, 115048
# SERVER_DRAFT_POLICY: generic TW text_msg where no dedicated server code
# was visible. Never reuse tournament-specific 127116/127575 for ordinary play.
SCHOOL_TEAM, SCHOOL_FORBIDDEN, NO_STUFF = 181204, 109013, 105077
B_NO_GADGET, B_NO_HOME, B_BREAK1, B_BREAK2, B_CLOSED = 121316, 121317, 121323, 121324, 121363
ZONG, CHANGE = '[宗派]', '[破而立]'
WUXUE_SLOTS = (1, 2, 3, 4, 6, 7, 11, 12)  # skill_panel_consts.ALL_WUXUE_SKILLS_SLOT


def _require(condition, code, reason):
    if not condition:
        raise Refused(code, reason)


def _eligible(base, minimum):
    level = base.get('level')
    return (positive(level) and minimum <= level <= HARD_CAP
            and not base.get('rebirth_level'))


def _pay(state, costs, missing, *, gold=0):
    """Preflight every stack and the balance before changing either."""
    base, bag = state['base'], state.get(NORMAL_BAG, {})
    _require(type(gold) is int and 0 <= gold <= base.get('gold', 0), NO_MONEY, 'gold')
    due = {}
    for no, qty in costs:
        _require(positive(no) and positive(qty), INVALID, 'price')
        due[no] = due.get(no, 0) + qty
    plan = []
    stacks = sorted(item_entries(bag), key=lambda pair: (
        -pair[1].get('bind', 0), pair[1]['index']))
    for key, stack in stacks:
        no = stack['No']
        if not due.get(no):
            continue
        amount = min(due[no], stack['wrap_count'])
        plan.append((key, amount))
        due[no] -= amount
    _require(not any(due.values()), missing, 'material')
    for key, qty in plan:
        bag[key]['wrap_count'] -= qty
        if not bag[key]['wrap_count']:
            del bag[key]
    if gold:
        base['gold'] -= gold


def _entry(tw, school):
    row = tw.rows['zongpai_task_base'].get(school)
    _require(row and row['school_no'] == str(school), INVALID_SCHOOL, 'school')
    return tw.get('tasks', row['zong_has_none_task'])


def _zong_level(tw, school):
    row = _entry(tw, school)
    return max(row.get('open_level', 0), row.get('task_level', 0), row['skill_level'])


def _trained(state, level):
    skills = state.get('skills', {})
    slots = skills.get('slot', ())
    if len(slots) <= WUXUE_SLOTS[-1]:
        return False
    selected = {slots[i] for i in WUXUE_SLOTS}
    return len(selected) == len(WUXUE_SLOTS) and all(
        positive(sid) and skills.get(sid, {}).get('skill_id') == sid
        and skills[sid].get('_level', 0) >= level for sid in selected)


def _branch(tw, ident):
    row = tw.rows['zongpai_base'].get(ident) if positive(ident) else None
    _require(row, INVALID_ID, 'branch_id')
    key = row['school'], row['zongpai_no']
    config = tw.get('zongpai_base_config', key)
    link = next((r for r in tw.rows['zongpai_skill_base'].values()
                 if r['zongpai_id'] == ident), None)
    if (config['zongpai_id'] != key or not link or row['zongpai_id'] != ident
            or any((r['school'], r['zongpai_no']) != key for r in (link, config))):
        raise TableError('zongpai_base', ident, reason='branch_contract')
    return link


def _current(state, tw, *, missing=NO_ZONGPAI):
    base, root = state['base'], state.get('zongpai', {})
    _require(_eligible(base, _zong_level(tw, base['school'])), LEVEL, 'level')
    _require(root.get('ID'), missing, 'not_joined')
    row = _branch(tw, root['ID'])
    _require((row['school'], row['zongpai_no']) == (base['school'], root.get('No')),
             INVALID_SCHOOL, 'branch_mismatch')
    return root


def _skills(state):
    return ((sid, item) for sid, item in state.get('skills', {}).items()
            if positive(sid) and item.get('skill_id') == sid)


def _skill(state, tw, skill_id):
    item = state.get('skills', {}).get(skill_id) if positive(skill_id) else None
    _require(item and item.get('skill_id') == skill_id and positive(item.get('_level')),
             INVALID_SKILL, 'unknown_skill')
    sid = state['base']['school'], state['zongpai']['No'], skill_id
    cost = tw.rows['zongpai_decipher_costs'].get(sid)
    _require(cost, INVALID_SKILL, 'unsupported_skill')
    stuff = tw.get('zongpai_skill_stuff', cost['dj_stuff_no'])
    skill = next((r for r in tw.rows['zongpai_skills'].values()
                  if (r['school'], r['zongpai_no'], r['skill_id']) == sid), None)
    if (cost['sid'] != sid or not skill or stuff['id'] != cost['dj_stuff_no']
            or any(skill.get(k) != stuff.get(k) for k in (
                'skill_id', 'school', 'zongpai_no', 'dj_stuff_no', 'lw_effect'))
            or tw.get('zongpai_skills_dec', skill['lw_effect'])['id'] != skill['lw_effect']):
        raise TableError('zongpai_skills', skill_id, reason='skill_contract')
    return item, sid, stuff


def decipher(state, tw, skill_ids):
    root = _current(state, tw)
    _require(type(skill_ids) is list and len(skill_ids) == 1, INVALID, 'skill_list')
    item, _, book = _skill(state, tw, skill_ids[0])
    _require(item.get('zongpai_no', -1) <= 0, DECIPHERED, 'already_deciphered')
    no = book['dj_stuff_no']
    _require(_eligible(state['base'], tw.get('stuff_items', no)['level_require']),
             LEVEL, 'book_level')
    _pay(state, ((no, 1),), NO_STUFF)
    item['zongpai_no'] = root['No']
    root.setdefault('now_school_zongpai', {})[skill_ids[0]] = 1


def shenru(state, tw, skill_id, *, select=None):
    _current(state, tw)
    item, sid, book = _skill(state, tw, skill_id)
    if select is not None:
        _require(type(select) in (bool, int) and select in (0, 1), INVALID, 'selection')
        _require(item.get('is_zongpai_sr'), NOT_SHENRU, 'not_shenru')
    cost = tw.get('zongpai_shenru_costs', sid)
    _require(cost.get('item') and book.get('sr_effect'), UNAVAILABLE, 'no_shenru_cost')
    raise Refused(UNAVAILABLE, 'unsupported_shenru')


def upgrade_step(state, tw, skill_id, pill_no):
    _current(state, tw, missing=NOT_JOINED)
    skill, _, _ = _skill(state, tw, skill_id)
    _require(type(pill_no) is int and (pill_no == -1 or pill_no > 0), INVALID_PILL, 'pill')
    _require(skill['_level'] >= 160, SKILL_160, 'skill_level_160')
    _require(_trained(state, 160), NOT_MAX_SKILL, 'all_skills_160')
    _require(state['base'].get('rebirth_level'), NOT_REBIRTH, 'rebirth')
    raise Refused(NOT_MAX_SKILL, 'high_tier_unavailable')


def refresh(state, tw, now):
    """Refresh the owner-visible daily count on login and at the next game day."""
    root = state.get('zongpai')
    if root is not None:
        day = day_play.game_day(tw, now).toordinal()
        if root.get('switch_day', day) < day:
            root['switch_zongpai_daily_times'] = 0
        root['switch_day'] = max(root.get('switch_day', day), day)


def switch(state, tw, ident, now):
    root = _current(state, tw)
    target = _branch(tw, ident)
    _require(target['school'] == state['base']['school'], OTHER_SCHOOL, 'school')
    _require(ident != root['ID'], DUPLICATE, 'same_branch')
    day = day_play.game_day(tw, now).toordinal()
    previous = root.get('switch_day', day)
    _require(day >= previous, INVALID, 'clock_rollback')
    count = root.get('switch_zongpai_daily_times', 0) if previous == day else 0
    _require(type(count) is int and count >= 0, INVALID, 'daily_count')
    price = tw.get('zongpai_switch_cost', min(count + 1, len(tw.rows['zongpai_switch_cost'])))
    if any(token != 3 for token, _ in price['need_icon']):
        raise TableError('zongpai_switch_cost', price['id'], reason='unsupported_token')
    new_no, old_no = target['zongpai_no'], root['No']
    last, inactive = root.get('last_zongpai_status', {}), {}
    _pay(state, price['need_item'], NO_MATERIAL,
         gold=sum(amount for _, amount in price['need_icon']))
    for sid, skill in _skills(state):
        if skill.get('zongpai_no') == old_no:
            inactive[sid] = old_no
            skill['zongpai_no'] = -1
        if last.get(sid) == new_no:
            skill['zongpai_no'] = new_no
    root.update(ID=ident, No=new_no, last_zongpai_status=inactive, switch_day=day,
                switch_zongpai_daily_times=count + 1)



def _restore_pack(state):
    root = state['zongpai']
    pack = root['skill_zongpai_pack_info'].pop(state['base']['school'], None)
    if pack is None:
        return
    no = root['No']
    maps = pack['zongpai_no_info']
    for sid, skill in _skills(state):
        if pack['shenru_info'].get(sid, 0) > 0:
            skill['is_zongpai_sr'] = 1
        if maps.get(no, {}).get(sid, 0) > 0:
            skill['zongpai_no'] = no
    other = 2 if no == 1 else 1
    root['last_zongpai_status'] = {sid: other for sid in maps.get(other, {})}


def save_school(state, tw, target_school):
    """Called by both normal and 关山 transfers before replacing school skills."""
    for _, _, quest in _instances(state, tw):
        _require(quest.get('change_school') and target_school not in tw.rows['second_school_base_config'],
                 SCHOOL_DOING, 'unfinished_school_task')
    restore(state)
    root, source = state['zongpai'], state['base']['school']
    packs = root['skill_zongpai_pack_info']
    config = tw.rows['second_school_base_config']
    if any(config.get(k, {}).get('is_save_zongpai') for k in (source, target_school)):
        saved, shenru_skills = {}, {}
        for sid, skill in _skills(state):
            if skill.get('is_zongpai_sr', 0) > 0:
                shenru_skills[sid] = 1
            if skill.get('zongpai_no', -1) > 0:
                saved.setdefault(skill['zongpai_no'], {})[sid] = 1
        for sid, no in root['last_zongpai_status'].items():
            saved.setdefault(no, {})[sid] = 1
        packs[source] = dict(zongpai_no_info=saved, shenru_info=shenru_skills)
    else:
        packs.clear()
    root.update(ID=0, No=0, last_zongpai_status={},
                last_school_zongpai={key: 1 for key in root['now_school_zongpai']},
                now_school_zongpai={})
    for _, skill in _skills(state):
        skill.pop('zongpai_no', None)
        skill.pop('is_zongpai_sr', None)


def restore_school(state, tw):
    """school_change_data.instruction[5]: dormant until the next join."""
    restore(state)
    if state['zongpai']['ID']:
        _current(state, tw)
        _restore_pack(state)


def join(state, tw, ident):
    """Only the server's recorded terminal, never a client-supplied choice."""
    row, base = _branch(tw, ident), state['base']
    _require(row['school'] == base['school'], INVALID_SCHOOL, 'join_school')
    _require(_eligible(base, _zong_level(tw, base['school'])), LEVEL, 'level')
    _require(not state.get('zongpai', {}).get('ID'), DUPLICATE, 'already_joined')
    _require(_trained(state, _entry(tw, base['school'])['skill_level']), SKILL_LEVEL, 'untrained')
    _require(any(state.get(chapter.FINISHED, {}).get(n) is True for n in row['join_task']),
             NO_TASK, 'unfinished_join')
    restore(state)
    state['zongpai'].update(ID=ident, No=row['zongpai_no'])
    _restore_pack(state)


def active_no(state, skill_id):
    """avatar/skill_item.get_zongpai_no. No SR_IDX_BASE without selected 悟."""
    root = state.get('zongpai', {})
    skill = state.get('skills', {}).get(skill_id, {})
    no = skill.get('zongpai_no', -1)
    if (not root.get('ID') or root.get('No') != no or no <= 0
            or not _eligible(state.get('base', {}), 1)):
        return -1
    if skill.get('is_zongpai_sr') and skill.get('zp_effect_selected'):
        return no + 100  # skill_consts.SR_IDX_BASE
    return no


def effect_row(tw, table, number, no, *, level=1, skill_id=None):
    """Resolve TW skill_misc tuple overrides, falling back to the original row.

    Pass the casting skill's active_no as no, including for linked buff and
    hit rows. This lookup has no side effects and never merges arbitrary fields.
    """
    rows = tw.rows
    if table == 'skill':
        return (rows['zongpai_replace_skills'].get((number, no))
                or rows[table].get(f'{number}_1'))
    if table == 'memory':
        return rows['zongpai_memory_plan'].get((number, no), {}).get('add_skill_change', ())
    if table == 'hit_points':
        key = int(str(number).rsplit('_', 1)[-1]), no
        alt = rows['zongpai_replace_hp'].get(key, {}).get('replace')
        standard = f'{skill_id}_1_{number}' if skill_id and positive(number) else number
        return (rows[table].get(alt) or rows['zongpai_hit_points'].get(key)
                or rows[table].get(standard))
    if table not in ('magic_fields', 'buffs', 'skill_dmg'):
        raise ValueError('Unknown skill table')

    def standard_value(key):
        return rows[table].get(f'{key}_{level}') or rows[table].get(f'{key}_1')

    if table != 'skill_dmg':
        replacement = 'zongpai_replace_mf' if table == 'magic_fields' else 'zongpai_replace_buff'
        alt = rows[replacement].get((number, no), {}).get('replace')
        if alt and (row := standard_value(alt)):
            return row
    key = (number, no) if table == 'magic_fields' else (number, level, no)
    return rows['zongpai_' + table].get(key) or standard_value(number)


def is_task(tw, number):
    """Do not claim the 41 关山 [破而立] tasks or any rebirth chain."""
    if tw is None or not positive(number):
        return False
    row = tw.rows.get('tasks', {}).get(number, {})
    if row.get('task_type') != 5 or row.get('open_level_2'):
        return False
    if row.get('defined_show_type') == ZONG:
        return bool(row.get('skill_level')) and 'zongpai_task_base' in tw.rows
    if row.get('defined_show_type') != CHANGE or 'school_change_data' not in tw.rows:
        return False
    return not any(number == cfg.get('quit_get_task')
                   or number in cfg.get('long_get_task_list', ())
                   for cfg in tw.rows.get('second_school_base_config', {}).values())


def _instances(state, tw):
    for tid, item in state.get(chapter.TASKS, {}).items():
        if tid in (chapter.CURRENT, 'yiwen_reward') or not isinstance(item, dict):
            continue
        if is_task(tw, item.get('No')):
            yield tid, item, tw.rows['tasks'][item['No']]


def _target(tw, prior):
    cfg = tw.get('school_change_data', 1)
    return next((school for school, tasks in zip(cfg['school_id'], cfg['task_id'], strict=True)
                 if prior in tasks), None)


def _branches(tw, row):
    q = row.get('ques_argue_no')
    return story_engine.valid_debate_branches(tw, q) if q else {()}


def _follows(tw, row, done):
    # In TW e.g. 14205 -> 14207 and 42439 -> 80349 are authorized by
    # ques_argue_no even though pre_task omits that predecessor.
    if not row.get('pre_task'):
        if row['defined_show_type'] == CHANGE:
            return row['no'] == tw.get('school_change_data', 1)['change_school_task']
        return any(row['no'] == entry['zong_has_none_task']
                   for entry in tw.rows['zongpai_task_base'].values())
    if any(n in done for n in row['pre_task']):
        return True
    return any((row['no'],) in _branches(tw, tw.get('tasks', n)) for n in done)


def story_view(data, tw):
    """Validate the independent tasks before removing them from the main view."""
    done = data.get(chapter.FINISHED, {})
    own = {n for n in done if is_task(tw, n)}
    active = list(_instances(data, tw))
    if not own and not active:
        return data
    if len(active) > 1 or any(done[n] is not True for n in own):
        raise FieldError((chapter.TASKS,), 'school_task_conflict')
    for n in own:
        row = tw.get('tasks', n)
        if not _follows(tw, row, own):
            raise FieldError((chapter.FINISHED,), 'school_task_predecessor')
    tasks = data[chapter.TASKS]
    for tid, item, row in active:
        number, base = item['No'], data['base']
        is_join = row['defined_show_type'] == ZONG
        minimum = (_zong_level(tw, base['school']) if is_join
                   else tw.get('school_change_data', 1)['open_level'])
        if (type(tid) is not str or not INSTANCE_ID.fullmatch(tid) or item.get('ID') != tid
                or item.get('state') != chapter.DOING or number in own
                or not _eligible(base, minimum)
                or (is_join and not _trained(data, row['skill_level']))
                or base['school'] not in row.get('school_no', (base['school'],))
                or not _follows(tw, row, own)
                or (is_join and data.get('zongpai', {}).get('ID'))):
            raise FieldError((chapter.TASKS,), 'invalid_school_task')
        # state_open_letter.py:15,45,48 sends finish_task_open_letter(tid)
        # for both UI panels. 21439's hawk changes the animation only.
        objective_row = dict(row, hawk=0) if row.get('hawk') else row
        chapter_rules.validate(tw, item, objective_row)
        if chapter_rules.AFTER_TASKS in item and (
                not item.get(chapter_rules.DEBATE)
                or tuple(item[chapter_rules.AFTER_TASKS]) not in _branches(tw, row)):
            raise FieldError((chapter.TASKS,), 'invalid_school_debate')
        tasks = {key: value for key, value in tasks.items() if key != tid
                 and not (key == chapter.CURRENT and value == tid)}
    return {**data, chapter.TASKS: tasks, chapter.FINISHED: {
        key: value for key, value in done.items() if key not in own}}


def _change_access(state, tw, now):
    base, cfg = state['base'], tw.get('school_change_data', 1)
    _require(_eligible(base, cfg['open_level']), LEVEL, 'school_change_level')
    _require(base['school'] in cfg['school_id'], INVALID_SCHOOL, 'school')
    previous = base.get('school_change_info', {}).get('last_change_school_time', 0)
    _require(previous + cfg['school_change_cd'] < now, SCHOOL_CD, 'school_change_cd')
    _require(state[chapter.FINISHED].get(cfg['force_task']) is True, MAIN_REQUIRED, 'force_task')
    return cfg


def offer(state, tw, kind, now):
    """Return (tid, task_no) or None if returning to an already completed branch."""
    base, done = state['base'], state[chapter.FINISHED]
    _require(kind in (ZONG, CHANGE), INVALID, 'task_class')
    _require(not any(_instances(state, tw)), NO_TASK if kind == ZONG else SCHOOL_DOING,
             'pending_school_task')
    if kind == ZONG:
        school = base['school']
        _require(_eligible(base, _zong_level(tw, school)), LEVEL, 'zong_level')
        _require(not state.get('zongpai', {}).get('ID'), DUPLICATE, 'already_joined')
        _require(_trained(state, _entry(tw, school)['skill_level']), SKILL_LEVEL, 'untrained')
        number = _entry(tw, school)['no']
        for row in tw.rows['zongpai_skill_base'].values():
            if row['school'] == school and any(done.get(n) is True for n in row['join_task']):
                join(state, tw, row['zongpai_id'])
                return None
        _require(number not in done, NO_TASK, 'unfinished_history')
    else:
        number = _change_access(state, tw, now)['change_school_task']
        # The repeatable [破而立] route has no reward rows. Never reset [宗派].
        for n in tuple(done):
            if is_task(tw, n) and tw.get('tasks', n)['defined_show_type'] == CHANGE:
                del done[n]
        base.setdefault('school_change_info', {}).pop('school_can_change', None)
    return chapter._start(state[chapter.TASKS], number), number


def after_finish(state, tw, number, after_tasks):
    """Run inside the chapter transaction. True means emit the zongpai_join event."""
    row = tw.get('tasks', number)
    done, tasks, base = state[chapter.FINISHED], state[chapter.TASKS], state['base']
    branch = tuple(after_tasks)
    if (not is_task(tw, number) or done.get(number) is not True
            or branch not in _branches(tw, row)):
        raise FieldError((chapter.TASKS,), 'invalid_school_completion')
    if row.get('change_school') and not any(
            done.get(n) and _target(tw, n) == base['school'] for n in row['pre_task']):
        raise FieldError((chapter.TASKS,), 'school_change_required')
    if row['defined_show_type'] == ZONG:
        for link in tw.rows['zongpai_skill_base'].values():
            if number in link['join_task']:
                join(state, tw, link['zongpai_id'])
                return True
    elif target := _target(tw, number):
        base.setdefault('school_change_info', {})['school_can_change'] = [target]
    choices = branch or row.get('post_task', ())
    follow = [n for n in choices if is_task(tw, n)
              and base['school'] in tw.get('tasks', n).get('school_no', (base['school'],))]
    # SERVER_DRAFT_POLICY: some terminal epilogues (e.g. 42442) are still
    # restricted to the old school. school_change_data.instruction[0] voids
    # school-restricted side tasks; never complete or award those epilogues.
    if not follow and row.get('change_school') and all(is_task(tw, n) for n in choices):
        return False
    if choices and (len(follow) != 1 or follow[0] in done):
        raise FieldError((chapter.TASKS,), 'invalid_school_successor')
    if follow:
        current = tasks.get(chapter.CURRENT)
        chapter._start(tasks, follow[0])
        if current in tasks:
            tasks[chapter.CURRENT] = current
    return False


def school_appearance(args):
    """Validate the packed face against the three independently sent IDs."""
    school, body, data, hair, face, cloth = args
    if type(data) is str:
        data = data.encode('latin1')
    if (not positive(school) or type(body) is not int or body < 0
            or not all(positive(n) for n in (hair, face, cloth))
            or type(data) is not bytes or not 2 <= len(data) <= 256 * 1024
            or data[0] != 255 or data[1] < 2):
        raise ValueError('Invalid TW school appearance')
    parts = data[2:].split(b'\0')
    if (len(parts) not in (7, 9) or len(parts[0]) % 3
            or parts[2:6] != [str(n).encode('ascii') for n in (face, hair, body, cloth)]):
        raise ValueError('Inconsistent TW school appearance')
    # get_face_data_version:292 reports format 2 even for embedded version 3.
    result = dict(face_info=data, face_info_version=2, hair=hair, face=face, cloth=cloth)
    assignments({'appearance': result})
    return result


def apply_appearance(state, preview):
    # Same transient owner fields as sync.snapshot, binary data stays private.
    state['base'].update(face_info_version=preview['face_info_version'],
                         face_info=preview['face_info'])


def commit_appearance(db, entity, saved, preview):
    """Update both M0 storage shapes inside the existing avatar checkpoint."""
    row = db.execute('SELECT creation_data FROM avatars WHERE id=? AND remove_ts=0',
                     (entity,)).fetchone()
    if not row:
        raise ValueError('Missing active character')
    fields = decode(PropItem.FromString(row[0]))
    appearance, _ = appearance_fields(fields)
    appearance.update(preview)
    fields.update(preview)
    fields.update(school=saved['base']['school'], body_type=saved['base']['body_type'],
                  appearance=appearance)
    packed = encode(fields).SerializeToString()
    if len(packed) > 256 * 1024:
        raise ValueError('Appearance too large')
    assignments({'appearance': appearance})
    summary = json.dumps(appearance, ensure_ascii=False, default=lambda b: b.hex(),
                         skipkeys=True, allow_nan=False)
    if db.execute('UPDATE avatars SET creation_data=?,appearance_json=? '
                  'WHERE id=? AND remove_ts=0', (packed, summary, entity)).rowcount != 1:
        raise ValueError('Missing active character')


def update_appearance(session, preview):
    session.char.appearance.update(preview)
    session.char.face_info_version = preview['face_info_version']


async def school_reply(session, code, extra=None):
    # avatar_members/imp_misc.py:25, body_change.py:94. Dict truthiness
    # distinguishes 关山 quick_login from the ordinary post-change face page.
    await session.reply('rpc_change_body_type_by_stuff_back', code, extra or {})


def _pill(state, cfg, now):
    early = cfg['school_change_stuff_temporary']
    expiry = datetime(*cfg['school_change_stuff_temporary_time'],
                      tzinfo=ZoneInfo('Asia/Taipei')).timestamp()
    if now < expiry and any(item['No'] == early for _, item in item_entries(state.get(NORMAL_BAG, {}))):
        return early
    return cfg['school_change_stuff']


def change_school(state, tw, args, now, scene, *, switch_school):
    """Validate and run the ordinary transfer. The caller owns player.lock."""
    cfg = _change_access(state, tw, now)
    base, done = state['base'], state[chapter.FINISHED]
    target, body = args[:2]
    _require(positive(target) and target in cfg['school_id'] and target != base['school']
             and type(body) is int and body in tw.schools()[target], INVALID_SCHOOL, 'target')
    _require(scene in cfg['open_space'], SCHOOL_SPACE, 'scene')
    _require(not state.get('team', {}).get('team_id'), SCHOOL_TEAM, 'team')
    _require(not state.get('combat', {}).get('in_battle'), SCHOOL_FORBIDDEN, 'battle')
    active = list(_instances(state, tw))
    _require(len(active) == 1, SCHOOL_REQUIRED, 'missing_marker')
    tid, item, row = active[0]
    _require(item.get('ID') == tid and item.get('state') == chapter.DOING
             and row.get('change_school') == 1
             and base['school'] in row.get('school_no', (base['school'],))
             and item['No'] not in done and any(
                 done.get(n) is True and _target(tw, n) == target for n in row.get('pre_task', ()))
             and target in base.get('school_change_info', {}).get('school_can_change', ()),
             SCHOOL_REQUIRED, 'wrong_marker')
    if row.get('parallel_universes'):
        _require(scene == row['parallel_universes'], SCHOOL_SPACE, 'marker_scene')
    try:
        preview = school_appearance(args)
    except ValueError as exc:
        raise Refused(INVALID, 'appearance') from exc

    trial = deepcopy(state)
    _pay(trial, ((_pill(trial, cfg, now), 1),), NO_STUFF)
    save_school(trial, tw, target)
    switch_school(trial, tw, target, now, body_type=body)
    restore_school(trial, tw)
    apply_appearance(trial, preview)
    new = trial['base']
    new['school_change_info'].update(last_school=base['school'], last_main_school=base['school'],
                                     last_change_school_time=now, school_can_change=[])
    new['potential_plan'] = {}
    potential.sync_points(trial, tw)
    tasks = trial[chapter.TASKS]
    del tasks[tid]
    if tasks.get(chapter.CURRENT) == tid:
        tasks.pop(chapter.CURRENT)
    trial[chapter.FINISHED][item['No']] = True
    after_finish(trial, tw, item['No'], [])
    state.update(trial)
    return tid, item['No'], preview


def armory_access(state, tw, *, ring=1):
    """Level eligibility for the entry panel, separately from home ownership."""
    cfg = tw.get('bingqiku', 1)
    if not _eligible(state['base'], cfg['open_level']):
        return cfg['unopen_level_text']
    if type(ring) is not int or ring not in (1, 2, 3):
        return 121326  # ERR_BQK_RING_ERROR
    if ring == 2 and not _eligible(state['base'], cfg['break1_level']):
        return B_BREAK1
    if ring == 3 and not _eligible(state['base'], cfg['break2_level']):
        return B_BREAK2
    return OK


def armory_home(state, tw, *, ring=1):
    """homeland_service.is_player_home_has_one_kind_gadget:3409, server data only."""
    # SERVER_DRAFT_POLICY: while P13 disables housing, bypass only the
    # facility check for the first ring. No home, points or money are granted.
    from . import p13_frozen_fallback
    if error := armory_access(state, tw, ring=ring):
        return error
    if p13_frozen_fallback.HOME_FROZEN and ring == 1:
        return OK
    homes = state.get('homeworld', {}).get('public_home_info', {})
    if not homes:
        return B_NO_HOME
    sub_type = tw.get('bingqiku', 1)['wujianchi']
    gadgets = tw.rows.get('homeland_stuff_items', {})
    for home in homes.values():
        for key, count in home.get('gadget_no_num', {}).items():
            if count > 0 and gadgets.get(key, {}).get('sub_type') == sub_type:
                return OK
    return B_NO_GADGET


def armory_request(state, tw, name, args):
    ring = args[2] if name in ('rpc_bqk_wujian', 'rpc_bqk_unlock_point',
                               'rpc_bqk_open_pinjian') else 1
    if error := armory_home(state, tw, ring=ring):
        return error
    # Permission only. B1 charges the selected recipe before saving.
    if name in ('rpc_bqk_unlock_jianpu', 'rpc_bqk_unlock_point'):
        # An inspection-only snapshot has no payable inventory.
        return OK if NORMAL_BAG in state else NO_STUFF
    return B_CLOSED


def point_attrs(tw, base, point_id):
    school = base['school']
    if school == 10:
        row = tw.rows['school_attrs_summary'].get(base.get('old_school'), {})
        school = school * 100 + row.get('atk_type', 1)
    point = tw.rows['bingqiku_attr'].get((point_id, school), {})
    return {k: v for k, v in point.get('compose_attr', ()) if v and k.isupper()}


def armory_attrs(state, tw):
    """Pure hook for restored, unlocked points. No benefit for empty accounts."""
    bag = state.get('bqk_data')
    if not bag or armory_access(state, tw):
        return {}
    result = {}
    for school, books in bag.items():
        if not positive(school):
            continue
        for book_id, book in books.items():
            if not positive(book_id) or not book.get('unlocked'):
                continue
            for ring_id, ring in book.items():
                if not positive(ring_id) or armory_access(state, tw, ring=ring_id):
                    continue
                if not ring.get('unlock_data', {}).get('unlocked'):
                    continue
                for pid, point in ring.get('point_data', {}).items():
                    if not positive(pid) or not point.get('unlocked'):
                        continue
                    from .p12_growth_trade_gaps import valid_weapon_point
                    if not valid_weapon_point(tw, school, book_id, ring_id, pid):
                        continue
                    for attr, value in point_attrs(tw, state['base'], pid).items():
                        result[attr] = result.get(attr, 0) + value
    return result
