"""TW stable equipment, skill and level contributions to the player formula."""
from functools import cache
from heapq import heappop, heappush

from hjyy.sync.growth import INTEGERS, STATS
from hjyy.sync.live import FieldError
from . import equipment, jingmai, potential, secret_book, skill_panel, title
from .combat import Combat, SCHOOL_RES_MAX
from .formula import evaluate, graphs
from .tables import TableError, positive
from .task_items import BAG, NORMAL_BAG
from .tw_contracts import sync_event

# avatar/skill_item:266–287, common/errcode:45,476–478.
OK, LACK_GOLD = 0, 22
CANNOT_ENHANCE, LEVEL_TOO_LOW, LACK_EXP = 10104, 10105, 10106


def check_tables(tw):
    graphs()
    for name in ('school_attrs', 'avatar_attrs', 'avatar_rebirth_attrs', 'equip_attr_name',
                 'equip_enhance_exp', 'equip_enhance_limit', 'stuff_subtype_map',
                 'refine_data', 'refine_attr', 'refine_args', 'refine_hudong', 'attr_name_consts',
                 'banshu_refine_limit', 'banshu_times_config',
                 'diamond_mode', 'jewel_type_level', 'diamond_compound_setting',
                 'school_attrs_summary', 'second_school_base_config', 'jump_resume', 'life_attr_hum_config',
                 'skill_enhance_level_str_key', 'skill_enhance_money_str_key',
                 'skill_intensify', 'juexue_enhance', 'juexue_enhance_exp', 'juexue_enhance_items',
                 'potential', 'exp_potential', 'exp_potential_open_config', 'rebirth_exp_level',
                 'player_max_exp',
                 'secret_book', 'secret_book_enhance', 'secret_book_enhance_level_limit',
                 'secret_book_level_stuff', 'secret_book_money', 'secret_book_yueli',
                 'secret_book_star', 'secret_book_group', 'secret_book_plan_config',
                 'secret_book_lock', 'secret_book_piece_points', 'secret_book_exp',
                 'jingmai_data', 'jingmai_graph', 'jingmai_point', 'jingmai_line_exp',
                 'jingmai_lvup_cost', 'jingmai_lvup_effect', 'jingmai_setting',
                 'jingmai_unlock_group', 'jingmai_upgrade_cost'):
        if not tw.rows.get(name):
            raise TableError(name, reason='missing_growth_table')


def school_keys(tw, base):
    # second_school_consts.get_school_level_key:55 and CharacterPropertyUseEXP:155.
    school, old = base['school'], base.get('old_school', 0)
    variant = 0
    if school in tw.rows['second_school_base_config']:
        variant = tw.rows['school_attrs_summary'].get(old, {}).get('atk_type', 1)
        if variant not in (1, 2):
            variant = 1
    level, rebirth = base['level'], base.get('rebirth_level', 0)
    return f'{school}_{level}_{variant}', f'{school}_{rebirth}_{variant}'


def _cost(tw, no, level):
    # common/misc.py:202. Requirement is keyed by next level; gold and
    # ultimate skill proficiency use the level being upgraded from.
    ultimate = tw.rows['juexue_enhance'].get(no)
    if ultimate:
        row = tw.rows['juexue_enhance_exp'].get((ultimate['cost_mode'], level))
        return (0, 0, row['cost']) if row else None
    flying = tw.rows['skill_intensify'].get(no)
    if flying:
        gate, money = flying['level_requirement_mode_level'], flying['gold_cost_mode_level']
    else:
        row = tw.get('avatar_skill_base', no)
        gate, money = row.get('level_type'), row.get('money')
    if not gate:
        return None
    requirement = tw.rows['skill_enhance_level_str_key'].get(f'{gate}_{level + 1}')
    if not requirement:
        return None
    price = tw.rows['skill_enhance_money_str_key'].get(f'{money}_{level}', {})
    return requirement['cost'], price.get('cost', 0), 0


def _unlocked(tw, base, panel):
    no = panel['default_skill']
    learn = tw.get('avatar_skill_base', no).get('learn_level', 0)
    return base['level'] >= max(learn, panel['level'])


def use_ultimate_item(state, tw, key):
    """Spend one selected stack unit for the owner's school ultimate on a detached copy."""
    bag, skills, base = state[NORMAL_BAG], state['skills'], state['base']
    if type(key) is not str or key in state.get(BAG, {}):
        return CANNOT_ENHANCE
    item = bag.get(key)
    if not isinstance(item, dict) or not positive(item.get('wrap_count')):
        return CANNOT_ENHANCE
    row = tw.rows['juexue_enhance_items'].get(item['No'])
    if not row or row['id'] != item['No'] or not positive(row.get('num')):
        return CANNOT_ENHANCE
    # skill_panel_consts.py:65,85, juexue_use_tips.py:37–44. This RPC supplies
    # only a bag instance, never a target skill, quantity or experience value.
    slot = 9
    panel = tw.get('skill_panel', (base['school'], slot))
    no = panel['default_skill']
    if (panel['skill_slot'] != 'big_skill_1' or len(skills['slot']) <= slot
            or skills['slot'][slot] != no or no not in skills
            or no not in tw.rows['juexue_enhance'] or not _unlocked(tw, base, panel)):
        return CANNOT_ENHANCE
    skill = skills[no]
    # Long press repeats single uses. Once current exp pays for every
    # remaining rank, additional doses cannot contribute to progression.
    mode = tw.get('juexue_enhance', no)['cost_mode']
    remaining = sum(cost['cost'] for (kind, level), cost in tw.rows['juexue_enhance_exp'].items()
                    if kind == mode and level >= skill['_level'])
    if skill.get('exp', 0) >= remaining or _cost(tw, no, skill['_level']) is None:
        return CANNOT_ENHANCE
    skill['exp'] = skill.get('exp', 0) + row['num']
    item['wrap_count'] -= 1
    if not item['wrap_count']:
        del bag[key]
    return OK


def enhance(state, tw, request, *, quick=False):
    """Validate the entire list before applying any debit or skill changes."""
    skills, base = state['skills'], state['base']
    ids = request if quick else [request]
    if (type(ids) is not list or not 0 < len(ids) <= len(skills['slot'])
            or not all(map(positive, ids)) or len(set(ids)) != len(ids)):
        return CANNOT_ENHANCE
    for no in ids:
        if no not in skills or no not in skills['slot']:
            return CANNOT_ENHANCE
        panel = skill_panel.native(tw, base['school'], no)
        if not panel or not panel.get('xiuwei_weight'):
            return CANNOT_ENHANCE
        if not _unlocked(tw, base, panel):
            return LEVEL_TOO_LOW

    # common/skill_manager.py:19–88. The martial arts page includes already
    # capped skills and the ultimate even when it has no experience.
    queue, blocked, upgrades = [], set(), {}

    def schedule(no, level, exp):
        cost = _cost(tw, no, level)
        if not cost:
            blocked.add(CANNOT_ENHANCE)
        elif cost[0] > base['level']:
            blocked.add(LEVEL_TOO_LOW)
        elif cost[2] > exp:
            blocked.add(LACK_EXP)
        else:
            heappush(queue, (level, cost[1], no, exp - cost[2]))

    for no in ids:
        schedule(no, skills[no]['_level'], skills[no].get('exp', 0))
    debit = 0
    while queue:
        level, gold, no, exp = heappop(queue)
        if debit + gold > base.get('gold', 0):
            blocked.add(LACK_GOLD)
            continue
        debit += gold
        upgrades[no] = (level + 1, exp)
        if quick:
            schedule(no, level + 1, exp)
    if not upgrades:
        return next(err for err in (LACK_GOLD, LACK_EXP, LEVEL_TOO_LOW, CANNOT_ENHANCE) if err in blocked)
    if debit:
        base['gold'] -= debit
    for no, (level, exp) in upgrades.items():
        skills[no]['_level'] = level
        if 'exp' in skills[no]:
            skills[no]['exp'] = exp
    return OK


def _skill_inputs(tw, base, skills):
    # Hotbar order never changes the skill's native level gate or score weight.
    for slot in range(len(skills['slot'])):
        panel = tw.rows['skill_panel'].get((base['school'], slot))
        if panel is None:
            # School 10's non-contiguous tail has placeholder slots.
            if skills['slot'][slot] == 0:
                continue
            raise FieldError(('skills', 'slot'), 'unexpected_skill')
        no = panel['default_skill']
        if no not in skills or no not in skills['slot']:
            raise FieldError(('skills', 'slot'), 'unexpected_skill')
        weight = panel.get('xiuwei_weight')
        if weight and _unlocked(tw, base, panel):
            name = panel['skill_slot']
            yield name + '_lv', skills[no]['_level']
            yield name + '_wt', weight


def initialize(state, tw):
    from . import p9_guanshan
    base = state['base']
    default = Combat.skills(tw, base)
    p9_guanshan.extend_skills(default, tw, base, state)
    skills = state.setdefault('skills', default)
    if (base['school'] == 10 and type(skills) is dict
            and type(skills.get('slot')) is list and len(skills['slot']) == 15
            and len(default['slot']) == 19):
        # Older Guan Shan saves only stored the contiguous 15 slots.
        skills['slot'].extend(default['slot'][15:])
        for no, item in default.items():
            if no != 'slot' and no not in skills:
                skills[no] = dict(item)
    if (skills.keys() != default.keys() or
            skill_panel.slot_error(tw, base, default['slot'], skills['slot'], restoring=True)):
        raise FieldError(('skills',), 'unexpected_panel')
    for no, item in skills.items():
        if no == 'slot':
            continue
        level = item.get('_level')
        if (item.get('skill_id') != no or item.get('cd') != default[no]['cd']
                or not positive(level) or item.get('exp', 0) < 0
                or no not in skills['slot'] and level != default[no]['_level']
                or no in skills['slot'] and level > 1 and _cost(tw, no, level - 1) is None):
            raise FieldError(('skills',), 'invalid_saved_skill')
    title.initialize(state, tw)
    recalculate(state, tw, initial='XIUWEI' not in state['attr'])


@cache
def _equipment_leaves():
    return frozenset(node[1] for node in graphs()['player']['nodes']
                     if node[0] == 'NameExpr' and node[2] == -1 and node[1].startswith('EQUIP_'))


def equipment_bonuses(state, tw):
    """Equip.get_all_attr:696. Round only after accumulating the TW inputs."""
    from . import p9_equip_deep
    values = dict(equipment.bonuses(state, tw))
    for key, amount in p9_equip_deep.bonuses(state, tw).items():
        if 'EQUIP_' + key in _equipment_leaves():
            values[key] = values.get(key, 0) + amount
    return values


def source_totals(state, tw):
    """Raw client collection totals for offline comparison, outside the formula.

    TW formula_player has no identified input tying these to the owner's
    XIUWEI or attack. Assigning them to BUFF or EQUIP would change combat.
    """
    from . import b1_equip_combat, b1_skills_wuxue, p8_renwuzhi, p8_ziwei, p9_zongpai, p10_shenbing
    totals = {
        'ziwei': p8_ziwei.ziwei_attr_bonus(state, tw),
        'renwuzhi': p8_renwuzhi.renwuzhi_attr_bonus(state, tw),
        'bingqiku': p9_zongpai.armory_attrs(state, tw),
        'shenbing': p10_shenbing.bonuses(state, tw),
        'shenbing_score': p10_shenbing.score(state, tw),
        **b1_equip_combat.artifact_details(state, tw),
        **b1_skills_wuxue.source_totals(state, tw),
    }
    return {key: value for key, value in totals.items() if value}


def formula_inputs(state, tw):
    """Use the same trusted sources for saved attributes and on-demand panel details."""
    base, attr = state['base'], state['attr']
    if base.get('rebirth_level', 0) > 0:
        if (base['level'] < 160
                or base['exp'] < potential.floor_exp(tw, base)):
            raise TableError('player_exp_level', reason='inconsistent_experience')
    elif tw.level_for_exp(base['exp']) != base['level']:
        raise TableError('player_exp_level', reason='inconsistent_experience')
    level_key, rebirth_key = school_keys(tw, base)
    # Life-attribute gameplay is disabled. Do not synthesize the nonzero
    # sigmoid intercept of an uninitialized NAILI subsystem.
    inputs = dict(school=base['school'], school_level=level_key, school_rebirth=rebirth_key,
                  level=base['level'], ID1=1, F_NAILI_QG_Value=0, _HP_INPUT=attr['HP'])
    if 'guild' in state:
        from .guild_skills import gang_leaves
        inputs.update(gang_leaves(state, tw))
    inputs.update(_skill_inputs(tw, base, state['skills']))
    for key, value in potential.bonuses(state).items():
        inputs['FREE_ADD_' + key] = value
    for key, value in equipment_bonuses(state, tw).items():
        inputs['EQUIP_' + key] = value
    for key, value in secret_book.bonuses(state, tw).items():
        if key in secret_book.BOOK_FIELDS:
            inputs['BOOK_' + key] = value
    from . import b1_skills_wuxue
    for key, value in b1_skills_wuxue.refine_bonuses(state, tw).items():
        inputs['BOOK_' + key] = inputs.get('BOOK_' + key, 0) + value
    for key, value in jingmai.bonuses(state, tw).items():
        if key in jingmai.AP_ATTRS:
            inputs['AP_' + key] = value
    for key, value in title.title_bonuses(state, tw).items():
        inputs['TITLE_' + key] = value
    for key, value in title.equip_buff_bonuses(state, tw).items():
        inputs['BUFF_' + key] = value
    if state.get('character', {}).get('talent'):
        from .p8_mingge import talent_attr_bonus
        # TW player formula leaves consume fractions; talent reports percentage
        # points. Other talent effects belong to their individual gameplay rules.
        for key, points in talent_attr_bonus(state, tw).items():
            if key in ('QP_RECOVERY_RATE', 'SPD_RIDE_FAST_RATE'):
                leaf = 'BUFF_' + key
                inputs[leaf] = inputs.get(leaf, 0) + points / 100.0
    return inputs


def schedule_experience(tw, base):
    """TW schedule2_exp_info.py:75–113 divides the extra cap by the base cap.
    schedule2_main.py:587 uses both as distinct progress bars. The ordinary
    realm uses player_max_exp[level].routine_exp_max_init, as in the existing
    experience_view. CharacterPropertyDetailExpDetail.get_server_total_ratio
    uses player_pursue_exp_* separately for the displayed catch-up percentage.
    No server bonus or reserve accrual formula is present in the client.
    Retain stored amounts and use PlayerBase's defaults for missing amounts.
    """
    level = base['level']
    limit = tw.get('player_max_exp', level).get('routine_exp_max_init')
    if not positive(limit):
        raise TableError('player_max_exp', level, 'routine_exp_max_init', 'invalid_limit')
    base['today_max_base_exp'] = limit
    base.setdefault('today_max_server_exp', 0)
    base.setdefault('yingfu_exp', 0)


def recalculate(state, tw, *, initial=False):
    """Run in the same detached transaction as inventory, XP and skill edits."""
    base, attr = state['base'], state['attr']
    # Creation, restore and every catalog commit (including rollover and level changes).
    schedule_experience(tw, base)
    potential.sync_points(state, tw)
    if title.ROOT in state:
        # No expiry timer: a lapsed title leaves on the next commit or login.
        title.prune_expired(state[title.ROOT], tw)
    values = evaluate(tw, 'player', (*INTEGERS, *STATS), formula_inputs(state, tw))
    full = initial and 0 < attr['HP'] == attr['HP_MAX']
    attr.update({k: int(values[k]) for k in INTEGERS})
    attr.update({k: float(values[k]) for k in STATS})
    for key in ('HP', 'MP', 'GP'):
        limit = attr[key + '_MAX']
        current = limit if key == 'HP' and full else attr.get(key, limit)
        if type(current) is not int or current < 0:
            raise FieldError(('attr', key), 'invalid_resource')
        attr[key] = min(limit, current)
    resource = attr.get('SCHOOL_RES', 0)
    if type(resource) is not int:
        raise FieldError(('attr', 'SCHOOL_RES'), 'invalid_resource')
    attr['SCHOOL_RES'] = min(SCHOOL_RES_MAX, max(0, resource))
    if 'jump' in state:
        jump = state['jump']
        jump['JP'] = float(min(jump['JP'], attr['QINGGONG_VALUE']))
    base['max_xiuwei'] = max(base.get('max_xiuwei', 1), attr['XIUWEI'])
    if 'achievement' in state:
        from .p8_achieve_book import sync_achievements
        sync_achievements(state, tw)


def levelup(actor):
    # main_player.py:289–292 handles the local effect; sync_levelup.py:15 needs No.
    actor.sync(sync_event('Levelup'), {'No': 44}, owner=False)
