"""TW 63.1.1.79 inputs for formula_player and formula_monster combat nodes."""
from dataclasses import dataclass
import math

from hjyy.sync.schema import View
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


def player_attrs(tw, actor):
    # The live snapshot contains equipment and growth. Old training documents
    # without combat attributes use the same school's zero-rebirth table row.
    level, school = actor.body.level, actor.body.school
    attrs = dict(tw.get('avatar_attrs', f'{school}_{level}_0'))
    attrs.update(actor.properties.snapshot_root('attr', View.OWNER))
    attrs.update(level=level, m_school=school)
    return attrs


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


def calculate(tw, kind, attacker, victim, skill, growth, point, *, random_float=None):
    """Resolve once on server data. Each random judgement is reused for the amount."""
    if (point['skill_id'] != skill['id'] or growth['id'] != skill.get('main_skill', skill['id'])
            or not 0 < point['damage_pct'] <= 1):
        raise TableError('hit_points', point['sid'], reason='mismatched_skill')
    # A combat snapshot supplies AA/BB directly. Missing temporary modifiers
    # are zero. The graph's baseline elemental multipliers are one.
    leaves = {v[1]: int(v[1].startswith('AA.C_PRO_ATK_'))
              for v in graphs()[kind]['nodes']
              if v[0] == 'NameExpr' and v[1].startswith(('AA.', 'BB.'))}
    leaves.update(_side(tw, 'AA', attacker))
    leaves.update(_side(tw, 'BB', victim))
    for row in (skill, growth):
        for key, value in row.items():
            if key.startswith('SKILL_') or key == 'atk_type':
                leaves['C_' + key] = value
    leaves.update(sid=skill['id'], mid=0, level=attacker['level'], school=attacker.get('m_school', 0),
                  IS_PVE=1, DAMAGE_FINAL_RATIO=1, FENTAN_RATE=1,
                  SKILL_DAMAGE_PCT=1, HIT_DAMAGE_PCT=point['damage_pct'])

    if kind == 'player':
        school = attacker.get('m_school', attacker.get('school'))
        leaves.update(school=school, school_level=f"{school}_{attacker['level']}_0")

    def run(*names):
        return evaluate(tw, kind, names, leaves, random_float=random_float)

    if kind == 'monster':
        result = run('IS_CRI', 'IS_BLOCK', 'DAMAGE_FINAL')
        return Hit(int(result['DAMAGE_FINAL']), bool(result['IS_CRI']), bool(result['IS_BLOCK']), False)
    if skill.get('type') == 6:
        crit = run('IS_HEAL_CRI')['IS_HEAL_CRI']
        leaves['IS_HEAL_CRI'] = crit
        return Hit(int(run('HEAL_HP')['HEAL_HP']), bool(crit), False, True)
    check = run('OUT_IS_BLOCK', 'OUT_IS_CRI')
    leaves.update(IS_CRI=check['OUT_IS_CRI'], IS_BLOCK=check['OUT_IS_BLOCK'])
    return Hit(int(run('DAMAGE_FINAL')['DAMAGE_FINAL']),
               bool(leaves['IS_CRI']), bool(leaves['IS_BLOCK']), False)


def within(origin, target, horizontal, vertical):
    x, y, z = target
    a, b, c = origin
    top, bottom = vertical
    return bottom < y - b < top and math.hypot(x - a, z - c) < horizontal
