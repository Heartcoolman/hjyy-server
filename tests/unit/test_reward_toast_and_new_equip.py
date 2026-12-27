"""TW rpc_reward_recieve and rpc_stuff_got_new runtime notice contracts."""
from copy import deepcopy
from dataclasses import replace
from uuid import uuid4
import unittest

from generated import common_pb2 as pb
from hjyy.protocol import rpc_index
from hjyy.services import equipment, money_exchange, stacks
from hjyy.services.runtime import (fast_use_events, new_equip_got_events,
                                   reward_toast_payload)
from hjyy.services.task_items import NORMAL_BAG, NormalItems
from hjyy.services.tw_data import TwData
from tests.e2e.world_case import WorldCase
from tests.simulator.protocol import apply_area_updates, read_prop

EQUIP = 101401
WEARABLE = 101001
ITEM, OTHER_ITEM = 315000, 309001


def _client_reward_checks(test, tw, payload):
    """Mirror the TW GuiRewardHandler/RewardPack accesses that can raise."""
    test.assertIsInstance(payload, dict)
    test.assertEqual(list(payload), ['reward'])
    reward = payload['reward']
    test.assertIsInstance(reward, dict)
    test.assertLessEqual(set(reward), {'exp', 'tokens', 'stuffs', 'special_stuffs'})
    if 'exp' in reward:
        test.assertIs(type(reward['exp']), int)
        test.assertGreater(reward['exp'], 0)
    for key in ('tokens', 'stuffs', 'special_stuffs'):
        test.assertIn(key, reward)
        test.assertIs(type(reward[key]), list)
        for pair in reward[key]:
            test.assertIs(type(pair), list)
            test.assertEqual(len(pair), 2)
        dict(reward[key])  # RewardPack.unserialize bivector conversion.
    tokens = tw.rows['wealth_token_definition']
    for token_no, count in reward['tokens']:
        test.assertIs(type(token_no), int)
        test.assertIs(type(count), int)
        test.assertGreater(count, 0)
        row = tokens.get(token_no)
        test.assertIsNotNone(row)
        test.assertFalse(row.get('invalid_tip', 0))
        test.assertIsInstance(row['token_name'], str)
    stuffs_table = tw.rows['stuff_items']
    for item_no, count in reward['stuffs']:
        test.assertIs(type(item_no), int)
        test.assertIs(type(count), int)
        test.assertGreater(count, 0)
        test.assertIn(item_no, stuffs_table)
    # show_stuff_tips reads reward.get('stuffs') without a default and
    # special_stuffs entries as (equip_id, {'No': ..., 'wc': ...}).
    test.assertIsNotNone(reward.get('stuffs'))
    for equip_id, info in reward['special_stuffs']:
        test.assertIsInstance(equip_id, str)
        test.assertIsInstance(info, dict)
        test.assertIn('No', info)
        test.assertIs(type(info['No']), int)
        test.assertIn(info['No'], tw.rows['equips'])
        test.assertIs(type(info.get('wc', 1)), int)
        test.assertGreater(info.get('wc', 1), 0)
    test.assertNotIn('fast_use', reward)


class RewardNoticeUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_positive_currency_tokens_and_negative_consumption(self):
        prev = {'base': {}}
        curr = {'base': {
            'diamond': 10, 'black_coin': 7, 'silver': 20, 'gold': 30,
            'guild_dkp': 3, 'yueli': 4, 'yinbing': 6,
            'guild_building_score': 9, 'festival_coins': {2000: 5}, 'com_token': 1, 'exp': 123,
        }}
        payload = reward_toast_payload(self.tw, prev, curr)
        self.assertEqual(payload, {'reward': {
            'tokens': [[0, 10], [1, 7], [2, 20], [3, 30], [7, 3],
                       [8, 4], [12, 6], [101, 1], [1255, 9], [2000, 5]],
            'stuffs': [], 'special_stuffs': [], 'exp': 123,
        }})
        _client_reward_checks(self, self.tw, payload)

        # Spending, unchanged balances and exp wrap-to-zero emit nothing.
        spent = {'base': {'diamond': 100, 'free_diamond': 50, 'silver': 50,
                          'gold': 1000, 'exp': 500}}
        after = {'base': {'diamond': 40, 'free_diamond': 0, 'silver': 20,
                          'gold': 1000, 'exp': 0}}
        self.assertIsNone(reward_toast_payload(self.tw, spent, after))
        self.assertIsNone(reward_toast_payload(self.tw, prev, deepcopy(prev)))

    def test_money_exchange_only_emits_positive_target_currency(self):
        base = {'diamond': 10, 'free_diamond': 5, 'silver': 50, 'gold': 100}
        state = {'base': deepcopy(base)}
        err, _ = money_exchange.exchange(state, self.tw, 2, 0, 7)
        self.assertEqual(err, 0)
        payload = reward_toast_payload(self.tw, {'base': base}, {'base': state['base']})
        self.assertEqual(payload, {'reward': {
            'tokens': [[2, 700]], 'stuffs': [], 'special_stuffs': []}})
        _client_reward_checks(self, self.tw, payload)

        base = {'silver': 50, 'gold': 100}
        state = {'base': deepcopy(base)}
        err, _ = money_exchange.exchange(state, self.tw, 3, 2, 5)
        self.assertEqual(err, 0)
        payload = reward_toast_payload(self.tw, {'base': base}, {'base': state['base']})
        self.assertEqual(payload['reward']['tokens'], [[3, 500]])
        _client_reward_checks(self, self.tw, payload)

        base = {'diamond': 10, 'free_diamond': 0}
        state = {'base': deepcopy(base)}
        err, _ = money_exchange.exchange(state, self.tw, 2000, 0, 3)
        self.assertEqual(err, 0)
        payload = reward_toast_payload(self.tw, {'base': base}, {'base': state['base']})
        self.assertEqual(payload['reward']['tokens'], [[2000, 3]])
        _client_reward_checks(self, self.tw, payload)

    def test_normal_bag_net_totals_ignore_sort_split_and_move(self):
        items = NormalItems.load(self.tw)
        state = {'base': {}, NORMAL_BAG: {'capacity': 40}}
        items.initialize(state)
        items.grant(state, ITEM, 5)
        prev = deepcopy(state)
        # Stack increase and a new item emit only positive net deltas.
        items.grant(state, ITEM, 3)
        items.grant(state, OTHER_ITEM, 2)
        payload = reward_toast_payload(self.tw, prev, state)
        self.assertEqual(payload['reward']['stuffs'], [[OTHER_ITEM, 2], [ITEM, 3]])
        _client_reward_checks(self, self.tw, payload)
        self.assertEqual(payload['reward']['tokens'], [])

        # Real split/merge/organize, compact and slot swap preserve totals by item No.
        before = deepcopy(state)
        self.assertEqual(stacks.relocate(state, items, 1, 3, split=2), None)
        self.assertIsNone(reward_toast_payload(self.tw, before, state))
        item_ids = [key.encode() for key, item in state[NORMAL_BAG].items()
                    if key != 'capacity' and item['No'] == ITEM]
        self.assertEqual(stacks.organize(state, items, item_ids), stacks.OK)
        self.assertIsNone(reward_toast_payload(self.tw, before, state))
        self.assertEqual(stacks.compact(state, items, stacks.ORDINARY), stacks.OK)
        self.assertIsNone(reward_toast_payload(self.tw, before, state))
        # Move/swap slots of two different numbers without adding or removing any.
        self.assertEqual(stacks.relocate(state, items, 1, 2), None)
        self.assertIsNone(reward_toast_payload(self.tw, before, state))

        # A purchase that only deducts currency and adds an item has no negative token.
        purchase_prev = {'base': {'diamond': 100}, NORMAL_BAG: {'capacity': 40}}
        purchase_curr = {'base': {'diamond': 50}, NORMAL_BAG: deepcopy(state[NORMAL_BAG])}
        payload = reward_toast_payload(self.tw, purchase_prev, purchase_curr)
        self.assertEqual(payload['reward']['tokens'], [])
        self.assertEqual(payload['reward']['stuffs'], [[OTHER_ITEM, 2], [ITEM, 8]])
        _client_reward_checks(self, self.tw, payload)

    def test_new_equipment_emits_all_three_notices_once(self):
        prev = {'base': {}, NORMAL_BAG: {'capacity': 40},
                'equip_stuffs_data': {'capacity': 20}}
        curr = deepcopy(prev)
        curr['equip_stuffs_data']['eq-a'] = {'No': EQUIP, 'index': 0}
        curr['equip_stuffs_data']['eq-b'] = {'No': EQUIP, 'index': 1}
        payload = reward_toast_payload(self.tw, prev, curr)
        self.assertEqual(payload, {'reward': {
            'tokens': [],
            'stuffs': [],
            'special_stuffs': [
                ['eq-a', {'No': EQUIP, 'wc': 1}],
                ['eq-b', {'No': EQUIP, 'wc': 1}],
            ],
        }})
        _client_reward_checks(self, self.tw, payload)
        self.assertEqual(
            new_equip_got_events(self.tw, prev['equip_stuffs_data'],
                                 curr['equip_stuffs_data']),
            [(EQUIP, ['eq-a', 'eq-b'])])
        self.assertEqual(
            fast_use_events(self.tw, prev[NORMAL_BAG], curr[NORMAL_BAG],
                            prev['equip_stuffs_data'], curr['equip_stuffs_data']),
            [(2, {'ID': 'eq-a', 'No': EQUIP, 'count': 1}),
             (2, {'ID': 'eq-b', 'No': EQUIP, 'count': 1})])
        # Legacy spelling equips_data is accepted as the equipment bag alias.
        alias_prev = {'equips_data': {'capacity': 20}}
        alias_curr = {'equips_data': {'capacity': 20, 'eq-a': {'No': EQUIP}}}
        self.assertEqual(reward_toast_payload(self.tw, alias_prev, alias_curr)['reward']
                         ['special_stuffs'], [['eq-a', {'No': EQUIP, 'wc': 1}]])

    def test_equip_actions_and_unequip_emit_nothing(self):
        # Existing bag gear, gear moved to worn and gear returned from worn are old.
        prev = {'equip_stuffs_data': {'capacity': 20, 'eq-old': {'No': EQUIP}},
                'normal_stuffs_data': {'capacity': 40}}
        self.assertIsNone(reward_toast_payload(self.tw, prev, deepcopy(prev)))
        self.assertEqual(new_equip_got_events(
            self.tw, prev['equip_stuffs_data'], prev['equip_stuffs_data']), [])

        curr_equip = {'capacity': 20, 'worn1': {'No': EQUIP}}
        prev_worn = {'worn1': {'No': EQUIP}}
        prev_state = {'equip_stuffs_data': {'capacity': 20}}
        curr_state = {'equip_stuffs_data': curr_equip}
        self.assertIsNone(reward_toast_payload(
            self.tw, prev_state, curr_state, prev_worn))
        self.assertEqual(new_equip_got_events(
            self.tw, prev_state['equip_stuffs_data'], curr_equip, prev_worn), [])
        self.assertEqual(fast_use_events(
            self.tw, {}, {}, prev_state['equip_stuffs_data'], curr_equip, prev_worn), [])

        bag = {'capacity': 20, 'eq-old': {'No': EQUIP}}
        worn = {'eq-old': {'No': EQUIP}}
        self.assertIsNone(reward_toast_payload(
            self.tw, {'equip_stuffs_data': bag}, {'equip_stuffs_data': {}}, worn))
        self.assertEqual(new_equip_got_events(self.tw, bag, {}, worn), [])
        self.assertEqual(fast_use_events(self.tw, {}, {}, bag, {}, worn), [])

    def test_payload_rejects_missing_table_entries_and_passes_client_contract(self):
        # Unknown equipment numbers never reach handle_rewards / _new_equip_cache.
        prev = {'equip_stuffs_data': {'capacity': 20}}
        curr = {'equip_stuffs_data': {'capacity': 20, 'bad': {'No': 999999999}}}
        self.assertIsNone(reward_toast_payload(self.tw, prev, curr))
        self.assertEqual(new_equip_got_events(
            self.tw, prev['equip_stuffs_data'], curr['equip_stuffs_data']), [])

        combined = {'base': {'diamond': 1, 'exp': 7},
                    NORMAL_BAG: {'capacity': 40},
                    'equip_stuffs_data': {'capacity': 20}}
        after = deepcopy(combined)
        after['base'].update(diamond=4, exp=10)
        after[NORMAL_BAG]['stack'] = {'No': ITEM, 'wrap_count': 2, 'index': 1}
        after['equip_stuffs_data']['eq'] = {'No': EQUIP}
        payload = reward_toast_payload(self.tw, combined, after)
        _client_reward_checks(self, self.tw, payload)
        # Exp-only rewards still carry every bivector list, including empty stuffs.
        exp_only = reward_toast_payload(
            self.tw, {'base': {'exp': 1}}, {'base': {'exp': 5}})
        _client_reward_checks(self, self.tw, exp_only)
        self.assertEqual(exp_only, {'reward': {
            'tokens': [], 'stuffs': [], 'special_stuffs': [], 'exp': 4}})


class RewardNoticeWorld(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def test_runtime_frames_order_and_unequip_silence(self):
        await self.start()
        a = self.client()
        a.filter_notices = False
        async with a:
            owner = await self.enter(a)
            # The login snapshot must not queue any runtime reward/new-equip notice.
            await a.time_sync()
            self.assertEqual(owner.pending_reward_toasts, [])
            self.assertEqual(owner.pending_got_new, [])
            self.assertEqual(owner.pending_fast_use, [])

            def grant(state):
                state['base']['diamond'] = state['base'].get('diamond', 0) + 50
                state['base']['silver'] = state['base'].get('silver', 0) + 20
                self.world.normal_items.grant(state, ITEM, 4)
                equipment.grant(state, self.world.tw, WEARABLE)
                return b'reward-notice'

            async with owner.lock:
                receipt = await self.world.change_locked(owner, uuid4().hex, grant)
                await self.world.flush_owner(owner)
            await self.server.db.delivered(receipt)

            # AOI props first, then reward -> got_new -> fast_use, in that order.
            kind, msg = await a.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            self.assertEqual(kind, 10)
            self.assertEqual(msg.guid, a.entity.guid)
            apply_area_updates(a.properties, msg.props)
            equip_key, = set(a.properties[equipment.BAG]) - {'capacity', 'count'}

            index = rpc_index.calculate_rpc_index
            message = await a.expect(11, pb.AreaMessage)
            self.assertEqual(message.method.index, index('rpc_reward_recieve'))
            self.assertEqual(read_prop(message.param), [{'reward': {
                'tokens': [[0, 50], [2, 20]],
                'stuffs': [[ITEM, 4]],
                'special_stuffs': [[equip_key.encode(), {'No': WEARABLE, 'wc': 1}]],
            }}])

            message = await a.expect(11, pb.AreaMessage)
            self.assertEqual(message.method.index, index('rpc_stuff_got_new'))
            self.assertEqual(read_prop(message.param),
                             [0, {'No': WEARABLE, 'id_list': [equip_key.encode()]}])

            message = await a.expect(11, pb.AreaMessage)
            self.assertEqual(message.method.index, index('rpc_stuff_fast_use'))
            self.assertEqual(read_prop(message.param),
                             [2, {'ID': equip_key.encode(), 'No': WEARABLE, 'count': 1}])
            # No duplicate fast_use or extra notice may follow before the echo.
            await a.time_sync()

            def wear(state):
                equipment.move(state, self.world.tw, equip_key, remove=False)
                return b'wear'

            async with owner.lock:
                receipt = await self.world.change_locked(owner, uuid4().hex, wear)
                await self.world.flush_owner(owner)
            await self.server.db.delivered(receipt)
            kind, msg = await a.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            self.assertEqual(kind, 10)
            apply_area_updates(a.properties, msg.props)
            self.assertIn(equip_key, a.properties[equipment.WORN])
            self.assertNotIn(equip_key, a.properties[equipment.BAG])
            await a.time_sync()

            def take_off(state):
                equipment.move(state, self.world.tw, equip_key, remove=True)
                return b'take-off'

            async with owner.lock:
                receipt = await self.world.change_locked(owner, uuid4().hex, take_off)
                await self.world.flush_owner(owner)
            await self.server.db.delivered(receipt)
            kind, msg = await a.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            self.assertEqual(kind, 10)
            apply_area_updates(a.properties, msg.props)
            self.assertIn(equip_key, a.properties[equipment.BAG])
            self.assertNotIn(equip_key, a.properties[equipment.WORN])
            # Unequipped gear is not a reward, red dot or fast-use popup.
            await a.time_sync()


if __name__ == '__main__':
    unittest.main()
