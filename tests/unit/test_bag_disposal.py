"""TW ordinary-bag disposal rules, atomic batches and route callbacks."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, call

from hjyy.entities.avatar_members.imp_bag_disposal import dispose
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import bag_disposal
from hjyy.services import shop
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View


class _Props:
    def __init__(self, state):
        self.state = state

    def snapshot(self, view):
        return deepcopy(CATALOG.project(self.state, view))


class _World:
    def __init__(self, tw, items, props):
        self.tw = tw
        self.normal_items = items
        self.props = props
        self.flushed = 0
        self.receipts = []
        self.app = SimpleNamespace(db=SimpleNamespace(delivered=AsyncMock()))
        self.app.world = self

    async def change_locked(self, player, operation, mutate):
        candidate = deepcopy(self.props.state)
        mutate(candidate)
        CATALOG.validate(candidate)
        self.props.state = candidate
        receipt = f'receipt-{len(self.receipts)}'
        self.receipts.append((operation, receipt))
        return receipt

    async def flush_owner(self, player):
        self.flushed += 1


class BagDisposalTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def state(self, gold=0):
        data = {'base': {'gold': gold}}
        self.items.initialize(data)
        return data

    def add(self, state, no, count=1):
        self.items.grant(state, no, count)
        for key, item in item_entries(state[NORMAL_BAG]):
            if item['No'] == no:
                return key
        raise AssertionError('missing item')

    def test_throw_one_requires_discard_button_and_preserves_other_slots(self):
        state = self.state()
        good, other = self.add(state, 39563), self.add(state, 3166924)
        self.assertEqual(bag_disposal.throw_one(state, self.tw, good.encode()), bag_disposal.OK)
        self.assertNotIn(good, state[NORMAL_BAG])
        self.assertIn(other, state[NORMAL_BAG])
        before = deepcopy(state)
        key = self.add(state, 201135)
        before = deepcopy(state)
        self.assertEqual(bag_disposal.throw_one(state, self.tw, key.encode()),
                         bag_disposal.BAD_ITEM)
        self.assertEqual(state, before)
        for raw in (b'0' * 24, b'bad', None, '0' * 24):
            self.assertEqual(bag_disposal.throw_one(state, self.tw, raw), bag_disposal.BAD_ID)
        self.assertEqual(state, before)
        state[BAG] = {key: dict(state[NORMAL_BAG][key])}
        self.assertEqual(bag_disposal.throw_one(state, self.tw, key.encode()),
                         bag_disposal.BAD_ID)
        self.assertEqual(state[NORMAL_BAG][key], before[NORMAL_BAG][key])

    def test_throw_multi_is_atomic_and_reports_per_item_success(self):
        state = self.state()
        one, two, three = (self.add(state, no) for no in (3166924, 39563, 301009))
        survivor = self.add(state, 820801)
        ids = [x.encode() for x in (one, two, three)]
        err, results = bag_disposal.throw_multi(state, self.tw, ids)
        self.assertEqual((err, results), (bag_disposal.OK, [0, 0, 0]))
        self.assertEqual(set(state[NORMAL_BAG]) - {'capacity'}, {survivor})
        state = self.state()
        good = self.add(state, 39563)
        bad = self.add(state, 201135)
        before = deepcopy(state)
        for raw_ids, code in (
                ([good.encode(), bad.encode()], bag_disposal.BAD_ITEM),
                ([good.encode(), good.encode()], bag_disposal.BAD_INPUT),
                ([b'0' * 24], bag_disposal.BAD_ID),
                ([good.encode(), b'bad'], bag_disposal.BAD_INPUT),
                ([], bag_disposal.BAD_COUNT),
                (tuple([good.encode()]), bag_disposal.BAD_COUNT),
                ([good.encode()] * (state[NORMAL_BAG]['capacity'] + 1),
                 bag_disposal.BAD_COUNT)):
            self.assertEqual(bag_disposal.throw_multi(state, self.tw, raw_ids),
                             (code, []))
            self.assertEqual(state, before)

    def test_sell_multi_recycles_and_rolls_back_whole_batch(self):
        state = self.state(100)
        one, two, three = (self.add(state, no) for no in (39563, 301009, 820801))
        self.items.grant(state, 301009, 2)
        self.items.grant(state, 820801, 1)
        # Explicitly verify the real wraplimit-driven stack split.
        for key, item in item_entries(state[NORMAL_BAG]):
            if item['No'] == 301009:
                two = key
            if item['No'] == 820801:
                three = key
        entries = [[one.encode(), 1], (two.encode(), 2), [three.encode(), 1]]
        err, results = bag_disposal.sell_multi(state, self.items, entries)
        self.assertEqual((err, results), (bag_disposal.OK, [0, 0, 0]))
        self.assertEqual(state['base']['gold'], 100 + 10000 + 100000 + 1)
        remaining = {item['No']: item['wrap_count']
                     for _, item in item_entries(state[NORMAL_BAG])}
        self.assertEqual(remaining, {301009: 1, 820801: 1})

        state = self.state(5)
        sellable = self.add(state, 39563)
        blocked = self.add(state, 3166924)
        before = deepcopy(state)
        self.assertEqual(bag_disposal.sell_multi(
            state, self.items, [[sellable.encode(), 1], (blocked.encode(), 1)]),
            (bag_disposal.CANNOT_SELL, []))
        self.assertEqual(state, before)
        self.assertEqual(bag_disposal.sell_multi(
            state, self.items, [[sellable.encode(), 2]]), (bag_disposal.BAD_COUNT, []))
        state_normal = state[NORMAL_BAG]
        self.assertEqual(bag_disposal.sell_multi(
            state, self.items, [[sellable.encode(), 1], [sellable.encode(), 1]]),
            (bag_disposal.BAD_INPUT, []))
        for entries in ([], [[sellable.encode()]], [[None, 1]],
                        [[sellable.encode(), 0]], [[sellable.encode(), True]],
                        tuple([[sellable.encode(), 1]])):
            self.assertNotEqual(bag_disposal.sell_multi(state, self.items, entries)[0], 0)
            self.assertEqual(state, before)
        self.assertEqual(bag_disposal.sell_multi(
            state, self.items, [[b'0' * 24, 1]]), (bag_disposal.BAD_ID, []))
        self.assertEqual(state, before)
        self.assertEqual(state[NORMAL_BAG], state_normal)

    def make_session(self, state):
        props = _Props(state)
        world = _World(self.tw, self.items, props)
        app = world.app
        session = SimpleNamespace(
            app=app, entity=SimpleNamespace(guid=1), state='IN_GAME',
            reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()))
        player = SimpleNamespace(
            actor=SimpleNamespace(properties=props), session=session,
            pending=False, lock=asyncio.Lock())
        world.players = {1: player}
        return world, session, props

    async def test_single_throw_and_discard_callbacks_and_commit(self):
        state = self.state()
        good, other = self.add(state, 39563), self.add(state, 3166924)
        world, session, props = self.make_session(state)
        await dispose(session, 'rpc_throw_stuff', (good.encode(),))
        self.assertNotIn(good, props.state[NORMAL_BAG])
        self.assertIn(other, props.state[NORMAL_BAG])
        self.assertEqual(session.reply.await_args_list, [
            call('rpc_stuff_operation_back', bag_disposal.THROW, 0, {})])
        self.assertEqual(world.flushed, 1)
        world.app.db.delivered.assert_awaited_once_with(world.receipts[0][1])

        state = self.state()
        blocked = self.add(state, 201135)
        world, session, props = self.make_session(state)
        before = deepcopy(state)
        await dispose(session, 'rpc_discard_stuff', (blocked.encode(),))
        self.assertEqual(props.state, before)
        self.assertEqual(session.reply.await_args_list, [
            call('rpc_stuff_operation_back', bag_disposal.DISCARD,
                 bag_disposal.BAD_ITEM, {})])
        self.assertEqual(world.receipts, [])
        self.assertEqual(world.flushed, 0)
        world.app.db.delivered.assert_not_awaited()

    async def test_batch_throw_sends_one_callback_per_item_and_rolls_back(self):
        state = self.state()
        keys = [self.add(state, no) for no in (3166924, 39563, 301009)]
        world, session, props = self.make_session(state)
        await dispose(session, 'rpc_throw_stuff_multi',
                      ([key.encode() for key in keys],))
        for key in keys:
            self.assertNotIn(key, props.state[NORMAL_BAG])
        self.assertEqual(session.reply.await_args_list, [
            call('rpc_stuff_operation_back', bag_disposal.THROW, 0, {})] * 3)
        self.assertEqual(world.flushed, 1)
        world.app.db.delivered.assert_awaited_once_with(world.receipts[0][1])

        state = self.state()
        good, bad = self.add(state, 39563), self.add(state, 201135)
        world, session, props = self.make_session(state)
        before = deepcopy(state)
        await dispose(session, 'rpc_throw_stuff_multi',
                      ([good.encode(), bad.encode()],))
        self.assertEqual(props.state, before)
        self.assertEqual(session.reply.await_args_list, [
            call('rpc_stuff_operation_back', bag_disposal.THROW,
                 bag_disposal.BAD_ITEM, {})])
        self.assertEqual(world.receipts, [])
        self.assertEqual(world.flushed, 0)

    async def test_batch_sell_sends_callbacks_and_rolls_back_on_error(self):
        state = self.state(5)
        first = self.add(state, 39563)
        second = self.add(state, 301009)
        self.items.grant(state, 301009, 2)
        for key, item in item_entries(state[NORMAL_BAG]):
            if item['No'] == 301009:
                second = key
        world, session, props = self.make_session(state)
        await dispose(session, 'rpc_sell_stuff_multi',
                      ([[first.encode(), 1], [second.encode(), 2]],))
        self.assertEqual(props.state['base']['gold'], 5 + 10000 + 100000)
        self.assertNotIn(first, props.state[NORMAL_BAG])
        self.assertEqual(props.state[NORMAL_BAG][second]['wrap_count'], 1)
        self.assertEqual(session.reply.await_args_list, [
            call('rpc_stuff_operation_back', bag_disposal.SELL, 0, {})] * 2)
        self.assertEqual(world.flushed, 1)
        world.app.db.delivered.assert_awaited_once_with(world.receipts[0][1])

        state = self.state(5)
        sellable = self.add(state, 39563)
        blocked = self.add(state, 3166924)
        world, session, props = self.make_session(state)
        before = deepcopy(state)
        await dispose(session, 'rpc_sell_stuff_multi',
                      ([[sellable.encode(), 1], [blocked.encode(), 1]],))
        self.assertEqual(props.state, before)
        self.assertEqual(session.reply.await_args_list, [
            call('rpc_stuff_operation_back', bag_disposal.SELL,
                 bag_disposal.CANNOT_SELL, {})])
        self.assertEqual(world.receipts, [])
        self.assertEqual(world.flushed, 0)
        world.app.db.delivered.assert_not_awaited()

    def test_registry_registers_the_four_catalog_routes(self):
        registry = Registry().current
        for name in ('rpc_throw_stuff', 'rpc_discard_stuff',
                     'rpc_throw_stuff_multi', 'rpc_sell_stuff_multi'):
            method = registry.by_name[name]
            self.assertEqual(method.arity, (1,))
            self.assertEqual(method.requires, 'catalog')
