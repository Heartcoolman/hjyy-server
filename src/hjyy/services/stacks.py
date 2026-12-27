"""TW stacks. Server slots are one-based, unlike projected item.index."""
from uuid import uuid4

from hjyy.sync import equipment, p10_shenbing as artifact
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.p10_inventory import FORMATION, STACK_TABS
from . import diamonds
from .chapter import instance_key
from .item_routing import SPECIAL_TABS, matches_existing_tab
from .movement import movement_delivery
from .secret_book import SecretBookBag
from .tables import TableError, positive
from .task_items import BAG, NORMAL_BAG, item_entries

# common/consts/stuff_consts.py:7–10,257–270,286–298.
EQUIPMENT, ORDINARY, TASK = 1, 3, 4
USE, CLEAR, WRAP = 1, 6, 14
OK, BAD_COUNT, BAD_TYPE, BAD_INPUT, BAD_ID, BAD_ITEM = 0, 105077, 105093, 105094, 105096, 105097

def _identity(item):
    # No trading transitions. Keep items with different metadata separate.
    # avatar/stuff_base.py:14 defines bind=0 when absent.
    return {k: v for k, v in item.items()
            if k not in ('index', 'wrap_count', 'ts_got') and not (k == 'bind' and v == 0)}


def _signature(value):
    # Appraisals and inlaid gems have nested metadata. Never hash a raw map
    # or drop fields merely because they are unhashable.
    if isinstance(value, dict):
        return frozenset((k, _signature(v)) for k, v in value.items())
    if isinstance(value, list):
        return tuple(_signature(v) for v in value)
    return value


_SPECIAL = (artifact.BAG, artifact.DIAMONDS, FORMATION)


def _materials(bag):
    return sorted(artifact.entries(bag), key=lambda pair: pair[1]['index'])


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
        signature = _signature(_identity(stack))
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
    capacity = max(state.get(root, {}).get('capacity', 0)
                   for root in (NORMAL_BAG, diamonds.BAG, *_SPECIAL))
    if type(ids) is not list or not 2 <= len(ids) <= capacity:
        return BAD_COUNT
    keys = {instance_key(raw) for raw in ids}
    roots = (NORMAL_BAG, diamonds.BAG, BAG, equipment.BAG, equipment.WORN, *_SPECIAL)
    found = [name for name in roots if keys & state.get(name, {}).keys()]
    if None in keys or len(found) != 1 or found[0] not in (NORMAL_BAG, diamonds.BAG, *_SPECIAL):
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
    ordered = _materials if found[0] in _SPECIAL else _ordered
    pairs = [(key, stack) for key, stack in ordered(bag) if stack['No'] == no]
    if keys != {key for key, _ in pairs} or items.limits(no)[0] < 2:
        return BAD_ITEM
    if any(_identity(stack) != _identity(pairs[0][1]) for _, stack in pairs):
        return BAD_ITEM
    _combine(bag, items, pairs)
    return OK


def _compact_special(state, items, kind):
    """TW avatar/stuffs:39–100,499–527. Check the entire tab before moving anything."""
    path, config = SPECIAL_TABS[kind]
    bag, rule = state, CATALOG
    for part in path.split('.'):
        _require(type(bag) is dict, 'invalid_bag')
        bag = bag.get(part, {})
        rule = rule.children.get(part) if rule else None
    _require(type(bag) is dict, 'invalid_bag')
    if rule:
        rule.validate(bag)
        fields = rule.children
    else:
        # Existing detached skill/mold/activity objects only. No new grant,
        # save schema or feature unlock. SelfCreatedSkillBag:27–28 has timers.
        fields = {'capacity'}
        if kind == 394:
            fields.update(('common_cd_ts', 'common_cd_skill_id'))
        _require(all(type(bag[k]) is int for k in fields & bag.keys()), 'invalid_metadata')
    if not bag.keys() - fields:
        return
    cfg = items.data.get('stuff_config', config)
    capacity = bag.get('capacity', cfg['initial_num'])
    _require(positive(capacity) and cfg['initial_num'] <= capacity <= cfg['num_cap']
             and (capacity - cfg['initial_num']) % 5 == 0, 'invalid_capacity')
    slots, totals, groups, order = set(), {}, {}, {}
    for key, item in bag.items():
        if key in fields:
            continue
        _require(type(key) is str and artifact.INSTANCE.fullmatch(key) and type(item) is dict,
                 'invalid_instance')
        no, slot, count = item['No'], item['index'], item['wrap_count']
        _require(positive(slot) and slot <= capacity and slot not in slots and positive(count)
                 and type(item.get('bind', 0)) is int and item.get('bind', 0) in (0, 1)
                 and positive(no) and matches_existing_tab(items.data, kind, no), 'invalid_stack')
        slots.add(slot)
        size, cap = items.limits(no)
        totals[no] = totals.get(no, 0) + count
        _require(count <= size and (cap is None or totals[no] <= cap), 'over_limit')
        row = items.data.get('stuff_items', no)
        order[no] = (row.get('type', 10000), row.get('subtype', 10000), -row.get('star', 1), no)
        # Segments, skills, views and molds have wrap_limit=1. Paid notes
        # have an instance-bound return entitlement (_paid_count).
        identity = key if size == 1 or '_paid_count' in item else _signature(_identity(item))
        groups.setdefault(identity, []).append((key, item))

    # Keep group ties stable by previous slot. Within a group fill the
    # largest stack from the smallest, retaining the same IDs as _wrap_items.
    def group_order(group):
        return order[group[0][1]['No']], min(item['index'] for _, item in group)

    index = 1
    for group in sorted(groups.values(), key=group_order):
        group.sort(key=lambda pair: (-pair[1]['wrap_count'], pair[1]['index']))
        limit = items.limits(group[0][1]['No'])[0]
        low = 0
        while low < len(group) - 1:
            target, (key, source) = group[low][1], group[-1]
            moved = min(limit - target['wrap_count'], source['wrap_count'])
            target['wrap_count'] += moved
            source['wrap_count'] -= moved
            if not source['wrap_count']:
                del bag[key]
                group.pop()
            else:
                low += 1
        for _, item in group:
            item['index'] = index
            index += 1


def compact(state, items, kind):
    """Clean one requested tab. Quest items and equipment only close empty slots."""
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
    if kind == 3147:
        if state.get(FORMATION, {}) == {}:
            return OK
        from .p10_inventory import FormationItems
        formation = FormationItems.load(items.data)
        try:
            formation.validate(state)
        except FieldError:
            return BAD_TYPE
        bag = state[FORMATION]
        _combine(bag, formation, _materials(bag))
        for index, (_, stack) in enumerate(_materials(bag), 1):
            stack['index'] = index
        return OK
    if kind in (3167, 3168):
        # stuff_consts.get_bag_name_by_type:785. Only object IDs are items.
        root = artifact.BAG if kind == 3167 else artifact.DIAMONDS
        bag = state.get(root, {})
        if type(bag) is not dict:
            return BAD_TYPE
        if bag:
            from . import p10_shenbing
            rule = (artifact.ROOTS[root] if root == artifact.BAG else
                    artifact.extend_diamonds(artifact.p8_r3.DRAGON_DIAMOND_STUFFS))
            try:
                rule.validate(bag)
                if any(p10_shenbing.bag_for(items.data, v['No']) != root
                       for _, v in artifact.entries(bag)):
                    return BAD_TYPE
                _combine(bag, items, _materials(bag))
                for index, (_, item) in enumerate(_materials(bag), start=1):
                    item['index'] = index
            except (KeyError, TypeError, ValueError):
                return BAD_TYPE
        return OK
    if kind in STACK_TABS:
        from .item_routing import _Tab
        root, config = STACK_TABS[kind]
        if not state.get(root):
            return OK
        tab = _Tab(items.data, root, config)
        try:
            tab.validate(state)
        except (FieldError, TableError):
            return BAD_TYPE
        bag = state[root]
        _combine(bag, tab, _ordered(bag))
        for index, (_, stack) in enumerate(_ordered(bag), 1):
            stack['index'] = index
        return OK
    if kind in SPECIAL_TABS:
        try:
            _compact_special(state, items, kind)
        except (KeyError, TypeError, ValueError):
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
