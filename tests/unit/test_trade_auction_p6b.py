"""TW 63.1.1.79 stalls, black market and player auctions on disposable databases.

server-only draft: no real client has run any of this.

``Host`` borrows the real commit path (World.change_locked), checkpoint database,
mail service and Avatar RPC encoding. Only the world container, the session, the
scene flush and the clock are local. Its schema is the live one plus sync.trade,
as main control will compose it. Every item, price, rate and limit asserted here
comes from the locked TW tables (peddler_*, market_*, auction_sale_*, tran_emails).
"""
import asyncio
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from generated import common_pb2 as pb
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_auction, imp_gifts, imp_trade
from hjyy.entities.avatar_members.registry import Registry, reviewed_indirect
from hjyy.entities.base import Entity
from hjyy.protocol import rpc_index
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services import auction, day_play, equipment, trade
from hjyy.services.runtime import World
from hjyy.services.task_items import NormalItems
from hjyy.services.item_routing import destination, GRANT_BAGS
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.storage import trade as store
from hjyy.storage.database import Database
from hjyy.storage.models import Character
from hjyy.sync import trade as sync
from hjyy.sync.live import CATALOG, LIVE, LIVE_VERSION, defaults
from hjyy.sync.schema import View
from tests.simulator.protocol import prop, read_prop

HOST = 1
MORNING = int(datetime(2027, 1, 15, 10, 0, tzinfo=auction.TAIPEI).timestamp())
ROUTES = {**imp_trade.ROUTES, **imp_auction.ROUTES}

STUFF = 205047      # stall goods: 198000, price mode 3 (+1000% / -50%), 60s review.
GEAR = 100155       # stall equipment: 5000, mode 7, bind_type 1.
BLACK_GOODS = 301742  # market goods paid to the seller in bank silver.
BLACK_COIN_GOODS = 322001  # market goods with is_BLACK_COIN.
SHARD = 3150026     # auction: 銀票 15000, earns 銀票, level 145, winner gets 3148026 bound.
ORB = 301887        # auction: 元寶 10000, earns 綁定元寶, level 70, three per server.
CLOTH = 3302903     # auction: 元寶 1000, direct buy 4000, winner gets two real items.

SCHEMA = replace(LIVE, children={
    **LIVE.children,
    **{name: CATALOG.children[name]
       for name in ('base', 'silver_bank_data', *GRANT_BAGS)},
    **sync.ROOTS, **sync.OPTIONAL_ROOTS})


def text(value):
    """Reply strings are bytes on the wire."""
    if isinstance(value, bytes):
        return value.decode()
    if isinstance(value, dict):
        return {key: text(item) for key, item in value.items()}
    if isinstance(value, list):
        return [text(item) for item in value]
    return value


class Gaps:
    def __init__(self):
        self.errors = []

    def record(self, *_args):
        pass

    def error(self, exc, session=None):
        self.errors.append(exc)


class Session:
    def __init__(self, app, char, guid):
        self.app, self.char = app, char
        self.state, self.is_simulator = 'IN_GAME', False
        self.entity = Entity('Avatar', app.codec.wire(new_id()), guid)
        self.conn = SimpleNamespace(abort=lambda: None)
        self.sent = []

    async def reply(self, name, *args):
        _, payload = self.entity.rpc(name, *args)
        self.sent.append((name, read_prop(pb.AreaMessage.FromString(payload).param) or []))


class Host:
    change_locked = World.change_locked
    _commit_locked = World._commit_locked
    _validate_inventory = World._validate_inventory

    def __init__(self, db, tw, normal_items):
        self.app = SimpleNamespace(
            world=self, db=db, codec=IdCodec('base64'), gaps=Gaps(),
            config=SimpleNamespace(server_id=HOST, catalog_items=False, exported_world=True))
        self.tw, self.normal_items = tw, normal_items
        self.task_items = SimpleNamespace(validate=lambda state: None)
        self.players = {}

    async def flush_owner(self, player):
        assert player.lock.locked()
        document = player.actor.properties
        delivery = document.prepare(player.owner)
        if delivery is not None:
            player.session.sent.append(('properties', delivery))
            document.sent(delivery)


def overlapping(call_class, operation):
    """Make two requests read the same row before either of them commits."""
    both, arrived = asyncio.Event(), []
    original = call_class.read

    async def read(call, op, *args):
        value = await original(call, op, *args)
        if op is operation and len(arrived) < 2:
            arrived.append(call)
            if len(arrived) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 5)
        return value

    return mock.patch.object(call_class, 'read', read)


class TradeCase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.normal_items = NormalItems.load(cls.tw)

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name) / 'trade.db')
        await self.db.open()
        self.addAsyncCleanup(self.db.close)
        await self.db.enable_properties()
        await self.db.chat(store.ensure_schema)
        self.world = Host(self.db, self.tw, self.normal_items)
        self.guids, self.now = 1000, MORNING
        for module in (trade, auction):
            patch = mock.patch.object(module, 'clock', lambda: self.now)
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.assertEqual(self.world.app.gaps.errors, [])

    # ------------------------------------------------------------ harness

    async def load(self, char, guid, base):
        data = defaults(char, guid, HOST)
        data['base'].update(base)

        def restore(state):
            equipment.initialize(state, self.tw)
            state.setdefault('silver_bank_data', {'principal': 0})
            sync.initialize(state, self.tw)

        restore(data)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data,
                                             post_restore=restore)

    def connect(self, char, document):
        session = Session(self.world.app, char, document.guid)
        player = SimpleNamespace(
            session=session, lock=asyncio.Lock(), pending=False, pending_finish=None,
            mail_login_task=None, travel=None,
            owner=document.join(f'session-{document.guid}', 1, document.guid),
            actor=SimpleNamespace(guid=document.guid, properties=document,
                                  body=SimpleNamespace(spaceno=10001, level=char.level)))
        self.world.players[document.guid] = player
        return player

    async def player(self, *, level=150, gold=1_000_000, silver=0, diamond=0, black_coin=0):
        self.guids += 1
        account = await self.db.login(f'trade_{self.guids}')
        char = Character(new_id(), f'俠客{self.guids}', level, 3, 0, {}, 74,
                         (0.0, 0.0, 0.0), 0.0, MORNING)
        await self.db.create(account, HOST, char, b'')
        base = dict(gold=gold, silver=silver, diamond=diamond, free_diamond=0,
                    black_coin=black_coin)
        player = self.connect(char, await self.load(char, self.guids, base))
        player.base = base
        return player

    async def relogin(self, player):
        char = player.session.char
        return self.connect(char, await self.load(char, player.actor.guid, player.base))

    async def edit(self, player, mutate):
        def apply(state):
            mutate(state)
            return b'fixture'

        async with player.lock:
            await self.world.change_locked(player, f'fixture-{new_id().hex()}', apply)
            await self.world.flush_owner(player)

    async def give(self, player, no, count=1):
        """Put items in the bag and return the key of the stack."""
        await self.edit(player, lambda s: day_play.grant(s, self.tw, {no: count}, bound=True))
        real, bind = day_play.split_bound(no, self.tw)
        bag = self.state(player)[destination(self.tw, real)]
        return next(key for key, item in bag.items() if isinstance(item, dict) and item.get('No') == real
                    and item.get('bind', 0) == bind)

    async def give_gear(self, player, no=GEAR):
        keys = []
        await self.edit(player, lambda s: keys.append(equipment.grant(s, self.tw, no)))
        return keys[-1]

    async def call(self, player, name, /, *args, **kwargs):
        """Dispatch like gateway/dispatcher.py, strings arriving as bytes."""
        method = ROUTES[name]
        args, kwargs = decode_args(encode_args(list(args), kwargs))
        keys = method.match_keywords(len(args), kwargs)
        start = len(player.session.sent)
        await method.handler(player.session, name, [*args, *(kwargs[k] for k in keys)])
        replies = [item for item in player.session.sent[start:] if item[0] != 'properties']
        self.assertEqual(len(replies), 1, replies)
        rpc, values = replies[0]
        if name.startswith('auction_'):
            self.assertEqual(rpc, 'auction_rpc_event')
            code, payload = text(values)
            return code, payload['data']
        self.assertEqual(rpc, 'rpc_' + name.split('_', 1)[0])
        event, code, data = text(values)
        player.event = event
        return code, data

    async def ok(self, player, name, /, *args, **kwargs):
        code, data = await self.call(player, name, *args, **kwargs)
        self.assertEqual(code, 0, (name, args, data))
        return data

    async def err(self, expected, player, name, /, *args, **kwargs):
        code, _ = await self.call(player, name, *args, **kwargs)
        self.assertEqual(code, expected, (name, args))

    def state(self, player):
        return player.actor.properties.snapshot(View.STORE)

    def stall(self, player, root='peddler_data'):
        """The owner's view; it is not part of the stored document."""
        return player.actor.properties.snapshot_root(root, View.OWNER)

    def base(self, player):
        return self.state(player)['base']

    def count(self, player, no, bind=0):
        return sum(item['wrap_count'] for key, item in
                   self.state(player).get(destination(self.tw, no), {}).items()
                   if isinstance(item, dict) and item.get('No') == no and item.get('bind', 0) == bind)

    def wire(self, player):
        return self.world.app.codec.wire(player.session.char.id).decode()

    async def query(self, sql, *args):
        return await self.db.chat(lambda db: [tuple(r) for r in db.execute(sql, args)])

    async def mails(self, player):
        rows = await self.query(
            'SELECT template_no, reward_json, sender, content FROM character_emails '
            'WHERE character_id=? ORDER BY rowid', player.session.char.id.hex())
        return [(no, json.loads(reward) if reward else None, sender, content)
                for no, reward, sender, content in rows]

    async def list_stuff(self, seller, count=10, price=198000, no=STUFF, module='peddler'):
        key = await self.give(seller, no, count)
        data = await self.ok(seller, f'{module}_sell', key, count, price, {})
        return data['ID']

    async def buy(self, buyer, seller, sale_id, count, price=198000, no=STUFF,
                  module='peddler'):
        return await self.call(buyer, f'{module}_buy', self.wire(seller), sale_id, count,
                               price, no)


class Contract(TradeCase):
    def test_routes_avoid_the_gift_method_and_match_sampled_call_sites(self):
        self.assertNotIn('get_auction_bid_with_flag', ROUTES)
        self.assertIn('get_auction_bid_with_flag', imp_gifts.ROUTES)
        self.assertFalse(ROUTES.keys() & imp_gifts.ROUTES.keys())
        self.assertEqual(len(imp_auction.ROUTES), 14)
        loaded = Registry().current.by_name
        self.assertTrue(set(ROUTES) <= set(loaded))
        catalog = RpcCatalog.load(EXPORT)
        dynamic = set()
        for name, method in ROUTES.items():
            self.assertEqual(method.requires, 'catalog', name)
            evidence = catalog.get(rpc_index.calculate_rpc_index(name))
            if evidence is None:
                dynamic.add(name)
                continue
            self.assertEqual(evidence.name, name)
            self.assertIn('C2S', evidence.directions, name)
            self.assertLessEqual(method.signatures, set(evidence.sampled_arities), name)
        # Only the names composed by SaleServiceBase lack static samples.
        self.assertEqual({name: ROUTES[name].signatures for name in dynamic},
                         sync.SALE_SIGNATURES)
        suffixes = ('buy', 'multi_buy', 'sell', 'unsell', 'resell', 'find_by_no',
                    'find_nos_info', 'get_favors', 'set_favor', 'draw_money')
        self.assertEqual(dynamic, {f'{module}_{suffix}' for module in ('peddler', 'market')
                                   for suffix in suffixes})

    def test_dynamic_calls_require_exact_owner_gate_and_paging_keys(self):
        name = 'peddler_find_by_no'
        route = ROUTES[name]
        self.assertTrue(reviewed_indirect('imp_trade', name, route))
        self.assertFalse(reviewed_indirect('imp_gifts', name, route))
        for change in (dict(requires='world'), dict(arity=(1, 2, 3, 4, 5)),
                       dict(alternatives=((1, ('limit', 'skip', 'sort')),))):
            self.assertFalse(reviewed_indirect('imp_trade', name, replace(route, **change)))

    def test_prices_tax_and_fee_follow_the_tables(self):
        prices = trade.peddler_prices(self.tw, STUFF)
        self.assertEqual((min(prices), max(prices), len(prices)), (99000, 2178000, 211))
        self.assertEqual(trade.stall_fee(self.tw, trade.PEDDLER, 100), 1000)
        self.assertEqual(trade.stall_fee(self.tw, trade.PEDDLER, 50000), 50000)
        self.assertEqual(trade.stall_fee(self.tw, trade.PEDDLER, 10 ** 9), 100000)
        self.assertEqual(trade.tax(self.tw, trade.PEDDLER, STUFF, 1000), 80)
        self.assertEqual(trade.tax(self.tw, trade.MARKET, 503255, 1000), 120)

    def test_auction_day_runs_from_noon_to_noon_and_ends_at_ten(self):
        at = lambda day, hour: int(datetime(2027, 1, day, hour, tzinfo=auction.TAIPEI).timestamp())
        self.assertEqual(auction.end_time(self.tw, at(15, 11)), at(15, 22))
        self.assertEqual(auction.end_time(self.tw, at(15, 12)), at(16, 22))
        self.assertEqual(auction.sale_index(at(16, 11)), auction.sale_index(at(15, 13)))

    def test_stored_instances_keep_int_keys(self):
        value = {'diamond_info': {1: 0}, 'rows': [[2, {3: 'x'}]]}
        self.assertEqual(store.unpack(store.pack(value)), value)

    async def test_schema_creation_twice_keeps_rows(self):
        await self.db.chat(store.immediate, store.queue_mail, 'k', b'o', 't', 'c', {}, 1)
        await self.db.chat(store.ensure_schema)
        self.assertEqual(len(await self.db.chat(store.unsent_mail)), 1)


class Stalls(TradeCase):
    async def test_dynamic_parameters_cannot_bypass_table_or_identity_checks(self):
        seller, buyer = await self.player(), await self.player(silver=10 ** 6)
        key = await self.give(seller, STUFF)
        for invalid in (None, [], {'up_all': -1}, {'up_all': 2}, {'other': 1}, 0.5):
            await self.err(trade.ERR_SEARCH_PARAM, seller, 'peddler_sell', key, 1, 198000, invalid)
        self.assertEqual((self.base(seller)['gold'], self.count(seller, STUFF)), (10 ** 6, 1))
        sale = (await self.ok(seller, 'peddler_sell', key, 1, 198000, {'up_all': 1}))['ID']
        self.assertEqual(self.stall(seller)[sale]['up_all'], 1)
        self.now += 61
        order = [self.wire(seller), sale, 1, 198000, STUFF]
        for invalid in (None, '1', HOST + 1, [], -1):
            await self.err(trade.ERR_SEARCH_PARAM, buyer, 'peddler_buy', *order, invalid)
        for key, value, code in ((0, [], trade.ERR_SALE_SID), (1, {}, trade.ERR_SALE_SID),
                                 (2, 1.0, trade.ERR_COUNT), (3, 198000.0, trade.ERR_BUY_FAILED),
                                 (4, float(STUFF), trade.ERR_SALE_SID)):
            bad = list(order)
            bad[key] = value
            await self.err(code, buyer, 'peddler_buy', *bad)
        for kind, number in (('market', BLACK_GOODS), ('peddler', STUFF)):
            await self.err(trade.ERR_SEARCH_NO, buyer, kind + '_find_by_no', [])
            await self.err(trade.ERR_SEARCH_NO, buyer, kind + '_multi_buy', {}, 1, 1)
            await self.err(trade.ERR_SEARCH_PARAM, buyer, kind + '_find_by_no', number, 0, 1, 1.0)
            await self.err(trade.ERR_SEARCH_PARAM, buyer, kind + '_set_favor', sale, 2)
        self.assertEqual((self.base(buyer)['silver'], self.count(buyer, STUFF)), (10 ** 6, 0))
        await self.ok(buyer, 'peddler_buy', *order, HOST)
        self.assertEqual((self.base(buyer)['silver'], self.count(buyer, STUFF)), (802000, 1))

    async def test_repair_batch_order_shape_and_invalid_tail(self):
        seller, buyer = await self.player(), await self.player(silver=10 ** 6)
        sale = await self.list_stuff(seller, 2)
        self.now += 61
        quote = await self.ok(buyer, 'peddler_find_by_nos', {STUFF: 1})
        [item] = quote['sales'][STUFF]
        row = [item['pid'], item['ID'], item['wc'], item['price']]
        self.assertEqual(row, [self.wire(seller), sale, 1, 198000])
        self.assertEqual(quote['lack'], {})
        self.assertEqual((await self.ok(buyer, 'peddler_find_by_nos', {STUFF: 3}))['lack'],
                         {STUFF: 1})
        self.assertEqual(await self.ok(seller, 'peddler_find_by_nos', {STUFF: 1}),
                         {'sales': {}, 'lack': {STUFF: 1}})
        await self.err(trade.ERR_SEARCH_PARAM, buyer, 'peddler_batch_buy', {STUFF: [row, []]})
        await self.err(trade.ERR_SEARCH_PARAM, buyer, 'peddler_batch_buy', [[*row, STUFF], []])
        self.assertEqual((self.base(buyer)['silver'], self.count(buyer, STUFF)), (10 ** 6, 0))
        got = await self.ok(seller, 'peddler_batch_buy', {STUFF: [row]})
        self.assertEqual(got['results'][0]['errcode'], trade.ERR_SELF)
        await self.err(trade.ERR_BUY_FAILED, seller, 'peddler_multi_buy', STUFF, 1, 198000)
        got = await self.ok(buyer, 'peddler_batch_buy', {STUFF: [row, row]})
        self.assertEqual([r['errcode'] for r in got['results']], [0])
        self.assertEqual(self.count(buyer, STUFF), 1)
        self.assertEqual(await self.query('SELECT wc, money FROM trade_listings'), [(1, 182160)])

    async def test_rollback_after_take_restores_both_sides_and_history(self):
        seller, buyer = await self.player(), await self.player(silver=10 ** 6)
        sale = await self.list_stuff(seller, 1)
        self.now += 61
        # Interruption after conditional UPDATE and history, before COMMIT.
        with mock.patch.object(trade, 'queue_sold_notice', side_effect=trade.Refused(
                trade.ERR_BUY_FAILED)):
            self.assertEqual((await self.buy(buyer, seller, sale, 1))[0], trade.ERR_BUY_FAILED)
        self.assertEqual(await self.query('SELECT wc, money FROM trade_listings'), [(1, 0)])
        self.assertEqual(await self.query('SELECT * FROM trade_history'), [])
        buyer = await self.relogin(buyer)
        self.assertEqual((self.base(buyer)['silver'], self.count(buyer, STUFF)), (10 ** 6, 0))
        self.assertEqual((await self.buy(buyer, seller, sale, 1))[0], 0)

    async def test_list_wait_buy_and_draw_the_taxed_proceeds(self):
        seller, buyer = await self.player(), await self.player(silver=2_000_000)
        key = await self.give(seller, STUFF, 10)
        data = await self.ok(seller, 'peddler_sell', key, 10, 198000, {})
        sale_id = data['ID']
        self.assertEqual(seller.event, 'sell')
        self.assertEqual(self.count(seller, STUFF), 0)  # Escrowed, not copied.
        self.assertEqual(self.base(seller)['gold'], 1_000_000 - 100000)
        stall = self.stall(seller)
        self.assertEqual((stall['is_ready'], stall[sale_id]['wc']), (True, 10))

        code, _ = await self.buy(buyer, seller, sale_id, 4)
        self.assertEqual((code, buyer.event), (trade.ERR_BUY_FAILED, 'buy'))  # Review time.
        self.now += 61
        code, data = await self.buy(buyer, seller, sale_id, 4)
        self.assertEqual((code, buyer.event, data['money']), (0, 'real_buy', 792000))
        self.assertEqual(self.count(buyer, STUFF), 4)
        self.assertEqual(self.base(buyer)['silver'], 2_000_000 - 792000)
        # The online seller is never paid behind their back, only the view moves.
        self.assertEqual(self.base(seller)['silver'], 0)
        stall = self.stall(seller)
        self.assertEqual((stall[sale_id]['wc'], stall[sale_id]['money']), (6, 728640))
        self.assertEqual(stall['sell_history'][0]['money'], 728640)
        self.assertEqual(self.stall(buyer)['buy_history'][0]['wc'], 4)
        [(template, reward, sender, content)] = await self.mails(seller)
        self.assertEqual((template, reward, sender), (1, None, '摆摊总管'))
        self.assertIn('728640银两', content)

        data = await self.ok(seller, 'peddler_draw_money', sale_id)
        self.assertEqual((data['money'], seller.event), (728640, 'draw_money'))
        self.assertEqual(self.base(seller)['silver'], 728640)
        await self.err(trade.ERR_NO_EARNING, seller, 'peddler_draw_money', sale_id)
        await self.err(trade.ERR_SALE_SID, buyer, 'peddler_draw_money', sale_id)
        self.assertEqual(self.base(seller)['silver'], 728640)

    async def test_offline_seller_keeps_proceeds_until_login(self):
        seller, buyer = await self.player(), await self.player(silver=2_000_000)
        sale_id = await self.list_stuff(seller, 2)
        del self.world.players[seller.actor.guid]
        self.now += 61
        self.assertEqual((await self.buy(buyer, seller, sale_id, 2))[0], 0)
        seller = await self.relogin(seller)
        data = await self.ok(seller, 'peddler_draw_money', sale_id)
        self.assertEqual(data['money'], 364320)
        self.assertEqual(await self.query('SELECT * FROM trade_listings'), [])
        self.assertNotIn(sale_id, self.stall(seller))

    async def test_refused_listings_change_nothing(self):
        seller = await self.player()
        stuff = await self.give(seller, STUFF, 3)
        bound = await self.give(seller, STUFF + day_play.BIND_OFFSET, 1)
        worn = await self.give_gear(seller)
        await self.edit(seller, lambda s: equipment.move(s, self.tw, worn, remove=False))
        self.assertIn(worn, self.state(seller)['equips_data'])
        await self.edit(seller, lambda s: s.setdefault('task_stuffs_data', {'capacity': 40}).update(
            {'f' * 24: {'No': STUFF, 'wrap_count': 1, 'index': 1}}))
        before = self.state(seller)
        for args, code in (
                ((bound, 1, 198000), trade.ERR_CANNOT_SELL_PEDDLER),
                ((worn, 1, 5000), trade.ERR_CANNOT_SELL_PEDDLER),
                (('f' * 24, 1, 198000), trade.ERR_CANNOT_SELL_PEDDLER),
                (('0' * 24, 1, 198000), trade.ERR_NO_STUFF),
                ((stuff, 4, 198000), trade.ERR_COUNT),
                ((stuff, 0, 198000), trade.ERR_COUNT),
                ((stuff, 1, 197999), trade.ERR_PRICE),
                ((stuff, 1, 98999), trade.ERR_PRICE)):
            await self.err(code, seller, 'peddler_sell', *args)
        await self.err(trade.ERR_CANNOT_SELL_MARKET, seller, 'market_sell', stuff, 1, 1000)
        after = self.state(seller)
        for root in ('base', 'normal_stuffs_data', 'equips_data', 'task_stuffs_data'):
            self.assertEqual(after[root], before[root], root)
        self.assertEqual(await self.query('SELECT * FROM trade_listings'), [])

        poor = await self.player(gold=999)
        key = await self.give(poor, STUFF, 1)
        await self.err(trade.ERR_TANWEI_COST, poor, 'peddler_sell', key, 1, 198000)
        low = await self.player(level=19)
        key = await self.give(low, STUFF, 1)
        await self.err(trade.ERR_LACK_LEVEL, low, 'peddler_sell', key, 1, 198000)
        self.assertEqual((self.count(poor, STUFF), self.count(low, STUFF)), (1, 1))

    async def test_twenty_listings_are_the_stall_limit(self):
        seller = await self.player(gold=10 ** 7)
        key = await self.give(seller, STUFF, 21)
        for _ in range(20):
            await self.ok(seller, 'peddler_sell', key, 1, 198000)
        await self.err(trade.ERR_SIZE_LIMIT, seller, 'peddler_sell', key, 1, 198000)
        self.assertEqual(self.count(seller, STUFF), 1)
        self.assertEqual(self.base(seller)['gold'], 10 ** 7 - 20 * 100000)

    async def test_self_purchase_wrong_price_and_missing_money_are_refused(self):
        seller, buyer = await self.player(silver=10 ** 6), await self.player(silver=197999)
        sale_id = await self.list_stuff(seller, 2)
        self.now += 61
        self.assertEqual((await self.buy(seller, seller, sale_id, 1))[0], trade.ERR_SELF)
        self.assertEqual((await self.buy(buyer, seller, sale_id, 1, 1))[0], trade.ERR_BUY_FAILED)
        self.assertEqual((await self.buy(buyer, seller, sale_id, 3))[0], trade.ERR_COUNT)
        self.assertEqual((await self.buy(buyer, buyer, sale_id, 1))[0], trade.ERR_SALE_SID)
        self.assertEqual((await self.buy(buyer, seller, sale_id, 1, no=GEAR))[0],
                         trade.ERR_SALE_SID)
        self.assertEqual((await self.buy(buyer, seller, sale_id, 1))[0], trade.ERR_LACK_SILVER)
        self.assertEqual((self.base(buyer)['silver'], self.count(buyer, STUFF)), (197999, 0))
        self.now += 86400
        self.assertEqual((await self.buy(buyer, seller, sale_id, 1))[0], trade.ERR_EXPIRED)

    async def test_concurrent_buyers_cannot_copy_one_stack(self):
        seller = await self.player()
        buyers = [await self.player(silver=10 ** 7), await self.player(silver=10 ** 7)]
        sale_id = await self.list_stuff(seller, 5)
        self.now += 61
        with overlapping(trade.Call, store.listing):
            results = await asyncio.gather(*(self.buy(b, seller, sale_id, 5) for b in buyers))
        self.assertEqual(sorted(code for code, _ in results), [0, trade.ERR_BUY_FAILED])
        late = buyers[[code for code, _ in results].index(trade.ERR_BUY_FAILED)]
        self.assertEqual((await self.buy(late, seller, sale_id, 5))[0], trade.ERR_BUY_FAILED)
        self.assertEqual(sum(self.count(b, STUFF) for b in buyers), 5)
        self.assertEqual(sum(10 ** 7 - self.base(b)['silver'] for b in buyers), 5 * 198000)
        [(wc, money)] = await self.query('SELECT wc, money FROM trade_listings')
        self.assertEqual((wc, money), (0, 910800))

    async def test_unlist_reprice_and_relist_expired_stock(self):
        seller = await self.player()
        sale_id = await self.list_stuff(seller, 3)
        await self.err(trade.ERR_PRICE, seller, 'peddler_resell', sale_id, 100)
        self.now += 90000
        data = await self.ok(seller, 'peddler_resell', sale_id, 99000)
        self.assertEqual((data['price'], data['wc']), (99000, 3))
        self.assertEqual(self.base(seller)['gold'], 1_000_000 - 100000 - 100000)
        self.assertEqual(self.stall(seller)[sale_id]['ts'], self.now)
        other = await self.player()
        await self.err(trade.ERR_SALE_SID, other, 'peddler_unsell', sale_id)
        await self.ok(seller, 'peddler_unsell', sale_id)
        self.assertEqual(self.count(seller, STUFF), 3)
        await self.err(trade.ERR_SALE_SID, seller, 'peddler_unsell', sale_id)
        self.assertEqual(self.count(seller, STUFF), 3)

    async def test_gear_keeps_its_roll_and_a_full_bag_rolls_the_purchase_back(self):
        seller, buyer = await self.player(), await self.player(silver=10 ** 6)
        key = await self.give_gear(seller)
        item = self.state(seller)['equip_stuffs_data'][key]
        sale_id = (await self.ok(seller, 'peddler_sell', key, 1, 5000, {}))['ID']
        self.assertNotIn(key, self.state(seller)['equip_stuffs_data'])
        self.now += 61
        found = await self.ok(buyer, 'peddler_find_by_no', GEAR)
        self.assertEqual(found['sales'][0]['extra']['BASE_ATTR'], item['BASE_ATTR'])

        def fill(state):
            for _ in range(state['equip_stuffs_data']['capacity']):
                equipment.grant(state, self.tw, GEAR)

        await self.edit(buyer, fill)
        code, _ = await self.buy(buyer, seller, sale_id, 1, 5000, GEAR)
        self.assertEqual(code, trade.ERR_BAG_EQUIP_FULL)
        self.assertEqual(self.base(buyer)['silver'], 10 ** 6)
        self.assertEqual(await self.query('SELECT wc, money FROM trade_listings'), [(1, 0)])
        self.assertEqual(await self.mails(seller), [])

        def drop(state):
            bag = state['equip_stuffs_data']
            del bag[next(k for k in bag if k != 'capacity')]

        await self.edit(buyer, drop)
        self.assertEqual((await self.buy(buyer, seller, sale_id, 1, 5000, GEAR))[0], 0)
        bag = self.state(buyer)['equip_stuffs_data']
        bought = [v for k, v in bag.items() if k != 'capacity' and v['BASE_ATTR'] == item['BASE_ATTR']
                  and v['BASE_ATTR_RATE'] == item['BASE_ATTR_RATE']]
        self.assertTrue(bought)
        equipment.validate(self.state(buyer), self.tw)

    async def test_search_order_paging_and_favorites(self):
        first, second = await self.player(), await self.player()
        buyer = await self.player()
        high = await self.list_stuff(first, 2, 207900)
        low = await self.list_stuff(second, 3, 188100)
        self.assertEqual((await self.ok(buyer, 'peddler_find_by_no', STUFF))['total'], 0)
        self.now += 61
        data = await self.ok(buyer, 'peddler_find_by_no', STUFF)
        self.assertEqual([row['ID'] for row in data['sales']], [low, high])
        self.assertEqual(data['sales'][0]['pid'], self.wire(second))
        data = await self.ok(buyer, 'peddler_find_by_no', STUFF, skip=1, limit=1, sort=1)
        self.assertEqual((data['total'], [row['ID'] for row in data['sales']]), (2, [low]))
        self.assertEqual(await self.ok(buyer, 'peddler_find_nos_info', [STUFF, GEAR]),
                         {STUFF: 5, GEAR: 0})
        self.assertEqual(len((await self.ok(buyer, 'peddler_find_by_nos', [STUFF]))[STUFF]), 2)
        await self.err(trade.ERR_SEARCH_NO, buyer, 'peddler_find_by_no', 1)

        data = await self.ok(buyer, 'peddler_set_favor', low, 1)
        self.assertEqual(data['_new_favor_add'], {'No': STUFF, 'count': 5})
        data = await self.ok(buyer, 'peddler_get_favors')
        self.assertEqual(data['_favors'], {STUFF: {'No': STUFF, 'count': 5}})
        self.assertEqual(self.stall(buyer)['favors_no'], [STUFF])
        data = await self.ok(buyer, 'peddler_set_favor', STUFF, 0)
        self.assertEqual(data['_favor_rm'], STUFF)
        self.assertEqual((await self.ok(buyer, 'peddler_get_favors'))['_favors'], {})

    async def test_multi_buy_takes_cheapest_first_and_batch_reports_each_item(self):
        first, second = await self.player(), await self.player()
        buyer = await self.player(silver=10 ** 7)
        dear = await self.list_stuff(first, 4, 207900)
        cheap = await self.list_stuff(second, 3, 188100)
        self.now += 61
        data = await self.ok(buyer, 'peddler_multi_buy', STUFF, 5, 207900)
        self.assertEqual((data['count'], data['money']), (5, 3 * 188100 + 2 * 207900))
        self.assertEqual(self.count(buyer, STUFF), 5)
        await self.err(trade.ERR_BUY_FAILED, buyer, 'peddler_multi_buy', STUFF, 1, 188100)
        data = await self.ok(buyer, 'peddler_batch_buy', [
            [self.wire(first), dear, 1, 207900, STUFF],
            [self.wire(second), cheap, 1, 188100, STUFF],
            [self.wire(first), dear, 9, 207900, STUFF]])
        self.assertEqual([row['errcode'] for row in data['results']],
                         [trade.ERR_COUNT, trade.ERR_BUY_FAILED])
        self.assertEqual(self.count(buyer, STUFF), 5)
        self.assertEqual(self.base(buyer)['silver'], 10 ** 7 - (3 * 188100 + 2 * 207900))


class Market(TradeCase):
    async def test_market_price_limit_applies_to_listing_and_repricing(self):
        seller = await self.player()
        key = await self.give(seller, BLACK_GOODS)
        await self.err(trade.ERR_PRICE, seller, 'market_sell', key, 1, 10 ** 10 + 1)
        sale = (await self.ok(seller, 'market_sell', key, 1, 10 ** 10, 0))['ID']
        await self.err(trade.ERR_PRICE, seller, 'market_resell', sale, 10 ** 10 + 1)
        self.assertEqual(await self.query('SELECT price FROM trade_listings'), [(10 ** 10,)])

    async def test_publicity_then_sale_for_black_coin_into_the_bank(self):
        seller, buyer = await self.player(), await self.player(black_coin=10000)
        await self.edit(seller, lambda s: s['silver_bank_data'].update(
            principal=1000000, ts_day_refresh=self.now - 86400))
        sale_id = await self.list_stuff(seller, 5, 1000, BLACK_GOODS, 'market')
        self.assertEqual((await self.ok(buyer, 'market_find_by_no', BLACK_GOODS))['total'], 0)
        data = await self.ok(buyer, 'market_find_publicity_by_no', BLACK_GOODS,
                             skip=0, limit=8, sort=0)
        self.assertEqual(data['total'], 1)
        self.assertEqual(await self.ok(buyer, 'market_find_publicity_nos_info', [BLACK_GOODS]),
                         {BLACK_GOODS: 5})
        await self.ok(buyer, 'market_set_favor', sale_id, 1)
        data = await self.ok(buyer, 'market_get_publicity_favors')
        self.assertEqual(data['_favors'][sale_id]['type'], trade.STATE_PUBLICITY)
        code, _ = await self.buy(buyer, seller, sale_id, 1, 1000, BLACK_GOODS, 'market')
        self.assertEqual(code, trade.ERR_PUBLICITY)

        self.now += 3 * 3600 + 1
        self.assertEqual((await self.ok(buyer, 'market_get_publicity_favors'))['_favors'], {})
        code, _ = await self.buy(buyer, seller, sale_id, 5, 1000, BLACK_GOODS, 'market')
        self.assertEqual((code, self.base(buyer)['black_coin']), (0, 5000))
        [(template, _, sender, _)] = await self.mails(seller)
        self.assertEqual((template, sender),
                         (2, self.tw.rows['tran_emails'][2]['sender']))
        data = await self.ok(seller, 'market_draw_money', sale_id)
        self.assertEqual((data['money'], data['money_type']), (4600, 21))
        bank = self.state(seller)['silver_bank_data']
        self.assertEqual(bank['principal'], 1000000 + 4600)
        self.assertEqual(bank['interest'], 82)
        self.assertEqual(bank['ts_day_refresh'], self.now)

    async def test_black_coin_goods_pay_black_coin(self):
        seller, buyer = await self.player(), await self.player(black_coin=10 ** 7)
        sale_id = await self.list_stuff(seller, 1, 2_000_000, BLACK_COIN_GOODS, 'market')
        self.now += 3 * 3600 + 1
        code, _ = await self.buy(buyer, seller, sale_id, 1, 2_000_000, BLACK_COIN_GOODS, 'market')
        self.assertEqual(code, 0)
        data = await self.ok(seller, 'market_draw_money', sale_id)
        self.assertEqual((data['money'], data['money_type']), (1_840_000, 1))
        self.assertEqual(self.base(seller)['black_coin'], 1_840_000)


class Auctions(TradeCase):
    async def lot(self, seller, no=SHARD, count=1):
        key = await self.give(seller, no, count)
        return (await self.ok(seller, 'auction_sale_sell', key, no, count))['id']

    async def bid(self, bidder, lot_id, price, no=SHARD, replaced=0):
        serial = self.tw.get('auction_sale_items', no)['id']
        return await self.call(bidder, 'auction_bid', lot_id, serial, price, 0, replaced)

    async def end_of(self, lot_id):
        return (await self.query('SELECT end_time FROM auction_lots WHERE lot_id=?', lot_id))[0][0]

    async def test_listing_browsing_and_attention(self):
        seller, watcher = await self.player(), await self.player()
        lot_id = await self.lot(seller)
        self.assertEqual(self.count(seller, SHARD), 0)
        self.assertEqual(self.state(seller)['auction']['auction_ids'], [lot_id])
        data = await self.ok(seller, 'auction_sale_try_get_my_sales')
        self.assertEqual(data['pid'], self.wire(seller))
        [entry] = data['auctions']
        self.assertEqual((entry['id'], entry['serial_id'], entry['max_info']['max_price']),
                         (lot_id, 1018, 15000))
        self.assertFalse(entry['max_info']['max_pid'])
        self.assertEqual(entry['flag'], 'auction_sale_' + str(auction.sale_index(MORNING)))
        data = await self.ok(watcher, 'auction_sale_get_all_auctions_info')
        self.assertEqual(data['ret'], {SHARD: 1})
        data = await self.ok(watcher, 'auction_find_by_no', SHARD, 0, 8, 0, 0)
        self.assertEqual((data['total'], data['sales'][0]['id']), (1, lot_id))
        data = await self.ok(watcher, 'auction_sale_get_single_auction_info', lot_id)
        self.assertEqual(data['No'], SHARD)
        await self.err(auction.AUCTION_NOT_EXIST, watcher,
                       'auction_sale_get_single_auction_info', '0' * 24)

        await self.ok(watcher, 'auction_attention', lot_id)
        await self.err(auction.ATTENTION_HAS, watcher, 'auction_attention', lot_id)
        for name, args in (('auction_refresh_attention', ()),
                           ('auction_sale_get_all_attentions', ([lot_id],))):
            data = await self.ok(watcher, name, *args)
            self.assertEqual([row['id'] for row in data['auctions']], [lot_id], name)
        await self.ok(watcher, 'auction_cancel_attention', lot_id)
        await self.err(auction.ATTENTION_HAS_NOT, watcher, 'auction_cancel_sale_attention', lot_id)

    async def test_bad_auction_parameters_do_not_move_money_or_stock(self):
        seller = await self.player()
        bidder = await self.player(black_coin=20000)
        key = await self.give(seller, SHARD)
        await self.err(auction.NO_NOT_ALLOWED, seller, 'auction_sale_sell', key, {}, 1)
        lot = (await self.ok(seller, 'auction_sale_sell', key, SHARD, 1))['id']
        await self.err(auction.AUCTION_NOT_IN_TABLE, bidder, 'auction_find_by_no', [], 0, 1, 0, 0)
        await self.err(auction.INVALID_PRICE, bidder, 'auction_find_by_no', SHARD, 0, 1, 0, {})
        await self.err(auction.AUCTION_NOT_EXIST, bidder, 'auction_sale_get_all_attentions', [[]])
        await self.err(auction.AUCTION_NOT_IN_TABLE, bidder, 'auction_bid', lot, 1018.0, 15000, 0, 0)
        for kind, count in ((0.0, 0), ([], 1), (0, 10 ** 11)):
            await self.err(auction.INVALID_PRICE, bidder, 'auction_bid', lot, 1018, 15000, kind, count)
        self.assertEqual(self.base(bidder)['black_coin'], 20000)
        self.assertEqual(await self.query('SELECT * FROM auction_bids'), [])

    async def test_concurrent_outbids_refund_once_and_full_bag_keeps_winnings(self):
        seller = await self.player()
        first, second, third = [await self.player(black_coin=20000) for _ in range(3)]
        lot = await self.lot(seller)
        self.assertEqual((await self.bid(first, lot, 15000))[0], 0)
        with overlapping(auction.Call, store.lot):
            results = await asyncio.gather(*(self.bid(b, lot, 15750) for b in (second, third)))
        self.assertEqual(sorted(code for code, _ in results), [0, auction.INVALID_PRICE])
        winner = second if results[0][0] == 0 else third
        self.assertEqual(self.base(first)['black_coin'], 20000)
        self.assertEqual(await self.query('SELECT state FROM auction_bids ORDER BY id'),
                         [(store.REFUNDED,), (store.HELD,)])
        self.assertEqual(await self.query(
            "SELECT claimed FROM trade_parcels WHERE key LIKE 'auction-refund-%'"), [(1,)])
        size, cap = self.normal_items.limits(SHARD)
        self.assertIsNone(cap)
        key = await self.give(winner, SHARD, size * self.tw.get('stuff_config', 23)['initial_num'])
        self.now = await self.end_of(lot)
        await asyncio.gather(auction.tick(self.world.app), auction.tick(self.world.app))
        self.assertEqual(self.base(seller)['black_coin'], 14490)
        self.assertEqual(self.count(winner, 3148026, 1), 0)
        self.assertEqual(len(await self.db.chat(store.parcels, winner.session.char.id)), 1)
        await self.edit(winner, lambda s: s['zhenfa_stuffs_data'].pop(key))
        for _ in range(2):
            await self.ok(winner, 'auction_sale_try_get_my_hold_auctions')
        self.assertEqual(self.count(winner, 3148026, 1), 1)
        self.assertEqual(await self.db.chat(store.parcels, winner.session.char.id), [])
        self.assertEqual(await self.query('SELECT state FROM auction_bids ORDER BY id'),
                         [(store.REFUNDED,), (store.WON,)])

    async def test_listing_refusals_and_server_limit(self):
        low, seller = await self.player(level=144), await self.player()
        key = await self.give(low, SHARD)
        await self.err(auction.SALE_LEVEL, low, 'auction_sale_sell', key, SHARD, 1)
        key = await self.give(seller, SHARD, 2)
        await self.err(auction.PERBLOCK_BIGGER, seller, 'auction_sale_sell', key, SHARD, 2)
        await self.err(auction.NO_NOT_ALLOWED, seller, 'auction_sale_sell', key, STUFF, 1)
        await self.err(auction.SELL_NO_STUFF, seller, 'auction_sale_sell', key, ORB, 1)
        bound = await self.give(seller, SHARD + day_play.BIND_OFFSET)
        await self.err(auction.CANNOT_SELL, seller, 'auction_sale_sell', bound, SHARD, 1)
        self.assertEqual((self.count(seller, SHARD), self.count(seller, SHARD, 1)), (2, 1))
        for _ in range(3):
            await self.lot(await self.player(), ORB)
        key = await self.give(seller, ORB)
        await self.err(auction.NUM_LIMIT, seller, 'auction_sale_sell', key, ORB, 1)
        self.assertEqual(self.count(seller, ORB), 1)

    async def test_outbid_money_returns_once_and_the_winner_gets_the_bound_item(self):
        seller = await self.player()
        first = await self.player(black_coin=20000)
        second = await self.player(black_coin=20000)
        lot_id = await self.lot(seller)
        self.assertEqual((await self.bid(seller, lot_id, 15000))[0], auction.OWN_LOT)
        self.assertEqual((await self.bid(first, lot_id, 14999))[0], auction.INVALID_PRICE)
        code, data = await self.bid(first, lot_id, 15000)
        self.assertEqual((code, data['direct_buy']), (0, False))
        self.assertEqual(data['auction']['max_info']['max_pid'], self.wire(first))
        self.assertEqual(self.base(first)['black_coin'], 5000)
        self.assertEqual((await self.bid(first, lot_id, 16000))[0], auction.AUCTION_ALREADY_MAX)
        self.assertEqual((await self.bid(second, lot_id, 15749))[0], auction.INVALID_PRICE)
        self.assertEqual((await self.bid(second, lot_id, 15750))[0], 0)
        # Silver bills cannot be mailed: the online loser is credited from escrow.
        self.assertEqual(self.base(first)['black_coin'], 20000)
        self.assertEqual(self.base(second)['black_coin'], 20000 - 15750)
        self.assertEqual([row[0] for row in await self.mails(first)], [2452])
        for _ in range(2):
            await self.ok(first, 'auction_sale_get_all_auctions_info')
        self.assertEqual(self.base(first)['black_coin'], 20000)
        data = await self.ok(first, 'auction_refresh_history_bid', 1)
        self.assertEqual([row['id'] for row in data['auctions']], [lot_id])
        data = await self.ok(second, 'auction_sale_try_get_my_hold_auctions')
        self.assertEqual([row['id'] for row in data['auctions']], [lot_id])

        self.now = await self.end_of(lot_id)
        await auction.tick(self.world.app)
        await auction.tick(self.world.app)
        self.assertEqual(self.count(second, 3148026, 1), 1)
        self.assertEqual(self.count(second, SHARD), 0)
        self.assertEqual(self.base(seller)['black_coin'], 15750 - 1260)
        self.assertEqual(self.base(first)['black_coin'], 20000)
        self.assertEqual(self.state(seller)['auction']['sell_history'][0]['price'], 14490)
        self.assertEqual(self.state(second)['auction']['buy_history'][0]['price'], 15750)
        self.assertEqual(self.state(seller)['auction']['auction_ids'], [])
        self.assertEqual([row[0] for row in await self.mails(second)], [2450])
        self.assertEqual([row[0] for row in await self.mails(seller)], [2451])
        self.assertEqual((await self.bid(first, lot_id, 20000))[0], auction.AUCTION_HAS_FINISH)
        self.assertEqual(self.base(first)['black_coin'], 20000)

    async def test_yuanbao_covers_silver_bills_and_returns_as_yuanbao(self):
        seller = await self.player()
        first = await self.player(black_coin=14000, diamond=10)
        second = await self.player(black_coin=20000)
        lot_id = await self.lot(seller)
        code, _ = await self.bid(first, lot_id, 14000, replaced=10)
        self.assertEqual(code, 0)
        self.assertEqual((self.base(first)['black_coin'], self.base(first)['diamond']), (0, 0))
        self.assertEqual((await self.bid(second, lot_id, 15750))[0], 0)
        self.assertEqual((self.base(first)['black_coin'], self.base(first)['diamond']), (14000, 10))
        orb = await self.lot(await self.player(), ORB)
        code, _ = await self.bid(second, orb, 10000, ORB, replaced=1)
        self.assertEqual(code, auction.AUCTION_NOT_EXCHANGE)
        self.assertEqual((await self.bid(second, orb, 10000, ORB))[0],
                         auction.AUCTION_NOT_ENOUGH_MONEY)

    async def test_concurrent_bids_freeze_only_the_winner(self):
        seller = await self.player()
        bidders = [await self.player(black_coin=20000), await self.player(black_coin=20000)]
        lot_id = await self.lot(seller)
        with overlapping(auction.Call, store.lot):
            results = await asyncio.gather(*(self.bid(b, lot_id, 15000) for b in bidders))
        self.assertEqual(sorted(code for code, _ in results), [0, auction.INVALID_PRICE])
        late = bidders[[code for code, _ in results].index(auction.INVALID_PRICE)]
        self.assertEqual((await self.bid(late, lot_id, 15000))[0], auction.INVALID_PRICE)
        self.assertEqual(sorted(self.base(b)['black_coin'] for b in bidders), [5000, 20000])

    async def test_late_bids_extend_up_to_two_hours(self):
        seller = await self.player()
        bidders = [await self.player(black_coin=10 ** 6), await self.player(black_coin=10 ** 6)]
        lot_id = await self.lot(seller)
        end = await self.end_of(lot_id)
        self.now = end - 30
        self.assertEqual((await self.bid(bidders[0], lot_id, 15000))[0], 0)
        self.assertEqual(await self.end_of(lot_id), self.now + 90)
        await self.db.chat(store.immediate, lambda db: db.execute(
            'UPDATE auction_lots SET extend_total=7190'))
        self.now = await self.end_of(lot_id) - 1
        self.assertEqual((await self.bid(bidders[1], lot_id, 15750))[0], 0)
        self.assertEqual(await self.end_of(lot_id), self.now + 1 + 10)

    async def test_unsold_stock_comes_back_by_mail(self):
        seller = await self.player()
        lot_id = await self.lot(seller)
        del self.world.players[seller.actor.guid]
        self.now = await self.end_of(lot_id)
        await auction.tick(self.world.app)
        await auction.tick(self.world.app)
        [(template, reward, _, _)] = await self.mails(seller)
        self.assertEqual((template, reward['stuffs']), (2453, [[SHARD, 1]]))
        seller = await self.relogin(seller)
        await self.ok(seller, 'auction_sale_try_get_my_sales')
        self.assertEqual(self.state(seller)['auction']['auction_ids'], [])

    async def test_direct_buy_settles_at_once_and_mails_the_set(self):
        seller, buyer = await self.player(), await self.player(diamond=5000)
        lot_id = await self.lot(seller, CLOTH)
        code, data = await self.bid(buyer, lot_id, 4500, CLOTH)
        self.assertEqual((code, data['direct_buy']), (0, True))
        self.assertEqual(self.base(buyer)['diamond'], 1000)
        self.assertEqual(self.base(seller)['diamond'], 3680)
        [(template, reward, _, _)] = await self.mails(buyer)
        self.assertEqual((template, sorted(reward['stuffs'])),
                         (2450, [[201673, 1], [202673, 1]]))

    async def test_offline_settlement_waits_for_the_next_login(self):
        seller, buyer = await self.player(), await self.player(black_coin=15000)
        lot_id = await self.lot(seller)
        self.assertEqual((await self.bid(buyer, lot_id, 15000))[0], 0)
        for player in (seller, buyer):
            del self.world.players[player.actor.guid]
        self.now = await self.end_of(lot_id)
        await auction.tick(self.world.app)
        seller, buyer = await self.relogin(seller), await self.relogin(buyer)
        for player in (seller, buyer):
            await self.ok(player, 'auction_sale_try_get_my_sales')
            await self.ok(player, 'auction_sale_try_get_my_sales')
        self.assertEqual(self.base(seller)['black_coin'], 13800)
        self.assertEqual(self.count(buyer, 3148026, 1), 1)


if __name__ == '__main__':
    unittest.main()
