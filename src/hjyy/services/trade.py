"""Peddler (擺攤) and market (黑市) listings. server-only draft, not client-tested.

Client evidence (TW 63.1.1.79 bytecode)
- common/consts/sale_consts: SALE_STATE_*, ORDER_*.
- common/property_define/avatar/sale: SaleItem.create:85, calc_tanwei_cost:27,
  SaleItem.type:56 (expiry, delay), MarketSaleItem.type:270 (publicity),
  PeddlerProp/MarketProp cost and earning money types.
- client/gui/controller/shop/peddler_shop/peddler_sell_detail: price steps
  (set_price:536, get_price:630), stall fee on price*count (refresh_cost:633),
  refined gear refused (sell:642).
- market/market_sell_detail.MarketDetailOptNew.set_price:556 (1..10**10).
- client/service/sale/*: rpc_<event>(err, data) shapes, favorite deltas.
- common/errcode: ERR_SALE_* numbers.
- data/tran_emails 1: sold notice, proceeds are drawn in the stall panel.

SERVER_DRAFT_POLICY (no table or client evidence, the integrator may change it)
- Tax is floor(gross * permille / 1000). rate 80 and sp_rate are table values.
- Market sellers of non black-coin goods receive bank silver at 1:1.
- peddler_items.delay_time is read as seconds.
- level_condition gates buying as well as listing.
- Gear with inlaid gems cannot be listed (the client only asks to confirm).
- resell is allowed before expiry and charges the stall fee again.
- multi_buy fills as much as it can, cheapest first.
- Money names inside the notice; expired listings send no mail (templates 3/4).
- auction_sale_setting[1].info returns unsold goods by mail. Keep an
  asset-bearing return until claimed, even across the ordinary notice TTL.
"""
import json
import time
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import encode_args
from hjyy.storage import trade as store
from hjyy.sync.daily import NORMAL_BAG, supports_bound_items
from hjyy.sync.equipment import BAG as EQUIP_BAG, WORN
from hjyy.sync.gifts import BANK
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from hjyy.sync.trade import SALE_ID
from . import day_play, mail, money_exchange, silver_bank
from .chat import TariffRejected
from .economy_core import Debit, pay
from .movement import movement_delivery
from .tables import TableError
from .task_items import BAG as TASK_BAG
from .item_routing import GRANT_BAGS, destination

# common/consts/money_consts.
TYPE_DIAMOND, TYPE_BLACK_COIN, TYPE_SILVER, TYPE_GOLD = 0, 1, 2, 3
TYPE_BANK_SILVER, TYPE_BIND_DIAMOND = 21, 2000
MONEY_ATTR = money_exchange.WALLETS

# common/errcode.
OK = 0
ERR_NO_EARNING = 15010
ERR_LACK_YUANBAO, ERR_LACK_GOLD, ERR_LACK_SILVER, ERR_LACK_BLACK_COIN = 21, 22, 23, 24
LACK = {**money_exchange.LACK, TYPE_BLACK_COIN: ERR_LACK_BLACK_COIN}
ERR_BAG_TOO_FULL, ERR_BAG_NORMAL_FULL, ERR_BAG_EQUIP_FULL = 30, 112051, 112052
ERR_LACK_LEVEL = 112006
ERR_BUY_FAILED = 107063
ERR_NO_DURABILITY = 109373
ERR_NO_STUFF = 109181
ERR_FAVOR_LIMIT, ERR_SALE_SID, ERR_COUNT, ERR_SELF = 112057, 112058, 112059, 112062
ERR_SIZE_LIMIT, ERR_EXPIRED, ERR_TANWEI_COST = 112063, 112066, 112067
ERR_CANNOT_SELL_PEDDLER, ERR_CANNOT_SELL_MARKET, ERR_REFINED = 113377, 112300, 112442
ERR_SEARCH_PARAM, ERR_SEARCH_NO = 116061, 116062
ERR_PRICE = 150128
ERR_PUBLICITY = 150196

# sale_consts.
STATE_SALE, STATE_EXPIRED, STATE_PUBLICITY, STATE_DELAY = 0, 1, 2, 5
ORDER_PRICE_ASC, ORDER_PRICE_DESC, ORDER_UNIT_ASC, ORDER_END_ASC = 0, 1, 2, 3
SALE_PRICE_MAX = 999_999_999_999
MARKET_PRICE_MAX = 10_000_000_000
_OMITTED = object()
PAGE, PAGE_MAX, QUERY_MAX = 8, 50, 100

# Notice wording for {price}. The templates themselves are tran_emails rows.
MONEY_NAME = {0: '元宝', 1: '银票', 2: '银两', 3: '铜钱', 21: '银两', 101: '赤金', 2000: '绑定元宝'}


class Refused(TariffRejected):
    """An expected refusal. Raised inside a transaction it rolls everything back."""

    def __init__(self, code, data=None):
        super().__init__(code)
        self.code, self.data = code, data or {}


class _BlockedParcels(TariffRejected):
    """No escrow can move yet. Do not checkpoint a no-op on every query."""


@dataclass(frozen=True)
class Kind:
    name: str
    items: str
    settings: str
    root: str
    cost: int
    expire: int  # PEDDLER_EXPIRE_TIME / MARKET_EXPIRE_TIME
    cannot_sell: int
    sold_mail: int  # tran_emails: 1 is the 摆摊 notice, 2 the 集市 one (inferred pairing).

    @property
    def rpc(self):
        return 'rpc_' + self.name


PEDDLER = Kind('peddler', 'peddler_items', 'peddler_setting', 'peddler_data', TYPE_SILVER,
               86400, ERR_CANNOT_SELL_PEDDLER, 1)
MARKET = Kind('market', 'market_items', 'market_setting', 'market_data', TYPE_BLACK_COIN,
              604800, ERR_CANNOT_SELL_MARKET, 2)


def clock():
    return int(time.time())


def is_int(value, low=0, high=SALE_PRICE_MAX):
    return type(value) is int and low <= value <= high


def text_id(value):
    if type(value) is bytes and value.isascii():
        value = value.decode('ascii')
    return value if type(value) is str and SALE_ID.fullmatch(value) else ''


# ---------------------------------------------------------------- rules

def setting(tw, kind):
    return tw.get(kind.settings, 1)


def earning_type(tw, kind, no):
    """MarketProp.get_earning_type:294 / PeddlerProp.get_earning_type:258."""
    if kind is PEDDLER:
        return TYPE_SILVER
    row = tw.rows[kind.items].get(no)
    return TYPE_BLACK_COIN if row and row.get('is_BLACK_COIN') else TYPE_BANK_SILVER


def tax(tw, kind, no, gross):
    rate = setting(tw, kind)['rate']
    if kind is MARKET:
        special = tw.get(kind.items, no).get('sp_rate')
        rate = rate if special is None else special
    return int(gross * rate) // 1000


def queue_sold_notice(db, tw, kind, listing, amount, income, now):
    template = tw.rows.get('tran_emails', {}).get(kind.sold_mail)
    if template is None:
        return
    no = listing['stuff_no']
    row = tw.rows['equips' if listing['kind'] == 'equip' else 'stuff_items'].get(no) or {}
    content = template['content'].replace('{stuff}', row.get('name') or str(no)).replace(
        '{price}', f'{income}{MONEY_NAME[listing["money_type"]]}')
    # TW email_trade_list._get_content:38 reads info, not the formatted
    # text. Persist both in the existing text column through outbox replay.
    # The notice has no attachments; the proceeds stay in the stall.
    notice = json.dumps(dict(content=content, stuff_no=no, stuff_num=amount, price=income,
                             price_type=listing['money_type']), ensure_ascii=False)
    store.queue_mail(db, 'sale-' + uuid4().hex, listing['seller'], template['system'], notice,
                     {}, now, kind.sold_mail)


def stall_fee(tw, kind, total):
    """property_define/avatar/sale.calc_tanwei_cost:27, paid in gold."""
    row = setting(tw, kind)
    fee = int(total * row['tanwei_rate'] * 0.001 + 0.5)
    return max(row['tanweifei_lower'], min(fee, row['tanweifei_upper']))


def peddler_prices(tw, no):
    """Every price the stall panel can produce for one item (set_price:536)."""
    item = tw.get('peddler_items', no)
    row = tw.get('peddler_setting', 1)
    step = row['every_pricechange']
    mode = tw.rows['peddler_sell_price_mode'].get(item.get('special_pricechange_mode'))
    up = mode['increase_price_upperbound'] if mode else row['max_pricechange']
    down = mode['decrease_price_lowerbound'] if mode else row['max_pricechange']
    return {int(item['price'] * (1 + gap * step / 100.0) + 0.5)
            for gap in range(-((down + step - 1) // step), (up + step - 1) // step + 1)}


def check_price(tw, kind, no, price):
    if (not is_int(price, 1, MARKET_PRICE_MAX if kind is MARKET else SALE_PRICE_MAX)
            or kind is PEDDLER and price not in peddler_prices(tw, no)):
        raise Refused(ERR_PRICE)


def listing_delay(tw, kind, no):
    return tw.get(kind.items, no).get('delay_time', 0) if kind is PEDDLER else 0


def sale_state(tw, kind, listing, now):
    age = now - listing['ts']
    if age > kind.expire:
        return STATE_EXPIRED
    if kind is MARKET and age <= setting(tw, kind).get('gongshi_time', 3) * 3600:
        return STATE_PUBLICITY
    if age < listing['delay']:
        return STATE_DELAY
    return STATE_SALE


# ---------------------------------------------------------------- money, bags

def money(state, money_type):
    if money_type == TYPE_BANK_SILVER:
        return state.get(BANK, {}).get('principal', 0)
    return money_exchange.balance(state['base'], money_type)


def credit(state, money_type, amount):
    total = money(state, money_type) + amount
    if not 0 <= total < 1 << 63:
        raise Refused(ERR_NO_EARNING)
    if money_type == TYPE_BANK_SILVER:
        if BANK not in state:
            raise Refused(ERR_NO_EARNING)
        state[BANK]['principal'] = total
    else:
        money_exchange.set_balance(state['base'], money_type, total)


def debit(state, money_type, amount, code=None):
    # Sale and auction quotes have always excluded gifted yuanbao.
    if money_type == TYPE_BANK_SILVER:
        cost = Debit(state.get(BANK, {}), 'principal', amount)
    else:
        cost = money_exchange.debit(state['base'], money_type, amount, paid_only=True)
    if not pay(cost):
        raise Refused(code or LACK.get(money_type, ERR_NO_EARNING))


def grant_items(state, tw, items, bound):
    """Route stackable goods, including bound offsets. All or nothing."""
    try:
        day_play.grant(state, tw, items, bound=bound)
    except FieldError as exc:
        raise Refused(ERR_BAG_NORMAL_FULL if exc.reason == 'bag_full' else ERR_BAG_TOO_FULL) from None
    except (day_play.Unsupported, TableError):
        raise Refused(ERR_NO_STUFF) from None


def put(state, tw, kind, item, count, bound):
    """Move escrowed stock into the bag of the character who owns `state`."""
    if kind != 'equip':
        grant_items(state, tw, {item['No']: count}, bound)
        return
    bag = state.get(EQUIP_BAG)
    if bag is None:
        raise Refused(ERR_BAG_EQUIP_FULL)
    used = {entry['index'] for key, entry in bag.items() if key != 'capacity'}
    index = next((i for i in range(bag['capacity']) if i not in used), None)
    if index is None:
        raise Refused(ERR_BAG_EQUIP_FULL)
    bag[new_id().hex()] = dict(deepcopy(item), index=index)


def take_from_bag(state, tw, kind, stuff_id, count):
    """Remove `count` of a tradable instance. Returns (bag kind, escrow record)."""
    if stuff_id in state.get(WORN, {}) or stuff_id in state.get(TASK_BAG, {}):
        raise Refused(kind.cannot_sell)
    bag_kind, bag = 'equip', state.get(EQUIP_BAG, {})
    if not isinstance(bag.get(stuff_id), dict):
        # Escrow 'normal' denotes a plain template, including routed stack tabs.
        matches = [root for root in GRANT_BAGS if stuff_id in state.get(root, {})]
        if len(matches) != 1:
            raise Refused(ERR_NO_STUFF)
        bag_kind, bag = 'normal', state[matches[0]]
    item = bag.get(stuff_id)
    if not isinstance(item, dict):
        raise Refused(ERR_NO_STUFF)
    if item['No'] not in tw.rows[kind.items] or item.get('bind'):
        raise Refused(kind.cannot_sell)
    if bag_kind == 'equip':
        # text_msg[112532] explicitly excludes piled gear from sale or gifts.
        if item.get('is_piled'):
            raise Refused(kind.cannot_sell)
        if item.get('refine_info') or item.get('refine_info_new') or item.get('refine_info_cand'):
            raise Refused(ERR_REFINED)
        if item.get('diamond_info'):
            raise Refused(kind.cannot_sell)
        if not item.get('durability'):
            raise Refused(ERR_NO_DURABILITY)
        if count != 1:
            raise Refused(ERR_COUNT)
        del bag[stuff_id]
        return bag_kind, {key: value for key, value in item.items() if key != 'index'}
    if (matches[0] not in (NORMAL_BAG, destination(tw, item['No']))
            or item.keys() - {'No', 'wrap_count', 'index', 'bind', 'ts_got', 'stuff_add_ts'}):
        raise Refused(kind.cannot_sell)
    if count > item['wrap_count']:
        raise Refused(ERR_COUNT)
    if count == item['wrap_count']:
        del bag[stuff_id]
    else:
        item['wrap_count'] -= count
    return bag_kind, {'No': item['No']}


# ---------------------------------------------------------------- session

@asynccontextmanager
async def actor(session):
    """Yield the locked in-game player of this session, or None."""
    world = session.app.world
    entity = session.entity
    player = world.players.get(entity.guid)
    if player is None or player.session is not session:
        yield None
        return
    async with player.lock:
        if (world.players.get(entity.guid) is not player or player.session is not session
                or session.entity is not entity or session.state != 'IN_GAME' or player.pending):
            yield None
        else:
            yield player


def owner_of(player):
    return player.actor.properties.entity_id


def has_roots(player, *roots):
    return all(root in player.actor.properties.schema.children for root in roots)


def bound_supported(player):
    return supports_bound_items(player.actor.properties.schema)


def online(app, entity):
    for player in list(app.world.players.values()):
        if owner_of(player) == entity:
            return player
    return None


async def change(world, player, mutate, extra=None):
    """One property commit under the held lock. `extra` shares its SQLite transaction."""
    name = uuid4().hex

    def apply(state):
        mutate(state)
        return name.encode('ascii')

    return await world.change_locked(player, name, apply, extra_commit=extra)


def fingerprint(args):
    return sha256(encode_args(args).SerializeToString()).hexdigest()


def wallet_frame(session):
    sid, frame = getattr(session, 'session_id', None), getattr(session, 'frame_number', None)
    return f'trade.{sid}.{frame}' if sid and frame else None


def wallet_result(receipt, name, args):
    saved_name, saved_args, payload = store.unpack(receipt.result)
    if saved_name != name or saved_args != list(args):
        raise ValueError('Conflicting wallet frame')
    return payload


async def settle_wallet_locked(player, name, args, operate, *, extra_commit=None):
    """Replay a committed exchange or mall order once per serial Gate frame.

    Neither TW call carries a client order id. A separate click gets a new
    frame, even for identical arguments. Use the bounded trade receipt window.
    """
    session = player.session
    operation = wallet_frame(session) or uuid4().hex

    def apply(state):
        code, payload = operate(state)
        if code:
            raise Refused(code)
        return store.pack([name, args, payload]).encode()

    try:
        options = {'extra_commit': extra_commit} if extra_commit is not None else {}
        receipt = await session.app.world.change_locked(player, operation, apply, **options)
    except Refused as exc:
        return [], exc.code, {}
    return [receipt], OK, wallet_result(receipt, name, args)


async def deliver(session, player, receipts, messages):
    world = session.app.world
    if (world.players.get(player.actor.guid) is not player or player.session is not session
            or session.state != 'IN_GAME'):
        return
    async with movement_delivery(session):
        await world.flush_owner(player)
        for message in messages:
            await session.reply(*message)
    for receipt in receipts:
        await session.app.db.delivered(receipt)


def apply_parcel(state, tw, payload, bound):
    if TYPE_BANK_SILVER in payload.get('money', {}):
        silver_bank.begin(state, tw, clock())
    for money_type, amount in payload.get('money', {}).items():
        credit(state, money_type, amount)
    if payload.get('items'):
        grant_items(state, tw, payload['items'], bound)
    for entry in payload.get('instances', ()):
        put(state, tw, entry['kind'], entry['item'], entry['count'], bound)
    auction = state.get('auction')
    if auction is not None:
        history = payload.get('history')
        if history:
            rows = auction.setdefault(history['side'] + '_history', [])
            rows.append(history['record'])
            del rows[:-20]  # AuctionProp.append_auction_*_history:33
        lot_id = payload.get('closed_lot')
        if lot_id in auction.get('auction_ids', ()):
            auction['auction_ids'].remove(lot_id)


async def claim(world, player):
    """Credit every parcel owed to this character that fits. The lock is held."""
    owner = owner_of(player)
    pending = await world.app.db.chat(store.parcels, owner)
    if not pending:
        return None
    claimed = []
    bound = bound_supported(player)

    def apply(state):
        claimed.clear()
        for key, payload in pending:
            trial = dict(state)
            for root in ('base', *GRANT_BAGS, EQUIP_BAG, BANK, 'auction'):
                if root in trial:
                    trial[root] = deepcopy(trial[root])
            try:
                apply_parcel(trial, world.tw, payload, bound)
            except (Refused, FieldError, TableError):
                continue  # Stays in escrow until there is room for it.
            state.update(trial)
            claimed.append(key)
        if not claimed:
            raise _BlockedParcels

    def mark(db, entity, _saved):
        for key in claimed:
            if not store.claim_parcel(db, key, entity):
                raise Refused(ERR_NO_EARNING)

    try:
        return await change(world, player, apply, mark)
    except _BlockedParcels:
        return None


async def flush_mail(app):
    """Post committed notices. Call only while no character lock is held.

    A crash between posting and marking is harmless: the mail key is reused.
    """
    await app.db.chat(store.ensure_schema)
    templates = app.world.tw.rows.get('tran_emails', {})
    for row in await app.db.chat(store.unsent_mail):
        template = templates.get(row['template'], {})
        try:
            await mail.send_mail(app, row['owner'], etype=mail.TRAN_EMAIL, title=row['title'],
                                 content=row['content'], reward=row['reward'] or None,
                                 template_no=row['template'], source='trade',
                                 expire_days=-1 if row['reward'] else mail.EMAIL_DEFAULT_REMIND_DAY,
                                 idempotency_key=row['key'],
                                 **{key: template[key] for key in ('sender', 'sender_npc')
                                    if key in template})
        except Exception as exc:  # Stays queued for the next flush.
            app.gaps.error(exc, None)
            continue
        await app.db.chat(store.immediate, store.mark_sent, row['key'])


# ---------------------------------------------------------------- projections

def sale_entry(listing):
    """SaleItem.serialize:73, as kept in the owner's own stall."""
    item = store.unpack(listing['item'])
    return {
        'ID': listing['sale_id'], 'sid': '', 'No': listing['stuff_no'],
        **{key: listing[key] for key in ('wc', 'price', 'count', 'money', 'heat', 'ts', 'delay',
                                         'up_all', 'last_deal_ts')},
        'extra': item if listing['kind'] == 'equip' else {},
    }


def public_entry(codec, listing):
    """One row of a search result (rpc_find_by_no handlers)."""
    entry = sale_entry(listing)
    return {**{key: entry[key] for key in ('ID', 'No', 'wc', 'price', 'heat', 'ts', 'extra')},
            'pid': codec.wire(listing['seller']), 'pname': listing['seller_name']}


def projection(db, kind, owner):
    store.ensure_schema(db)
    root = {row['sale_id']: sale_entry(row)
            for row in store.seller_listings(db, kind.name, owner)}
    favorites = store.favors(db, owner, kind.name)
    root.update(is_ready=True, multi_buy_res={}, pub_purchase={}, pub_sells={},
                buy_history=store.history(db, owner, kind.name, 'buy'),
                sell_history=store.history(db, owner, kind.name, 'sell'))
    if kind is PEDDLER:
        root.update(favors_no=[int(value) for value in favorites], favors_id=[])
    else:
        root['favors_id'] = favorites
    from .p12_growth_trade_gaps import project_purchases
    return project_purchases(db, kind, owner, root)


async def refresh(world, player, kind):
    """Rebuild the owner's stall view from storage. The lock is held."""
    if not has_roots(player, kind.root):
        return None
    root = await world.app.db.chat(projection, kind, owner_of(player))
    props = player.actor.properties
    if props.has_root(kind.root) and props.snapshot_root(kind.root, View.OWNER) == root:
        return None

    def apply(state):
        state[kind.root] = root

    return await change(world, player, apply)


async def touch(app, entity, kind):
    """Refresh another online character under their own lock, never under ours."""
    player = online(app, entity)
    if player is None:
        return
    async with player.lock:
        session = player.session
        if (app.world.players.get(player.actor.guid) is not player or session.state != 'IN_GAME'
                or player.pending):
            return
        receipt = await refresh(app.world, player, kind)
        if receipt is not None:
            await deliver(session, player, [receipt], [])


# ---------------------------------------------------------------- operations

@dataclass
class Call:
    """State of one trade request while the actor's lock is held."""
    session: object
    player: object
    kind: Kind
    receipts: list
    others: set

    @property
    def world(self):
        return self.session.app.world

    @property
    def tw(self):
        return self.session.app.world.tw

    @property
    def owner(self):
        return owner_of(self.player)

    async def read(self, operation, *args):
        return await self.session.app.db.chat(operation, *args)

    async def commit(self, mutate, extra=None):
        self.receipts.append(await change(self.world, self.player, mutate, extra))

    def require_level(self, state):
        if state['base']['level'] < setting(self.tw, self.kind)['level_condition']:
            raise Refused(ERR_LACK_LEVEL)

    def record(self, no, amount, price, total, money_type, now):
        return {'No': no, 'wc': amount, 'price': price, 'money': total,
                'money_type': money_type, 'ts': now}

    async def own_listing(self, sale_id):
        listing = await self.read(store.listing, self.kind.name, text_id(sale_id))
        if listing is None or listing['seller'] != self.owner:
            raise Refused(ERR_SALE_SID)
        return listing

    async def sell(self, stuff_id, count, price, paras=_OMITTED):
        stuff_id = text_id(stuff_id)
        if not is_int(count, 1, 1_000_000):
            raise Refused(ERR_COUNT)
        if not is_int(price, 1):
            raise Refused(ERR_PRICE)
        # SaleServiceBase.sell:74 sends {} or {'up_all': 1}. Also accept
        # the direct 0/1 form. This offline table serves only the local world.
        if paras is _OMITTED:
            up_all = 0
        elif type(paras) is dict and paras.keys() <= {'up_all'}:
            up_all = paras.get('up_all', 0)
        else:
            up_all = paras
        if not is_int(up_all, 0, 1):
            raise Refused(ERR_SEARCH_PARAM)
        kind, tw, now = self.kind, self.tw, clock()
        limit = setting(tw, kind)['sale_limit']
        record = dict(
            sale_id=uuid4().hex[:24], module=kind.name, seller=self.owner,
            seller_name=self.session.char.nickname, count=count, wc=count, price=price, money=0,
            up_all=up_all, ts=now, heat=0, last_deal_ts=0)

        def escrow(state):
            self.require_level(state)
            bag_kind, item = take_from_bag(state, tw, kind, stuff_id, count)
            no = item['No']
            check_price(tw, kind, no, price)
            debit(state, TYPE_GOLD, stall_fee(tw, kind, price * count), ERR_TANWEI_COST)
            record.update(kind=bag_kind, item=store.pack(item), stuff_no=no,
                          money_type=earning_type(tw, kind, no), delay=listing_delay(tw, kind, no))

        def insert(db, entity, _saved):
            if len(store.seller_listings(db, kind.name, entity)) >= limit:
                raise Refused(ERR_SIZE_LIMIT)
            store.add_listing(db, record)

        await self.commit(escrow, insert)
        return {'ID': record['sale_id'], 'No': record['stuff_no'], 'wc': count, 'price': price}

    async def _buy(self, picks, *, batch=None):
        """Buy [(listing, amount)] in one transaction: all of it or nothing."""
        kind, tw, now = self.kind, self.tw, clock()
        limits = setting(tw, kind)
        limit = limits.get('history_num', limits['sale_limit'])
        total = sum(listing['price'] * amount for listing, amount in picks)
        bound = bound_supported(self.player)

        def pay(state):
            self.require_level(state)
            debit(state, kind.cost, total)
            for listing, amount in picks:
                put(state, tw, listing['kind'], store.unpack(listing['item']), amount, bound)

        def settle(db, entity, _saved):
            for listing, amount in picks:
                no, price = listing['stuff_no'], listing['price']
                gross = price * amount
                income = gross - tax(tw, kind, no, gross)
                if (sale_state(tw, kind, listing, clock()) != STATE_SALE
                        or not store.take(db, kind.name, listing['sale_id'], entity, amount,
                                          price, listing['ts'], income, now)):
                    raise Refused(ERR_BUY_FAILED)
                store.add_history(db, entity, kind.name, 'buy',
                                  self.record(no, amount, price, gross, kind.cost, now), limit)
                store.add_history(db, listing['seller'], kind.name, 'sell',
                                  self.record(no, amount, price, income,
                                              listing['money_type'], now), limit)
                queue_sold_notice(db, tw, kind, listing, amount, income, now)

        if batch is None:
            await self.commit(pay, settle)
        else:
            request, response = batch

            def purchase(state):
                pay(state)
                return OK, response

            receipts, code, response = await settle_wallet_locked(
                self.player, 'peddler_batch_buy', [request], purchase, extra_commit=settle)
            if code:
                raise Refused(code)
            self.receipts.extend(receipts)
        self.others.update(listing['seller'] for listing, _ in picks)
        return total if batch is None else response

    async def _quote(self, pid, sale_id, count, price, no, hostnum=_OMITTED):
        if hostnum is not _OMITTED and (not is_int(hostnum, 1)
                                        or hostnum != self.session.app.config.server_id):
            raise Refused(ERR_SEARCH_PARAM)
        if not is_int(no, 1):
            raise Refused(ERR_SALE_SID)
        listing = await self.read(store.listing, self.kind.name, text_id(sale_id))
        if listing is None or listing['stuff_no'] != no:
            raise Refused(ERR_SALE_SID)
        if listing['seller'] == self.owner:
            raise Refused(ERR_SELF)
        try:
            seller = self.session.app.codec.parse(pid)
        except ValueError:
            raise Refused(ERR_SALE_SID) from None
        if seller != listing['seller']:
            raise Refused(ERR_SALE_SID)
        if not is_int(price, 1) or price != listing['price']:
            raise Refused(ERR_BUY_FAILED)
        state = sale_state(self.tw, self.kind, listing, clock())
        if state != STATE_SALE:
            raise Refused({STATE_EXPIRED: ERR_EXPIRED, STATE_PUBLICITY: ERR_PUBLICITY}.get(
                state, ERR_BUY_FAILED))
        if not listing['wc']:  # sold out reads the same as losing the race
            raise Refused(ERR_BUY_FAILED)
        if not is_int(count, 1) or count > listing['wc']:
            raise Refused(ERR_COUNT)
        return listing

    async def buy(self, pid, sale_id, count, price, no, hostnum=_OMITTED):
        listing = await self._quote(pid, sale_id, count, price, no, hostnum)
        total = await self._buy([(listing, count)])
        return {'sale_id': listing['sale_id'], 'ID': listing['sale_id'], 'No': no,
                'count': count, 'price': price, 'money': total}

    async def _on_sale(self, no, wanted=STATE_SALE, *, exclude_self=False):
        kind, now = self.kind, clock()
        rows = await self.read(store.stuff_listings, kind.name, no, now - kind.expire - 1, now,
                               self.owner if exclude_self else None)
        return [row for row in rows if sale_state(self.tw, kind, row, now) == wanted]

    async def _cheapest(self, no, count, price=SALE_PRICE_MAX, *, max_rows=None):
        if not is_int(no, 1) or no not in self.tw.rows[self.kind.items]:
            raise Refused(ERR_SEARCH_NO)
        if not is_int(count, 1, 10_000) or not is_int(price, 1):
            raise Refused(ERR_COUNT)
        rows = await self._on_sale(no, exclude_self=True)
        picks, left = [], count
        for row in sorted(rows, key=lambda row: (row['price'], row['ts'], row['sale_id'])):
            if row['price'] > price or not left or len(picks) == max_rows:
                break
            amount = min(left, row['wc'])
            picks.append((row, amount))
            left -= amount
        return picks, left

    async def multi_buy(self, no, count, price):
        picks, left = await self._cheapest(no, count, price)
        if not picks:
            raise Refused(ERR_BUY_FAILED)
        total = await self._buy(picks)
        return {'No': no, 'count': count - left, 'price': price, 'money': total}

    async def batch_buy(self, items):
        """Normalize each sale ID once, validate all quotes and commit a single purchase."""
        request = fingerprint([items])
        if operation := wallet_frame(self.session):
            # The original sale may be depleted or withdrawn by now. Look up
            # the committed answer before attempting to quote live listings.
            from hjyy.sync.store import Receipt

            def lookup(db):
                return db.execute('SELECT revision,result FROM sync_results '
                                  'WHERE entity=? AND operation=?', (self.owner, operation)).fetchone()

            if row := await self.read(lookup):
                receipt = Receipt(self.owner, operation, *row)
                try:
                    data = wallet_result(receipt, 'peddler_batch_buy', [request])
                except ValueError:
                    raise Refused(ERR_SEARCH_PARAM) from None
                self.receipts.append(receipt)
                return data
        # EquipRepairHandler._try_buy_peddler_items:172 groups four-tuples
        # by item number. Validate the entire envelope before the first debit.
        keys = ('pid', 'sale_id', 'count', 'price', 'No')
        orders = []
        if type(items) is dict and 1 <= len(items) <= QUERY_MAX:
            for no, rows in items.items():
                if (not is_int(no, 1) or type(rows) is not list
                        or not 1 <= len(rows) <= QUERY_MAX - len(orders)):
                    raise Refused(ERR_SEARCH_PARAM)
                for row in rows:
                    if type(row) is not list or len(row) != 4:
                        raise Refused(ERR_SEARCH_PARAM)
                    orders.append([*row, no])
        elif type(items) is list and 1 <= len(items) <= QUERY_MAX:
            for item in items:
                if type(item) is dict and item.keys() == set(keys):
                    item = [item[key] for key in keys]
                if type(item) is not list or len(item) != len(keys):
                    raise Refused(ERR_SEARCH_PARAM)
                orders.append(item)
        else:
            raise Refused(ERR_SEARCH_PARAM)
        # The repair panel may repeat a quote. A differing quote for
        # the same sale is ambiguous. Never settle a successful prefix.
        picks, codes = {}, {}
        for args in orders:
            sale = text_id(args[1])
            codes.setdefault(sale, OK)
            try:
                listing = await self._quote(*args)
                count = args[2]
                if sale in picks and picks[sale][1] != count:
                    raise Refused(ERR_SEARCH_PARAM)
                picks[sale] = (listing, count)
            except Refused as exc:
                codes[sale] = exc.code
        if not any(codes.values()):
            try:
                # _buy validates total cost and capacity on the detached
                # draft, then checks every listing again inside SQLite.
                response = {'results': [
                    dict(errcode=OK, sale_id=sale, ID=sale, No=row['stuff_no'],
                         count=count, price=row['price'], money=count * row['price'])
                    for sale, (row, count) in picks.items()]}
                return await self._buy(list(picks.values()), batch=(request, response))
            except Refused as exc:
                codes = dict.fromkeys(codes, exc.code)
        return {'results': [{'errcode': code or ERR_BUY_FAILED, 'sale_id': sale}
                            for sale, code in codes.items()]}

    async def unsell(self, sale_id):
        listing = await self.own_listing(sale_id)
        stock = listing['wc']
        if not stock:
            raise Refused(ERR_COUNT)
        bound = bound_supported(self.player)

        def give_back(state):
            put(state, self.tw, listing['kind'], store.unpack(listing['item']), stock, bound)

        def remove(db, entity, _saved):
            if not store.withdraw(db, listing['sale_id'], entity, stock):
                raise Refused(ERR_SALE_SID)
            store.prune(db, listing['sale_id'])

        await self.commit(give_back, remove)
        return {'ID': listing['sale_id'], 'No': listing['stuff_no'], 'wc': stock}

    async def resell(self, sale_id, price):
        listing = await self.own_listing(sale_id)
        kind, tw, stock, no = self.kind, self.tw, listing['wc'], listing['stuff_no']
        if not stock:
            raise Refused(ERR_COUNT)
        check_price(tw, kind, no, price)

        def pay(state):
            self.require_level(state)
            debit(state, TYPE_GOLD, stall_fee(tw, kind, price * stock), ERR_TANWEI_COST)

        def update(db, entity, _saved):
            if not store.reprice(db, listing['sale_id'], entity, stock, price, clock(),
                                 listing_delay(tw, kind, no)):
                raise Refused(ERR_SALE_SID)

        await self.commit(pay, update)
        return {'ID': listing['sale_id'], 'No': no, 'wc': stock, 'price': price}

    async def draw_money(self, sale_id):
        listing = await self.own_listing(sale_id)
        amount, money_type = listing['money'], listing['money_type']
        if not amount:
            raise Refused(ERR_NO_EARNING)

        def pay(state):
            if money_type == TYPE_BANK_SILVER:
                # Settle the previous day's principal before crediting today's proceeds.
                silver_bank.begin(state, self.tw, clock())
            credit(state, money_type, amount)

        def clear(db, entity, _saved):
            if not store.claim_money(db, listing['sale_id'], entity, amount):
                raise Refused(ERR_NO_EARNING)
            store.prune(db, listing['sale_id'])

        await self.commit(pay, clear)
        return {'money': amount, 'money_type': money_type, 'sid': listing['sale_id']}

    async def find_by_no(self, no, skip=0, limit=PAGE, sort=ORDER_PRICE_ASC, *,
                         publicity=False):
        if not is_int(no, 1) or no not in self.tw.rows[self.kind.items]:
            raise Refused(ERR_SEARCH_NO)
        if not is_int(skip) or not is_int(limit, 1) or not is_int(sort, 0, 3):
            raise Refused(ERR_SEARCH_PARAM)
        rows = await self._on_sale(no, STATE_PUBLICITY if publicity else STATE_SALE)
        rows.sort(key=lambda row: {
            ORDER_PRICE_DESC: (-row['price'], row['ts'], row['sale_id']),
            ORDER_END_ASC: (row['ts'], row['price'], row['sale_id']),
        }.get(sort, (row['price'], row['ts'], row['sale_id'])))
        rows = rows[:setting(self.tw, self.kind).get('search_max_num', len(rows))]
        codec = self.session.app.codec
        return {'No': no, 'skip': skip, 'total': len(rows),
                'sales': [public_entry(codec, row)
                          for row in rows[skip:skip + min(limit, PAGE_MAX)]]}

    def _numbers(self, numbers):
        if (type(numbers) is not list or len(numbers) > QUERY_MAX
                or not all(is_int(no, 1) for no in numbers)):
            raise Refused(ERR_SEARCH_PARAM)
        return numbers

    async def find_nos_info(self, numbers, *, publicity=False):
        wanted = STATE_PUBLICITY if publicity else STATE_SALE
        return {no: sum(row['wc'] for row in await self._on_sale(no, wanted))
                for no in self._numbers(numbers)}

    async def find_by_nos(self, numbers):
        # EquipRepairHandler:102,117,172 sends {No: required count}. A quote
        # uses only the units requested and never includes the player's own stock.
        if type(numbers) is dict:
            if not 1 <= len(numbers) <= QUERY_MAX:
                raise Refused(ERR_SEARCH_PARAM)
            codec = self.session.app.codec
            sales, lack, remaining = {}, {}, QUERY_MAX
            for no, count in numbers.items():
                picks, left = await self._cheapest(no, count, max_rows=remaining)
                if picks:
                    sales[no] = [dict(public_entry(codec, row), wc=amount)
                                 for row, amount in picks]
                    remaining -= len(picks)
                if left:
                    lack[no] = left
            return {'sales': sales, 'lack': lack}
        result = {}
        for no in self._numbers(numbers):
            if no in self.tw.rows[self.kind.items]:
                result[no] = (await self.find_by_no(no))['sales']
        return result

    async def _favor_entry(self, sale_id):
        listing = await self.read(store.listing, self.kind.name, sale_id)
        if listing is None or not listing['wc']:
            return None
        return dict(public_entry(self.session.app.codec, listing),
                    type=sale_state(self.tw, self.kind, listing, clock()))

    async def _stock_entry(self, no):
        rows = await self._on_sale(no)
        return {'No': no, 'count': sum(row['wc'] for row in rows)}

    async def get_favors(self):
        saved = await self.read(store.favors, self.owner, self.kind.name)
        favorites = {}
        for value in saved:
            if self.kind is PEDDLER:
                favorites[int(value)] = await self._stock_entry(int(value))
            else:
                entry = await self._favor_entry(value)
                if entry is not None:
                    favorites[value] = entry
        return {'_favors': favorites}

    async def set_favor(self, target, mark):
        """Stalls favour item numbers, the black market favours single listings."""
        if not is_int(mark, 0, 1):
            raise Refused(ERR_SEARCH_PARAM)
        limit = setting(self.tw, self.kind)['max_focus']
        saved = await self.read(store.favors, self.owner, self.kind.name)
        if self.kind is PEDDLER:
            no = target
            if not is_int(no, 1):
                listing = await self.read(store.listing, self.kind.name, text_id(target))
                no = listing and listing['stuff_no']
            if not is_int(no, 1) or no not in self.tw.rows[self.kind.items]:
                raise Refused(ERR_SALE_SID)
            key = str(no)
            delta = ({'_new_favor_add': await self._stock_entry(no)} if mark
                     else {'_favor_rm': no})
        else:
            key = text_id(target)
            if not key:
                raise Refused(ERR_SALE_SID)
            entry = await self._favor_entry(key)
            if mark and entry is None:
                raise Refused(ERR_SALE_SID)
            delta = {'_favor_add': entry} if mark else {'_favor_rm': key}
        if mark and key not in saved and len(saved) >= limit:
            raise Refused(ERR_FAVOR_LIMIT)
        await self.read(store.immediate, store.set_favor, self.owner, self.kind.name, key,
                        bool(mark))
        return {'sid': target, **delta}


async def request(session, kind, event, operate, *, success=None):
    """Run one client trade request and answer rpc_<module>(event, err, data).

    `operate(call)` is awaited under the actor's lock. `success` renames the
    event on success: rpc_buy forwards only failures, rpc_real_buy the result.
    """
    others = set()
    async with actor(session) as player:
        if player is None:
            return
        if not has_roots(player, NORMAL_BAG):
            return
        world = session.app.world
        await session.app.db.chat(store.ensure_schema)
        call = Call(session, player, kind, [], others)
        parcel = await claim(world, player)
        if parcel is not None:
            call.receipts.append(parcel)
        try:
            code, data = OK, await operate(call)
        except Refused as exc:
            code, data = exc.code, exc.data
        view = await refresh(world, player, kind)
        if view is not None:
            call.receipts.append(view)
        name = success if success and code == OK else event
        await deliver(session, player, call.receipts, [(kind.rpc, name, code, data)])
    await flush_mail(session.app)
    for entity in others:
        await touch(session.app, entity, kind)
