"""TW 63.1.1.79 shop clocks and detached-state settlement. server-only draft.

refresh_config[1].default_refresh_time, mall_consts.COUPON_LIMIT_PERIOD_MAP
and common_shop_item.CommonShop. Some bags store the *next* reset, others
the *last* purchase/refresh. Never move either timestamp backwards.
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Taipei')
DAY, WEEK, MONTH, PERMANENT = 0, 1, 2, 10
PERIODS = {DAY: 'day', WEEK: 'week', MONTH: 'month'}


def _clock(tw):
    # sync.mall.initialize can run before a catalog is attached.
    cfg = getattr(tw, 'rows', {}).get('refresh_config', {}).get(1, {})
    return time(*cfg.get('default_refresh_time', (5, 0, 0)))


def game_day(tw, now):
    local = datetime.fromtimestamp(now, TZ)
    return local.date() - timedelta(days=local.time() < _clock(tw))


def advance_period(ledger, key, day, *, period=DAY):
    """Advance an ordinal watermark, returning True only for a new period.

    Weekly watermarks identify the Monday of the same TW game week. Never
    overwrite an observed future date during a rollback or a login refresh.
    """
    if period == WEEK:
        day -= (day - 1) % 7
    elif period != DAY:
        raise ValueError('Expected game day or week')
    if ledger.get(key, 0) >= day:
        return False
    ledger[key] = day
    return True


def next_reset(tw, now, period):
    if period == PERMANENT:
        return None
    day = game_day(tw, now)
    if period == DAY:
        day += timedelta(days=1)
    elif period == WEEK:
        day += timedelta(days=7 - day.weekday())
    elif period == MONTH:
        day = (day.replace(day=1) + timedelta(days=32)).replace(day=1)
    else:
        raise ValueError('unknown shop period')
    return int(datetime.combine(day, _clock(tw), TZ).timestamp())


def expired(tw, last, now, period):
    """For a last-observed timestamp. Future stamps retain their spent quota."""
    return last < now and period != PERMANENT and now >= next_reset(tw, last, period)


def due(deadline, now):
    return bool(deadline) and now >= deadline


def period_items(bag, rows, period, *, default=None):
    """Exclude metadata, delisted items and counters for other periods."""
    if period == PERMANENT:
        return []
    return [key for key in bag if type(key) is int and key in rows
            and rows[key].get('limit_period', default) == period]


def clear_period(bag, rows, period):
    for key in period_items(bag, rows, period):
        del bag[key]


def refresh_limits(tw, now, stamps, keys, groups, *, sparse=False, default=None):
    """Refresh bags sharing next-reset stamps, or defer the entire group.

    Undated legacy counts are adopted until the next boundary. Sparse bags
    (yayun) have no stamp until their first limited item. Missing mall tables
    must leave both the counters and the deadline intact for a later retry.
    """
    if any(rows is None for _, rows in groups):
        return
    for period, key in keys.items():
        deadline = stamps.get(key, 0)
        if period == PERMANENT or deadline and not due(deadline, now):
            continue
        expired_keys = [(bag, period_items(bag, rows, period, default=default))
                        for bag, rows in groups]
        if sparse and key not in stamps and not any(items for _, items in expired_keys):
            continue
        if deadline:
            for bag, items in expired_keys:
                for item in items:
                    del bag[item]
        stamps[key] = next_reset(tw, now, period)


@dataclass(frozen=True, slots=True)
class Debit:
    """A specific wallet entry, optionally followed by a second source.

    money_consts type 0 may use free_diamond then diamond. Paid-only paths
    name diamond alone. Bound yuanbao lives in festival_coins, never either.
    """
    wallet: dict
    key: str | int
    amount: int
    fallback: str | None = None

    def available(self):
        total = self.wallet.get(self.key, 0)
        if self.fallback is not None:
            total += self.wallet.get(self.fallback, 0)
        return total


def pay(*debits):
    """Reserve all lines in order, including repeated references to a wallet."""
    remaining = {}
    for debit in debits:
        amount = debit.amount
        if (not isinstance(debit.wallet, dict) or type(debit.key) not in (int, str)
                or type(amount) is not int or not 0 <= amount < 2**63):
            return False
        for key in (debit.key, debit.fallback):
            if key is None or not amount:
                break
            wallet = debit.wallet
            location = id(wallet), key
            _, balance = remaining.get(location, (wallet, wallet.get(key, 0)))
            if type(balance) is not int or not 0 <= balance < 2**63:
                return False
            used = min(balance, amount)
            if used:
                remaining[location] = wallet, balance - used
                amount -= used
        if amount:
            return False
    for (_, key), (wallet, balance) in remaining.items():
        wallet[key] = balance
    return True


def equipment_item(state, key, *, worn_only=False):
    """Only normalized instance keys can select equipment, never bag metadata."""
    from hjyy.sync.equipment import BAG, WORN
    from hjyy.sync.live import INSTANCE_ID

    if type(key) is not str or not INSTANCE_ID.fullmatch(key):
        return None
    item = state.get(WORN, {}).get(key)
    return item if item is not None or worn_only else state.get(BAG, {}).get(key)


@dataclass(frozen=True, slots=True)
class MaterialPlan:
    """Exact normal-bag stacks selected on the caller's private transaction draft."""
    stacks: tuple
    bound: bool

    def consume(self, bag, *debits):
        # A stale quote or a missing last stack must not spend the first one.
        if any(bag.get(key) != original for key, original, _ in self.stacks) or not pay(*debits):
            return False
        for key, _, count in self.stacks:
            stack = bag[key]
            if count == stack['wrap_count']:
                del bag[key]
            else:
                stack['wrap_count'] -= count
        return True


def materials(bag, goods, *, tw=None, selected=None, bound_first=False):
    """Reserve exact instances, then fill template costs in slot order.

    equip_enhance and equip_repair consume exact template numbers. Only the
    stacks actually consumed propagate bind / stuff_items.bind_on_gift. The
    festival recipe path consumes bound stacks before tradable ones.
    """
    from .task_items import item_entries

    remaining = dict(goods)
    if any(type(n) is not int or n < 0 for n in remaining.values()):
        return None
    templates = tw.rows.get('stuff_items', {}) if tw is not None else {}
    spends = {}
    bound = False

    def reserve(key, stack, count):
        nonlocal bound
        spends[key] = spends.get(key, 0) + count
        if stack.get('bind') == 1 or templates.get(stack['No'], {}).get('bind_on_gift') == 1:
            bound = True

    def available(stack):
        if not isinstance(stack, dict) or not stack.get('No') or stack.get('lock') or stack.get('is_lock'):
            return 0
        count = stack.get('wrap_count')
        return count if type(count) is int and count > 0 else 0

    for key, count in (selected or {}).items():
        stack = bag.get(key)
        if type(count) is not int or not 0 < count <= available(stack):
            return None
        reserve(key, stack, count)

    def order(pair):
        stack = pair[1]
        return (-stack.get('bind', 0) if bound_first else 0, stack.get('index', 0))

    if remaining:
        for key, stack in sorted(item_entries(bag), key=order):
            no = stack['No']
            count = min(remaining.get(no, 0), available(stack) - spends.get(key, 0))
            if count:
                reserve(key, stack, count)
                remaining[no] -= count
    if any(remaining.values()):
        return None
    return MaterialPlan(tuple((key, bag[key].copy(), n) for key, n in spends.items()), bound)
