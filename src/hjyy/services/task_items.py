"""Local test grants for rows that actually belong to the task item table."""
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import uuid4

from hjyy.sync.live import FieldError
from .tables import TableError, positive

BAG = 'task_stuffs_data'


@dataclass(frozen=True, slots=True)
class TaskItems:
    data: object
    slots: int

    @classmethod
    def load(cls, data):
        row = data.get('bag_rule', 3)
        if (not isinstance(row, Mapping) or not positive(row.get('initial_num'))
                or not positive(row.get('num_cap')) or not row['initial_num'] <= row['num_cap'] <= 1000):
            raise TableError('bag_rule', 3, reason='invalid_capacity')
        # bag_rule.initial_num is the trial capacity, not a production entitlement.
        return cls(data, row['initial_num'])

    def limits(self, number):
        row = self.data.get('task_stuffs', number)
        fields = ('wraplimit', 'carry_max_num', 'cycle_max_num')
        if not isinstance(row, Mapping) or not all(positive(row.get(k)) for k in fields):
            raise TableError('task_stuffs', number, reason='incomplete_item')
        # No reset schedule is known. Until one is verified we never reset
        # the cycle counter, and there is no task item consumption endpoint.
        return row['wraplimit'], min(row['carry_max_num'], row['cycle_max_num'])

    def validate(self, state):
        bag = state.get(BAG, {})
        slots, totals = set(), {}
        for iid, item in bag.items():
            if (type(iid) is not str or len(iid) != 24
                    or any(c not in '0123456789abcdef' for c in iid)
                    or not isinstance(item, dict) or not positive(item.get('No'))):
                raise FieldError((BAG,), 'invalid_item')
            number = item['No']
            size, cap = self.limits(number)
            count, index = item.get('wrap_count'), item.get('index')
            if (not positive(index) or index > self.slots or index in slots
                    or not positive(count) or count > size):
                raise FieldError((BAG,), 'invalid_stack')
            slots.add(index)
            totals[number] = totals.get(number, 0) + count
            if totals[number] > cap:
                raise FieldError((BAG,), 'over_limit')

    def grant(self, state, number, amount):
        if not positive(number) or not positive(amount):
            raise FieldError((BAG,), 'invalid_grant')
        size, cap = self.limits(number)
        self.validate(state)
        bag = state.setdefault(BAG, {})
        existing = [v for v in bag.values() if v['No'] == number]
        if sum(v['wrap_count'] for v in existing) + amount > cap:
            raise FieldError((BAG,), 'over_limit')
        for stack in sorted(existing, key=lambda x: x['index']):
            extra = min(size - stack['wrap_count'], amount)
            stack['wrap_count'] += extra
            amount -= extra
        used = {item['index'] for item in bag.values()}
        for index in range(1, self.slots + 1):
            if not amount:
                return
            if index in used:
                continue
            # A new, opaque local instance key. It is neither the template number
            # nor the slot. Do not invent a normal inventory row or a clothing ID.
            iid = uuid4().hex[:24]
            if iid in bag:
                raise FieldError((BAG,), 'instance_conflict')
            count = min(amount, size)
            bag[iid] = dict(No=number, wrap_count=count, index=index, remain_use_times=0)
            amount -= count
        if amount:
            raise FieldError((BAG,), 'bag_full')
