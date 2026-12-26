"""TW stacks. Server slots are one-based, unlike projected item.index."""
from uuid import uuid4

from hjyy.sync import equipment
from hjyy.sync.live import CATALOG, FieldError
from . import diamonds
from .chapter import instance_key
from .movement import movement_delivery
from .secret_book import SecretBookBag
from .tables import TableError, positive
from .task_items import BAG, NORMAL_BAG, item_entries

# common/consts/stuff_consts.py:7–10,257–270,286–298.
EQUIPMENT, ORDINARY, TASK = 1, 3, 4
USE, CLEAR, WRAP = 1, 6, 14
OK, BAD_COUNT, BAD_TYPE, BAD_INPUT, BAD_ID, BAD_ITEM = 0, 105077, 105093, 105094, 105096, 105097

# BagMain.__init__:203–257 and _clean_up_bag:374–385 include the following
# tabs even with no entries. stuff_consts.py:7–55,636–676,785–860 maps each
# to a separate bag. Never redirect a request for an empty tab to normal items.
_EXTRA_TABS = {
    3167: 'shenbing_stuffs_data', 3168: 'dragon_diamond_stuffs_data',
    3190: 'canbing_stuffs_data', 3192: 'mold_stuffs_data',
    341: 'identity_stuffs_data', -1: 'homeworld_stuffs_data', 3102: 'activity_stuffs_data',
    384: 'offline_work_stuffs_data', 3130: 'hj_stuffs_data', 375: 'mentor_stuffs_data',
    3118: 'saodang_fuben_stuffs_data', 32: 'secret_book_stuffs_data',
    3158: 'elite_chef_stuffs_data', 3129: 'pet_stuffs_data', 3140: 'npc_token_stuffs_data',
    3171: 'zongmen_stuffs_data', 3191: 'tianyan_stuffs_data', 3147: 'zhenfa_stuffs_data',
    392: 'wuji_stuffs_data', 389: 'created_skill_seg_bag', 394: 'skills.self_created_skills',
    301616: 'scs_view_stuffs_data', 390: 'dzp_stuffs_data', 3112: 'cantie_stuffs_data',
    3113: 'xinde_stuffs_data', 3154: 'renwuzhi_stuffs_data', 3103: 'jingmai_stuffs_data',
}


def _identity(item):
    # No trading transitions. Keep items with different metadata separate.
    return {k: v for k, v in item.items() if k not in ('index', 'wrap_count', 'ts_got')}


def _require(condition, reason):
    if not condition:
        raise FieldError((NORMAL_BAG,), reason)


def relocate(state, items, source, target, *, split=None, merge=False):
    """Operator-only move/swap, exact split or complete merge; no guessed client RPC."""
    items.validate(state)
    bag = state[NORMAL_BAG]
    slots = {item['index']: key for key, item in item_entries(bag)}
    _require(positive(source) and positive(target) and source in slots
             and target <= bag['capacity'] and source != target, 'invalid_slot')
    key = slots[source]
    src, dest = bag[key], bag.get(slots.get(target))
    if split is not None:
        _require(not merge and dest is None, 'occupied_slot')
        _require(positive(split) and split < src['wrap_count'], 'invalid_quantity')
        new = uuid4().hex[:24]
        _require(not any(new in state.get(name, {}) for name in (
            NORMAL_BAG, BAG, diamonds.BAG, equipment.BAG, equipment.WORN)), 'instance_conflict')
        bag[new] = dict(src, index=target, wrap_count=split)
        src['wrap_count'] -= split
    elif merge:
        _require(dest and _identity(src) == _identity(dest), 'incompatible_stack')
        total = src['wrap_count'] + dest['wrap_count']
        _require(total <= items.limits(src['No'])[0], 'over_limit')
        dest['wrap_count'] = total
        del bag[key]
    else:
        if dest:
            dest['index'] = source
        src['index'] = target


async def move_and_refresh(world, player, operation, change):
    """Commit a console move or swap before asking the owner to reread the grid."""
    async with player.lock:
        before = player.actor.properties.revision
        receipt = await world.change_locked(player, operation, change)
        if receipt.revision > before and not player.pending:
            # StuffService:147,174 drops key='index'. BagMain:1104,1458 reloads
            # the active grid in index order on CLEAR success. Reuse that display
            # notification only. compact() would undo gaps and merge split stacks.
            async with movement_delivery(player.session):
                await world.flush_owner(player)
                await player.session.reply('rpc_stuff_operation_back', CLEAR, OK, {'stuff_type': ORDINARY})
        return receipt


def _ordered(bag):
    return sorted(item_entries(bag), key=lambda pair: pair[1]['index'])


def _combine(bag, items, pairs):
    # Keep the lowest slot's instance ID and fill up to each template's limit.
    open_stacks = {}
    for key, stack in pairs:
        no = stack['No']
        size = items.limits(no)[0]
        if size == 1:
            continue
        signature = tuple(sorted(_identity(stack).items()))
        target = open_stacks.get(signature)
        if target is not None:
            moved = min(size - target['wrap_count'], stack['wrap_count'])
            target['wrap_count'] += moved
            stack['wrap_count'] -= moved
            if target['wrap_count'] == size:
                del open_stacks[signature]
            if not stack['wrap_count']:
                del bag[key]
                continue
        if stack['wrap_count'] < size:
            open_stacks[signature] = stack


def organize(state, items, ids):
    """StuffService.force_wrap_stuff:1468 sends all owned IDs for one number."""
    capacity = max(state[NORMAL_BAG]['capacity'], state.get(diamonds.BAG, {}).get('capacity', 0))
    if type(ids) is not list or not 2 <= len(ids) <= capacity:
        return BAD_COUNT
    keys = {instance_key(raw) for raw in ids}
    roots = (NORMAL_BAG, diamonds.BAG, BAG, equipment.BAG, equipment.WORN)
    found = [name for name in roots if keys & state.get(name, {}).keys()]
    if None in keys or len(found) != 1 or found[0] not in (NORMAL_BAG, diamonds.BAG):
        return BAD_ID
    bag = state[found[0]]
    if not keys <= bag.keys():
        return BAD_ID
    if len(ids) > bag['capacity']:
        return BAD_COUNT
    if len(keys) != len(ids):
        return BAD_INPUT
    if found[0] == diamonds.BAG:
        items = diamonds.DiamondItems.load(items.data)
    no = bag[next(iter(keys))]['No']
    pairs = [(key, stack) for key, stack in _ordered(bag) if stack['No'] == no]
    if keys != {key for key, _ in pairs} or items.limits(no)[0] < 2:
        return BAD_ITEM
    if any(_identity(stack) != _identity(pairs[0][1]) for _, stack in pairs):
        return BAD_ITEM
    _combine(bag, items, pairs)
    return OK


def compact(state, items, kind):
    """Preserve relative order. Quest items and equipment only close empty slots."""
    if type(kind) is not int:
        return BAD_TYPE
    if kind == 32:
        bag = state.get('secret_book_stuffs_data', {})
        if type(bag) is not dict:
            return BAD_TYPE
        if not bag.keys() - {'capacity'}:
            return OK
        try:
            secret = SecretBookBag.load(items.data)
            secret.validate(state)
        except (FieldError, TableError):
            return BAD_TYPE
        _combine(bag, secret, _ordered(bag))
        for index, (_, item) in enumerate(_ordered(bag), start=1):
            item['index'] = index
        return OK
    if kind in _EXTRA_TABS:
        extra = state
        rule = CATALOG
        for key in _EXTRA_TABS[kind].split('.'):
            if type(extra) is not dict:
                return BAD_TYPE
            extra = extra.get(key, {})
            rule = rule.children.get(key) if rule is not None else None
        # TW StuffsBagBase/derived bags also contain initialization flags and
        # counters. Declared metadata alone is an empty tab, not an item.
        fields = set(rule.children) if rule is not None else {'capacity'}
        if type(extra) is not dict or extra.keys() - fields:
            return BAD_TYPE
        if rule is not None:
            try:
                rule.validate(extra)
            except ValueError:
                return BAD_TYPE
        return OK
    if kind == diamonds.KIND:
        bag = state.get(diamonds.BAG, {})
        if type(bag) is dict and not bag.keys() - {'capacity'}:
            return OK
        items = diamonds.DiamondItems.load(items.data)
        try:
            items.validate_inventory(state)
        except (FieldError, TableError):
            return BAD_TYPE
    else:
        if kind not in (ORDINARY, EQUIPMENT, TASK):
            return BAD_TYPE
        bag = state[{ORDINARY: NORMAL_BAG, EQUIPMENT: equipment.BAG, TASK: BAG}[kind]]
    if kind in (ORDINARY, diamonds.KIND):
        _combine(bag, items, _ordered(bag))
    for index, (_, item) in enumerate(_ordered(bag), start=int(kind != EQUIPMENT)):
        item['index'] = index
    return OK
