"""Small domain operations. No packet construction, SQL or workstation access."""


def health(data, tables, args):
    value, = map(int, args)
    data['attr']['HP'] = value


def level(data, tables, args):
    value, = map(int, args)
    data['base']['level'] = value


def weapon(data, tables, args):
    hidden, = map(int, args)
    if hidden not in (0, 1):
        raise ValueError('Expected 0 or 1')
    data['equip_views']['hide_weapon'] = bool(hidden)


def add_item(data, tables, args):
    number, amount = map(int, args)
    row = tables.get('items', number)
    inventory = data['normal_stuffs_data']
    if amount <= 0:
        raise ValueError('Expected a positive amount')
    stack = next((v for v in inventory.values() if v['No'] == number), None)
    if stack is None:
        slot = next((i for i in range(1, 65) if i not in inventory), None)
        if slot is None:
            raise ValueError('Test inventory is full')
        stack = inventory[slot] = {'No': number, 'index': slot, 'wrap_count': 0}
    if amount + stack['wrap_count'] > row['max_stack']:
        raise ValueError('Stack limit')
    stack['wrap_count'] += amount


HANDLERS = {'hp': health, 'lv': level, 'weapon': weapon, 'add': add_item}
