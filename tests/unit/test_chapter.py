"""Opening-stage boundaries against TW 63.1.1.79."""
import unittest

from hjyy.services.chapter import _inside, _stage, validate_offer
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError


class OpeningStages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_adjacent_traps_are_not_interchangeable(self):
        first, second = (_stage(self.tw, n) for n in (15229, 15251))
        self.assertNotIn('gold', first)
        self.assertEqual(second['gold'], 1000)
        for row, other in ((first, second), (second, first)):
            trap = self.tw.get('spaces.s74.trap', row['target_trap'])
            self.assertTrue(_inside(self.tw, row, trap['position']))
            self.assertFalse(_inside(self.tw, other, trap['position']))

    def test_incomplete_or_unrelated_history_is_rejected(self):
        for history in ({15251: True}, {15229: True}, {15229: False}, {15250: True}):
            with self.subTest(history=history), self.assertRaises(FieldError):
                validate_offer({'tasks_data': {}, 'tasks_finish_map': history}, self.tw)

    def test_unlock_history_matches_tw_chains_without_exempting_other_tasks(self):
        from hjyy.services import beginner_treasury, jinling_trial
        data = dict(base=dict(school=1, level=129), tasks_data={}, tasks_finish_map={})
        jinling_trial.initialize(data, self.tw)
        unlocked = []
        for key in (18, 19, 40):
            guide = self.tw.get('beginner_treasury_task', key)
            number = guide['initiating_task']
            while True:
                self.assertNotIn(number, unlocked)
                unlocked.append(number)
                task = self.tw.get('tasks', number)
                data['tasks_finish_map'][number] = True
                validate_offer(data, self.tw)
                if number == guide['ending_task']:
                    break
                number, = task['post_task']
        self.assertEqual(tuple(unlocked), tuple(n for key in (18, 19, 40)
                                               for n in beginner_treasury.chains(self.tw)[key]))
        for number, flag in ((unlocked[0], False), (jinling_trial.START, True)):
            with self.subTest(number=number), self.assertRaises(FieldError):
                validate_offer(dict(data, tasks_finish_map=data['tasks_finish_map'] | {number: flag}), self.tw)
