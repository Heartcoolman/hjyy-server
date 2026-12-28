"""TW 63.1.1.79 Guanshan dual-school transitions. server-only draft.

Client evidence from the local TW archive:
* skill_fuzhiye_common:14,25,60,82,92,115 and detail:246-273 use
  second_school_base_config for the permanent solo chain, any join_task,
  short_level, weapon (1 blade, 2 spear), cultivate_no + level, long_level
  and the formal chain. jungong_donate_tips:85,119,253,267 exchanges
  jungong_item for change_coin. money_consts:146 and util:269 place the
  credit in base.festival_coins. need_money is copper (gold, msg 150507).
* character_property_info:963 fetches quit for base.school, not old_school.
  second_school_body_change:147,443 uses long_need_item, same body and
  school_body_change:405 / school_change_service:156 returns to old_school
  free. body_change:82 calls rpc_change_school_by_stuff for both. Messages
  150556..560, 150578..582 and 150639 confirm repeat entry and change_cd.
* avatar/skills:78,89 and skill_sub_school_handler:26 select the owner or
  weapon group. equip_attr_service:equip_attr_get_swap_dest_no:1205 uses
  school_attrs_summary.atk_type, subtype and a template suffix when entering
  Guanshan and main_sub when leaving. sub_trans exchanges inner/outer gear.
* gui/controller/sub_school/sub_school:135,173,185 checks the first
  skill_begin_buff against the server timer before presenting the cancel
  skill. buffs 540070..540087 carry TY_SCHOOL_SKILL_MAKEUP and a 30s limit.
  TW makeups[777..785].skill_list has attack 2001001 and four blade skills,
  [786..794] has attack_new 2001016. All other slots in these rows are -1.
  avatar/skill_item:49,63,160 reads skill_dmg by learned rank. Rows for
  every opener have six levels and the cooldown of the corresponding
  second_school_enhance description (600/550/500/450/400/300 seconds).
* second_school_consts and equip_attr_consts define result codes. Never
  promote the negative placeholders in second_school_skills to real skills.

SERVER_DRAFT_POLICY: only the permanent task path is offered. Lock combat,
dead and in-flight actors out of changes. Cap donations at the remaining
cost, apply change_cd to formal transfers only, and keep the original
skill-slot order and rolled item attributes whenever the destination allows.
"""

from copy import deepcopy
from datetime import datetime
import time
from typing import NamedTuple
from uuid import uuid4
from zoneinfo import ZoneInfo

from hjyy.sync.equipment import ATTRS, BAG, WORN
from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.p9_guanshan import FINISHED, ROLLS, ROOT, restore
from hjyy.sync.schema import View
from . import (chapter, equip_gems, equip_rebuild, equip_refine, equip_upgrade,
               equipment, growth, qinggong, replace_effects, skill_panel)
from .battle_math import attack_kind
from .combat import Combat
from .movement import movement_delivery
from .outfits import OutfitError, Outfits, repair_unsafe_outfits
from .tables import TableError, positive
from .task_items import NORMAL_BAG
from .zongmen_buildings import Refused

OK, INVALID = equip_upgrade.OK, equip_upgrade.INVALID
MAX_LEVEL, LACK_ITEM, LOCKED, LACK_COIN, LACK_MONEY = 150503, 150504, 150505, 150506, 150507
NOT_MAX, ALREADY_UNLOCKED, NEED_TASK = 150508, 150509, 150510
SHORT_LEVEL, LONG_LEVEL, LONG_TASK, WRONG_TYPE = 150513, 150514, 150515, 150516
IN_BATTLE, NOT_STARTED, NEED_CONTRACT, COOLDOWN, SAME_BODY = 235253, 150608, 150609, 150639, 150640
TASK_UNLOCKED, TASK_ACTIVE, TASK_DONE, TASK_UNKNOWN, TASK_TIME = 1, 2, 3, 4, 5
TASK_LOCKED, TASK_NOT_MAX, TASK_WRONG_SCHOOL, TASK_LEVEL = 6, 7, 8, 9
SWAP_FAILED = 107176
WEAPONS = (1, 2)
_BLADE_ATTACK = 2001001  # makeups[777..785], slot attack, skill_list[0].

UNLOCK = 'second_school_unlock_second_school'
CHOOSE = 'second_school_choose_school_type'
ENHANCE = 'second_school_enhance_second_school'
SOLO = 'second_school_fetch_solo_task'
JOIN = 'second_school_fetch_join_task'
QUIT = 'second_school_fetch_quit_task'
DONATE = 'second_school_donate'
SWAP = 'rpc_equip_swap_guanshan_neiwai'
CHANGE = 'rpc_change_school_by_stuff'
ARITY = {UNLOCK: 2, CHOOSE: 1, ENHANCE: 1, SOLO: 1, JOIN: 1, QUIT: 1, DONATE: 3, SWAP: 1}


def _require(condition, code, reason):
    if not condition:
        raise Refused(code, reason)


def _config(tw, school):
    cfg = tw.rows['second_school_base_config'].get(school) if positive(school) else None
    _require(cfg and cfg['school'] == school, WRONG_TYPE, 'unknown_second_school')
    return cfg


def _started(cfg, now):
    return now >= datetime(*cfg['long_open_time'], tzinfo=ZoneInfo('Asia/Taipei')).timestamp()


def _rank(tw, cfg, level):
    key = f"{cfg['cultivate_no']}_{level}"
    row = tw.rows['second_school_enhance'].get(key)
    _require(row and row['cultivate_level'] == level and row['cultivate_no'] == cfg['cultivate_no'],
             LOCKED, 'invalid_cultivation')
    return row


def _current(state, tw, cfg, code=LOCKED):
    school = cfg['school']
    level = state[ROOT].get(school, {}).get('level')
    _require(positive(level) and state['base'].get('second_school') == school, code, 'not_unlocked')
    return _rank(tw, cfg, level)


def _task_config(tw, number):
    for cfg in tw.rows.get('second_school_base_config', {}).values():
        if (number in cfg['normal_task_list'] or number in cfg['long_get_task_list']
                or number in (cfg['quit_get_task'], cfg['quit_finish_task'], cfg['fight_task'])
                or number in tw.get('tasks', cfg['fight_task']).get('post_task', ())):
            return cfg


def tutorial_eligible(tw, actor, row):
    """Only the unlocked owner's private tutorial can spawn tasks[87108]."""
    configs = tw.rows.get('second_school_base_config', {})
    if not any(row.get('no') == cfg.get('fight_task') for cfg in configs.values()):
        return False
    base = actor.properties.snapshot_root('base', View.OWNER)
    cfg = configs.get(base.get('second_school'))
    if (not cfg or row.get('no') != cfg['fight_task'] or not _check_stage(base, cfg, row)
            or actor.body.spaceno != row['special_monsters_world']):
        return False
    progress = actor.properties.snapshot_root(ROOT, View.OWNER)
    return (cfg['school'] in progress and cfg['fight_task'] not in progress[FINISHED]
            and any(n in progress[FINISHED] for n in cfg['join_task']))


def is_task(tw, number):
    return _task_config(tw, number) is not None


def _check_stage(base, cfg, row):
    school, no = base['school'], row['no']
    long_task = no in cfg['long_get_task_list']
    quitting = no in (cfg['quit_get_task'], cfg['quit_finish_task'])
    return ((not row.get('school_no') or school in row['school_no'])
            and (not quitting or school == cfg['school'])
            and (not long_task or school != cfg['school'])
            and max(row.get('open_level', 1), cfg['long_level' if long_task or quitting else 'short_level'])
            <= base['level'] <= 129)


def story_view(data, tw):
    """Check independent Guanshan tasks, then hide them from the main-story graph."""
    tasks, done = data[chapter.TASKS], data[chapter.FINISHED]
    history = data.get(ROOT, {}).get(FINISHED, ())
    owned, seen = set(), set()
    for tid, item in chapter.instances(tasks):
        number = item.get('No')
        cfg = _task_config(tw, number)
        if not cfg:
            continue
        if (not INSTANCE_ID.fullmatch(tid) or item.get('ID') != tid or number in seen
                or item.get('state') != chapter.DOING or number in history or number in done
                or not _check_stage(data['base'], cfg, tw.get('tasks', number))):
            raise FieldError((chapter.TASKS,), 'invalid_second_school_task')
        chapter.rules.validate(tw, item, tw.get('tasks', number))
        owned.add(tid)
        seen.add(number)
    completed = set()
    for cfg in tw.rows.get('second_school_base_config', {}).values():
        completed.update(done.keys() & {*cfg['normal_task_list'], *cfg['long_get_task_list'],
                                        cfg['quit_get_task'], cfg['quit_finish_task'], cfg['fight_task'],
                                        *tw.get('tasks', cfg['fight_task']).get('post_task', ())})
    if not owned and not completed:
        return data
    other = {key: value for key, value in tasks.items()
             if key not in owned and not (key == chapter.CURRENT and value in owned)}
    return {**data, chapter.TASKS: other,
            chapter.FINISHED: {no: ok for no, ok in done.items() if no not in completed}}


def _start(tasks, number):
    prior = tasks.get(chapter.CURRENT)
    tid = chapter._start(tasks, number)
    if prior in tasks:
        tasks[chapter.CURRENT] = prior
    return tid, number, chapter.INSERT


def after_finish(state, tw, number, after_tasks):
    """Called only by chapter settlement after the server checked the objective."""
    cfg = _task_config(tw, number)
    done, tasks = state[chapter.FINISHED], state[chapter.TASKS]
    history = state[ROOT][FINISHED]
    row = tw.get('tasks', number)
    if (not cfg or done.get(number) is not True or number in history
            or not _check_stage(state['base'], cfg, row)):
        raise FieldError((chapter.FINISHED,), 'invalid_second_school_finish')
    # chapter.completed_updates needs tasks_finish_map to emit STATE_DONE
    # before DELETE. story_view filters this marker from main-story history.
    history.append(number)
    allowed = row.get('post_task', ())
    candidates = [n for n in after_tasks or allowed if n in allowed and _task_config(tw, n) == cfg
                  and _check_stage(state['base'], cfg, tw.get('tasks', n))]
    if len(candidates) > 1 or (not candidates and any(is_task(tw, n) for n in allowed)):
        raise FieldError((chapter.TASKS,), 'ambiguous_second_school_branch')
    if candidates:
        target = candidates[0]
        if target in history or any(task['No'] == target for _, task in chapter.instances(tasks)):
            raise FieldError((chapter.TASKS,), 'duplicate_second_school_task')
        _start(tasks, target)


def _fetch(state, tw, cfg, name, now):
    base, school = state['base'], cfg['school']
    if name == SOLO:
        _require(base['school'] != school and school not in state[ROOT], TASK_UNLOCKED, 'already_unlocked')
        _require(base['level'] >= cfg['short_level'], SHORT_LEVEL, 'solo_level')
        start, chain = cfg['normal_task'], cfg['normal_task_list']
    elif name == JOIN:
        _require(base['school'] != school, TASK_WRONG_SCHOOL, 'already_main')
        _require(_started(cfg, now), TASK_TIME, 'not_open')
        _require(base['level'] >= cfg['long_level'], TASK_LEVEL, 'join_level')
        _require(_current(state, tw, cfg, TASK_LOCKED).get('is_max'), TASK_NOT_MAX, 'not_max')
        start, chain = cfg['long_get_task'], cfg['long_get_task_list']
    else:
        _require(base['school'] == school and positive(base.get('old_school')),
                 TASK_WRONG_SCHOOL, 'wrong_school')
        _require(base['level'] >= cfg['long_level'], TASK_LEVEL, 'quit_level')
        start, chain = cfg['quit_get_task'], (cfg['quit_get_task'],)
    tasks = state[chapter.TASKS]
    _require(not any(item['No'] in chain for _, item in chapter.instances(tasks)),
             TASK_ACTIVE, 'task_active')
    _require(start not in state[ROOT][FINISHED], TASK_DONE, 'task_completed')
    row = tw.rows['tasks'].get(start)
    _require(row and _check_stage(base, cfg, row), TASK_UNKNOWN, 'invalid_task')
    return _start(tasks, start)


def _costs(row, key):
    # TW encodes “no requirement” as ((0,),), not a material with ID zero.
    result = {}
    for pair in row[key]:
        if pair == (0,):
            continue
        _require(len(pair) == 2 and all(map(positive, pair)), INVALID, 'invalid_cultivation_cost')
        result[pair[0]] = result.get(pair[0], 0) + pair[1]
    return result


def _cultivate(state, tw, cfg, args, *, donating):
    base = state['base']
    current = _current(state, tw, cfg)
    _require(not current.get('is_max'), MAX_LEVEL, 'max_rank')
    level = current['cultivate_level'] + 1
    coins = base.setdefault('festival_coins', {})
    if donating:
        _, no, count = args
        _require(positive(no) and no == cfg['jungong_item'] and positive(count), INVALID, 'bad_donation')
        currency, amount = cfg['change_coin']
        needed = 0
        while True:
            row = _rank(tw, cfg, level)
            needed += _costs(row, 'need_integral').get(currency, 0)
            if row.get('is_max'):
                break
            level += 1
        balance = coins.get(currency, 0)
        _require((count - 1) * amount < needed - balance, MAX_LEVEL, 'excess_donation')
        _require(not equip_upgrade.pay(state, 0, {no: count}), LACK_ITEM, 'not_enough_items')
        coins[currency] = balance + count * amount
        return
    row = _rank(tw, cfg, level)
    costs = _costs(row, 'need_integral')
    _require(all(coins.get(key, 0) >= value for key, value in costs.items()),
             LACK_COIN, 'not_enough_merit')
    _require(base.get('gold', 0) >= row['need_money'], LACK_MONEY, 'not_enough_gold')
    _require(not equip_upgrade.pay(state, row['need_money'], _costs(row, 'need_item')),
             LACK_ITEM, 'not_enough_items')
    for key, value in costs.items():
        coins[key] -= value
    state[ROOT][cfg['school']]['level'] = level
    _skills(state, tw, base)


def _makeup_skills(tw, cfg, school, weapon, owner):
    """TW sub_school_makeup[1001/1002] maps blade/spear by original school."""
    _require(school in tw.get('school_change_data', 1)['school_id'], WRONG_TYPE, 'unknown_school')
    row = tw.get('sub_school_makeup', {1: 1001, 2: 1002}[weapon])
    chosen = row.get(f'makeup_skill_school_{school}')
    cancel = row['cancel_makeup_skill']
    _require(positive(chosen) and chosen != owner, WRONG_TYPE, 'unknown_makeup')
    skill = tw.get('skill', f'{chosen}_1')
    ending = tw.get('skill', f'{cancel}_1')
    _require(skill.get('graph') == 'sub_school_graph' and skill.get('makeup_cannot_use')
             and skill.get('icon_paths') == cfg[f'skill_{weapon}_icon'], WRONG_TYPE, 'unknown_makeup')
    _require(ending.get('graph') == 'sub_school_graph'
             and set(skill['skill_begin_buff']).intersection(ending['remove_buff_skill_begin']),
             WRONG_TYPE, 'unknown_makeup_cancel')
    return chosen, cancel


def second_skills(tw, base):
    secondary = base.get('second_school')
    if not secondary:
        return ()
    cfg = _config(tw, secondary)
    school, weapon = base['school'], base['second_school_type']
    owner = tw.get('second_school_skills', f'{secondary}_{secondary}')['main_school_skill']
    if school == secondary:
        return (owner,)
    _require(type(weapon) is int and weapon in WEAPONS, WRONG_TYPE, 'invalid_weapon')
    row = tw.get('second_school_skills', f'{secondary}_{school}')
    skills = tuple(n for n in row[f'sub_skill_list{weapon}'] if positive(n))
    _require(skills and row['sub_id'] == secondary and row['school_id'] == school,
             WRONG_TYPE, 'missing_weapon_skills')
    attack = (_BLADE_ATTACK,) if weapon == 1 else ()
    return attack + skills + _makeup_skills(tw, cfg, school, weapon, owner)


def extend_skills(skills, tw, base, state=None):
    """Add secondary skill items to Combat.skills before growth.initialize validates.

    The switchable sub-school form is separate from the regular numbered
    hotbar. Do not replace native jump or attack slots with its placeholders.
    """
    if not base.get('second_school') and not base.get('creation_school'):
        return skills
    school = base['school']
    # TW 暗香 has 5201 on fly_skill_1 and 5202 on its regular combo, but
    # school_to_jump_skill[5] points to the 5203 failed_combo. Preserve both
    # paths without replacing the native hotbar slot on re-entry.
    jump = tw.get('school_to_jump_skill', school)['skill_id']
    native = next(row['default_skill'] for _, row in skill_panel.rows(tw, school)
                  if row['skill_slot'] == 'fly_skill_1')
    if jump != native:
        data = tw.get('skill', f'{jump}_1')
        _require(tw.get('avatar_skill_base', native).get('failed_combo') == jump
                 and data['school'] == school and data.get('is_fly_skill'),
                 WRONG_TYPE, 'missing_jump_skill')
        skills.setdefault(jump, dict(skill_id=jump, _level=1, cd=float(data['cd'])))
    for no in second_skills(tw, base):
        row = tw.get('skill', f'{no}_1')
        _require(row['id'] == no and row['school'] == -1 and row['graph'] == 'sub_school_graph'
                 and row['cd'] >= 0 and no not in skills['slot'], WRONG_TYPE, 'invalid_sub_skill')
        level, cd = 1, row['cd']
        if row.get('makeup_cannot_use') and state is not None:
            cfg = _config(tw, base['second_school'])
            level = _current(state, tw, cfg)['cultivate_level']
            cd = tw.get('skill_dmg', f'{no}_{level}')['cd']
        skills.setdefault(no, dict(skill_id=no, _level=level, cd=float(cd)))
    return skills


class CombatSkill(NamedTuple):
    row: dict
    first: dict
    panel: dict


def _active_forms(effects, now):
    return {number: effect for number, effect in effects.items()
            if effect.row.get('TY_SCHOOL_SKILL_MAKEUP') and effect.start <= now
            and now < effect.start + effect.duration}


def in_form(combat, now):
    """Guard school transfers while a TW Guanshan transformation is still live."""
    return any(fx.row.get('change_model_with_skill') in range(777, 795)
               for fx in _active_forms(getattr(combat, 'effects', {}), now).values())


def _cast_require(condition, no):
    if not condition:
        raise TableError('skill', no, reason='unavailable_skill')


def combat_skill(tw, player, no, now):
    """Validate a non-panel Guanshan cast for Combat.begin, or return None.

    The caller still checks target, combo/replacement window, action state,
    MP, global and individual cooldowns, and publishes through Combat.commit.
    SERVER_DRAFT_POLICY: a missing or stale server buff never authorizes a
    transformed attack. A valid blade form also disables the native slots
    replaced/hidden by makeups[777..785]; movement skills are inherited.
    """
    row = tw.rows.get('skill', {}).get(f'{no}_1')
    if not row:
        return None
    actor, combat = player.actor, getattr(player, 'combat', None)
    forms = _active_forms(getattr(combat, 'effects', {}), now)
    special = row.get('graph') == 'sub_school_graph'
    if not special:
        if any(fx.row.get('change_model_with_skill') in range(777, 786) for fx in forms.values()):
            panel = skill_panel.native(tw, actor.body.school, row.get('main_skill') or no)
            if panel:
                _cast_require(panel['skill_slot'] in ('dodge', 'fly_skill_1', 'qianjinzhui',
                                                       'slow_jump_1', 'fast_jump_1'), no)
        return None

    props = actor.properties
    _cast_require(combat and not combat.dead and positive(no) and row['id'] == no
                  and row.get('school') == -1 and props.has_root(ROOT) and props.has_root('skills'), no)
    base = props.snapshot_root('base', View.OWNER)
    school, secondary = base.get('school'), base.get('second_school')
    cfg = tw.rows['second_school_base_config'].get(secondary)
    _cast_require(cfg and school == actor.body.school and not base.get('rebirth_level')
                  and cfg['short_level'] <= base['level'] <= 129, no)
    progress = props.snapshot_root(ROOT, View.OWNER)
    level = progress.get(secondary, {}).get('level')
    _cast_require(positive(level), no)
    try:
        rank = _rank(tw, cfg, level)
        allowed = second_skills(tw, base)
    except Refused as exc:
        raise TableError('skill', no, reason='unavailable_skill') from exc

    main = row.get('main_skill') or no
    _cast_require(main in allowed, no)
    first = tw.get('skill', f'{main}_1')
    _cast_require(first['id'] == main and first.get('graph') == 'sub_school_graph'
                  and first.get('school') == -1, no)
    if main != no:
        # Only the trusted combat state may enable a non-opening combo hit.
        replacement, expiry = combat.replaced_skills.get(main, (None, 0))
        _cast_require((combat.combo == no and combat.pending_cd == main
                       and ((combat.cast and now < combat.cast.expiry) or now < combat.combo_until))
                      or (replacement == no and now <= expiry), no)
    slot = 'sub_school'
    if school == secondary:
        _cast_require(not forms and allowed == (no,) and rank.get('is_max')
                      and base['level'] >= cfg['long_level'], no)
    else:
        opener, cancel = allowed[-2:]
        marker = tw.get('skill', f'{opener}_1')['skill_begin_buff'][0]
        spec = tw.get('buffs', f'{marker}_1')
        _cast_require(spec.get('TY_SCHOOL_SKILL_MAKEUP') and spec.get('rm_cond') == 1
                      and spec.get('change_model_with_skill') in (
                          range(777, 786) if base['second_school_type'] == 1 else range(786, 795)), no)
        if no == opener:
            _cast_require(not forms, no)
        else:
            effect = forms.get(marker)
            _cast_require(len(forms) == 1 and effect and effect.row == spec
                          and effect.duration == spec['rm_param'] and effect.scene == actor.body.spaceno
                          and effect.source_guid in (None, actor.guid), no)
            if no == cancel:
                _cast_require(marker in row.get('remove_buff_skill_begin', ()), no)
            elif main == _BLADE_ATTACK:
                slot = 'attack'
            elif base['second_school_type'] == 2:
                slot = 'attack_new'
            else:
                # makeups.skill_list puts the four blade skills after attack.
                slot = f'skill_{allowed.index(main)}'
    learned = props.snapshot_root('skills', View.OWNER).get(main, {})
    expected = level if first.get('makeup_cannot_use') else 1
    _cast_require(learned.get('skill_id') == main and learned.get('_level') == expected, no)
    cd = (tw.get('skill_dmg', f'{main}_{level}')['cd']
          if first.get('makeup_cannot_use') else first['cd'])
    _cast_require(learned.get('cd') == cd, no)
    return CombatSkill(dict(row), dict(first, cd=cd),
                       dict(skill_slot=slot, level=cfg['short_level'], default_skill=main))


def remove_cast_buffs(additions, special):
    """Apply only this authorized skill's exact remove_buff_skill_begin list."""
    if special:
        for number in special.row.get('remove_buff_skill_begin', ()):
            additions.pop(number, None)


def _skills(state, tw, previous):
    base, learned = state['base'], state['skills']
    origin = Combat.skills(tw, previous)
    target = Combat.skills(tw, base)
    old, new = origin['slot'], target['slot']
    _require(not skill_panel.slot_error(tw, previous, old, learned['slot'], restoring=True),
             WRONG_TYPE, 'invalid_source_hotbar')
    # Native slot, not the player's reordered panel, identifies the upgrade.
    mapped = {no: new[slot] for slot, no in enumerate(old) if no and slot < len(new) and new[slot]}
    for no, other in mapped.items():
        skill = learned[no]
        level = skill['_level']
        _require(positive(level) and (level == 1 or growth._cost(tw, other, level - 1) is not None),
                 WRONG_TYPE, 'invalid_skill_progress')
        target[other]['_level'] = level
        if 'exp' in skill:
            target[other]['exp'] = skill['exp']
    slots = [mapped.get(learned['slot'][slot], no) if slot < len(old) else no
             for slot, no in enumerate(new)]
    _require(not skill_panel.slot_error(tw, base, new, slots, restoring=True), WRONG_TYPE, 'hotbar')
    target['slot'] = slots
    state['skills'] = extend_skills(target, tw, base, state)


def _weapon(state, tw, cfg, weapon, *, unlock):
    base = state['base']
    school = cfg['school']
    _require(type(weapon) is int and weapon in WEAPONS and base['school'] != school,
             WRONG_TYPE, 'invalid_weapon')
    if unlock:
        _require(not base.get('second_school') and school not in state[ROOT],
                 ALREADY_UNLOCKED, 'already_unlocked')
        history = state[ROOT][FINISHED]
        _require(any(n in history for n in cfg['join_task']), NEED_TASK, 'unlock_task')
        _rank(tw, cfg, 1)
        state[ROOT][school] = {'level': 1}
    else:
        _current(state, tw, cfg)
        _require(base['second_school_type'] != weapon, OK, 'unchanged')
    previous = base.copy()
    base.update(second_school=school, second_school_type=weapon)
    _skills(state, tw, previous)
    if unlock:
        # imp_fuzhiye:13 -> guanshan_change_career_choose_weapon:77 ->
        # skill_fuzhiye_common:125 looks up an already active fight_task.
        # SERVER_DRAFT_POLICY: insert once on success. chapter alone credits
        # the private 81055 kill, pays rewards[45240] and opens 87209.
        fight = cfg['fight_task']
        tasks = state[chapter.TASKS]
        if (fight not in history and not state[chapter.FINISHED].get(fight)
                and not any(item['No'] == fight for _, item in chapter.instances(tasks))):
            _require(_check_stage(base, cfg, tw.get('tasks', fight)), TASK_LEVEL, 'tutorial_level')
            return _start(tasks, fight)


def _mapping(tw, school, kind, subtype, suffix):
    key = f'{school}_{kind}_{subtype}_{suffix}'
    row = tw.rows['equip_to_guanshan'].get(key)
    _require(row and row['new_guanshan_id'] == key and positive(row.get('cast_equip_no')),
             SWAP_FAILED, 'missing_equipment_mapping')
    return row['cast_equip_no']


def _guanshan_item(tw, row):
    school, kind = row.get('school_require'), row.get('sub_type')
    _require(school in tw.rows['second_school_base_config'] and kind in (1, 2)
             and positive(row.get('main_sub')) and positive(row.get('sub_trans'))
             and row['id'] == _mapping(tw, school, kind, row['subtype'], row['main_sub']),
             SWAP_FAILED, 'unknown_guanshan_item')


def destination(tw, source, school):
    """equip_attr_get_swap_dest_no:1205. Templates are always re-read by ID."""
    row = equipment._template(tw, source)
    origin, slot = row.get('school_require'), row['subtype']
    _require(positive(origin) and origin != school and len(str(source)) in (6, 7),
             SWAP_FAILED, 'invalid_gear_school')
    if row.get('main_sub'):
        _guanshan_item(tw, row)
        target = int(f"{1000 + slot * 10 + school}{row['main_sub']:02d}")
    elif school in tw.rows['second_school_base_config']:
        kind = attack_kind(tw, origin)
        target = _mapping(tw, school, kind, slot, int(str(source)[4:]))
    else:
        # Ordinary schools occupy the fourth decimal position on TW.
        target = int(f'{str(source)[:3]}{school}{str(source)[4:]}')
    result = equipment._template(tw, target)
    _require(result.get('school_require') == school and result['subtype'] == slot
             and row.get('level_require', 1) == result.get('level_require', 1) <= 129,
             SWAP_FAILED, 'incompatible_template')
    if school in tw.rows['second_school_base_config']:
        _guanshan_item(tw, result)
        _require(result['main_sub'] == int(str(source)[4:]) and result['sub_type'] == kind,
                 SWAP_FAILED, 'wrong_mapping')
    return result


# SERVER_DRAFT_POLICY: every reviewed <=129 paired template changes only
# these base roll names. Preserve the percentile when the range also changes.
_TWINS = {name: other for a, b in (('STR', 'VQI'), ('P_ATK_MIN', 'M_ATK_MIN'),
                                    ('P_ATK_MAX', 'M_ATK_MAX'))
          for name, other in ((a, b), (b, a))}


def _project_roll(target, rates):
    roll, used, mapped = {}, set(), {}
    for name in ATTRS:
        bounds = equip_rebuild._bounds(target, name, roll)
        if not bounds:
            continue
        source = name if name in rates else _TWINS.get(name)
        _require(source in rates and source not in used and 0 <= rates[source] <= 1,
                 SWAP_FAILED, 'unmatched_roll')
        used.add(source)
        low, high = bounds
        mapped[name] = rates[source]
        roll[name] = low + int((high - low) * rates[source] + 0.5)
    _require(used == set(rates).intersection(ATTRS), SWAP_FAILED, 'lost_roll')
    return roll, mapped


def _convert(key, item, target, state, tw):
    """Change a template in place, keeping the identity and every additive field.

    equip_attr_service:107 handles refine exchange on a separate path. Neither
    bag_new/equip_func:607 nor imp_equip_attr:408 accepts replacement lines,
    gems, special skills or slots from the client. Never reroll these fields.
    """
    source = tw.get('equips', item['No'])
    # SERVER_DRAFT_POLICY: recover the original percentile after a conversion
    # into a narrower range. A fresh roll, reroll or upgrade invalidates it.
    stash = state[ROOT].get(ROLLS, {})
    prior = stash.pop(key, {})
    remaining = {}
    for values, rates in (('BASE_ATTR', 'BASE_ATTR_RATE'),
                          (equip_rebuild.PENDING, equip_rebuild.PENDING_RATE)):
        if not item.get(values):
            continue
        precise = item[rates]
        if prior.get('No') == source['id'] and rates in prior:
            expected, _ = _project_roll(source, prior[rates])
            if all(item[values].get(k) == v for k, v in expected.items()):
                precise = prior[rates]
        roll, mapped = _project_roll(target, precise)
        item[values], item[rates] = equipment._attributes(target, roll)
        if any(item[rates][k] != v for k, v in mapped.items()):
            remaining[rates] = mapped
    if remaining:
        stash[key] = {'No': target['id'], **remaining}
    if stash:
        state[ROOT][ROLLS] = stash
    else:
        state[ROOT].pop(ROLLS, None)
    item['No'] = target['id']
    # 220 and 200 are both used on linked templates. Preserve actual wear.
    delta = target['durability'] - source['durability']
    for field in ('durability_max', 'durability'):
        if item[field]:
            item[field] = max(0, item[field] + delta)
    if target['bind_type'] == 2:
        item['bind'] = 1
    # Check the inherited values against the destination. A failure must not
    # be turned into an involuntary gem removal or loss of a pending roll.
    equip_upgrade.saved_fields(item, tw, target)
    equip_gems.saved_fields(item, tw, target, state)
    equip_refine.saved_fields(item, tw, target)
    equip_rebuild.saved_fields(item, tw, target)


def _swap(state, tw, raw):
    school = state['base']['school']
    _require(school in tw.rows['second_school_base_config'], SWAP_FAILED, 'not_main_guanshan')
    if type(raw) is str and INSTANCE_ID.fullmatch(raw):
        raw = raw.encode('ascii')
    key = chapter.instance_key(raw)
    _require(key and INSTANCE_ID.fullmatch(key), equip_upgrade.NO_EQUIP, 'invalid_id')
    item = state[WORN].get(key) or state[BAG].get(key)
    _require(item, equip_upgrade.NO_EQUIP, 'not_owned')
    row = equipment._template(tw, item['No'])
    _guanshan_item(tw, row)
    target = equipment._template(tw, row['sub_trans'])
    _guanshan_item(tw, target)
    _require(row['school_require'] == target['school_require'] == school
             and row['sub_type'] != target['sub_type'] and target['sub_trans'] == row['id']
             and row['subtype'] == target['subtype'] and row['main_sub'] == target['main_sub']
             and row.get('level_require', 1) == target.get('level_require', 1) <= state['base']['level'],
             SWAP_FAILED, 'invalid_sub_trans')
    _convert(key, item, target, state, tw)


def _migrate_views(state, tw, previous, now):
    equip = state.get('equip_views')
    if not equip or not equip.get('has_views'):
        return
    catalog = Outfits(tw)
    base = state['base']
    before = f"school_{previous['school']}_{previous['body_type']}"
    after = f"school_{base['school']}_{base['body_type']}"
    changed = {}
    for no in equip['has_views']:
        try:
            # equip_view_change_data is needed only for incompatible variants.
            # Resource vetoes detach selections, never invalidate ownership.
            catalog.owned_sources(base, no, equip['has_views'])
        except OutfitError:
            mapped = {row[after] for row in tw.rows['equip_view_change_data'].values()
                      if row.get(before) == no and positive(row.get(after))
                      and not row.get(f'if_{after}_frozen')}
            _require(len(mapped) == 1, WRONG_TYPE, 'no_compatible_view')
            changed[no] = mapped.pop()
    for field in ('has_views', 'dress_views', 'dress_pos', 'dyeing'):
        if field in equip:
            updated = {changed.get(no, no): value for no, value in equip[field].items()}
            _require(len(updated) == len(equip[field]), WRONG_TYPE, 'view_collision')
            equip[field] = updated
    repair_unsafe_outfits(state, tw)
    catalog.restore_live(state, now)


def switch_school(state, tw, target_school, now, *, body_type=None):
    """Migrate a detached checkpoint for either P9-B or a verified formal transfer.

    Callers must first check eligibility, the school-specific quest and payment.
    No writes to the live actor or database occur here. World.change_locked
    recalculates attributes on this same checkpoint after the caller restores
    the target school's sect skills.
    """
    base = state['base']
    origin = base['school']
    restore(state)
    second = tw.rows['second_school_base_config']
    ordinary = tw.get('school_change_data', 1)['school_id']
    body = base['body_type'] if body_type is None else body_type
    _require(positive(target_school) and origin != target_school
             and (target_school in ordinary or target_school in second)
             and (origin in ordinary or origin in second)
             and type(body) is int and body in tw.get('school_show', target_school)['bodytype']
             and 0 < base['level'] <= 129 and not base.get('rebirth_level'),
             WRONG_TYPE, 'unsupported_change')
    _require(not base.get('dead_client_info') and state['attr']['HP'] > 0, IN_BATTLE, 'dead')
    active = {item['No'] for _, item in chapter.instances(state.get(chapter.TASKS, {}))}
    for cfg in second.values():
        _require(active.isdisjoint(cfg['long_get_task_list']) and cfg['quit_get_task'] not in active,
                 LONG_TASK, 'unfinished_transfer_task')
    previous = base.copy()
    base.setdefault('creation_school', origin)
    base.update(school=target_school, body_type=body,
                old_school=origin if target_school in second else 0)
    base.setdefault('school_change_info', {}).update(
        last_school=origin, last_main_school=previous.get('old_school') or origin,
        last_change_school_time=int(now))
    try:
        _skills(state, tw, previous)
        # SERVER_DRAFT_POLICY: auto-convert only worn, class-bound gear.
        # Spare gear in the bag and non-item metadata remain untouched.
        for key, item in state[WORN].items():
            if not INSTANCE_ID.fullmatch(key):
                continue
            row = equipment._template(tw, item['No'])
            if not positive(row.get('school_require')):
                continue
            _require(row['school_require'] == origin, SWAP_FAILED, 'not_previous_school')
            target = destination(tw, item['No'], target_school)
            equipment._eligible(base, target)
            _convert(key, item, target, state, tw)
        qinggong.initialize(state, tw, now)
        _migrate_views(state, tw, previous, now)
        if replace_effects.ROOT in state:
            replace_effects.initialize(state, tw, int(now))
    except (FieldError, TableError, OutfitError) as exc:
        raise Refused(SWAP_FAILED, 'incompatible_saved_state') from exc


def commit_school(db, entity, saved):
    """Same SQLite transaction as the property revision, never an independent commit."""
    base = saved['base']
    updated = db.execute('UPDATE avatars SET school=?,body_type=? WHERE id=? AND remove_ts=0',
                         (base['school'], base['body_type'], entity))
    if updated.rowcount != 1:
        raise ValueError('Missing active character')


def _formal(state, tw, args, now, zongpai, preview):
    base = state['base']
    target, body = args[:2]
    current = base['school']
    joining = target in tw.rows['second_school_base_config']
    cfg = _config(tw, target if joining else current)
    _require(positive(target) and current != target and (joining or target == base['old_school']),
             WRONG_TYPE, 'wrong_return_school')
    _require(type(body) is int and body == base['body_type'], SAME_BODY, 'different_body')
    _require(base['level'] >= cfg['long_level'], LONG_LEVEL, 'formal_level')
    _require(_started(cfg, now), NOT_STARTED, 'not_open')
    _require(_current(state, tw, cfg).get('is_max'), NOT_MAX, 'not_max')
    last = base.get('school_change_info', {}).get('last_change_school_time')
    _require(not last or now >= last + cfg['change_cd'], COOLDOWN, 'change_cd')
    history = state[ROOT][FINISHED]
    need = cfg['long_finish_task'] if joining else cfg['quit_finish_task']
    _require(need in history, LONG_TASK, 'formal_task')
    event = None
    if joining:
        _require(not equip_upgrade.pay(state, 0, {cfg['long_need_item']: 1}),
                 NEED_CONTRACT, 'missing_contract')
        # tasks[87046].post_task leads to “正式加入关山”. The action itself
        # completes this rewardless prompt, never the preceding story.
        tasks = state[chapter.TASKS]
        prompts = tw.get('tasks', need).get('post_task', ())
        for tid, task in list(chapter.instances(tasks)):
            if task['No'] not in prompts:
                continue
            _require(task['No'] in cfg['long_get_task_list'] and task['state'] == chapter.DOING
                     and task['No'] not in history, LONG_TASK, 'unexpected_formal_prompt')
            history.append(task['No'])
            state[chapter.FINISHED][task['No']] = True
            del tasks[tid]
            if tasks.get(chapter.CURRENT) == tid:
                del tasks[chapter.CURRENT]
            event = tid, task['No'], chapter.DELETE
    else:
        repeatable = {*cfg['long_get_task_list'], cfg['quit_get_task'], cfg['quit_finish_task']}
        history[:] = [n for n in history if n not in repeatable]
        for number in repeatable:
            state[chapter.FINISHED].pop(number, None)
    zongpai.save_school(state, tw, target)
    switch_school(state, tw, target, now, body_type=body)
    zongpai.restore_school(state, tw)
    zongpai.apply_appearance(state, preview)
    return event


def _apply(state, tw, name, args, now, zongpai, preview):
    restore(state)
    base = state['base']
    _require(positive(base.get('level')) and base['level'] <= 129 and not base.get('rebirth_level'),
             INVALID, 'outside_level_range')
    if name == CHANGE:
        return _formal(state, tw, args, now, zongpai, preview)
    if name == SWAP:
        _swap(state, tw, args[0])
        return
    secondary = base.get('second_school') if name == CHOOSE else args[0]
    if name == CHOOSE:
        _require(secondary, LOCKED, 'not_unlocked')
    cfg = _config(tw, secondary)
    if name in (SOLO, JOIN, QUIT):
        return _fetch(state, tw, cfg, name, now)
    _require(base['level'] >= cfg['short_level'], SHORT_LEVEL, 'short_level')
    if name in (UNLOCK, CHOOSE):
        return _weapon(state, tw, cfg, args[-1], unlock=name == UNLOCK)
    elif name in (DONATE, ENHANCE):
        _cultivate(state, tw, cfg, args, donating=name == DONATE)


def apply(state, tw, name, args, *, now, blocked=False, zongpai=None, preview=None):
    """Stage one command. Refused changes leave even a standalone draft intact."""
    _require(not blocked and not state['base'].get('dead_client_info')
             and state.get('attr', {}).get('HP', 1) > 0, IN_BATTLE, 'busy')
    _require((6 if name == CHANGE else ARITY.get(name)) == len(args), INVALID, 'invalid_arguments')
    # A server checkpoint already isolates database failure. Inside it the
    # secondary draft also gives the synchronous entry point all-or-nothing
    # behavior on an incompatible late item, failed skill plan or appearance.
    if name == CHANGE:
        _require(zongpai is not None and positive(args[0]), WRONG_TYPE, 'invalid_transfer')
        draft = deepcopy(state)
    else:
        roots = {'base', ROOT}
        if name in (SOLO, JOIN, QUIT, UNLOCK):
            roots.add(chapter.TASKS)
        if name in (DONATE, ENHANCE):
            roots.add(NORMAL_BAG)
        if name == SWAP:
            roots.update((BAG, WORN))
        draft = {**state, **{k: deepcopy(state[k]) for k in roots if k in state}}
    try:
        event = _apply(draft, tw, name, args, now, zongpai, preview)
    except (FieldError, TableError, OutfitError) as exc:
        raise Refused(SWAP_FAILED if name in (CHANGE, SWAP) else INVALID, 'invalid_data') from exc
    state.update(draft)
    return event


async def transact(session, name, args, reply, *, zongpai=None):
    """Serialize validation, debit and publication, then issue the observed callback."""
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if (session.state != 'IN_GAME' or world.players.get(guid) is not player
                or player.pending or getattr(player, 'pending_finish', None)):
            return
        tick = time.time()
        now = int(tick)
        event = preview = None
        blocked = (player.combat.in_battle or getattr(player.combat, 'dead', False)
                   or getattr(getattr(player, 'air', None), 'active', False)
                   or in_form(player.combat, tick))

        def mutate(state):
            nonlocal event
            event = apply(state, world.tw, name, args, now=now, blocked=blocked,
                          zongpai=zongpai, preview=preview)
            return name.encode('ascii')

        def extra_commit(db, entity, saved):
            commit_school(db, entity, saved)
            zongpai.commit_appearance(db, entity, saved, preview)

        try:
            _require(not blocked, IN_BATTLE, 'busy')
            if name == CHANGE:
                _require(len(args) == 6, INVALID, 'bad_transfer_args')
                try:
                    preview = zongpai.school_appearance(args)
                except ValueError as exc:
                    raise Refused(INVALID, 'bad_appearance') from exc
            receipt = await world.change_locked(player, uuid4().hex, mutate,
                                                extra_commit=extra_commit if name == CHANGE else None)
        except Refused as exc:
            async with movement_delivery(session):
                await reply(session, name, exc.code)
            return
        if name == CHANGE:
            zongpai.update_appearance(session, preview)
        if event:
            await chapter.notify_locked(world, player, receipt, *event)
        async with movement_delivery(session):
            if not event:
                await world.flush_owner(player)
            await reply(session, name, OK)
        if not event:
            await world.app.db.delivered(receipt)


async def change_school(session, args):
    """P9-B dispatches here *before* taking the lock when either school is Guanshan."""
    from . import p9_zongpai

    async def reply(session, name, code):
        # imp_misc:25 declares Dict, but RpcMethodArgs.Dict.convert:216 is a
        # passthrough. body_change:94 checks truthiness to request quick login
        # without reopening the face editor.
        await p9_zongpai.school_reply(session, code, code == OK)

    await transact(session, CHANGE, args, reply, zongpai=p9_zongpai)
