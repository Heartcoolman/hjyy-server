"""TW 63.1.1.79 adventure 295, no saved characters and no client files."""
from copy import deepcopy
import unittest

from hjyy.services import adventure, chapter
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View


class Adventure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def draft(self, number=5292):
        state = dict(base=dict(level=68, school=1), tasks_data={}, adventure=adventure._accepted(123456),
                     tasks_finish_map=dict.fromkeys(range(5292, number), True))
        chapter._start(state['tasks_data'], 15229)
        key = chapter._start(state['tasks_data'], number)
        return state, key

    def test_number_links_owner_progress_and_eligibility(self):
        adventure.verify(self.tw)
        self.assertEqual([adventure.eligible_level(self.tw, n) for n in (67, 68, 200, 201)],
                         [False, True, True, False])
        self.assertEqual(len(adventure.COLLECTIONS), 10)
        for number in range(5292, 5314):
            with self.subTest(number=number):
                state, tid = self.draft(number)
                chapter.validate_offer(state, self.tw)
                task = state['tasks_data'][tid]
                if number in adventure.COLLECTIONS:
                    no = adventure.COLLECTIONS[number]
                    self.assertEqual(no, self.tw.get('tasks', number)['collection_stuff_no'][0])
                    task[adventure.COUNT] = {no: 1}
                    chapter.validate_offer(state, self.tw)
                task['finish_dialog'] = True
                chapter.validate_offer(state, self.tw)
                public = CATALOG.project(state, View.OBSERVER)
                self.assertNotIn('tasks_data', public)
                self.assertNotIn('adventure', public)
                self.assertEqual(CATALOG.project(state, View.STORE)['tasks_data'][tid], task)

    def test_no_skipping_collections_or_changing_counts_on_reload(self):
        state, tid = self.draft(5293)
        for change in ({'finish_dialog': True}, {'finish_target_position': True}, {'No': 5294},
                       {adventure.COUNT: {3013: 1}}, {adventure.COUNT: {3012: 0}},
                       {adventure.COUNT: {3012: 2}}, {adventure.COUNT: {3012: 1, 3013: 1}}):
            bad = deepcopy(state)
            bad['tasks_data'][tid].update(change)
            with self.subTest(change=change), self.assertRaises(FieldError):
                chapter.validate_offer(bad, self.tw)
        for change in (dict(adventure={}), dict(adventure=adventure._waiting(123456)),
                       dict(tasks_finish_map={5294: True}), dict(tasks_finish_map={}),
                       dict(base={'level': 67, 'school': 1})):
            with self.subTest(change=change), self.assertRaises(FieldError):
                chapter.validate_offer(state | change, self.tw)

    def test_pending_is_not_an_accepted_or_completed_adventure(self):
        state = dict(base=dict(level=68, school=1), tasks_data={}, tasks_finish_map={},
                     adventure=adventure._waiting(123456))
        chapter.validate_offer(state, self.tw)
        for change in (adventure._accepted(123456), adventure._waiting(-1),
                       {'waiting_adventure': {295: 123456}}, {'finally_finished': {295: 1}}):
            with self.subTest(change=change), self.assertRaises(FieldError):
                chapter.validate_offer(state | dict(adventure=change), self.tw)
