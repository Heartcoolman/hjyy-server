"""Owner-only local grants using the TW tables. See docs/tw_view_contract.md."""
from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar
from uuid import uuid4

from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.snapshot import BAG_METADATA
from .tables import TableError, positive

BAG = 'task_stuffs_data'
NORMAL_BAG = 'normal_stuffs_data'
_NON_ITEMS = BAG_METADATA | {'count', 'has_sync_to_homeworld'}


def item_entries(bag):
    """Skip named bag properties, including the owner-only recycle preferences."""
    return ((key, value) for key, value in bag.items() if key not in _NON_ITEMS)


@dataclass(frozen=True, slots=True)
class _Items:
    data: object
    slots: int
    max_slots: int
    bag: ClassVar[str]
    table: ClassVar[str]
    config: ClassVar[int]

    @classmethod
    def load(cls, data):
        row = data.get('stuff_config', cls.config)
        if (not isinstance(row, Mapping) or not positive(row.get('no'))
                or row['no'] != cls.config or not positive(row.get('initial_num'))
                or ('num_cap' in row and (not positive(row['num_cap'])
                                           or row['initial_num'] > row['num_cap']))):
            raise TableError('stuff_config', cls.config, reason='invalid_capacity')
        # The initial capacity is the base slot count; stuff_config may cap expansion.
        return cls(data, row['initial_num'], row.get('num_cap', row['initial_num']))

    def _template(self, number):
        if not positive(number):
            raise TableError(self.table, reason='invalid_number')
        row = self.data.get(self.table, number)
        if (not isinstance(row, Mapping) or not positive(row.get('no')) or row['no'] != number
                # common/container/item.py:47 Item.wrap_limit defaults to one.
                or not positive(row.get('wraplimit', 1 if self.table == 'stuff_items' else None))
                or any(k in row and not positive(row[k])
                       for k in ('carry_max_num', 'cycle_max_num'))):
            raise TableError(self.table, number, reason='incomplete_item')
        return row

    def limits(self, number):
        """Per-stack and optional current holding limits. Neither is a cycle counter."""
        row = self._template(number)
        return row.get('wraplimit', 1), row.get('carry_max_num')

    def initialize(self, state):
        """Add capacity to a new or legacy bag without replacing existing instances."""
        if type(state) is not dict:
            raise FieldError((self.bag,), 'invalid_bag')
        self.validate(state)
        state.setdefault(self.bag, {}).setdefault('capacity', self.slots)

    def _rule(self):
        return CATALOG.children[self.bag]

    def _entries(self, bag):
        # Only typed tabs such as MentorStuffs declare migration flags.
        fields = self._rule().children
        return ((key, value) for key, value in item_entries(bag) if key not in fields)

    def validate(self, state):
        if not isinstance(state, Mapping):
            raise FieldError((self.bag,), 'invalid_bag')
        bag = state.get(self.bag, {})
        if type(bag) is not dict:
            raise FieldError((self.bag,), 'invalid_bag')
        capacity = bag.get('capacity', self.slots)
        if (type(capacity) is not int or not self.slots <= capacity <= self.max_slots
                or (capacity - self.slots) % 5 != 0):
            raise FieldError((self.bag, 'capacity'), 'invalid_capacity')
        entries = dict(self._entries(bag))
        if len(entries) > capacity:
            raise FieldError((self.bag,), 'invalid_bag')
        try:
            self._rule().validate(bag)
        except ValueError:
            raise FieldError((self.bag,), 'invalid_item') from None
        slots, totals = set(), {}
        for iid, item in entries.items():
            if (type(iid) is not str or len(iid) != 24
                    or any(c not in '0123456789abcdef' for c in iid)
                    or not positive(item.get('No'))):
                raise FieldError((self.bag,), 'invalid_item')
            number = item['No']
            size, cap = self.limits(number)
            count, index = item.get('wrap_count'), item.get('index')
            if (item.get('bind', 0) not in (0, 1) or not positive(index) or index > capacity or index in slots
                    or not positive(count) or count > size):
                raise FieldError((self.bag,), 'invalid_stack')
            slots.add(index)
            totals[number] = totals.get(number, 0) + count
            if cap is not None and totals[number] > cap:
                raise FieldError((self.bag,), 'over_limit')

    def grant(self, state, number, amount, *, bind=0):
        """Apply one local grant to a detached character state, or leave it untouched."""
        if (type(state) is not dict or not positive(number) or not positive(amount)
                or type(bind) is not int or bind not in (0, 1)):
            raise FieldError((self.bag,), 'invalid_grant')
        row = self._template(number)
        size, cap = row.get('wraplimit', 1), row.get('carry_max_num')
        # No verified cycle epoch or reset schedule. Constrain a single local
        # grant only. This path cannot be used as a task reward entitlement.
        if 'cycle_max_num' in row and amount > row['cycle_max_num']:
            raise FieldError((self.bag,), 'over_limit')
        self.validate(state)
        original = state.get(self.bag, {})
        capacity = original.get('capacity', self.slots)
        bag = {iid: item.copy() for iid, item in self._entries(original)}
        existing = [item for item in bag.values() if item['No'] == number]
        if cap is not None and sum(item['wrap_count'] for item in existing) + amount > cap:
            raise FieldError((self.bag,), 'over_limit')
        for stack in sorted(existing, key=lambda item: item['index']):
            # avatar/stuff_base.py:29 checks bind and lock. A plain grant
            # cannot inherit item-specific appraisal, timers or other details.
            if (stack.get('bind', 0) != bind or stack.keys() - {
                    'No', 'wrap_count', 'index', 'bind', 'ts_got', 'remain_use_times'}
                    or stack.get('remain_use_times')):
                continue
            extra = min(size - stack['wrap_count'], amount)
            stack['wrap_count'] += extra
            amount -= extra
            if not amount:
                break
        if amount > (capacity - len(bag)) * size:
            raise FieldError((self.bag,), 'bag_full')
        used = {item['index'] for item in bag.values()}
        # These keys and one-based slot numbers belong only to the local lab.
        for index in range(1, capacity + 1):
            if not amount:
                break
            if index in used:
                continue
            iid = uuid4().hex[:24]
            if iid in bag:
                raise FieldError((self.bag,), 'instance_conflict')
            count = min(amount, size)
            bag[iid] = dict(No=number, wrap_count=count, index=index)
            if bind:
                bag[iid]['bind'] = bind
            if self.bag == BAG:
                bag[iid]['remain_use_times'] = 0
            amount -= count
        if 'capacity' in original:
            bag = original | bag
        self.validate({self.bag: bag})
        state[self.bag] = bag


class TaskItems(_Items):
    __slots__ = ()
    bag = BAG
    table = 'task_stuffs'
    config = 3


class NormalItems(_Items):
    __slots__ = ()
    bag = NORMAL_BAG
    table = 'stuff_items'
    config = 2

    def grant(self, state, number, amount, *, bind=0):
        # All generic TW callers (quests, drops, shops, GM and rewards) enter here.
        from . import item_routing
        if (type(state) is not dict or not positive(number) or not positive(amount)
                or type(bind) is not int or bind not in (0, 1)):
            raise FieldError((self.bag,), 'invalid_grant')
        if number >= 10_000_000:
            from .day_play import split_bound
            number, bind = split_bound(number, self.data)
        item_routing.grant(self, state, number, amount, bind)
