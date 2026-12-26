"""TW 63.1.1.79 rows and temporary in-memory chapter state only."""
from collections import ChainMap
from copy import deepcopy
import unittest

from hjyy.services import diamonds, task_materials as materials
from hjyy.services.chapter import DOING, INIT
from hjyy.services.tables import TableError
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems, TaskItems, item_entries
from hjyy.services.tw_data import TwData

TID = 'a' * 24


class TaskMaterialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.normal = NormalItems.load(cls.tw)
        cls.quest = TaskItems.load(cls.tw)

    def draft(self, no, *, level=1, school=1, completed=()):
        state = dict(base=dict(level=level, school=school),
                     tasks_data={TID: dict(ID=TID, No=no, state=DOING)},
                     tasks_finish_map=dict.fromkeys(completed, True))
        self.normal.initialize(state)
        self.quest.initialize(state)
        return state

    def reject(self, expected, fn, state, *args, tid=TID, **kwargs):
        before = deepcopy(state)
        self.assertEqual(fn(state, self.tw, tid, *args, **kwargs), expected)
        self.assertEqual(state, before)

    def test_bound_book_task_reward(self):
        state = self.draft(19053, completed=(19052,))
        self.assertEqual(materials.settle(state, self.tw, TID), 0)
        (_, book), = item_entries(state['secret_book_stuffs_data'])
        self.assertEqual((book['No'], book['wrap_count'], book['bind']), (320035, 1, 1))
        self.assertFalse(list(item_entries(state[NORMAL_BAG])))

    def test_jiangnan_level_bands_progress_and_delivery(self):
        row = self.tw.get('tasks', 19080)
        self.assertIsNone(row.get('pre_task'))
        self.assertEqual(self.tw.get('spaces.s5.npc', 643)['npc_no'], row['receiver_id'])
        items = (902001, 902011, 902021, 902031, 902041)
        for bounds, no in zip(row['normal_stuffs_by_level'], items, strict=True):
            for level in bounds:
                with self.subTest(level=level):
                    self.assertEqual(materials.requirements(self.tw, 19080, level),
                                     {'normal_stuffs_num': {no: 1}})
        state = self.draft(19080, level=49)
        task = state['tasks_data'][TID]
        self.assertEqual(materials.progress(state, self.tw, TID),
                         {'normal_stuffs_num': {902001: 0}, 'normal_stuffs_num_need': {902001: 1}})
        self.normal.grant(state, 902001, 2)
        first, = dict(item_entries(state[NORMAL_BAG]))
        task.update(materials.progress(state, self.tw, TID))
        self.assertEqual(task['normal_stuffs_num'], {902001: 2})
        self.assertEqual(materials.check(state, self.tw, TID), 25)
        state['base']['level'] = 50
        self.assertEqual(materials.progress(state, self.tw, TID)['normal_stuffs_num'], {902011: 0})
        self.reject(8, materials.hand_in, state, {first: dict(No=902001, count=1)},
                    scene=5, npc_no=19019)
        self.normal.grant(state, 902011, 1)
        second = next(key for key, item in item_entries(state[NORMAL_BAG]) if item['No'] == 902011)
        payload = {second: dict(No=902011, count=1)}
        self.assertEqual(materials.hand_in(state, self.tw, TID, payload, scene=5, npc_no=19019), 0)
        self.assertNotIn(second, state[NORMAL_BAG])
        self.assertEqual(state[NORMAL_BAG][first]['wrap_count'], 2)
        self.assertIs(task['finish_hand_normal_stuffs'], True)
        self.assertIs(task['finish_hand_in_npc'], True)
        self.assertEqual(task['normal_stuffs_num_need'], {902011: 1})
        self.assertEqual(task['normal_stuffs_num'], {902011: 0})
        self.reject(5, materials.hand_in, state, payload, scene=5, npc_no=19019)
        self.normal.grant(state, 902011, 1)
        before = deepcopy(state)
        self.assertEqual(materials.check(state, self.tw, TID), 0)
        self.assertEqual(materials.settle(state, self.tw, TID), 0)
        self.assertEqual(state, before)

    def test_hand_in_rejects_wrong_recipient_forged_instances_and_quantity(self):
        state = self.draft(19080)
        self.normal.grant(state, 902001, 3)
        iid, = dict(item_entries(state[NORMAL_BAG]))
        self.quest.grant(state, 400211, 1)
        foreign, = dict(item_entries(state[BAG]))
        item = dict(No=902001, count=1)
        for payload in (None, [], {}, {foreign: item}, {'b' * 24: item}, {iid.encode(): item},
                        {iid: None}, {iid: dict(item, No=902011)}, {iid: dict(item, ID=iid)},
                        {iid: item, foreign: item}, {iid: {'No': 902001}},
                        {iid: dict(item, No=True)},
                        *({iid: dict(item, count=count)} for count in (False, 0, -1, 1.0, 2, 4))):
            with self.subTest(payload=payload):
                self.reject(19, materials.hand_in, state, payload, scene=5, npc_no=19019)
        self.reject(41, materials.hand_in, state, {iid: item}, scene=74, npc_no=19019)
        self.reject(18, materials.hand_in, state, {iid: item}, scene=5, npc_no=2032)
        self.reject(25, materials.settle, state)
        state[BAG][iid] = state[BAG].pop(foreign)
        self.reject(19, materials.hand_in, state, {iid: item}, scene=5, npc_no=19019)
        state[BAG][foreign] = state[BAG].pop(iid)
        state['tasks_data'][TID]['finish_hand_in_npc'] = True
        self.reject(36, materials.settle, state)

    def test_selected_stacks_are_checked_individually(self):
        state = self.draft(10012, completed=(10011,))
        self.normal.grant(state, 303001, 4)
        bag = state[diamonds.BAG]
        first, = dict(item_entries(bag))
        second = 'c' * 24
        bag[first]['wrap_count'] = 2
        bag[second] = dict(bag[first], index=2)
        payload = {first: dict(No=303001, count=3)}
        self.reject(19, materials.hand_in, state, payload, scene=5, npc_no=10022)
        payload[first]['count'] = 1
        self.reject(19, materials.hand_in, state, payload, scene=5, npc_no=10022)
        payload[second] = dict(No=303001, count=2)
        self.assertEqual(materials.hand_in(state, self.tw, TID, payload, scene=5, npc_no=10022), 0)
        self.assertEqual(state[diamonds.BAG][first]['wrap_count'], 1)
        self.assertNotIn(second, state[diamonds.BAG])

    def test_seller_debug_tasks_require_current_inventory_then_auto_consume(self):
        for no, catalog, expected in (
                (16006, diamonds.DiamondItems.load(self.tw), {303001: 2, 303007: 3}),
                (16007, self.quest, {400211: 2, 400212: 2}),
                (16008, self.normal, {304001: 4, 304002: 3, 304003: 2})):
            with self.subTest(no=no):
                self.assertEqual(self.tw.get('tasks', no)['defined_show_type'], '[测试]')
                self.assertEqual(self.tw.get('tasks', no)['finish_npc_no'],
                                 self.tw.get('spaces.s5.npc', 254)['npc_no'])
                state = self.draft(no, level=19)
                self.reject(2, materials.settle, state)
                state['base']['level'] = 20
                task = state['tasks_data'][TID]
                task['seller_stuff_num'] = expected
                self.assertEqual(materials.progress(state, self.tw, TID),
                                 {'seller_stuff_num': dict.fromkeys(expected, 0)})
                self.reject(34, materials.settle, state)
                for item, count in expected.items():
                    catalog.grant(state, item, count + 1)
                task.update(materials.progress(state, self.tw, TID))
                self.assertEqual(task['seller_stuff_num'], {k: n+1 for k, n in expected.items()})
                self.assertEqual(materials.check(state, self.tw, TID), 0)
                self.reject(5, materials.hand_in, state, {}, scene=5, npc_no=2032)
                # A sale between receiving the progress update and finishing cannot be ignored.
                iid, stack = next(item_entries(state[catalog.bag]))
                removed = state[catalog.bag].pop(iid)
                self.reject(34, materials.settle, state)
                # Split the same quantity in reverse slot order.
                last = 'd' * 24
                state[catalog.bag][last] = dict(removed, index=catalog.slots,
                                                wrap_count=removed['wrap_count'] - 1)
                state[catalog.bag][iid] = dict(stack, wrap_count=1)
                self.assertEqual(materials.settle(state, self.tw, TID), 0)
                self.assertNotIn(iid, state[catalog.bag])
                self.assertIn(last, state[catalog.bag])
                self.assertEqual(materials.progress(state, self.tw, TID),
                                 {'seller_stuff_num': dict.fromkeys(expected, 1)})
                catalog.validate(state)

    def test_task_bag_explicit_instance_and_quick_item_have_distinct_payloads(self):
        state = self.draft(4056, school=2, completed=(4055,))
        self.quest.grant(state, 403008, 3)
        iid, = dict(item_entries(state[BAG]))
        self.reject(19, materials.hand_in, state, {}, scene=6001, npc_no=3263)
        payload = {iid: dict(No=403008, count=3)}
        self.assertEqual(materials.hand_in(state, self.tw, TID, payload,
                                           scene=6001, npc_no=3263), 0)
        self.assertNotIn(iid, state[BAG])
        state = self.draft(3054, level=19, school=2, completed=(3025,))
        self.quest.grant(state, 403006, 1)
        iid, = dict(item_entries(state[BAG]))
        self.reject(19, materials.hand_in, state, {iid: dict(No=403006, count=1)},
                    scene=10, npc_no=402)
        self.assertEqual(materials.hand_in(state, self.tw, TID, {}, scene=10, npc_no=402), 0)
        self.assertNotIn(iid, state[BAG])
        self.assertNotIn('finish_hand_normal_stuffs', state['tasks_data'][TID])
        self.assertEqual(materials.settle(state, self.tw, TID), 0)

    def test_chapter_task_reward_and_recycling_never_satisfy_their_own_prerequisites(self):
        state = self.draft(15800)
        self.reject(13, materials.settle, state)
        state = self.draft(15800, completed=(15782,))
        self.assertEqual(materials.settle(state, self.tw, TID), 0)
        ((iid, item),) = item_entries(state[BAG])
        self.assertEqual((item['No'], item['wrap_count']), (415004, 1))
        state['tasks_data'][TID] = dict(ID=TID, No=15801, state=DOING)
        self.reject(13, materials.settle, state)
        state['tasks_finish_map'][15800] = True
        self.assertEqual(materials.progress(state, self.tw, TID), {'need_stuffs_num': {415004: 1}})
        self.assertEqual(materials.settle(state, self.tw, TID), 0)
        self.assertNotIn(iid, state[BAG])
        self.reject(9, materials.settle, state)
        state['tasks_finish_map'][15801] = True
        self.reject(15, materials.settle, state)

    def test_15252_second_reward_full_rollback_and_school_gate(self):
        state = self.draft(15252, school=1, completed=(15231,))
        self.reject(13, materials.settle, state)
        state = self.draft(15252, school=1, completed=(15230,))
        size, _ = self.normal.limits(301401)
        self.normal.grant(state, 301401, size * (self.normal.slots - 1))
        self.reject(119, materials.settle, state)
        del state[NORMAL_BAG][next(item_entries(state[NORMAL_BAG]))[0]]
        self.assertEqual(materials.settle(state, self.tw, TID), 0)
        self.normal.validate(state)
        granted = {s['No']: s['wrap_count'] for _, s in item_entries(state[NORMAL_BAG])
                   if s['No'] != 301401}
        self.assertEqual(granted, {315000: 30, 316001: 30})
        state = self.draft(15800, completed=(15782,))
        self.quest.grant(state, 400211, self.quest.limits(400211)[0] * self.quest.slots)
        self.reject(119, materials.settle, state)

    def test_world_collection_uses_only_server_event_counter(self):
        state = self.draft(5293, completed=(5292,))
        task = state['tasks_data'][TID]
        task['normal_stuffs_num'] = {3012: 1}
        self.assertEqual(materials.progress(state, self.tw, TID), {})
        self.reject(55, materials.settle, state)
        task['need_collection_stuff_num'] = {3012: True}
        self.reject(55, materials.settle, state)
        task['need_collection_stuff_num'] = {3012: 1}
        self.assertEqual(materials.check(state, self.tw, TID), 0)

    def test_owner_state_and_unsupported_templates_fail_closed(self):
        state = self.draft(19080)
        self.reject(1, materials.settle, state, tid='b' * 24)
        self.reject(1, materials.settle, state, tid=TID.encode())
        state['tasks_data'][TID]['state'] = INIT
        self.reject(5, materials.settle, state)
        state = self.draft(3054, level=19, school=1, completed=(3025,))
        self.reject(4, materials.settle, state)
        with self.assertRaises(TableError):
            materials.requirements(self.tw, 2667, 20)  # weighted candidates
        with self.assertRaises(TableError):
            materials.requirements(self.tw, 19080, 205)
        for amount in (True, 0, -1, 1.0):
            row = ChainMap({'seller_stuff_num': (2, amount)}, self.tw.get('tasks', 16006))
            tw = TwData(ChainMap({'tasks': {16006: row}}, self.tw.rows))
            with self.assertRaises(TableError):
                materials.requirements(tw, 16006, 20)
