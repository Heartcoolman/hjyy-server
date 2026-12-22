"""TW chamber settlement. See docs/tw_chamber.md and docs/tw_diamond_bag.md."""
from hjyy.sync.live import FieldError
from . import diamonds
from .shop import INVALID, OK, _day
from .stacks import ORDINARY
from .tables import positive
from .task_items import NORMAL_BAG, item_entries

BOOK = 'chamber_data'
# avatar/player_base.py:159 and ChamberService:119,145. No local server age curve.
SERVER_LEVEL = 1
# common/errcode.py:45,1420–1424.
LACK = 22
LIMIT, MISSING, PRICE, TOO_FEW, ADD_FAILED = 112045, 112046, 112047, 112048, 112049


def _limit(tw, row):
    # common/datam_misc.py:34–45. An absent mode uses the item's own limit.
    if mode := row.get('limit_mode'):
        modes = tw.rows['chamber_limit_modes']
        value = modes.get(mode, modes[1]).get(f'server_level_{SERVER_LEVEL}')
        if value:
            return value
    return row['limit']


def refresh_chamber(state, tw, now):
    """Validate stored counter keys and refresh existing purchases at the daily boundary."""
    # The first quote already calls avatar.chamber_data.get_by_no. Provide
    # the empty typed bag at login, without manufacturing any purchases.
    book = state.setdefault(BOOK, {})
    if not book:
        return
    ts = book.get('ts_refresh')
    if type(ts) is not int or not 0 < ts <= now:
        raise FieldError((BOOK,), 'invalid_refresh')
    rollover = _day(tw, ts) < _day(tw, now)
    for key, entry in book.items():
        if key == 'ts_refresh':
            continue
        no, count = entry.get('No'), entry.get('buy_count_day')
        if (not positive(no) or key != str(no) or no not in tw.rows['chamber_items']
                or type(count) is not int or not 0 <= count <= _limit(tw, tw.get('chamber_items', no))):
            raise FieldError((BOOK,), 'invalid_count')
    if rollover:
        state[BOOK] = {k: dict(No=v['No'], buy_count_day=0)
                       for k, v in book.items() if k != 'ts_refresh'}
        state[BOOK]['ts_refresh'] = now


def _quote(row):
    # ShopItemDetailNew.chamber_refresh:1080 takes the last history point.
    return dict(price=row['price'], price_list=[row['price']], rate=0)


def _find(tw, event, key):
    if event == 'find_by_no':
        row = tw.rows['chamber_items'].get(key) if positive(key) else None
        if not row:
            return MISSING, dict(No=key if positive(key) else 0)
        return OK, dict(No=key, server_level=SERVER_LEVEL, **_quote(row))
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
    return OK, dict(type_no=key, server_level=SERVER_LEVEL, items=quotes)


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
    # that a gem, pet item etc. belongs to the ordinary bag.
    if (not row or row['stuff_no'] != no or row['type_id'] not in tw.rows['chamber_types_name']
            or not route or route['stuff_no'] != no or not (gem or route['stuff_type'] == ORDINARY)
            or not item or item['no'] != no or 'cycle_max_num' in item):
        return MISSING
    return OK if at_market or price == row['price'] else PRICE


def _buy(state, bag, lines, now):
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
        if bought > _limit(tw, tw.get('chamber_items', no)):
            return LIMIT
        book[str(no)] = dict(No=no, buy_count_day=bought)
        goods[no] = count
        cost += price * count
    if state['base'].get('gold', 0) < cost:
        return LACK
    trial = {root: state[root] for root in (NORMAL_BAG, diamonds.BAG) if root in state}
    gems = diamonds.DiamondItems.load(tw) if diamonds.BAG in trial else None
    try:
        for no, count in goods.items():
            target = gems if diamonds.is_diamond(tw, no) else bag
            target.grant(trial, no, count)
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
    bag = state[diamonds.BAG if diamonds.is_diamond(tw, no) else NORMAL_BAG]
    stacks = [(key, v) for key, v in item_entries(bag) if v['No'] == no]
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


def handle(state, bag, event, args, now):
    """Preflight a single request on a detached store snapshot. Commit successes only."""
    trial = state.copy()
    refresh_chamber(trial, bag.data, now)
    if event in ('find_by_no', 'find_by_type'):
        err, data = _find(bag.data, event, args[0])
    elif event == 'sell':
        err, data = _sell(trial, bag.data, *args)
    elif event == 'batch_buy':
        err, data = _buy(trial, bag, args[0], now), {}
    elif event == 'buy':
        no, count, price = args
        err = _buy(trial, bag, [dict(No=no, count=count, price=price)], now)
        # ChamberService.rpc_buy:170 requires No even for an error.
        data = dict(No=no if positive(no) else 0)
        if not err:
            data.update(count=count, already_buy=trial[BOOK][str(no)]['buy_count_day'])
    else:
        return INVALID, {}
    if not err:
        state.update(trial)
    return err, data
