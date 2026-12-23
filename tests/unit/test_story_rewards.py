"""TW tasks 15240 and 15401, with capacity errors from task_const.py:133."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import chapter, chapter_rules as rules, equipment
from hjyy.services.task_items import item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError, View
from tests.unit.test_generic_main_story import GenericStoryLive


class StoryRewards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_sparse_school_rewards_match_the_equipment_requirement(self):
        row = self.tw.get('tasks', 15401)
        # Keep just the archived Canghai group to exercise a non-positional lookup.
        sparse = {key: row[key][-1:] for key in ('reward_stuff_by_school_no', 'reward_stuff_by_school_num')}
        state = {'base': {'school': 6}}
        equipment.initialize(state, self.tw)
        rules.award(state, SimpleNamespace(tw=self.tw), sparse)
        self.assertEqual([e['No'] for _, e in item_entries(state[equipment.BAG])], [101601])

    def test_equipment_limit_propagates_to_settlement(self):
        error = FieldError((equipment.BAG,), 'over_limit')
        with patch.object(equipment, 'grant', side_effect=error), self.assertRaises(FieldError) as caught:
            rules._grant_gear({}, self.tw, 101601, 1)
        self.assertIs(caught.exception, error)


class StoryRewardSettlement(GenericStoryLive):
    async def test_second_gear_overflow_rolls_back_entire_task_and_allows_retry(self):
        await self.start()
        client, player = await self.enter_school(1)
        tw = self.world.tw
        route = rules.route(tw, 1)
        await self.set_done(player, route[:route.index(15240)], active_no=15240)
        await self.complete_objectives(player, 15240)

        def leave_one_slot(state):
            bag = state[equipment.BAG]
            for _ in range(bag['capacity'] - len(list(item_entries(bag))) - 1):
                equipment.grant(state, tw, 101172)
            return b'filled'

        await self.edit_state(player, 'test.fill_equip_bag', leave_one_slot)
        props = player.actor.properties
        before = props.snapshot(View.STORE)
        self.assertEqual(await self.request(player, 'finish_task', 15240), 'reward_capacity')
        reply = await self.rpc_inbox(client, 'finish_task_back')
        self.assertEqual(reply[:2], [False, 119])
        self.assertEqual(props.snapshot(View.STORE), before)

        def release_slot(state):
            bag = state[equipment.BAG]
            key, _ = next(item_entries(bag))
            del bag[key]
            return b'freed'

        await self.edit_state(player, 'test.free_equip_slot', release_slot)
        self.assertIsNone(await self.request(player, 'finish_task', 15240))
        after = props.snapshot(View.STORE)
        self.assertIn(15240, after[chapter.FINISHED])
        self.assertEqual(after['base']['gold'], before['base'].get('gold', 0) + tw.get('tasks', 15240)['gold'])
        self.assertCountEqual([e['No'] for _, e in item_entries(after[equipment.BAG]) if e['No'] != 101172],
                              [103172, 104172])
