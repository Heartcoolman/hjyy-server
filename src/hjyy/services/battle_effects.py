"""Timed, exclusive and stacking effects used by the TW combat service."""
import logging
from typing import NamedTuple

from hjyy.sync.battle import PUBLIC_COUNTERS
from hjyy.sync.growth import STATS
from .formula import evaluate
from .tables import positive

_LOG = logging.getLogger(__name__)
_RATE_KEYS = ('RATE_RE_FINAL', 'RATE_RE_CRI', 'RATE_UP_CRI', 'M_DMG_RATE_UP',
              'P_DMG_RATE_UP', 'BEHEAL_RATE_UP', 'boss_dmg_re_rate',
              'boss_dmg_increase_rate', 'rate_re_final_no_gp', 'REDUCE_GP_DAMAGE')
_TS_BASE = 1561910400  # common/consts/buff_consts.TS_BASE


class Effect(NamedTuple):
    row: object
    start: float
    scene: int
    duration: float
    stacks: int
    source_guid: int | None = None
    suit_until: float = 0  # stage alongside the effect, survive its removal in Combat
    entry: bool = False
    shield_remaining: float | None = None  # staged with transient monster effects
    damage_total: int = 0  # server HP loss, once per damage_all cue


def transferable(row):
    """server-only draft. Scene entry, form, off-battle and offline-only
    cleanup flags are authoritative. Only finite windows are checkpointed.
    """
    return (not row.get('offline_delete')
            and not row.get('change_space_delete') and not row.get('change_battle_space_delete')
            and not row.get('TY_SCHOOL_SKILL_MAKEUP') and row.get('rm_cond') != 21)


def fields(effects, innate=()):
    # battle_members/imp_common:7 and buff_item2:35,74,78 use tenths.
    result = {}
    for no, effect in effects.items():
        row, start, duration, stacks = effect.row, effect.start, effect.duration, effect.stacks
        if effect.entry:
            continue
        level = row.get('level')
        if type(level) is not int:
            level = 1
        data = dict(No=no, level=level, duration=round(duration * 10) if duration else 999999,
                    start_ts=int((start - _TS_BASE) * 10))
        if row.get('buff_level_coefficient'):
            data['charge_level'] = stacks
        result[str(no)] = data
    rows = [*innate, *(effect.row for effect in effects.values())]
    return {'oc_buffs': result, **{k: sum(int(row.get(k) or 0) for row in rows)
                                  for k in PUBLIC_COUNTERS}}


def apply(effects, tw, no, now, scene, *, level=1, duration=None, battle=False, innate=(), source_guid=None,
          zongpai_no=-1):
    rows = tw.rows.get('buffs', {})
    if zongpai_no > 0:
        from .p9_zongpai import effect_row
        row = effect_row(tw, 'buffs', no, zongpai_no, level=level)
        if row:
            no = row['No']
    else:
        row = rows.get(f'{no}_{level}')
    if (row is None or row.get('No') != no
            or row.get('level') not in (None, level)):
        _LOG.warning('buff row unavailable: %s_%s', no, level)
        return
    if row.get('add_buff_must_when_battle') and not battle:
        return
    existing = [*innate, *(effect.row for effect in effects.values())]
    if any(no in buff.get('immune_buff_no', ()) or
           row.get('type') in buff.get('immune_buff_type', ())
           and no not in buff.get('ignore_immune_buff_no', ()) for buff in existing):
        return
    if type(duration) not in (int, float) or isinstance(duration, bool) or duration <= 0:
        rm_param = row.get('rm_param')
        if (type(rm_param) in (int, float) and not isinstance(rm_param, bool)
                and rm_param > 0):
            duration = float(rm_param)
        elif row.get('rm_cond') == 1 and rm_param is None:
            duration = 5.0
        else:
            duration = 0.0
    stacks = 1
    if no in effects and row.get('buff_level_coefficient'):
        stacks = min(effects[no].stacks + 1, len(row['buff_level_coefficient']))
    for number, old in list(effects.items()):
        if (row.get('group') and row['group'] == old.row.get('group')
                or number in row.get('remove_buff_no', ())
                or old.row.get('type') in row.get('remove_buff_type', ())):
            del effects[number]
    effects[no] = Effect(row, now, scene, duration, stacks, source_guid)


def enter_scene(effects, tw, scene, now, *, dead):
    """Build the hidden entry effects without projecting or persisting them."""
    # buff_service.is_show:200 treats BUFF_SHOW=1 as visible. Only hidden,
    # scene-bound rows have this lifetime. Other modes and missing levels
    # (including a missing level-one row in this archive) stay unsupported.
    result = {no: fx for no, fx in effects.items() if not fx.entry}
    for no in tw.get('scene_info', scene).get('entre_add_buff') or ():
        row = tw.rows['buffs'].get(f'{no}_1')
        if (not row or row.get('No') != no or row.get('level') != 1
                or row.get('show') != 2 or row.get('change_space_delete') != 1
                or row.get('rm_cond') != 3 or dead and row.get('die_delete', 1)):
            continue
        previous = result.get(no)
        apply(result, tw, no, now, scene)
        if result.get(no) is not previous:
            result[no] = result[no]._replace(entry=True)
    return result


def active(effects, now, scene, *, battle, death=False, casting=False):
    return {no: fx for no, fx in effects.items()
            if not ((fx.duration and now >= fx.start + fx.duration)
                    or fx.row.get('change_space_delete') and scene != fx.scene
                    or death and fx.row.get('die_delete', 1)
                    or casting and fx.row.get('rm_cond') in (7, 8)
                    or not battle and fx.row.get('rm_cond') == 21)}


def purge_control(effects):
    """Remove removable control effects when a decontrol skill is cast."""
    return {no: fx for no, fx in effects.items()
            if not ((fx.row.get('control') or fx.row.get('fb_skill') or fx.row.get('fb_move'))
                    and not fx.entry)}


def _number(value):
    return value if (type(value) in (int, float) and not isinstance(value, bool)
                     and value > 0) else 0


def prune_shields(effects, shields, gp_shields):
    for pool in (shields, gp_shields):
        for no in pool.keys() - effects.keys():
            del pool[no]


def _hp_shield_terms(row):
    """TW buffs: only amount sources, never flags, cooldowns or break triggers."""
    fixed = _number(row.get('hp_shield'))
    maximum = _number(row.get('hp_per_shield')) + _number(row.get('self_hp_per_shield'))
    # skill.des_show for 痴人说梦 specifies a fraction of missing HP at cast.
    # No TW client/common reader defines the tuple's second value. Do not
    # assume a floor, a cap or an additional flat shield (server-only draft).
    pair = row.get('lost_hp_per_shield')
    lost = _number(pair[0]) if type(pair) in (tuple, list) and len(pair) == 2 else 0
    # 琉璃护盾: the named unmodified stat times the authored multiplier.
    stat = row.get('atk_per_shield_name')
    scale = _number(row.get('atk_per_shield')) if type(stat) is str and stat else 0
    if fixed or maximum or lost or scale:
        return fixed, maximum, lost, stat, scale


def _damage_shield(effect):
    # buff_consts: SHIELD_TYPE_SKILL_RATE=5, COND_TYPE_TIME_OR_SHIELD=9.
    # passive_skills 90103/90107 describe the damage fraction. No client
    # reader establishes a cap from shield_up_val or additional stacking.
    if effect.damage_total > 0 and effect.row.get('shield_type') == 5:
        return effect.damage_total * _number(effect.row.get('shield_type_param5'))
    return 0


def _shield_actions(tw):
    from .tw_data import generation_index

    def build():
        return frozenset(point['skill_id'] for point in tw.rows['hit_points'].values()
                         for spec in point.get('buffs') or ()
                         if spec and spec.get('target') == 1 and spec.get('damage_all') == 1
                         and tw.rows['buffs'].get(f"{spec.get('no')}_1", {}).get('shield_type') == 5)

    return generation_index(tw, 'battle.damage_shield_actions', None, build)


def _linked_attack(tw, effects, number, now, scene):
    """Resolve an existing one-use, server-owned card effect. No client tier."""
    for effect in effects.values():
        row = effect.row
        if (row.get('other_skill_replace_limit') != 1 or effect.scene != scene
                or now < effect.start or effect.duration and now >= effect.start + effect.duration):
            continue
        level = row['level']
        passive = tw.rows['passive_skills'].get(f"{row.get('add_new_buff_condition')}_{level}")
        transitions = row.get('skill_replace_trans_addbuff', ())
        if (not passive or len(transitions) != 1 or passive.get('buff_level') != level
                or passive.get('buff_id') != (row['No'], *transitions)
                or transitions[0] in effects or number not in _shield_actions(tw)):
            continue
        for pairs in row.get('other_skill_replace', ()):
            for original, replacement in zip(pairs[::2], pairs[1::2]):
                if replacement == number:
                    return original, level, transitions[0]


def linked_attack(tw, actor, row, effects, skills, now):
    """Combat.begin adapter for an already authorized enhanced normal attack.

    renwuzhi_card_manager:208-244 assigns both skill and passive the
    link's level. Never install a learned slot, or infer a passive from an
    equipped plan ID. The caller still validates scene, target and costs.
    """
    from . import p9_guanshan, skill_panel
    number = row['id']
    link = _linked_attack(tw, effects, number, now, actor.body.spaceno)
    if not link or row.get('graph') != 'rwz_graph' or row.get('school') != actor.body.school:
        return None, skills
    original, level, _ = link
    panel = skill_panel.native(tw, actor.body.school, original)
    if (not panel or panel.get('skill_slot') != 'attack' or original not in skills.get('slot', ())
            or not positive(skills.get(original, {}).get('_level'))
            or f'{number}_{level}' not in tw.rows['skill_dmg']):
        return None, skills
    return p9_guanshan.CombatSkill(row, row, panel), {**skills, number: {'_level': level}}


def consume_link(tw, effects, additions, number, now, scene):
    if link := _linked_attack(tw, effects, number, now, scene):
        _, level, cooldown = link
        apply(additions, tw, cooldown, now, scene, level=level, battle=True)


def init_shields(effects, attrs, shields, gp_shields, spent_gp=()):
    """Create remaining shield pools for newly active buffs and prune stale ones."""
    prune_shields(effects, shields, gp_shields)
    hp_max = _number(attrs.get('HP_MAX'))
    for no, effect in effects.items():
        row = effect.row
        if no not in shields and (terms := _hp_shield_terms(row)):
            fixed, maximum, lost, stat, scale = terms
            total = fixed + maximum * hp_max
            if scale:
                total += scale * _number(attrs.get(stat))
            hp = attrs.get('HP')
            if lost and hp_max and type(hp) in (int, float) and 0 <= hp < hp_max:
                total += lost * (hp_max - hp)
            # Zero is a snapshot too. Taking a hit later must not turn a
            # full-health cast into a new shield during the same buff.
            shields[no] = total
        elif no not in shields and (amount := _damage_shield(effect)):
            shields[no] = amount
        if no not in gp_shields and (no, effect.start) not in spent_gp:
            gp = _number(row.get('GP_shield'))
            if gp > 0:
                gp_shields[no] = gp


def pending_shields(effects, shields, gp_shields, spent_gp=()):
    """Whether effects contain shield pools that still need synchronization."""
    if any(no not in effects for no in shields):
        return True
    if any(no not in effects for no in gp_shields):
        return True
    for no, effect in effects.items():
        row = effect.row
        if no not in shields and (_hp_shield_terms(row) or _damage_shield(effect)):
            return True
        if (no not in gp_shields and (no, effect.start) not in spent_gp
                and _number(row.get('GP_shield'))):
            return True
    return False


def absorb_damage(effects, shields, amount, tw, now, scene, *, battle=True, shield_bonus=0):
    """Absorb damage with HP shields, break depleted buffs, return overflow."""
    remaining = amount if amount and amount > 0 else 0
    broken = []
    if remaining <= 0:
        return remaining, broken
    # buffs[68026_1].description identifies 0.15 as +15% *against
    # shields*. Spend the equivalent ordinary damage, never boost HP loss.
    factor = 1 + _number(shield_bonus)
    for no in list(shields):
        if remaining <= 0:
            break
        if no not in effects:
            del shields[no]
            continue
        value = shields.get(no, 0)
        if value <= 0:
            continue
        if remaining * factor < value:
            shields[no] = value - remaining * factor
            remaining = 0
            break
        remaining -= value / factor
        del shields[no]
        effect = effects.pop(no, None)
        broken.append(no)
        if effect is None:
            continue
        row = effect.row
        ids = row.get('shield_break_buff_id') or ()
        if type(ids) not in (tuple, list):
            ids = (ids,)
        times = row.get('shield_break_buff_time') or ()
        if type(times) not in (tuple, list):
            times = (times,)
        for index, number in enumerate(ids):
            if not positive(number):
                continue
            duration = times[index] if index < len(times) else None
            apply(effects, tw, number, now, scene, duration=duration, battle=battle)
    return remaining, broken


def has(effects, key):
    return any(effect.row.get(key) for effect in effects.values())


def modifier(effects, key):
    value = 0
    for effect in effects.values():
        row = effect.row
        if key in row.get('buff_level_coefficient_name', ()):
            column = row['buff_level_coefficient_name'].index(key)
            value += row['buff_level_coefficient'][effect.stacks - 1][column]
        elif row.get('No') in (8125, 16021) and effect.stacks > 1:
            # buffs[8125,16021] expose the per-stack percentage directly.
            value += (row.get(key) or 0) * effect.stacks
        else:
            value += row.get(key) or 0
    return value


def adjust(attrs, effects, *, player_tw=None):
    if not effects:
        return attrs
    result = dict(attrs)
    for key, rates in (
            ('M_DEF', ('M_DEF_RATE',)), ('P_DEF', ('P_DEF_RATE',)),
            ('P_ATK_MIN', ('P_ATK_RATE', 'P_ATK_MIN_RATE')),
            ('P_ATK_MAX', ('P_ATK_RATE', 'P_ATK_MAX_RATE')),
            ('M_ATK_MIN', ('M_ATK_RATE', 'M_ATK_MIN_RATE')),
            ('M_ATK_MAX', ('M_ATK_RATE', 'M_ATK_MAX_RATE'))):
        rate = sum(modifier(effects, name) for name in rates)
        result[key] = result.get(key, 0) * max(0.0, 1 + rate)
    for key in _RATE_KEYS:
        result[key] = attrs.get(key, 0) + modifier(effects, key)
    if 16783 in effects:
        # The elemental component reads AA.PRO_ATK_{A..E}_DMG_UP.
        for letter in 'ABCDE':
            key = f'PRO_ATK_{letter}_DMG_UP'
            result[key] = attrs.get(key, 0) + effects[16783].row.get(key, 0)
    if 16689 in effects:
        result['CRI_RATE_UP'] = attrs.get('CRI_RATE_UP', 0) + effects[16689].row['CRI_RATE']
    elif 16688 in effects and player_tw is not None:
        row = effects[16688].row
        number = row['next_atk_stun_para'][0]
        bonus = player_tw.get('buffs', f"{number}_{row['level']}")['CRI_RATE']
        result['CRI_RATE_UP'] = attrs.get('CRI_RATE_UP', 0) + bonus
    # Timed equipment passives from passive_skills condition 78.
    for no in (520129, 520133, 520137):
        if no in effects:
            for key in ('M_DMG_RATE_RE', 'P_DMG_RATE_RE', 'MUST_HIT_RE'):
                if value := effects[no].row.get(key):
                    result[key] = result.get(key, 0) + value
    for key in STATS:
        if key in ('RATE_RE_FINAL', 'RATE_RE_CRI', 'RATE_UP_CRI', 'RATE_UP_FINAL'):
            continue
        bonus = modifier(effects, key)
        if bonus:
            result[key] = result.get(key, 0) + bonus
    base, bonus = attrs.get('RATE_UP_FINAL', 0), modifier(effects, 'RATE_UP_FINAL')
    if player_tw is not None and bonus:
        # The saved growth projection already accounts for school and gear.
        # Reuse the player cap without applying it to monster templates.
        result.update(evaluate(player_tw, 'player', ('RATE_UP_FINAL',), {
            'STEADY_RATE_UP_FINAL': base, 'BUFF_RATE_UP_FINAL': bonus,
        }))
    else:
        result['RATE_UP_FINAL'] = base + bonus
    return result


def is_boss(template):
    # monsters[81052,81091] use lowercase. 18012 (boss召唤物) is a summon.
    return template.get('base_type') in ('BOSS', 'boss')


def against(tw, attrs, effects, template):
    result = adjust(attrs, effects, player_tw=tw)
    if not is_boss(template):
        return result
    # skill[324_1].des_show: each 破敌 layer adds the greater of 8% water
    # attack and 10% healing to magic attack against bosses only.
    power = max(attrs.get('PRO_ATK_E', 0) * .08, attrs.get('PRO_ATK_F', 0) * .10)
    bonus = power * modifier(effects, 'YM_MATK')
    critical = result['RATE_UP_CRI'] + result.get('BOSS_RATE_UP_CRI', 0) + modifier(effects, 'BOSS_RATE_UP_CRI')
    return dict(result, RATE_UP_CRI=critical,
                M_ATK_MIN=result['M_ATK_MIN'] + bonus, M_ATK_MAX=result['M_ATK_MAX'] + bonus)
