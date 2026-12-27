"""Ordinary TW NPC goods. All changes are to a detached character draft."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hjyy.sync.live import FieldError
from .chapter import DOING, instance_key
from .tables import positive
from .task_items import NORMAL_BAG

# common/consts/money_consts: TYPE_SILVER, TYPE_GOLD. No token substitution.
CURRENCIES = {2: 'silver', 3: 'gold'}
# Reject all unfamiliar cost, promotion, entitlement and combined-limit columns.
COLUMNS = frozenset(('goods_no', 'prop_equip_no', 'price', 'currency_type', 'npcshop_np',
                     'limit_time', 'limit_max', 'sort_id', 'skip', 'level_limit'))
SHOP = 'npcshop_data'
TW = ZoneInfo('Asia/Taipei')
# common/errcode.py; common/consts/stuff_consts.py for the sell operation.
OK, INVALID, FORBIDDEN, FULL = 0, 3, 6, 30
LIMIT, LEVEL, LACK, CLOSED = 112055, 112188, 112056, 104252
BAD_COUNT, BAD_ID, CANNOT_SELL = 105077, 105096, 105107


def _day(tw, now):
    # datetime_manager.is_h42_today:515 uses refresh_config[1] before comparing dates.
    h, m, s = tw.get('refresh_config', 1)['default_refresh_time']
    return (datetime.fromtimestamp(now, TW) - timedelta(hours=h, minutes=m, seconds=s)).date()


def refresh_shop(state, tw, now):
    """Called on login. Keep server-only timestamps out of the owner projection."""
    entries = state.setdefault(SHOP, {})
    for no, entry in list(entries.items()):
        row = tw.get('npcshop_items', no)
        if (entry.get('ID') != no or not positive(entry.get('count'))
                or entry['count'] > row.get('limit_max', 0)
                or type(entry.get('ts_refresh')) is not int or not 0 < entry['ts_refresh'] <= now):
            raise FieldError((SHOP,), 'invalid_count')
        if row['limit_time'] == 1 and _day(tw, entry['ts_refresh']) < _day(tw, now):
            del entries[no]


def _school_goods(state, tw, row, body, now):
    """TW npcs.button_*_function 13 → npcshop_sub_types.npcshop_type → goods."""
    from . import cycled_tasks, story_engine

    if body is None:
        return False
    tid = str(cycled_tasks.SCHOOL_LOOPS.get(body.school))
    item = state.get('tasks_data', {}).get(tid)
    if not item or item.get('state') != DOING or item.get('ID') != tid:
        return False
    cycle = cycled_tasks._valid_entry(state, tw, tid, now)
    if (not cycle or cycle['ring_task_no'] != item['No']
            or item.get('cycle_number') != cycle['total_cnt'] + 1):
        return False
    task = tw.get('tasks', item['No'])
    if (task.get('task_type') != 3 or body.school not in task.get('school_no', ())
            or body.school not in row.get('school_limit', (body.school,))
            or row['prop_equip_no'] not in task.get('seller_stuff_no', ())
            or not story_engine.near_npc(tw, body, task['seller_space_id'], task['seller_id'])):
        return False
    npc = tw.get('npcs', task['seller_id'])
    parent = tw.get('npcshop_sub_types', row['npcshop_np'])['npcshop_type']
    return any(value == 13 and key.startswith('button_') and key.endswith('_function')
               and npc.get(key.removesuffix('function') + 'params') == (parent,)
               for key, value in npc.items())


def buy(state, bag, no, count, now, *, body=None):
    # NpcshopService.buy:254, check_npc_shop_open:167; NpcshopItem.get_price:81,
    # get_refresh_type:49, can_buy:42 and NpcshopProp.get_or_create:239.
    if not positive(no) or not positive(count):
        return INVALID
    tw = bag.data
    row = tw.rows['npcshop_items'].get(no)
    task_good = row and row.get('prop_equip_no') in tw.rows.get('task_stuffs', {})
    columns = COLUMNS | {'school_limit'} if task_good else COLUMNS
    if (not row or row['goods_no'] != no or not row.keys() <= columns
            or row.get('currency_type') not in CURRENCIES or not positive(row.get('price'))
            or row.get('limit_time') not in (1, 9999) or not positive(row.get('limit_max'))):
        return FORBIDDEN
    shop = tw.rows['npcshop_open_time'].get(row['npcshop_np'])
    if not shop or shop['npcshop_no'] != row['npcshop_np']:
        return FORBIDDEN
    # Seasonal and monthly-pass shops require additional eligibility rules.
    if 'store_start_time' in shop or 'store_end_time' in shop:
        current = datetime.fromtimestamp(now, TW)
        if ('store_start_time' in shop and current < datetime(*shop['store_start_time'], tzinfo=TW)
                or 'store_end_time' in shop and current > datetime(*shop['store_end_time'], tzinfo=TW)):
            return CLOSED
        return FORBIDDEN
    template = row['prop_equip_no']
    if task_good and not _school_goods(state, tw, row, body, now):
        return FORBIDDEN
    item = tw.rows['task_stuffs' if task_good else 'stuff_items'].get(template)
    if not item or not positive(item.get('wraplimit')) or 'cycle_max_num' in item:
        return FORBIDDEN
    base = state['base']
    if base['level'] < row.get('level_limit', 0):
        return LEVEL
    prev = state.get(SHOP, {}).get(no)
    bought = 0
    if prev and (row['limit_time'] == 9999 or _day(tw, prev['ts_refresh']) >= _day(tw, now)):
        bought = prev['count']
    if bought + count > row['limit_max']:
        return LIMIT
    currency = CURRENCIES[row['currency_type']]
    cost = row['price'] * count
    if base.get(currency, 0) < cost:
        return LACK
    try:
        bag.grant(state, template, count)
    except FieldError as exc:
        if exc.reason in ('bag_full', 'over_limit'):
            return FULL
        raise
    base[currency] -= cost
    state.setdefault(SHOP, {})[no] = dict(ID=no, count=bought + count, ts_refresh=now)
    return OK


def sell(state, bag, raw_id, count):
    # StuffService.sell_stuff:1394; bag_new/stuff_func._sell_stuff:398
    # multiplies sell_price by count. text_msg[121062] explicitly names copper.
    key = instance_key(raw_id)
    stack = state[NORMAL_BAG].get(key)
    if not stack:
        return BAD_ID
    if not positive(count) or count > stack['wrap_count']:
        return BAD_COUNT
    price = bag.data.get('stuff_items', stack['No']).get('sell_price')
    if not positive(price):
        return CANNOT_SELL
    base = state['base']
    total = base.get('gold', 0) + price * count
    if total >= 2**63:
        return CANNOT_SELL
    if stack['wrap_count'] == count:
        del state[NORMAL_BAG][key]
    else:
        stack['wrap_count'] -= count
    base['gold'] = total
    return OK
