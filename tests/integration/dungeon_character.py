"""TW 63.1.1.79 level-129 loadouts on a fresh, isolated database."""
from collections import Counter
import math
import time

from hjyy.protocol.entity_id import new_id
from hjyy.services import (equip_gems, equip_refine, equip_repair, equip_upgrade, equipment, growth,
                           jingmai, level_cap, p9_equip_deep, potential)


HUASHAN, SCHOOL, WUDANG = 1, 3, 4
BASIC, RENEW, HEAL, CLEANSE = 301, 310, 324, 325
FOOD, POTION, MANA = (313058, 314062, 313055), 315006, 316004
# equips.school_require / level_require / subtype: 御世, class offhand,
# 沧澜 armour, then the four 霹雳 / 碟音 / 重阳 PvE accessories.
GEAR = {
    HUASHAN: (1011249, 102192, 103120, 104120, 105120, 106120, 107120,
              108120, 109108, 110108, 111108, 112108),
    SCHOOL: (1013249, 102392, 103320, 104320, 105320, 106320, 107320,
             108320, 109308, 110308, 111308, 112308),
    WUDANG: (1014249, 102492, 103420, 104420, 105420, 106420, 107420,
             108420, 109408, 110408, 111408, 112408),
}
# attr_name_consts and school_attrs_summary: STR/wind, VQI/water,
# VQI/primordial. Keep the solo Yunmeng's original gem and refine order.
GEM_ORDER = {
    HUASHAN: (2, 1, 4, 5, 8, 6, 7, 15, 33, 16),
    SCHOOL: (3, 1, 4, 5, 8, 6, 7, 48, 35, 37, 36),
    WUDANG: (3, 1, 4, 5, 8, 6, 7, 17, 34, 18),
}


def food_for(school):
    # stuff_items.buff_no -> buffs[19033/19023]: physical vs magic attack.
    return (313057, *FOOD[1:]) if school == HUASHAN else FOOD


def clear_box(tw, scene):
    """Only the fixed box, never an earlier-sorting random item in the same grant."""
    reward = tw.get('fuben_rewards', scene)['one_time_bonus']
    box, = [no for no, low, high in tw.get('rewards', reward)['fixed_stuff']
            if low == high == 1 and tw.rows['stuff_items'].get(no, {}).get('item_box')]
    return box


def meridians(tw, school=SCHOOL):
    """Walk the actual line graph and charge every step, including switch groups."""
    state = dict(base=dict(school=school, gold=0))
    bag = jingmai.JingmaiBag.load(tw)
    bag.initialize(state)
    bottle, unit = tw.get('jingmai_setting', 1)['jingluo_item'][0]
    for plan, spec in sorted(tw.rows['jingmai_data'].items()):
        if jingmai.check_group_lock_status(state, tw, spec['unlock_class']):
            raise AssertionError(f'prerequisite for meridian {plan}')
        graph = [n for n, row in tw.rows['jingmai_graph'].items()
                 if row['jingmai_plan_id'] == plan and not tw.get('jingmai_point', n).get('xuewei_hide')]
        for n in sorted(graph):
            row = tw.get('jingmai_point', n)
            if row.get('xuewei_unlock_condition_id'):
                continue
            edge = tw.rows['jingmai_line_exp'].get(n)
            if edge and tw.get('jingmai_graph', n)['branch_level'] == 1:
                count = math.ceil(edge['exp_max'] / unit)
                bag.grant(state, bottle, count)
                if jingmai.line_exp_by_stuff(state, tw, plan, n, bottle, count):
                    raise AssertionError(f'failed to unlock line {n}')
            for item, amount in row.get('xuewei_unlock_cost_item', ()):
                bag.grant(state, item, amount)
            if jingmai.unlock(state, tw, plan, n):
                raise AssertionError(f'failed to unlock point {n}')
            stage = 2
            while (cost := jingmai._upgrade_costs(tw, n, stage)) and jingmai._has_effect(tw, n, stage, school):
                for item, amount in cost['stuffs']:
                    bag.grant(state, item, amount)
                state['base']['gold'] += cost.get('gold', 0)
                if jingmai.upgrade(state, tw, plan, n):
                    raise AssertionError(f'failed to upgrade point {n} to {stage}')
                stage += 1
    return state[jingmai.DATA]


def prepare_character(state, world, *, school=SCHOOL):
    """Isolated character creation, before any team or encounter exists.

    Use a full level-120 PvE set, table-approved rolls, stat points,
    stages, sockets and enhancements. No writing attack or damage attributes.
    """
    tw = world.tw
    level = level_cap.HARD_CAP
    base = state['base']
    assert base['school'] == school
    base.update(level=level, exp=tw.level_start(level))
    potential.sync_points(state, tw)
    main = tw.get('attr_name_consts', GEM_ORDER[school][0])['prop_name_en']
    if potential.allocate(state, tw, 0, {main: base['potential_point'][0]}) != potential.ERR_OK:
        raise AssertionError('potential')
    skills = state['skills']
    # The skill_panel opener owns the level of every combo and variant.
    # Normal attacks have no upgrade gate, ultimates use juexue_enhance_exp.
    for index, sid in enumerate(skills['slot']):
        if not sid or sid not in skills:
            continue
        slot = tw.get('skill_panel', (school, index))['skill_slot']
        if not (slot.startswith('skill_') or slot == 'big_skill_1'):
            continue
        while (cost := growth._cost(tw, sid, skills[sid]['_level'])) and cost[0] <= level:
            skills[sid]['_level'] += 1
        tw.get('skill_dmg', f"{sid}_{skills[sid]['_level']}")
    state[jingmai.DATA] = meridians(tw, school)
    # 120-level class weapons, armour and four PvE accessories. Excludes
    # temporary PvP adjustment equipment, companions and stage-only buffs.
    rows = [tw.get('equips', n) for n in GEAR[school]]
    gems = {r['gem_prop']: n for n, r in tw.rows['stuff_items'].items()
            if r.get('gem_level') == 8 and r.get('gem_prop') and not r.get('stone_add_buff')}
    base.setdefault('gold', 0)
    repairs = Counter()
    for subtype, row in enumerate(rows, 1):
        assert (row['school_require'], row['level_require'], row['subtype']) == (school, 120, subtype)
        attrs = {k: row[k + '_MAX'] for k in equipment.ATTRS if row.get(k + '_MAX')}
        item = equipment._entry(row, attrs)
        curve = equip_upgrade._curve(tw, row)
        cap = min(len(curve), tw.get('equip_enhance_limit', level)['enhance_max_level'])
        if cap:
            item.update(enhance_level=cap, power=curve[cap - 1])
        if row.get('upstep_num'):
            item.update(stage=row['upstep_num'])
        if row.get('mingzhui_type'):
            item['mingzhui_slot'] = p9_equip_deep._jade_no(
                tw, tw.get('mingzhui_misc', 1)['max_level'], 1)
        detail = equip_refine._detail(tw, row, 3)
        # Refine mode 3 with 305001 then 305002 can keep two equal rolls
        # and roll a third. A fourth would violate _valid_info.
        roll = 19 if school == SCHOOL else GEM_ORDER[school][0]
        lines = {i: [detail[f'item_prop_{slot}'], detail[f'item_max_{slot}']]
                 for i, slot in enumerate((roll, roll, roll, 1, 6), 1)}
        item.update(refine_info=lines, refine_info_new={}, limit_refine_last_ts=int(time.time()),
                    limit_refine_count=1)
        item['refine_enhance_level'] = tw.get('equip_refine_enhance_level', level)['refine_enhance_level']
        ordinary, enhanced = p9_equip_deep._modes(tw, row)
        if ordinary:
            item['purify_level'] = ordinary['jinglian_level']
            item['purify_enhance_level'] = p9_equip_deep._enhance_cap(enhanced, item['purify_level'])
        mode = tw.rows['diamond_mode'].get(row.get('gem_mode'), {})
        for hole in equip_gems.SLOTS:
            for prop in GEM_ORDER[school]:
                gem = gems[prop]
                if (prop in mode.get(f'gem_proplist_hole{hole}', ())
                        and equip_gems._slot(tw, state, row, item, hole, gem) == equip_gems.OK):
                    item.setdefault('diamond_info', {})[hole] = gem
                    break
        state[equipment.WORN][new_id().hex()] = item
        recipe = equip_repair.get_repair_sys_d(tw, row)
        repairs[recipe['repair_requireprop_no']] += recipe['repair_requireprop_amount'] * 32
        base['gold'] += recipe['specialrepair_cost'] * recipe['repair_requireprop_amount'] * 32
    for number, amount in (*repairs.items(), (POTION, 512), (MANA, 512), *((n, 64) for n in food_for(school))):
        world.normal_items.grant(state, number, amount)
    equipment.validate(state, tw)
    growth.recalculate(state, tw, initial=True)
    return b'prepared_dungeon_character'
