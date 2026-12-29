"""TW 63.1.1.79 personal item bank and temporary bag. server-only draft.

bank_service.py:92,99,105,118,135,140 and repository.py:417,453,742,802
use a zero-based page and either a full item ID or an explicit list of IDs.
avatar/bank.py:36,78,112,154,157,214, avatar/stuffs.py:417,643,647,673,969
supply the sort, wrap, expansion and forbidden-item rules. The silver bank
has independent storage and no operations in this module. temp_bag.py:141,
215,218,236 uses '' for fetch-all, and confirms dropping a single stack.

SERVER_DRAFT_POLICY: require contiguous page unlocks as in the UI. Validate
and move a whole requested batch atomically. Keep original IDs and every
instance detail unless identical stacks merge. temp_bag_service.clear:57
has no corresponding client clear callback. Treat it as bulk discard with
the same discard event. No evidence supports expiring temporary items.
All mutation helpers below operate inside World.change_locked's draft.
"""
from collections import Counter
from copy import deepcopy
from uuid import uuid4

from hjyy.sync import p10_shenbing as artifact
from hjyy.sync.live import FieldError
from hjyy.sync.p10_inventory import (
    BANK, FORMATION, GEM, INITIAL, NORMAL, PAGES, ROOTS, SOURCES, TEMP, TEMP_CAP, detail)
from hjyy.sync.p10_shenbing import entries
from . import bag_disposal, consumables, day_play, equipment, mail, stacks, trade
from .tables import TableError, positive
from .task_items import _Items
from .item_routing import GRANT_BAGS, destination

# common/errcode.py ERR_BANK_*, ERR_BAG_TOO_FULL, ERR_TEMP_BAG_WOULD_FULL.
BANK_ITEM = BANK_ID = 112078
GOLD, CAPACITY, LOCKED, BAG_FULL = 103008, 103009, 103010, 103011
EXPAND_NUM, FORBIDDEN, LEVEL = 3, 109372, 113329
FULL, TEMP_FULL = 30, 113002
STEP = 5  # stuff_consts.CAP_PER_EXPAND
Refused = trade.Refused


class FormationItems(_Items):
    """stuff_consts.py:401,785 maps 3147..3151 to ZhenFa_Stuff_Type 3147.

    All 134 typed rows in stuff_item_no_to_type have a stuff_items record,
    type=3 and a subtype from stuff_config[23].item_subtype. The cart's
    13151019 is bound 武经志 (3151019), not a normal bag stack.
    """
    __slots__ = ()
    bag, table, config = FORMATION, 'stuff_items', 23

    def _rule(self):
        return ROOTS[FORMATION]

    def _template(self, number):
        row = super()._template(number)
        route = self.data.get('stuff_item_no_to_type', number)
        cfg = self.data.get('stuff_config', self.config)
        if (route.get('stuff_no') != number or route.get('stuff_type') != 3147 or row.get('type') != 3
                or row.get('subtype') not in cfg['item_subtype']):
            raise TableError(self.table, number, reason='wrong_formation_item')
        return row


def require(test, code):
    if not test:
        raise Refused(code)


def _key(raw, code):
    if type(raw) is bytes and raw.isascii():
        raw = raw.decode('ascii')
    require(type(raw) is str and artifact.INSTANCE.fullmatch(raw), code)
    return raw


def _owners(state, key):
    """Refuse ambiguous IDs including hidden and attached equipment."""
    for bag in (*GRANT_BAGS, equipment.BAG, equipment.WORN, TEMP):
        if key in state.get(bag, {}):
            yield bag
    for _, stored in entries(state.get(TEMP, {})):
        if key in stored.get(artifact.BAG, {}).get('dragon_diamonds', {}):
            yield artifact.WORN
    for i, page in enumerate(state.get(BANK, ())):
        if key in page:
            yield i
        for _, stored in entries(page):
            if key in stored.get(artifact.BAG, {}).get('dragon_diamonds', {}):
                yield artifact.WORN
    worn = state.get(artifact.WORN, {})
    if key == worn.get('ID') or key in worn.get('dragon_diamonds', {}):
        yield artifact.WORN
    for _, item in entries(state.get(artifact.BAG, {})):
        if key in item.get('dragon_diamonds', {}):
            yield artifact.WORN


def _template(tw, origin, no):
    return tw.get('equips' if origin == equipment.BAG else 'stuff_items', no)


def _insert(tw, bag, key, origin, raw, *, storing):
    """Whole-stack transfer with compatible partial fills and one remainder."""
    number = raw['No']
    row = _template(tw, origin, number)
    count, limit = raw.get('wrap_count', 1), row.get('wraplimit', 1)
    require(positive(count) and count <= limit, BANK_ITEM)
    used, held, targets, occupied = set(), 0, [], 0
    for _, slot in entries(bag):
        occupied += 1
        used.add(slot['index'])
        source, item = detail(slot) if storing else (origin, slot)
        if source != origin or item['No'] != number:
            continue
        held += item.get('wrap_count', 1)
        if limit > 1 and stacks._identity(item) == stacks._identity(raw):
            targets.append((slot['index'], item))
    error = CAPACITY if storing else BAG_FULL
    if not storing and row.get('carry_max_num'):
        require(held + count <= row['carry_max_num'], error)
    for _, item in sorted(targets, key=lambda pair: pair[0]):
        moved = min(limit - item['wrap_count'], count)
        require(moved >= 0, BANK_ITEM)
        item['wrap_count'] += moved
        count -= moved
        if not count:
            return
    # Old out-of-range or duplicate indices do not create additional slots.
    require(occupied < bag['capacity'], error)
    first = 0 if storing or origin == equipment.BAG else 1
    index = next((i for i in range(first, first + bag['capacity']) if i not in used), None)
    require(index is not None, error)
    if origin != equipment.BAG:
        raw['wrap_count'] = count
    if storing:
        bag[key] = {'index': index, origin: raw}
    else:
        bag[key] = dict(raw, index=index)


def _charge_gold(state, cost):
    base = state['base']
    require(positive(cost) and base.get('gold', 0) >= cost, GOLD)
    base['gold'] -= cost


def _sort_key(tw, slot):
    origin, item = detail(slot)
    row = _template(tw, origin, item['No'])
    return (row.get('type', 100000), row.get('subtype', 100000),
            -row.get('star', 1), item['No'], slot['index'])


def bank(state, tw, name, page_id, *args):
    require(state['base']['level'] >= 2, LEVEL)  # text_msg[113329]
    pages = state[BANK]
    require(type(page_id) is int and 0 <= page_id < PAGES == len(pages), BANK_ID)
    page = pages[page_id]
    config = tw.get('stuff_config', 4)
    require(config['initial_num'] == INITIAL and config['lock_warehouse'] == PAGES - 1,
            BANK_ID)
    if name == 'bank_unlock':
        require(not page['is_unlocked'] and all(p['is_unlocked'] for p in pages[:page_id]),
                BANK_ID)
        _charge_gold(state, tw.get('stuff_conf_expand', page_id)['store_open_each_coin'])
        page['is_unlocked'] = 1
        return
    require(page['is_unlocked'], LOCKED)
    if name == 'bank_expand_capacity':
        amount, = args
        require(positive(amount) and not amount % STEP, EXPAND_NUM)
        require(page['capacity'] + amount <= config['num_cap'], CAPACITY)
        expanded = (page['capacity'] - INITIAL) // STEP
        rows = [tw.get('stuff_conf_expand', expanded + i)
                for i in range(1, amount // STEP + 1)]
        require(all(row['store_each_num'] == str(STEP) for row in rows), EXPAND_NUM)
        _charge_gold(state, sum(row['store_each_coin'] * STEP for row in rows))
        page['capacity'] += amount
    elif name == 'bank_clear_up':
        ordered = sorted(entries(page), key=lambda kv: _sort_key(tw, kv[1]))
        for index, (_, item) in enumerate(ordered):
            item['index'] = index
    elif name == 'bank_fetch':
        key = _key(args[0], BANK_ITEM)
        require(list(_owners(state, key)) == [page_id], BANK_ITEM)
        origin, raw = detail(page.pop(key))
        if origin == NORMAL:
            origin = destination(tw, raw['No'])
            require(origin in state, BAG_FULL)
        _insert(tw, state[origin], key, origin, raw, storing=False)
    else:
        ids = args[0] if name == 'bank_store_all' else [args[0]]
        require(name in ('bank_store', 'bank_store_all') and type(ids) is list and ids
                and len(ids) <= sum(len(state.get(src, {})) for src in SOURCES), BANK_ITEM)
        keys = [_key(raw, BANK_ITEM) for raw in ids]
        require(len(set(keys)) == len(keys), BANK_ITEM)
        for key in keys:
            roots = list(_owners(state, key))
            require(len(roots) == 1, BANK_ITEM)
            origin, = roots
            require(origin in SOURCES, FORBIDDEN)
            raw = state[origin].pop(key)
            route = tw.rows['stuff_item_no_to_type'].get(raw['No'], {})
            require(route.get('stuff_type') not in (4, 3102), FORBIDDEN)
            _insert(tw, page, key, origin, raw, storing=True)


def temporary(state, tw, name, *args):
    bag = state[TEMP]
    fetch = name == 'temp_bag_fetch'
    if name == 'temp_bag_clear_bag' or fetch and args[0] in (b'', ''):
        keys = [k for k, _ in sorted(entries(bag), key=lambda kv: kv[1]['index'])]
    else:
        keys = [_key(args[0], stacks.BAD_ID)]
    require(keys, stacks.BAD_ID)
    for key in keys:
        require(list(_owners(state, key)) == [TEMP], stacks.BAD_ID)
        source, raw = detail(bag.pop(key))
        if fetch:
            try:
                if source == NORMAL:
                    source = destination(tw, raw['No'])
                    require(source in state, BAG_FULL)
                _insert(tw, state[source], key, source, raw, storing=False)
            except Refused as exc:
                if exc.code == BAG_FULL:
                    raise Refused(FULL) from None
                raise
    bag['count'] = sum(1 for _ in entries(bag))


def _selections(world, state, ids, counts):
    """stuff_service.py:1263 sends parallel lists. RewardBoxBatch:369,378,446
    groups at most 5 stacks and splits at 300 units, respecting maxopen_limit.
    instance_service.py:407 groups five units. rpc_use_stuff_multi remains
    the distinct one-stack handler. Reject unsupported effects before debit.
    """
    require(type(ids) is list and type(counts) is list, stacks.BAD_INPUT)
    require(0 < len(ids) == len(counts) <= 5 and all(positive(n) for n in counts)
            and sum(counts) <= 300, stacks.BAD_COUNT)
    keys = [_key(value, stacks.BAD_ID) for value in ids]
    require(len(set(keys)) == len(keys), stacks.BAD_INPUT)
    selected, tw = [], world.tw
    totals = Counter()
    sweeps = state.get('saodang_fuben_stuffs_data', {})
    if any(key in sweeps for key in keys):
        # text_msg[235259], InstanceService._try_use_items:407–437.
        require(all(key in sweeps for key in keys), 235259)
        require(sum(counts) <= 5, stacks.BAD_COUNT)
        for key, count in zip(keys, counts):
            require(list(_owners(state, key)) == ['saodang_fuben_stuffs_data'], stacks.BAD_ID)
            stack = sweeps[key]
            require(count <= stack['wrap_count'], stacks.BAD_COUNT)
            row = tw.get('stuff_items', stack['No'])
            require(row.get('clear_instance_no') and destination(tw, stack['No'])
                    == 'saodang_fuben_stuffs_data', stacks.BAD_TYPE)
            code = consumables.sweep_error(tw, state, row)
            if code != 6:
                raise Refused(code, {'No': stack['No']})
        raise Refused(6, {'No': sweeps[keys[0]]['No']})
    for key, count in zip(keys, counts):
        owners = list(_owners(state, key))
        require(len(owners) == 1 and owners[0] in consumables.BOX_BAGS, stacks.BAD_ID)
        stack = state[owners[0]][key]
        require(destination(tw, stack['No']) == owners[0], stacks.BAD_TYPE)
        row = tw.get('stuff_items', stack['No'])
        require(not row.get('clear_instance_no'), stacks.BAD_TYPE)
        totals[stack['No']] += count
        require(count <= stack['wrap_count']
                and totals[stack['No']] <= row.get('maxopen_limit', 300), stacks.BAD_COUNT)
        require(consumables._level_ok(state, row), trade.ERR_LACK_LEVEL)
        require(consumables.is_box(row), stacks.BAD_ITEM)
        selected.append((key, row, count))
    # stuff_items[508930]: after four openings the next is selectable.
    # Without the guarantee ledger do not consume even a single box.
    require(not any(row.get('zixuan_token_cond') for _, row, _ in selected), 6)
    return selected


def _festival(world, selected):
    engine = getattr(world, 'festivals', None)
    if engine is not None:
        catalog = engine.catalog
    else:
        # An absent event engine must not turn festival goods into free boxes.
        from .p12_festival_catalog import Catalog
        from .tw_data import generation_index
        catalog = generation_index(world.tw, 'inventory.festival', None, lambda: Catalog(world.tw))
    return any(row['no'] in catalog.boxes.values() or catalog.box_shop(row['no']) is not None
               for _, row, _ in selected)


async def festival_batch_locked(world, player, state, ids, counts):
    # Only inspect the route here. A repeated ordinary frame can arrive
    # after its sources have been consumed and must reach its receipt.
    if type(ids) is not list or not 0 < len(ids) <= 5:
        return False
    engine = getattr(world, 'festivals', None)
    if not engine:
        return False
    for raw in ids:
        stack = state.get(NORMAL, {}).get(_key(raw, stacks.BAD_ID))
        no = stack.get('No') if isinstance(stack, dict) else None
        if no in engine.catalog.boxes.values() or engine.catalog.box_shop(no) is not None:
            break
    else:
        return False
    selected = _selections(world, state, ids, counts)
    no = selected[0][1]['no']
    # One event ledger and one eligibility check for the entire request.
    require(all(row['no'] == no for _, row, _ in selected), stacks.BAD_INPUT)
    sources = tuple((key, count) for key, _, count in selected)
    key = sources[0][0] if len(sources) == 1 else sources
    handled = await world.festivals.use_box_locked(player, key, no, sum(counts))
    require(handled, stacks.BAD_ITEM)
    return True


def use_multi(world, state, ids, counts, *, player=None, effects=None, now=None):
    selected = _selections(world, state, ids, counts)
    require(not _festival(world, selected), stacks.BAD_ITEM)
    tw, base = world.tw, state['base']
    now = trade.clock() if now is None else now
    try:
        trial = deepcopy(state)
        selected = consumables.limit_experience(world, trial, selected, now)
        award = consumables.inventory_boxes(tw, ((r, n) for _, r, n in selected), base['level'],
                                            player, school=base.get('school'))
        if award.funds and effects is None:
            raise mail.MailError('guild commit required')
        # Include all touched bags and ledgers in the isolated draft, even
        # for service callers that are outside World.change_locked.
        for key, row, count in selected:
            root = destination(tw, row['no'])
            consumables._deduct(trial, key, row['no'], count, root=root)
        informs = []
        award.apply(world, trial, informs=informs, now=now)
        if effects is not None:
            effects.update(award=award, informs=informs)
        state.update(trial)
    except (ValueError, TypeError) as exc:
        raise Refused(consumables._reward_error(exc), {'No': selected[0][1]['no']}) from None
    return {'No': selected[0][1]['no']}


# daily_buy_main.py:159,245,252,261 reads shopping_cart_sales and chooses
# the greatest qualifying threshold from shopping_cart_rebate. The 05:00
# reset and single batch limit are confirmed by shopping_cart_conf[1].info.
CART_ID, CART_MONEY, CART_LIMIT = 121963, 121964, 121965
CART_PRICE, CART_CONFIG, CART_USED = 121966, 121967, 121971


def refresh_cart(state, tw, now):
    """Call at login and the daily refresh so the UI permits a new batch."""
    cart = state['activity_info']['shopping_cart']
    last = cart.get('_refresh_ts')
    if last is None:
        cart['_refresh_ts'] = now
    elif day_play.game_day(tw, now) > day_play.game_day(tw, last):
        if cart['sale_map']:
            cart['last_sales'] = cart['sale_map']
        cart['sale_map'] = {}
        cart['_refresh_ts'] = now
        state['base'].get('festival_coins', {}).pop(tw.get('shopping_cart_conf', 1)['daily_jifen'], None)
    return cart


def settle(world, state, selected, now):
    """daily_buy_service.py:18,65,116 / daily_buy_gouwuche.py:86,112.
    The client supplies quantities only. Do not accept any displayed price.
    SERVER_DRAFT_POLICY: deliver one stuff_display item per unit. No separate
    reward reference is present. Keep box goods for opening. Record gross
    qualifying spend, debit free diamonds first as in services.mall._charge.
    """
    from . import mall
    tw, base = world.tw, state['base']
    conf = tw.get('shopping_cart_conf', 1)
    sales = tw.rows['shopping_cart_sales']
    token = conf['daily_jifen']
    require(conf['gwc_num'] == 1 and positive(token), CART_CONFIG)
    require(type(selected) is dict and 0 < len(selected) <= len(sales), CART_ID)
    cart = refresh_cart(state, tw, now)
    require(not cart['sale_map'], CART_USED)
    gross, items = 0, {}
    for sale_id, count in selected.items():
        require(type(sale_id) is int and sale_id in sales, CART_ID)
        row = sales[sale_id]
        number, price, limit = row['stuff_display'], row['price'], row['limit_num']
        require(positive(number) and positive(price) and positive(limit), CART_CONFIG)
        require(positive(count) and count <= limit, CART_LIMIT)
        gross += price * count
        items[number] = items.get(number, 0) + count
    total = base.get('festival_coins', {}).get(token, 0) + gross
    thresholds = tw.rows['shopping_cart_rebate'].values()
    rebate = max((row for row in thresholds if total >= row['yuanbao_cost']),
                 key=lambda row: row['yuanbao_cost'], default=None)
    cost = gross - (rebate['reward_yuanbao'] if rebate else 0)
    require(positive(cost) and total <= mail.INT64_MAX, CART_PRICE)
    require(mall._available(base, 0) >= cost, CART_MONEY)
    try:
        bag_disposal.grant_reward(world, state, {'stuffs': items})
    except FieldError as exc:
        raise Refused(FULL if exc.reason in ('bag_full', 'over_limit') else CART_CONFIG) from None
    except (TableError, mail.MailError):
        raise Refused(CART_CONFIG) from None
    free, paid = base.get('free_diamond', 0), base.get('diamond', 0)
    mall._charge(base, 0, cost)
    base.setdefault('festival_coins', {})[token] = total
    cart['sale_map'] = dict(selected)
    # Private checkpoint evidence only. Keep the protocol callback unchanged.
    return dict(sales=dict(selected), gross=gross, rebate=gross - cost,
                free_diamond=free - base['free_diamond'], diamond=paid - base['diamond'],
                stuffs=items)


def _destination(kind):
    return {'normal': NORMAL, 'diamond': GEM, 'equip': equipment.BAG}.get(kind, kind)


def _overflow_item(state, tw, encoded, amount, now):
    """Fill real slots first. TempBag.add_by_no:65 never wraps into old slots."""
    kind = mail.item_kind(tw, encoded)
    if kind == 'task' or kind in GRANT_BAGS and kind not in SOURCES:
        # No bank detail schema for these tabs. Never spill into the ordinary bag.
        mail.grant_item(state, tw, encoded, amount)
        return 0
    source = _destination(kind)
    if source not in SOURCES or source not in state:
        raise mail.MailError('unknown target bag')
    no, bind = mail.split_item(tw, encoded)
    bag = state[source]
    row = _template(tw, source, no)
    size = row.get('wraplimit', 1)
    stacks_here = list(entries(bag))
    held = [item for _, item in stacks_here if item['No'] == no]
    if (amount > row.get('cycle_max_num', amount)
            or row.get('carry_max_num') and
            amount + sum(item.get('wrap_count', 1) for item in held) > row['carry_max_num']):
        raise FieldError((source,), 'over_limit')
    free = max(0, bag['capacity'] - len(stacks_here)) * size
    identity = stacks._identity(dict(No=no, bind=bind))
    if size > 1:
        free += sum(size - item['wrap_count'] for item in held
                    if stacks._identity(item) == identity)
    direct = min(amount, free)
    if direct > 0:
        mail.grant_item(state, tw, encoded, direct)
        amount -= direct
    if not amount:
        return 0

    temp = state[TEMP]
    used = sum(1 for _ in entries(temp))
    while used < TEMP_CAP and amount:
        key = uuid4().hex[:24]
        if next(_owners(state, key), None) is not None:
            raise FieldError((TEMP,), 'instance_conflict')
        units = min(size, amount)
        if source == equipment.BAG:
            item = equipment._entry(row)
            if bind:
                item['bind'] = 1
        else:
            item = dict(No=no, wrap_count=units)
            if bind:
                item['bind'] = 1
        temp[key] = {'index': now, source: item}
        amount -= units
        used += 1
    temp['count'] = used
    return amount


def _mail_packs(state, tw, items):
    """SERVER_DRAFT_POLICY: each attachment must fit into cleared destination bags.

    Account for partial stacks and for bound copies taking distinct slots.
    Keep different item kinds together until one of their bags is exhausted.
    """
    used, current = {}, {}
    for encoded, amount in sorted(items.items()):
        source = _destination(mail.item_kind(tw, encoded))
        no, _ = mail.split_item(tw, encoded)
        size = _template(tw, source, no).get('wraplimit', 1)
        capacity = state[source]['capacity']
        if not positive(capacity) or not positive(amount):
            raise FieldError((source,), 'invalid_grant')
        while amount:
            space = capacity - used.get(source, 0)
            if not space:
                yield current
                used, current = {}, {}
                space = capacity
            count = min(space * size, amount)
            current[encoded] = count
            used[source] = used.get(source, 0) + (count + size - 1) // size
            amount -= count
    if current:
        yield current


class Overflow:
    """Server-earned awards only. Shopping, manual uses and mail claims remain strict.

    TW text_msg[113001] sends excess awards to TempBag. temp_bag_pc.py:58
    displays text_msg[109005] on a mail overflow. No dedicated overflow
    template was found. SERVER_DRAFT_POLICY: generic system mail, title and
    sender per fuben_emails[1], text_msg[109005] as body, ordinary mail TTL.
    Pass a unique business operation to World.change_locked and this object,
    call apply on its draft and commit inside its extra_commit. Announce the
    returned messages only after a successful checkpoint. Mail watch owns
    inbox delivery, including retries on the next login.
    """

    def __init__(self, world, character_id, operation, now):
        if type(operation) is not str or not operation or type(now) is not int:
            raise mail.MailError('missing grant operation or timestamp')
        self.world = world
        self.owner = mail.owner_key(character_id)
        self.operation = operation
        self.now = now
        self.records = []

    def apply(self, state, reward):
        tw = self.world.tw
        if set(reward) - {'stuffs', 'tokens', 'exp'}:
            raise mail.MailError('unsupported reward component')
        canonical = mail.normalize_reward(tw, reward, catalog_tokens=True)
        if not canonical:
            raise mail.MailError('empty award')
        draft = deepcopy(state)
        items = canonical.pop('stuffs', ())
        mail.apply_reward(self.world, draft, canonical)
        remainders = {}
        for number, count in items:
            left = _overflow_item(draft, tw, number, count, self.now)
            if left:
                remainders[number] = left
        # Only the portion delivered directly to inventory is new here.
        # TempBag retrieval is a move and mailed attachments are still pending.
        bag_disposal.apply_recycle(draft, tw, bag_disposal.recycle_sources(state))
        if remainders:
            records = []
            for n, pack in enumerate(_mail_packs(draft, tw, remainders), len(self.records)):
                key = f'item.overflow.{self.owner}.{n}.{self.operation}'
                records.append(mail.prepare_record(
                    tw, self.owner, title='系统邮件', content='临时包裹已满，溢出道具已发到邮箱，请及时取回。',
                    reward={'stuffs': pack}, source='item_overflow', idempotency_key=key, now=self.now))
            self.records.extend(records)
        for root in ('base', TEMP, *GRANT_BAGS, equipment.BAG, equipment.WORN):
            if root in draft:
                if root == 'base':
                    state[root].clear()
                    state[root].update(draft[root])
                else:
                    state[root] = draft[root]
        return state

    def commit(self, db, entity, projection):
        if self.records and mail.owner_key(entity) != self.owner:
            raise mail.MailError('wrong overflow mail owner')
        for record in self.records:
            mail.insert_prepared_in_transaction(db, record)

    def messages(self):
        return [('rpc_temp_bag', 'on_bag_full', 0, {})] if self.records else []
