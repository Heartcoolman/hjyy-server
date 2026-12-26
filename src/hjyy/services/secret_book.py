"""TW secret book progression: bag, operations, plan slots and BOOK_* bonuses.

All game numbers come from the locked TW 63.1.1.79 tables. The six public
operations mutate only the detached draft. Convert internal results to the
specific client callback's errcode only at the wire boundary.
"""
from collections.abc import Mapping
from copy import deepcopy
import time
from uuid import uuid4

from hjyy.sync.live import FieldError
from .item_routing import is_secret
from .tables import TableError
from .task_items import NORMAL_BAG, _Items, item_entries

BOOK_ROOT = 'secret_book'
BAG = 'secret_book_stuffs_data'
_PLAN_KEYS = ('secret_book_plan', 'dunwu_total_times', 'group_skills',
              'secret_book_version')

# hexm/common/consts/secret_book_consts.py (verified TW client constants).
E_SECRET_BOOK_OK = 0
E_SECRET_BOOK_HAS_ACTIVATE = 1
E_SECRET_BOOK_ACTIVATE_FAILED = 2
E_SECRET_BOOK_NOT_EXIST = 3
E_SECRET_BOOK_HAS_EQUIPED = 4
E_SECRET_BOOK_NOT_EQUIPED = 5
E_SECRET_BOOK_CANNOT_ENHANCE = 6
E_SECRET_BOOK_COMPOUND_FAILED = 7
E_SECRET_BOOK_EQUIP_FAILED = 8
E_SECRET_BOOK_UNEQUIP_FAILED = 9
E_SECRET_BOOK_NO_ENOUGH_PIECE = 10
E_SECRET_BOOK_LEVEL_UP_FAILED = 14
# common/errcode.py: ERR_SECRET_BOOK_PLAN_SWITCH_FAILED / _IN_CD.
E_SECRET_BOOK_PLAN_SWITCH_FAILED = 127351
E_SECRET_BOOK_PLAN_SWITCH_IN_CD = 127354

E_OP_ACTIVATE = 1
E_OP_EQUIP = 2
E_OP_UNEQUIP = 3
E_OP_ENHANCE = 4
E_OP_COMPOUND = 5
E_OP_LEVEL_UP = 8
E_OP_PLAN_SWITCH = 12

# common/errcode.py and text_msg. The book UI uses different success codes
# from plan switching and recycling. See docs/playtest_r4.md, R5.
ERR_SECRET_BOOK_OK = 30101
ENHANCE_NOT_IN_LEVEL, ALREADY_ENHANCED = 30116, 30117
ENHANCE_GOLD, ENHANCE_PIECE = 30118, 30119
LEVEL_MAX, NEED_ENHANCE, LEVEL_GOLD, LEVEL_STUFF = 30120, 30121, 30122, 108857
_BOOK_UI = frozenset((E_OP_ACTIVATE, E_OP_ENHANCE, E_OP_COMPOUND, E_OP_LEVEL_UP,
                      6, 7, 11, 15, 18))  # refine, confirm, swap, dunwu and revert


def callback_code(action, result):
    """imp_secret_book:13 forwards errcode untouched to SecretBookService."""
    if result == E_SECRET_BOOK_OK:
        return ERR_SECRET_BOOK_OK if action in _BOOK_UI else 0
    # secret_book_consts values 1..14 have matching ERR_SECRET_BOOK_* entries
    # 30102..30115. Preserve already-specific errors and non-book operations.
    if (action in _BOOK_UI or action == E_OP_EQUIP) and 1 <= result <= 14:
        return ERR_SECRET_BOOK_OK + result
    return result


# Exact suffix set of BOOK_* leaves in tw-formulas.json (47).
BOOK_FIELDS = frozenset("""
CON CRI CRI_RE END GP_BROKE_TIME_RATE GP_MAX GP_RECOVER_RATE GUA HIT HIT_RE HP_MAX MP_MAX
M_ATK_MAX M_ATK_MIN M_DEF PRO_ATK_A PRO_ATK_A_RATE PRO_ATK_B PRO_ATK_B_RATE PRO_ATK_C
PRO_ATK_C_RATE PRO_ATK_D PRO_ATK_D_RATE PRO_ATK_E PRO_ATK_E_RATE PRO_ATK_F PRO_DEF_A
PRO_DEF_B PRO_DEF_C PRO_DEF_D PRO_DEF_E PRO_PEN_A PRO_PEN_B PRO_PEN_C PRO_PEN_D PRO_PEN_E
PRO_PEN_F P_ATK_MAX P_ATK_MIN P_DEF QINGGONG_VALUE RATE_RE_CRI RATE_UP_CRI SCHOOL_RES_RATE
SCORE STR VQI
""".split())


class SecretBookBag(_Items):
    __slots__ = ()
    bag = BAG
    table = 'stuff_items'
    config = 5

    def _template(self, number):
        row = super()._template(number)
        if not is_secret(row):
            raise TableError(self.table, number, reason='not_secret_book')
        return row

    def total(self, state, number):
        self.validate(state)
        bag = state.get(self.bag, {})
        return sum(item['wrap_count'] for _, item in item_entries(bag)
                   if item.get('No') == number)

    def consume(self, state, number, amount):
        """Spend up to amount of one template, removing exhausted stacks."""
        if type(amount) is not int or amount < 1:
            return False
        self.validate(state)
        bag = state.get(self.bag, {})
        stacks = sorted(((key, item) for key, item in item_entries(bag)
                         if item.get('No') == number),
                        key=lambda pair: pair[1]['index'])
        if sum(item['wrap_count'] for _, item in stacks) < amount:
            return False
        remaining = amount
        for key, item in stacks:
            take = min(item['wrap_count'], remaining)
            item['wrap_count'] -= take
            remaining -= take
            if item['wrap_count'] == 0:
                del bag[key]
            if remaining == 0:
                break
        return True


def _book_row(tw, number):
    if type(number) is not int or number <= 0:
        return None
    try:
        row = tw.get('secret_book', number)
    except (KeyError, TableError):
        return None
    if not isinstance(row, Mapping) or row.get('id') != number:
        return None
    return row


def _plan_config(tw):
    row = tw.get('secret_book_plan_config', 1)
    if not isinstance(row, Mapping):
        return 3, 3
    num, cd = row.get('num', 3), row.get('cd', 3)
    return (num if type(num) is int and num > 0 else 3,
            cd if type(cd) is int and cd >= 0 else 3)


def _book_id(raw):
    if type(raw) is str:
        return raw
    if type(raw) is bytes:
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            return None
    return None


def _book_items(root):
    return {key: item for key, item in root.items()
            if key not in _PLAN_KEYS and type(item) is dict
            and 'No' in item}


def _ensure_root(state, tw):
    root = state.get(BOOK_ROOT)
    if type(root) is not dict:
        root = state[BOOK_ROOT] = {}
    plan = root.get('secret_book_plan')
    if type(plan) is not dict:
        plan = root['secret_book_plan'] = {}
    plan.setdefault('current_plan', 1)
    plan.setdefault('last_switch_ts', 0)
    num, _ = _plan_config(tw)
    for idx in range(1, num + 1):
        plan.setdefault(idx, {})
    root.setdefault('dunwu_total_times', 0)
    return root, plan


def restore(state, tw):
    """Repair a validated normal bag on a private login draft, before growth and AOI."""
    from .stacks import _identity
    catalog = SecretBookBag.load(tw)
    trial = {key: deepcopy(state.get(key, {})) for key in (BOOK_ROOT, BAG)}
    root, plan = _ensure_root(trial, tw)
    num, _ = _plan_config(tw)
    if not 1 <= plan['current_plan'] <= num or root['dunwu_total_times'] < 0:
        raise FieldError((BOOK_ROOT,), 'invalid_plan')
    catalog.initialize(trial)
    target = trial[BAG]
    normal = state[NORMAL_BAG].copy()
    moving = [(key, item) for key, item in item_entries(normal)
              if is_secret(tw.get('stuff_items', item['No']))]
    used = {item['index'] for _, item in item_entries(target)}
    slots = (n for n in range(1, catalog.max_slots + 1) if n not in used)
    for key, item in sorted(moving, key=lambda pair: pair[1]['index']):
        remaining = item['wrap_count']
        size = catalog.limits(item['No'])[0]
        for _, existing in sorted(item_entries(target), key=lambda pair: pair[1]['index']):
            if _identity(existing) != _identity(item):
                continue
            moved = min(remaining, size - existing['wrap_count'])
            existing['wrap_count'] += moved
            remaining -= moved
            if not remaining:
                break
        if remaining:
            slot = next(slots, None)
            if slot is None:
                raise FieldError((BAG,), 'bag_full')
            if slot > target['capacity']:
                # Legacy repair only. stuff_consts.CAP_PER_EXPAND is five slots.
                target['capacity'] += 5
            iid = key
            if iid in target:
                iid = uuid4().hex[:24]
                if iid in target or iid in normal:
                    raise FieldError((BAG,), 'instance_conflict')
            target[iid] = dict(item, index=slot, wrap_count=remaining)
        del normal[key]
    catalog.validate(trial)
    changed = bool(moving) or any(state.get(key) != value for key, value in trial.items())
    state.update(trial)
    state[NORMAL_BAG] = normal
    return changed


def validate_inventory(state, tw):
    if (BOOK_ROOT not in state or 'secret_book_plan' not in state[BOOK_ROOT]
            or 'dunwu_total_times' not in state[BOOK_ROOT] or 'capacity' not in state.get(BAG, {})):
        raise FieldError((BOOK_ROOT,), 'missing')
    SecretBookBag.load(tw).validate(state)
    if any(is_secret(tw.get('stuff_items', item['No'])) for _, item in item_entries(state[NORMAL_BAG])):
        raise FieldError((NORMAL_BAG,), 'wrong_bag')


def _deduct_secret_bag(state, bag, number, amount):
    """Return a validated replacement bag after spending, or None."""
    current = state.get(BAG, {})
    if type(current) is not dict:
        return None
    trial = {BAG: deepcopy(current)}
    if 'capacity' not in trial[BAG]:
        trial[BAG]['capacity'] = bag.slots
    try:
        bag.validate(trial)
        if not bag.consume(trial, number, amount):
            return None
    except (TableError, ValueError):
        return None
    return trial[BAG]


def _deduct_normal_bag(state, number, amount):
    """Return a copy of normal_stuffs_data after spending materials, or None."""
    current = state.get(NORMAL_BAG)
    if type(current) is not dict or type(amount) is not int or amount < 1:
        return None
    stacks = []
    for key, item in item_entries(current):
        if type(item) is not dict:
            return None
        if item.get('No') == number:
            count, index = item.get('wrap_count'), item.get('index')
            if type(count) is not int or count < 1 or type(index) is not int:
                return None
            stacks.append((key, item))
    if sum(item['wrap_count'] for _, item in stacks) < amount:
        return None
    trial = deepcopy(current)
    remaining = amount
    for key, item in sorted(stacks, key=lambda pair: pair[1]['index']):
        target = trial[key]
        take = min(target['wrap_count'], remaining)
        target['wrap_count'] -= take
        remaining -= take
        if target['wrap_count'] == 0:
            del trial[key]
        if remaining == 0:
            break
    return trial


def _recalculate(state, tw):
    # Full character states (unit tests and live handlers) update immediately.
    if (isinstance(state.get('base'), dict) and 'school' in state['base']
            and isinstance(state.get('attr'), dict) and 'skills' in state
            and 'equip_stuffs_data' in state and 'equips_data' in state):
        from . import growth
        growth.recalculate(state, tw)


def compound(state, tw, number):
    """Merge piece_type x piece into one full book in the secret book bag."""
    sys_d = _book_row(tw, number)
    if not sys_d:
        return E_SECRET_BOOK_COMPOUND_FAILED
    piece_type, piece = sys_d.get('piece_type'), sys_d.get('piece')
    if (type(piece_type) is not int or piece_type <= 0
            or type(piece) is not int or piece <= 0):
        return E_SECRET_BOOK_COMPOUND_FAILED
    bag = SecretBookBag.load(tw)
    current = state.get(BAG, {})
    if type(current) is not dict:
        return E_SECRET_BOOK_COMPOUND_FAILED
    trial = {BAG: deepcopy(current)}
    if 'capacity' not in trial[BAG]:
        trial[BAG]['capacity'] = bag.slots
    try:
        bag.validate(trial)
        if sum(item['wrap_count'] for _, item in item_entries(trial[BAG])
               if item.get('No') == piece_type) < piece:
            return E_SECRET_BOOK_NO_ENOUGH_PIECE
        if not bag.consume(trial, piece_type, piece):
            return E_SECRET_BOOK_NO_ENOUGH_PIECE
        bag.grant(trial, number, 1)
    except (TableError, ValueError):
        return E_SECRET_BOOK_COMPOUND_FAILED
    state[BAG] = trial[BAG]
    return E_SECRET_BOOK_OK


def activate(state, tw, number):
    """Spend one full book and add a level-1 SecretBookItem."""
    sys_d = _book_row(tw, number)
    if not sys_d:
        return E_SECRET_BOOK_ACTIVATE_FAILED
    root = state.get(BOOK_ROOT)
    if root is not None and type(root) is not dict:
        return E_SECRET_BOOK_ACTIVATE_FAILED
    books = root or {}
    if any(item.get('No') == number for item in _book_items(books).values()):
        return E_SECRET_BOOK_HAS_ACTIVATE
    bag = SecretBookBag.load(tw)
    new_bag = _deduct_secret_bag(state, bag, number, 1)
    if new_bag is None:
        return E_SECRET_BOOK_ACTIVATE_FAILED
    root = state.get(BOOK_ROOT)
    books = root if type(root) is dict else {}
    for _ in range(8):
        key = uuid4().hex[:24]
        if key not in books and key not in new_bag:
            break
    else:
        return E_SECRET_BOOK_ACTIVATE_FAILED
    state[BAG] = new_bag
    root, _ = _ensure_root(state, tw)
    root[key] = dict(
        ID=key, No=number, equiped=0, level=1, enhance_level=0,
        expire_ts=-1, dunwu_level=0, refine_attr=[], temp_refine_attr=[],
    )
    _recalculate(state, tw)
    return E_SECRET_BOOK_OK


def _normalize_slots(id_to_slot):
    if type(id_to_slot) is not dict:
        return None
    result, used = {}, set()
    for raw_id, slot in id_to_slot.items():
        book_id = _book_id(raw_id)
        if (book_id is None or type(slot) is not int or not 1 <= slot <= 5
                or book_id in result or slot in used):
            return None
        result[book_id] = slot
        used.add(slot)
    return result


def _pro_atk_type(tw, school, old_school):
    summary = tw.rows.get('school_attrs_summary', {})
    row = summary.get(school)
    if not isinstance(row, Mapping):
        return None
    pro = row.get('pro_atk_type')
    if pro == '-1':
        old = old_school or 1
        row = summary.get(old)
        if not isinstance(row, Mapping):
            return None
        pro = row.get('pro_atk_type')
    return pro if isinstance(pro, str) and pro and pro != '-1' else None


def _attr_name(name, atk_type):
    if name == 'MAIN_ATK_MIN':
        return {1: 'P_ATK_MIN', 2: 'M_ATK_MIN'}.get(atk_type, name)
    if name == 'MAIN_ATK_MAX':
        return {1: 'P_ATK_MAX', 2: 'M_ATK_MAX'}.get(atk_type, name)
    return name


def _num(value):
    return value if type(value) in (int, float) else 0


def _plan_switch_apply(state, tw, plan_index, now):
    root, plan = _ensure_root(state, tw)
    for item in _book_items(root).values():
        item['equiped'] = 0
    mapping = plan.get(plan_index, {})
    if type(mapping) is not dict:
        mapping = {}
    for raw_id, slot in mapping.items():
        book_id = _book_id(raw_id)
        item = root.get(book_id) if type(book_id) is str else None
        if type(item) is dict and 'No' in item and type(slot) is int:
            item['equiped'] = slot
    plan['current_plan'] = plan_index
    plan['last_switch_ts'] = now
    _recalculate(state, tw)
    return E_SECRET_BOOK_OK


def plan_save(state, tw, plan_index, id_to_slot):
    """Validate and store one plan; update equipped items for the current plan."""
    num, _ = _plan_config(tw)
    if type(plan_index) is not int or not 1 <= plan_index <= num:
        return E_SECRET_BOOK_EQUIP_FAILED
    mapping = _normalize_slots(id_to_slot)
    if mapping is None:
        return E_SECRET_BOOK_EQUIP_FAILED
    root = state.get(BOOK_ROOT)
    if mapping and (type(root) is not dict):
        return E_SECRET_BOOK_EQUIP_FAILED
    books = root if type(root) is dict else {}
    if any(book_id in _PLAN_KEYS for book_id in mapping):
        return E_SECRET_BOOK_EQUIP_FAILED
    base = state.get('base')
    base = base if type(base) is dict else {}
    level = base.get('level', 1)
    rebirth = base.get('rebirth_level', 0)
    school = base.get('school')
    if type(level) is not int or type(rebirth) is not int:
        return E_SECRET_BOOK_EQUIP_FAILED
    locks = tw.rows.get('secret_book_lock', {})
    exclude_seen = set()
    for book_id, slot in mapping.items():
        item = books.get(book_id)
        if type(item) is not dict or 'No' not in item:
            return E_SECRET_BOOK_EQUIP_FAILED
        sys_d = _book_row(tw, item.get('No'))
        if not sys_d:
            return E_SECRET_BOOK_EQUIP_FAILED
        lock = locks.get(slot)
        if not isinstance(lock, Mapping):
            return E_SECRET_BOOK_EQUIP_FAILED
        if level < lock.get('level', 0):
            return E_SECRET_BOOK_EQUIP_FAILED
        if lock.get('rebirth', 0) and rebirth < lock['rebirth']:
            return E_SECRET_BOOK_EQUIP_FAILED
        required_school = sys_d.get('school')
        if required_school and required_school != school:
            return E_SECRET_BOOK_EQUIP_FAILED
        exclude = set(sys_d.get('exclude_id') or ())
        if exclude & exclude_seen:
            return E_SECRET_BOOK_EQUIP_FAILED
        exclude_seen |= exclude
    root, plan = _ensure_root(state, tw)
    plan[plan_index] = dict(mapping)
    if plan.get('current_plan', 1) == plan_index:
        items = _book_items(root)
        for item in items.values():
            item['equiped'] = 0
        for book_id, slot in mapping.items():
            item = items.get(book_id)
            if item is not None:
                item['equiped'] = slot
        _recalculate(state, tw)
    return E_SECRET_BOOK_OK


def plan_switch(state, tw, plan_index, now=None):
    """Activate one saved plan after the TW switch cooldown."""
    num, cd = _plan_config(tw)
    if type(plan_index) is not int or not 1 <= plan_index <= num:
        return E_SECRET_BOOK_PLAN_SWITCH_FAILED
    root = state.get(BOOK_ROOT)
    if root is not None and type(root) is not dict:
        return E_SECRET_BOOK_PLAN_SWITCH_FAILED
    root = root or {}
    plan = root.get('secret_book_plan')
    plan = plan if type(plan) is dict else {}
    current = plan.get('current_plan', 1)
    if plan_index == current:
        return E_SECRET_BOOK_PLAN_SWITCH_FAILED
    last = plan.get('last_switch_ts', 0)
    if type(last) is not int:
        return E_SECRET_BOOK_PLAN_SWITCH_FAILED
    if now is None:
        now = int(time.time())
    if type(now) is not int:
        return E_SECRET_BOOK_PLAN_SWITCH_FAILED
    if now - last < cd:
        return E_SECRET_BOOK_PLAN_SWITCH_IN_CD
    mapping = plan.get(plan_index, {})
    if type(mapping) is not dict:
        return E_SECRET_BOOK_PLAN_SWITCH_FAILED
    return _plan_switch_apply(state, tw, plan_index, now)


def _book_target(state, raw_id):
    book_id = _book_id(raw_id)
    if book_id is None:
        return None, None
    root = state.get(BOOK_ROOT)
    if type(root) is not dict:
        return None, None
    book = root.get(book_id)
    if type(book) is not dict or 'No' not in book:
        return None, None
    return book, book_id


def level_up(state, tw, raw_id):
    """Raise one book's level after the breakthrough gate and TW costs."""
    book, _ = _book_target(state, raw_id)
    if book is None:
        return E_SECRET_BOOK_NOT_EXIST
    sys_d = _book_row(tw, book.get('No'))
    if not sys_d:
        return E_SECRET_BOOK_LEVEL_UP_FAILED
    level = book.get('level', 1)
    if type(level) is not int or level < 1:
        return E_SECRET_BOOK_LEVEL_UP_FAILED
    if level >= sys_d['level']:
        return LEVEL_MAX
    enhanced_levels = sys_d.get('enhanced_secret_level', ()) or ()
    if (level in enhanced_levels
            and book.get('enhance_level', 0) < level):
        return NEED_ENHANCE
    try:
        money_row = tw.rows['secret_book_money'][sys_d['upgrade_money_mode']]
        stuff_row = tw.rows['secret_book_level_stuff'][sys_d['upgrade_stuff_num_mode']]
        money = money_row[f'money_{level}']
        material = sys_d.get('upgrade_stuff_no_40') if (
            level >= 40 and 'upgrade_stuff_no_40' in sys_d) else None
        material = material or sys_d['upgrade_stuff_no']
        material_count = stuff_row[f'score_{level}']
    except (KeyError, TypeError):
        return E_SECRET_BOOK_LEVEL_UP_FAILED
    if (type(money) is not int or money < 0 or type(material) is not int
            or material <= 0 or type(material_count) is not int or material_count < 1):
        return E_SECRET_BOOK_LEVEL_UP_FAILED
    base = state.get('base')
    if type(base) is not dict:
        return E_SECRET_BOOK_LEVEL_UP_FAILED
    gold = base.get('gold', 0)
    if type(gold) is not int or gold < money:
        return LEVEL_GOLD
    new_bag = _deduct_normal_bag(state, material, material_count)
    if new_bag is None:
        return LEVEL_STUFF
    base['gold'] = gold - money
    state[NORMAL_BAG] = new_bag
    book['level'] = level + 1
    _recalculate(state, tw)
    return E_SECRET_BOOK_OK


def enhance(state, tw, raw_id):
    """Break through a level 10/20/30/40/50 book and bind enhance_level to level."""
    book, _ = _book_target(state, raw_id)
    if book is None:
        return E_SECRET_BOOK_NOT_EXIST
    sys_d = _book_row(tw, book.get('No'))
    if not sys_d:
        return E_SECRET_BOOK_CANNOT_ENHANCE
    level = book.get('level', 1)
    levels = sys_d.get('enhanced_secret_level', ()) or ()
    if type(level) is not int or level not in levels:
        return ENHANCE_NOT_IN_LEVEL
    if book.get('enhance_level', 0) >= level:
        return ALREADY_ENHANCED
    idx = list(levels).index(level)
    base = state.get('base')
    base = base if type(base) is dict else {}
    limit_row = tw.rows.get('secret_book_enhance_level_limit', {}).get(idx + 1)
    if not isinstance(limit_row, Mapping):
        return E_SECRET_BOOK_CANNOT_ENHANCE
    char_level = base.get('level', 0)
    if type(char_level) is not int or char_level < limit_row.get('level', 0):
        return E_SECRET_BOOK_CANNOT_ENHANCE
    try:
        money = sys_d['enhanced_money'][idx]
        pieces = sys_d['enhanced_piece'][idx]
        piece_type = sys_d['piece_type']
    except (KeyError, IndexError, TypeError):
        return E_SECRET_BOOK_CANNOT_ENHANCE
    if (type(money) is not int or money < 0 or type(pieces) is not int
            or pieces < 0 or type(piece_type) is not int or piece_type <= 0):
        return E_SECRET_BOOK_CANNOT_ENHANCE
    bag = SecretBookBag.load(tw)
    new_bag = _deduct_secret_bag(state, bag, piece_type, pieces)
    if new_bag is None:
        return ENHANCE_PIECE
    gold = base.get('gold', 0)
    if type(gold) is not int or gold < money:
        return ENHANCE_GOLD
    base['gold'] = gold - money
    state[BAG] = new_bag
    book['enhance_level'] = level
    _recalculate(state, tw)
    return E_SECRET_BOOK_OK


def bonuses(state, tw):
    """Return active secret-book contributions without the BOOK_ prefix."""
    root = state.get(BOOK_ROOT)
    if type(root) is not dict or not root.keys() - _PLAN_KEYS:
        return {}
    base = state.get('base')
    base = base if type(base) is dict else {}
    school = base.get('school', 1)
    old_school = base.get('old_school', 0)
    summary = tw.rows.get('school_attrs_summary', {})
    school_row = summary.get(school)
    atk_type = school_row.get('atk_type') if isinstance(school_row, Mapping) else None
    attr_names = {row['prop_name_en'] for row in tw.rows.get('attr_name_consts', {}).values()
                  if isinstance(row, Mapping) and row.get('prop_name_en')}
    enhance_rows = tw.rows.get('secret_book_enhance', {})
    result = {}

    def add(name, value):
        if type(value) not in (int, float) or value == 0:
            return
        result[name] = result.get(name, 0) + value

    for key, book in root.items():
        if key in _PLAN_KEYS or type(book) is not dict:
            continue
        sys_d = _book_row(tw, book.get('No'))
        if not sys_d:
            continue
        level = book.get('level', 1)
        if type(level) is not int or level < 1:
            level = 1
        equipped = book.get('equiped', 0)
        equipped = type(equipped) is int and equipped > 0

        for name in sys_d.get('valid_attrs', ()) or ():
            if not isinstance(name, str):
                continue
            base_val = 0
            if equipped:
                raw = sys_d.get(name)
                base_val = 0 if raw is None else _num(raw)
                rat = sys_d.get(name + '_rat')
                base_val += _num(rat) * (level - 1)
            collect = sys_d.get(name + '_GET')
            if collect is None:
                get_val = 0
            else:
                get_val = _num(collect)
                rat_get = _num(sys_d.get(name + '_rat_GET'))
                if level > 40:
                    rat_40 = sys_d.get(name + '_rat_GET_40')
                    if rat_40 is None:
                        rat_40 = rat_get
                    get_val += rat_get * 39 + _num(rat_40) * (level - 40)
                else:
                    get_val += rat_get * (level - 1)
            add(_attr_name(name, atk_type), base_val + get_val)

        if equipped:
            abilities = sys_d.get('enhanced_ability', ()) or ()
            default = sys_d.get('default_enhanced_ability')
            chosen = []
            if type(default) is int and default > 0:
                chosen = list(abilities[:default])
            else:
                enhance_level = book.get('enhance_level', 0)
                req_levels = sys_d.get('enhanced_secret_level', ()) or ()
                for idx, required in enumerate(req_levels):
                    if (type(enhance_level) is int and enhance_level >= required
                            and idx < len(abilities)):
                        chosen.append(abilities[idx])
                    else:
                        break
            for ability_id in chosen:
                row = enhance_rows.get(ability_id)
                if not isinstance(row, Mapping):
                    continue
                for name, value in row.items():
                    if name in attr_names:
                        add(_attr_name(name, atk_type), value)
                rate = row.get('main_type_damage_rate')
                if rate:
                    pro = _pro_atk_type(tw, school, old_school)
                    if pro:
                        add(pro + '_RATE', rate)
            if 'level_score' in sys_d and sys_d.get('level_score') is not None:
                score = _num(sys_d.get('level_score'))
                score += _num(sys_d.get('level_score_add')) * (level - 1)
                add('SCORE', score)
    return result
