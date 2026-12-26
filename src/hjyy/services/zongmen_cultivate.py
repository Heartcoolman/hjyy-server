"""Card, sect skill, box and disciple cultivation. server-only draft.

Tables: zongmen_card (dismantle_reward, number, forbid_fenjie, forbid_jinjie, card_level),
zongmen_card_level['<card>_<level>'].cost (namesakes), zongmen_skill (is_lock, need_item,
need_number, select_item, study_people), zongmen_skill_level['<skill>_<level>'] (cost_item, cost,
select_item), zongmen_card_misc[1] (revert_state_num, revert_item_num), disciple_upgrade_exp
(skill_hole), disciple_xingji_attrs['<card>_<node>_0'] (new_trough, passive_skill),
zongmen_draw_card_shengxing_stuff['<card_level>_<node>_0'].need_item, disciple_skill_upgrade,
zongmen_building_main['3_<level>'].skill_level, stuff_items box columns. disciple_prop_misc and
disciple_transfer_rule provide the potential budget and allowed attributes.

Client evidence:
- zongmen_card.py / zongmen_skill.py give the card, star_info and sect skill mutations.
- The learning float sends skill_unlock / upgrade(skill, card) where the card is the namesake cost.
- shangzong box callbacks read {'card_list' | 'card_no', 'dizilevel', 'card_zhuan_hua'}.
- ZongMenPeiYangBase._update_skill: slot i >= 2 is open when i < 2 + skill_hole, plus one from
  level skill_level[2] with more than 5 stars. _upgrade_skill needs the training hall (building 3)
  and current + 1 <= its skill_level; _update_cost reads disciple_skill_upgrade[current level].
- The equip popup offers owned sect skills and limits learners by study_people.
- check_zongmen_jingmai_can_add keys the star cost by card_level and next star; a node whose
  entries are all -1 is sent without any cost.
- level_up_star(card, target, is_high); revert_star cost is the revert_item_num entry of the rarity.

Inferences, not verified: no material is returned by skill reset, degrade, decompose or star revert;
a node with passive_skill records it on the card at once.
"""
from datetime import datetime

from hjyy.sync.live import FieldError
from hjyy.sync.zongmen import OBJ
from hjyy.sync.zongmen_draw import CARDS, SKILLS
from . import zongmen_draw as draw, zongmen_tasks as tasks
from .zongmen import TW_ZONE, attr_point
from .zongmen_buildings import Refused

# zongmen_outside_consts.ZongMenOutsideErrCode
ERR_OK = 0
ERR_CARD_NOT_EXIST = 260272
ERR_CARD_CAN_NOT_UPGRADE = 260273
ERR_CARD_UPDATE_INSUFFICIENT_STUFF = 260274
ERR_SKILL_ALREADY_UNLOCKED = 260275
ERR_SKILL_NOT_EXIST = 260276
ERR_SKILL_UNLOCK_INSUFFICIENT_STUFF = 260277
ERR_SKILL_NOT_OBTAIN = 260278
ERR_SKILL_CAN_NOT_UPGRADE = 260279
ERR_SKILL_UPGRADE_INSUFFICIENT_STUFF = 260280
ERR_SKILL_OPTIONAL_STUFF_INVALID = 260289
ERR_CARD_CAN_NOT_RESOLVE = 260290
ERR_INSUFFICIENT_NAMESAKE = 260291
ERR_BOX_STUFF_INVALID = 150382
ERR_SYS_NOT_OPEN = 150383
ERR_BOX_CHOOSE_INVALID = 150384
ERR_NOT_IN_TIME = 150394
ERR_SKILL_NOT_RESET = 150671
# zongmen disciple errors
ERR_HAS_NO_CARD = 150322
ERR_POTENTIAL_POINT_EXCEED = 150323
ERR_HAS_NO_SLOT = 150324
ERR_SKILL_MAX_LEVEL = 150325
ERR_TRAIN_NOT_OPEN = 150326
ERR_LACK_TRAIN_STUFF = 150327
ERR_LIANGONG_LEVEL_NOT_MATCH = 150328
ERR_HAS_SLOT_CANNOT_EQUIP = 150329
ERR_SLOT_HAS_NOT_UNLOCK = 150331
ERR_LACK_SHENGXING_STUFF = 150651
ERR_BAD_SHENGXING_NODE = 150652
ERR_STAR_NOT_OPEN = 150658
ERR_R_STAR_NO_DISCIPLE = 150665
ERR_R_STAR_LACK_STUFF = 150666
ERR_R_STAR_NO_STAR = 150667
ERR_R_STAR_HAS_SKILL = 150668
ERR_DISCIPLE_STATE = 150679
ERR_R_STAR_LEADER = 150685

LEADER = 99999
TRAIN_HALL = 3
SERVER_DRAFT_POLICY = {'reset_refund': False, 'passive_on_star_up': True}
INNATE_SLOTS = 2


def _open(state):
    if not state.get(OBJ):
        raise Refused(ERR_SYS_NOT_OPEN, 'no_zongmen')
    return state[OBJ]


def _card(state, card_no):
    card = state.get(CARDS, {}).get(card_no) if type(card_no) is int else None
    if card is None:
        raise Refused(ERR_CARD_NOT_EXIST, 'no_card')
    return card


def _pay(state, costs, code):
    """Consume [(stuff, count)] as one unit. Non-positive entries are table placeholders."""
    total = {}
    for number, count in costs:
        if number > 0 and count > 0:
            total[number] = total.get(number, 0) + count
    if any(draw.held(state, number) < count for number, count in total.items()):
        raise Refused(code, 'not_enough_stuff')
    for number, count in total.items():
        draw.consume(state, number, count, code)


def _grant_items(state, items, normal_items):
    if normal_items is None:
        raise Refused(None, 'item_catalog_required')
    try:
        for number, count in items:
            normal_items.grant(state, number, count)
    except FieldError as exc:
        raise Refused(None, exc.reason) from None


# Cards ---------------------------------------------------------------------------------------

def card_upgrade(state, tw, card_no):
    _open(state)
    card = _card(state, card_no)
    levels = tw.rows['zongmen_card_level']
    level = card.get('level', 0)
    cost = levels.get(f'{card_no}_{level}', {}).get('cost', 0)
    if (tw.rows['zongmen_card'][card_no].get('forbid_jinjie') or cost <= 0
            or f'{card_no}_{level + 1}' not in levels):
        raise Refused(ERR_CARD_CAN_NOT_UPGRADE, 'max_level')
    if card.get('namesake', 0) < cost:
        raise Refused(ERR_CARD_UPDATE_INSUFFICIENT_STUFF, 'namesake')
    card['namesake'] -= cost
    card['level'] = level + 1
    return {}


def card_resolve(state, tw, request, normal_items):
    _open(state)
    if type(request) is not dict or not request:
        raise Refused(ERR_CARD_CAN_NOT_RESOLVE, 'invalid_request')
    items = []
    for card_no, amount in request.items():
        card = _card(state, card_no)
        row = tw.rows['zongmen_card'][card_no]
        if row.get('forbid_fenjie') or not row.get('dismantle_reward'):
            raise Refused(ERR_CARD_CAN_NOT_RESOLVE, 'forbidden')
        if type(amount) is not int or not 0 < amount <= card.get('namesake', 0):
            raise Refused(ERR_INSUFFICIENT_NAMESAKE, 'namesake')
        items += [(stuff, count * amount)
                  for stuff, count in zip(row['dismantle_reward'], row['number'])]
    _grant_items(state, items, normal_items)
    for card_no, amount in request.items():
        state[CARDS][card_no]['namesake'] -= amount
    return {}


# Sect skills ---------------------------------------------------------------------------------

def _namesake_cost(state, allowed, card_no):
    if type(card_no) is not int or card_no not in allowed:
        raise Refused(ERR_SKILL_OPTIONAL_STUFF_INVALID, 'card_not_selectable')
    card = state.get(CARDS, {}).get(card_no)
    if not card or card.get('namesake', 0) < 1:
        raise Refused(ERR_INSUFFICIENT_NAMESAKE, 'namesake')
    return card


def _owned_skill(state, skill_no):
    skill = state.get(SKILLS, {}).get(skill_no) if type(skill_no) is int else None
    if skill is None:
        raise Refused(ERR_SKILL_NOT_OBTAIN, 'no_skill')
    return skill


def skill_unlock(state, tw, skill_no, card_no):
    _open(state)
    row = tw.rows['zongmen_skill'].get(skill_no) if type(skill_no) is int else None
    if row is None or not row.get('is_lock'):
        raise Refused(ERR_SKILL_NOT_EXIST, 'skill')
    if skill_no in state.get(SKILLS, {}):
        raise Refused(ERR_SKILL_ALREADY_UNLOCKED, 'unlocked')
    card = _namesake_cost(state, row['select_item'], card_no)
    _pay(state, zip(row['need_item'], row['need_number']), ERR_SKILL_UNLOCK_INSUFFICIENT_STUFF)
    card['namesake'] -= 1
    state.setdefault(SKILLS, {})[skill_no] = {'No': skill_no, 'level': 0}
    return {}


def skill_upgrade(state, tw, skill_no, card_no):
    _open(state)
    skill = _owned_skill(state, skill_no)
    levels = tw.rows['zongmen_skill_level']
    level = skill.get('level', 0)
    row = levels.get(f'{skill_no}_{level}')
    if row is None or not row.get('cost') or f'{skill_no}_{level + 1}' not in levels:
        raise Refused(ERR_SKILL_CAN_NOT_UPGRADE, 'max_level')
    allowed = row.get('select_item') or tw.rows['zongmen_skill'][skill_no]['select_item']
    card = _namesake_cost(state, allowed, card_no)
    _pay(state, zip(row['cost_item'], row['cost']), ERR_SKILL_UPGRADE_INSUFFICIENT_STUFF)
    card['namesake'] -= 1
    skill['level'] = level + 1
    return {}


def skill_reset(state, tw, skill_no):
    _open(state)
    skill = _owned_skill(state, skill_no)
    if skill.get('level', 0) <= 0:
        raise Refused(ERR_SKILL_NOT_RESET, 'not_upgraded')
    _pay(state, [tw.rows['zongmen_card_misc'][1]['revert_state_num']],
         ERR_SKILL_UPGRADE_INSUFFICIENT_STUFF)
    skill['level'] = 0
    return {}


# Boxes ---------------------------------------------------------------------------------------

def _box(tw, stuff_no, now):
    row = tw.rows['stuff_items'].get(stuff_no) if type(stuff_no) is int else None
    if row is None or row.get('type') != 5:
        raise Refused(ERR_BOX_STUFF_INVALID, 'box')
    opening = row.get('kzlp_select_open_time')
    if opening and now < datetime(*opening, tzinfo=TW_ZONE).timestamp():
        raise Refused(ERR_NOT_IN_TIME, 'box_time')
    return row


def _box_choices(tw, row):
    """[([card, ...], weight)] for a random box."""
    if row.get('kzlp_random_list'):
        return [([card], weight) for card, weight in row['kzlp_random_list']]
    rewards = row.get('related_box_num', ())
    out = []
    for number, weight in zip(rewards, row.get('related_box_weight') or (1,) * len(rewards)):
        cards = [card for card, count in tw.rows['rewards'].get(number, {}).get('zongmen_card', ())
                 for _ in range(count)]
        if cards:
            out.append((cards, weight))
    return out


def _receive(state, tw, cards, season):
    level = draw.base_level(tw, season)
    converted = [not draw.obtain(state, tw, card, level) for card in cards]
    return {'dizilevel': level, 'card_zhuan_hua': converted,
            'informs': [[card, level, 1, int(not old)] for card, old in zip(cards, converted)],
            'modified': tasks.mark(state, tw)}


def open_random_box(state, tw, stuff_no, use_num, *, season, now, rng=None):
    _open(state)
    rng = rng or draw._RNG
    choices = _box_choices(tw, _box(tw, stuff_no, now))
    if not choices:
        raise Refused(ERR_BOX_STUFF_INVALID, 'not_a_card_box')
    if type(use_num) is not int or use_num < 1:
        raise Refused(ERR_BOX_STUFF_INVALID, 'use_num')
    draw.consume(state, stuff_no, use_num, ERR_BOX_STUFF_INVALID)
    cards = []
    for _ in range(use_num):
        cards += draw._weighted(rng, choices)
    return {'card_list': cards, **_receive(state, tw, cards, season)}


def open_optional_box(state, tw, stuff_no, card_no, *, season, now):
    _open(state)
    view = _box(tw, stuff_no, now).get('kzlp_select_view')
    if not view:
        raise Refused(ERR_BOX_STUFF_INVALID, 'not_a_choice_box')
    if type(card_no) is not int or card_no not in view:
        raise Refused(ERR_BOX_CHOOSE_INVALID, 'choice')
    draw.consume(state, stuff_no, 1, ERR_BOX_STUFF_INVALID)
    return {'card_no': card_no, **_receive(state, tw, [card_no], season)}


# Disciples -----------------------------------------------------------------------------------

def _disciple(state, card_no, code=ERR_HAS_NO_CARD):
    obj = state.get(OBJ) or {}
    record = obj.get('disciples', {}).get(card_no) if type(card_no) is int else None
    if record is None:
        raise Refused(code, 'no_disciple')
    return record


def _prop_misc(tw):
    return tw.rows.get('disciple_prop_misc', {}).get(1)


def allocate_potential(state, tw, card_no, attrs):
    """`attrs` are increments {attr: points} from the panel."""
    record = _disciple(state, card_no)
    misc = _prop_misc(tw)
    allowed = tw.rows.get('disciple_transfer_rule')
    if misc is None or not allowed:
        raise Refused(None, 'table_not_locked')
    if type(attrs) is not dict:
        raise Refused(None, 'invalid_potential')
    added = {}
    for key, value in attrs.items():
        try:
            name = key.decode('utf-8') if type(key) is bytes else key
        except UnicodeDecodeError:
            raise Refused(draw.ERR_PARAMS, 'invalid_potential') from None
        if (type(name) is not str or name not in allowed or name in added
                or type(value) is not int or value < 0):
            raise Refused(None, 'invalid_potential')
        added[name] = value
    plan = dict(record.get('potential', {}))
    for name, value in added.items():
        plan[name] = plan.get(name, 0) + value
    if (not sum(added.values()) or sum(plan.values()) > attr_point(misc, record['level'])
            or any(value > misc['point_max'] for value in plan.values())):
        raise Refused(ERR_POTENTIAL_POINT_EXCEED, 'points')
    record['potential'] = plan
    return {}


def reset_potential(state, tw, card_no):
    _disciple(state, card_no)['potential'] = {}
    return {}


def _xingji(tw, card_no, node):
    return tw.rows['disciple_xingji_attrs'].get(f'{card_no}_{node}_0')


def level_up_star(state, tw, card_no, target, is_high):
    record = _disciple(state, card_no)
    if type(is_high) not in (int, bool) or is_high != 0:
        raise Refused(ERR_STAR_NOT_OPEN, 'high_star')
    star = record.get('star', 0)
    node = _xingji(tw, card_no, star + 1)
    if type(target) is not int or target != star + 1 or node is None:
        raise Refused(ERR_BAD_SHENGXING_NODE, 'node')
    rarity = tw.rows['zongmen_card'][card_no]['card_level']
    cost = tw.rows['zongmen_draw_card_shengxing_stuff'].get(f'{rarity}_{target}_0')
    if cost is None:
        raise Refused(ERR_STAR_NOT_OPEN, 'no_cost_row')
    _pay(state, cost['need_item'], ERR_LACK_SHENGXING_STUFF)
    record['star'] = target
    card = state.get(CARDS, {}).get(card_no)
    if card is not None:
        info = card.setdefault('star_info', {})
        info['star'] = target
        passive = node.get('passive_skill')
        if passive and passive not in info:
            equipped = not any(type(key) is int and value for key, value in info.items())
            info[passive] = int(equipped)
            if equipped:
                record['passive_id'] = passive
    return {'modified': tasks.mark(state, tw)}


def _star_slots(tw, card_no, star):
    return sum((_xingji(tw, card_no, node) or {}).get('new_trough', 0)
               for node in range(1, star + 1))


def revert_star(state, tw, card_no):
    if card_no == LEADER:
        raise Refused(ERR_R_STAR_LEADER, 'leader')
    record = _disciple(state, card_no, ERR_R_STAR_NO_DISCIPLE)
    if any(card_no in building.get('worker', {})
           for building in state[OBJ].get('buildings', {}).values()):
        raise Refused(ERR_DISCIPLE_STATE, 'working')
    star = record.get('star', 0)
    if star < 1:
        raise Refused(ERR_R_STAR_NO_STAR, 'no_star')
    skills = record.get('skills', {})
    # Slots 0..3 are innate or level slots; the revert dialog checks the star slots above them.
    star_slots = range(4, 4 + _star_slots(tw, card_no, star))
    if any(skills.get(slot, {}).get('level', 0) > 1 for slot in star_slots):
        raise Refused(ERR_R_STAR_HAS_SKILL, 'star_slot_upgraded')
    rarity = tw.rows['zongmen_card'][card_no]['card_level']
    cost = [(number, count) for kind, number, count
            in tw.rows['zongmen_card_misc'][1]['revert_item_num'] if kind == rarity]
    if not cost:
        raise Refused(ERR_STAR_NOT_OPEN, 'no_cost_row')
    _pay(state, cost, ERR_R_STAR_LACK_STUFF)
    for slot in star_slots:
        skills.pop(slot, None)
    record['star'] = 0
    record.pop('passive_id', None)
    card = state.get(CARDS, {}).get(card_no)
    if card is not None:
        card['star_info'] = {}
    return {'modified': tasks.mark(state, tw)}


def skill_slots(tw, record):
    """Number of usable skill slots, the two innate ones included."""
    level = record['level']
    holes = tw.rows['disciple_upgrade_exp'].get(level, {}).get('skill_hole', 0)
    misc = _prop_misc(tw)
    if misc and level >= misc['skill_level'][2] and record.get('star', 0) > 5:
        holes += 1
    return INNATE_SLOTS + holes


def _slot_skill(tw, card_no, record, slot):
    """The stored entry, or the innate skill of disciple_attrs for slots 0 and 1."""
    entry = record.get('skills', {}).get(slot)
    if entry is not None:
        return entry
    row = tw.rows.get('disciple_attrs', {}).get(card_no)
    if row is None or slot not in range(INNATE_SLOTS):
        return None
    number = row.get(('skill', 'skill_1')[slot], 0)
    return {'skill_id': number, 'level': 1} if number else None


def equip_skill(state, tw, card_no, skill_no, slot):
    record = _disciple(state, card_no)
    if type(slot) is not int or slot < INNATE_SLOTS:
        raise Refused(ERR_HAS_NO_SLOT, 'slot')
    if slot >= skill_slots(tw, record):
        raise Refused(ERR_SLOT_HAS_NOT_UNLOCK, 'locked_slot')
    _owned_skill(state, skill_no)
    learned = [entry['skill_id'] for entry in record.get('skills', {}).values()]
    learners = sum(any(entry['skill_id'] == skill_no for entry in other.get('skills', {}).values())
                   for other in state[OBJ]['disciples'].values())
    if (slot in record.get('skills', {}) or skill_no in learned
            or learners >= tw.rows['zongmen_skill'][skill_no]['study_people']):
        raise Refused(ERR_HAS_SLOT_CANNOT_EQUIP, 'occupied_or_full')
    record.setdefault('skills', {})[slot] = {'skill_id': skill_no, 'level': 1}
    return {}


def disciple_skill_upgrade(state, tw, card_no, slot, current):
    record = _disciple(state, card_no)
    hall = state[OBJ].get('buildings', {}).get(TRAIN_HALL, {}).get('level', 0)
    if hall <= 0:
        raise Refused(ERR_TRAIN_NOT_OPEN, 'no_training_hall')
    entry = _slot_skill(tw, card_no, record, slot) if type(slot) is int else None
    if entry is None:
        raise Refused(ERR_HAS_NO_SLOT, 'empty_slot')
    level = entry['level']
    if type(current) is not int or current != level:
        raise Refused(None, 'stale_level')
    rows = tw.rows['disciple_skill_upgrade']
    maximum = (_prop_misc(tw) or {}).get('skill_max', max(rows))
    if level >= maximum or level not in rows:
        raise Refused(ERR_SKILL_MAX_LEVEL, 'max_level')
    if level + 1 > tw.rows['zongmen_building_main'][f'{TRAIN_HALL}_{hall}']['skill_level']:
        raise Refused(ERR_LIANGONG_LEVEL_NOT_MATCH, 'hall_level')
    row = rows[level]
    costs = [(row[f'upgrade_item_{i}'], row[f'upgrade_num_{i}'])
             for i in range(1, 10) if f'upgrade_item_{i}' in row]
    _pay(state, costs, ERR_LACK_TRAIN_STUFF)
    record.setdefault('skills', {})[slot] = {'skill_id': entry['skill_id'], 'level': level + 1}
    return {}


def skill_degrade(state, tw, card_no, slot):
    record = _disciple(state, card_no)
    entry = record.get('skills', {}).get(slot) if type(slot) is int else None
    if entry is None or entry['level'] <= 1:
        raise Refused(None, 'not_upgraded')
    entry['level'] = 1
    return {}


def skill_decompose(state, tw, card_no, slot):
    record = _disciple(state, card_no)
    if type(slot) is not int or slot < INNATE_SLOTS or slot not in record.get('skills', {}):
        raise Refused(ERR_HAS_NO_SLOT, 'slot')
    del record['skills'][slot]
    return {}
