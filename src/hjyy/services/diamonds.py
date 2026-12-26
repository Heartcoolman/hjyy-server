"""The owner's TW DiamondStuffs. See docs/tw_diamond_bag.md."""
from hjyy.sync import equipment
from hjyy.sync.live import FieldError
from .tables import TableError, positive
from .task_items import BAG as TASK_BAG, NORMAL_BAG, _Items, item_entries

BAG = 'diamond_stuffs_data'
KIND = 303
_OTHER = (NORMAL_BAG, TASK_BAG, equipment.BAG, equipment.WORN)


def is_diamond(tw, number):
    if not positive(number):
        return False
    route = tw.rows['stuff_item_no_to_type'].get(number)
    return bool(route and route['stuff_no'] == number and route['stuff_type'] == KIND)


class DiamondItems(_Items):
    __slots__ = ()
    bag = BAG
    table = 'stuff_items'
    config = 6

    def _template(self, number):
        row = super()._template(number)
        if (not is_diamond(self.data, number) or row.get('type') != 3 or row.get('subtype') != 3
                or not all(positive(row.get(k)) for k in ('gem_level', 'gem_prop', 'num_prop'))):
            raise TableError(self.table, number, reason='not_diamond')
        return row

    def initialize(self, state):
        # Restore only old saves without the separate bag. The normal bag has
        # already been validated by the time this migration runs.
        if type(state) is dict and BAG not in state and NORMAL_BAG in state:
            normal = state[NORMAL_BAG].copy()
            found = [(k, item) for k, item in item_entries(normal)
                     if is_diamond(self.data, item['No'])]
            gems = {'capacity': self.slots}
            for index, (key, _) in enumerate(sorted(found, key=lambda pair: pair[1]['index']), 1):
                gems[key] = dict(normal.pop(key), index=index)
            self.validate_inventory({**state, NORMAL_BAG: normal, BAG: gems})
            state.update({NORMAL_BAG: normal, BAG: gems})
        else:
            super().initialize(state)

    def validate_inventory(self, state):
        self.validate(state)
        if 'capacity' not in state.get(BAG, {}):
            raise FieldError((BAG,), 'invalid_capacity')
        ids = {key for key, _ in item_entries(state[BAG])}
        if any(ids.intersection(state.get(name, {})) for name in _OTHER):
            raise FieldError((BAG,), 'instance_conflict')
        for _, row in item_entries(state.get(NORMAL_BAG, {})):
            if is_diamond(self.data, row['No']):
                raise FieldError((NORMAL_BAG,), 'wrong_bag')

    def consume(self, state, key, amount):
        """Debit a selected instance on the detached transaction copy only."""
        self.validate(state)
        entry = state.get(BAG, {}).get(key) if type(key) is str else None
        if type(entry) is not dict or any(key in state.get(name, {}) for name in _OTHER):
            raise FieldError((BAG,), 'invalid_item')
        if not positive(amount) or amount > entry['wrap_count']:
            raise FieldError((BAG,), 'invalid_quantity')
        if amount == entry['wrap_count']:
            del state[BAG][key]
        else:
            entry['wrap_count'] -= amount
