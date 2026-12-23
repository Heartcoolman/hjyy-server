"""TW secret-item unlock state, routing and boss-drop interoperability."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from hjyy.services import battle_rewards, miwen
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, LIVE
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions


class _Props:
    def __init__(self, state):
        self.state = state

    def snapshot_root(self, name, view):
        return deepcopy(CATALOG.project(self.state, view).get(name))

    def snapshot(self, view):
        return deepcopy(CATALOG.project(self.state, view))


class _World:
    def __init__(self, tw, props):
        self.tw = tw
        self.props = props
        self.flushed = 0
        self.receipts = []
        self.app = SimpleNamespace(db=SimpleNamespace(delivered=AsyncMock()))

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


class MiwenUnlock(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def state(self, number, count=1):
        data = {'base': {'level': 1}}
        self.items.initialize(data)
        self.items.grant(data, number, count)
        return data

    @staticmethod
    def only_key(state):
        for key, item in item_entries(state[NORMAL_BAG]):
            if item['No'] in (3166924, 3166001):
                return key
        raise AssertionError('missing miwen item')

    def test_schema_is_private_persistent_and_observer_hidden(self):
        verify_permissions(CATALOG)
        self.assertNotIn(miwen.ROOT, LIVE.children)
        rule = CATALOG.children[miwen.ROOT]
        self.assertEqual(int(rule.flags), 10)
        self.assertTrue(rule.allows(View.OWNER))
        self.assertTrue(rule.allows(View.STORE))
        self.assertFalse(rule.allows(View.OBSERVER))
        news = rule.children[miwen.UNLOCKED]
        self.assertEqual(int(news.flags), 10)
        self.assertEqual(news.keys, (int,))
        self.assertEqual(int(news.item.flags), 10)
        self.assertEqual(news.item.keys, (int,))
        self.assertEqual(int(news.item.item.flags), 10)
        state = {miwen.ROOT: {miwen.UNLOCKED: {3: {42: 1700000000}}}}
        self.assertEqual(CATALOG.project(state, View.OWNER)[miwen.ROOT], state[miwen.ROOT])
        self.assertEqual(CATALOG.project(state, View.STORE)[miwen.ROOT], state[miwen.ROOT])
        self.assertNotIn(miwen.ROOT, CATALOG.project(state, View.OBSERVER))

    def test_unlock_item_consumes_one_unknown_secret_and_rejects_duplicate(self):
        data = self.state(3166924)
        key = self.only_key(data)
        saved = deepcopy(data)
        self.assertEqual(miwen.unlock_item(saved, self.tw, key, 1700000000),
                         (miwen.OK, 3166924, 42))
        self.assertNotIn(key, saved[NORMAL_BAG])
        self.assertEqual(saved[miwen.ROOT],
                         {miwen.UNLOCKED: {3: {42: 1700000000}}})

        stacked = self.state(3166001, 2)
        stack_key = self.only_key(stacked)
        self.assertEqual(miwen.unlock_item(stacked, self.tw, stack_key, 1700000001),
                         (miwen.OK, 3166001, 80))
        self.assertEqual(stacked[NORMAL_BAG][stack_key]['wrap_count'], 1)
        self.assertEqual(stacked[miwen.ROOT],
                         {miwen.UNLOCKED: {2: {80: 1700000001}}})
        after_first = deepcopy(stacked)
        self.assertEqual(miwen.unlock_item(stacked, self.tw, stack_key, 1700000002),
                         (miwen.FORBIDDEN, 3166001, 80))
        self.assertEqual(stacked, after_first)
        self.assertEqual(miwen.ALREADY_UNLOCKED, 6)

    def test_unlock_item_rejects_malformed_and_cross_bag_requests_without_mutation(self):
        state = {'base': {'level': 1}}
        self.items.initialize(state)
        self.items.grant(state, 3166924, 1)
        key = self.only_key(state)
        before = deepcopy(state)
        for bad_key in (None, 7, '', 'capacity', 'f' * 24):
            self.assertEqual(miwen.unlock_item(state, self.tw, bad_key, 1700000000),
                             (miwen.BAD_ID, None, None))
        state[BAG] = {key: dict(state[NORMAL_BAG][key])}
        self.assertEqual(miwen.unlock_item(state, self.tw, key, 1700000000),
                         (miwen.BAD_ID, None, None))
        state[BAG].clear()
        state[NORMAL_BAG][key]['wrap_count'] = 0
        self.assertEqual(miwen.unlock_item(state, self.tw, key, 1700000000),
                         (miwen.BAD_ID, None, None))
        state[NORMAL_BAG][key]['wrap_count'] = 1
        state[NORMAL_BAG][key]['No'] = 999999
        self.assertEqual(miwen.unlock_item(state, self.tw, key, 1700000000),
                         (miwen.BAD_ITEM, None, None))
        state = before
        saved = deepcopy(state)
        for now in (0, -1, True, 1.0, '1'):
            self.assertNotEqual(miwen.unlock_item(state, self.tw, key, now)[0], miwen.OK)
            self.assertEqual(state, saved)

        fake = SimpleNamespace(rows={
            'tianjimilu_miwen_stuff': {3166924: {'no': 3166924, 'secret_id': 42}},
            'tianjimilu_miwen_base': {42: {'id': 42, 'type_1': 3}},
        })
        trial = deepcopy(state)
        fake.rows['tianjimilu_miwen_stuff'][3166924]['no'] = 1
        self.assertEqual(miwen.unlock_item(trial, fake, key, 1700000000),
                         (miwen.BAD_ITEM, 3166924, None))
        self.assertEqual(trial, saved)
        fake.rows['tianjimilu_miwen_stuff'][3166924]['no'] = 3166924
        fake.rows['tianjimilu_miwen_base'][42]['id'] = 41
        self.assertEqual(miwen.unlock_item(trial, fake, key, 1700000000),
                         (miwen.BAD_ITEM, 3166924, 42))
        self.assertEqual(trial, saved)
        fake.rows['tianjimilu_miwen_base'][42] = {'id': 42, 'type_1': 1}
        self.assertEqual(miwen.unlock_item(trial, fake, key, 1700000000),
                         (miwen.BAD_ITEM, 3166924, 42))
        self.assertEqual(trial, saved)
        del fake.rows['tianjimilu_miwen_stuff'][3166924]
        self.assertEqual(miwen.unlock_item(trial, fake, key, 1700000000),
                         (miwen.BAD_ITEM, None, None))
        self.assertEqual(trial, saved)

    async def test_use_locked_commits_and_observer_cannot_see_private_root(self):
        data = self.state(3166924)
        key = self.only_key(data)
        props = _Props(data)
        world = _World(self.tw, props)
        session = SimpleNamespace(reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()))
        player = SimpleNamespace(actor=SimpleNamespace(properties=props), session=session)
        with patch('hjyy.services.miwen.time.time', return_value=1700000000):
            self.assertTrue(await miwen.use_locked(world, player, key))
        self.assertEqual(props.state[miwen.ROOT],
                         {miwen.UNLOCKED: {3: {42: 1700000000}}})
        self.assertNotIn(key, props.state[NORMAL_BAG])
        self.assertEqual(session.reply.await_args_list, [call(
            'rpc_stuff_operation_back', miwen.USE, miwen.OK, {'No': 3166924})])
        self.assertEqual(world.flushed, 1)
        world.app.db.delivered.assert_awaited_once_with(world.receipts[0][1])
        self.assertNotIn(miwen.ROOT, CATALOG.project(props.state, View.OBSERVER))
        self.assertNotIn(NORMAL_BAG, CATALOG.project(props.state, View.OBSERVER))
        self.assertIn(miwen.ROOT, CATALOG.project(props.state, View.OWNER))

    async def test_use_locked_partial_stack_only_decrements_once(self):
        data = self.state(3166001, 2)
        key = self.only_key(data)
        props = _Props(data)
        world = _World(self.tw, props)
        session = SimpleNamespace(reply=AsyncMock(), conn=SimpleNamespace(abort=Mock()))
        player = SimpleNamespace(actor=SimpleNamespace(properties=props), session=session)
        with patch('hjyy.services.miwen.time.time', return_value=1700000001):
            self.assertTrue(await miwen.use_locked(world, player, key))
        self.assertEqual(props.state[NORMAL_BAG][key]['wrap_count'], 1)
        saved = deepcopy(props.state)
        with patch('hjyy.services.miwen.time.time', return_value=1700000002):
            self.assertTrue(await miwen.use_locked(world, player, key))
        self.assertEqual(props.state, saved)
        self.assertEqual(session.reply.await_args_list, [
            call('rpc_stuff_operation_back', miwen.USE, miwen.OK, {'No': 3166001}),
            call('rpc_stuff_operation_back', miwen.USE, miwen.FORBIDDEN, {'No': 3166001}),
        ])
        self.assertEqual(len(world.receipts), 1)
        self.assertEqual(world.flushed, 1)

    async def test_use_locked_leaves_other_items_to_the_outfit_handler(self):
        data = self.state(313001)
        key = next(key for key, item in item_entries(data[NORMAL_BAG]))
        props = _Props(data)
        world = _World(self.tw, props)
        session = SimpleNamespace(reply=AsyncMock())
        player = SimpleNamespace(actor=SimpleNamespace(properties=props), session=session)
        self.assertFalse(await miwen.use_locked(world, player, key))
        self.assertEqual(session.reply.await_count, 0)
        self.assertEqual(world.receipts, [])

    def test_battle_rewards_recognizes_the_unlocked_secret(self):
        data = self.state(3166924)
        key = self.only_key(data)
        encounter = battle_rewards.Encounter(
            owner=b'owner', team=b'team', monster=b'monster',
            secret=battle_rewards.Secret(3, 3166924, 0.1))
        self.assertEqual(battle_rewards.outcome(encounter, data[NORMAL_BAG], {}), 'held')
        self.assertEqual(miwen.unlock_item(data, self.tw, key, 1700000000)[0], miwen.OK)
        self.assertEqual(battle_rewards.outcome(
            encounter, data[NORMAL_BAG], data[miwen.ROOT][miwen.UNLOCKED]), 'unlocked')
