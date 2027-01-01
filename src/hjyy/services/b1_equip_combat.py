"""TW 63.1.1.79 B1 equipment, armory and combat. server-only draft.

Operations receive detached owner data from a property transaction. A refusal
aborts that transaction before state, receipt or inventory is published.
"""
from collections import Counter
from copy import deepcopy
from random import randint
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.equipment import ATTRS, BAG, WORN
from hjyy.sync.live import FieldError
from hjyy.sync.p9_equip_deep import iter_items
from hjyy.sync.p12_growth_trade import PLANS, XINDE
from hjyy.sync.schema import View
from . import diamonds, equip_gems as gems, equip_growth as growth, equip_rebuild as rebuild
from . import equip_refine as refine, equip_upgrade as upgrade, equipment, item_routing
from . import p9_zongpai as z, p12_growth_trade_gaps as trade
from .tables import positive
from .task_items import NORMAL_BAG, item_entries
from .zongmen_buildings import Refused

OK, INVALID = upgrade.OK, upgrade.INVALID
# common/errcode.py:4089–4105 and equip_new/equip_kezi.py:256,271.
BOOK_LOCKED, RING_LOCKED, WRONG_SCHOOL = 121312, 121313, 121325
KEZI_INVALID, KEZI_EMPTY, KEZI_STUFF = 113862, 113881, 113883


def require(test, code=INVALID, reason='invalid_argument'):
    if not test:
        raise Refused(code, reason)


def text(value, limit):
    if type(value) is bytes:
        try:
            value = value.decode('utf8')
        except UnicodeError:
            raise Refused(INVALID, 'encoding') from None
    require(type(value) is str and len(value) <= limit and (not value or value.isprintable()))
    return value


def pay(state, coin, costs):
    due = Counter()
    for no, qty in costs:
        require(positive(no) and positive(qty))
        due[no] += qty
    if code := upgrade.pay(state, coin, due):
        raise Refused(code, 'insufficient_cost')


def _charge_notes(state, tw, costs):
    # Stuffs type 3113 lives in xinde_stuffs_data. Reuse the exact paid
    # quantity invariant in P12's 青铁 return, even after consuming a partial stack.
    due = Counter()
    for no, qty in costs:
        require(positive(no) and positive(qty) and tw.get('stuff_items', no)['subtype']
                in tw.get('stuff_config', 17)['item_subtype'])
        due[no] += qty
    require(due)
    bag = state.get(XINDE, {})
    plan = []
    for key, stack in sorted(item_entries(bag), key=lambda it: (-it[1].get('bind', 0), it[1]['index'])):
        no = stack['No']
        if due[no]:
            take = min(stack['wrap_count'], due[no])
            plan.append((key, take))
            due[no] -= take
    require(not any(due.values()), z.NO_STUFF)
    for key, amount in plan:
        item = bag[key]
        item['wrap_count'] -= amount
        if '_paid_count' in item:
            item['_paid_count'] -= amount
        if not item['wrap_count']:
            del bag[key]


def armory(state, tw, name, args):
    """homeland_armory_sword_book_unlock:139–169,193 selects cost index 0/1.
    homeland_armory_service:250,258 and avatar/bingqiku:189 use real book
    and point keys. Only the selected first-ring costs are collected.
    """
    if code := z.armory_request(state, tw, name, args):
        raise Refused(code, 'armory_gate')
    school, book, choice = args[:3]
    require(positive(school) and positive(book) and type(choice) is int)
    source = tw.rows['bingqiku_weapons'].get(book)
    require(source and source['school_id'] == school, WRONG_SCHOOL)
    bag = state['bqk_data']
    current = bag.get(school, {}).get(book, {})
    if name == 'rpc_bqk_unlock_jianpu':
        require(not current.get('unlocked') and choice in (0, 1))
        cost = source.get(f'unlock_cost{choice + 1}')
        require(cost and len(cost) == 2 and all(map(positive, cost)))
        require(item_routing.consume_material(state, tw, *cost), z.NO_STUFF)
        # SERVER_DRAFT_POLICY: first ring is accessible when the book opens,
        # without granting any point. Rings 2 and 3 still require breakthrough.
        bag.setdefault(school, {})[book] = {
            'unlocked': 1, 1: {'unlock_data': {'unlocked': 1}, 'point_data': {}}}
        return
    point = args[3]
    require(positive(point) and trade.valid_weapon_point(tw, school, book, choice, point))
    require(current.get('unlocked'), BOOK_LOCKED)
    ring = current.get(choice, {})
    require(ring.get('unlock_data', {}).get('unlocked'), RING_LOCKED)
    offer = trade.weapon_ring(state, tw, book, choice)
    require(not offer['gate'] and not offer['points'][point]['unlocked'])
    _charge_notes(state, tw, offer['points'][point]['cost'])
    ring.setdefault('point_data', {})[point] = {'unlocked': 1}


def owned(state, value, *, bag_only=False, pile=False):
    found = growth._locate(state, value)
    require(found and (not bag_only or found[2] == BAG), upgrade.NO_EQUIP)
    require(pile or not found[1].get('is_piled'))
    return found[:2]


def _kezi_valid(tw, inscription):
    if type(inscription) is not dict or inscription.keys() != {'content', 'rule_id', 'color'}:
        return False
    words = inscription['content']
    rule = inscription['rule_id']
    return (positive(rule) and rule in tw.rows['equip_kezi'] and type(words) is str
            and 0 < len(words) <= tw.get('equip_misc', 1)['word_limit'] and words.isprintable()
            and type(inscription['color']) is str
            and inscription['color'] in tw.get('equip_kezi', rule)['color'])


def inscription(state, tw, args):
    # equip_new/equip_kezi:36,158,256,271,298. No text travels to a remote filter.
    raw, words, rule, color = args
    _, item = owned(state, raw)
    words = text(words, tw.get('equip_misc', 1)['word_limit'])
    require(positive(rule) and rule in tw.rows['equip_kezi'], KEZI_INVALID)
    value = dict(content=words, rule_id=rule, color=text(color, 32))
    require(value['color'] in tw.get('equip_kezi', rule)['color'], KEZI_INVALID)
    require(words or item.get('kezi'), KEZI_EMPTY)
    require(item.get('kezi') != value, KEZI_INVALID)
    z._pay(state, (tw.get('equip_kezi', rule)['cost_stuff_no'],), KEZI_STUFF)
    if words:
        item['kezi'] = value
    else:
        del item['kezi']


def saved_fields(item, tw, row):
    """Only validated optional fields extend the engine's strict item whitelist."""
    out = {}
    if 'kezi' in item:
        if not _kezi_valid(tw, item['kezi']):
            raise FieldError((BAG,), 'invalid_inscription')
        out['kezi'] = item['kezi']
    if 'is_piled' in item or 'pile_up_count' in item:
        count = item.get('pile_up_count')
        if (type(item.get('is_piled')) is not int or item.get('is_piled') != 1
                or not positive(count) or count > row.get('pile_up_num', 0)
                or item.get('durability') != 1 or not _plain(item)
                or _min_attrs(row)[0] != item['BASE_ATTR']):
            raise FieldError((BAG,), 'invalid_equipment_stack')
        out.update(is_piled=1, pile_up_count=count)
    if 'refine_info_cand' in item or 'refine_info_new_cand' in item:
        old, new = item.get('refine_info_cand'), item.get('refine_info_new_cand')
        if (type(old) is not dict or type(new) is not dict or set(old) != {1} or set(new) != {1}
                or type(old[1]) is not dict or type(new[1]) is not dict):
            raise FieldError((BAG,), 'invalid_refine_plan')
        if old[1] or new[1]:
            refine.saved_fields(dict(item, refine_info=old[1], refine_info_new=new[1]), tw, row)
        out.update(refine_info_cand=old, refine_info_new_cand=new)
    return out


def _candidate(state, raw, plan):
    item = upgrade.find_item(state, raw)
    if item and type(plan) is int and plan == 1 and plan in item.get('refine_info_cand', {}):
        return item


def _toggle(item, plan):
    for name in (refine.CURRENT, refine.PREVIEW):
        choices = item[name + '_cand']
        item[name], choices[plan] = choices[plan], item.get(name, {})


def _refine_candidate(state, tw, raw_id, plan, action, *args, **kwargs):
    # equip_refine:596,629,647 and avatar/equips:275. Share preview costs,
    # lock checks and per-day count with the primary slot.
    trial = growth._trial(state)
    item = _candidate(trial, raw_id, plan)
    if not item:
        return refine.PLAN_LOCKED
    _toggle(item, plan)
    err = action(trial, tw, raw_id, *args, 0, **kwargs)
    if not err:
        _toggle(item, plan)
        growth._commit(state, trial)
    return err


def refine_preview(state, tw, raw_id, mode, mold, locks, plan, *, now, created, in_battle=False):
    return _refine_candidate(state, tw, raw_id, plan, refine.preview, mode, mold, locks,
                             now=now, created=created, in_battle=in_battle)


def refine_confirm(state, tw, raw_id, accept, plan):
    return _refine_candidate(state, tw, raw_id, plan, refine.confirm, accept)


def refine_plan(state, tw, args, *, unlock):
    raw, index = args
    require(type(index) is int and index == 1, refine.PLAN_LOCKED)
    require(upgrade.unlocked(state, tw, 6), upgrade.LEVEL)
    _, item = owned(state, raw)
    if unlock:
        # equip_refine:662–692. Candidate slot 1 is the second plan.
        require(not item.get('refine_info_cand'), refine.PLAN_LOCKED)
        pay(state, *trade.plan_cost(tw, 'refine', index + 1))
        item['refine_info_cand'] = {index: {}}
        item['refine_info_new_cand'] = {index: {}}
    else:
        require(_candidate(state, raw, index), refine.PLAN_LOCKED)
        require(item.get('refine_info') or item['refine_info_cand'][index])
        _toggle(item, index)


def diamond_plan(state, tw, number, now, *, unlock):
    """equip_diamond:534–545 and avatar/diamond_fangan:26–92.

    A plan is a description, never a source of stones. Exchange only the
    net difference against the real bag, including the vacated sockets.
    """
    require(upgrade.unlocked(state, tw, 4), upgrade.LEVEL)
    plans = state[PLANS]
    cfg = tw.get('diamond_fangan', 1)
    require(positive(number) and number <= cfg['diamonds_config_num'])
    if unlock:
        require(number == plans['max_fangan'] + 1)
        pay(state, *trade.plan_cost(tw, 'diamond', number))
        plans['max_fangan'] = number
        return
    require(number <= plans['max_fangan'] and plans['current_fangan'] != number)
    require(now - plans['last_swich_ts'] >= cfg['diamonds_config_switch_cd'])
    trial = {**state, PLANS: deepcopy(plans)}
    current = trial[PLANS]
    current['current_fangan'] = current['current_fangan'] or cfg['free_diamonds_config_num']
    for _, item in iter_items(state[WORN]):
        trade._save_slots(trial, tw, item)
    # SERVER_DRAFT_POLICY: first switch starts from the currently fitted gems.
    current.setdefault(number, deepcopy(current.get(current['current_fangan'], {})))
    wanted = current[number]
    changes, need, freed = {}, Counter(), {}
    for key, item in iter_items(state[WORN]):
        row = tw.get('equips', item['No'])
        if row['subtype'] not in wanted:
            continue
        desired = {}
        for hole, spec in wanted[row['subtype']].items():
            ref = tw.rows['jewel_type_level'].get(f"{spec['diamond_type']}_{spec['diamond_level']}")
            require(ref, gems.BAD_RECIPE)
            no = ref['jewel_no']
            require(not gems._slot(tw, state, row, item, hole, no), gems.BAD_SLOT)
            desired[hole] = no
        # Keep stationary stones where they are. Pool the actual bindings of
        # displaced stones only. A saved plan contains no binding information.
        previous = item.get('diamond_info', {})
        bound = item.get('_diamond_bind', {})
        retained = {}
        for hole, no in previous.items():
            if desired.get(hole) != no:
                freed.setdefault(no, []).append(bound.get(hole, 0))
            elif hole in bound:
                retained[hole] = 1
        need.update(no for hole, no in desired.items() if previous.get(hole) != no)
        changes[key] = desired, retained
    if need or freed:
        bag = diamonds.DiamondItems.load(tw)
        trial = gems._trial(state)
        missing = need - Counter({no: len(flags) for no, flags in freed.items()})
        code = gems._exchange(trial, bag, missing, None, taken=freed)
        require(not code, code)
        for key, (slots, retained) in changes.items():
            previous = state[WORN][key].get('diamond_info', {})
            for hole, no in slots.items():
                if previous.get(hole) != no and freed[no].pop():
                    retained[hole] = 1
        for no, flags in freed.items():
            for bind, qty in Counter(flags).items():
                bag.grant(trial, no, qty, bind=bind)
        state[diamonds.BAG] = trial[diamonds.BAG]
        for key, (slots, retained) in changes.items():
            if retained:
                state[WORN][key]['_diamond_bind'] = retained
            else:
                state[WORN][key].pop('_diamond_bind', None)
            if slots:
                state[WORN][key]['diamond_info'] = slots
            else:
                state[WORN][key].pop('diamond_info', None)
    current.update(current_fangan=number, last_swich_ts=now)
    state[PLANS] = current


# EquipStudioService.check_can_pile_up:465–509, text_msg[112532].
# Only basic equipment with no extra features may change to a pile.
_SIMPLE = frozenset(('No', 'index', 'bind', 'durability', 'durability_max',
                     'base_attr_initialized', 'BASE_ATTR', 'BASE_ATTR_RATE',
                     'stage', 'is_piled', 'pile_up_count'))


def _plain(item):
    return (not item.keys() - _SIMPLE - {'diamond_info'} and item.get('diamond_info', {}) == {}
            and item.get('stage', 1) == 1
            and item['durability'] > 0)


def _min_attrs(row):
    base = {}
    for key in ATTRS:
        if bounds := rebuild._bounds(row, key, base):
            base[key] = bounds[0]
    return equipment._attributes(row, base)


def pile(state, tw, raw_ids):
    bag = state[BAG]
    require(type(raw_ids) is list and 0 < len(raw_ids) <= bag['capacity'])
    keys = [owned(state, raw, bag_only=True)[0] for raw in raw_ids]
    require(len(keys) == len(set(keys)))
    for key in keys:
        item = bag[key]
        row = tw.get('equips', item['No'])
        require(_plain(item) and positive(row.get('pile_up_num')))
    for key in keys:
        item = bag[key]
        row = tw.get('equips', item['No'])
        item.pop('diamond_info', None)
        item['BASE_ATTR'], item['BASE_ATTR_RATE'] = _min_attrs(row)
        item.update(durability=1, is_piled=1, pile_up_count=1)
        # Never merge unlike durability ceilings, bind flags or other
        # tracked attributes. Each split preserves the normalized instance.
        fields = item.keys() - {'index', 'pile_up_count'}
        for other, stack in iter_items(bag):
            if (key != other and stack.get('is_piled') and stack.keys() == item.keys()
                    and all(stack[k] == item[k] for k in fields)
                    and stack['pile_up_count'] < row['pile_up_num']):
                stack['pile_up_count'] += 1
                break
        else:
            continue
        del bag[key]


def unpile(state, raw_id, amount):
    key, item = owned(state, raw_id, bag_only=True, pile=True)
    require(item.get('is_piled') and positive(amount) and amount <= item['pile_up_count'])
    bag = state[BAG]
    count = item['pile_up_count'] - amount
    require(amount - int(not count) <= bag['capacity'] - len(bag) + 1, growth.BAG_TOO_FULL)
    if count:
        item['pile_up_count'] = count
    else:
        del bag[key]
    for index in range(amount):
        release = deepcopy(item)
        del release['is_piled'], release['pile_up_count']
        release['index'] = equipment._free(bag)
        bag[key if not count and not index else new_id().hex()] = release


def _return_stages(state, tw, item, stage):
    """text_msg[113360,113875]. Only return the exact consumed stages."""
    row = tw.get('equips', item['No'])
    require(positive(stage) and stage <= item.get('stage', 1))
    stuffs, coin = Counter(), 0
    for n in range(stage + 1, item.get('stage', 1) + 1):
        recipe = tw.get('equip_stage', 100 * row['upstep_mode'] + n)
        require(recipe['upstep_to_level'] == n and recipe['upstep_id'] == row['upstep_mode'])
        for no, qty in zip(recipe.get('cost_stuff_no_list', ()),
                           recipe.get('cost_stuff_num_list', ()), strict=True):
            stuffs[no] += qty
        coin += recipe.get('cost_coin', 0)
    item_routing.grant_stacks(state, tw, stuffs.items(), bind=1)
    state['base']['gold'] = state['base'].get('gold', 0) + coin
    item['stage'] = stage
    return dict(stuffs)


def clear(state, tw, raw_id, *, stages_only):
    # equip_func.down_step_equip:362 and float_ui_manager.prepare_exchange:930.
    # SERVER_DRAFT_POLICY: release sockets during trade preparation. Refuse
    # unpriced enhancement resets rather than erasing refinements for free.
    _, item = owned(state, raw_id, bag_only=not stages_only)
    if stages_only:
        require(growth.unlocked_rule(state, tw, 14, 'making'), upgrade.LEVEL)
        require(item.get('stage', 1) > 1)
        result = _return_stages(state, tw, item, 1)
    else:
        require(not any(item.get(k) for k in ('power', 'purify_level', 'refine_info', 'refine_info_new',
                                               'refine_info_cand', 'own_skills', 'REBUILD_BASE_ATTR')))
        require(item.get('diamond_info') or item.get('stage', 1) > 1)
        result = Counter(_return_stages(state, tw, item, 1))
        bag = diamonds.DiamondItems.load(tw)
        bound = item.pop('_diamond_bind', {})
        for hole, no in item.pop('diamond_info', {}).items():
            bag.grant(state, no, 1, bind=bound.get(hole, 0))
            result[no] += 1
    return {'stuffs': dict(result)}


def engrave(state, tw, raw_id, stage):
    """equip_func._check_engrave:202–230 and text_msg[112330] consume the source."""
    key, item = owned(state, raw_id, bag_only=True)
    require(_plain(dict(item, stage=1)) and positive(stage))
    row = tw.get('equips', item['No'])
    options = dict(row.get('multi_engrave_prop_num', ()))
    if not options and row.get('engrave_prop_num'):
        options = {1: row['engrave_prop_num']}
    require(stage in options and stage <= item.get('stage', 1))
    no = options[stage]
    require(tw.get('stuff_items', no)['type'] == 2)
    refunds = Counter(_return_stages(state, tw, item, stage))
    item_routing.grant_stacks(state, tw, [(no, 1)], bind=item['bind'])
    refunds[no] += 1
    del state[BAG][key]
    return dict(refunds)


def pattern_root(tw, view):
    """cloth_utility.get_wenyang_root_view_no:2589 (display aliases only)."""
    require(positive(view) and view in tw.rows['equip_views'])
    root = tw.rows['equip_wenyang'].get(view, {}).get('pattern_num', view)
    require(root in tw.rows['equip_views'])
    return root


def swap_target(tw, source, school):
    """equip_attr_service.equip_attr_get_swap_dest_no:1205–1246."""
    require(positive(source) and positive(school))
    bad, corrected = tw.get('equip_error_stuff', 1)['equip_group']
    row = tw.get('equips', source)
    number = corrected if source == bad else source
    if row.get('main_sub'):
        suffix = row['main_sub']
        target = (1000 + row['subtype'] * 10 + school) * 10 ** max(2, len(str(suffix))) + suffix
    else:
        # Guanshan additionally requires the second-school kind; do not
        # turn a client-provided destination into a cross-kind conversion.
        require(school != 10)
        places = 1000 if number >= 1000000 else 100
        part = number // (10 * places) % 100
        target = ((number // (1000 * places) * 1000 + (part % 20 + school // 10 * 20) * 10
                   + school % 10) * places + number % places)
    return bad if target == corrected else target


def _replace(tw, state, item, target):
    old = tw.get('equips', item['No'])
    row = equipment._template(tw, target)
    require(row['subtype'] == old['subtype'] and row.get('level_require') == old.get('level_require'))
    equipment._eligible(state['base'], row)
    require(not item.get('REBUILD_BASE_ATTR') and not item.get('refine_info_new'))
    attrs = rebuild.converted_attrs(old, row, item['BASE_ATTR'])
    item['BASE_ATTR'], item['BASE_ATTR_RATE'] = equipment._attributes(row, attrs)
    item['No'] = target
    item['durability_max'] = min(row['durability'], item['durability_max'])
    item['durability'] = min(item['durability_max'], item['durability'])
    if row.get('bind_type') == 2:
        item['bind'] = 1
    equipment.validate(state, tw)


def swap(state, tw, raw, target):
    _, item = owned(state, raw, bag_only=True)
    cfg = tw.get('school_change_data', 1)
    school = state['base']['school']
    require(positive(target) and state['base']['level'] >= cfg['equip_change_lv'], upgrade.LEVEL)
    require(target != item['No'] and swap_target(tw, item['No'], school) == target)
    require(item.get('stage', 1) == 1 or
            tw.get('equips', item['No']).get('upstep_mode') ==
            tw.rows['equips'].get(target, {}).get('upstep_mode'))
    require(tw.rows['equips'].get(target, {}).get('school_require') == school)
    pay(state, cfg['equip_change_cost'], ())
    _replace(tw, state, item, target)


def gold_recipe(tw, no):
    """equip_onekey_transform:98,112–118,171 and text_msg[304134–137].
    Only source templates in the mapping are exchangeable. The cast cost
    and the separate level cost can include the same material.
    """
    item = tw.get('equips', no)
    link = tw.rows['equip_auto_level_up_data'].get(no)
    require(link and link['pve_id'] == no and item['subtype'] == 2, 304134)
    target = equipment._template(tw, link['gold_id'])
    require(target['subtype'] == item['subtype']
            and target.get('school_require') == item.get('school_require')
            and target['level_require'] == item['level_require'], 304134)
    token, fee = tw.get('equip_auto_level_up_config', 1)['token']
    require(token == 3 and positive(fee))
    keys, cursor = set(), no
    while True:
        previous = [k for k, r in tw.rows['equips'].items() if r.get('cast_target_equip_no') == cursor]
        if not previous:
            break
        require(len(previous) == 1 and cursor not in keys, 304135)
        keys.add(cursor)
        cursor = previous[0]
    parts = [tw.get('equip_auto_level_up_upgrade_stuff', item['level_require'])['item']]
    if keys:
        parts.append(tw.get('equip_auto_level_up_stuff', len(keys))['item'])
    return link['gold_id'], fee, tuple(pair for part in parts for pair in part)


def auto_upgrade(state, tw, raw):
    """TW text_msg[304137–140], equip_onekey_transform:132–171,221–250,360–379.
    Retire the old ID. The preview is bound, unequipped, fully repaired and
    stage one. A bag source releases its own slot, a worn source needs one.
    """
    trial = growth._trial(state)
    key, item = owned(trial, raw)
    target, coin, goods = gold_recipe(tw, item['No'])
    if key in trial[WORN]:
        equipment.move(trial, tw, key, remove=True)
        item = trial[BAG][key]
    require(trial['base'].get('gold', 0) >= coin, 304136)
    pay(trial, coin, goods)
    before = trial['base']['gold']
    refunds = _return_stages(trial, tw, item, 1)
    _replace(tw, trial, item, target)
    durability = tw.get('equips', target)['durability']
    item.update(bind=1, durability=durability, durability_max=durability)
    result = new_id().hex()
    trial[BAG][result] = trial[BAG].pop(key)
    equipment.validate(trial, tw)
    growth._commit(state, trial)
    return dict(r=True, equip_id=result, stuffs=refunds, gold=trial['base']['gold'] - before)


def _fate_day(state, tw, now):
    from . import economy_core

    worn = state[WORN]
    if economy_core.expired(tw, worn.get('last_fate_ts', 0), now, economy_core.DAY):
        worn.update(last_fate_ts=now, fate_help_cnt=0, fate_help_other_cnt=0)
    return worn


def add_fate(state, tw, no, *, rng=randint):
    require(positive(no) and no in tw.rows['refine_fate_stuffs'])
    require(upgrade.unlocked(state, tw, 6), upgrade.LEVEL)
    cfg = tw.get('refine_fate_stuffs', no)
    worn = state[WORN]
    high = tw.get('refine_hudong', 1)['range'][1]
    before = worn.get('refine_fate', 0)
    require(before < high)
    require(item_routing.consume_material(state, tw, no, 1), upgrade.NO_MATERIAL)
    worn['refine_fate'] = min(high, before + rng(*cfg['luck_change']))
    return {'add_fate': worn['refine_fate'] - before}


def request_fate(state, tw, now):
    # equip_studio_service:157. Client's preformatted chat text is not forwarded.
    require(upgrade.unlocked(state, tw, 6), upgrade.LEVEL)
    worn = _fate_day(state, tw, now)
    require(worn['fate_help_cnt'] < tw.get('refine_hudong', 1)['help_num'])
    worn['fate_help_cnt'] += 1


def help_fate(helper, owner, tw, mode, no, now, *, rng=randint):
    """equip_studio_service:189–253. Only a verified open request may consume."""
    cfg = tw.get('refine_hudong', 1)
    require(positive(mode) and mode in (1, 2, 3))
    require(upgrade.unlocked(helper, tw, 6) and upgrade.unlocked(owner, tw, 6), upgrade.LEVEL)
    sender = _fate_day(helper, tw, now)
    require(sender['fate_help_other_cnt'] < cfg['provide_help_num'])
    bounds = cfg[f'help_change_{mode}']
    if mode == 3:
        require(positive(no) and no in cfg['help_need_3'])
        bounds = bounds[cfg['help_need_3'].index(no)]
        require(item_routing.consume_material(helper, tw, no, 1), upgrade.NO_MATERIAL)
    low, high = cfg['range']
    recipient = owner[WORN]
    old = recipient.get('refine_fate', 0)
    recipient['refine_fate'] = max(low, min(high, old + rng(*bounds)))
    sender['fate_help_other_cnt'] += 1
    return recipient['refine_fate'] - old


def gear(state, tw, name, args, now):
    if name == 'rpc_exchange_equip_jinwu':
        return auto_upgrade(state, tw, args[0])
    if name == 'rpc_select_target_config':
        # select_target_consts:4–25. Only the four declared exclusion flags.
        tag, = args
        require(type(tag) is int and 0 <= tag <= (1 | 2 | 4 | 8))
        state['select_target_config'] = tag
    elif name == 'rpc_set_auto_diamond_to_com_token':
        require(type(args[0]) in (int, bool) and args[0] in (0, 1))
        state['base']['auto_diamond_to_com_token'] = int(args[0])
    elif name == 'rpc_equip_kezi':
        inscription(state, tw, args)
    elif name in ('rpc_unlock_refine_plan', 'rpc_active_refine_plan'):
        refine_plan(state, tw, args, unlock=name == 'rpc_unlock_refine_plan')
    elif name in ('rpc_diamond_fangan_open_new', 'rpc_diamond_fangan_switch_number'):
        diamond_plan(state, tw, args[0], now, unlock=name == 'rpc_diamond_fangan_open_new')
    elif name == 'rpc_take_off_all_equips_at_once':
        for key, _ in list(iter_items(state[WORN])):
            equipment.move(state, tw, key, remove=True)
    elif name == 'rpc_equip_pile_up_one':
        pile(state, tw, [args[0]])
    elif name == 'rpc_equip_pile_up_multi':
        pile(state, tw, args[0])
    elif name == 'rpc_equip_unpile':
        unpile(state, *args)
    elif name == 'rpc_equip_swap':
        swap(state, tw, *args)
    elif name == 'equip_engrave':
        return engrave(state, tw, *args)
    elif name in ('rpc_deupstage_equip', 'rpc_clear_equip'):
        return clear(state, tw, args[0], stages_only=name == 'rpc_deupstage_equip')
    elif name == 'rpc_equip_add_refine_fate':
        return add_fate(state, tw, args[0])
    elif name == 'equip_refine_fate_help':
        request_fate(state, tw, now)
    elif name == 'equip_reset_rebuild_tag_by_client':
        state[WORN].pop('equip_other_help_rebuild', None)
    else:
        raise Refused(INVALID, 'unsupported_gear_operation')
    return {}


def public_equips(worn):
    """PeerEuipinfo:738,1023 passes the selected instance to the comparison.

    stuff_equip_info_float._init_panel:826 calls misc.compute_equip_score:2787
    with equips[No] and BASE_ATTR. Send the actual roll, never the generation
    factors, pending rolls, or a synthetic score.
    """
    fields = ('No', 'BASE_ATTR', 'stage', 'enhance_level', 'purify_level', 'refine_enhance_level',
              'refine_info', 'diamond_info', 'kezi', 'passive_skill', 'mingzhui_slot')
    return {key: dict(ID=key, **{name: deepcopy(item[name]) for name in fields if name in item})
            for key, item in iter_items(worn) if 'No' in item}


def rebuild_offer(state, tw, args, now, nonce):
    """equip_studio_service:284–316. All later client echoes are untrusted."""
    raw, protect = args
    key, item = owned(state, raw)
    require(type(protect) in (int, bool) and protect in (0, 1))
    row = tw.get('equips', item['No'])
    require(rebuild._open(state, tw, rebuild.REBUILD_RULE), upgrade.LEVEL)
    require(row.get('can_rebuild') and not item.get(rebuild.PENDING), rebuild.CAN_NOT_REBUILD)
    attrs = item['BASE_ATTR']
    candidates = [k for k in ATTRS if k in attrs and attrs[k] < row.get(k + '_MAX', 0)]
    require(candidates or not protect, rebuild.REBUILD_ATTRS_FULL)
    data = dict(equip_id=key, equip_no=item['No'], use_protector=int(protect),
                base_attr=deepcopy(attrs), attr_not_reach_full=candidates, auth=nonce)
    return now + tw.get('equip_rebuild', 1)['valid_time'], data


def rebuild_other(state, tw, args, now, offer, helper):
    _, _, no, raw, attrs, candidates, protect, token = args
    require(offer and now < offer[0])
    previous = offer[1]
    require(text(token, len(previous['auth'])) == previous['auth'])
    key, item = owned(state, raw)
    require(positive(no) and no == previous['equip_no'] == item['No'])
    require(key == previous['equip_id'] and previous['base_attr'] == item['BASE_ATTR'])
    require(type(protect) in (bool, int) and protect == previous['use_protector'])
    require(type(attrs) is dict and len(attrs) == len(item['BASE_ATTR'])
            and type(candidates) is list and len(candidates) == len(previous['attr_not_reach_full']))
    normalized = {text(k, 64): v for k, v in attrs.items()}
    require(all(type(v) in (int, float) for v in normalized.values()))
    require(normalized == previous['base_attr'] and
            [text(k, 64) for k in candidates] == previous['attr_not_reach_full'])
    require(not item.get(rebuild.PENDING))
    # SERVER_DRAFT_POLICY: only the owner who requested help pays for the
    # preview. Use the standard TW price, server roll and confirm route.
    code = rebuild.preview(state, tw, raw, protect)
    require(not code, code)
    state[WORN]['equip_other_help_rebuild'] = helper


def _set_boss_buff(tw, inst, actor, identifier, enabled, now):
    from . import battle_effects

    body = actor.body
    current = body.effects.get(identifier)
    if enabled and current is None:
        battle_effects.apply(body.effects, tw, identifier, now, inst.spaceno, battle=True,
                             innate=body.point.innate, source_guid=actor.guid)
    elif not enabled and current and current.source_guid == actor.guid:
        del body.effects[identifier]
    if body.effects.get(identifier) != current:
        body.publish(actor)


def _boss_config(tw, table, number, difficulty):
    # SERVER_DRAFT_POLICY: require the template ID and difficulty suffix to
    # agree. A sole shared LQH entry is selected by its explicit boss_no.
    if table == 'wanfa_jqg_lqh':
        return next((r for r in tw.rows[table].values() if r['boss_no'] == number), None)
    return tw.rows[table].get(number * 100 + difficulty)


def tick_bosses(tw, inst, now):
    """Boss effects come from the server's life, distances, fields and clocks.

    2127 serials 2/5/6 are 28060/28071/28073. Other difficulties are not
    implied to be open. boss_stage.stages describes visuals, not HP thresholds.
    A state snapshot for LQH/ZWG must never itself award a kill or drop.
    """
    from math import dist

    records = getattr(inst, 'b1_encounters', None)
    if records is None or inst.destroyed or not tw:
        return
    bosses = inst.boss_actors
    for number, actor in tuple(bosses.items()):
        body = actor.body
        if actor.template != number or body.died is not None or not body.hate or inst.wipe_in_progress:
            if record := records.pop(number, None):
                for buff in record.get('effects', ()):
                    _set_boss_buff(tw, inst, actor, buff, False, now)
            continue
        rage = tw.rows['boss_rage_buff'].get(number)
        stage = tw.rows['boss_stage'].get(number)
        cfg = _boss_config(tw, 'wanfa_jqg_funv', number, inst.hard_level)
        skill = _boss_config(tw, 'wanfa_jqg_lqh', number, inst.hard_level)
        curse = _boss_config(tw, 'wanfa_jqg_zwg', number, inst.hard_level)
        wind = next((r for r in tw.rows['wanfa_bfd_jlz'].values() if r['boss_no'] == number), None)
        if not (rage or stage or cfg or skill or curse or wind):
            continue
        record = records.setdefault(number, dict(start=now, effects=set()))
        record['mid'] = actor.entity.wire_id
        if rage and rage['space_id'] == inst.spaceno and rage['monster_id'] == number:
            if now >= record['start'] + rage['deadline_duration'] and not record.get('rage'):
                _set_boss_buff(tw, inst, actor, rage['buff_id'], True, now)
                record['effects'].add(rage['buff_id'])
                record['rage'] = True
        stage_no = getattr(body.boss_state, 'stage', 1)
        if stage and 1 <= stage_no <= len(stage['stages']):
            record['stage'] = stage['stages'][stage_no - 1]
        if skill:
            record['school_skills'] = {k: tuple(s for s in values if f'{s}_1' in tw.rows['skill'])
                                       for k, values in skill.items() if k.endswith('_skill_list')}
            record['skill_count'] = skill['random_skill']
        if curse:
            zones = getattr(body.boss_state, 'active_fields', ())
            record['fields'] = sum(z.row.get('no', z.row.get('id')) == curse['monitor_mf_id']
                                   for z in zones)
            record['stacks'] = curse['buff_stack']
            record['debuff'] = curse['buff_no']
        if wind:
            record['wind'] = (wind['wind_monster_no'], wind['wind_mf_no'])
        if cfg and cfg['boss1_no'] == number and (other := bosses.get(cfg['boss2_no'])):
            # buffs[30456_1,30457_1].description confirms the HP gap and
            # proximity triggers. jqg_fn._hp_func:219, refresh_red_time:143
            # subtract elapsed seconds from life_warning_time. SERVER_DRAFT_POLICY:
            # apply protection to the lower-HP member after this warning.
            enemy = other.body
            joined = enemy.died is None and bool(enemy.hate)
            near = joined and dist(body.position, enemy.position) <= cfg['min_dis']
            left = body.attrs['HP'] / body.attrs['HP_MAX']
            right = enemy.attrs['HP'] / enemy.attrs['HP_MAX']
            gap = abs(left - right)
            if joined and gap >= cfg['red_area'][0]:
                start = record.setdefault('warn_start', now)
                record['cd'] = min(cfg['life_warning_time'], max(0, int(now - start)))
            else:
                record.pop('warn_start', None)
                record['cd'] = 0
            record['protect'] = record['cd'] >= cfg['life_warning_time']
            for idx, mob, weaker in ((1, actor, left < right), (2, other, right < left)):
                for buff, enabled in ((cfg[f'min_dis_boss{idx}_buff'], near),
                                      (cfg[f'protect_boss{idx}_buff'], record['protect'] and weaker)):
                    _set_boss_buff(tw, inst, mob, buff, enabled, now)
                    if enabled:
                        records.setdefault(mob.template, dict(start=now, effects=set()))['effects'].add(buff)


# common/consts/cue_consts:18,39,43,71–89,161,363. SyncServerSkill
# reports these events at :402,480,594,643,701,779,802,815,828.
CUES = frozenset((5, 104, 105, 112, 1121, 113, 116, 139, 323))


def skill_cue(tw, player, args, now):
    """Acknowledge a current cast once. Never run a second hit or client warp."""
    from math import isfinite, dist
    from . import p12_combat_dungeon_gaps as gaps

    eid, seq, step, raw, kind, payload, xyz, yaw = args
    cast = player.combat.cast
    if (eid != player.actor.entity.wire_id or type(seq) is not int or not positive(step)
            or not gaps._current_cast(player, cast, now) or seq != cast.tid
            or type(kind) is not int or kind not in CUES or not gaps._vec(xyz)
            or type(yaw) not in (float, int) or not isfinite(yaw)
            or type(payload) not in (bytes, str, dict, list)):
        return False
    if raw not in (str(cast.row['id']), str(cast.row['id']).encode('ascii')):
        return False
    reach = cast.row.get('attack_distance', 0)
    if type(reach) not in (float, int):
        reach = 0
    if dist(player.actor.body.position, xyz) > reach:
        return False
    previous = getattr(player.combat, 'b1_cue', None)
    expected = previous[1] + 1 if previous and previous[0] is cast else 1
    if step != expected or (previous and previous[0] is cast and previous[2] == 105):
        return False
    if kind == 5 and not any(zone.cast is cast for zone in player.combat.fields):
        return False
    if kind == 104 and not cast.points:
        return False
    player.combat.b1_cue = cast, step, kind
    return True


def register_callback(player, method, token, source, expires):
    """Record one server-issued AI/navigation request, scoped to this view."""
    from .p12_combat_dungeon_gaps import _location

    if not hasattr(player.combat, 'b1_waiting'):
        player.combat.b1_waiting = {}
    player.combat.b1_waiting[method] = (_location(player), token, source, expires)


def _callback(player, method, token, source, now):
    from .p12_combat_dungeon_gaps import _location

    waiting = getattr(player.combat, 'b1_waiting', {})
    entry = waiting.get(method)
    if not entry or entry[0] != _location(player) or now >= entry[3] or player.combat.dead:
        return False
    if type(token) not in (int, bytes) or type(token) is not type(entry[1]) or entry[1:3] != (token, source):
        return False
    del waiting[method]
    return True


def _buff_ack(tw, player, args, now):
    """anim_cue_handler:221/231 and buff_service:176–182 acknowledge only
    buffs already granted by the engine. Replays do not refresh duration."""
    if len(args) == 1:
        refs = args[0]
        if type(refs) is not list or len(refs) != 1:
            return False
        no, = refs
    else:
        no, level, duration = args
        if not positive(level) or type(duration) not in (int, float):
            return False
    if not positive(no) or not (effect := player.combat.effects.get(no)):
        return False
    if len(args) == 3 and (effect.row.get('level') != level or effect.duration != duration):
        return False
    if effect.duration and now >= effect.start + effect.duration:
        return False
    info = tw.rows['buff_info_by_id'].get(no)
    if info and tw.rows['buff_info'].get(info['id'], {}).get('buff_id') != no:
        return False
    if cost := tw.rows['common_cost_buff'].get(no):
        cast = player.combat.cast
        if not cast or cast.row['id'] not in cost['effect_skill_list']:
            return False
    return effect.scene == player.actor.body.spaceno


async def _expire_buffs(world, player, ids, now):
    from . import battle_effects, combat

    if type(ids) is not list or not ids or len(ids) > len(player.combat.effects) or not all(map(positive, ids)):
        return False
    state = player.combat
    gone = state.effects.keys() - battle_effects.active(state.effects, now, player.actor.body.spaceno,
                                                       battle=state.in_battle).keys()
    # A client cannot cancel control, extend invulnerability or remove a
    # debuff even when it knows the correct template and event names.
    if not set(ids) <= gone:
        return False
    effects = {k: v for k, v in state.effects.items() if k not in gone}
    receipt = await state.commit(world, player, effects=effects, realtime=True)
    await combat.finish(world, player, receipt)
    return True


async def _force_dead(world, player, inst, now):
    """quick_menu_float:897–943, imp_instance:204. Never invoke NPC death settlement."""
    from . import battle_effects, combat
    from .tw_contracts import sync_event

    actor, state, tw = player.actor, player.combat, world.tw
    if (not inst or not world.dungeons.supported(inst.spaceno) or state.dead
            or inst.wipe_in_progress or inst.finish_at is not None):
        return False
    cfg = tw.get('fuben_zhuzhan_config', 1)
    special = tw.get('scene_info', inst.spaceno).get('space_type') in cfg['space_type']
    cd = cfg['sp_cd' if special else 'cd']
    last = actor.properties.snapshot_root('instance_data', View.OWNER).get('kill_self_ts', 0)
    if now < last + cd:
        return False
    effects = battle_effects.active(state.effects, now, inst.spaceno, battle=False, death=True)

    def hurt(data):
        require(data['attr']['HP'] > 0)
        data['instance_data']['kill_self_ts'] = int(now)
        data['attr']['HP'] = 0
        data['base']['dead_client_info'] = dict(
            is_monster=0, killer_id=actor.entity.wire_id, player_name=data['base']['nickname'],
            hostnum=world.app.config.server_id)
        state.resolve_killer(tw, data['base'])

    receipt = await state.commit(world, player, effects=effects, battle=False, target=b'',
                                 manual=False, edit=hurt)
    state.dead = True
    state.fields.clear()
    state.stop(player, now)
    actor.activity.finish(cancelled=True)
    actor.stop_run(time.monotonic(), landing=True)
    actor.sync(sync_event('Die'), combat.avatar_death())
    await combat.finish(world, player, receipt)
    return True


def _verified_hit(tw, player, world, refs, attacker, now):
    """state_behit:366 only reports bounce_hitpoint on the server's attack."""
    from .combat import visible

    if type(refs) is not list or not 0 < len(refs) <= tw.get('hit_params', 1)['pve_hit_num']:
        return False
    if not all(map(positive, refs)) or len(set(refs)) != len(refs):
        return False
    source = visible(world, player, attacker)
    if source is None or source.entity.kind != 'Monster':
        return False
    if source.body.target != player.actor.entity.wire_id:
        return False
    pending = getattr(source.body.boss_state, 'pending_hits', ())
    for hit in pending:
        authored = hit.point.get('bounce_hitpoint', ())
        if type(authored) in (list, tuple) and tuple(refs) == tuple(authored):
            return _callback(player, 'rpc_add_hit_from', hit.skill_id, attacker, now)
    return False


async def _bot(world, player, name, args, now):
    from . import p12_combat_dungeon_gaps as gaps
    from .p11_team import pid_of

    inst = gaps._instance(world, player)
    if not inst or not gaps._alive(player) or inst.wipe_in_progress:
        return False
    pid = pid_of(player)
    group = world.teams.by_member[pid]
    captain = name.startswith('bot_leader')
    if captain != (group.leader == pid):
        return False
    if captain:
        nav = world.dungeons._navigation(inst, pid)
        if not nav or nav['state'] == 'pause':
            return False
    elif world.p11_team.follows.get(pid) != (inst.team_id, group.leader):
        return False
    # state_yesu_kill_monster:87 is a notification only. Neither this nor
    # a cid can mark a monster dead. Recheck the server actor and aggro.
    if name == 'bot_leader_enter_real_kill_monsters':
        return any(m.body.died is None and m.body.target == pid for m in inst.monsters.values())
    cid, = args
    if not _callback(player, name, cid, inst.space_id, now):
        return False
    if captain:
        from hjyy.entities.avatar_members import imp_bot_leader
        await imp_bot_leader.update_locked(world, inst, player, nav, restart=True)
    else:
        await player.session.reply('bot_fellow_enter', 'follow')
    return True


async def combat_locked(world, player, name, args, now):
    from math import isfinite
    from . import combat, p12_combat_dungeon_gaps as gaps, revive

    tw, session = world.tw, player.session
    if name == 'rpc_kill_self':
        done = await _force_dead(world, player, gaps._instance(world, player), now)
        await session.reply('rpc_kill_self_back', OK if done else INVALID)
        return done
    if name == 'revive_inplace_and_leave':
        inst = gaps._instance(world, player)
        if (not inst or not player.combat.dead or inst.boss_in_combat or inst.wipe_in_progress
                or player.session.entity.wire_id not in inst.members_in_space):
            return False
        # Preserve the existing item's price and eligibility, then leave
        # under the same participant lock. Never grant a kill, loot or roll.
        if await revive.revive(world, player, 'revive_inplace', now):
            return False
        await world.dungeons._leave_instance_locked(player, inst)
        world.dungeons._schedule_maintenance(inst)
        return True
    if name == 'rpc_set_fuben_weather':
        # stuff_func.xy_change_weather:2681–2695 requires xy_tour_space and
        # a separate owned consumable. P13 freezes those honeymoon rooms.
        await session.reply('rpc_notice_pop', 116940, [])
        return False
    if name == 'rpc_get_guild_boss_info':
        # guild_boss_main._update_ui:200 explicitly handles an empty schedule.
        # The independent guild trial, field boss and team raid are not this event.
        await session.reply('rpc_get_guild_boss_info_back', {})
        return True
    if name.startswith('bot_'):
        return await _bot(world, player, name, args, now)
    if player.combat.dead:
        return False
    if name == 'combat_report_skill_cue':
        return skill_cue(tw, player, args, now)
    if name == 'buff_rpc_add':
        return _buff_ack(tw, player, args, now)
    if name == 'buff_rpc_add_boss_buff':
        # magic_field.add_collide_buff:937 sends buffs, owner, field, tid.
        ids, owner, field, tid = args
        if (type(field) is not bytes or type(ids) is not list or not ids
                or type(tid) is not int or not all(map(positive, ids))):
            return False
        link = world.p11_team.fields.active(player, now).get(field)
        return bool(link and owner == player.actor.entity.wire_id and tid == link.zone.cast.tid
                    and all(_buff_ack(tw, player, ([no],), now) for no in ids))
    if name == 'buff_rpc_remove':
        return type(args[1]) in (bytes, str) and await _expire_buffs(world, player, args[0], now)
    if name in ('remove_buff_immediate', 'remove_other_buff_immediate'):
        if len(args) == 2 and args[0] != player.actor.entity.wire_id:
            return False
        return await _expire_buffs(world, player, [args[-1]], now)
    if name == 'rpc_sync_pos_by_buff':
        # imp_jump:40. Validate the landing; never overwrite the server position.
        return bool(player.combat.effects and args[0] == player.actor.entity.wire_id
                    and gaps._vec(args[1]) and tuple(args[1]) == tuple(player.actor.body.position))
    if name == 'rpc_add_hit_from':
        return _verified_hit(tw, player, world, *args, now)
    if name == 'ai_report_is_qian_xing':
        # imp_sneak:10 consumes the server's task-derived value.
        from .b3_jianghu_story import sneak_status
        status = sneak_status(tw, player)
        await session.reply('ai_report_is_qian_xing_back', status)
        return gaps._flag(args[0]) and args[0] == status
    if name == 'ai_report_move':
        return (type(args[0]) is bool and args[0] == bool(player.actor.speed))
    if name == 'ai_callback':
        return _callback(player, name, args[0], player.actor.entity.wire_id, now)
    if name == 'ai_report_collision_change':
        # ai_consts.ENTER_STATE/LEAVE_STATE. Do not let this arm a callback.
        return (type(args[1]) is int and args[1] in (1, 2) and type(args[0]) is bytes
                and _callback(player, name, args[0], args[1], now))
    source = combat.visible(world, player, args[0])
    if not source or source.entity.kind != 'Monster':
        return False
    if name == 'rpc_client_ai_callback':
        data = args[2]
        return (type(data) is list and len(data) == 2 and gaps._vec(data[0])
                and type(data[1]) in (float, int) and isfinite(data[1])
                and _callback(player, name, args[1], args[0], now))
    if name in ('rpc_get_nearest_navi_point_back', 'rpc_get_next_navi_point_back'):
        return gaps._vec(args[1]) and _callback(player, name, args[0], source.guid, now)
    return False


# TW 63.1.1.79. These adapters are used by the existing P10/P12 wire owners.
# LongshouyuService:422–444 maps a grade to the first item in chaijie.item.
def orb_number(tw, level):
    from . import p10_shenbing as artifact
    numbers = tw.get('longshouyu_newsys_chaijie', level)['item']
    artifact.require(len(numbers) == 1 and tw.get('stuff_items', numbers[0]).get('zlz_level') == level,
                     artifact.SYS_D)
    return numbers[0]


def _orb_event(tw, now):
    # ArtifactForgeService.check_in_activity:581. The 2022 cuiling window
    # only displays a red dot (LongshouyuService:481), not this promotion.
    from . import p10_shenbing as artifact
    event = tw.get('shenbing_prob_up', 1)
    return artifact._timestamp(event['up_start_time']) <= now <= artifact._timestamp(event['up_end_time'])


def orb_compose_bonus(tw, bag, now, grade, count):
    """lsy_zlz_chongzhu:126–174 and text_msg[304080]. Count outputs, never bonus copies."""
    if _orb_event(tw, now):
        for level, interval, limit in tw.get('zlz_prob_up', 1)['give_mode']:
            if grade == level:
                progress = bag['forge_send_extra_zlz']
                before = progress.get(level, 0)
                after = min(interval * limit, before + count)
                if after > before:
                    progress[level] = after
                    return after // interval - before // interval
    return 0


def dismantle_haopo(workshop, key, count):
    """lsy_zlz_huoqu:238–265,358–364,438. The caller owns the transaction."""
    from collections import Counter
    from . import p10_shenbing as artifact
    from .tables import positive
    state, bag, tw, rng = workshop.state, workshop.gems, workshop.tw, workshop.rng
    item = bag[key]
    artifact.require(positive(count) and count <= item['wrap_count'], 304071)
    artifact.require(len(tuple(artifact._owners(state, key))) == 1
                     and item.get('ts_sale_lock', 0) <= workshop.now, artifact.BAD_ID)
    # Never spend an earlier stack, or lose the bound status of the selected stack.
    no, bind = item['No'], item.get('bind', 0)
    item['wrap_count'] -= count
    if not item['wrap_count']:
        del bag[key]
    amount = count * tw.get('longshouyu_newsys_cuiling', 1)['get_baozhu_num']
    if _orb_event(tw, workshop.now):
        # text_msg[304081] says the NEXT stone after N misses gives a bonus.
        rule = tw.get('zlz_prob_up', 1)
        missed = bag['decompose_baodi_times']
        for _ in range(count):
            if missed >= rule['baodi_times'] or rng.random() < rule['more_probability']:
                amount += 1
                missed = 0
            else:
                missed += 1
        bag['decompose_baodi_times'] = missed
    pool = tw.rows['longshouyu_newsys_chaijie']
    # SERVER_DRAFT_POLICY: each eligible bonus uses the same documented
    # grade weights as a normal draw. No other drop pool is declared.
    drawn = Counter(rng.choices(list(pool), weights=[r['weight'] for r in pool.values()], k=amount))
    prev = {iid: row['wrap_count'] for iid, row in artifact.entries(bag)}
    for level, qty in drawn.items():
        artifact.grant(state, tw, orb_number(tw, level), qty, bind=bind)
    added = [[iid, dict(No=row['No'], wc=delta, bind=bind)]
             for iid, row in artifact.entries(bag) if (delta := row['wrap_count'] - prev.get(iid, 0)) > 0]
    return {'No': no, 'special_stuffs': added}


def orb_scores(tw, weapon, hole, grade, rng):
    """ShenbingStuff.set_prob_list_new:2013–2052. A roll affects only the preview."""
    from . import p10_shenbing as artifact
    cfg = tw.get('longshouyu_newsys_baozhuxilian', grade)
    misc = tw.get('longshouyu_newsys_cuiling', 1)
    indices = rng.sample(range(misc['zhuoling_num']), cfg['num'])
    threshold = dict(misc['baodi']).get(grade)
    misses = weapon.setdefault('baodi_times', {})
    if threshold and misses.get(hole, 0) >= threshold - 1:
        # cuiling.baodi only lists grade 4. Its count is persisted per hole.
        low, high = cfg['min_percent'], cfg['max_percent']
        remain = misc['light_point']
        scores = {}
        for i, key in enumerate(indices):
            minimum = max(low, remain - high * (len(indices) - i - 1))
            scores[key] = rng.randint(minimum, high)
            remain -= scores[key]
    else:
        scores = {i: rng.randint(*artifact._choice(rng, cfg['zl_interval'], cfg['zl_weight']))
                  for i in indices}
    if threshold:
        misses[hole] = 0 if sum(scores.values()) >= misc['light_point'] else misses.get(hole, 0) + 1
    return scores


def orb_passive(tw, weapon):
    """avatar/stuffs:2114–2126. Never count pending or removed holes."""
    score = sum(sum(points.values()) for hole, points in weapon.get('prob_list', {}).items()
                if hole in weapon.get('dragon_diamonds_info', {}))
    return max((row for row in tw.rows['zlz_passive_skill'].values() if row['zhuoling_point'] <= score),
               key=lambda row: row['zhuoling_point'], default=None)


def artifact_details(state, tw):
    """Read-only source breakdown for the local operator, never a sell order.

    sale_consts:234–244 tests exactly one allowed affix. This does not waive
    the check for a tradable treasure. LongshouyuService:253–293 excludes
    enhancement from the display score. The verified hole table ends at 8.
    """
    from . import p10_shenbing as artifact
    if not artifact._eligible(state, tw):
        return {}
    current = state.get(artifact.WORN, {})
    result = {}
    if tier := orb_passive(tw, current):
        skill = tw.get('passive_skills', f"{tier['skill_no']}_1")
        result['zhuoling'] = dict(skill=tier['skill_no'], threshold=tier['zhuoling_point'],
                                   buffs=list(skill.get('buff_id', ())), no9_open=bool(tier['no9_open']),
                                   no9_attri=tier['no9_attri'], no9_skill=bool(tier['no9_skill']))
    stars = sorted(tw.rows['dragon_diamond_icon_star'].values(),
                   key=lambda row: row['level_color_score'], reverse=True)
    details = {}
    for key, gem in artifact.entries(state.get(artifact.DIAMONDS, {})):
        affixes = gem.get('refine_info')
        if not affixes:
            continue
        number = gem['No']
        sale = tw.rows['shenbing_auto_sell_stuff_nos'].get(number, {})
        score = artifact.diamond_score(tw, gem, enhanced=False)
        star = next((s['level_color_star'] for s in stars if score >= s['level_color_score']),
                    tw.get('stuff_items', number).get('star', 1))
        details[key] = dict(star=star, auto_sell=len(affixes) == 1 and affixes[0] in sale.get('xilian', ()))
    if details:
        result['jade'] = details
    return result
