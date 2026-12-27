"""TW 63.1.1.79 catalog grants. See docs/playtest_r4.md."""
from copy import deepcopy

from hjyy.sync.live import FieldError
from hjyy.sync.p10_inventory import STACK_TABS
from .tables import TableError
from .task_items import BAG, NORMAL_BAG, NormalItems, _Items, item_entries

# stuff_consts.get_bag_name_by_type:785–860 and stuff_config[config].
# Only these tabs have both a persistent item schema and an owner projection.
_SECRET = 'secret_book_stuffs_data'
# Nested skill objects, rolled artifacts and combat-only items have no
# generic stack schema. Never turn them into ordinary inventory on grant.
_NON_STACK = {389: 'created_skill_seg_bag', 394: 'skills.self_created_skills',
              301616: 'scs_view_stuffs_data',
              3192: 'mold_stuffs_data', 3181: 'bw_battle_stuffs_data',
              3100: 'skill_stuffs_data'}
_ROUTES = {
    **STACK_TABS,
    32: (_SECRET, 5), 303: ('diamond_stuffs_data', 6),
    3103: ('jingmai_stuffs_data', 31), 3171: ('zongmen_stuffs_data', 32),
    3147: ('zhenfa_stuffs_data', 23), 3113: ('xinde_stuffs_data', 17),
    341: ('identity_stuffs_data', 27), 3158: ('elite_chef_stuffs_data', 28),
    384: ('offline_work_stuffs_data', 18),
    375: ('mentor_stuffs_data', 24), 3167: ('shenbing_stuffs_data', 29),
    3168: ('dragon_diamond_stuffs_data', 30),
}
GRANT_BAGS = (NORMAL_BAG, BAG, *(root for root, _ in _ROUTES.values()))

# Cleanup can inspect an existing instance without authorizing its creation.
# stuff_consts:991-995,1018. BAG_CONF_SCS_VIEW is 10 (not the row named 摹印).
# These five paths have no live checkpoint rule in this branch.
EXISTING_TABS = {
    **{kind: (_NON_STACK[kind], config) for kind, config in
       ((389, 9), (394, 10), (301616, 10), (3192, 36))},
    3102: ('activity_stuffs_data', 12),
}
SPECIAL_TABS = {**{kind: _ROUTES[kind] for kind in (341, 375, 384, 3103, 3113, 3158, 3171)},
                **EXISTING_TABS}


def matches_existing_tab(tw, kind, number):
    if kind == 3102:
        # ActivityStuffs:1003 -> stuff_config[12].item_subtype. These rows
        # still say type 3 in stuff_item_no_to_type. Do not migrate them.
        row = tw.get('stuff_items', number)
        return (row.get('type') == 3 and row.get('subtype') in tw.get('stuff_config', 12)['item_subtype']
                and destination(tw, number) == NORMAL_BAG)
    return destination(tw, number) == SPECIAL_TABS[kind][0]


def is_secret(row):
    return row.get('type') == 32 and row.get('subtype') in (20, 21)


def destination(tw, no, *, collect=False):
    """Input is an unbound template number. Toy collection is a separate operation."""
    if collect:
        if not tw.get('toy_items', no).get('toy_type'):
            raise TableError('toy_items', no, reason='not_collectible')
        return 'toy_stuffs_data'
    if no in tw.rows.get('task_stuffs', {}):
        return BAG
    row = tw.get('stuff_items', no)
    if is_secret(row):
        return _SECRET
    route = tw.rows.get('stuff_item_no_to_type', {}).get(no, {})
    kind = route.get('stuff_type')
    if kind in _NON_STACK:
        return _NON_STACK[kind]
    if kind == 32 or kind not in _ROUTES:
        return NORMAL_BAG
    if route.get('stuff_no') != no:
        raise TableError('stuff_item_no_to_type', no, reason='invalid_route')
    return _ROUTES[kind][0]


class _Tab(_Items):
    """Simple StuffBase tabs with no additional item generation rules."""
    __slots__ = ('bag', 'config')
    table = 'stuff_items'

    def __init__(self, tw, root, config):
        object.__setattr__(self, 'bag', root)
        object.__setattr__(self, 'config', config)
        row = tw.get('stuff_config', config)
        super().__init__(tw, row['initial_num'], row.get('num_cap', row['initial_num']))

    def _template(self, number):
        row = super()._template(number)
        if destination(self.data, number) != self.bag:
            raise TableError(self.table, number, reason='wrong_bag')
        return row


def grant(normal, state, no, count, bind):
    """Each writer replaces just its own bag on success, even on a shallow draft."""
    from . import diamonds, jingmai, secret_book
    from .task_items import TaskItems
    tw = normal.data
    root = destination(tw, no)
    if root == NORMAL_BAG:
        return _Items.grant(normal, state, no, count, bind=bind)
    if root not in GRANT_BAGS:
        raise TableError('stuff_item_no_to_type', no, reason='unsupported_bag')
    trial = state.copy()
    if root in ('shenbing_stuffs_data', 'dragon_diamond_stuffs_data'):
        from . import p10_shenbing
        trial[root] = deepcopy(state.get(root, {}))
        kind = tw.get('stuff_item_no_to_type', no)['stuff_type']
        trial[root].setdefault('capacity', tw.get('stuff_config', _ROUTES[kind][1])['initial_num'])
        try:
            p10_shenbing.grant(trial, tw, no, count, bind=bind)
        except p10_shenbing.Refused as exc:
            reason = 'bag_full' if exc.code in p10_shenbing.FULL.values() else 'invalid_grant'
            raise FieldError((root,), reason) from None
    else:
        cls = {BAG: TaskItems, _SECRET: secret_book.SecretBookBag, diamonds.BAG: diamonds.DiamondItems,
               jingmai.BAG: jingmai.JingmaiBag}.get(root)
        if root == 'zhenfa_stuffs_data':
            from .p10_inventory import FormationItems
            cls = FormationItems
        if cls:
            items = cls.load(tw)
        else:
            kind = tw.get('stuff_item_no_to_type', no)['stuff_type']
            items = _Tab(tw, root, _ROUTES[kind][1])
        bag = trial[root] = state.get(root, {}).copy()
        if root == 'mentor_stuffs_data' and bag.get('capacity') == 0:
            bag['capacity'] = items.slots
        bag.setdefault('capacity', items.slots)
        items.grant(trial, no, count, bind=bind)
    state[root] = trial[root]


def restore_tabs(state, tw):
    """Move old plain stacks atomically without losing ids, binding or quantities."""
    normal = state[NORMAL_BAG].copy()
    tabs = {}
    routes = tw.rows['stuff_item_no_to_type']
    for key, item in sorted(item_entries(normal), key=lambda pair: pair[1]['index']):
        kind = routes.get(item['No'], {}).get('stuff_type')
        if kind not in STACK_TABS:
            continue
        root, config = STACK_TABS[kind]
        if root not in tabs:
            bag = state.get(root, {}).copy()
            tabs[root] = bag
            bag.setdefault('capacity', tw.get('stuff_config', config)['initial_num'])
        bag = tabs[root]
        if key in bag:
            raise FieldError((root,), 'instance_conflict')
        used = {entry['index'] for _, entry in item_entries(bag)}
        slot = next((n for n in range(1, bag['capacity'] + 1) if n not in used), None)
        if slot is None:
            # Same five-slot legacy repair as SecretBookBag. Enforce num_cap
            # before exposing any mutation to the caller.
            slot = bag['capacity'] + 1
            bag['capacity'] += 5
        bag[key] = dict(normal.pop(key), index=slot)
    for root, config in STACK_TABS.values():
        if root in tabs or root in state:
            _Tab(tw, root, config).validate(tabs if root in tabs else state)
    if tabs:
        state.update(tabs)
        state[NORMAL_BAG] = normal
    return bool(tabs)


def grant_stacks(state, tw, stacks, *, bind, recycle=False):
    """Route (template, quantity) pairs together on the caller's transaction draft."""
    if recycle:
        from .bag_disposal import recycling
        with recycling(state, tw) as draft:
            return grant_stacks(draft, tw, stacks, bind=bind)
    catalog = NormalItems.load(tw)
    trial = state.copy()
    for no, count in stacks:
        catalog.grant(trial, no, count, bind=bind)
    # grant replaces its destination without mutating the previous bag.
    for root in GRANT_BAGS:
        if root in trial and trial[root] is not state.get(root):
            state[root] = trial[root]


def apply_stacks(state, draft):
    """Shop preflights use STORE, which omits transient fields such as ts_got."""
    for root in GRANT_BAGS:
        if root not in draft:
            continue
        new = draft[root]
        if root not in state:
            state[root] = new
            continue
        old = state[root]
        for key in old.keys() - new.keys():
            if isinstance(old[key], dict) and 'wrap_count' in old[key]:
                del old[key]
        for key, entry in new.items():
            if key not in old or key == 'capacity':
                old[key] = entry
            elif isinstance(entry, dict) and 'wrap_count' in entry:
                old[key]['wrap_count'] = entry['wrap_count']


def consume_material(state, tw, number, amount):
    """Accept legacy normal stacks and current typed stacks, bound first."""
    stacks = []
    for root in dict.fromkeys((destination(tw, number), NORMAL_BAG)):
        bag = state.get(root, {})
        stacks.extend((bag, key, item) for key, item in item_entries(bag)
                      if isinstance(item, dict) and item.get('No') == number)
    if sum(item['wrap_count'] for _, _, item in stacks) < amount:
        return False
    for bag, key, item in sorted(stacks, key=lambda v: (-v[2].get('bind', 0), v[2]['index'])):
        spent = min(amount, item['wrap_count'])
        amount -= spent
        item['wrap_count'] -= spent
        if not item['wrap_count']:
            del bag[key]
        if not amount:
            break
    return True
