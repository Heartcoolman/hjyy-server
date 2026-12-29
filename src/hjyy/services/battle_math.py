"""TW 63.1.1.79 inputs for formula_player and formula_monster combat nodes."""
from dataclasses import dataclass
from functools import cache
import math

from hjyy.sync.schema import View
from . import draft_policy
from .formula import evaluate, graphs
from .tables import TableError

_MONSTER_ATTRS = (
    'HP_MAX MP_MAX P_ATK_MIN P_ATK_MAX M_ATK_MIN M_ATK_MAX P_DEF M_DEF '
    'HIT HIT_RE HIT_RE_RATE CRI CRI_RE RATE_UP_CRI RATE_RE_CRI RATE_UP_FINAL RATE_RE_FINAL '
    'PCT_MAXHP PCT_CURHP DIR_HP_DMG DIR_HP_RED PRO_ATK_A PRO_ATK_B PRO_ATK_C PRO_ATK_D '
    'PRO_ATK_E PRO_ATK_F PRO_DEF_A PRO_DEF_B PRO_DEF_C PRO_DEF_D PRO_DEF_E PRO_PEN_A '
    'PRO_PEN_B PRO_PEN_C PRO_PEN_D PRO_PEN_E'
).split()


def monster_attrs(tw, template):
    # MO_X4_* is the instance correction layer. An explicit placement without
    # an instance override uses the unscaled level × prototype × template.
    leaves = {v[1]: 1 for v in graphs()['monster']['nodes']
              if v[0] == 'NameExpr' and v[1].startswith('MO_X4_')}
    leaves.update(sys_d_name='monsters', monster_id=template['No'], monster_level=template['level'])
    attrs = evaluate(tw, 'monster', _MONSTER_ATTRS, leaves)
    cap = int(attrs['HP_MAX'])
    if not 0 < cap < 2**31:
        raise TableError('monsters', template['No'], 'HP_MAX', 'invalid_health')
    attrs.update(HP=cap, HP_MAX=cap, level=template['level'])
    return attrs


def player_attrs(actor):
    # Growth, skills and equipment are committed with the owner snapshot.
    attrs = dict(actor.properties.snapshot_root('attr', View.OWNER))
    try:
        base = actor.properties.snapshot_root('base', View.OWNER)
    except (KeyError, AttributeError):
        base = {}
    attrs.update(level=actor.body.level, m_school=actor.body.school,
                 old_school=base.get('old_school', getattr(actor.body, 'old_school', 0)))
    return attrs


@cache
def _modifiers(kind):
    # The live AA/BB snapshots already include all permanent contributions.
    # Do not follow a missing modifier back into the other actor's formulas.
    return {node[1]: 0 for node in graphs()[kind]['nodes']
            if node[0] == 'NameExpr' and node[1].startswith(('AA.', 'BB.'))}


def battle_config(world):
    return getattr(getattr(world, 'app', None), 'config', None)


def is_pvp_space(tw, scene):
    """TW common/space_common.py:46–53,760–860,1510,1533.

    SpaceTag.is_pvp_space includes arena prepare/battle, battlefield and
    the three guild/force types. Zhulu (45) and Jianzhong (40) are absent.
    """
    return tw.rows.get('scene_info', {}).get(scene, {}).get('space_type') in (5, 6, 17, 7, 30, 77)


def elemental_inputs(attacker, growth):
    return tuple(letter for letter in 'ABCDE'
                 if attacker.get('PRO_ATK_' + letter) or growth.get('SKILL_ADD_ATK_' + letter))


def elements(tw, attacker, growth, *, config=None):
    """Resolve formula_player 2792–2796 without modifying the actor or TW rows."""
    school = attacker.get('m_school', attacker.get('school'))
    if 'school_c_pro_atk' in tw.rows:
        result = {}
        for letter in elemental_inputs(attacker, growth):
            field = 'C_PRO_ATK_' + letter
            row = tw.get('school_c_pro_atk', school)
            if field not in row:
                raise TableError('school_c_pro_atk', school, field, 'missing_formula_field')
            result['AA.' + field] = row[field]
        return result

    # SERVER_DRAFT_POLICY (server-only draft). second_school_consts.py:71
    # identifies the main element, not its weight. Never guess a missing origin.
    if getattr(config, 'draft_kill_rewards', False) is not True:
        return None
    rule = draft_policy.load()['elemental_damage']
    if rule['enabled'] is not True or type(school) is not int:
        return None
    origin = attacker.get('old_school', 0) if school in tw.rows.get('second_school_base_config', {}) else school
    if type(origin) is not int:
        return None
    primary = tw.rows.get('school_attrs_summary', {}).get(origin, {}).get('pro_atk_type')
    if primary not in ('PRO_ATK_A', 'PRO_ATK_B', 'PRO_ATK_C', 'PRO_ATK_D', 'PRO_ATK_E'):
        return None
    return {'AA.C_PRO_ATK_' + letter: rule['primary_coefficient'] if letter == primary[-1]
            else rule['secondary_coefficient'] for letter in 'ABCDE'}


def _side(tw, side, attrs):
    scale = tw.get('battle_params', attrs['level'])
    values = dict(CRI_PARA=scale['cri_rate_para'], HIT_PARA=scale['hit_rate_para'],
                  PVP_DMG_PARA=scale['pvp_dmg_rate_para'], HEAL_CRI_PARA=scale['heal_cri_rate_para'])
    values.update(attrs)
    return {side + '.' + key: value for key, value in values.items()}


@dataclass(frozen=True, slots=True)
class Hit:
    amount: int
    critical: bool
    blocked: bool
    heal: bool


def _rate(value):
    return value if (type(value) in (int, float) and not isinstance(value, bool)) else 0


def attack_kind(tw, school, old_school=0):
    """second_school_consts:55. Only a formal change moves the source to old_school."""
    origin = old_school if school in tw.rows.get('second_school_base_config', {}) else school
    return 2 if tw.rows['school_attrs_summary'].get(origin, {}).get('atk_type') == 2 else 1


def _authored_ratio(tw, point):
    if 'field' in point:
        # Only the exact archived row selected by battle_fields._resolve_cast.
        # Neither the cue ID nor a client-supplied copy authorizes extra power.
        sid, field = point.get('sid'), point['field']
        ratio = point.get('damage_pct')
        return (type(sid) is str and field is not None and field is tw.rows['magic_fields'].get(sid)
                and field.get('id') == sid and field.get('use_skill_num') == point.get('skill_id')
                and type(ratio) in (int, float) and ratio == field.get('use_skill_num_per')
                and 1 < ratio < math.inf)
    # hit_points[606_1_60603] is a double hit. A different cue, a magic field
    # or an amended row must never inherit this exception.
    return (point.get('sid') == '606_1_60603' and point.get('damage_pct') == 2.0
            and point == tw.rows['hit_points'].get(point['sid']))


def calculate(tw, kind, attacker, victim, skill, growth, point, *, boss=False, pvp=False, scene=None,
              random_float=None, config=None):
    """Resolve once on server data. Each random judgement is reused for the amount."""
    from .dungeon import verified_boss_hit
    if (point['skill_id'] not in (skill['id'], skill.get('skill_id'))
            or growth['id'] != skill.get('main_skill', skill['id'])
            or not (0 < point['damage_pct'] <= 1 or kind == 'player' and _authored_ratio(tw, point)
                    or kind == 'monster' and boss
                    and growth is skill and verified_boss_hit(tw, skill, point))):
        raise TableError('hit_points', point['sid'], reason='mismatched_skill')
    leaves = _modifiers(kind) | _side(tw, 'AA', attacker) | _side(tw, 'BB', victim)
    field = point.get('field')
    prefix = 'MF_' if field else 'C_'
    for row in (skill, growth, field or {}):
        for key, value in row.items():
            if key.startswith('SKILL_') or key == 'atk_type':
                leaves[prefix + key] = value
    ratio = 1 + (_rate(skill.get('boss_damage_rate')) if boss else 0)
    if boss:
        ratio += _rate(attacker.get('boss_dmg_increase_rate'))
        ratio *= max(0.0, 1.0 - _rate(victim.get('boss_dmg_re_rate')))
    if kind == 'monster' and _rate(victim.get('GP')) <= 0:
        ratio *= max(0.0, 1.0 - _rate(victim.get('rate_re_final_no_gp')))
    leaves.update(sid=0 if field else skill['id'], mid=field['no'] if field else 0,
                  # formula_player 2641/2700/2789, formula_monster 1041.
                  level=attacker['level'], IS_PVE=int(not pvp), IS_PVP=int(pvp), FENTAN_RATE=1,
                  SKILL_DAMAGE_PCT=skill.get('_xuli_ratio', 1),
                  DAMAGE_FINAL_RATIO=ratio,
                  MF_DAMAGE_PCT=point['damage_pct'], HIT_DAMAGE_PCT=point['damage_pct'])

    if kind == 'player':
        school = attacker.get('m_school', attacker.get('school'))
        formal = school in tw.rows.get('second_school_base_config', {})
        adaptive = skill.get('atk_type') == 10 or (field and field.get('atk_type') == 10)
        origin = attack_kind(tw, school, attacker.get('old_school')) if formal or adaptive else 0
        variant = origin if formal else 0
        leaves.update(school=school, school_level=f"{school}_{attacker['level']}_{variant}")
        if adaptive:
            leaves.update(IS_P_SCHOOL=int(origin == 1), IS_M_SCHOOL=int(origin == 2))

    def run(*names):
        return evaluate(tw, kind, names, leaves, random_float=random_float)

    if kind == 'monster':
        if victim.get('MUST_HIT_RE'):
            leaves['IS_BLOCK'] = 1
        result = run('IS_CRI', 'IS_BLOCK', 'DAMAGE_FINAL')
        return Hit(int(result['DAMAGE_FINAL']), bool(result['IS_CRI']),
                   bool(leaves.get('IS_BLOCK') or result['IS_BLOCK']), False)
    if skill.get('type') == 6:
        # M_ATK_HEAL[3189] selects a separate roll by map, including self-heals.
        leaves['IS_PVP_SPACE'] = int(is_pvp_space(tw, scene))
        # HEAL_HP already carries a generic BB.BEHEAL_RATE_UP leaf; apply the
        # victim's assembled rate explicitly without double counting.
        beheal = _rate(victim.get('BEHEAL_RATE_UP'))
        leaves['BB.BEHEAL_RATE_UP'] = 0
        crit = run('IS_HEAL_CRI')['IS_HEAL_CRI']
        leaves['IS_HEAL_CRI'] = crit
        raw = run('HEAL_HP')['HEAL_HP']
        amount = max(0, int(raw * max(0.0, 1.0 + beheal)))
        return Hit(amount, bool(crit), False, True)
    coefficients = elements(tw, attacker, growth, config=config)
    if coefficients is None:
        # formula_player 3270: PRO_DMG + DIR_DMG + SKILL_EXTRA_DMG. Keep the
        # verified summands independent of unavailable school coefficients.
        parts = run('DIR_DMG', 'SKILL_EXTRA_DMG')
        leaves['ADD_DAMAGE_BASE'] = parts['DIR_DMG'] + parts['SKILL_EXTRA_DMG']
    else:
        leaves.update(coefficients)
    leaves['MUST_CRI'] = int(bool(attacker.get('MUST_CRI')))
    check = run('OUT_IS_BLOCK', 'OUT_IS_CRI')
    leaves.update(IS_CRI=check['OUT_IS_CRI'], IS_BLOCK=1 if victim.get('MUST_HIT_RE') else check['OUT_IS_BLOCK'])
    return Hit(int(run('DAMAGE_FINAL')['DAMAGE_FINAL']),
               bool(leaves['IS_CRI']), bool(leaves['IS_BLOCK']), False)


def within(origin, target, horizontal, vertical):
    x, y, z = target
    a, b, c = origin
    top, bottom = vertical
    return bottom < y - b < top and math.hypot(x - a, z - c) < horizontal
