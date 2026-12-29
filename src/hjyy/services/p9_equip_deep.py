"""Equipment progression through Lv129, TW 63.1.1.79. server-only draft.

Client evidence (read-only tw_archive + pyc_tool):
* equip_studio_service:352/356, equip_jinglian_new:563/611/802/832,
  avatar/equips.Equip:818: opening 114, jinglian_mode, per-step costs,
  ordinary cap and enhanced cap indexed by the ordinary level.
* equip_refine_enhance_float:135-252, Equip:797: the material index selects
  BOTH the starting quantity and its reduction on failure. Only refine_info
  gets increase_percent, not the item's base or gem attributes.
* equip_mingzhui:348, mingzhui_select:401/405, mingzhui_compound_main:173/300,
  stuff_func:2856/2888, equip_attr_manager:924 and gm_mingzhui_cmd:142-226:
  slot -1/0/item No, selected stack IDs, opposite sides, compose units.
  Equips:1321-1418 applies the new side rule and six-piece link separately.
* equip_attr_service:1029/1038, equip_skill_exchange_float:238, Equip:1114,
  equip_inherit:293/947, equip_attr_manager:40: active skill slot -1,
  extra slots 0 and 1, bound/tradable exchange tables and transfer prices.
* equip_fumo:455/610, equip_consts.EQUIP_FUMO_GAME_ID: ID is a subtype,
  slot_no is a hole. Opening 148 and the cost item both require Lv160.
  equip_chuanshi:262 selects a pair in the school-specific source/target list.

SERVER_DRAFT_POLICY: server-local random draws, atomic inventory edits, no
overwriting existing refine or purify levels, and rejection of duplicate unlocks
as ERR_INVALID. text_msg[118202/118203] explicitly permits replacing a skill.
Legacy jade decomposition returns composition units, never free fragments.
Combat triggers and appearance rendering have not been device-tested.
"""
from collections import Counter
from random import SystemRandom

from hjyy.sync.equipment import ATTRS, BAG, WORN
from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.p9_equip_deep import EQUIP_ITEM_CHILDREN, iter_items
from . import day_play, economy_core as economy, equip_growth as growth, equip_rebuild, equip_upgrade as upgrade
from .task_items import NORMAL_BAG, item_entries

# common/consts/equip_attr_consts, common/errcode and TW text_msg.
OK, INVALID, LEVEL = upgrade.OK, upgrade.INVALID, upgrade.LEVEL
NO_EQUIP, NO_MATERIAL, BAD_MATERIAL = upgrade.NO_EQUIP, upgrade.NO_MATERIAL, upgrade.BAD_MATERIAL
REFINE_FAILED, REFINE_CAP, REFINE_SELECT, REFINE_LACK = 112373, 113745, 112380, 112381
PURIFY_ILLEGAL, INHERIT_SUBTYPE, INHERIT_MODE = 143111, 1900002, 1900003
FUMO_STUFF, FUMO_SLOT, FUMO_LEVEL = 104670, 104671, 104672
TEJI_BATTLE, TEJI_EXCHANGE, TEJI_REMOVE = 235255, 126118, 999922233
# text_msg[118198..118204]. 260530..260531 concern gem holes, not teji.
TEJI_EMPTY, TEJI_SLOT, TEJI_UNLOCKED = 118198, 118199, INVALID
FAIR_BLOCKED, TEJI_FAIR = 108610, 118212
NO_SLOT, UNLOCKED, LOCKED, INVALID_JADE, NO_JADE = 150001, 150002, 150003, 150004, 150005
SILVER, JADE_LEVEL, JADE_SIDE = 150006, 150007, 150008
NOT_WORN, VIEW_LOCKED, JADE_CAP, LACK_PEACE, LACK_STUFF = 150041, 150048, 150056, 150057, 150058
MAX_LEVEL = 129
ACTIVE = -1


def _key(raw_id):
    key = growth._key_of(raw_id)
    return key if key and INSTANCE_ID.fullmatch(key) else None


def _equip(state, tw, raw_id):
    item = economy.equipment_item(state, _key(raw_id))
    if not item:
        return None, None
    row = growth._row(tw, item)
    if not row or row.get('level_require', 0) > MAX_LEVEL:
        return None, None
    return item, row


def _level_ok(state):
    level = state.get('base', {}).get('level')
    return type(level) is int and 1 <= level <= MAX_LEVEL


def _require(condition, reason):
    if not condition:
        raise FieldError((BAG,), reason)


def _modes(tw, row):
    mode = row.get('jinglian_mode')
    return (tw.rows['equip_purify_mode'].get(mode, {}),
            tw.rows['equip_purify_enhance_mode'].get(mode, {}))


def _enhance_cap(mode, level):
    levels = mode.get('jinglian_level', ())
    return min(mode['jinglian_num'], levels[level - 1]) if 0 < level <= len(levels) else 0


def _jade_no(tw, level, side):
    return tw.rows['mingzhui_level_side_reverse'].get(f'{level}_{side}', {}).get('mingzhui_stuff_no')


def _jade(tw, no):
    if type(no) is not int:
        return None
    row = tw.rows['stuff_items'].get(no, {})
    level, side = row.get('mingzhui_level'), row.get('mingzhui_side')
    if (level and 1 <= level <= tw.get('mingzhui_misc', 1)['max_level'] and side in (0, 1)
            and _jade_no(tw, level, side) == no):
        return level, side
    return None


def _skill_slots(tw):
    row = tw.get('equip_teji_config', 1)
    return range(row['equip_skills_num'] - row['free_equip_skills_num'])


def _valid_skill(tw, entry):
    skill, extra = entry.get('passive_skill', ACTIVE), entry.get('add_skill', {})
    return (type(skill) is int and (skill == ACTIVE or skill in tw.rows['equip_skill'])
            and type(extra) is dict and all(k in ATTRS and type(v) is int and v > 0
                                           for k, v in extra.items()))


def saved_fields(item, tw, row):
    """Optional old-save fields. Reject invalid progress instead of clamping or rerolling."""
    result = {key: item[key] for key in EQUIP_ITEM_CHILDREN if key in item}
    if not result:
        return {}
    ordinary, enhanced = _modes(tw, row)
    level, plus = item.get('purify_level', 0), item.get('purify_enhance_level', 0)
    _require(type(level) is int and 0 <= level <= ordinary.get('jinglian_level', 0)
             and type(plus) is int and 0 <= plus <= _enhance_cap(enhanced, level), 'invalid_purify')
    refine, failed = item.get('refine_enhance_level', 0), item.get('refine_enhance_failed_cnt', 0)
    maximum = tw.get('equip_refine_enhance_level', MAX_LEVEL)['refine_enhance_level']
    _require(type(refine) is int and 0 <= refine <= maximum
             and type(failed) is int and failed >= 0, 'invalid_refine_enhance')
    if failed:
        next_row = tw.rows['equip_refine_enhance_data'].get(refine + 1)
        _require(refine < maximum and next_row and next_row['success_rate_init']
                 + (failed - 1) * next_row['fail_add_success_rate'] < 100, 'invalid_refine_failures')
    slot = item.get('mingzhui_slot', -1)
    _require(type(slot) is int and (slot == -1 or (row.get('mingzhui_type') in tw.rows['mingzhui_buff']
             and (slot == 0 or _jade(tw, slot)))), 'invalid_mingzhui_slot')
    skills = item.get('own_skills', {})
    _require(type(skills) is dict and _valid_skill(tw, item)
             and all(type(key) is int and key in _skill_slots(tw) and type(entry) is dict
                     and entry.keys() <= {'passive_skill', 'add_skill'} and _valid_skill(tw, entry)
                     for key, entry in skills.items()), 'invalid_equip_skill')
    return result


def _pay(state, tw, item, coin, goods):
    return upgrade.pay(state, coin, goods, tw=tw, inherit=item)


def purify(state, tw, raw_id, *, enhance=False):
    if not _level_ok(state) or not growth.unlocked_rule(state, tw, 114, 'jinglian'):
        return LEVEL
    item, row = _equip(state, tw, raw_id)
    if item is None:
        return NO_EQUIP
    ordinary, advanced = _modes(tw, row)
    if not ordinary:
        return upgrade.NOT_ENHANCE
    field = 'purify_enhance_level' if enhance else 'purify_level'
    current = item.get(field, 0)
    mode = advanced if enhance else ordinary
    cap = _enhance_cap(mode, item.get('purify_level', 0)) if enhance else mode['jinglian_level']
    if not cap:
        return PURIFY_ILLEGAL
    if current >= cap:
        return upgrade.MAX_ENHANCE
    goods = growth._pair_goods(mode[f'jinglian_stuff_cost_{current + 1}'])
    if not goods:
        return BAD_MATERIAL
    err = _pay(state, tw, item, mode['jinglian_coin_cost'][current], goods)
    if not err:
        item[field] = current + 1
    return err


def refine_enhance(state, tw, raw_id, stuff_no, *, rng=None):
    config = tw.get('equip_refine_enhance_config', 1)
    if not _level_ok(state) or state['base']['level'] < config['role_level_require']:
        return LEVEL
    item, row = _equip(state, tw, raw_id)
    if item is None:
        return NO_EQUIP
    if row.get('level_require', 0) < config['equip_level_require']:
        return LEVEL
    current = item.get('refine_enhance_level', 0)
    failed = item.get('refine_enhance_failed_cnt', 0)
    if current >= tw.get('equip_refine_enhance_level', state['base']['level'])['refine_enhance_level']:
        return REFINE_CAP
    step = tw.get('equip_refine_enhance_data', current + 1)
    materials = step['refining_material_no']
    if type(stuff_no) is not int or stuff_no not in materials:
        return REFINE_SELECT
    index = materials.index(stuff_no)
    least = step.get('least_material_num', (0,) * len(materials))[index]
    count = max(least, step['refining_material_num'][index] - failed * step['fail_reduce_num'][index])
    err = _pay(state, tw, item, step['cost_coin'], {stuff_no: count})
    if err:
        return REFINE_LACK if err == NO_MATERIAL else err
    chance = min(100, step['success_rate_init'] + step['fail_add_success_rate'] * failed)
    if (rng or SystemRandom()).randrange(100) >= chance:
        # A real, paid unsuccessful attempt. All rejection codes leave state unchanged.
        item['refine_enhance_failed_cnt'] = failed + 1
        return REFINE_FAILED
    item.update(refine_enhance_level=current + 1, refine_enhance_failed_cnt=0)
    return OK


def _fumo(state, tw, subtype, no, count, slot):
    # equip_fumo:455, HD/index220#158 equip_fomo_season_refresh[1].
    # This season is out of scope: never infer a lower opening from equip_fumo_slot.
    if not growth.unlocked_rule(state, tw, 148):
        return LEVEL
    if type(no) is not int or no != 324002 or type(count) is not int or count <= 0:
        return FUMO_STUFF
    if state['base']['level'] < tw.get('stuff_items', no)['level_require']:
        return LEVEL
    row = tw.rows['equip_fumo_slot'].get(subtype) if type(subtype) is int else None
    if not row or type(slot) is not int or slot not in range(1, 4):
        return FUMO_SLOT
    slots = state[WORN].get('fumo_slots', {}).get(subtype, {})
    if any(slots.get(i, 0) != row[f'hole_{i}_num'] for i in range(1, slot)):
        return FUMO_SLOT
    total = slots.get(slot, 0) + count
    if total > row[f'hole_{slot}_num']:
        return FUMO_LEVEL
    err = upgrade.pay(state, 0, {no: count})
    if not err:
        state[WORN].setdefault('fumo_slots', {}).setdefault(subtype, {})[slot] = total
    return err


def _give(state, tw, items, bound):
    # Preserve binding independently per template, including aliases in bind_items.
    offset = day_play.BIND_OFFSET if bound else 0
    try:
        day_play.grant(state, tw, {no + offset: count for no, count in items.items()}, bound=True)
    except FieldError:
        return growth.BAG_TOO_FULL
    return OK


def _active(state, tw):
    for _, item in iter_items(state.get(WORN, {})):
        if item.get('durability', 0) > 0:
            row = growth._row(tw, item)
            if row and row.get('level_require', 0) <= MAX_LEVEL:
                yield item, row


def _jades(state, tw):
    result = {}
    for item, row in _active(state, tw):
        slot = item.get('mingzhui_slot', -1)
        if slot > 0 and (jade := _jade(tw, slot)):
            result[row['mingzhui_type']] = jade
    return result


def _link(tw, jades):
    if len(jades) != 6:
        return {}
    level = min(level for level, _ in jades.values())
    return tw.rows['mingzhui_link_buff_level'].get(level, {})


def is_mingzhui_view(tw, no):
    views = tw.rows.get('mingzhui_link_buff_misc', {}).get(1, {}).get('mingzhui_view_ids', ())
    return (no in views
            and tw.rows['equip_views'].get(no, {}).get('view_type')
            == tw.get('mingzhui_misc', 1)['mingzhui_view_type'])


def mingzhui_view(state, tw):
    no = _link(tw, _jades(state, tw)).get('view_id')
    return no if no and is_mingzhui_view(tw, no) else None


def refresh_view(state, tw):
    """Maintain an equipped visual only. Never grant it to permanent has_views."""
    worn = state.get('equip_views', {}).get('dress_views', {})
    linked = [no for no in worn if is_mingzhui_view(tw, no)]
    if linked:
        available = mingzhui_view(state, tw)
        for no in linked:
            if no != available:
                del worn[no]
        if available:
            worn[available] = {'index': tw.get('mingzhui_misc', 1)['mingzhui_view_type']}


def _view(state, tw, put_on):
    no = mingzhui_view(state, tw) if put_on else None
    if put_on and not no:
        return VIEW_LOCKED
    worn = state.get('equip_views', {}).get('dress_views')
    if worn is None:
        return VIEW_LOCKED
    for old in tuple(worn):
        if is_mingzhui_view(tw, old):
            del worn[old]
    if no:
        worn[no] = {'index': tw.get('mingzhui_misc', 1)['mingzhui_view_type']}
    return OK


def mingzhui_effects(state, tw):
    """Return client skill, buff and preview data. No speculative combat procs."""
    jades = _jades(state, tw)
    if not jades:
        return {}
    attrs, buffs, preview = Counter(), {}, {}
    score = 0
    for kind, (level, _) in jades.items():
        numeric = tw.get('mingzhui_numeric', f'{kind}_{level}')
        attrs.update(dict(numeric['valid_numeric_list']))
        score += numeric['xiuwei']
        buffs[tw.get('mingzhui_buff', kind)['buff']] = level
        preview[kind] = {
            'color': tw.get('mingzhui_color', level)['color'],
            'descriptions': tuple(row['desc'] for row in tw.rows['mingzhui_context'].values()
                                  if row['equip_id'] == kind),
        }
    link, misc = _link(tw, jades), tw.get('mingzhui_misc', 1)
    if link.get('fixed_value_buff_level'):
        buffs[misc['fixed_numeric_buff']] = link['fixed_value_buff_level']
    total = sum(level for level, _ in jades.values())
    sides = Counter(side for _, side in jades.values())
    diff = sides[1] - sides[0]
    rule = tw.get('mingzhui_link_skill_new', (diff > 0) - (diff < 0))
    skill = rule['skill_no']
    if len(sides) == 1 and 'replace_skill_con' in rule and total > rule['replace_skill_con']:
        skill = rule['replace_skill_no']
    rank = max(v for threshold, v in misc['total_level_to_skill_level'] if total >= threshold)
    # The legacy 3^6 preview must not award a second passive on top of _new.
    pattern = '_'.join(str(jades.get(kind, (0, -1))[1]) for kind in range(1, 7))
    return dict(attrs=dict(attrs), buffs=buffs, skills={skill: rank}, xiuwei=score + link.get('xiuwei', 0),
                name=tw.get('mingzhui_skill_context', skill)['name'], preview=preview,
                preview_skill=tw.get('mingzhui_link', pattern)['skill_no'])


def _change_jade(state, tw, holder, field, switch):
    jade = _jade(tw, holder.get(field))
    if not jade:
        return NO_JADE
    level, side = jade
    misc = tw.get('mingzhui_misc', 1)
    if switch:
        currency, price = tw.get('mingzhui_side_switch_cost', level)['side_switch_cost']
        if currency != 2:  # money_consts.TYPE_SILVER
            return INVALID
        target = _jade_no(tw, level, 1 - side)
        if target != tw.get('stuff_items', holder[field])['mingzhui_side_stuff_id']:
            return JADE_SIDE
        if not economy.pay(economy.Debit(state['base'], 'silver', price)):
            return SILVER
    else:
        if level >= misc['max_level']:
            return JADE_CAP
        target = _jade_no(tw, level + 1, side)
        if not target:
            return JADE_LEVEL
        step = tw.get('mingzhui_compose_mapping', level)
        err = _pay(state, tw, holder, step['up_gold_num'], {misc['peace_id']: step['up_peace_num']})
        if err:
            return LACK_PEACE if err == NO_MATERIAL else err
    holder[field] = target
    return OK


def _equip_jade(state, tw, op, raw_id, stuff_id=None):
    item, row = _equip(state, tw, raw_id)
    if item is None:
        return NO_EQUIP
    if row.get('mingzhui_type') not in tw.rows['mingzhui_buff']:
        return NO_SLOT
    if _key(raw_id) not in state[WORN]:
        return NOT_WORN
    slot = item.get('mingzhui_slot', -1)
    if op == 'unlock_slot':
        if slot != -1:
            return UNLOCKED
        err = upgrade.pay(state, tw.get('mingzhui_misc', 1)['unlock_slot_gold'], {})
        if not err:
            item['mingzhui_slot'] = 0
        return err
    if slot == -1:
        return LOCKED
    if op == 'take_on':
        key = _key(stuff_id)
        stack = state[NORMAL_BAG].get(key)
        if not stack or not _jade(tw, stack['No']) or stack['wrap_count'] != 1:
            return INVALID_JADE
        bag = state[NORMAL_BAG]
        plan = economy.materials(bag, {}, selected={key: 1})
        if plan is None or not plan.consume(bag):
            return INVALID_JADE
        if slot:
            err = _give(state, tw, {slot: 1}, True)
            if err:
                return err
        item['mingzhui_slot'] = stack['No']
        return OK
    if slot == 0:
        return NO_JADE
    if op == 'take_off':
        err = _give(state, tw, {slot: 1}, True)  # text_msg[150012]
        if not err:
            item['mingzhui_slot'] = 0
        return err
    return _change_jade(state, tw, item, 'mingzhui_slot', op == 'switch_side_in_place')


def _compose(state, tw, target_no, selected):
    target = _jade(tw, target_no)
    if not target or target[0] <= 1:
        return JADE_LEVEL
    bag = state[NORMAL_BAG]
    if type(selected) is not dict or not selected or len(selected) > len(bag):
        return INVALID_JADE
    chosen = {}
    for raw_id, count in selected.items():
        key = _key(raw_id)
        stack = bag.get(key)
        if (not stack or key in chosen or type(count) is not int
                or not 0 < count <= stack['wrap_count']):
            return INVALID_JADE
        jade = _jade(tw, stack['No'])
        if not jade or jade[0] >= target[0]:
            return JADE_LEVEL
        if jade[1] != target[1]:
            return JADE_SIDE
        chosen[key] = (stack.get('bind', 0), stack.get('ts_sale_lock', 0), jade[0], count)
    need = tw.get('mingzhui_compose_mapping', target[0])['compose_num']
    consumed = {}
    for key, (_, _, level, count) in sorted(chosen.items(), key=lambda pair: pair[1][:3]):
        need -= tw.get('mingzhui_compose_mapping', level)['compose_num'] * count
        consumed[key] = count
        if need <= 0:
            plan = economy.materials(bag, {}, selected=consumed)
            if plan is None or not plan.consume(bag):
                return INVALID_JADE
            output = {target_no: 1}
            if need < 0:
                output[_jade_no(tw, 1, target[1])] = -need
            return _give(state, tw, output, plan.bound)
    return LACK_STUFF


def _bag_jade(state, tw, op, raw_id):
    bag, key = state[NORMAL_BAG], _key(raw_id)
    stack = bag.get(key)
    if not stack or stack['wrap_count'] != 1:
        return INVALID_JADE
    if op in ('upgrade', 'switch_side'):
        return _change_jade(state, tw, stack, 'No', op == 'switch_side')
    misc = tw.get('mingzhui_misc', 1)
    no, hammer = stack['No'], {}
    if op == 'stuff_decompose':
        if no != misc['auth_stuff_id'] or not tw.get('stuff_items', no).get('mingzhui_is_peace'):
            return INVALID_JADE
        output = {misc['peace_id']: misc['auth_decompose_num']}
    else:
        jade = _jade(tw, no)
        if not jade:
            return INVALID_JADE
        level, side = jade
        step = tw.get('mingzhui_compose_mapping', level)
        if op == 'decompose_to_peace':
            hammer = {misc['decompose_stuff_id']: 1}
            output = {misc['peace_id']: step['decompose_num']}
        elif level > 1:
            output = {_jade_no(tw, 1, side): step['compose_num']}
        else:
            return JADE_LEVEL
    plan = economy.materials(bag, hammer, tw=tw, selected={key: 1})
    if plan is None or not plan.consume(bag):
        return LACK_STUFF
    return _give(state, tw, output, plan.bound)


def apply_forge_skill(item, tw, row, table, book, *, rng=None):
    """equip_forge:458, equip_forge_preview:156, text_msg[113368..113370].

    The caller has already validated forge materials and selected the template.
    Only the server draws from its library. SERVER_DRAFT_POLICY uses the original
    chance for the recipe without a table, and the selected mould when supplied.
    """
    if row.get('level_require', 0) > MAX_LEVEL or item.get('No') != row['id']:
        return LEVEL
    rng = rng or SystemRandom()
    if book != -1:
        books, libraries = row.get('forge_special_no', ()), row.get('mould_special_skill_lib_no', ())
        if book not in books or books.index(book) >= len(libraries):
            return BAD_MATERIAL
        library = libraries[books.index(book)]
    elif table != -1:
        if table != row.get('forge_table_no'):
            return BAD_MATERIAL
        library = row.get('special_skill_lib_no')
    else:
        chance = row.get('special_skill_chance_origin', 0)
        if not chance or rng.random() >= chance:
            return OK
        library = row.get('origin_special_skill_lib_no')
    data = tw.rows['equip_skill_store'].get(library)
    if not data:
        return BAD_MATERIAL
    skill = rng.choices(data['special_skills_list'], weights=data['special_skills_weight'])[0]
    if skill not in tw.rows['equip_skill']:
        return BAD_MATERIAL
    item['passive_skill'] = skill
    return OK


def _slot(item, index):
    return item if index == ACTIVE else item.get('own_skills', {}).get(index)


def _extract(entry):
    return {key: entry.pop(key) for key in ('passive_skill', 'add_skill') if key in entry}


def _promote(item):
    if item.get('passive_skill', ACTIVE) > 0:
        return
    for slot, stored in sorted(item.get('own_skills', {}).items()):
        if stored.get('passive_skill', ACTIVE) > 0:
            item.update(_extract(stored))
            break


def _teji(state, tw, name, raw_id, slot):
    item, row = _equip(state, tw, raw_id)
    if item is None:
        return NO_EQUIP
    if type(slot) is not int or (slot != ACTIVE and slot not in _skill_slots(tw)):
        return TEJI_SLOT
    entry = _slot(item, slot)
    if name == 'rpc_unlock_teji_slot':
        if slot == ACTIVE or entry is not None:
            return TEJI_UNLOCKED
        err = upgrade.pay(state, tw.get('equip_teji_config', 1)['equip_skills_unlock_price'][slot], {})
        if not err:
            item.setdefault('own_skills', {})[slot] = {}
        return err
    if entry is None:
        return TEJI_SLOT
    if entry.get('passive_skill', ACTIVE) <= 0:
        return TEJI_EMPTY
    skill_no = entry['passive_skill']
    skill = tw.get('equip_skill', skill_no)
    if name == 'rpc_change_equip_teji':
        if slot == ACTIVE:
            return TEJI_SLOT
        current, new = _extract(item), _extract(entry)
        item.update(new)
        entry.update(current)
        return OK
    if name == 'rpc_equip_attr_teji_exchange':
        trade = int(not item.get('bind'))
        cost = tw.rows['school_teji_exchange'].get(f'{skill_no}_{trade}')
        if not cost or not cost['can']:
            return TEJI_EXCHANGE
        goods = growth._pair_goods(zip(cost['stuff_id'], cost['stuff_num'], strict=True))
        if not goods:
            return TEJI_EXCHANGE
        err = _give(state, tw, goods, not trade)
    else:
        # stuff_info_special_skill:285/320 and text_msg[260465] return a bound book.
        if not skill.get('detachable') or not skill.get('related_item'):
            return TEJI_REMOVE
        err = _give(state, tw, {skill['related_item']: 1}, True)
    if not err:
        _extract(entry)
        _promote(item)
    return err


def teji_xiuwei(item, tw):
    """Equip.get_teji_xiuwei:1150. Only the strongest skill gets full credit."""
    total = peak = peak_discount = 0
    for source in (item, *item.get('own_skills', {}).values()):
        row = tw.rows['equip_skill'].get(source.get('passive_skill'), {})
        full = row.get('passive_skill_add_xiuwei', 0)
        reduced = row.get('ineffective_equip_skill_add_xiuwei', 0)
        total += reduced
        if full > peak:
            peak, peak_discount = full, reduced
    return total + peak - peak_discount


def worn_teji_xiuwei(state, tw):
    """formula_player[486,2656]. Excludes bag, broken gear and jade previews."""
    return sum(teji_xiuwei(item, tw) for item, _ in _active(state, tw)
               if item.get('passive_skill') or item.get('own_skills'))


def teji_attack_preview(state, tw):
    """stuff_info_special_skill:207, 雁行 description only, not a second stat grant."""
    copies = sum(item.get('passive_skill') == 87 for item, _ in _active(state, tw))
    if not copies:
        return {}
    rank = min(copies, tw.get('equip_skill', 87)['skill_level_max'])
    data = tw.get('equip_skill_attr_add', state['base']['level'])
    return {name: data[f'{name}_{rank}'] for name in ('min_atk', 'max_atk')}


def chuanshi(state, tw, raw_id):
    """Validate the exact two-way TW transition before the existing atomic R2 conversion."""
    if not _level_ok(state) or not growth.unlocked_rule(state, tw, 65, 'making'):
        return LEVEL
    item, row = _equip(state, tw, raw_id)
    if item is None:
        return NO_EQUIP
    source, target = row['id'], row.get('cs_no')
    school = tw.rows['equip_chuanshi_data'].get(state['base'].get('school'))
    reverse = tw.rows['equip_cs_target_nos'].get(target)
    if (not school or not reverse or reverse.get('cs_no') != source
            or (source, target) not in zip(school['source_no'], school['target_no'], strict=True)):
        return BAD_MATERIAL
    if tw.get('equips', target).get('level_require', 0) > MAX_LEVEL:
        return LEVEL
    return equip_rebuild.chuanshi(state, tw, raw_id)


def _transfer_skills(tw, old, new, sources, destinations):
    """Return the total price for previously locked destination slots, or None."""
    valid = (ACTIVE, *_skill_slots(tw))
    if (len(sources) != len(destinations) or len(sources) > len(valid)
            or any(type(i) is not int or i not in valid for positions in (sources, destinations)
                   for i in positions) or len(set(sources)) != len(sources)
            or len(set(destinations)) != len(destinations)):
        return None
    cost = 0
    for source, target in zip(sources, destinations):
        entry = _slot(old, source)
        if not entry or entry.get('passive_skill', ACTIVE) <= 0:
            return None
        dest = _slot(new, target)
        if dest is None:
            cost += tw.get('equip_teji_config', 1)['equip_skills_unlock_price'][target]
            dest = new.setdefault('own_skills', {}).setdefault(target, {})
        # text_msg[118202/118203]: EquipInherit asks before replacing the target.
        _extract(dest)
        dest.update(_extract(entry))
    if sources:
        _promote(old)
    return cost


def inherit(state, tw, *args):
    """Accept both direct and helper call shapes, with no duplicate registration."""
    if len(args) == 8:
        args = (*args[:5], False, False, 0, 0, *args[5:])
    if len(args) != 12:
        return INVALID
    (src, dst, power, refine, reinforced, purified, finecut,
     src_plan, dst_plan, sources, destinations, request) = args
    if not (reinforced or purified or sources or destinations):
        return growth.inherit(state, tw, *args)
    if (any(type(flag) not in (int, bool) or flag not in (0, 1) for flag in args[2:7])
            or type(sources) not in (tuple, list) or type(destinations) not in (tuple, list)
            or any(type(plan) is not int or plan != 0 for plan in (src_plan, dst_plan))):
        return INVALID
    if finecut or not _level_ok(state) or not growth.unlocked_rule(state, tw, 7):
        return LEVEL
    trial = growth._trial(state)
    old, old_row = _equip(trial, tw, src)
    new, new_row = _equip(trial, tw, dst)
    if old is None or new is None:
        return NO_EQUIP
    if old is new:
        return growth.INHERIT_EMPTY
    if old_row['subtype'] != new_row['subtype']:
        return INHERIT_SUBTYPE if purified else growth.INHERIT_SLOT
    level = new_row.get('level_require', 1)
    price = next((row for row in tw.rows['inherit_cost'].values()
                  if row['level_min'] <= level <= row['level_max']), None)
    if not price:
        return INVALID
    cost = _transfer_skills(tw, old, new, sources, destinations)
    if cost is None:
        return TEJI_SLOT
    cost += price['inherit_skill_cost'] * len(sources)
    if reinforced:
        if state['base']['level'] < tw.get('equip_refine_enhance_config', 1)['role_level_require']:
            return LEVEL
        if (not old.get('refine_enhance_level') or new.get('refine_enhance_level')
                or new.get('refine_enhance_failed_cnt')):
            return growth.INHERIT_EMPTY
        for key in ('refine_enhance_level', 'refine_enhance_failed_cnt'):
            new[key] = old.pop(key, 0)
        cost += price['inherit_refining_reinforce_cost']
    if purified:
        if not growth.unlocked_rule(state, tw, 114, 'jinglian'):
            return LEVEL
        if (not old.get('purify_level') or new.get('purify_level')
                or old_row.get('jinglian_mode') != new_row.get('jinglian_mode')):
            return INHERIT_MODE
        for key in ('purify_level', 'purify_enhance_level'):
            new[key] = old.pop(key, 0)
        cost += tw.get('equip_purify_config', 1)['jinglian_inherit_cost']
    if old.get('bind'):
        new['bind'] = 1
    if power or refine:
        err = growth.inherit(trial, tw, src, dst, power, refine, False, [], [], request)
        if err:
            return err
    err = upgrade.pay(trial, cost, {})
    if not err:
        growth._commit(state, trial)
    return err


def bonuses(state, tw):
    """Only the additional unrounded values. equipment.bonuses already adds base refine."""
    result = Counter()
    for item, row in sorted(_active(state, tw), key=lambda pair: pair[0]['No']):
        # Equip.get_equip_skill_attr:787 adds the active entry only.
        result.update(item.get('add_skill', {}))
        if item.get('purify_level'):
            for field, mode in zip(('purify_level', 'purify_enhance_level'), _modes(tw, row)):
                for prop, value in mode.get(f'jinglian_{item.get(field, 0)}_attr', ()):
                    name = tw.rows['attr_name_consts'].get(prop, {}).get('prop_name_en')
                    if name:
                        result[name] += value
        if level := item.get('refine_enhance_level'):
            step = tw.get('equip_refine_enhance_data', level)
            for prop, value in item.get('refine_info', {}).values():
                name = tw.get('attr_name_consts', prop)['prop_name_en']
                result[name] += value * step['increase_percent'] / 100.0
        if slot := item.get('mingzhui_slot'):
            if slot > 0 and (jade := _jade(tw, slot)):
                key = f"{row['mingzhui_type']}_{jade[0]}"
                result.update(dict(tw.get('mingzhui_numeric', key)['valid_numeric_list']))
    return dict(result)


# Arity comes from the direct TW call sites. Inherit, forge and chuanshi reuse
# the existing routes in imp_equip_attr, imp_life_craft and imp_equip_guild_r2.
ARITIES = {
    'rpc_purify_equip': 1, 'rpc_purify_enhance_equip': 1,
    'rpc_refine_enhance_equip': 2, 'rpc_fumo_slot_equip': 4,
    'rpc_equip_attr_teji_exchange': 2, 'rpc_unlock_teji_slot': 2,
    'rpc_change_equip_teji': 2, 'rpc_equip_attr_teji_take_off': 2,
    'rpc_equip_mingzhui_unlock_slot': 1, 'rpc_equip_mingzhui_take_on': 2,
    'rpc_equip_mingzhui_take_off': 1, 'rpc_equip_mingzhui_switch_side_in_place': 1,
    'rpc_equip_mingzhui_upgrade_in_place': 1,
    'rpc_mingzhui_upgrade': 1, 'rpc_mingzhui_quick_compose': 2,
    'rpc_mingzhui_switch_side': 1, 'rpc_mingzhui_decompose': 1,
    'rpc_mingzhui_decompose_to_peace': 1, 'rpc_mingzhui_stuff_decompose': 1,
    'rpc_mingzhui_view_take_on': 0, 'rpc_mingzhui_view_take_off': 0,
}


def _operate(state, tw, name, args, in_battle, rng):
    if name.startswith('rpc_purify_'):
        return purify(state, tw, *args, enhance=name == 'rpc_purify_enhance_equip')
    if name == 'rpc_refine_enhance_equip':
        return refine_enhance(state, tw, *args, rng=rng)
    if name == 'rpc_fumo_slot_equip':
        return _fumo(state, tw, *args)
    if 'teji' in name:
        return TEJI_BATTLE if in_battle else _teji(state, tw, name, *args)
    if not growth.unlocked_rule(state, tw, 132, 'mingzhui'):
        return LEVEL
    op = name.partition('mingzhui_')[2]
    if in_battle:
        if op.startswith('switch_side'):
            return 150035
        if op == 'take_on':
            return 150036
        if 'decompose' in op:
            return 150037
        if op == 'take_off':
            return 150038
    if op.startswith('view_'):
        return _view(state, tw, op == 'view_take_on')
    if name.startswith('rpc_equip_'):
        return _equip_jade(state, tw, op, *args)
    if op == 'quick_compose':
        return _compose(state, tw, *args)
    return _bag_jade(state, tw, op, *args)


def publish(state, draft, tw):
    """Merge the changed persistent fields, preserving transient item, base and dye data."""
    growth._commit(state, draft)
    if 'silver' in draft['base']:
        state['base']['silver'] = draft['base']['silver']
    for key, stack in item_entries(draft.get(NORMAL_BAG, {})):
        # _commit already merged counts. An in-place jade can change No and bind.
        state[NORMAL_BAG][key]['No'] = stack['No']
        if 'bind' in stack:
            state[NORMAL_BAG][key]['bind'] = stack['bind']
    worn = state.get('equip_views', {}).get('dress_views', {})
    new = draft.get('equip_views', {}).get('dress_views', {})
    for no in worn.keys() - new.keys():
        if is_mingzhui_view(tw, no):
            del worn[no]
    for no in new.keys() - worn.keys():
        if is_mingzhui_view(tw, no):
            worn[no] = new[no]


def apply(state, tw, name, args, *, in_battle=False, in_fair_lunjian=False, rng=None):
    """One detached edit. Only a paid refinement roll may commit with a nonzero code."""
    if type(name) is not str or type(args) not in (tuple, list) or len(args) != ARITIES.get(name):
        return INVALID
    if not _level_ok(state):
        return LEVEL
    # FairLunjianService:131/137 and EquipAttrService.refine_enhance_equip:543.
    if in_fair_lunjian and name == 'rpc_change_equip_teji':
        return TEJI_FAIR
    if in_fair_lunjian and name == 'rpc_refine_enhance_equip':
        return FAIR_BLOCKED
    trial = growth._trial(state)
    if 'dress_views' in state.get('equip_views', {}):
        views = state['equip_views']
        trial['equip_views'] = dict(views, dress_views=dict(views['dress_views']))
    err = _operate(trial, tw, name, args, in_battle, rng)
    if err in (OK, REFINE_FAILED):
        refresh_view(trial, tw)
        publish(state, trial, tw)
    return err
