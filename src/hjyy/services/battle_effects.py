"""Timed, exclusive and stacking effects used by the TW combat service."""
from typing import NamedTuple

from hjyy.sync.battle import PUBLIC_COUNTERS
from .formula import evaluate
from .tables import TableError

_TS_BASE = 1561910400  # common/consts/buff_consts.TS_BASE
# scene_info.entre_add_buff on the two reviewed maps. Both are hidden
# (buff_service.is_show:200 compares show with buff_consts.BUFF_SHOW=1).
_ENTRY = {31188, 30321}


class Effect(NamedTuple):
    row: object
    start: float
    scene: int
    duration: float
    stacks: int


def fields(effects, innate=()):
    # battle_members/imp_common:7 and buff_item2:35,74,78 use tenths.
    result = {}
    for no, (row, start, _, duration, stacks) in effects.items():
        if no in _ENTRY:
            continue
        data = dict(No=no, level=row['level'], duration=round(duration * 10) if duration else 999999,
                    start_ts=int((start - _TS_BASE) * 10))
        if row.get('buff_level_coefficient'):
            data['charge_level'] = stacks
        result[str(no)] = data
    rows = [*innate, *(effect.row for effect in effects.values())]
    return {'oc_buffs': result, **{k: sum(int(row.get(k, 0)) for row in rows)
                                  for k in PUBLIC_COUNTERS}}


def apply(effects, tw, no, now, scene, *, level=1, duration=None, battle=False, innate=()):
    row = tw.get('buffs', f'{no}_{level}')
    if row.get('No') != no or row.get('level') != level:
        raise TableError('buffs', no, reason='invalid_effect')
    if row.get('add_buff_must_when_battle') and not battle:
        return
    existing = [*innate, *(effect.row for effect in effects.values())]
    if any(no in buff.get('immune_buff_no', ()) or
           row.get('type') in buff.get('immune_buff_type', ())
           and no not in buff.get('ignore_immune_buff_no', ()) for buff in existing):
        return
    if duration is None:
        duration = row.get('rm_param', 0) if row.get('rm_cond') in (1, 8) else 0
    if duration <= 0 and row.get('rm_cond') not in (3, 21):
        raise TableError('buffs', no, reason='unknown_duration')
    stacks = 1
    if no in effects and row.get('buff_level_coefficient'):
        stacks = min(effects[no].stacks + 1, len(row['buff_level_coefficient']))
    for number, old in list(effects.items()):
        if (row.get('group') and row['group'] == old.row.get('group')
                or number in row.get('remove_buff_no', ())
                or old.row.get('type') in row.get('remove_buff_type', ())):
            del effects[number]
    effects[no] = Effect(row, now, scene, duration, stacks)


def enter_scene(effects, tw, scene, now, *, dead):
    """Build the hidden entry effects without projecting or persisting them."""
    result = {no: fx for no, fx in effects.items() if no not in _ENTRY}
    for no in tw.get('scene_info', scene).get('entre_add_buff', ()):
        if no not in _ENTRY:
            continue
        row = tw.get('buffs', f'{no}_1')
        if row.get('show') != 2 or not row.get('change_space_delete') or row.get('rm_cond') != 3:
            raise TableError('buffs', no, reason='invalid_scene_effect')
        if not dead or not row.get('die_delete', 1):
            apply(result, tw, no, now, scene)
    return result


def active(effects, now, scene, *, battle, death=False, casting=False):
    return {no: fx for no, fx in effects.items()
            if not ((fx.duration and now >= fx.start + fx.duration)
                    or fx.row.get('change_space_delete') and scene != fx.scene
                    or death and fx.row.get('die_delete', 1)
                    or casting and fx.row.get('rm_cond') == 8
                    or not battle and fx.row.get('rm_cond') == 21)}


def has(effects, key):
    return any(effect.row.get(key) for effect in effects.values())


def modifier(effects, key):
    value = 0
    for effect in effects.values():
        row = effect.row
        if key in row.get('buff_level_coefficient_name', ()):
            column = row['buff_level_coefficient_name'].index(key)
            value += row['buff_level_coefficient'][effect.stacks - 1][column]
        else:
            value += row.get(key, 0)
    return value


def adjust(attrs, effects, *, player_tw=None):
    if not effects:
        return attrs
    result = dict(attrs)
    for key in ('M_DEF', 'P_DEF'):
        result[key] *= 1 + modifier(effects, key + '_RATE')
    for key in ('RATE_RE_FINAL', 'RATE_RE_CRI', 'M_DMG_RATE_UP', 'P_DMG_RATE_UP'):
        result[key] = attrs.get(key, 0) + modifier(effects, key)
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


def against(tw, attrs, effects, template):
    result = adjust(attrs, effects, player_tw=tw)
    if template.get('base_type') != 'BOSS':
        return result
    # skill[324_1].des_show: each 破敌 layer adds the greater of 8% water
    # attack and 10% healing to magic attack against bosses only.
    power = max(attrs.get('PRO_ATK_E', 0) * .08, attrs.get('PRO_ATK_F', 0) * .10)
    bonus = power * modifier(effects, 'YM_MATK')
    return dict(result, RATE_UP_CRI=result['RATE_UP_CRI'] + modifier(effects, 'BOSS_RATE_UP_CRI'),
                M_ATK_MIN=result['M_ATK_MIN'] + bonus, M_ATK_MAX=result['M_ATK_MAX'] + bonus)
