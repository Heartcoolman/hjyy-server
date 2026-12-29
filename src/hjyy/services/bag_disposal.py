"""TW 63.1.1.79 discard, bulk sales and opt-in reward recycling."""
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy

from hjyy.sync.b1_bag_daily import LOCAL
from . import mail, shop
from .chapter import instance_key
from .item_routing import destination
from .tables import positive
from .task_items import BAG, NORMAL_BAG, item_entries

OK = 0
BAD_COUNT = 105077
BAD_INPUT = 105094
BAD_ID = 105096
BAD_ITEM = 105097
CANNOT_SELL = 105107
DISCARD, SELL, THROW = 2, 5, 9
BTN_DISCARD, BTN_SELL = 50, 16
_RECYCLE_ROOTS = (NORMAL_BAG, 'secret_book_stuffs_data')
_LOCKS = ('locked', 'is_lock', 'lock_type', 'ts_sale_lock')


def recycle_locked(item):
    return any(item.get(k) for k in _LOCKS)


def stack_totals(bag):
    totals = Counter()
    for _, item in item_entries(bag):
        bind = item.get('bind', 0)
        if (type(bind) is not int or bind not in (0, 1)
                or not positive(item.get('No')) or not positive(item.get('wrap_count'))):
            raise mail.MailError('invalid recycle stack')
        totals[item['No'], bind] += item['wrap_count']
    return totals


def recycle_sources(state):
    """Borrow immutable pre-grant bags while writing to a separate draft."""
    return {root: state.get(root, {}) for root in _RECYCLE_ROOTS}


def recycle_plan(state, tw, previous):
    """Read-only diff against pre-grant bags. Never infer gains from a slot change.

    bag_auto_recycle_float:135–166,259,272 and recycle_stuff_items_condition:
    only player_select with explicit returns. Equipment needs dungeon provenance
    and generated segments need their own attribute checks. Neither is a stack.
    """
    selected = state.get(LOCAL, {}).get('recycle', {})
    allowed = {}
    for key, on in selected.items():
        group = tw.rows['recycle_stuff_items_type'].get(key)
        if type(on) is int and on == 1 and group and group.get('type') == key:
            allowed.update(dict.fromkeys(group['stuff_list'], key))
    debits, returns, gold = [], Counter(), 0
    for root, before in previous.items():
        if root not in _RECYCLE_ROOTS or not allowed:
            continue
        bag = state.get(root, {})
        gained = stack_totals(bag) - stack_totals(before)
        for iid, item in item_entries(bag):
            no, bind = item['No'], item.get('bind', 0)
            if (no not in allowed or not gained[no, bind] or destination(tw, no) != root
                    or recycle_locked(item)):
                continue
            prior = before.get(iid)
            if prior and (prior['No'] != no or prior.get('bind', 0) != bind
                          or recycle_locked(prior)):
                continue
            count = min(item['wrap_count'] - (prior['wrap_count'] if prior else 0), gained[no, bind])
            if count <= 0:
                continue
            cfg = tw.get('recycle_stuff_items', no)
            key = f"{cfg['page_no']}_{cfg['big_id']}_{cfg['small_id']}"
            condition = tw.get('recycle_stuff_items_condition', cfg['back_condition'])
            if (cfg['item_no'] != no or allowed[no] != key
                    or condition['condition_name'] != 'player_select'
                    or cfg.get('only_lock') and not bind
                    or not (cfg.get('back_item') or cfg.get('back_token'))):
                continue
            # All verified back_token rows pay TYPE_GOLD. Never convert
            # show_reward, unverified tokens or negative amounts into money.
            for token, amount in cfg.get('back_token', ()):
                if type(token) is not int or token != 3 or not positive(amount):
                    raise mail.MailError('invalid recycle currency')
                gold += amount * count
            for target, amount in cfg.get('back_item', ()):
                if not positive(target) or not positive(amount):
                    raise mail.MailError('invalid recycle return')
                returns[target] += amount * count
            debits.append((root, iid, count))
            gained[no, bind] -= count
    return debits, returns, gold


def apply_recycle(state, tw, previous):
    """Apply a single grant diff atomically. Refunds are never recycled again."""
    if not previous or not state.get(LOCAL, {}).get('recycle'):
        return
    debits, returns, gold = recycle_plan(state, tw, previous)
    if not debits:
        return
    balance = state['base'].get('gold', 0)
    if type(balance) is not int or not 0 <= balance <= mail.INT64_MAX - gold:
        raise mail.MailError('recycle currency overflow')
    # All archived stack refunds go to the ordinary bag. Stage every removal
    # first, so a refund can use the freed slot and a full bag aborts all of it.
    trial = state.copy()
    roots = {root for root, _, _ in debits} | {NORMAL_BAG}
    for root in roots:
        trial[root] = deepcopy(state.get(root, {}))
    for root, iid, count in debits:
        stack = trial[root][iid]
        stack['wrap_count'] -= count
        if not stack['wrap_count']:
            del trial[root][iid]
    for number, count in returns.items():
        if mail.item_kind(tw, number) != 'normal':
            raise mail.MailError('unsupported recycle return')
        mail.grant_item(trial, tw, number, count)
    state.update((root, trial[root]) for root in roots)
    if gold:
        state['base']['gold'] = balance + gold


@contextmanager
def recycling(state, tw):
    """Wrap one trusted delivery inside the caller's locked transaction draft.

    Enter after costs, before grants. Do not wrap moves, refunds or nested
    deliveries. No RPC, I/O or receipt here. Propagate failure to abort the
    surrounding transaction, including any prepaid costs.
    """
    if not state.get(LOCAL, {}).get('recycle'):
        yield state
        return
    trial = deepcopy(state)
    yield trial
    apply_recycle(trial, tw, recycle_sources(state))
    for root, value in trial.items():
        if root == 'base':
            state[root].update(value)
        elif value != state.get(root):
            state[root] = value


def grant_reward(world, state, reward):
    with recycling(state, world.tw) as draft:
        mail.apply_reward(world, draft, reward)


def _has_button(tw, item_no, func_id):
    row = tw.rows.get('stuff_items', {}).get(item_no)
    cfg = (tw.rows.get('stuff_button_config', {}).get(row.get('click_button_config'))
           if row else None)
    return bool(cfg) and any(cfg.get(f'button{i}_function') == func_id for i in range(1, 7))


def _ordinary(state):
    bag = state.get(NORMAL_BAG)
    return bag if type(bag) is dict else None


def throw_one(state, tw, raw_id):
    key = instance_key(raw_id)
    bag = _ordinary(state)
    if (key is None or bag is None or key not in bag
            or key in state.get(BAG, {})):
        return BAD_ID
    stack = bag[key]
    if type(stack) is not dict or not _has_button(tw, stack.get('No'), BTN_DISCARD):
        return BAD_ITEM
    del bag[key]
    return OK


def throw_multi(state, tw, raw_ids):
    bag = _ordinary(state)
    capacity = bag.get('capacity', 40) if bag is not None else 40
    if type(raw_ids) is not list or not 0 < len(raw_ids) <= capacity:
        return BAD_COUNT, []
    keys, seen = [], set()
    for raw_id in raw_ids:
        key = instance_key(raw_id)
        if key is None or key in seen:
            return BAD_INPUT, []
        seen.add(key)
        keys.append(key)
    if bag is None:
        return BAD_ID, []
    for key in keys:
        if key not in bag or key in state.get(BAG, {}):
            return BAD_ID, []
        stack = bag[key]
        if type(stack) is not dict or not _has_button(tw, stack.get('No'), BTN_DISCARD):
            return BAD_ITEM, []
    for key in keys:
        del bag[key]
    return OK, [OK] * len(raw_ids)


def sell_multi(state, bag, entries):
    normal = _ordinary(state)
    capacity = normal.get('capacity', 40) if normal is not None else 40
    if type(entries) is not list or not 0 < len(entries) <= capacity:
        return BAD_COUNT, []
    parsed, seen = [], set()
    for entry in entries:
        if type(entry) not in (list, tuple) or len(entry) != 2:
            return BAD_INPUT, []
        raw_id, count = entry
        key = instance_key(raw_id)
        if key is None or key in seen:
            return BAD_INPUT, []
        if type(count) is not int or count <= 0:
            return BAD_COUNT, []
        seen.add(key)
        parsed.append((raw_id, count))
    if normal is None:
        return BAD_ID, []
    working = deepcopy(state)
    for raw_id, count in parsed:
        err = shop.sell(working, bag, raw_id, count)
        if err != OK:
            return err, []
    state.clear()
    state.update(working)
    return OK, [OK] * len(entries)
