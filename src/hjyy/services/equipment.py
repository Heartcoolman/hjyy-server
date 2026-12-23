"""TW equipment instances. The developer grant never takes client attributes."""
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from random import randint

from hjyy.protocol.entity_id import new_id
from hjyy.sync.equipment import ATTRS, BAG, WORN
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
             and not row.get('is_wjb') and not row.get('upstep_mode'), 'unsupported_equipment')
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
        for key, item in container.items():
            if key == 'capacity':
                continue
            row = _template(tw, item.get('No'))
            _require('BASE_ATTR' in item, 'missing_attributes')
            expected = _entry(row, item['BASE_ATTR'])
            expected.update(equip_upgrade.saved_fields(item, tw, row))
            expected.update(equip_refine.saved_fields(item, tw, row))
            expected.update(equip_gems.saved_fields(item, tw, row, state))
            if container is bag:
                slot = item.get('index')
                _require(slot in range(bag['capacity']), 'invalid_slot')
                expected['index'] = slot
            else:
                _eligible(state['base'], row)
                slot = row['subtype']
            _require(slot not in slots and item == expected, 'invalid_equipment')
            slots.add(slot)


def move(state, tw, key, *, remove):
    bag, worn = state[BAG], state[WORN]
    if remove:
        _require(key in worn, 'not_worn')
        index = _free(bag)
        bag[key] = dict(worn.pop(key), index=index)
        return
    _require(key in bag and key != 'capacity', 'not_owned')
    row = _template(tw, bag[key]['No'])
    _eligible(state['base'], row)
    previous = next((k for k, item in worn.items()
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
    for item in state[WORN].values():
        if item['durability'] > 0:
            for k, value in item['BASE_ATTR'].items():
                key = names.get(k, k)
                if key in ATTRS:
                    result[key] += value
                    if item.get('enhance_level'):
                        result[key] += item['BASE_ATTR'][key + '_rat'] * item['enhance_level']
            for prop, value in item.get('refine_info', {}).values():
                result[tw.get('attr_name_consts', prop)['prop_name_en']] += value
            for no in item.get('diamond_info', {}).values():
                gem = tw.get('stuff_items', no)
                result[tw.get('attr_name_consts', gem['gem_prop'])['prop_name_en']] += gem['num_prop']
    return dict(result)
