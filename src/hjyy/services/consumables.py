"""TW ordinary-bag boxes, gift packs and money bags. All edits use the character lock."""
from collections.abc import Mapping
import random
from random import randint
from uuid import uuid4

from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from .chapter import instance_key
from .mail import MailError, apply_reward
from .movement import movement_delivery
from .stacks import BAD_COUNT, BAD_ID, BAD_INPUT, BAD_ITEM, OK, USE
from .tables import TableError
from .task_items import BAG, NORMAL_BAG

# common/errcode.py: ERR_BAG_TOO_FULL.
FULL = 30
# common/consts/money_consts.py: TYPE_SILVER, TYPE_GOLD.
_SILVER, _GOLD = 2, 3
_ORIGINAL_RANDINT = randint


def _randint(low, high):
    # Keep the module-local name patchable while also honoring random.randint patches.
    if randint is not _ORIGINAL_RANDINT:
        return randint(low, high)
    return random.randint(low, high)


def _normalize_item_no(tw, number):
    tables = ('stuff_items', 'equips', 'task_stuffs')
    if any(number in tw.rows.get(table, {}) for table in tables):
        return number
    if number > 10_000_000:
        base = number - 10_000_000
        if any(base in tw.rows.get(table, {}) for table in tables):
            return base
    return number


def _add_stuff(tw, stuffs, number, count):
    if type(number) is int and number > 0 and type(count) is int and count > 0:
        number = _normalize_item_no(tw, number)
        stuffs[number] = stuffs.get(number, 0) + count


def _add_token(tokens, token, amount):
    if type(amount) is int and amount > 0:
        tokens[token] = tokens.get(token, 0) + amount


def _roll_range(pair):
    if type(pair) not in (tuple, list) or len(pair) != 2:
        return 0
    low, high = pair
    if type(low) is not int or type(high) is not int:
        return 0
    low, high = min(low, high), max(low, high)
    if high <= 0:
        return 0
    low = max(low, 0)
    return low if low == high else _randint(low, high)


def _roll_once(tw, reward, stuffs, tokens):
    for entry in reward.get('fixed_stuff') or ():
        if type(entry) not in (tuple, list) or len(entry) != 3:
            continue
        number, low, high = entry
        if type(number) is not int or type(low) is not int or type(high) is not int:
            continue
        if number <= 0:
            continue
        low, high = min(low, high), max(low, high)
        if high <= 0:
            continue
        low = max(low, 1)
        count = low if low == high else _randint(low, high)
        _add_stuff(tw, stuffs, number, count)
    for pool in reward.get('random_stuff_list') or ():
        if type(pool) not in (tuple, list) or not pool:
            continue
        choices, total = [], 0
        for entry in pool:
            if type(entry) not in (tuple, list) or len(entry) != 3:
                continue
            number, count, weight = entry
            if (type(number) is not int or type(count) is not int or type(weight) is not int
                    or weight <= 0):
                continue
            choices.append((number, count, weight))
            total += weight
        if total <= 0:
            continue
        if len(choices) == 1:
            number, count, _ = choices[0]
            _add_stuff(tw, stuffs, number, count)
            continue
        pick = _randint(1, total)
        for number, count, weight in choices:
            pick -= weight
            if pick <= 0:
                _add_stuff(tw, stuffs, number, count)
                break
    _add_token(tokens, _GOLD, _roll_range(reward.get('gold')))
    _add_token(tokens, _SILVER, _roll_range(reward.get('silver')))


def _payload(stuffs, tokens):
    payload = {}
    if stuffs:
        payload['stuffs'] = [[number, count] for number, count in sorted(stuffs.items())]
    if tokens:
        payload['tokens'] = [[token, amount] for token, amount in sorted(tokens.items())]
    return payload


def roll_reward(tw, reward, count):
    """Roll a locked rewards row `count` times into one canonical reward mapping."""
    stuffs, tokens = {}, {}
    for _ in range(count):
        _roll_once(tw, reward, stuffs, tokens)
    return _payload(stuffs, tokens)


def _deduct(state, key, item_no, count):
    bag = state.get(NORMAL_BAG)
    stack = bag.get(key) if isinstance(bag, dict) else None
    if (not isinstance(stack, Mapping) or stack.get('No') != item_no
            or type(stack.get('wrap_count')) is not int or stack['wrap_count'] < count):
        raise FieldError((NORMAL_BAG,), 'invalid_stack')
    if stack['wrap_count'] == count:
        del bag[key]
    else:
        stack['wrap_count'] -= count


def _reward_error(exc):
    if isinstance(exc, FieldError):
        return FULL if exc.reason in ('bag_full', 'over_limit') else BAD_ITEM
    return BAD_ITEM


def _box_row(tw, item_no):
    row = tw.rows['stuff_items'].get(item_no)
    if not isinstance(row, Mapping):
        return None, None
    box_id = row.get('item_box')
    if not box_id:
        return row, None
    reward = tw.rows['rewards'].get(box_id)
    if not isinstance(reward, Mapping) or reward.get('id') != box_id:
        return row, None
    return row, reward


async def _reply_error(session, err, item_no):
    async with movement_delivery(session):
        await session.reply('rpc_stuff_operation_back', USE, err,
                            {'No': item_no} if type(item_no) is int else {})
    return err


async def _reply_success(world, player, session, item_no, receipt):
    async with movement_delivery(session):
        await world.flush_owner(player)
        await session.reply('rpc_stuff_operation_back', USE, OK, {'No': item_no})
    await world.app.db.delivered(receipt)
    return OK


def _owner_item(props, key):
    if type(key) is bytes:
        key = instance_key(key)
    if type(key) is not str:
        return None, None
    try:
        bag = props.snapshot_root(NORMAL_BAG, View.OWNER)
    except KeyError:
        bag = None
    item = bag.get(key) if isinstance(bag, dict) else None
    if not isinstance(item, Mapping):
        return key, None
    return key, item


def _related_boxes(tw, row):
    box_ids = row.get('related_box_num')
    if (not isinstance(box_ids, (tuple, list)) or not box_ids
            or any(type(bid) is not int or bid <= 0 for bid in box_ids)):
        return None, None
    raw_weights = row.get('related_box_weight')
    if raw_weights is None:
        weights = (1,) * len(box_ids)
    elif (isinstance(raw_weights, (tuple, list)) and len(raw_weights) == len(box_ids)
          and all(type(w) is int and w >= 0 for w in raw_weights) and sum(raw_weights) > 0):
        weights = raw_weights
    else:
        return None, None
    rewards = []
    for bid in box_ids:
        reward = tw.rows['rewards'].get(bid)
        if not isinstance(reward, Mapping) or reward.get('id') != bid or reward.get('choose_reward_id'):
            return None, None
        rewards.append(reward)
    return rewards, weights


def _roll_related(tw, rewards, weights, count):
    total = sum(weights)
    stuffs, tokens = {}, {}
    for _ in range(count):
        if len(rewards) == 1:
            reward = rewards[0]
        else:
            pick = _randint(1, total)
            reward = rewards[-1]
            for candidate, weight in zip(rewards, weights):
                pick -= weight
                if pick <= 0:
                    reward = candidate
                    break
        _roll_once(tw, reward, stuffs, tokens)
    return _payload(stuffs, tokens)


async def use_box_locked(world, player, key, count=1):
    """Open an ordinary box/money bag (item_box or related_box_num). Return False if neither."""
    props, session = player.actor.properties, player.session
    key, item = _owner_item(props, key)
    if not isinstance(item, Mapping):
        return False
    item_no = item.get('No')
    row, reward = _box_row(world.tw, item_no)
    if row is None or (not row.get('item_box') and not row.get('related_box_num')):
        return False
    draft = props.snapshot(View.STORE)
    bag = draft.get(NORMAL_BAG)
    entry = bag.get(key) if isinstance(bag, dict) and type(key) is str else None
    if (not isinstance(entry, Mapping) or key == 'capacity' or key in draft.get(BAG, {})
            or entry.get('No') != item_no):
        await _reply_error(session, BAD_ID, item_no)
        return True
    if type(count) is not int or count <= 0 or count > entry.get('wrap_count', 0):
        await _reply_error(session, BAD_COUNT, item_no)
        return True
    use_related = not row.get('item_box')
    if use_related:
        rewards, weights = _related_boxes(world.tw, row)
        if rewards is None:
            await _reply_error(session, BAD_ITEM, item_no)
            return True
        try:
            payload = _roll_related(world.tw, rewards, weights, count)
        except (TypeError, ValueError):
            await _reply_error(session, BAD_ITEM, item_no)
            return True
    else:
        if reward is None or reward.get('choose_reward_id'):
            await _reply_error(session, BAD_ITEM, item_no)
            return True
        try:
            payload = roll_reward(world.tw, reward, count)
        except (TypeError, ValueError):
            await _reply_error(session, BAD_ITEM, item_no)
            return True
    try:
        _deduct(draft, key, item_no, count)
        apply_reward(world, draft, payload)
    except (FieldError, MailError, TableError) as exc:
        await _reply_error(session, _reward_error(exc), item_no)
        return True

    def apply(state):
        _deduct(state, key, item_no, count)
        apply_reward(world, state, payload)
        return b'use_box'

    receipt = await world.change_locked(player, uuid4().hex, apply)
    await _reply_success(world, player, session, item_no, receipt)
    return True


async def use_choose_locked(world, player, key, count, choose):
    """Open a choose-reward box on a detached draft, then commit the chosen grants."""
    props, session = player.actor.properties, player.session
    key, item = _owner_item(props, key)
    if not isinstance(item, Mapping):
        return await _reply_error(session, BAD_ID, None)
    item_no = item.get('No')
    draft = props.snapshot(View.STORE)
    bag = draft.get(NORMAL_BAG)
    entry = bag.get(key) if isinstance(bag, dict) and type(key) is str else None
    if (not isinstance(entry, Mapping) or key == 'capacity' or key in draft.get(BAG, {})
            or entry.get('No') != item_no):
        return await _reply_error(session, BAD_ID, item_no)
    if type(count) is not int or count <= 0 or count > entry.get('wrap_count', 0):
        return await _reply_error(session, BAD_COUNT, item_no)
    row, reward = _box_row(world.tw, item_no)
    choose_ids = reward.get('choose_reward_id') if isinstance(reward, Mapping) else None
    if (not isinstance(choose_ids, (tuple, list)) or not choose_ids
            or any(type(cid) is not int or cid <= 0 for cid in choose_ids)):
        return await _reply_error(session, BAD_ITEM, item_no)
    children = []
    for cid in choose_ids:
        child = world.tw.rows['rewards'].get(cid)
        if not isinstance(child, Mapping) or child.get('id') != cid:
            return await _reply_error(session, BAD_ITEM, item_no)
        children.append(child)
    if type(choose) is not dict:
        return await _reply_error(session, BAD_INPUT, item_no)
    total = 0
    picks = []
    for index, pick in choose.items():
        if type(index) is not int or not 0 <= index < len(children):
            return await _reply_error(session, BAD_INPUT, item_no)
        if type(pick) is not int or pick <= 0:
            return await _reply_error(session, BAD_INPUT, item_no)
        picks.append((children[index], pick))
        total += pick
    if total != count:
        return await _reply_error(session, BAD_INPUT, item_no)
    try:
        stuffs, tokens = {}, {}
        for child, pick in picks:
            for _ in range(pick):
                _roll_once(world.tw, child, stuffs, tokens)
        payload = _payload(stuffs, tokens)
    except (TypeError, ValueError):
        return await _reply_error(session, BAD_ITEM, item_no)
    try:
        _deduct(draft, key, item_no, count)
        apply_reward(world, draft, payload)
    except (FieldError, MailError, TableError) as exc:
        return await _reply_error(session, _reward_error(exc), item_no)

    def apply(state):
        _deduct(state, key, item_no, count)
        apply_reward(world, state, payload)
        return b'use_choose_reward'

    receipt = await world.change_locked(player, uuid4().hex, apply)
    return await _reply_success(world, player, session, item_no, receipt)


use_choose_reward_locked = use_choose_locked
