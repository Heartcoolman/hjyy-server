"""The account-level TW camera setting never grants a character's guide 72."""
from copy import deepcopy
import unittest

from hjyy.services import chapter, guides
from hjyy.services.tw_data import TwData


class CameraPrerequisite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.cursor = guides.Progress()
        self.state = dict(base=dict(level=1, school=6), tasks_data={}, tasks_finish_map={})
        self.tid = chapter._start(self.state['tasks_data'], 15229)

    def apply(self, method, *args, scene=74, automatic=True, dead=False):
        return guides.apply(self.state, self.tw, scene, self.cursor, method, args, 100.,
                            auto_chapter=automatic, dead=dead)

    def reject(self, reason, method, *args, **conditions):
        before = deepcopy((self.state, self.cursor))
        with self.assertRaisesRegex(guides.GuideError, f'^{reason}$'):
            self.apply(method, *args, **conditions)
        self.assertEqual(before, (self.state, self.cursor))

    def test_first_step_must_be_reported_within_the_same_session(self):
        self.assertEqual(self.tw.get('guider_section', 1)['pre_finished_guide'], 72)
        self.assertEqual(self.tw.get('guider_task', 154)['open_gui'], 'CAMERA_SETTING_FIRST')
        self.assertEqual(self.tw.get('guider_task', 1)['activate_mode'], 6)
        before = deepcopy(self.state)
        self.reject('not_started', guides.STEP, 1, 1, 1)
        self.assertFalse(self.apply(guides.START, 1))
        self.reject('not_started', guides.FINISH, 1)
        self.reject('invalid_step', guides.STEP, 1, 154, 1)
        self.reject('invalid_step_end', guides.STEP, 1, 1, 0)
        self.reject('prerequisite', guides.START, 2)
        self.reject('not_started', guides.STEP, 1, 1, 1, scene=23)
        self.assertEqual(self.state, before)
        self.cursor = self.cursor.for_epoch(1)
        self.reject('not_started', guides.STEP, 1, 1, 1)

    def test_unfinished_camera_or_unrelated_activity_does_not_qualify(self):
        self.reject('prerequisite', guides.START, 1, automatic=False)
        self.reject('prerequisite', guides.START, 1, scene=23)
        self.reject('dead', guides.START, 1, dead=True)
        self.state['base']['level'] = 3
        self.reject('level', guides.START, 1)
        self.state['base']['level'] = 1
        self.state['tasks_finish_map'][15229] = True
        self.reject('prerequisite', guides.START, 1)
        del self.state['tasks_finish_map'][15229]
        tasks = self.state['tasks_data']
        tasks[self.tid]['No'] = 15251
        self.reject('prerequisite', guides.START, 1)
        tasks[self.tid]['No'] = 15229
        del tasks['current_task_id']
        self.reject('prerequisite', guides.START, 1)
        tasks['current_task_id'] = self.tid
        self.assertTrue(self.apply(guides.START, 72))
        self.reject('prerequisite', guides.START, 1)
        self.reject('prerequisite', guides.START, 2)

    def test_neither_start_nor_finish_can_take_over_another_step(self):
        self.apply(guides.START, 27)
        self.apply(guides.STEP, 27, 63, 1)
        self.reject('step_busy', guides.START, 1)
        self.reject('not_started', guides.FINISH, 1)

    def test_actual_joystick_completion_only_unblocks_its_own_successor(self):
        before = deepcopy(self.state)
        self.assertFalse(self.apply(guides.START, 1))
        self.assertTrue(self.apply(guides.STEP, 1, 1, 1))
        record, = guides._records(self.state['guides'])
        self.assertEqual((record['No'], record['is_finished']), (1, False))
        self.reject('prerequisite', guides.START, 2)
        self.reject('prerequisite', guides.FINISH, 1, scene=23)
        self.cursor = self.cursor.for_epoch(1)
        self.reject('not_started', guides.FINISH, 1)
        self.assertFalse(self.apply(guides.START, 1))
        self.assertFalse(self.apply(guides.STEP, 1, 1, 1))
        self.assertTrue(self.apply(guides.FINISH, 1))
        self.assertFalse(self.apply(guides.STEP, 1, 1, 0))
        self.assertTrue(record['is_finished'])
        self.assertTrue(self.apply(guides.START, 2))
        self.assertEqual({v['No'] for v in guides._records(self.state['guides'])}, {1, 2})
        guides.validate(self.state, self.tw)
        self.assertEqual({k: self.state[k] for k in before}, before)
