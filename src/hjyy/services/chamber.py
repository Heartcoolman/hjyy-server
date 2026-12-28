"""TW chamber settlement, server-only draft. See docs/tw_chamber.md.

PlayerBase:159 keeps server_level owner-only, default 1. ChamberService:102,132
reads it from both quote responses. datam_misc.get_chamber_item_limit:34 uses
the same level for the daily allowance. The local realm schedule is authoritative
when configured. An unconfigured realm uses the transient property or its default.
"""
from hjyy.sync.live import FieldError
from . import diamonds, item_routing, level_cap
from .shop import INVALID, OK, _day
from .stacks import ORDINARY
from .tables import positive
from .tw_data import generation_index
from hjyy.sync.p10_shenbing import entries

BOOK = 'chamber_data'
# common/errcode.py:45,1420–1424.
LACK = 22
LIMIT, MISSING, PRICE, TOO_FEW, ADD_FAILED = 112045, 112046, 112047, 112048, 112049


def _limit(tw, row, level):
    # common/datam_misc.py:34–45. An absent mode uses the item's own limit.
    if mode := row.get('limit_mode'):
        modes = tw.rows['chamber_limit_modes']
        value = modes.get(mode, modes[1]).get(f'server_level_{level}')
        if value:
            return value
    return row['limit']


def _valid_count(tw, no, count):
    if type(count) is not int or count < 0:
        return False
    # A previously higher seal can be lowered before relogin. Keep the spent
    # quota and check today's actual limit only when adding to the counter.
    row = tw.get('chamber_items', no)
    if not row.get('limit_mode'):
        return count <= row['limit']
    maximum = generation_index(tw, 'chamber.max_daily', no, lambda: max(
        _limit(tw, row, level) for level in range(1, level_cap.HARD_CAP + 1)))
    return count <= maximum


def refresh_chamber(state, tw, now):
    """Validate stored counter keys and refresh existing purchases at the daily boundary."""
    # The first quote already calls avatar.chamber_data.get_by_no. Provide
    # the empty typed bag at login, without manufacturing any purchases.
    book = state.setdefault(BOOK, {})
    if not book:
        return False
    ts = book.get('ts_refresh')
    if type(ts) is not int or ts <= 0:
        raise FieldError((BOOK,), 'invalid_refresh')
    for key, entry in book.items():
        if key == 'ts_refresh':
            continue
        no, count = entry.get('No'), entry.get('buy_count_day')
        if (not positive(no) or key != str(no) or no not in tw.rows['chamber_items']
                or not _valid_count(tw, no, count)):
            raise FieldError((BOOK,), 'invalid_count')
    # SERVER_DRAFT_POLICY: tolerate short clock skew. A larger rollback
    # rebases the timestamp only, never the quota, even across a TW day.
    if ts > now:
        if ts <= now + 120:
            return False
        state[BOOK] = dict(book, ts_refresh=int(now))
        return True
    if _day(tw, ts) < _day(tw, now):
        state[BOOK] = {k: dict(No=v['No'], buy_count_day=0)
                       for k, v in book.items() if k != 'ts_refresh'}
        state[BOOK]['ts_refresh'] = now
        return True
    return False


def _quote(row):
    # ShopItemDetailNew.chamber_refresh:1080 takes the last history point.
    return dict(price=row['price'], price_list=[row['price']], rate=0)


def _find(tw, event, key, level):
    if event == 'find_by_no':
        row = tw.rows['chamber_items'].get(key) if positive(key) else None
        if not row:
            return MISSING, dict(No=key if positive(key) else 0)
        return OK, dict(No=key, server_level=level, **_quote(row))
    if not positive(key):
        return INVALID, {}
    # DiamondShopService:101–124 also requests a parent spanning several leaves.
    parent = tw.rows['chamber_parent_types'].get(key)
    leaves = (parent and parent['child_types']) or (key,)
    quotes = {}
    for leaf in leaves:
        group = tw.rows['chamber_type_items'].get(leaf)
        if not group:
            return MISSING, {}
        for no in group['items_no']:
            quotes[no] = _quote(tw.get('chamber_items', no))
    return OK, dict(type_no=key, server_level=level, items=quotes)


def _check(state, tw, no, count, price, *, selling=False):
    if not positive(no) or not positive(count):
        return INVALID
    gem = diamonds.BAG in state and diamonds.is_diamond(tw, no)
    # diamond_sell_float.py:508 requests the server quote on a bulk sale.
    at_market = selling and gem and type(price) is int and price == -1
    if not at_market and not positive(price):
        return INVALID
    row = tw.rows['chamber_items'].get(no)
    route = tw.rows['stuff_item_no_to_type'].get(no)
    item = tw.rows['stuff_items'].get(no)
    # stuff_consts.get_type_by_No:540. A stuff_items row alone is not proof
    # that a gem, pet item etc. belongs to the ordinary bag. In 63.1.1.79
    # chamber_type_items[10700] lists 509001..509029 but chamber_types_name
    # has no such menu. Keep the quotes, never infer sale access from the index.
    if (not row or row['stuff_no'] != no or row['type_id'] not in tw.rows['chamber_types_name']
            or not route or route['stuff_no'] != no or not (gem or route['stuff_type'] == ORDINARY
                or route['stuff_type'] in (341, 3168) and item_routing.destination(tw, no) in state)
            or not item or item['no'] != no or 'cycle_max_num' in item):
        return MISSING
    return OK if at_market or price == row['price'] else PRICE


def _buy(state, bag, lines, now, level):
    tw = bag.data
    if type(lines) is not list or not 0 < len(lines) <= len(tw.rows['chamber_items']):
        return INVALID
    book = state[BOOK].copy()
    book.setdefault('ts_refresh', now)
    cost, goods = 0, {}
    for line in lines:
        # repair_handler.py:152–162 builds one entry per template.
        if type(line) is not dict or line.keys() != {'No', 'count', 'price'}:
            return INVALID
        no, count, price = line['No'], line['count'], line['price']
        if err := _check(state, tw, no, count, price):
            return err
        if no in goods:
            return INVALID
        bought = book.get(str(no), {}).get('buy_count_day', 0) + count
        if bought > _limit(tw, tw.get('chamber_items', no), level):
            return LIMIT
        book[str(no)] = dict(No=no, buy_count_day=bought)
        goods[no] = count
        cost += price * count
    if state['base'].get('gold', 0) < cost:
        return LACK
    trial = state.copy()
    try:
        for no, count in goods.items():
            bag.grant(trial, no, count)
    except FieldError as exc:
        if exc.reason in ('bag_full', 'over_limit'):
            return ADD_FAILED
        raise
    state.update(trial)
    state[BOOK] = book
    state['base']['gold'] -= cost
    return OK


def _sell(state, tw, no, count, price):
    if err := _check(state, tw, no, count, price, selling=True):
        return err, dict(No=no if positive(no) else 0)
    # ShopItemDetailNew.sell:1174–1188 sends _buy_price even for a sale.
    quote = tw.get('chamber_items', no)['price']
    credit = int(quote * tw.get('chamber_setting', 1)['sale_rate']) * count
    balance = state['base'].get('gold', 0) + credit
    if balance >= 2**63:
        return INVALID, dict(No=no)
    bag = state[item_routing.destination(tw, no)]
    stacks = [(key, v) for key, v in entries(bag) if v['No'] == no]
    if sum(v['wrap_count'] for _, v in stacks) < count:
        return TOO_FEW, dict(No=no)
    for key, stack in sorted(stacks, key=lambda pair: pair[1]['index']):
        taken = min(count, stack['wrap_count'])
        count -= taken
        stack['wrap_count'] -= taken
        if not stack['wrap_count']:
            del bag[key]
        if not count:
            break
    state['base']['gold'] = balance
    return OK, dict(No=no, gold=credit)


def handle(state, bag, event, args, now, *, server_level=None):
    """Preflight a single request on a detached store snapshot. Commit successes only."""
    if server_level is None:
        server_level = state['base'].get('server_level', 1)
    if not positive(server_level):
        return INVALID, {}
    server_level = min(server_level, level_cap.HARD_CAP)
    trial = state.copy()
    refresh_chamber(trial, bag.data, now)
    if event in ('find_by_no', 'find_by_type'):
        err, data = _find(bag.data, event, args[0], server_level)
    elif event == 'sell':
        err, data = _sell(trial, bag.data, *args)
    elif event == 'batch_buy':
        err, data = _buy(trial, bag, args[0], now, server_level), {}
    elif event == 'buy':
        no, count, price = args
        err = _buy(trial, bag, [dict(No=no, count=count, price=price)], now, server_level)
        # ChamberService.rpc_buy:170 requires No even for an error.
        data = dict(No=no if positive(no) else 0)
        if not err:
            data.update(count=count, already_buy=trial[BOOK][str(no)]['buy_count_day'])
    else:
        return INVALID, {}
    if not err:
        state.update(trial)
    return err, data
