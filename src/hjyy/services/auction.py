"""Player auctions (寄售拍賣): PlayerAuctionService and AuctionService. server-only draft.

Client evidence (TW 63.1.1.79 bytecode)
- client/service/auction: player_auction_service sends the C2S calls,
  auction_service.auction_rpc_event(err, {'event', 'data'}) dispatches them.
  rpc_auction_sale only handles cross-server (CS1) events, so it is not used.
- common/consts: auction ids, AUCTION_EVENT numbers, sale_consts
  get_auction_sale_index:1.
- data/auction_sale_items (starting_price, earn_coin, fee_rate, add_ratio,
  related_stuff, levels, direct_buy_price, limits) and auction_sale_setting.
- common/errcode: AUCTION_* and ERR_AUCTION_SALE_SELL_* numbers.
- auction_sale_setting[1].info / addstuff_info text: lots listed between noon
  and noon end at 22:00, a late bid adds 90s up to 7200s, 元寶 covers 銀票 at
  1:100 and returns as 元寶, outbid money comes back, proceeds land in the
  account, unsold items come back by mail, winners get the untradable version.
- auction_sale_items *_mail columns: mail template numbers per outcome.

SERVER_DRAFT_POLICY (no table or client evidence)
- Mail titles and bodies: the templates behind those numbers are not extracted.
- Existing bound winnings use durable parcel escrow with a mail notice.
  Unbound sets and unsold goods use claimable mail (auction_sale_setting.info).
- direct_buy_delay and safe_days are not applied.
- all_server_limit, class_limit and class_limit_block count open lots.
- The fee is floor(price * fee_rate), and the next bid rounds up add_ratio.
"""
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from hjyy.storage import trade as store
from hjyy.sync.daily import NORMAL_BAG
from hjyy.sync.schema import View
from . import trade
from .day_play import split_bound
from .trade import Refused

# AUCTION_EVENT.
BID, ATTENTION, CANCEL_ATTENTION, REFRESH_ATTENTION = 1, 4, 5, 6
REFRESH_HISTORY_BID, FIND_BY_NO, GET_MY_AUCTIONS, SELL_STUFFS = 16, 18, 19, 20
GET_MY_HOLD_AUCTIONS, GET_ALL_AUCTIONS_INFO, GET_SINGLE_AUCTION_INFO = 21, 22, 23
CANCEL_SALE_ATTENTION, GET_MY_ATTENTIONS = 24, 25

# common/errcode.
OK = 0
AUCTION_NOT_EXIST, AUCTION_NOT_IN_TABLE = 116120, 116121
AUCTION_ALREADY_MAX, AUCTION_MONEY_TYPE, AUCTION_HAS_FINISH = 116123, 116124, 116125
AUCTION_NOT_ENOUGH_MONEY, AUCTION_NOT_EXCHANGE = 116129, 116261
ATTENTION_TOO_MUCH, ATTENTION_HAS, ATTENTION_HAS_NOT = 116130, 116131, 116132
INVALID_PRICE = 304073
SELL_NO_STUFF, CANNOT_SELL, NO_NOT_ALLOWED = 121636, 121638, 121641
OWN_LOT, COUNT_NOT_ENOUGH, TIME_END = 121647, 121649, 122964
BID_LEVEL, BLOCK_LIMIT, PERBLOCK_BIGGER, SALE_LEVEL = 121654, 121656, 121657, 121658
GROUP_LIMIT, NUM_LIMIT, CLASS_LIMIT = 122976, 122977, 122978

TAIPEI = timezone(timedelta(hours=8))
FLAG_EPOCH = datetime(2019, 9, 1, tzinfo=TAIPEI)
YUANBAO_TO_SILVER_BILL = 100  # auction_sale_setting[1].info.
NOTICES = {  # auction_sale_items column -> SERVER_DRAFT title and body.
    'add_price_over_mail': ('競拍被超越', '你的出價已被超越，凍結的款項已自動退還。'),
    'auction_success_mail': ('競拍成功', '恭喜競得拍品。'),
    'auction_success_mail_forsale': ('寄售成交', '你寄售的物品已成交，扣除交易稅後的貨款已到賬。'),
    'fail_mail_forsale': ('寄售流拍', '你寄售的物品無人出價，現予退還。'),
}


def clock():
    return int(time.time())


def config(tw):
    return tw.get('auction_sale_setting', 1)


def sale_index(start):
    """sale_consts.get_auction_sale_index:1, on the Taipei calendar."""
    return (datetime.fromtimestamp(start - 43200, TAIPEI) - FLAG_EPOCH).days


def flag_of(start):
    return 'auction_sale_' + str(sale_index(start))


def end_time(tw, start):
    row = config(tw)
    moment = datetime.fromtimestamp(start, TAIPEI)
    end = moment.replace(hour=row['sale_end_time'][0], minute=row['sale_end_time'][1],
                         second=row['sale_end_time'][2], microsecond=0)
    noon = moment.replace(hour=row['compute_time'][0], minute=row['compute_time'][1],
                          second=row['compute_time'][2], microsecond=0)
    if moment >= noon:
        end += timedelta(days=1)
    return int(end.timestamp())


def extended_deadline(tw, lot, now):
    """auction_sale_setting[1].extend_time and extend_time_limit, in seconds."""
    rules = config(tw)
    end, used = lot['end_time'], lot['extend_total']
    extra = max(0, min(now + rules['extend_time'] - end, rules['extend_time_limit'] - used))
    return end + extra, used + extra


def next_price(lot, ratio):
    """First bid: the start price. Later bids add at least add_ratio, rounded up."""
    if lot['bidder'] is None:
        return lot['start_price']
    permille = round(ratio * 1000)
    return max(lot['price'] + 1, (lot['price'] * (1000 + permille) + 999) // 1000)


def max_info(codec, lot):
    return {'max_pid': codec.wire(lot['bidder']) if lot['bidder'] else '',
            'max_price': lot['price'], 'max_nickname': lot['bidder_name'] or ''}


def entry(codec, db, lot):
    return {'id': lot['lot_id'], 'pid': codec.wire(lot['seller']), 'No': lot['stuff_no'],
            'cnt': lot['cnt'], 'serial_id': lot['serial_id'], 'flag': lot['flag'],
            'start_time': lot['start_time'], 'end_time': lot['end_time'],
            'max_info': max_info(codec, lot),
            'bid_history': [{'pid': codec.wire(bid['bidder']), 'price': bid['price']}
                            for bid in store.bids(db, lot['lot_id'])]}


# ---------------------------------------------------------------- settlement

def notice(db, row, outcome, key, owner, reward, now):
    title, content = NOTICES[outcome]
    store.queue_mail(db, key, owner, title, content, reward, now, row.get(outcome, 0))


def refund(db, row, bid, now):
    """Return one frozen bid. Call only after finish_bid moved it off HELD."""
    money = {}
    for money_type, amount in bid['paid']:
        money[money_type] = money.get(money_type, 0) + amount
    key = 'auction-refund-' + str(bid['id'])
    store.queue_parcel(db, key, bid['bidder'], {'money': money})
    notice(db, row, 'add_price_over_mail', key, bid['bidder'], {}, now)


def settle(db, tw, lot, now):
    """Close one due lot. Runs inside a transaction; returns who has parcels."""
    if lot['status'] != store.OPEN or lot['end_time'] > now:
        return set()
    row = tw.rows['auction_sale_items'].get(lot['stuff_no'])
    held = store.held_bid(db, lot['lot_id'])
    status = store.SOLD if row and held else store.UNSOLD
    if not store.close_lot(db, lot['lot_id'], status, lot['price'], lot['bidder']):
        return set()
    row = row or {}
    seller, key = lot['seller'], 'auction-' + lot['lot_id']
    closed = {'closed_lot': lot['lot_id']}
    if status == store.UNSOLD:
        owners = {seller}
        if held and store.finish_bid(db, held['id'], store.REFUNDED):  # Row vanished.
            refund(db, row, held, now)
            owners.add(held['bidder'])
        store.queue_parcel(db, key + '-seller', seller, closed)
        notice(db, row, 'fail_mail_forsale', key + '-unsold', seller,
               {'stuffs': {lot['stuff_no']: lot['cnt']}}, now)
        return owners
    record = {'No': lot['stuff_no'], 'price': lot['price'], 'money_type': lot['money_type'],
              'count': lot['cnt'], 'ts': now}
    winner = held['bidder']
    if not store.finish_bid(db, held['id'], store.WON):
        raise Refused(AUCTION_HAS_FINISH)
    goods = {no: lot['cnt'] for no in row['related_stuff']}
    mailable = not any(split_bound(no, tw)[1] for no in goods)
    parcel = {'history': {'side': 'buy', 'record': record}, **closed}
    if not mailable:
        parcel['items'] = goods
    store.queue_parcel(db, key + '-winner', winner, parcel)
    notice(db, row, 'auction_success_mail', key + '-won', winner,
           {'stuffs': goods} if mailable else {}, now)
    money_type = row['earn_coin']
    income = lot['price'] - lot['price'] * round(row['fee_rate'] * 1000) // 1000
    store.queue_parcel(db, key + '-seller', seller, {
        'money': {money_type: income},
        'history': {'side': 'sell', 'record': dict(record, price=income, money_type=money_type)},
        **closed})
    notice(db, row, 'auction_success_mail_forsale', key + '-sold', seller, {}, now)
    return {seller, winner}


def settle_due(db, tw, now):
    owners = set()
    for lot in store.due_lots(db, now):
        owners |= settle(db, tw, lot, now)
    return owners


async def settlement(app, now=None):
    """Close every due lot once. Returns the characters that now hold parcels."""
    await app.db.chat(store.ensure_schema)
    return await app.db.chat(store.immediate, settle_due, app.world.tw, clock() if now is None else now)


async def collect(app, entity):
    """Deliver parcels to an online character. Call while holding no lock."""
    player = trade.online(app, entity)
    if player is None:
        return
    async with player.lock:
        session = player.session
        if (app.world.players.get(player.actor.guid) is not player or session.state != 'IN_GAME'
                or player.pending or not trade.has_roots(player, NORMAL_BAG)):
            return
        receipt = await trade.claim(app.world, player)
        if receipt is not None:
            await trade.deliver(session, player, [receipt], [])


async def tick(app, now=None):
    """Timer hook for the integrator: settle, post notices, hand out parcels."""
    owners = await settlement(app, now)
    await trade.flush_mail(app)
    for entity in owners:
        await collect(app, entity)


# ---------------------------------------------------------------- requests

class Call:
    def __init__(self, session, player):
        self.session, self.player = session, player
        self.receipts = []

    @property
    def world(self):
        return self.session.app.world

    @property
    def tw(self):
        return self.session.app.world.tw

    @property
    def codec(self):
        return self.session.app.codec

    @property
    def owner(self):
        return trade.owner_of(self.player)

    def saved(self, name):
        ids = self.player.actor.properties.snapshot_root('auction', View.STORE)
        return ids.get(name, [])

    async def read(self, operation, *args):
        return await self.session.app.db.chat(operation, *args)

    async def commit(self, mutate, extra=None):
        self.receipts.append(await trade.change(self.world, self.player, mutate, extra))

    async def entries(self, lots):
        codec = self.codec
        return await self.read(lambda db: [entry(codec, db, lot) for lot in lots])

    async def one(self, lot_id):
        lot = await self.read(store.lot, trade.text_id(lot_id))
        if lot is None or lot['status'] != store.OPEN or lot['end_time'] <= clock():
            raise Refused(AUCTION_NOT_EXIST)
        return lot

    async def attended(self, ids):
        lots = []
        for lot_id in ids:
            lot = await self.read(store.lot, trade.text_id(lot_id))
            if lot is not None and lot['status'] == store.OPEN and lot['end_time'] > clock():
                lots.append(lot)
        return lots

    # -------- seller

    async def sell(self, stuff_id, stuff_no, count):
        tw, now = self.tw, clock()
        if not trade.is_int(stuff_no, 1):
            raise Refused(NO_NOT_ALLOWED)
        row = tw.rows['auction_sale_items'].get(stuff_no)
        if row is None:
            raise Refused(NO_NOT_ALLOWED)
        if not trade.is_int(count, 1) or count > row['limit_perblock']:
            raise Refused(PERBLOCK_BIGGER)
        stuff_id, rules = trade.text_id(stuff_id), config(tw)
        money_type, start_price = row['starting_price']
        lot = dict(
            lot_id=uuid4().hex[:24], seller=self.owner, seller_name=self.session.char.nickname,
            stuff_no=stuff_no, serial_id=row['id'], class_id=row['class'], cnt=count,
            flag=flag_of(now), start_time=now, end_time=end_time(tw, now), extend_total=0,
            start_price=start_price, money_type=money_type, price=start_price, bidder=None,
            bidder_name='', paid='[]', status=store.OPEN)

        def escrow(state):
            level = state['base']['level']
            if level < max(rules['open_level'], row['min_level_forsale']):
                raise Refused(SALE_LEVEL)
            bag = state.get(trade.destination(tw, stuff_no), {})
            item = bag.get(stuff_id)
            if not isinstance(item, dict) or item['No'] != stuff_no:
                raise Refused(SELL_NO_STUFF)
            # Only a plain stack can round trip through fail_mail_forsale's
            # (No, count) pair. Never strip a lock or rolled instance fields.
            if (item.get('bind') or item.keys() - {'No', 'wrap_count', 'index', 'bind',
                                                   'ts_got', 'stuff_add_ts'}
                    or stuff_id in state.get(trade.WORN, {})
                    or stuff_id in state.get(trade.TASK_BAG, {})):
                raise Refused(CANNOT_SELL)
            if item['wrap_count'] < count:
                raise Refused(COUNT_NOT_ENOUGH)
            if item['wrap_count'] == count:
                del bag[stuff_id]
            else:
                item['wrap_count'] -= count

        def insert(db, entity, _saved):
            if store.lot_count(db, seller=entity) >= rules['limit_block']:
                raise Refused(BLOCK_LIMIT)
            server = row.get('all_server_limit')
            if server is not None and store.lot_count(db, stuff_no=stuff_no) >= server:
                raise Refused(NUM_LIMIT, {'auction': {'serial_id': row['id']}})
            class_id = row['class']
            limit = dict(rules['class_limit']).get(class_id)
            if limit is not None and store.lot_count(db, class_id=class_id) >= limit:
                raise Refused(CLASS_LIMIT, {'serial_id': row['id']})
            limit = dict(rules['class_limit_block']).get(class_id)
            if (limit is not None
                    and store.lot_count(db, class_id=class_id, seller=entity) >= limit):
                raise Refused(GROUP_LIMIT, {'serial_id': row['id']})
            store.add_lot(db, lot)

        def mutate(state):
            escrow(state)
            ids = state['auction'].setdefault('auction_ids', [])
            ids.append(lot['lot_id'])
            del ids[:-100]

        await self.commit(mutate, insert)
        return {'No': stuff_no, 'count': count, 'id': lot['lot_id']}

    async def my_sales(self):
        lots = await self.read(lambda db: store.open_lots(db, clock(), seller=self.owner))
        return {'pid': self.codec.wire(self.owner), 'auctions': await self.entries(lots)}

    async def my_holds(self):
        lots = await self.read(lambda db: store.open_lots(db, clock(), bidder=self.owner))
        return {'pid': self.codec.wire(self.owner), 'auctions': await self.entries(lots)}

    # -------- browsing

    async def all_info(self):
        lots = await self.read(store.open_lots, clock())
        counts = {}
        for lot in lots:
            counts[lot['stuff_no']] = counts.get(lot['stuff_no'], 0) + 1
        return {'ret': counts}

    async def single(self, lot_id):
        return (await self.entries([await self.one(lot_id)]))[0]

    async def attentions(self, ids):
        if (type(ids) is not list or len(ids) > trade.QUERY_MAX
                or not all(map(trade.text_id, ids))):
            raise Refused(AUCTION_NOT_EXIST)
        return {'auctions': await self.entries(await self.attended(ids))}

    async def find(self, stuff_no, skip, limit, sort, ends):
        if not trade.is_int(stuff_no, 1) or stuff_no not in self.tw.rows['auction_sale_items']:
            raise Refused(AUCTION_NOT_IN_TABLE)
        if (not trade.is_int(skip) or not trade.is_int(limit, 1)
                or not trade.is_int(sort, 0, 3) or not trade.is_int(ends)):
            raise Refused(INVALID_PRICE)
        now = clock()
        lots = await self.read(lambda db: store.open_lots(db, now, stuff_no=stuff_no))
        lots.sort(key=lambda lot: {
            trade.ORDER_PRICE_DESC: (-lot['price'], lot['end_time'], lot['lot_id']),
            trade.ORDER_END_ASC: (lot['end_time'], lot['price'], lot['lot_id']),
        }.get(sort, (lot['price'], lot['end_time'], lot['lot_id'])))
        page = lots[skip:skip + min(limit, trade.PAGE_MAX)]
        return {'No': stuff_no, 'sort': sort, 'end_time': ends, 'total': len(lots), 'skip': skip,
                'sales': await self.entries(page)}

    # -------- bidding

    async def bid(self, lot_id, serial_id, price, replaced_type, replaced_count):
        lot = await self.read(store.lot, trade.text_id(lot_id))
        if lot is None:
            raise Refused(AUCTION_NOT_EXIST)
        now = clock()
        if lot['status'] != store.OPEN:
            raise Refused(AUCTION_HAS_FINISH)
        if now >= lot['end_time']:
            raise Refused(TIME_END)
        tw = self.tw
        row = tw.rows['auction_sale_items'].get(lot['stuff_no'])
        if row is None:
            raise Refused(AUCTION_NOT_IN_TABLE)
        if not trade.is_int(serial_id, 1) or serial_id != lot['serial_id']:
            raise Refused(AUCTION_NOT_IN_TABLE)
        if lot['seller'] == self.owner:
            raise Refused(OWN_LOT)
        if lot['bidder'] == self.owner:
            raise Refused(AUCTION_ALREADY_MAX)
        money_type = lot['money_type']
        if (not trade.is_int(price) or not trade.is_int(replaced_count)
                or not trade.is_int(replaced_type, -1, trade.TYPE_GOLD)):
            raise Refused(INVALID_PRICE)
        paid = []
        if replaced_count:
            if money_type != trade.TYPE_BLACK_COIN or replaced_type != trade.TYPE_DIAMOND:
                raise Refused(AUCTION_NOT_EXCHANGE)
            paid.append([replaced_type, replaced_count])
        total = price + replaced_count * YUANBAO_TO_SILVER_BILL
        if not trade.is_int(total, 1):
            raise Refused(INVALID_PRICE)
        direct = row.get('direct_buy_price')
        buy_now = bool(direct) and total >= direct
        if buy_now:
            total = direct
        elif total < next_price(lot, row['add_ratio']):
            raise Refused(INVALID_PRICE)
        cash = total - replaced_count * YUANBAO_TO_SILVER_BILL
        if cash < 0:
            raise Refused(INVALID_PRICE)
        if cash:
            paid.insert(0, [money_type, cash])
        name, owner = self.session.char.nickname, self.owner

        def pay(state):
            if state['base']['level'] < row['min_level_forbuy']:
                raise Refused(BID_LEVEL)
            for kind, amount in paid:
                trade.debit(state, kind, amount, AUCTION_NOT_ENOUGH_MONEY)
            ids = state['auction'].setdefault('history_bid', [])
            if lot['lot_id'] not in ids:
                ids.append(lot['lot_id'])
                del ids[:-100]

        def place(db, entity, _saved):
            # The SQLite writer may have queued behind another transaction.
            # Validate and extend against the same instant as the actual bid.
            placed_at = clock()
            if placed_at >= lot['end_time']:
                raise Refused(TIME_END)
            ends, extended = ((placed_at, lot['extend_total']) if buy_now
                              else extended_deadline(tw, lot, placed_at))
            held = store.held_bid(db, lot['lot_id'])
            if not store.outbid(db, lot['lot_id'], lot['price'], lot['bidder'], price=total,
                                bidder=entity, bidder_name=name, paid=paid, end_time=ends,
                                extend_total=extended, now=placed_at):
                current = store.lot(db, lot['lot_id'])
                live = current and current['status'] == store.OPEN and current['end_time'] > placed_at
                raise Refused(INVALID_PRICE if live else AUCTION_HAS_FINISH)
            if held:
                if not store.finish_bid(db, held['id'], store.REFUNDED):
                    raise Refused(AUCTION_HAS_FINISH)
                refund(db, row, held, placed_at)
            store.add_bid(db, lot['lot_id'], entity, name, total, paid, placed_at)
            if buy_now:
                settle(db, tw, store.lot(db, lot['lot_id']), placed_at)

        await self.commit(pay, place)
        others = {value for value in (lot['bidder'], lot['seller'] if buy_now else None) if value}
        if buy_now:
            await self.claim()
        fresh = await self.read(store.lot, lot['lot_id'])
        data = (await self.entries([fresh]))[0]
        return {'auction': data, 'direct_buy': buy_now}, others

    async def claim(self):
        receipt = await trade.claim(self.world, self.player)
        if receipt is not None:
            self.receipts.append(receipt)

    # -------- attentions

    async def attention(self, lot_id):
        lot = await self.one(lot_id)
        lot_id, limit = lot['lot_id'], config(self.tw)['limit_care']
        ids = self.saved('sale_attention_ids')
        if lot_id in ids:
            raise Refused(ATTENTION_HAS)
        live = [item['lot_id'] for item in await self.attended(ids)]  # Drop closed lots.
        if len(live) >= limit:
            raise Refused(ATTENTION_TOO_MUCH)
        live.append(lot_id)

        def mutate(state):
            state['auction']['sale_attention_ids'] = live

        await self.commit(mutate)
        return (await self.entries([lot]))[0]

    async def cancel_attention(self, lot_id):
        lot_id = trade.text_id(lot_id)
        if lot_id not in self.saved('sale_attention_ids'):
            raise Refused(ATTENTION_HAS_NOT)

        def mutate(state):
            state['auction']['sale_attention_ids'].remove(lot_id)

        await self.commit(mutate)
        return {'id': lot_id}

    async def refresh_attention(self):
        ids = self.saved('sale_attention_ids')
        return {'auctions': await self.entries(await self.attended(ids))}

    async def refresh_history_bid(self, auction_id):
        # AuctionService.force_to_refresh_if_auction_bid:757 passes a lot ID.
        # Keep the numeric refresh request used by older offline callers.
        ids = self.saved('history_bid')
        if not trade.is_int(auction_id):
            lot_id = trade.text_id(auction_id)
            if not lot_id:
                raise Refused(AUCTION_NOT_EXIST)
            ids = [lot_id] if lot_id in ids else []
        return {'auctions': await self.entries(await self.attended(ids))}


async def request(session, event, operate):
    """Run one client auction request and answer auction_rpc_event(err, data).

    `operate(call)` is awaited under the actor's lock and returns the event
    data, or (data, characters whose parcels or balances changed).
    """
    others = set()
    async with trade.actor(session) as player:
        if player is None:
            return
        if not trade.has_roots(player, NORMAL_BAG, 'auction'):
            return
        app = session.app
        settled = await settlement(app)
        call = Call(session, player)
        await call.claim()
        try:
            result = await operate(call)
            code, data = OK, result
            if isinstance(result, tuple):
                data, others = result
        except Refused as exc:
            code, data = exc.code, exc.data
        await trade.deliver(session, player, call.receipts,
                            [('auction_rpc_event', code, {'event': event, 'data': data})])
        owner = call.owner
    await trade.flush_mail(session.app)
    for entity in (others | settled) - {owner}:
        await collect(session.app, entity)
