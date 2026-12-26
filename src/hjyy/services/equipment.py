"""TW equipment instances. The developer grant never takes client attributes."""
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from random import randint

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
    suit_totals = {}
    for _, item in iter_items(state[WORN]):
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
            suit_id = row.get('suit_id')
            if suit_id:
                entry = suit_totals.setdefault(suit_id, [0, 0])
                entry[0] += 1
                entry[1] += stage if type(stage) is int and stage > 0 else 1
    if tw is not None and suit_totals:
        # EquipAttrManager.get_suit_attr:209 and get_suit_attr_or_skill_with_effect:251.
        attr_consts = tw.rows.get('attr_name_consts', {})
        suit_defs = tw.rows.get('equip_suits', {})
        additions = tw.rows.get('equip_suits_addition', {})
        for suit_id, (count, total_stage) in suit_totals.items():
            suit = suit_defs.get(suit_id)
            if not suit:
                continue
            active_nums, effect_nos = suit.get('suit_active_num'), suit.get('suit_effect_no')
            if not active_nums or not effect_nos or len(active_nums) != len(effect_nos):
                continue
            for inx, active_num in enumerate(active_nums):
                if count < active_num:
                    continue
                effect = additions.get(effect_nos[inx])
                if not effect or effect.get('attr_or_skill') != 1:
                    continue
                levels = effect.get('suit_effect_level_by_upstep')
                if not levels or total_stage < levels[0]:
                    continue
                target_inx = 0
                for idx, upstep in enumerate(levels):
                    if total_stage >= upstep and (idx + 1 == len(levels) or total_stage < levels[idx + 1]):
                        target_inx = idx + 1
                        break
                if not target_inx:
                    continue
                for pair in effect.get(f'upstep_{target_inx}_attr') or ():
                    if type(pair) not in (list, tuple) or len(pair) != 2:
                        continue
                    prop_no, value = pair
                    const = attr_consts.get(prop_no)
                    if const and type(value) in (int, float):
                        result[const['prop_name_en']] += value
    return dict(result)
