"""TW 63.1.1.79 equip forging (作坊打造). server-only draft.

Client contract (TW 63.1.1.79 archive):
- equip_attr_service.forge_equip(e_No, forge_table, book_no) sends
  rpc_forge_equip(e_No, forge_table, region_id_or_-1, book_no):
  competition servers pass -1 for the region, otherwise cur_region_id.
  The GUI passes forge_table_no when a table is selected (else -1) and book_no
  when a special book is selected (else -1).
- S2C rpc_forge_equip_back(action, errcode, e_No, e_ID) is passed to the GUI as
  {'err': errcode, 'action': action, 'e_No': e_No, 'e_ID': e_ID}. rpc_forge_back
  compares data['err'] with SUCCEED (112026): on success it shows the gain tip
  for e_ID; otherwise it shows text_msg[err] and refreshes the cost panel.
  So success answers (112026, 112026, e_No, new INSTANCE_ID) and failure answers
  (112027, errcode, e_No_or_0, '').
- equips row fields used: forge_cost (gold, base.gold), forge_atlas_no/amount,
  forge_metal_no/amount, forge_table_no/amount, forge_special_no (tuple) and
  forge_special_amount (tuple) for an optional special book, forge_table_no must
  equal equip_forge[1].equip_list membership and level/school requirements.
- Error codes (equip_attr_consts / errcode): SUCCEED 112026, FAILD 112027,
  NO_EQUIP 112011, NO_MATERIAL 112012, NOT_ENOUGH_GOLD 112016, BAG_TOO_FULL 112019,
  NOT_FORGE_TABLE 112023, EQUIP_DAZAO_NO_REGION 112324, FORGE_SPECIAL_STUFF_ERROR
  113364, ERR_LACK_LEVEL 112006.

SERVER_DRAFT_POLICY (draft choices without client/server evidence):
- The request argument order is accepted in the client order
  (e_No, table, region, book) and, when region looks like a special book, in
  (e_No, table, book, region) order too.
- Region membership is checked against equip_dazao_region; the player's own
  position is not checked (EQUIP_DAZAO_NOT_IN_REGION 113325 is not raised).
- school_require mismatch answers ERR_LACK_LEVEL 112006.
- The new equipment comes from services.equipment.grant (same as dev grants):
  new 24-hex INSTANCE_ID in equip_stuffs_data with rolled BASE_ATTR.
- Materials are consumed from normal_stuffs_data stacks, bound stacks last.
- Any failure leaves state untouched.
"""
from copy import deepcopy
from collections.abc import Mapping

from hjyy.services import equipment, p9_equip_deep
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.equipment import BAG as EQUIP_BAG
from hjyy.sync.live import FieldError

SUCCEED = 112026
FAILD = 112027
BAG_NOT_ENOUGH = 112010
NO_EQUIP = 112011
NO_MATERIAL = 112012
NO_MATERIAL_INFO = 112013
NOT_ENOUGH_GOLD = 112016
BAG_TOO_FULL = 112019
NOT_FORGE_TABLE = 112023
LACK_LEVEL = 112006
EQUIP_DAZAO_NO_REGION = 112324
EQUIP_DAZAO_NOT_IN_REGION = 113325
FORGE_NEED_TABLE = 113363
FORGE_SPECIAL_STUFF_ERROR = 113364
FORGE_TABLE = 311001

FORGE_LIST = 1  # equip_forge[1].equip_list
ATLAS_BAG = 1  # stuff_config[1] = equip bag initial_num


def _int_or(value, default=0):
    return value if type(value) is int else default


def _dict(value):
    return value if type(value) is dict else {}


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _table(tw, name):
    value = tw.rows.get(name)
    return value if hasattr(value, 'get') else {}


def _stuff_initial(tw, number, fallback):
    row = _table(tw, 'stuff_config').get(number)
    if hasattr(row, 'get') and type(row.get('initial_num')) is int and row['initial_num'] > 0:
        return row['initial_num']
    return fallback


def _held(bag, number):
    total = 0
    for key, item in item_entries(bag):
        if type(item) is dict and item.get('No') == number:
            total += _int_or(item.get('wrap_count'))
    return total


def _consume_materials(bag, wanted):
    for number in sorted(wanted):
        amount = wanted[number]
        stacks = [(key, item) for key, item in item_entries(bag)
                  if type(item) is dict and item.get('No') == number]
        stacks.sort(key=lambda pair: (-_int_or(pair[1].get('bind')), _int_or(pair[1].get('index'))))
        for key, item in stacks:
            if amount <= 0:
                break
            take = min(amount, _int_or(item.get('wrap_count')))
            item['wrap_count'] -= take
            amount -= take
            if item['wrap_count'] <= 0:
                del bag[key]
        if amount > 0:
            return False
    return True


def _fail(err, e_no):
    return FAILD, err, e_no if type(e_no) is int else 0, ''


def _region_book(row, a3, a4, regions):
    """Return (region, book, specials) accepting client and spec argument order."""
    specials = tuple(row.get('forge_special_no') or ())
    if (type(a3) is int and a3 in regions) or a3 == -1:
        return a3, a4, specials
    if (type(a4) is int and a4 in regions) or a4 == -1:
        return a4, a3, specials
    return a3, a4, specials


def forge(state, tw, e_no, table, a3, a4, *, rng=None):
    """rpc_forge_equip -> (action, errcode, e_No, e_ID)."""
    listed = _mapping(_table(tw, 'equip_forge').get(FORGE_LIST)).get('equip_list') or ()
    rows = _table(tw, 'equips')
    row = rows.get(e_no) if type(e_no) is int else None
    if type(e_no) is not int or e_no not in listed or not isinstance(row, Mapping):
        return _fail(NO_EQUIP, e_no)
    try:
        equipment._template(tw, e_no)
    except FieldError:
        return _fail(NO_EQUIP, e_no)
    regions = _table(tw, 'equip_dazao_region')
    region, book, specials = _region_book(row, a3, a4, regions)
    if type(table) is not int or (table != -1 and table != row.get('forge_table_no')):
        return _fail(NOT_FORGE_TABLE, e_no)
    if region != -1 and not (type(region) is int and region in regions):
        return _fail(EQUIP_DAZAO_NO_REGION, e_no)
    if book != -1 and not (type(book) is int and book in specials):
        return _fail(FORGE_SPECIAL_STUFF_ERROR, e_no)
    materials = {}

    def need(number, amount):
        if type(number) is int and number > 0 and type(amount) is int and amount > 0:
            materials[number] = materials.get(number, 0) + amount

    need(row.get('forge_atlas_no'), row.get('forge_atlas_amount'))
    need(row.get('forge_metal_no'), row.get('forge_metal_amount'))
    if table != -1:
        need(row.get('forge_table_no'), row.get('forge_table_amount'))
    if book != -1:
        index = specials.index(book)
        amounts = tuple(row.get('forge_special_amount') or ())
        need(book, amounts[index] if index < len(amounts) else 1)
    cost = _int_or(row.get('forge_cost'))
    base = _dict(state.get('base'))
    gold = _int_or(base.get('gold'))
    if gold < cost:
        return _fail(NOT_ENOUGH_GOLD, e_no)
    bag = _dict(state.get(NORMAL_BAG))
    if any(_held(bag, number) < amount for number, amount in materials.items()):
        return _fail(NO_MATERIAL, e_no)
    if _int_or(base.get('level')) < _int_or(row.get('level_require')):
        return _fail(LACK_LEVEL, e_no)
    school = _int_or(row.get('school_require'))
    if school > 0 and school != _int_or(base.get('school')):
        return _fail(LACK_LEVEL, e_no)
    trial = deepcopy(state)
    if cost > 0:
        tbase = trial.get('base')
        if type(tbase) is not dict:
            tbase = trial['base'] = {}
        tbase['gold'] = gold - cost
    if materials:
        bag_t = trial.get(NORMAL_BAG)
        if type(bag_t) is not dict or not _consume_materials(bag_t, materials):
            return _fail(NO_MATERIAL, e_no)
    equip_bag = trial.get(EQUIP_BAG)
    if type(equip_bag) is not dict:
        equip_bag = trial[EQUIP_BAG] = {'capacity': _stuff_initial(tw, ATLAS_BAG, 30)}
    elif 'capacity' not in equip_bag:
        equip_bag['capacity'] = _stuff_initial(tw, ATLAS_BAG, 30)
    try:
        key = equipment.grant(trial, tw, e_no)
    except FieldError as exc:
        return _fail(BAG_TOO_FULL if exc.reason == 'bag_full' else NO_EQUIP, e_no)
    err = p9_equip_deep.apply_forge_skill(equip_bag[key], tw, row, table, book, rng=rng)
    if err:
        return _fail(err, e_no)
    state.clear()
    state.update(trial)
    return SUCCEED, SUCCEED, e_no, key
