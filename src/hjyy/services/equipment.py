"""TW equipment instances. The developer grant never takes client attributes."""
from bisect import bisect_right
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from random import randint, random

from hjyy.protocol.entity_id import new_id
from hjyy.sync.equipment import ATTRS, BAG, WORN
from hjyy.sync.p9_equip_deep import EQUIPS_DATA_CHILDREN, iter_items
from hjyy.sync.live import FieldError
from . import equip_gems, equip_refine, equip_upgrade
from .tables import positive


def _require(condition, reason):
    if not condition:
        raise FieldError((BAG,), reason)


def initialize(state, tw):
    # avatar/stuffs.EquipStuffs.get_sys_d_initial_cap:893.
    if BAG not in state and WORN not in state:
        state[BAG] = {'capacity': tw.get('stuff_config', 1)['initial_num']}
        state[WORN] = {}


def _template(tw, no):
    row = tw.get('equips', no)
    slot = row.get('subtype')
    # EquipService.take_on_equips_one_key:821 uses subtypes 1..12 as slots.
    _require(row.get('id') == no and row.get('type') == 1 and row.get('wraplimit') == 1
             and slot in range(1, 13) and tw.get('equip_type_name', slot)['equip_subtype_no'] == slot
             and positive(row.get('durability')) and row.get('bind_type') in (1, 2)
             and not row.get('is_wjb'), 'unsupported_equipment')
    return row


def _attributes(row, saved=None):
    # Equip.init_base_attr:190, EquipAttrManager.equip_random_attr_value:750
    # and _equip_attr_restrict:780. Restore checks the roll without rerolling.
    attrs, rates = {}, {}
    for key in ATTRS:
        low, high = row.get(key + '_MIN'), row.get(key + '_MAX')
        if not low or not high:
            continue
        if key in ('P_ATK_MAX', 'M_ATK_MAX'):
            low = max(low, attrs.get(key[:-3] + 'MIN', low))
        low, high = sorted((low, high))
        _require(type(low) is int and type(high) is int and low > 0, 'unsupported_attribute')
        value = randint(low, high) if saved is None else saved.get(key)
        _require(type(value) is int and low <= value <= high, 'invalid_attribute')
        factor = 1.0 if value == high else (value - low) / (high - low)
        rat = key + '_rat'
        bottom, top = row.get(rat + '_MIN'), row.get(rat + '_MAX')
        _require(type(bottom) in (int, float) and type(top) in (int, float), 'missing_rate')
        rates[key] = rates[rat] = factor
        if value:
            attrs[key] = value
            scaled = Decimal.from_float(bottom + (top - bottom) * factor)
            attrs[rat] = float(scaled.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP))
    _require(bool(attrs), 'missing_attributes')
    return attrs, rates


def _entry(row, saved=None):
    # Equip.__init__:143, set_bind:185. New equipment starts unenhanced.
    attrs, rates = _attributes(row, saved)
    return dict(No=row['id'], bind=int(row['bind_type'] == 2), durability=row['durability'],
                durability_max=row['durability'], base_attr_initialized=1,
                BASE_ATTR=attrs, BASE_ATTR_RATE=rates)


def _free(bag):
    used = {item['index'] for key, item in bag.items() if key != 'capacity'}
    for index in range(bag['capacity']):
        if index not in used:
            return index
    raise FieldError((BAG,), 'bag_full')


def grant(state, tw, number):
    bag = state[BAG]
    item = _entry(_template(tw, number))
    item['index'] = _free(bag)
    key = new_id().hex()
    bag[key] = item
    return key


def _eligible(base, row):
    # avatar/equips.Equip.can_equip:929.
    school = row.get('school_require', 0)
    _require((school <= 0 or school == base['school'])
             and base['level'] >= row.get('level_require', 0), 'cannot_equip')


def validate(state, tw):
    bag, worn = state.get(BAG), state.get(WORN)
    _require(isinstance(bag, dict) and isinstance(worn, dict), 'invalid_equipment_bag')
    cfg = tw.get('stuff_config', 1)
    cap = bag.get('capacity')
    _require(type(cap) is int and cfg['initial_num'] <= cap <= cfg['num_cap']
             and (cap - cfg['initial_num']) % 5 == 0
             and not bag.keys() & worn.keys(), 'invalid_equipment_bag')
    for container in (bag, worn):
        slots = set()
        for key, item in iter_items(container):
            if container is bag:
                from .p12_pvp_guild_gaps import validate_bank_life_item
                if validate_bank_life_item(tw, bag, item, slots):
                    continue
            row = _template(tw, item.get('No'))
            _require('BASE_ATTR' in item, 'missing_attributes')
            expected = _entry(row, item['BASE_ATTR'])
            # services/equip_repair wears both values down from the template durability.
            durability, ceiling = item.get('durability'), item.get('durability_max')
            _require(type(durability) is int and type(ceiling) is int
                     and 0 <= durability <= ceiling <= row['durability'], 'invalid_durability')
            expected.update(durability=durability, durability_max=ceiling)
            expected.update(equip_upgrade.saved_fields(item, tw, row))
            expected.update(equip_refine.saved_fields(item, tw, row))
            expected.update(equip_gems.saved_fields(item, tw, row, state))
            # Lazy: equip_rebuild imports equipment for its shared attribute helpers.
            from . import b1_equip_combat, equip_rebuild, p9_equip_deep
            expected.update(equip_rebuild.saved_fields(item, tw, row))
            expected.update(p9_equip_deep.saved_fields(item, tw, row))
            expected.update(b1_equip_combat.saved_fields(item, tw, row))
            # Equip.set_bind:185 leaves bind_type==1 gear unbound until a bound
            # source/material marks it; set_bind never unbinds a bound item.
            _require(type(item.get('bind')) is int and item['bind'] in (0, 1), 'invalid_bind')
            if row['bind_type'] == 2:
                _require(item['bind'] == 1, 'invalid_bind')
            expected['bind'] = item['bind']
            # Equip.stage (property_define/avatar/equips.py:40) defaults to 1.
            if 'stage' in item:
                stage = item['stage']
                _require(type(stage) is int and 1 <= stage <= max(1, row.get('upstep_num') or 1),
                         'invalid_stage')
                expected['stage'] = stage
            if container is bag:
                slot = item.get('index')
                _require(slot in range(bag['capacity']), 'invalid_slot')
                expected['index'] = slot
            else:
                _require(not item.get('is_piled'), 'piled_equipment')
                _eligible(state['base'], row)
                slot = row['subtype']
            _require(slot not in slots and item == expected, 'invalid_equipment')
            slots.add(slot)


def move(state, tw, key, *, remove):
    bag, worn = state[BAG], state[WORN]
    if remove:
        _require(key in worn and key not in EQUIPS_DATA_CHILDREN, 'not_worn')
        index = _free(bag)
        bag[key] = dict(worn.pop(key), index=index)
        return
    _require(key in bag and key != 'capacity', 'not_owned')
    _require(not bag[key].get('is_piled'), 'piled_equipment')
    row = _template(tw, bag[key]['No'])
    _eligible(state['base'], row)
    previous = next((k for k, item in iter_items(worn)
                     if tw.get('equips', item['No'])['subtype'] == row['subtype']), None)
    worn[key] = bag.pop(key)
    index = worn[key].pop('index')
    if previous is not None:
        bag[previous] = dict(worn.pop(previous), index=index)


def bonuses(state, tw=None):
    # Equip.get_all_attr:696, _get_equip_basic_attr:710–725.
    result = Counter()
    # equip_attr_name uses prop numbers for skill/refine sources; equipment
    # BASE_ATTR already uses the corresponding English attribute names.
    names = {row['prop_no']: row['prop_name_en']
             for row in tw.rows['equip_attr_name'].values()} if tw is not None else {}
    stage_rows = tw.rows.get('equip_stage', {}) if tw is not None else {}
    equip_rows = tw.rows.get('equips', {}) if tw is not None else {}
    # Taking an item off and putting it back changes dict order. Keep the
    # order of floating-point stage/enhance additions stable across swaps.
    for _, item in sorted(iter_items(state[WORN]), key=lambda pair: pair[1]['No']):
        if item['durability'] > 0:
            row = equip_rows.get(item['No']) or {}
            stage = item.get('stage', 1)
            rat = 0
            # Equip._get_equip_basic_attr:710: stage_attr is base_value * pct,
            # added alongside enhance_attr, not multiplied with it.
            if row.get('upstep_mode') and type(stage) is int and stage > 1:
                stage_row = stage_rows.get(row['upstep_mode'] * 100 + stage) or {}
                rat = stage_row.get('add_property_pct', 0) or 0
            for k, value in item['BASE_ATTR'].items():
                key = names.get(k, k)
                if key in ATTRS:
                    result[key] += value
                    if item.get('enhance_level'):
                        result[key] += item['BASE_ATTR'].get(key + '_rat', 0) * item['enhance_level']
                    if rat:
                        result[key] += value * rat
            for prop, value in item.get('refine_info', {}).values():
                result[tw.get('attr_name_consts', prop)['prop_name_en']] += value
            for no in item.get('diamond_info', {}).values():
                gem = tw.get('stuff_items', no)
                result[tw.get('attr_name_consts', gem['gem_prop'])['prop_name_en']] += gem['num_prop']
    if tw is not None:
        for effect, tier in _suit_effects(state[WORN], tw):
            if effect.get('attr_or_skill') != 1:
                continue
            for prop, value in effect.get(f'upstep_{tier}_attr', ()):
                const = tw.rows['attr_name_consts'].get(prop)
                if const and type(value) in (int, float):
                    result[const['prop_name_en']] += value
    return dict(result)


def _suit_effects(worn, tw):
    """EquipAttrManager.get_suit_attr:209, get_suit_attr_or_skill_with_effect:251.

    Count and total stages are independent gates. A repeated piece threshold
    can unlock several effects, each with its own stage ladder.
    """
    totals = {}
    for _, item in iter_items(worn):
        if item.get('durability', 0) <= 0:
            continue
        suit = tw.rows.get('equips', {}).get(item.get('No'), {}).get('suit_id')
        if suit:
            count, stages = totals.get(suit, (0, 0))
            stage = item.get('stage', 1)
            totals[suit] = count + 1, stages + (stage if positive(stage) else 1)
    for suit, (count, stages) in totals.items():
        row = tw.rows.get('equip_suits', {}).get(suit, {})
        counts, effects = row.get('suit_active_num', ()), row.get('suit_effect_no', ())
        if len(counts) != len(effects):
            continue
        for minimum, no in zip(counts, effects):
            if count < minimum:
                continue
            effect = tw.rows.get('equip_suits_addition', {}).get(no, {})
            tier = bisect_right(effect.get('suit_effect_level_by_upstep', ()), stages)
            if tier:
                yield effect, tier


# formula_player:1518,2006,2636 use AA/BB rates, not attack panel points.
SUIT_RATES = ('M_DMG_RATE_UP', 'P_DMG_RATE_UP', 'P_DMG_RATE_RE',
              'PVP_DMG_RATE_UP', 'PVP_DMG_RATE_RE', 'BOSS_RATE_UP_CRI')


def _suit_skills(worn, tw, school):
    # passive_skills[16058_1] is a wrapper. Its linked 16009_1 has
    # condition 0, while 16059_1's own buff still requires condition 78.
    seen = set()

    def expand(no):
        if no in seen:
            return
        seen.add(no)
        row = tw.rows.get('passive_skills', {}).get(f'{no}_1', {})
        if not row or row.get('school', school) != school or row.get('only_space'):
            return
        yield row
        for linked in row.get('with_other', ()):
            yield from expand(linked)

    for effect, tier in _suit_effects(worn, tw):
        if effect.get('attr_or_skill') == 2:
            yield from expand(effect.get(f'upstep_{tier}_skill'))


def conditional_suits(worn, tw, school):
    """TW 63.1.1.79. Keep the equipped tier's trigger, never its preview buff."""
    return tuple(row for row in _suit_skills(worn, tw, school)
                 if row.get('condition') and row.get('buff_id') and row.get('target', ())[:1] == (0,))


def flight_passive(worn, tw, level):
    """equip_skill[87].with_skill_no_1..4 → condition 64, buff_level -1.

    Count only active, unbroken pieces, as in teji_attack_preview.
    """
    from . import p9_equip_deep
    count = sum(item.get('passive_skill') == 87
                for item, _ in p9_equip_deep._active({WORN: worn}, tw))
    if not count:
        return
    skill = tw.get('equip_skill', 87)
    rank = min(count, skill['skill_level_max'])
    no, = skill[f'with_skill_no_{rank}']
    row = tw.get('passive_skills', f'{no}_1')
    if row['condition'] == 64 and row['target'] == (0,) and row['buff_level'] == -1:
        buff, = row['buff_id']
        return tw.rows['buffs'].get(f'{buff}_{level}')


def suit_triggers(skills, now, cooldowns, *, cast=None, revealed=False, healed=False,
                  hp=0, maximum=0, before=0, blocked=False, controlled=False,
                  lost_gp=False, dealt=False, roll=random):
    """TW passive_skills 16445,16541,16467,16051; branch by condition,
    never by tooltip. Return the number of new stacks for one server event.
    """
    for row in skills:
        no = row['buff_id'][0]
        if now < cooldowns.get(no, 0):
            continue
        params = row.get('condition_para', ())
        match row['condition']:
            case 32:
                trigger = cast in params
            case 33:
                trigger = revealed  # 猗兰 is leaving stealth, not landing.
            case 78:
                trigger = cast == params[1] and 0 < hp < maximum * params[0]
            case 34:
                threshold = maximum * params[0]
                trigger = 0 < hp < threshold and (before >= threshold or controlled)
            case 29:
                trigger = lost_gp
            case 30:
                trigger = healed
            case 4:
                # 潇湘夜雨: count each 5% HP boundary, including multi-step hits.
                if maximum > 0 and 0 < hp < before:
                    step = maximum * params[0]
                    count = int((maximum - hp) / step) - int((maximum - before) / step)
                    if count:
                        yield row, count
                continue
            case 12:
                trigger = blocked and roll() < params[0]
            case 19 | 31:
                trigger = dealt
            case _:
                continue
        if trigger:
            yield row, 1


def suit_passives(worn, tw, school):
    """server-only draft. Only unconditional, self-targeted table passives.

    equip_suits[4310] at 6/54 -> additions[43102,43104] tier 5 ->
    passive_skills[16428_1,16410_1] -> buffs[16424_5,16406_5].
    43103/43105 require specific casts or HP events, never permanent buffs.
    """
    result = Counter()
    for skill in _suit_skills(worn, tw, school):
        if skill.get('condition') != 0 or skill.get('target') != (0,):
            continue
        if score := skill.get('passive_skill_add_xiuwei'):
            result['PASSIVE_SKILL_SCORE'] += score
        for buff in skill.get('buff_id', ()):
            row = tw.rows['buffs'].get(f"{buff}_{skill['buff_level']}", {})
            for key in (*SUIT_RATES, 'GP_MAX'):
                if value := row.get(key):
                    result[key] += value
    return dict(result)
