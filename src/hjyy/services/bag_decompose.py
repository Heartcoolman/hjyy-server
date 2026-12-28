"""TW 63.1.1.79 equipment and ordinary-stuff decompose. server-only draft.

Client evidence:
- stuff_service.decompose_stuff(ID, num=1, idx=0) sends rpc_decompose_stuff;
  decompose_multi_stuffs(IDs, counts=None) sends rpc_decompose_multi_stuffs.
- stuff_service.can_decompose_and_btn_show:1373: decompose_needbangding needs
  bind == 1; every decompose_needclothunlock view needs has_views == -1.
- equips.decompose is one rewards id, stuff_items.decompose a tuple of them.
- stuff_consts: ACTION_DECOMPOSE_STUFF=4, ACTION_DECOMPOSE_MULTI_STUFFS=18,
  E_ERROR_CANNOT_DECOMPOSE=105108.
check_shenchu_stuff_can_decompose compares stuff_add_ts, which no equipment or
ordinary stack records here, so that gate cannot block.
"""
from collections import Counter
from collections.abc import Callable
from typing import NamedTuple

from hjyy.sync.live import FieldError
from . import equipment
from .chapter import instance_key
from .consumables import roll_reward
from .bag_disposal import grant_reward
from .mail import MailError
from .stacks import BAD_COUNT, BAD_ID, BAD_INPUT, BAD_ITEM, OK
from .tables import TableError
from .task_items import BAG, NORMAL_BAG

FULL = 30
CANNOT_DECOMPOSE = 105108
SINGLE, MULTI = 4, 18
# Grantable reward fields and row metadata. A row with any other value
# (gamescore, blackcoin, choose_reward_id, ...) has no grant path yet.
_SUPPORTED = frozenset((
    'id', 'is_random', 'skip', 'source_no', 'performance_type', 'paomadeng_no',
    'paomadeng_stuff_no', 'fixed_stuff', 'random_stuff_list', 'gold', 'silver'))


class Result(NamedTuple):
    err: int
    item_no: int | None = None
    returned: dict = {}
    gap: str | None = None
    # Replays the same deduction and rolled grant inside the transaction.
    commit: Callable | None = None


class _Refused(Exception):
    def __init__(self, err, item_no=None, gap=None):
        self.result = Result(err, item_no, gap=gap)


def _check_equipment(item):
    # Equip:40, text_msg[112360]. The template's fixed decompose reward
    # does not describe any instance refunds. Reject before rolling anything.
    # A closed (-1) or opened but empty (0) jade socket holds no jade.
    number = item['No']
    if (item.get('diamond_info') or item.get('_diamond_bind')
            or item.get('mingzhui_slot', -1) not in (-1, 0)):
        raise _Refused(105082, number, 'socketed_equipment')  # 该装备无法分解
    if item.get('power') or item.get('enhance_level'):
        raise _Refused(112189, number)  # transfer enhancement first
    if any(item.get(k) for k in ('refine_info', 'refine_info_new', 'refine_info_cand',
                                  'refine_info_new_cand')):
        raise _Refused(112190, number)
    if item.get('passive_skill', -1) > 0 or item.get('own_skills') or item.get('add_skill'):
        raise _Refused(112191, number)
    if item.get('stage', 1) > 1 or any(item.get(k) for k in (
            'purify_level', 'purify_enhance_level', 'refine_enhance_level',
            'refine_enhance_failed_cnt', 'REBUILD_BASE_ATTR', 'kezi')):
        raise _Refused(105082, number, 'equipment_refund_unverified')


def _source(tw, state, raw_id, count):
    key = instance_key(raw_id)
    if key is None:
        raise _Refused(BAD_ID)
    if key in state.get(equipment.WORN, {}) or key in state.get(BAG, {}):
        raise _Refused(CANNOT_DECOMPOSE)
    for root, table in ((equipment.BAG, 'equips'), (NORMAL_BAG, 'stuff_items')):
        item = state.get(root, {}).get(key)
        if item is not None:
            if item.get('is_piled'):
                raise _Refused(CANNOT_DECOMPOSE, item['No'])
            break
    else:
        raise _Refused(BAD_ID)
    number = item['No']
    if root == equipment.BAG:
        _check_equipment(item)
    template = tw.rows[table].get(number)
    if template is None:
        raise _Refused(BAD_ITEM, number)
    rewards = template.get('decompose')
    if type(rewards) is int:
        rewards = (rewards,)
    owned = state.get('equip_views', {}).get('has_views', {})
    if (not rewards
            or template.get('decompose_needbangding') and item.get('bind') != 1
            or any(owned.get(view) != -1
                   for view in template.get('decompose_needclothunlock') or ())):
        raise _Refused(CANNOT_DECOMPOSE, number)
    held = 1 if root == equipment.BAG else item['wrap_count']
    if count is None:
        count = held
    if type(count) is not int or not 0 < count <= held:
        raise _Refused(BAD_COUNT, number)
    rows = []
    for reward_id in rewards:
        row = tw.rows['rewards'].get(reward_id)
        if row is None:
            raise _Refused(CANNOT_DECOMPOSE, number, 'missing_reward')
        if any(value and field not in _SUPPORTED for field, value in row.items()):
            raise _Refused(CANNOT_DECOMPOSE, number, 'unsupported_reward')
        rows.append(row)
    return root, key, number, count, rows


def _roll(tw, sources):
    totals = {'stuffs': Counter(), 'tokens': Counter()}
    for _, _, number, count, rows in sources:
        payloads = [roll_reward(tw, row, count) for row in rows]
        # Never destroy an item whose rewards resolve to nothing.
        if not any(payloads):
            raise _Refused(CANNOT_DECOMPOSE, number, 'empty_reward')
        for payload in payloads:
            for kind, total in totals.items():
                total.update(dict(payload.get(kind, ())))
    return {kind: sorted(total.items()) for kind, total in totals.items()}


def _apply(world, state, sources, payload):
    for root, key, _, count, _ in sources:
        if root == NORMAL_BAG and state[root][key]['wrap_count'] > count:
            state[root][key]['wrap_count'] -= count
        else:
            del state[root][key]
    grant_reward(world, state, payload)


def _decompose(world, state, requests):
    keys = [key for key in (instance_key(raw_id) for raw_id, _ in requests) if key]
    if len(keys) != len(set(keys)):
        return Result(BAD_INPUT)
    item_no = None
    try:
        sources = [_source(world.tw, state, raw_id, count) for raw_id, count in requests]
        item_no = sources[0][2]
        payload = _roll(world.tw, sources)
        _apply(world, state, sources, payload)
    except _Refused as refused:
        return refused.result
    except FieldError as exc:
        if exc.reason in ('bag_full', 'over_limit'):
            return Result(FULL, item_no)
        return Result(CANNOT_DECOMPOSE, item_no, gap=exc.reason)
    except (MailError, TableError):
        return Result(CANNOT_DECOMPOSE, item_no, gap='ungrantable_reward')
    returned = {number: count for number, count in payload['stuffs']
                if number in world.tw.rows['stuff_items']}
    return Result(OK, item_no, returned,
                  commit=lambda live: _apply(world, live, sources, payload))


def decompose_one(world, state, raw_id, count):
    """Edit detached `state`; discard it unless the result is OK."""
    if type(count) is not int:
        return Result(BAD_COUNT)
    return _decompose(world, state, [(raw_id, count)])


def decompose_many(world, state, raw_ids, counts=None):
    """All or nothing. Without counts each equip is 1 and each stack is whole."""
    if type(raw_ids) is not list or not raw_ids:
        return Result(BAD_INPUT)
    if counts is None:
        counts = [None] * len(raw_ids)
    elif (type(counts) is not list or len(counts) != len(raw_ids)
          or any(type(count) is not int for count in counts)):
        return Result(BAD_COUNT)
    return _decompose(world, state, list(zip(raw_ids, counts)))
