"""TW 63.1.1.79 — growth, story, equipment and local trading. server-only draft.

All asset mutations here run on the detached World.change_locked copy. The
matching SQLite update uses extra_commit on that same transaction. No network,
HTTP search, client-supplied balances, outcome rolls or remote hosts.
"""
from bisect import bisect_right
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import math
from uuid import uuid4

from hjyy.storage import trade as store
from hjyy.sync import p12_growth_trade as props
from hjyy.sync.equipment import WORN
from . import day_play, diamonds, equip_gems, equip_upgrade, item_routing, money_exchange
from . import p10_shenbing as artifact
from . import secret_book, shop, silver_bank, trade
from .tables import positive
from .task_items import NORMAL_BAG, item_entries
from .tw_data import generation_index

Refused = trade.Refused
require = artifact.require
INVALID = shop.INVALID
# common/errcode.py:1526–1537,1713–1718. Other codes use existing named contracts.
PRICE, COUNT, QUOTA, OUT, SELF, NO_FILL, TAKE_FIRST, NO_PURCHASE = (
    260402, 260403, 260404, 260405, 260406, 260408, 260409, 260410)
EXCHANGE_LACK = 20403
SHOPS = {k.name: k for k in (trade.PEDDLER, trade.MARKET)}
ORDER_METHODS = ('pub_purchase', 'pub_sell', 'end_pub_purchase', 'get_pub_reward')


def _id(value, error=INVALID):
    key = trade.text_id(value)
    require(key, error)
    return key


def _flag(value):
    require(type(value) in (int, bool) and value in (0, 1), INVALID)
    return bool(value)


def _next_week(tw, now):
    # The two qiugou_page controllers both read the weekly count from market_data.
    day = day_play.game_day(tw, now)
    next_day = day + timedelta(days=7 - day.weekday())
    hms = tw.get('refresh_config', 1)['default_refresh_time']
    return int(datetime(next_day.year, next_day.month, next_day.day, *hms,
                        tzinfo=day_play.TZ).timestamp())


def _quota(db, owner, now):
    return db.execute('SELECT COUNT(*) FROM p12_purchase WHERE buyer=? AND refresh_ts>?',
                      (owner, now)).fetchone()[0]


def project_purchases(db, kind, owner, root):
    """Overlay the private stall view on login and after unrelated P6 trades.

    SaleServiceBase:166–175,558–573 and market_qiugou_tab:75–104. P6 tests
    can still use their isolated legacy schema without migration 016.
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='p12_purchase'").fetchone():
        return root
    view = {}
    if kind is trade.MARKET:
        count = _quota(db, owner, trade.clock())
        if count:
            view['pub_times'] = count
    for req, no, price, remaining, ts, days, filled in db.execute("""
            SELECT p.req_id,p.stuff_no,p.price,p.remaining,p.ts,p.pub_days,f.quantity
            FROM p12_purchase p LEFT JOIN p12_purchase_fill f
                ON p.req_id=f.req_id AND f.claimed=0
            WHERE p.shop=? AND p.buyer=? AND p.closed=0
            ORDER BY p.ts,p.req_id,f.id""", (kind.name, owner)):
        if req not in view:
            view[req] = dict(req_id=req, No=no, price=price, wc=remaining, ts=ts, pub_days=days,
                             delay=0, buy_sales=[])
        if filled:
            view[req]['buy_sales'].append({'count': filled})
    root['pub_purchase'] = view
    return root


def _purchase_data(db, kind, key):
    result = db.execute("""SELECT buyer,stuff_no,price,remaining,ts,pub_days,revision
            FROM p12_purchase WHERE req_id=? AND shop=? AND closed=0""", (key, kind.name)).fetchone()
    if result is None:
        return None, ()
    fields = ('buyer', 'no', 'price', 'remaining', 'ts', 'days', 'revision')
    fills = list(db.execute("""SELECT bag,item,quantity FROM p12_purchase_fill
            WHERE req_id=? AND claimed=0 ORDER BY id""", (key,)))
    return dict(zip(fields, result)), fills


def _rounded(value):
    # Python 2 round on nonnegative prices, with decimal table rates.
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _purchase_price(state, tw, kind, no, price, cfg):
    """peddler_qiugou_page:149–165,206–209 and market_qiugou_page:115–130.

    SERVER_DRAFT_POLICY: local ordinary goods only. These hosts never opt
    into the cross-server board (SaleServiceBase:500–526,551–556). Its 1,966
    if_buying peddler rows all require serve_level=160. Do not reinterpret
    those rows as low-level local offers or publish any order externally.
    """
    require(positive(no), NO_PURCHASE)
    row = tw.rows[kind.items].get(no)
    require(row and row['stuff_no'] == no and not row.get('sell_all')
            and not row.get('serve_level') and row.get('stuff_level', 0) <= min(129, state['base']['level']),
            NO_PURCHASE)
    item = tw.rows['stuff_items'].get(no)
    require(item and item.get('wraplimit', 1) > 0 and not item.get('forbid_trade')
            and tw.rows['stuff_item_no_to_type'].get(no, {}).get('stuff_type') != 3113
            and not item.get('cycle_max_num') and not diamonds.is_diamond(tw, no)
            and not artifact.bag_for(tw, no) and no not in tw.rows['equips']
            and no not in tw.rows['bind_items'] and no < day_play.BIND_OFFSET
            and min(129, state['base']['level']) >= item.get('level_require', 0), NO_PURCHASE)
    require(trade.is_int(price, 1, trade.MARKET_PRICE_MAX), PRICE)
    if kind is trade.MARKET:
        low, high = cfg['black_updown']
        seed = row['init_price']
        require(max(1, int(low * seed)) <= price <= int(high * seed), PRICE)
    else:
        down, up, step = (int(x * 100) for x in cfg['buying_area'])
        seed = row.get('sell_all_price') or row['price']
        require(price in {_rounded(Decimal(seed) * (100 + i * step) / 100)
                          for i in range(-((down + step - 1) // step), (up + step - 1) // step + 1)},
                PRICE)


class Purchase:
    """One actor owns one side of a transaction. Escrow holds the other side.

    sale_service_base.py:91–110 transports pub_days, is_unpub, req_id.
    peddler_qiugou_sell_detail:28,63–68 and market_qiugou_sell_detail:27,44–49
    use the buyer's pid/host, per-unit round(price*(1-rate)) and count.
    SERVER_DRAFT_POLICY: settle synchronously on the local host. Never lock
    both actors. Charge the duration fee once and refund only unfilled units.
    Wait for a separate buyer claim. A full bag leaves the fills untouched.
    """
    def __init__(self, tw, kind, event, owner, now, bound):
        self.tw, self.kind, self.event = tw, kind, event
        self.owner, self.now, self.bound = owner, now, bound
        self.cfg = tw.get('sale_pub_purchase_misc', 1)
        self.order = None
        self.notify = None

    async def prepare(self, app, args):
        if self.event == 'pub_purchase':
            self.key = uuid4().hex[:24]
            return
        if self.event == 'pub_sell':
            _, _, _, pid, host, other = args
            require(type(other) is dict and other.keys() == {'req_id'}
                    and type(host) is int and host == app.config.server_id,
                    NO_PURCHASE)
            self.key = _id(other.get('req_id'), OUT)
            try:
                self.buyer = app.codec.parse(pid)
            except ValueError:
                raise Refused(NO_PURCHASE) from None
        else:
            self.key = _id(args[0], OUT)
        self.order, self.fills = await app.db.chat(_purchase_data, self.kind, self.key)

    def change(self, state, args):
        require(state['base']['level'] >= trade.setting(self.tw, self.kind)['level_condition'],
                trade.ERR_LACK_LEVEL)
        if self.event == 'pub_purchase':
            return self.publish(state, *args)
        require(self.order is not None, OUT)
        if self.event == 'pub_sell':
            return self.sell(state, *args)
        order = self.order
        require(order['buyer'] == self.owner, OUT)
        if self.event == 'end_pub_purchase':
            other = args[1]
            require(type(other) is dict and other.keys() <= {'is_unpub'}, INVALID)
            manual = _flag(other.get('is_unpub', 1))
            require(manual or self.expired(), INVALID)
            require(not self.fills, TAKE_FIRST)
            trade.credit(state, self.kind.cost, order['remaining'] * order['price'])
        else:
            require(self.fills, NO_FILL)
            quantity = 0
            for bag, raw, count in self.fills:
                item = store.unpack(raw)
                require(bag == 'normal' and item['No'] == order['no'], NO_FILL)
                quantity += count
            trade.grant_items(state, self.tw, {order['no']: quantity}, self.bound)
        return {'req_id': self.key}

    def expired(self):
        return self.now > self.order['ts'] + self.order['days'] * 86400

    def publish(self, state, no, count, price, other):
        require(type(other) is dict and other.keys() == {'pub_days'} and positive(other['pub_days']), INVALID)
        days = other['pub_days']
        fee = next((r for r in self.cfg['time_cost'] if r[0] == days), None)
        require(fee, INVALID)
        require(trade.is_int(count, 1, self.cfg['bumber_limit']), COUNT)
        _purchase_price(state, self.tw, self.kind, no, price, self.cfg)
        trade.debit(state, self.kind.cost, count * price)
        trade.debit(state, fee[1], fee[2])
        self.post = (self.key, self.kind.name, self.owner, no, price, count, count,
                     self.now, days, _next_week(self.tw, self.now))
        return {'req_id': self.key}

    def sell(self, state, raw, count, price, _pid, _host, _other):
        row = self.order
        require(self.buyer == row['buyer'] and not self.expired(), OUT)
        require(self.owner != self.buyer, SELF)
        require(trade.is_int(count, 1, row['remaining']), COUNT)
        require(positive(price) and price == row['price'], PRICE)
        key = _id(raw, trade.ERR_NO_STUFF)
        item = state.get(trade.destination(self.tw, row['no']), {}).get(key)
        require(item and item['No'] == row['no'] and item.get('ts_sale_lock', 0) <= self.now,
                trade.ERR_NO_STUFF)
        _purchase_price(state, self.tw, self.kind, item['No'], price, self.cfg)
        bag, sold = trade.take_from_bag(state, self.tw, self.kind, key, count)
        require(bag == 'normal' and sold['No'] == row['no'], NO_PURCHASE)
        income = _rounded(Decimal(price) * (1 - Decimal(str(self.cfg['rate'])))) * count
        trade.credit(state, self.kind.cost, income)
        self.fill = self.key, self.owner, self.now, count, income, bag, store.pack(sold)
        self.notify = self.buyer
        return dict(req_id=self.key, price=price, count=count)

    def commit(self, db, actor, _saved):
        require(actor == self.owner, INVALID)
        if self.event == 'pub_purchase':
            require(_quota(db, actor, self.now) < self.cfg['buying_limit'], QUOTA)
            db.execute("""INSERT INTO p12_purchase
                (req_id,shop,buyer,stuff_no,price,quantity,remaining,ts,pub_days,refresh_ts)
                VALUES(?,?,?,?,?,?,?,?,?,?)""", self.post)
        elif self.event == 'pub_sell':
            count = self.fill[3]
            sold = db.execute("""UPDATE p12_purchase SET remaining=remaining-?,revision=revision+1
                WHERE req_id=? AND shop=? AND buyer=? AND closed=0 AND remaining>=?
                  AND stuff_no=? AND price=? AND ts+pub_days*86400>=?""",
                (count, self.key, self.kind.name, self.buyer, count,
                 self.order['no'], self.order['price'], self.now))
            require(sold.rowcount == 1, OUT)
            db.execute("""INSERT INTO p12_purchase_fill
                (req_id,seller,ts,quantity,income,bag,item) VALUES(?,?,?,?,?,?,?)""", self.fill)
        else:
            claim = self.event == 'get_pub_reward'
            closed = int(not claim or not self.order['remaining'])
            changed = db.execute("""UPDATE p12_purchase SET closed=?,revision=revision+1
                WHERE req_id=? AND shop=? AND buyer=? AND closed=0 AND revision=?""",
                (closed, self.key, self.kind.name, actor, self.order['revision']))
            require(changed.rowcount == 1, OUT)
            if claim:
                update = db.execute("""UPDATE p12_purchase_fill SET claimed=1
                    WHERE req_id=? AND claimed=0""", (self.key,))
                require(update.rowcount == len(self.fills), NO_FILL)


def _shop_parents(npc):
    # npc_func.start_to_transacting:642–657. Function 13 opens a shop parent.
    for key, function in npc.items():
        if function == 13 and key.startswith('button_') and key.endswith('_function'):
            params = npc.get(key.removesuffix('function') + 'params', ())
            if len(params) == 1:
                yield params[0]


def _smith(tw):
    """homeland_armory_qingtie:38 uses exchange way 1. The refund currency
    selects a unique token parent and NPC. Only that NPC's own child shops
    may issue XinDe stacks. Never let a shop number impersonate the NPC.
    """
    def build():
        coins = {v['coin_id'] for v in tw.rows['stuff_exchange_money'].values()
                 if v['data_group'] == 1}
        require(len(coins) == 1, shop.FORBIDDEN)
        coin, = coins
        parents = tw.rows['npcshop_parent_types']
        sources = {k for k, v in parents.items() if v.get('show_token_id') == (coin,)}
        vendors = [(n, npc) for n, npc in tw.rows['npcs'].items()
                   if not sources.isdisjoint(_shop_parents(npc))]
        require(len(vendors) == 1 and coin in tw.rows['wealth_token_definition'], shop.FORBIDDEN)
        vendor, npc = vendors[0]
        shops = {}
        for parent in _shop_parents(npc):
            for child in parents[parent]['child_types']:
                number = child['type_id']
                spec = tw.get('npcshop_sub_types', number)
                require(spec['npcshop_type'] == parent and spec['npcshop_no'] == number,
                        shop.FORBIDDEN)
                paid = parent in sources
                require(paid not in shops and paid == (spec.get('show_token_id') == (coin,)),
                        shop.FORBIDDEN)
                shops[paid] = number
        require(len(shops) == 2, shop.FORBIDDEN)
        return vendor, coin, shops[True], shops[False]
    return generation_index(tw, 'exchange.smith', None, build)


def _vendor(tw, vendor, target, count, material, cost):
    smith, coin, iron_shop, notes = _smith(tw)
    if vendor == smith:
        return iron_shop if material == coin else notes
    require(vendor not in (notes, iron_shop) and material != coin, shop.FORBIDDEN)
    # SERVER_DRAFT_POLICY: for plain local exchange counters with no NPC
    # record, accept only the native shop number and its indexed recipe.
    # An actual NPC must authorize all four transaction parameters.
    npc = tw.rows['npcs'].get(vendor)
    if not npc:
        return vendor
    require(any(npc.get(f'button_{n}_function') == 21 and
                npc.get(f'button_{n}_params') == (material, cost, target, count)
                for n in range(1, 7)), shop.FORBIDDEN)
    return tw.get('npcshop_items', tw.get('npcshop_no_index', target)['goods_no'])['npcshop_np']


def _npc_goods(tw, shop_no, target, material):
    """misc.get_npcshop_item_by_No:303–317, NpcshopService:334–368.

    Resolve by both indices. The default goods_no is not necessarily the
    requested store's row. Refuse ambiguous recipes and multi-currency rows.
    """
    index = tw.rows['npcshop_no_index'].get(target)
    goods = tw.rows['npcshop_stuffs'].get(target)
    group = tw.rows['npcshop_type_items'].get(shop_no)
    require(index and goods and group and index['prop_equip_no'] == goods['stuff_no'] == target
            and index['goods_no'] in goods['items_no'] and group['type_id'] == shop_no, shop.FORBIDDEN)
    rows = [tw.get('npcshop_items', k) for k in goods['items_no'] if k in group['items_no']]
    rows = [r for r in rows if r.get('npcshop_np') == shop_no and r['prop_equip_no'] == target
            and r.get('currency_type') == material]
    require(len(rows) == 1, shop.FORBIDDEN)
    row = rows[0]
    require(row.keys() <= shop.COLUMNS and positive(row.get('price'))
            and row.get('limit_time') in (1, 7, 9999) and positive(row.get('limit_max')), shop.FORBIDDEN)
    return row


def _voucher(tw, material, row, item, bind):
    """SERVER_DRAFT_POLICY: the shop indices authorize the exact cost and
    product. A preview alone never grants anything. Fixed previews may also
    contain normal boxes. Random previews require a bound stack.
    """
    source = tw.rows['stuff_items'].get(material, {})
    preview = tw.rows['rewards'].get(source.get('item_box'), {})
    button = tw.rows['stuff_button_config'].get(source.get('click_button_config'), {})
    if (preview.get('source_no')
            or button.get('button1_function') != 60 or not source.get('link_item')):
        return False
    target = row['prop_equip_no']
    if target in preview.get('fixed_rewards_display', ()):
        # Fixed previews include unbound normal boxes as well as bound
        # meridian items. Match the exact raw (including binding) number.
        source_bag = item_routing.destination(tw, material)
        target_bag = item_routing.destination(tw, item['no'])
        return source_bag != NORMAL_BAG and (target_bag == NORMAL_BAG or bind and source_bag == target_bag)
    if not bind:
        return False
    if target in preview.get('random_rewards_display', ()):
        if item_routing.is_secret(item):
            # Only a pure fragment voucher leading to an actual NPC counter.
            # A book, mixed box or scripted selector has a separate contract.
            params = button.get('button1_param', ())
            if len(params) != 1:
                return False
            npc = tw.rows['goto_btn_config'].get(params[0], {}).get('npc_id')
            parent = tw.get('npcshop_sub_types', row['npcshop_np'])['npcshop_type']
            if parent not in _shop_parents(tw.rows['npcs'].get(npc, {})) or item['subtype'] != 21:
                return False
        for raw in preview['random_rewards_display']:
            number, bound = day_play.split_bound(raw, tw)
            other = tw.rows['stuff_items'].get(number, {})
            if not bound or (other.get('type'), other.get('subtype')) != (item['type'], item['subtype']):
                return False
        return True
    return (item_routing.destination(tw, material) == item_routing.destination(tw, item['no'])
            and any(raw == target and amount == 1 and weight > 0
                    for pool in preview.get('random_stuff_list', ()) for raw, amount, weight in pool))


def refresh_shop(state, tw, now):
    shop.refresh_shop(state, tw, now)
    if 'yayun_shop_data' in state:
        from .p8_achieve_book import refresh_yayun_shop
        refresh_yayun_shop(state, tw, now)


def _grant_notes(state, tw, row, amount, real, bind):
    """Keep paid and gifted stacks separate. The refund cannot exceed the
    paid quantity in this exact stack, even if another grant shares its No.
    """
    smith, coin, _, _ = _smith(tw)
    bag = state[props.XINDE]
    item = tw.get('stuff_items', real)
    limits = tw.get('stuff_config', 17)
    require(item['subtype'] in limits['item_subtype'] and
            bag['capacity'] <= limits['num_cap'], shop.FORBIDDEN)
    size = item.get('wraplimit', 1)
    used = {r['index'] for _, r in item_entries(bag)}
    for idx in range(1, bag['capacity'] + 1):
        if idx in used:
            continue
        count = min(amount, size)
        entry = dict(No=real, wrap_count=count, index=idx, bind=bind)
        if row['currency_type'] == coin:
            entry.update(_paid_npc=smith, _goods=row['goods_no'], _price=row['price'], _paid_count=count)
        bag[uuid4().hex[:24]] = entry
        amount -= count
        if not amount:
            return
    raise Refused(trade.ERR_BAG_TOO_FULL)


def npc_exchange(state, tw, args, now, bound):
    """NpcshopService:264–267. SERVER_DRAFT_POLICY: the single local vendor
    uses the same level, opening, daily/weekly/lifetime cap and checkpoint
    checks as ordinary purchases. No multi-currency or conditional goods.
    """
    vendor, target, count, material, cost = args
    require(all(positive(i) for i in args), INVALID)
    shop_no = _vendor(tw, *args)
    row = _npc_goods(tw, shop_no, target, material)
    require(target != material and cost == row['price'] * count, shop.FORBIDDEN)
    opening = tw.get('npcshop_open_time', shop_no)
    require(opening.get('npcshop_no') == shop_no and len(opening) == 1, shop.CLOSED)
    real, bind = day_play.split_bound(target, tw)
    item = tw.rows['stuff_items'].get(real)
    require(item and not item.get('cycle_max_num') and real != material, shop.FORBIDDEN)
    route = tw.get('stuff_item_no_to_type', real)['stuff_type']
    smith, coin, _, _ = _smith(tw)
    notes = item_routing.destination(tw, real) == props.XINDE
    require(notes == (vendor == smith), shop.FORBIDDEN)
    voucher = not notes and _voucher(tw, material, row, item, bind)
    require(notes or route == 3 or voucher, shop.FORBIDDEN)
    base = state['base']
    require(min(129, base['level']) >= max(row.get('level_limit', 0), item.get('level_require', 0)),
            shop.LEVEL)
    refresh_shop(state, tw, now)
    key = row['goods_no']
    bought = state[shop.SHOP].get(key, {}).get('count', 0)
    require(bought + count <= row['limit_max'], shop.LIMIT)
    if material == coin:
        require(vendor == smith and base.get('weapon_coins', 0) >= cost, EXCHANGE_LACK)
        base['weapon_coins'] -= cost
    elif voucher:
        source = item_routing.destination(tw, material)
        for root in {source, NORMAL_BAG}:
            for instance, stack in item_entries(state.get(root, {})):
                if stack['No'] == material:
                    require(list(artifact._owners(state, instance)) == [root], INVALID)
        require(item_routing.consume_material(state, tw, material, cost), EXCHANGE_LACK)
    else:
        require(material in tw.rows['stuff_items'], shop.FORBIDDEN)
        artifact._consume(state, tw, material, cost, EXCHANGE_LACK)
    if notes:
        _grant_notes(state, tw, row, count, real, bind)
    else:
        trade.grant_items(state, tw, {target: count}, bound)
    state[shop.SHOP][key] = dict(ID=key, count=bought + count, ts_refresh=now)
    return {}


def silver_to(state, tw, args, now):
    """money_exchange_service:32–40 and money_consts:15,16,34,264.

    The localdb choice is a priority, not a second source of silver. Withdraw
    only the part needed from the bank, through its existing daily cap. Check
    both rates against money_exchange_rate before combining the wallets.
    """
    target, source, n = args
    require(all(type(i) is int for i in args) and 0 < n < 2**31, INVALID)
    bank, silver = trade.TYPE_BANK_SILVER, trade.TYPE_SILVER
    ratio = money_exchange._rate(tw, target, source)
    require(source in (silver, bank) and target in money_exchange.DEST_WALLETS and ratio
            and ratio == money_exchange._rate(tw, target, silver)
            and ratio == money_exchange._rate(tw, target, bank), money_exchange.ERR_MONEY_EXCHANGE_CANNOT)
    cash, deposit = trade.money(state, silver), trade.money(state, bank)
    require(cash + deposit >= n, trade.ERR_LACK_SILVER)
    needed = min(deposit, n) if source == bank else max(0, n - cash)
    if needed:
        if code := silver_bank.withdraw(state, tw, needed, now):
            raise Refused(code)
    trade.debit(state, silver, n)
    earned = int(n * ratio)
    require(earned > 0, INVALID)
    trade.credit(state, target, earned)
    return dict(to_type=target, from_type=source, from_num=n, to_num=earned)


def recycle(state, tw, args, multi):
    """secret_book_service:251–258, common_exchange_stuff_shop:939–982.
    imp_stuffs:14 uses ACTION_EXCHANGE_STUFF2MONEY=19 (stuff_consts:275).

    homeland_armory_qingtie:38 opens shop_type=1. The client indexes
    stuff_exchange_money by (No, shop_type, bind) at :725–759. These
    200 recipes allow 意韵心得 from other sources to fund the first purchase.
    Keep the previous draft's verified smith refunds separate.
    Neither a return nor an expired quota window restores purchase limits.
    """
    way = args[0]
    require(type(way) is int and way == 1, shop.CANNOT_SELL)
    selected = args[1] if multi else {_id(args[1], shop.BAD_ID): args[2]}
    require(type(selected) is dict and selected, shop.BAD_COUNT)
    normalized, total = {}, 0
    smith, coin, iron_shop, _ = _smith(tw)
    bag = state[props.XINDE]
    for raw, n in selected.items():
        key = _id(raw, shop.BAD_ID)
        require(key not in normalized and positive(n), shop.BAD_COUNT)
        stack = bag.get(key)
        require(stack, shop.BAD_ID)
        require(stack['wrap_count'] >= n, shop.BAD_COUNT)
        if any(k in stack for k in ('_paid_npc', '_goods', '_paid_count', '_price')):
            require(stack.get('_paid_npc') == smith and stack.get('_goods')
                    and stack.get('_paid_count') == stack['wrap_count'], shop.CANNOT_SELL)
            row = _npc_goods(tw, iron_shop, stack['No'], coin)
            require(row['goods_no'] == stack['_goods'] and row['price'] == stack.get('_price'),
                    shop.CANNOT_SELL)
            total += n * row['price']
        else:
            recipe = (stack['No'], way, stack.get('bind', 0))
            row = tw.rows['stuff_exchange_money'].get(recipe)
            require(row and row['id'] == recipe and row['data_group'] == way
                    and row['is_bounded'] == recipe[2] and row['coin_id'] == coin
                    and positive(row['single_num']) and positive(row['coin_num'])
                    and n % row['single_num'] == 0, shop.CANNOT_SELL)
            total += n // row['single_num'] * row['coin_num']
        normalized[key] = n
    balance = state['base'].get('weapon_coins', 0) + total
    require(balance < 1 << 63, shop.CANNOT_SELL)
    for key, count in normalized.items():
        stack = bag[key]
        stack['wrap_count'] -= count
        if '_paid_count' in stack:
            stack['_paid_count'] -= count
        if not stack['wrap_count']:
            del bag[key]
    state['base']['weapon_coins'] = balance
    if multi:
        return dict(way_id=way, ID_2_count=normalized)
    return dict(way_id=way, ID=key, count=count, money=total)


class Favorites:
    """ArtifactShopService:399–418,620–641,815–829 and SaleProp:161.

    The client passes a search result as favor_data. Re-read the local
    listing (including on commit) instead of trusting its contents. A reset
    can only keep existing, live favorites. No new listings come from reset.
    """
    def __init__(self, tw, host, now):
        self.tw, self.host, self.now = tw, host, now
        self.cfg = tw.get('shenbing_sale_setting', 1)
        self.observed = {}

    def _sid(self, raw):
        if type(raw) is bytes and raw.isascii():
            raw = raw.decode('ascii')
        require(type(raw) is str, trade.ERR_SALE_SID)
        sid, sep, host = raw.partition('_')
        require(not sep or host == str(self.host), trade.ERR_SALE_SID)
        return _id(sid, trade.ERR_SALE_SID)

    async def prepare(self, app, args):
        self.codec = app.codec
        if len(args) == 3:
            raw, mark, data = args
            require(data is None or type(data) is dict, INVALID)
            if data and 'hostnum' in data:
                require(data['hostnum'] == self.host, trade.ERR_SALE_SID)
            self.keys, self.add = [self._sid(raw)], _flag(mark)
        else:
            require(type(args[0]) is list and len(args[0]) <= self.cfg['max_focus'], trade.ERR_FAVOR_LIMIT)
            self.keys = list(dict.fromkeys(self._sid(k) for k in args[0]))
            self.add = None
        if self.add is not False:
            self.observed = await app.db.chat(lambda conn: {
                k: store.listing(conn, artifact.SHOP, k) for k in self.keys})

    def _valid(self, row):
        if not row or not row['wc'] or not 0 <= self.now - row['ts'] < self.cfg['shangjia_time'] * 3600:
            return False
        sale = self.tw.rows['shenbing_sale_items'].get(row['stuff_no'])
        return bool(sale and sale == self.tw.rows['shenbing_shop_stuffs'].get(sale['id'])
                    and sale['get_price_kind'] == row['money_type']
                    and sale['stuff_no'] == row['stuff_no'])

    def change(self, state):
        artifact._shop_gate(state, self.tw, self.cfg)
        previous = [self._sid(value) for value in state[props.LOCAL]['favors']]
        if self.add is None:
            previous = [key for key in self.keys if key in previous and self._valid(self.observed[key])]
            result = {}
        else:
            key = self.keys[0]
            if self.add:
                row = self.observed[key]
                require(self._valid(row), trade.ERR_SALE_SID)
                if key not in previous:
                    require(len(previous) < self.cfg['max_focus'], trade.ERR_FAVOR_LIMIT)
                    previous.append(key)
                # ArtifactShopService._format_items:665–678 indexes pid, sale_id,
                # price, wc and ts directly. Only public gem details go here.
                item = store.unpack(row['item'])
                extra = {k: item[k] for k in ('No', 'diamond_skill', 'refine_info', 'own_skills',
                                              'enhance_level', 'enhance_progress') if k in item}
                result = {'_favor_add': dict(sale_id=key, No=row['stuff_no'], hostnum=self.host,
                                             pid=self.codec.wire(row['seller']), pname=row['seller_name'],
                                             price=row['price'], wc=row['wc'], ts=row['ts'],
                                             extra_data=extra, heat=row['heat'])}
            else:
                previous = [sid for sid in previous if sid != key]
                result = {'_favor_rm': key}
            # artifact_auction_{buy_page:616–618,sell_detial:437–439}
            # use sale_id.split('_')[0] and sid respectively.
            result.update(sale_id=f'{key}_{self.host}', sid=key)
        tagged = [f'{sid}_{self.host}' for sid in previous]
        state[props.LOCAL]['favors'] = list(tagged)
        state[props.FAVORS]['favors_id'] = tagged
        return result

    def commit(self, db, _actor, _saved):
        for sid, observed in self.observed.items():
            if self._valid(observed):
                require(store.listing(db, artifact.SHOP, sid) == observed, trade.ERR_SALE_SID)


def book_refine_spec(tw, no):
    """secret_book_refine.py:145–154,252–279. Cost and possible roll ranges.

    This is a quote, never a free roll. The separate refinement C2S isn't
    part of the fair-tournament loadout operation.
    """
    book = tw.get('secret_book', no)
    cfg = tw.get('secret_book_refine', book.get('random_mode', 1))
    options = tuple((cfg[f'item_prop_{i}'], cfg[f'item_min_{i}'], cfg[f'item_max_{i}'],
                     cfg[f'item_weight_{i}']) for i in range(1, 6) if cfg.get(f'item_weight_{i}'))
    return dict(gold=cfg['cost_refining'], pieces=(book['piece_type'], cfg['material_num']),
                options=options, weights=tuple(cfg.get(f'weight_{i}', 0) for i in range(1, 6)))


def fair_books(state, tw, mapping, now):
    """secret_book_service:82–104,161–169 uses owned ID -> slot, not book No."""
    error = secret_book.E_SECRET_BOOK_EQUIP_FAILED
    slots = secret_book._normalize_slots(mapping)
    require(slots is not None and 'fair_lunjian' in state, error)
    base, fair = state['base'], state['fair_lunjian']
    play = tw.get('play_index', tw.get('fair_lunjian', 1)['open_level_link_gameplay'])
    require(max(play['open_level'], play['require_level']) <= base['level'] <= 129
            and not state.get('combat', {}).get('in_battle'), error)
    # Reuse ordinary level, school, slot and mutual-exclusion checks without
    # changing a PvE plan, grant state or stats on tournament selection.
    books = state.get('secret_book', {})
    trial = {'base': base, 'secret_book': deepcopy(books)}
    require(secret_book.plan_save(trial, tw, 1, slots) == 0, error)
    for key in slots:
        expiry = books[key].get('expire_ts', -1)
        require(expiry == -1 or expiry > now, error)
    fair['battle_secret_books'] = slots
    fair['has_set_secret_book'] = 1
    return {}


def school_books(tw, old, new):
    """change_school_shop_secret.py:255–270 and secret_book_change.py:254–257."""
    result = {}
    data = tw.get('school_change_data', 1)
    for kind in range(4):
        src = tw.get('school_change_secret_type_to_id', f'{old}_{kind}')
        dst = tw.get('school_change_secret_type_to_id', f'{new}_{kind}')
        for row, school in ((src, old), (dst, new)):
            original = tw.get('school_change_secret', row['id'])
            require(original['school_id'] == school and original['type'] == kind, 127595)
        score = tw.get('secret_book', src['id'])['repay_score']
        title = tw.get('school_change_secret_book', score)['title']
        result[src['id']] = (dst['id'], data['secret_book_change_stuff'], data[title])
    return result


def school_swaps(tw, name, old, new, field):
    """equip_attr_service:54–93 and avatar/stuffs:1312–1337 swap both ways."""
    changes = {}
    for row in tw.rows[name].values():
        if not row.get(field):
            continue
        before, after = row.get(f'school_{old}_prop'), row.get(f'school_{new}_prop')
        require(before in row[field] and after in row[field], 150511)
        if before != after:
            changes.update({before: after, after: before})
    return changes


def school_conversion(state, tw):
    """Server-side quote for the existing change-school UI. No automatic conversion."""
    base = state['base']
    previous = base.get('school_change_info', {})
    old = previous.get('last_main_school') or previous.get('last_school')
    new = base['school']
    cfg = tw.get('school_change_data', 1)
    require(old and old != new and new in cfg['school_id'] and old in cfg['school_id'], 177027)
    require(cfg['open_level'] <= base['level'] <= 129 and not state.get('combat', {}).get('in_battle'),
            177026)
    return dict(old=old, new=new, books=school_books(tw, old, new),
                refine=school_swaps(tw, 'school_change_refine', old, new, 'prop_group'))


def plan_cost(tw, name, number):
    """equip_diamond.py:534–545 and equip_refine.py:662–666. Never equate
    the fee for a new plan with the fee for a gem transfer.
    """
    require(positive(number), INVALID)
    if name == 'diamond':
        cfg = tw.get('diamond_fangan', 1)
        free = cfg['free_diamonds_config_num']
        require(number <= cfg['diamonds_config_num'], INVALID)
        amount = 0 if number <= free else cfg['diamonds_config_unlock_price'][number - free - 1]
        return amount, ()
    require(name == 'refine' and number in tw.rows['equip_refine_plan_cost'], INVALID)
    row = tw.get('equip_refine_plan_cost', number)
    return row['open_need_tongqian'], row['open_need_item']


def _save_slots(state, tw, item):
    # avatar/diamond_fangan.py:26–36,55–62 stores subtype -> hole -> prop,level.
    plans = state.get(props.PLANS)
    if not plans or not plans.get('current_fangan'):
        return
    number = plans['current_fangan']
    require(number <= plans['max_fangan'] <= tw.get('diamond_fangan', 1)['diamonds_config_num'], INVALID)
    slots = {}
    for hole, no in item.get('diamond_info', {}).items():
        gem = tw.get('stuff_items', no)
        slots[hole] = dict(diamond_type=gem['gem_prop'], diamond_level=gem['gem_level'])
    subtype = tw.get('equips', item['No'])['subtype']
    plans.setdefault(number, {})[subtype] = slots


def transfer_gems(state, tw, args):
    """pick_stuff.py:252–273. Transfer actual sockets, never client 'extra' contents."""
    source_id, target_id, extra, callback = args
    require(type(extra) is dict and type(callback) is int, INVALID)
    source_id, target_id = _id(source_id), _id(target_id)
    require(source_id != target_id and equip_upgrade.unlocked(state, tw, 4)
            and not state.get('combat', {}).get('in_battle'), equip_upgrade.FAILED)
    source, target = (equip_upgrade.find_item(state, k.encode()) for k in (source_id, target_id))
    require(source and target and source.get('diamond_info') and not target.get('diamond_info'),
            equip_upgrade.FAILED)
    old, new = (tw.get('equips', item['No']) for item in (source, target))
    require(old['subtype'] == new['subtype'] and state['base']['level'] >= new['level_require'],
            equip_upgrade.FAILED)
    for slot, number in source['diamond_info'].items():
        require(not equip_gems._slot(tw, state, new, target, slot, number), equip_upgrade.FAILED)
    target['diamond_info'] = source.pop('diamond_info')
    if '_diamond_bind' in source:
        target['_diamond_bind'] = source.pop('_diamond_bind')
    if source_id in state[WORN]:
        _save_slots(state, tw, source)
    if target_id in state[WORN]:
        _save_slots(state, tw, target)
    return {'err': equip_upgrade.SUCCEED}


def _charge_material(state, tw, field, no, qty, now):
    """text_msg[177041], change_school_shop_gem:172–185, lsy_transform:580–589."""
    cfg = tw.get('school_change_data', 1)
    temporary = cfg[field]
    expires = datetime(*cfg[field + '_time'], tzinfo=day_play.TZ).timestamp()
    if now < expires:
        available = sum(item['wrap_count'] for root in (NORMAL_BAG, artifact.DIAMONDS)
                        for _, item in artifact.entries(state.get(root, {})) if item['No'] == temporary)
        if available:
            used = min(qty, available)
            artifact._consume(state, tw, temporary, used, equip_upgrade.NO_MATERIAL)
            qty -= used
    if qty:
        artifact._consume(state, tw, no, qty, equip_upgrade.NO_MATERIAL)


def gem_conversion(tw, old, new, selected):
    """equip_attr_manager:1005–1022. Derive the inverse from the same 24
    locked rows. No missing or ambiguous school/level/type alias is invented.
    """
    require(type(selected) is dict and selected, 177033)
    cfg, rows = tw.get('school_change_data', 1), tw.rows['school_change_diamond']
    fees, materials, totals, result = 0, 0, Counter(), {}
    for no, count in selected.items():
        require(positive(no) and no in rows, 177032)
        require(positive(count), 177033)
        row = rows[no]
        kind = row['gem_type']
        totals[kind] += count
        require(totals[kind] <= dict(cfg['max_transfer_num'])[kind], 177029)
        require(old in row['school_id'], 177032)
        targets = [dest for dest, item in rows.items() if new in item['school_id']
                   and item['gem_level'] == row['gem_level'] and item['gem_type'] == kind]
        require(len(targets) == 1, 177028)
        require(targets[0] != no, 177031)
        result[no] = targets[0]
        fees += count * row['gem_cost']
        materials += count * row['props_num']
    return result, fees, materials


def change_gems(state, tw, args, now):
    selected, worn = args
    equipped = _flag(worn)
    schools = school_conversion(state, tw)
    mapping, cost, num = gem_conversion(tw, schools['old'], schools['new'], selected)
    # All 9/10-gem rows in this build need unlock_level=160. Preserve that
    # gate even if an imported save happens to own one before the realm opens.
    for no in (*mapping, *mapping.values()):
        item = tw.get('stuff_items', no)
        require(state['base']['level'] >= item.get('unlock_level', 0) and
                state['base'].get('rebirth_level', 0) >= item.get('unlock_rebirth_level', 0), 177026)
    need = Counter(selected)
    if equipped:
        for _, gear in artifact.entries(state[WORN]):
            slots = gear.get('diamond_info', {})
            for i, no in slots.items():
                if need[no] > 0:
                    replacement = mapping[no]
                    require(not equip_gems._slot(tw, state, tw.get('equips', gear['No']),
                                                 gear, i, replacement), 177032)
                    slots[i] = replacement
                    need[no] -= 1
            _save_slots(state, tw, gear)
    else:
        bag = diamonds.DiamondItems.load(tw)
        give = Counter()
        for key, item in list(item_entries(state[diamonds.BAG])):
            no = item['No']
            if need[no] > 0:
                used = min(need[no], item['wrap_count'])
                give[mapping[no], item.get('bind', 0)] += used
                bag.consume(state, key, used)
                need[no] -= used
        for (no, bind), count in give.items():
            bag.grant(state, no, count, bind=bind)
    require(not any(need.values()), 177030)
    trade.debit(state, trade.TYPE_GOLD, cost)
    _charge_material(state, tw, 'gem_change_stuff_temporary',
                     tw.get('school_change_data', 1)['gem_change_stuff_id'], num, now)
    return {}


def dragon_change(state, tw, args, now):
    """ArtifactForgeService:258–346, lsy_transform:396–438,642–652,751–770.

    True in the second argument swaps collected levels along with the skills.
    Each group is swapped once even if multiple slots use the same pair.
    """
    artifact._gate(state, tw)
    _, gem = artifact._gem(state, args[0])
    cfg = tw.get('school_change_dragon_diamond_cost', 1)
    idx = bisect_right(cfg['lsy_score'], artifact.diamond_score(tw, gem)) - 1
    require(idx >= 0, artifact.SYS_D)
    if len(args) == 1:
        schools = school_conversion(state, tw)
        swap = school_swaps(tw, 'school_change_dragon_diamond', schools['old'], schools['new'],
                            'xilian_group_prop')
        changed = [swap.get(key, key) for key in gem['refine_info']]
        require(changed != gem['refine_info'], 150265)
        _charge_material(state, tw, 'fty_change_stuff_temporary', cfg['xilian_item'],
                         cfg['xilian_item_num'][idx], now)
        gem['refine_info'] = changed
    else:
        also_book = _flag(args[1])
        levels = state[artifact.DIAMONDS]['skill_collection']
        swaps = {}
        for slot in (0, *gem['own_skills']):
            old = artifact._skill_at(gem, slot)
            rule = tw.rows['longshouyu_skill_change'].get(old)
            if not rule:
                continue
            new = rule['id_B']
            require(any(set(row.get('skill_group_prop', ())) == {old, new}
                        for row in tw.rows['school_change_dragon_diamond'].values()), 150266)
            swaps[old] = new
            artifact._set_skill(gem, slot, new)
        require(swaps, 150266)
        if also_book:
            for left, right in {tuple(sorted(pair)) for pair in swaps.items()}:
                before, after = levels.pop(left, 1), levels.pop(right, 1)
                for k, level in ((right, before), (left, after)):
                    if level > 1:
                        require(f'{k}_{level}' in tw.rows['dragon_diamond_skill_up'], 150241)
                        levels[k] = level
        artifact._consume(state, tw, cfg['skill_item'], cfg['skill_item_num'][idx],
                          artifact.LACK_MATERIAL)
        artifact._refresh_skills(state, tw)
    return {}


def _orb(state, tw, raw, now):
    key = _id(raw, 304066)
    item = state[artifact.DIAMONDS].get(key)
    require(item and item.get('ts_sale_lock', 0) <= now and
            len(tuple(artifact._owners(state, key))) == 1, 304066)
    level = tw.get('stuff_items', item['No']).get('zlz_level')
    from . import b1_equip_combat as b1
    require(positive(level) and level in tw.rows['longshouyu_newsys_chaijie']
            and b1.orb_number(tw, level) == item['No'], 304066)
    return key, item, level


def _remove_orbs(state, amounts):
    bag = state[artifact.DIAMONDS]
    for key, quantity in amounts.items():
        require(quantity <= bag[key]['wrap_count'], 304076)
        bag[key]['wrap_count'] -= quantity
        if not bag[key]['wrap_count']:
            del bag[key]


def compose_orbs(state, tw, selection, now):
    """lsy_zlz_chongzhu:410,617–627,727–731,808–816 and text_msg 304064,304075.

    Three equal-level slots, possibly from the same stack, then operation
    count. SERVER_DRAFT_POLICY: issue the next verified grade. Only
    text_msg[304080] can add bonus copies during the promotion.
    """
    artifact._gate(state, tw)
    require(type(selection) is list and len(selection) == 4 and positive(selection[3]), INVALID)
    inputs = [_orb(state, tw, raw, now) for raw in selection[:3]]
    count, level = selection[3], inputs[0][2]
    from . import b1_equip_combat as b1
    require(all(n == level for _, _, n in inputs)
            and level + 1 in tw.rows['longshouyu_newsys_chaijie'], 304042)
    result = b1.orb_number(tw, level + 1)
    bind = int(any(item.get('bind') for _, item, _ in inputs))
    amounts = Counter()
    for key, _, _ in inputs:
        amounts[key] += count
    _remove_orbs(state, amounts)
    count += b1.orb_compose_bonus(tw, state[artifact.DIAMONDS], now, level + 1, count)
    artifact.grant(state, tw, result, count, bind=bind)
    return dict(res_diamonds={level + 1: count}, bind=bind)


def orb_socket(state, tw, action, args, now, rng=artifact.RANDOM):
    """artifact_zlz_inlay:242–251,611–691. 散去 discards only the pending
    effect (text_msg 304095), 替换 moves it into the active slot. The client
    reads hole_no from replace. A client can never supply a score.
    """
    artifact._gate(state, tw)
    ident, slot = args[-2:]
    _, weapon = artifact._artifact(state, ident)
    require(positive(slot) and slot in tw.rows['shenbing_hole_config']
            and slot in weapon['dragon_diamonds_info']
            and weapon['dragon_diamonds_info'][slot].get('hole_type') == slot, 150150)
    pending = weapon.setdefault('prob_list_new', {})
    items = weapon.setdefault('baozhu_no_new', {})
    if action == 'inlay':
        key, item, level = _orb(state, tw, args[0], now)
        from . import b1_equip_combat as b1
        # artifact_zlz_inlay:516–540 checks the displayed jade cost before submitting.
        stone, count = tw.get('longshouyu_newsys_baozhuxilian', level)['item_cost']
        artifact._consume(state, tw, stone, count, artifact.LACK_MATERIAL)
        _remove_orbs(state, {key: 1})
        pending[slot] = b1.orb_scores(tw, weapon, slot, level, rng)
        items[slot] = item['No']
    else:
        require(action in ('replace', 'remove') and pending.get(slot) and items.get(slot), 304066)
        if action == 'replace':
            weapon.setdefault('prob_list', {})[slot] = pending[slot]
            weapon.setdefault('baozhu_no', {})[slot] = items[slot]
        del pending[slot], items[slot]
    return {'hole_no': slot}


def orb_attribute(tw, worn, kind, index, value):
    """avatar/stuffs.ShenbingStuff.update_attrs:2155–2164 and text_msg
    304059: index starts at zero. 100 points add 50% of the original
    attribute, rounded up. Only applied rows in the matching hole count.
    """
    score = worn.get('prob_list', {}).get(kind, {}).get(index, 0)
    if type(score) is not int or not 1 <= score <= 100:
        return value
    scale = Decimal(str(tw.get('longshouyu_newsys_cuiling', 1)['debuff']))
    return math.ceil(value * (1 + score * scale / 100))


def valid_weapon_point(tw, school, book, ring, point):
    """BqkMisc:91–120,189–193 and bqk_consts:43–46. Attribute storage
    belongs to the exact data ring. A function node gives no numeric attrs.
    """
    weapon = tw.rows.get('bingqiku_weapons', {}).get(book)
    node = tw.rows.get('bingqiku_points', {}).get(point)
    return bool(weapon and node and weapon['school_id'] == school
                and weapon['weapon_id'] == node['weapon_id'] == book
                and node['point_id'] == point and node['point_type'] == 0
                and node['c_names'] == ring and point in weapon.get(f'c{ring}_points_data', ()))


def weapon_ring(state, tw, book, ring):
    """Return only verified point costs and progress. Respect the P9 house
    and pavilion gates. No house, skill or paid unlock is initialized here.
    """
    from . import p9_zongpai
    row = tw.get('bingqiku_weapons', book)
    school = row['school_id']
    levels = p9_zongpai.armory_access(state, tw, ring=ring)
    require(not levels, levels)
    equipped = state.get('bqk_data', {}).get(school, {}).get(book, {})
    current = equipped.get(ring, {}).get('point_data', {})
    result = {}
    for field in ('data', 'fun'):
        for point in row.get(f'c{ring}_points_{field}', ()):
            node = tw.get('bingqiku_points', point)
            require(node['weapon_id'] == book and node['c_names'] == ring, INVALID)
            result[point] = dict(cost=node.get('cost', ()), type=node['point_type'],
                                 unlocked=bool(current.get(point, {}).get('unlocked')))
    return dict(points=result, gate=p9_zongpai.armory_home(state, tw, ring=ring),
                unlocked=bool(equipped.get('unlocked')))


def _timestamp(parts):
    # DateTimeManager.from_time_list:696–698 -> timetuple_to_ts:125–138.
    # mktime normalizes month/day zero (26 end markers have 2999,0,0).
    # Do this in the archive timezone without depending on the host TZ.
    year, month, day, hour, minute, second = parts
    years, mon = divmod(month - 1, 12)
    first = datetime(year + years, mon + 1, 1, hour, minute, second, tzinfo=day_play.TZ)
    return int((first + timedelta(days=day - 1)).timestamp())


def reward_row(tw, number, now=None):
    """datam_misc:365–394 and reward_misc.check_time_switch:41–61.
    Only the first matching substitution applies. Never synthesize 350112.
    """
    original = tw.get('rewards', number)
    rows = tw.rows.get('rewards_switch_index', {}).get('index', {}).get(number, ())
    if not rows:
        return original
    now = trade.clock() if now is None else now
    for sid, window, days in rows:
        if ((window and _timestamp(window[0]) <= now < _timestamp(window[1]))
                or (days and day_play.game_day(tw, now).isoweekday() in days)):
            return tw.rows['rewards_switch'].get(sid) or original
    return original


def experience_view(tw, base, now):
    """character_property_exp_detail:69–106, ExpLevelManager:101–102.
    Rebirth_config[1].max_level=160 (HD/bin_table) is a display reference,
    never the realm cap. This panel formula does not multiply quest grants.
    """
    row = tw.get('player_max_exp', base['level'])
    cfg = tw.get('player_pursue_exp_consts', 1)
    result = dict(routine_max=row['routine_exp_max_init'], compensation_max=row['compensation_exp_max'],
                  pursue_percent=0.0)
    if base.get('rebirth_level') or now < _timestamp(cfg['start_time']):
        return result
    reference = 160
    per_day = tw.get('player_max_exp', reference)['routine_exp_max_init']
    start = _timestamp(cfg['first_day'])
    delay = tw.get('server_level_unlock', 1)[f'time_level_{reference}']
    days = max(0, (day_play.game_day(tw, now) - day_play.game_day(tw, start)).days - delay)
    target = (tw.get('player_exp_level', reference - 1)['total_need_exp'] + 1 + days * per_day
              + cfg['exp_purchase'] + cfg['exp_fangcuo'])
    spent = tw.rows['exp_potential'].get(base.get('exp_potential', 0), {}).get('pp_exp', 0)
    deficit = max(0, target - base.get('exp', 0) - spent)
    factors = tw.rows['player_pursue_exp_factor']
    days_short = min(len(factors), deficit // per_day)
    result['pursue_percent'] = (factors.get(days_short, {}).get('Times', 1) - 1) * 100
    return result


def cooling_group(tw, kind, match, until, now):
    """WorldCommonService:236–246,749–760. A shared trigger key cools
    only when every event for the key is cooling. Unknown keys keep the
    single-trigger check that called this function.
    """
    _, npc, arg = match
    if kind == 'npc_chat':
        suffix = (npc,)
    elif kind in ('npc_range', 'npc_gift'):
        suffix = (npc, arg)
    elif kind.startswith('scene_range_'):
        suffix = arg
    else:
        suffix = (arg,)
    flag = '_'.join((kind, *(str(int(n)) if type(n) is float and n.is_integer() else str(n)
                             for n in suffix)))
    row = tw.rows.get('bigjianghu_trigger_invert', {}).get(flag)
    return not row or all(until.get(key, 0) > now for key in row['trigger_id_list'])


def status_edge(tw, previous, current):
    """world_common_service.py:20,252–265. The locked list really is empty."""
    states = tw.get('world_common_new_status_state', 'status_state')
    if current in states:
        return current
    return '' if previous in states else None


def main_chain(tw, school, number):
    """TaskManager.create_my_branch_tasks:1347–1376. Read the ordered
    chapter, never use chain adjacency to skip debate or prerequisite gates.
    """
    def index():
        return {n: (chapter, idx) for chapter, seq in tw.get('main_task_chains', school).items()
                for idx, n in enumerate(seq)}
    return generation_index(tw, 'p12_main_chain', school, index).get(number)


def task_presentation(tw, number, npc=None):
    """misc:1400–1416, TaskManager:298–299,413–424 and
    server_npc_agent:270–279. The 46 hide keys do not intersect current
    task IDs. The two integer blackboard rows contain only identity columns.
    No generated NPC directives or global removals follow from either table.
    """
    emotion = tw.rows['finish_task_emotion'].get(number, {})
    hidden = tw.rows['task_hide_server_npc'].get(number, {})
    board = tw.rows['npc_task_blackboard'].get(number, {})
    payload = {k: v for k, v in board.items() if k not in ('id', 'npc_id', 'space_no')
               and board.get('npc_id') == npc}
    return dict(actions=emotion.get('action_content', ()) if emotion.get('type') == 2 else (),
                visibility_checks=hidden.get('npc_list', ()), blackboard=payload)


def scene_event(tw, scene, serial):
    """space_common.py:1095,1102,1116. Use the appropriate scene subtable,
    not a shared quest number. An is_loaded=0 monster is not a free spawn.
    """
    require(positive(scene) and positive(serial) and scene in tw.rows['scene_info'], INVALID)
    prefix = f'spaces.s{scene}.'
    events, quests = prefix + 'event', prefix + 'quest'
    if events not in tw.rows:
        require(prefix + 'monster' in tw.rows, INVALID)
        row = tw.get(prefix + 'monster', serial)
        return dict(monster=row, loaded=bool(row['is_loaded']))
    require(quests in tw.rows, INVALID)
    row = tw.get(events, serial)
    quest = row.get('is_quest_updated')
    return dict(event=row, quest=tw.get(quests, quest) if quest else None,
                follow=tuple(tw.get(events, n) for n in row.get('next_event', ())))


def task_destination(state, tw, scene, raw, *, failed):
    """navigate_manager:261–298 and sneak_service:208–223 + state_stun:33–43.

    This fallback is strictly same-map. Do not complete the task on behalf of
    the player. Current TW tasks have no sneak_id, and the sole explicit
    failure destination is on task 83057 at level 160. No position is guessed.
    """
    from . import chapter, story_engine
    tid = _id(raw)
    active = state['tasks_data']
    task = active.get(tid)
    require(task and task.get('ID') == tid and active.get(chapter.CURRENT, tid) == tid
            and not state.get('tasks_finish_map', {}).get(task['No']), INVALID)
    row = tw.get('tasks', task['No'])
    base = state['base']
    require(row.get('open_level', 1) <= base['level'] <= 129
            and (not row.get('school_no') or base['school'] in row['school_no']), INVALID)
    if failed:
        require(task['state'] == chapter.FAILED and row.get('sneak_id')
                and scene == row.get('parallel_universes') == row.get('task_fail_trans_scene')
                and row.get('task_fail_trans_position'), INVALID)
        return scene, tuple(row['task_fail_trans_position']), None
    require(task['state'] == chapter.DOING and row.get('task_type') == 1, INVALID)
    if scene == row.get('fetch_space_no'):
        if row.get('is_instance_over_as_complete') and scene != row.get('task_npc_world'):
            # Entry and first quest must belong to the active school's chain.
            from .dungeon_flow import START
            starts = [n for n, event in tw.rows.get(f'spaces.s{scene}.event', {}).items()
                      if event.get('No') == START and event.get('serial_id') == n]
            require(len(starts) == 1 and main_chain(tw, base['school'], task['No'])
                    and scene_event(tw, scene, starts[0]).get('quest'), INVALID)
        target = story_engine.transfer_target(tw, row, scene)
    elif scene == row.get('finish_space_no') and not chapter._missing(tw, row, task):
        target = story_engine.finish_transfer_target(tw, row)
    else:
        target = None
    require(target and target[0] == scene, INVALID)
    return target


def _same_number(given, actual):
    # Dialog coordinates can be serialized as either float32 or double.
    return (type(given) in (float, int) and type(actual) in (float, int) and
            math.isclose(given, actual, rel_tol=1e-7, abs_tol=1e-6))


def navigation(state, tw, scene, args, visible):
    """task_dialog.py:838–870 filters out the player (No=0). All four
    arrays must describe one authored navigation step for the current task.
    Use the server's row for the actual owner-local motion, never supplied XYZ.
    """
    from . import chapter
    wires, coords, yaws, speeds = args
    require(all(type(v) is list for v in args) and wires and
            all(len(v) == len(wires) for v in args) and
            all(type(w) is bytes and w in visible for w in wires)
            and len(set(wires)) == len(wires), INVALID)
    tasks = state['tasks_data']
    tid = tasks.get(chapter.CURRENT)
    item = tasks.get(tid)
    require(item and item.get('ID') == tid and item['state'] == chapter.DOING, INVALID)
    number = item['No']
    task = tw.get('tasks', number)
    require(scene in (task.get('parallel_universes'), task.get('battle_npcs_world'),
                      task.get('task_npc_world')), INVALID)
    dialog = tw.get('finish_task_dialogs', number)
    require(dialog.get('task_no') == number and dialog.get('use_navigate'), INVALID)
    for message in dialog.get('talk_content', ()):
        vectors = [message.get(k) or () for k in ('navi_target', 'navi_pos', 'navi_yaw', 'navi_speed')]
        expected = [step for step in zip(*vectors) if step[0]]
        if len(expected) != len(wires) or any(len(v) != len(vectors[0]) for v in vectors[1:]):
            continue
        if all(visible[wires[i]].template == no and type(coords[i]) is list and len(coords[i]) == 3
               and all(_same_number(a, b) for a, b in zip(coords[i], xyz, strict=True))
               and _same_number(yaws[i], yaw) and _same_number(speeds[i], speed)
               for i, (no, xyz, yaw, speed) in enumerate(expected)):
            return [(visible[key], *step[1:]) for key, step in zip(wires, expected)]
    raise Refused(INVALID)
