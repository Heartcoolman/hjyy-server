"""TW stable equipment, skill and level contributions to the player formula."""
from collections import Counter
from functools import cache
from heapq import heappop, heappush
import time

from hjyy.sync.b1_skills_wuxue import ACU, MEMORY
from hjyy.sync.equipment import WORN
from hjyy.sync.growth import INTEGERS, STATS
from hjyy.sync.live import FieldError
from . import draft_policy, equipment, jingmai, potential, secret_book, skill_panel, title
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


def initialize(state, tw, *, config=None):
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
    recalculate(state, tw, initial='XIUWEI' not in state['attr'], config=config)


@cache
def _player_leaves():
    return frozenset(node[1] for node in graphs()['player']['nodes']
                     if node[0] == 'NameExpr' and node[2] == -1)


def equipment_bonuses(state, tw):
    """Equip.get_all_attr:696. Round only after accumulating the TW inputs."""
    from . import p9_equip_deep
    values = dict(equipment.bonuses(state, tw))
    for key, amount in p9_equip_deep.bonuses(state, tw).items():
        if 'EQUIP_' + key in _player_leaves():
            values[key] = values.get(key, 0) + amount
    return values


def _equipped_cards(state, tw):
    """RenWuZhiCards:587–591,637–644. Only the current plan contributes wear stats.

    RenWuZhiCard:282–292,320–348,380–392 and renwuzhi_card_manager:125–135,438.
    Collection and wear have different numeric rows and refine multipliers.
    """
    from .p8_renwuzhi import CARDS_ROOT, EQUIP_PLAN_SLOT_NUM, active_plan
    root = state.get(CARDS_ROOT, {})
    current = active_plan(root, tw)
    plan = current and root.get('equip_plans', {}).get(current)
    if not plan:
        return {}
    level = state['base']['level']
    factor = tw.rows['renwuzhi_card_numeric_factor'].get(level, {}).get('equip_factor', 1)
    power = tw.get('renwuzhi_refine_misc', 1).get('ji_wear_power', 1)
    result = Counter()
    for cid, slot in plan.items():
        card = root.get(cid)
        if (not isinstance(card, dict) or card.get('ID') != cid
                or not positive(slot) or slot > EQUIP_PLAN_SLOT_NUM):
            continue
        row = tw.rows['renwuzhi_card'].get(card.get('No'))
        if not row:
            continue
        ranks = tw.get('renwuzhi_card_rankup', row.get('rankup_mode', 1))
        enhance = tw.get('renwuzhi_card_enhance', row.get('enhance_mode', 1))
        rank = min(card.get('rank', 0), ranks['rankup_limit'])
        stage = min(card.get('enhance_level', 0), enhance['enhance_limit'])
        ratios = enhance.get('enhance_value', ())
        numeric = tw.rows['renwuzhi_card_numeric'].get(f"{row['value_wear']}_{rank}", {})
        for name, amount in numeric.get('valid_numeric_list', ()):
            scaled = amount * factor
            result[name] += max(int(scaled), 1)
            if 0 < stage <= len(ratios):
                result[name] += max(int(scaled * ratios[stage - 1]), 1)
        for refine in card.get('refine_info', {}).values():
            for name, amount in refine.get('attr', {}).items():
                result[name] += amount * power
    return dict(result)


def _panel_sources(state, tw):
    """Collect each table once, without item previews or ordinary BOOK_/AP_."""
    from . import b1_skills_wuxue, guild_skills, p8_renwuzhi, p8_ziwei, p9_zongpai, p10_shenbing
    training = {key: state[key] for key in ('base', MEMORY, secret_book.BOOK_ROOT) if key in state}
    return {
        # No additive GANG_* leaves exist in this graph. Use the same
        # draft-only steady slots as other fixed sources, never a percentage.
        'guild_fixed': guild_skills.fixed_bonuses(state, tw),
        'ziwei': p8_ziwei.ziwei_attr_bonus(state, tw),
        'renwuzhi': p8_renwuzhi.renwuzhi_attr_bonus(state, tw),
        'renwuzhi_wear': _equipped_cards(state, tw),
        'bingqiku': p9_zongpai.armory_attrs(state, tw),
        'shenbing': p10_shenbing.bonuses(state, tw),
        **b1_skills_wuxue.source_totals(training, tw),
    }


def source_totals(state, tw):
    """Raw diagnostics, never a second pass over the player's attributes.

    attr_formula_consts:53,72–81,310–329 declares RWZ_, LSY_, ZWDS_,
    MEMORY_ and MEMORY_GM_. None occur in formula_player, including the
    positional LSY scores and MEMORY_SKILL_SCORE (memory_wuxue:178–202).
    SecretBooks.update_attrs:353–355 prefixes both parts with DUNWU_.
    Neither DUNWU_ nor BOOK_DUNWU_ occurs. ZF_ means zhenfa (:43).
    BqkMisc:91–127 gives bare stats, with no established mapping from
    bqk_data.attrs to HOME_ or any BQK_/BINGQIKU_ input. Keep these apart.
    Heart manuals (stuff_items[392001,392064]) have WUJI_* leaves, but
    avatar/__init__:1116 and avatar/wuji:25–52,76–91 read learned wuji_data
    (No, level, stage), created_skill_wujis and wuji_upgrade_stage_attr_table.
    The current catalog has only wuji_stuffs_data. Inventory is not training.
    """
    from . import b1_equip_combat, b1_skills_wuxue, p10_shenbing
    totals = {
        **_panel_sources(state, tw),
        'shenbing_score': p10_shenbing.score(state, tw),
        **b1_equip_combat.artifact_details(state, tw),
        **b1_skills_wuxue.source_totals({ACU: state.get(ACU, {})}, tw),
    }
    return {key: value for key, value in totals.items() if value}


def panel_aggregation_enabled(config):
    return (getattr(config, 'draft_kill_rewards', False) is True
            and draft_policy.load()['growth_panel_aggregation']['enabled'] is True)


def panel_bonuses(state, tw, *, config=None):
    """SERVER_DRAFT_POLICY, server-only draft. Only ordinary permanent stats.

    In 63.1.1.79 each HOME_<stat> has exactly one consumer, the direct
    addition in STEADY_<stat> (e.g. 3069/3047/2860). Borrow that additive
    slot, never assign a computed STEADY target or change a home property.
    This keeps both detail queries and XIUWEI[3132] on the same graph.
    DMG_DC/WX are display-only after activation. Positional dragon scores,
    MEMORY_SKILL_SCORE and collection tier numbers are not panel points.
    """
    if not panel_aggregation_enabled(config):
        return {}
    base = state['base']
    school = base['school']
    # second_school_consts:55–71. Guan Shan follows the original school.
    if school in tw.rows['second_school_base_config']:
        school = base.get('old_school')
    summary = tw.rows['school_attrs_summary'].get(school, {})
    totals = Counter()
    for source, values in _panel_sources(state, tw).items():
        if source == 'dunwu_collection':
            continue
        for key, value in values.items():
            if key == 'PRO_ATK_MAIN':
                key = summary.get('pro_atk_type')
            else:
                key = secret_book._attr_name(key, summary.get('atk_type'))
            if key and ('HOME_' + key in _player_leaves() or key in ('DMG_DC', 'DMG_WX')):
                totals[key] += value
    return dict(totals)


def _ziwei_passive(state, tw):
    """ziwei_skill_data[20,40,60]. All four boards, highest threshold only.

    Moving the same level between nodes changes its cap, not its stats.
    ziwei_break_limit.sx_add[156] has no attr_name_consts row. Do not turn
    reminder xiuwei or RATE_UP_FINAL_INGORE into unrelated graph inputs.
    """
    from . import p8_ziwei
    levels = state.get(p8_ziwei.ROOT, {}).get('level', {})
    if len(levels) != len(p8_ziwei.DIRECTIONS):
        return {}
    boards = {row['location']: info.get('level', 0) for key, info in levels.items()
              if (row := tw.rows['ziwei_upgrade_base'].get(key))}
    if boards.keys() != set(p8_ziwei.DIRECTIONS):
        return {}
    minimum = min(boards.values())
    table = tw.rows['ziwei_skill_data']
    tier = max((i for i in table if i <= minimum), default=None)
    if tier is None:
        return {}
    skill = tw.get('passive_skills', f"{table[tier]['skill_add']}_1")
    if skill['condition'] != 0 or skill['target'] != (0,):
        return {}
    result = Counter(PASSIVE_SKILL_SCORE=skill.get('passive_skill_add_xiuwei', 0))
    for no in skill['buff_id']:
        buff = tw.get('buffs', f"{no}_{skill['buff_level']}")
        for key in ('RATE_UP_FINAL', 'RATE_RE_FINAL'):
            if key in buff:
                result['BUFF_' + key] += buff[key]
    return result


def _zongpai_inputs(state, tw):
    """Deciphered skills on the live branch, never the saved inactive branch.

    avatar/zongpai:55–77, skill_item:190,216 and zongpai_misc:13–16
    select (school, No, skill_id). dj_xiuwei is the decipher score.
    formula_player 1362 -> 2656 SKILL_ADD_XIUWEI -> 3132 -> 3133.
    SkillZongPaiXiulian:364–385 reads uppercase fields from the separate
    zongpai_xiulian_attr[school_slot_No_state_step]. Its 8160 rows cover
    HP_MAX, MP_MAX, HIT/CRI (+_RE), P/M_DEF, P/M_ATK_MIN/MAX, PVP_DMG_UP/RE
    and MAIN_ATK_MIN/MAX. Only 14 are exact ZONGPAI_* suffixes. No locked
    runtime table or eligible training before skill 160 and rebirth.
    Future training stats belong here, separate from the decipher score.
    """
    from . import p9_zongpai
    root = state.get('zongpai', {})
    if not root.get('ID'):
        return
    school, branch = state['base']['school'], root.get('No')
    row = tw.rows['zongpai_base'].get(root['ID'])
    if not row or (row['school'], row['zongpai_no']) != (school, branch):
        return
    total = 0
    for sid in set(state['skills']['slot']):
        if not positive(sid) or p9_zongpai.active_no(state, sid) != branch:
            continue
        key = school, branch, sid
        cost = tw.rows['zongpai_decipher_costs'].get(key)
        if not cost:
            continue
        book = tw.get('zongpai_skill_stuff', cost['dj_stuff_no'])
        if (book['school'], book['zongpai_no'], book['skill_id']) != key:
            raise TableError('zongpai_skill_stuff', book['id'], reason='skill_contract')
        if state['base']['level'] >= tw.get('stuff_items', book['id'])['level_require']:
            total += book['dj_xiuwei']
    if total:
        yield 'SKILL_ZONGPAI_SCORE', total


def _mask_inputs(state, tw):
    """TW CharacterService:181–191,337–351 shows the gain on acquisition.
    character_face_float:126–155 separates equip_id from the collect panel.
    attr_formula_consts:34. Face 145 has text only, not an MP_MAX column.
    """
    result = Counter()
    for no, item in state.get('character', {}).get('faces', {}).items():
        if not positive(no) or item.get('ID') != no:
            continue
        for name, value in tw.rows['character_face'].get(no, {}).items():
            if type(value) in (int, float) and 'MASK_' + name in _player_leaves():
                result['MASK_' + name] += value
    return result


def ride_talent_multiplier(character, tw):
    """formula_player 2201–2202,2882–2885. Apply once to mounted speed."""
    from .p8_mingge import talent_attr_bonus
    return 1.0 + talent_attr_bonus(character, tw).get('SPD_RIDE_FAST_RATE', 0) / 100.0


def _character_inputs(state, tw):
    """common/misc.character_core_attr_cal:2798–2819, character_tip:187–220."""
    from .p8_mingge import core_attr_cal
    values = state.get('character', {}).get('character_values')
    if not values:
        return
    # attr_formula_consts:280–300. Use prop_name_en, not the output
    # prop_name_value (both attack inputs share CHARACTER_ATK_ADD).
    # CHARACTER_PRO_PEN_A..E have no corresponding core rows. Type 1
    # (buffs[120396_1]) is party inspiration from the leader, not self.
    for key, row in tw.rows['character_core_attr'].items():
        if row['type'] == 0 and key in _player_leaves():
            value = core_attr_cal(tw, key, values)
            if value:
                yield key, value
    if values.get(17):
        yield '_CHARACTER_ID_17_INPUT', values[17]


def formula_inputs(state, tw, *, now=None, config=None):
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
    if state.get('identity', {}).get('attr_cultivate_level'):
        from .b2_xingdang_jail import cultivation_inputs
        inputs.update(cultivation_inputs(state, tw))
    inputs.update(_mask_inputs(state, tw))
    inputs.update(_skill_inputs(tw, base, state['skills']))
    inputs.update(_zongpai_inputs(state, tw))
    inputs.update(_character_inputs(state, tw))
    for key, value in potential.bonuses(state).items():
        inputs['FREE_ADD_' + key] = value
    for key, value in equipment_bonuses(state, tw).items():
        # EQUIP_DMG_DC/WX are panel details without formula inputs.
        if 'EQUIP_' + key in _player_leaves():
            inputs['EQUIP_' + key] = value
    for key, value in secret_book.bonuses(state, tw).items():
        if key in secret_book.BOOK_FIELDS:
            inputs['BOOK_' + key] = value
    from . import b1_skills_wuxue, p9_equip_deep
    if score := p9_equip_deep.worn_teji_xiuwei(state, tw):
        inputs['EQUIP_OWN_SKILL_SCORE'] = score
    for key, value in b1_skills_wuxue.refine_bonuses(state, tw).items():
        inputs['BOOK_' + key] = inputs.get('BOOK_' + key, 0) + value
    # attr_formula_consts:22 ACUPOINT = 'AP_'. AcupointItem.get_attr:54–66
    # uses the current rank only. Read just that root, not the MEMORY_ or
    # DUNWU_ totals. Combine once with the independent active JM points.
    ap = Counter(jingmai.bonuses(state, tw))
    if points := state.get(ACU):
        active = {no: point for no, point in points.items()
                  if point.get('is_unlocked') == 1 and positive(point.get('level'))
                  and (row := tw.rows['acupoints'].get(no)) and row.get('is_open')
                  and point['level'] <= row['level_max']}
        ap.update(b1_skills_wuxue.source_totals({ACU: active}, tw).get('acupoints', {}))
    for key, value in ap.items():
        if key in jingmai.AP_ATTRS:
            inputs['AP_' + key] = value
    now = int(time.time()) if now is None else now
    for key, value in title.title_bonuses(state, tw, now).items():
        inputs['TITLE_' + key] = value
    for key, value in title.equip_buff_bonuses(state, tw, now).items():
        inputs['BUFF_' + key] = value
    passive = equipment.suit_passives(state[WORN], tw, base['school'])
    if 'GP_MAX' in passive:
        inputs['BUFF_GP_MAX'] = inputs.get('BUFF_GP_MAX', 0) + passive['GP_MAX']
    if 'PASSIVE_SKILL_SCORE' in passive:
        inputs['PASSIVE_SKILL_SCORE'] = passive['PASSIVE_SKILL_SCORE']
    if panel_aggregation_enabled(config):
        for key, value in panel_bonuses(state, tw, config=config).items():
            leaf = 'HOME_' + key
            if leaf in _player_leaves() and value:
                inputs[leaf] = inputs.get(leaf, 0) + value
        for leaf, value in _ziwei_passive(state, tw).items():
            inputs[leaf] = inputs.get(leaf, 0) + value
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


def recalculate(state, tw, *, initial=False, config=None):
    """Run in the same detached transaction as inventory, XP and skill edits."""
    base, attr = state['base'], state['attr']
    from .p8_renwuzhi import repair_current_plan
    repair_current_plan(state, tw)
    # Creation, restore and every catalog commit (including rollover and level changes).
    schedule_experience(tw, base)
    potential.sync_points(state, tw)
    now = int(time.time())
    if title.ROOT in state:
        title.prune_expired(state[title.ROOT], tw, now)
    inputs = formula_inputs(state, tw, now=now, config=config)
    values = evaluate(tw, 'player', (*INTEGERS, *STATS), inputs)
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
        sync_achievements(state, tw, now)
        jingmai.sync_unlock_achievements(state, tw, now)


def levelup(actor):
    # main_player.py:289–292 handles the local effect; sync_levelup.py:15 needs No.
    actor.sync(sync_event('Levelup'), {'No': 44}, owner=False)
