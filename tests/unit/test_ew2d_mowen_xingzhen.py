"""TW 63.1.1.79, server-only draft. Keep transfer and UI events distinct."""
from copy import deepcopy
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from generated import common_pb2 as pb
from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.services import client_hotfix, guides, p8_renwuzhi as story, story_engine
from hjyy.services.tw_data import TwData
from hjyy.services.visibility import Actor, Stationary, frame


class MoveListener(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.drag = TwData.load().get('guider_task', 1081)

    def setUp(self):
        class Dialog:
            def __init__(self, conf):
                self._task_conf = conf
                self._finish_event = conf['finish_event']
                self._timer_root = object()
                self._is_end = False
                self._gui_dispatcher = None
                self.add_timer = Mock()
                self.execute = Mock()

            def _check_exec_func(self):
                return self.execute(self._gui_dispatcher)

        config = ModuleType('config')
        config.client = SimpleNamespace()
        module = ModuleType('hexm.client.gui.controller.guider.guider_dialog')
        module.GuiderDialog = Dialog
        item, = client_hotfix.entries(SimpleNamespace(catalog_items=True))
        self.assertEqual(item['version'], 5)
        with patch.dict(sys.modules, {'config': config, module.__name__: module}):
            exec(item['content'], {})
            installed = Dialog._check_exec_func
            exec(item['content'], {})
            self.assertIs(Dialog._check_exec_func, installed)
        self.dialog = Dialog

    def test_non_move_missing_function_or_missing_timer_runs_directly(self):
        for case in ('non_move', 'no_function', 'no_timer'):
            with self.subTest(case=case):
                dialog = self.dialog(dict(self.drag))
                if case == 'non_move':
                    dialog._finish_event = None
                elif case == 'no_function':
                    del dialog._task_conf['exec_func']
                else:
                    dialog._timer_root = None
                self.assertIs(dialog._check_exec_func(), dialog.execute.return_value)
                dialog.execute.assert_called_once_with(None)
                dialog.add_timer.assert_not_called()

    def test_move_runs_once_after_listening_only_for_the_same_live_step(self):
        for case in ('live', 'closed', 'replaced', 'detached'):
            with self.subTest(case=case):
                dialog = self.dialog(dict(self.drag))
                dialog._check_exec_func()
                dialog.execute.assert_not_called()
                ready, = dialog.add_timer.call_args.args
                dialog.add_timer.assert_called_once_with(ready, interval=0, repeat_times=0, delay=0)
                dialog._gui_dispatcher = object()
                if case == 'closed':
                    dialog._is_end = True
                elif case == 'replaced':
                    dialog._task_conf = dict(dialog._task_conf)
                elif case == 'detached':
                    del dialog._gui_dispatcher
                ready(0)
                if case == 'live':
                    dialog.execute.assert_called_once_with(dialog._gui_dispatcher)
                else:
                    dialog.execute.assert_not_called()


class PersonaContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_same_room_different_origins_and_owner_transforms(self):
        # ClientEntity:246–250 constructs Space without passing the pose.
        # WorldLoad:502,564 reads avatar.pos. Gate 8 carries an explicit
        # PositionInfo, including direction, for the already registered guid.
        owner = Entity('PlayerAvatar', new_id(), 1)
        room = self.tw.get('scene_info', 21045)
        for no, source, successor in ((42184, 21054, 42185), (42198, 21046, 42199)):
            with self.subTest(no=no):
                row = self.tw.get('tasks', no)
                self.assertEqual(row['parallel_universes'], source)
                self.assertEqual(row['post_task'], (successor,))
                self.assertEqual(row['animation_type'], (1,))
                following = self.tw.get('tasks', successor)
                target = story_engine.finish_transfer_target(self.tw, row) or story._entry_target(
                    self.tw, following)
                dest, xyz, yaw = target
                self.assertEqual(dest, following['parallel_universes'])
                self.assertEqual(dest, room['space_no'])
                self.assertEqual(xyz, row.get('finish_space_position', room['entrance']))
                self.assertEqual(yaw, room['orientation'])
                actor = Actor(owner, None, Stationary(xyz, yaw))
                method, payload = frame('update_aoi_info', pb.AoiInfo(pos=[actor.transform()]))
                self.assertEqual(method, 8)
                pose, = pb.AoiInfo.FromString(payload).pos
                self.assertEqual((pose.guid, pose.eid), (owner.guid, owner.wire_id))
                self.assertEqual({f.name for f, _ in pose.ListFields()}, {'guid', 'eid', 'pos', 'dir'})
                self.assertEqual(pose.pos, pb.Position(x=xyz[0], y=xyz[1], z=xyz[2]))
                self.assertEqual(pose.dir, pb.Direction(yaw=yaw))

    def test_drag_step_cannot_finish_the_section_or_skip_to_save(self):
        # GuiderDialog:112,115,174 and PersonaPeizhi:661–678. The empty
        # list can dispatch E_GUIDER_MOVE_NODE before its listener exists.
        drag = self.tw.get('guider_task', 1081)
        self.assertEqual((drag['trigger_interface'], drag['finish_event']),
                         ('PERSONA_PEIZHI', 'E_MOVE_NODE'))
        section = self.tw.get('guider_section', drag['period'])
        first, last = section['period_range']
        steps = self.tw.rows['guider_task']
        self.assertEqual([s for s in range(first, last + 1) if steps[s].get('end_mark')], [last])
        quest = steps[first]['related_task_id']
        state = dict(base=dict(level=section['level_lowerbound'], school=3),
                     tasks_data={}, tasks_finish_map={quest: True})
        progress = guides.Progress()

        def report(name, *args):
            return guides.apply(state, self.tw, self.tw.get('tasks', quest)['task_npc_world'],
                                progress, name, (section['id'], *args), 100.)

        self.assertTrue(report(guides.START))
        for step in range(first, drag['id']):
            report(guides.STEP, step, 1)
            report(guides.STEP, step, 0)
        report(guides.STEP, drag['id'], 1)
        before = deepcopy((state, progress))
        with self.assertRaisesRegex(guides.GuideError, 'premature_finish'):
            report(guides.FINISH)
        with self.assertRaisesRegex(guides.GuideError, 'invalid_step'):
            report(guides.STEP, last, 1)
        self.assertEqual((state, progress), before)
