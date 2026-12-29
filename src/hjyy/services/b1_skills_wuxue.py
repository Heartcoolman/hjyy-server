"""63.1.1.79 skill, martial memory and secret book operations. server-only draft.

C2S arities and caller locations are pinned in docs/M3_WAVE_B1_SPEC.md.
Transactions run on the detached change_locked draft. Refused inherits
TariffRejected, so rejecting even the last item rolls all debits back.
"""
from collections import Counter
from random import SystemRandom

from hjyy.sync import b1_skills_wuxue as props
from hjyy.sync.schema import View
from . import cycled_tasks, day_play, item_routing, p12_growth_trade_gaps as quotes, secret_book, skill_panel, trade
from .tables import positive
from .task_items import NORMAL_BAG, item_entries

Refused = trade.Refused
require = quotes.require
RNG = SystemRandom()

# common/errcode:45,475–483,1693–1698,1795–1801,2338–2341.
GOLD, SKILL_ID, PLAYER_LEVEL, INVALID_SKILL, EXP, STUFF = 22, 10103, 106012, 10122, 10123, 10124
ACU_ID, LOCKED, UNLOCK, LOW, TASK, LIMIT = 20100, 20101, 20102, 20103, 20104, 20105
EXCHANGE, NO_FREE, NO_BOUND = 108830, 108863, 108959
NO_CHANGE, NO_SCROLL, FORBIDDEN = 107174, 107175, 107176
ANQI_CD, ANQI_LACK = 108111, 108114
# memory_wuxue_consts:34–44.
STAGE, FULL, STEP_STUFF, STEP_GOLD, GRADE_STUFF = 150412, 150413, 150414, 150415, 150416
ENTRY, INLAY_STUFF, PREREQ, STEPS, SPACE = 150417, 150418, 150419, 150420, 150182
# secret_book_consts:17–19,28–42. Original 'comfirm' and 'No' spellings.
REFINE_STAR, REFINE_LEVEL, REFINE_FAILED = 11, 12, 13
BOOK_ACTIONS = {
    'rpc_secret_book_refine': 6, 'rpc_secret_book_comfirm_refine': 7,
    'rpc_exchange_secret_book_point': 9, 'rpc_exchange_bind_secret_book_point': 10,
    'rpc_secret_book_swap_book': 11, 'rpc_secret_book_swap_book_with_No': 11,
    'rpc_secret_book_dunwu': 15, 'rpc_exchange_secret_book_point_multi': 16,
    'rpc_exchange_bind_secret_book_point_multi': 17, 'rpc_secret_book_dunwu_revert': 18,
}
# memory_wuxue_consts:26–31 & imp_memory_wuxue:11–33.
MEMORY_EVENTS = {
    'rpc_memory_wuxue_shengduan': 'e_memory_shengduan',
    'rpc_memory_wuxue_upgrade': 'e_memory_upgrade',
    'rpc_memory_wuxue_inlay': 'e_memory_inlay',
}
TEACH = 'rpc_memory_wuxue_skill_teach'
FAIL = 'rpc_memory_wuxue_ai_fire_event'
BOX = 'rpc_secret_book_bao_xia_bang_kai'
# skill_consts:201–205. skill_item:317–335 uses the actual level, not level - 1.
EFFECTS = ('skill_intensify_ef_damage', 'skill_intensify_ef_buff', 'skill_intensify_ef_cost')


def _gold(state, count, error=GOLD):
    base = state['base']
    require(positive(count) and base.get('gold', 0) >= count, error)
    base['gold'] -= count


def _spend(state, no, count, error):
    require(positive(no) and positive(count), error)
    bag = secret_book._deduct_normal_bag(state, no, count)
    require(bag is not None, error)
    state[NORMAL_BAG] = bag


def _take(bag, key, count, error):
    item = bag.get(key)
    require(isinstance(item, dict) and positive(count) and item['wrap_count'] >= count, error)
    item['wrap_count'] -= count
    if not item['wrap_count']:
        del bag[key]


def _learned(tw, base, skills, no):
    require(positive(no) and no in skills and no in skills['slot'], SKILL_ID)
    school = base['school']
    panel = skill_panel.native(tw, school, no)
    row = tw.rows['skill'].get(f'{no}_1')
    require(panel and row and row.get('school') == school and
            no in tw.get('school_skill', school)['id'] and
            tw.get('skill_relation', no)['main_skill'] == no, SKILL_ID)
    require(base['level'] >= max(panel['level'], row.get('learn_level', 0)), PLAYER_LEVEL)
    return row


def intensify(state, tw, name, args):
    """skill_move_upgrade:59,61,145–149,366–369,393 and common/misc:237–262.

    SERVER_DRAFT_POLICY: the payment calls deposit zhenyuan, and the distinct
    intensify call spends it for one rank. No payment once this rank is funded.
    """
    no, branch, *extra = args
    base, skills = state['base'], state['skills']
    _learned(tw, base, skills, no)
    mode = tw.rows['skill_intensify'].get(no)
    require(mode and type(branch) is int and branch in range(len(EFFECTS))
            and mode[f'branch{branch + 1}_func'] == branch, INVALID_SKILL)
    skill = skills[no]
    rank, energy = f'intensify_level_{branch}', f'intensify_exp_{branch}'
    level, current = skill.get(rank, 0), skill.get(energy, 0)
    gate = tw.rows['skill_intensify_level'].get((mode['level_requirement_mode'], level))
    cost = tw.rows['skill_intensify_exp'].get((mode['exp_cost_mode'], level))
    require(gate and cost and (no, level + 1) in tw.rows[EFFECTS[branch]], INVALID_SKILL)
    rebirth, required = gate['cost']
    require(not rebirth and required <= base['level'], PLAYER_LEVEL)
    if name == 'rpc_skill_intensify':
        require(current >= cost['cost'], EXP)
        skill[rank], skill[energy] = level + 1, current - cost['cost']
        return
    require(current < cost['cost'], INVALID_SKILL)
    if name == 'rpc_skill_intensify_by_gold':
        count, = extra
        require(positive(count) and count in (1, 10), INVALID_SKILL)
        pay = tw.get('skill_intensify_setting', 1 if count == 1 else 2)
        _gold(state, pay['gold_consumption'])
    else:
        pay = tw.get('skill_intensify_setting', 3)
        key = trade.text_id(extra[0])
        material, count = pay['item_consumption']
        bag = state.get(NORMAL_BAG, {})
        require(key and bag.get(key, {}).get('No') == material, STUFF)
        _take(bag, key, count, STUFF)
    skill[energy] = current + pay['zhenyuan_add']


def intensified_damage(tw, skill, growth):
    """avatar/skill_item:160–176 adds uppercase damage leaves on a copy."""
    if not growth or not skill.get('intensify_level_0'):
        return growth
    extra = tw.rows['skill_intensify_ef_damage'].get((skill['skill_id'], skill['intensify_level_0']))
    if not extra:
        return growth
    result = dict(growth)
    for key, value in extra.items():
        if key.isupper() and value:
            result[key] = (result.get(key) or 0) + value
    return result


def intensify_effects(tw, skill):
    """avatar/skill_item:317–335. No arbitrary buff or discount from the client."""
    no = skill['skill_id']
    return tuple(tw.rows[name].get((no, skill.get(f'intensify_level_{i}', 0)), {})
                 for i, name in enumerate(EFFECTS))


def fly_debit(tw, skill, attrs, jump, now, *, battle, fast=False, pvp=False):
    """avatar/jump:342–351,400 & avatar/skill_item:98–110,330–335.

    Applied on the server-accepted opener only (SERVER_DRAFT_POLICY).
    Jump-state and roll payments use different jump_cost rows. Return a
    detached result so Combat can debit JP and mana in the same commit.
    """
    from . import qinggong
    no, school = skill['skill_id'], attrs['m_school']
    row = tw.get('jump_cost', f'{school}_skill_{no}')
    if row['id'] != no or not row.get('is_fly_skill'):
        return None
    if pvp or battle:
        fee = abs(row['QP_pvp_consume' if pvp else 'QP_pve_consume'])
    else:
        fee = abs(row['QP_crash_consume' if fast else 'QP_normal_consume']) * qinggong._reduction(attrs)
    reduce = intensify_effects(tw, skill)[2].get('qinggong_reduce', 0)
    fee = max(0, fee - reduce) * (1 + attrs.get('RATE_UP_SKILL_JP', 0))
    current = qinggong.current_jp(jump, attrs['QINGGONG_VALUE'], now)
    if current < fee or fee < 0:
        return None
    return dict(jump, JP=float(current - fee), JP_resume_ts=float(now))


def apply_fly_self_buff(tw, skill, additions, now, scene, battle):
    """skill_item:322–324, combat_consts:53–62. Only target 1 is the caster.
    SERVER_DRAFT_POLICY: apply a learned, guaranteed self buff on the first
    confirmed cast. Hit targets (2) and team friends (4) are not self buffs.
    """
    from . import battle_effects
    if not skill.get('intensify_level_1'):
        return
    row = intensify_effects(tw, skill)[1]
    if row.get('buff1_target') == 1 and row.get('buff1_per') == 10000:
        battle_effects.apply(additions, tw, row['buff1_no'], now, scene, level=row['buff1_level'],
                             duration=row['buff1_duration'], battle=battle)


def _task_done(state, tw, task):
    # acupoints.*_task -> tasks.need_stuffs_no -> mark_stuffs.name.
    # No mark-to-server-property index exists. These are the two verified
    # counter meanings (treasure.recover_locked and cycled_tasks.finish_task).
    # No other raid can stand in for the unverified snow mountain counter.
    if not task or state.get('tasks_finish_map', {}).get(task) is True:
        return True
    row = tw.get('tasks', task)
    marks, counts = row.get('need_stuffs_no', ()), row.get('need_stuffs_num', ())
    if row.get('task_type') != 4 or len(marks) != 1 or len(counts) != 1 or not positive(counts[0]):
        return False
    mark = tw.rows['mark_stuffs'].get(marks[0], {})
    if mark.get('no') != marks[0] or mark.get('type') != tw.rows['stuff_item_no_to_type'].get(
            marks[0], {}).get('stuff_type'):
        return False
    if mark.get('name') == '七星秘宝奖励':
        return state.get('treasure_data', {}).get('mine_count_day', 0) >= counts[0]
    if mark.get('name') == '师门任务':
        loop = cycled_tasks.school_loops(tw).get(state['base']['school'])
        record = state.get(cycled_tasks.CYCLED, {}).get(str(loop))
        if loop and record and record['No'] == loop:
            per_round = tw.get('loop_task', loop)['loop_num_in_each_round']
            return record['total_cnt'] >= per_round * counts[0]
    return False


def acupoint(state, tw, no, *, unlock):
    """avatar/acupoint:33–51,70–73 and acupoint_service:20–37."""
    require(positive(no), ACU_ID)
    row = tw.rows['acupoints'].get(no)
    require(row and row.get('is_open') == 1, ACU_ID)
    points = state.setdefault(props.ACU, {})
    old = points.get(no, {})
    current = old.get('level', 0)
    if unlock:
        require(not old.get('is_unlocked'), UNLOCK)
        level, task = row.get('unlock_level', 0), row.get('unlock_task')
    else:
        require(old.get('is_unlocked') and current > 0, LOCKED)
        require(current < row['level_max'], LIMIT)
        level = row.get(f'upgrade_level_{current + 1}', 0)
        task = row.get(f'upgrade_task_{current + 1}')
    require(state['base']['level'] >= level, LOW)
    require(_task_done(state, tw, task), TASK)
    if not unlock:
        # SERVER_DRAFT_POLICY: the client calls the fee 'money'. Use only
        # base.gold (money_consts.TYPE_GOLD) and never convert other tokens.
        amount = row.get(f'upgrade_cost_{current + 1}', 0)
        if amount:
            _gold(state, amount)
    points[no] = dict(is_unlocked=1, level=current + 1)


def equip_anqi(state, tw, args, now):
    """AnqiService:105–114,161–190,217–227 and avatar/anqi:64,99–103."""
    slot, no, raw_key = args
    require(type(slot) is int and slot == 1 and positive(no), ANQI_LACK)
    row = tw.rows['anqis'].get(no)
    stuff = tw.rows['stuff_items'].get(no)
    key = trade.text_id(raw_key)
    # AnqiService.equip:105, get_life_weapon_id:238 and interact_com:800,
    # 4763,4787 use the same slot for a real gathering tool in the life bag.
    require(stuff and key, ANQI_LACK)
    if stuff.get('life_skill_type'):
        from . import life_skills
        require(life_skills.can_equip_tool(state, tw, no, key), ANQI_LACK)
    else:
        item = state.get(NORMAL_BAG, {}).get(key)
        require(row and (stuff['type'], stuff['subtype']) == (9, 2)
                and item and item['No'] == no and positive(item['wrap_count'])
                and not stuff.get('life_skill_level'), ANQI_LACK)
    require(state['base']['level'] >= stuff.get('level_require', 0), PLAYER_LEVEL)
    data = state.setdefault('anqi_data', {})
    current = data.get('slot_1', {})
    if current.get('No'):
        old = tw.rows['anqis'].get(current['No']) or tw.get('life_equip_data', current['No'])
        require(current.get('_start_ts', 0) + old.get('cd', 0) <= now, ANQI_CD)
    data['slot_1'] = dict(No=no, ID=key, _start_ts=0)


def _kind(tw, base):
    # second_school_consts:63–69. Only a secondary school takes its
    # remembered school's attack type as the trailing key component.
    school = base['school']
    if school not in tw.rows['second_school_base_config']:
        return ''
    old = tw.rows['school_attrs_summary'].get(base.get('old_school'), {})
    return '_' + str(old.get('atk_type', 1))


def memory(state, tw, name, args):
    """martial_memory_service:135,303–332,752–756,892–928 and
    martial_memory_common:15–40,94–122. Upgrade sends current stage + 1
    and charges the current stage's material, never the next stage's.
    """
    base = state['base']
    school = base['school']
    memory = state[props.MEMORY]
    cfg = tw.get('memory_wuxue_misc', 1)
    require(base['level'] >= cfg['level'], ENTRY)
    require(not state.get('combat', {}).get('in_battle'), SPACE)
    stage, levels = memory['stage'], memory['wuxue_level']
    if name == 'rpc_memory_wuxue_inlay':
        hole, = args
        require(positive(hole) and hole <= cfg['max_hole_num'], PREREQ)
        slots = memory['slots']
        new = slots.get(hole, 0) + 1
        limit = tw.get('memory_wuxue_hole_max_level', f'{school}_{hole}')['max_level']
        require(new <= limit, FULL)
        require(base['level'] >= dict(cfg['gm_need_level'])[new], ENTRY)
        prior = cfg['max_hole_num'] if hole == 1 else hole - 1
        require(slots.get(prior, 0) >= (new - 1 if hole == 1 else new), PREREQ)
        row = tw.get('memory_wuxue_hole', f'{school}_{hole}_{new}')
        _spend(state, row['cost_stuff_no'], row['cost_stuff_num'], INLAY_STUFF)
        slots[hole] = new
        return {'hole_idx': hole}
    if name == 'rpc_memory_wuxue_upgrade':
        goal, = args
        require(positive(goal) and goal == stage + 1, STAGE)
        row = tw.get('memory_wuxue_upgrade', f'{school}_{stage}')
        require(not row.get('is_state_max') and
                f'{school}_{goal}' in tw.rows['memory_wuxue_upgrade'], FULL)
        require(base['level'] >= row['need_level'], ENTRY)
        steps = sum(levels.get(mode, {}).get(stage, 0) for mode in (0, 1))
        require(steps >= row['need_step'], STEPS)
        _spend(state, row['cost_stuff_no'], row['cost_stuff_num'], GRADE_STUFF)
        memory['stage'] = goal
        return {}
    mode, page = args
    require(type(mode) is int and mode in (0, 1) and positive(page) and page <= stage, STAGE)
    new = levels.get(mode, {}).get(page, 0) + 1
    suffix = _kind(tw, base)
    cap = tw.get('memory_wuxue_prop_max_step', f'{school}_{mode}_{page}{suffix}')
    require(new <= cap['max_step'], FULL)
    key = f'{mode}_{page}_{new}'
    require(f'{school}_{key}{suffix}' in tw.rows['memory_wuxue_prop_v1'], STAGE)
    row = tw.get('memory_wuxue_cost', key)
    _gold(state, row['cost_gold'], STEP_GOLD)
    _spend(state, row['cost_stuff_no'], row['cost_stuff_num'], STEP_STUFF)
    levels.setdefault(mode, {})[page] = new
    return {'stage_no': page}


def _lesson_row(tw, school, level):
    """lost_skill_teach_base supplies the rooms and cap. The composite key
    owns the actual cast order, per-cast deadlines, repeats and reward.
    """
    base = tw.get('lost_skill_teach_base', 1)
    if not positive(level) or level > base['max_level']:
        return None
    row = tw.rows['lost_skill_teach_config'].get((school, level))
    if (row and row.get('id') == (school, level) and row.get('school') == school
            and row.get('level') == level and row.get('scene_id') in base['space_no']
            and row.get('skill_list') and len(row['skill_list']) == len(row.get('combo_interval', ()))
            and positive(row.get('repeat_time')) and positive(row.get('reward'))):
        return row


def __getattr__(name):
    # Legacy read-only callers use the old (room, patterns, interval) view.
    if name != '_LESSONS':
        raise AttributeError(name)
    from .story_engine import locked_catalog
    tw = locked_catalog()
    levels = range(1, tw.get('lost_skill_teach_base', 1)['max_level'] + 1)
    result = {}
    for school in tw.rows['school_show']:
        rows = [_lesson_row(tw, school, level) for level in levels]
        interval = next((v for row in rows for v in row['combo_interval'][1:]), None)
        result[school] = rows[0]['scene_id'], tuple(row['skill_list'] for row in rows), interval
    return result


def _lesson(player):
    body = player.actor.body
    tw = player.session.app.world.tw
    if not tw or body.spaceno not in tw.get('lost_skill_teach_base', 1)['space_no']:
        return None
    current = player.actor.properties.snapshot_root(props.MEMORY, View.OWNER)['teach_stage']
    row = _lesson_row(tw, body.school, current + 1)
    if row and row['scene_id'] == body.spaceno:
        return (player.view.epoch, body.spaceno, current + 1), row


def note_cast(player, no, now):
    """Called from Combat after a server-accepted cast, never by a cue RPC."""
    if not player.actor.properties.has_root(props.MEMORY):
        return
    lesson = _lesson(player)
    if not lesson:
        return
    key, row = lesson
    skills, rounds = row['skill_list'], row['repeat_time']
    record = player.b1_skill_runtime
    token, count, last = record.get('lesson', (None, 0, None))
    if token != key:
        count = 0
    if count == len(skills) * rounds:
        return
    index = count % len(skills)
    # Index zero also applies to the first cast of a repeated combo.
    if count and not 0 <= now - last <= row['combo_interval'][index]:
        count = index = 0
    if skills[index] == no:
        count += 1
    else:
        count = int(skills[0] == no)
    record['lesson'] = key, count, now


def lesson_ready(player, name, args):
    """LostSkillService:194–222 reports a timeout as (next level, False).
    This notification is not a grant, and cannot mark a round successful.
    """
    lesson = _lesson(player)
    require(lesson and not player.combat.dead, SPACE)
    key, row = lesson
    level = key[-1]
    if name == FAIL:
        require(positive(args[0]) and args[0] == level and type(args[1]) in (bool, int) and not args[1], STAGE)
        player.b1_skill_runtime.pop('lesson', None)
        return None
    saved, count, _ = player.b1_skill_runtime.get('lesson', (None, 0, None))
    require(saved == key and count == len(row['skill_list']) * row['repeat_time'], STEPS)
    return level


def teach(state, tw, level):
    row = _lesson_row(tw, state['base']['school'], level)
    require(row and state[props.MEMORY]['teach_stage'] == level - 1, STAGE)
    require(state['base']['level'] >= tw.get('memory_wuxue_misc', 1)['level'], ENTRY)
    grant = day_play.roll(tw, row['reward'], state['base']['level'])
    day_play.grant(state, tw, grant, bound=True)
    state[props.MEMORY]['teach_stage'] = level
    return {'level': level}


def xuli(player, tw, name, no, now):
    """skill_state_xuli:24–37,102–105. Server-only session state, no S2C.

    SERVER_DRAFT_POLICY: no client-supplied hold duration, damage, cooldown
    adjustment or reward. The next epoch or the table maximum ends a hold.
    """
    require(not player.combat.dead, SKILL_ID)
    state = player.actor.properties
    base = state.snapshot_root('base', View.OWNER)
    skills = state.snapshot_root('skills', View.OWNER)
    row = _learned(tw, base, skills, no)
    require(row.get('max_xuli_time', 0) > 0, SKILL_ID)
    runtime = player.b1_skill_runtime
    key, until = runtime.get('hold', (None, 0))
    token = player.view.epoch, no
    if name == 'xuli_skill_first_use':
        require(not key or key[0] != token[0] or now >= until, INVALID_SKILL)
        require(player.combat.deadlines.get(no, 0) <= now, INVALID_SKILL)
        runtime['hold'] = token, now + row['max_xuli_time']
    else:
        require(key == token, INVALID_SKILL)
        runtime.pop('hold')


def _book(state, value, now):
    book, _ = secret_book._book_target(state, value)
    require(book and (book.get('expire_ts', -1) == -1 or book['expire_ts'] > now),
            secret_book.E_SECRET_BOOK_NOT_EXIST)
    return book


def swap(state, tw, args, now, *, by_number):
    """secret_book_change:237–257,301–333 & school_change_data[1].instruction.

    With one owned book, convert that instance. With two, exchange only
    progression. Keep the plans tied to owned instances, never duplicate a
    book or turn a temporary book into a permanent one.
    """
    left = _book(state, args[0], now)
    right = None if by_number else _book(state, args[1], now)
    target = args[1] if by_number else right['No']
    require(positive(target) and target != left['No'], NO_CHANGE)
    require(left['expire_ts'] == -1 and (not right or right['expire_ts'] == -1), FORBIDDEN)
    conversion = quotes.school_conversion(state, tw)
    first = left['No']
    # secret_book_change:328–331 allows the owned item on either UI side.
    old, new = (first, target) if first in conversion['books'] else (target, first)
    expect = conversion['books'].get(old)
    require(expect and expect[0] == new, FORBIDDEN)
    require(tw.get('secret_book', first)['repay_score'] ==
            tw.get('secret_book', target)['repay_score'], FORBIDDEN)
    if by_number:
        require(not any(i['No'] == target for i in
                        secret_book._book_items(state[secret_book.BOOK_ROOT]).values()), NO_CHANGE)
        require(target == new, FORBIDDEN)
    # SERVER_DRAFT_POLICY: don't transfer an enlightenment payment between
    # distinct schedules. The available text only covers rank and refining.
    require(not left.get('dunwu_level') and not (right and right.get('dunwu_level')), FORBIDDEN)
    fields = ('level', 'enhance_level', 'refine_attr', 'temp_refine_attr')
    if right:
        require(any(left[k] != right[k] for k in fields), NO_CHANGE)
    _spend(state, expect[1], expect[2], NO_SCROLL)
    if right:
        for k in fields:
            left[k], right[k] = right[k], left[k]
    else:
        left['No'] = target


def refine(state, tw, book, *, confirm, rng=RNG):
    """avatar/secret_book:132–148, secret_book_refine:133–162,251–293.
    SERVER_DRAFT_POLICY: weighted number of lines and independent inclusive
    rolls with replacement. The client sums repeated prop ids on confirm.
    """
    row = tw.get('secret_book', book['No'])
    require(row.get('random_mode'), REFINE_STAR)
    require(book['level'] == row['level'], REFINE_LEVEL)
    if confirm:
        require(book.get('temp_refine_attr'), REFINE_FAILED)
        book['refine_attr'], book['temp_refine_attr'] = book['temp_refine_attr'], []
        return
    quote = quotes.book_refine_spec(tw, book['No'])
    _gold(state, quote['gold'])
    no, count = quote['pieces']
    bag = secret_book.SecretBookBag.load(tw)
    require(bag.consume(state, no, count), secret_book.E_SECRET_BOOK_NO_ENOUGH_PIECE)
    weights, options = quote['weights'], quote['options']
    require(options and sum(weights) > 0, REFINE_FAILED)
    lines = rng.choices(range(1, len(weights) + 1), weights=weights)[0]
    values = []
    for prop, lo, hi, _ in rng.choices(options, weights=[v[3] for v in options], k=lines):
        require(tw.get('attr_name_consts', prop)['prop_name_en'] == props.REFINE_NAMES.get(prop)
                and 0 <= lo <= hi, REFINE_FAILED)
        values += [prop, rng.randint(lo, hi)]
    book['temp_refine_attr'] = values


def enlighten(state, tw, book, *, revert):
    """secret_book_enlightened:744,769–819, secret_book_service:122–128,
    text_msg[260534]. One step per click, exact return_number, no money refund.
    """
    no, level = book['No'], book['dunwu_level']
    root = state[secret_book.BOOK_ROOT]
    target = level if revert else level + 1
    row = tw.rows['secret_book_dunwu'].get(f'{no}_{target}')
    require(row and 1 <= target <= tw.get('secret_book_dunwu', f'{no}_1')['dunwu_limit'],
            secret_book.E_SECRET_BOOK_CANNOT_ENHANCE)
    if revert:
        require(row.get('if_return') and root['dunwu_total_times'] > 0, FORBIDDEN)
        # SERVER_DRAFT_POLICY: all returned materials stay bound. Do not
        # convert a bound input to a marketable output by cycling the button.
        refunds = zip(row['upgrade_stuff_no'], row['return_number'], strict=True)
        item_routing.grant_stacks(state, tw, ((n, qty) for n, qty in refunds if qty), bind=1)
        book['dunwu_level'] -= 1
        root['dunwu_total_times'] -= 1
        return
    base = tw.get('secret_book', no)
    steps = sum(book['enhance_level'] >= n for n in base['enhanced_secret_level'])
    require(steps >= row['enhanced_level'], secret_book.E_SECRET_BOOK_CANNOT_ENHANCE)
    money, count = row['upgrade_money']
    require(money == 3, FORBIDDEN)
    _gold(state, count)
    for item, count in zip(row['upgrade_stuff_no'], row['upgrade_stuff_num'], strict=True):
        # secret_book_dunwu[320001_1] includes 320999 (stuff_items type 32, subtype 20).
        require(positive(count) and item_routing.consume_material(state, tw, item, count),
                secret_book.E_SECRET_BOOK_NO_ENOUGH_PIECE)
    book['dunwu_level'] += 1
    root['dunwu_total_times'] += 1


def exchange(state, tw, args, *, bound, multi):
    """secretbook_decompose_float:40–78, npc_secretbook_shop:168–174,
    secret_book_service:240–249 and money_consts:37,39. Bound requests
    select stack IDs and return materials. Free sales select template Nos
    and credit only the declared token. Validate every input before paying.
    """
    selected = args[0] if multi else None
    if multi:
        require(type(selected) is dict and selected, EXCHANGE)
    else:
        require(type(args[0]) in (bytes, str, int), EXCHANGE)
        selected = {args[0]: args[1]}
    bag = state.get(secret_book.BAG, {})
    require(len(selected) <= len(bag), EXCHANGE)
    taken, tokens, returns = {}, Counter(), Counter()
    for raw, count in selected.items():
        require(positive(count), EXCHANGE)
        if bound:
            key = trade.text_id(raw)
            item = bag.get(key)
            require(key and key not in taken and item and item.get('bind') == 1
                    and count <= item['wrap_count'], NO_BOUND)
            no = item['No']
            taken[key] = count
        else:
            require(positive(raw), EXCHANGE)
            no, remaining = raw, count
            for key, item in item_entries(bag):
                if item['No'] != no or item.get('bind', 0):
                    continue
                take = min(remaining, item['wrap_count'])
                taken[key] = take
                remaining -= take
                if not remaining:
                    break
            require(not remaining, NO_FREE)
        row = tw.rows['secret_book'].get(no) or tw.rows['secret_book_piece_points'].get(no)
        require(row, EXCHANGE)
        if bound:
            require(row.get('nosell_repay_stuff'), EXCHANGE)
            for material, amount in row['nosell_repay_stuff']:
                require(positive(amount), EXCHANGE)
                returns[material] += count * amount
        else:
            token = props.POINTS.get(row.get('repay_score_type'))
            require(token and positive(row.get('repay_score')), EXCHANGE)
            tokens[token] += count * row['repay_score']
    for key, count in taken.items():
        _take(bag, key, count, EXCHANGE)
    for token, count in tokens.items():
        value = state['base'].get(token, 0) + count
        require(0 <= value < 1 << 63, EXCHANGE)
        state['base'][token] = value
    item_routing.grant_stacks(state, tw, returns.items(), bind=1)


def box_request(state, tw, args):
    """open_box:89–120 and stuff_service:1761–1762. No signed publication
    record is produced by the current chat service. Never manufacture a
    requester, debit or grant from five untrusted fields. text_msg[260009].
    """
    _, _, no, count, _ = args
    require(positive(no) and positive(count), 260008)
    row = tw.rows['bao_xia_bang_kai'].get(no)
    require(row and count % row['per_cost'] == 0, 260008)
    require(count // row['per_cost'] <= row['day_help_limit'], 260005)
    require(state['base']['school'] in tw.get('stuff_items', no)['school_require'], 260007)
    raise Refused(260009)


def refine_bonuses(state, tw):
    """avatar/secret_book:141–148,328–335. Ignore unconfirmed rolls."""
    values = Counter()
    for book in secret_book._book_items(state.get(secret_book.BOOK_ROOT, {})).values():
        if not book.get('equiped'):
            continue
        raw = book.get('refine_attr', ())
        for key, amount in zip(raw[::2], raw[1::2], strict=True):
            name = tw.get('attr_name_consts', key)['prop_name_en']
            if name in secret_book.BOOK_FIELDS and props.REFINE_NAMES.get(key) == name:
                values[name] += amount
    return dict(values)


def _root_attrs(output, row, suffix=''):
    for key in row.get('valid_attrs' + suffix, ()):
        output[key.removesuffix(suffix)] += row.get(key, 0)


def source_totals(state, tw):
    """avatar/acupoint:54–66, memory_wuxue:130–204, secret_book:322–355.

    No matching MEMORY_ or DUNWU_ formula inputs in tw-formulas.json.
    Expose raw contributions separately rather than inventing combat stats.
    """
    acupoints, trained, slots, books = (Counter() for _ in range(4))
    for no, point in state.get(props.ACU, {}).items():
        if point.get('is_unlocked'):
            row = tw.get('acupoints', no)
            level = point['level']
            field = 'award_attr_num' if level == 1 else f'upgrade_award_num_{level}'
            for attr, n in zip(row.get('award_attr', ()), row.get(field, ())):
                acupoints[attr] += n
    data = state.get(props.MEMORY, {})
    if data.get('wuxue_level') or data.get('slots'):
        school, kind = state['base']['school'], _kind(tw, state['base'])
        for mode, steps in data.get('wuxue_level', {}).items():
            for stage, step in steps.items():
                key = f'{school}_{mode}_{stage}_{step}{kind}'
                _root_attrs(trained, tw.rows['memory_wuxue_prop_v1'].get(key, {}))
        for hole, value in data.get('slots', {}).items():
            row = tw.rows['memory_wuxue_hole'].get(f'{school}_{hole}_{value}', {})
            _root_attrs(slots, row)
            slots['SKILL_SCORE'] += row.get('extra_xiuwei', 0)
    root = state.get(secret_book.BOOK_ROOT, {})
    for book in secret_book._book_items(root).values():
        if book.get('dunwu_level'):
            row = tw.get('secret_book_dunwu', f"{book['No']}_{book['dunwu_level']}")
            _root_attrs(books, row)
            if book.get('equiped'):
                _root_attrs(books, row, '_equip')
    result = {'acupoints': acupoints, 'memory_wuxue': trained, 'memory_slots': slots,
              'secret_book_dunwu': books}
    if root.get('dunwu_total_times'):
        # secret_book_service:298–309 reads need_number, not an array index.
        result['dunwu_collection'] = max((v['level_id'] for v in
            tw.rows['secret_book_dunwu_collection'].values()
            if root['dunwu_total_times'] >= v['need_number']), default=0)
    return {key: dict(value) if isinstance(value, Counter) else value
            for key, value in result.items() if value}


def apply(state, tw, name, args, now, *, lesson=None):
    """Called only on the storage worker's private copy."""
    require(1 <= state['base']['level'] <= 129 and not state['base'].get('rebirth_level'), ENTRY)
    if name.startswith('rpc_skill_intensify'):
        intensify(state, tw, name, args)
    elif name.startswith('acupoint_'):
        acupoint(state, tw, args[0], unlock=name == 'acupoint_unlock')
    elif name == 'rpc_anqi_equip':
        equip_anqi(state, tw, args, now)
    elif name in MEMORY_EVENTS:
        return memory(state, tw, name, args)
    elif name == TEACH:
        return teach(state, tw, lesson)
    elif name == BOX:
        box_request(state, tw, args)
    elif name in BOOK_ACTIONS:
        action = BOOK_ACTIONS[name]
        if action == 11:
            swap(state, tw, args, now, by_number=name.endswith('_with_No'))
        elif action in (6, 7):
            refine(state, tw, _book(state, args[0], now), confirm=action == 7)
        elif action in (15, 18):
            enlighten(state, tw, _book(state, args[0], now), revert=action == 18)
        else:
            exchange(state, tw, args, bound=action in (10, 17), multi=action in (16, 17))
    else:
        raise Refused(INVALID_SKILL)
    return {}
