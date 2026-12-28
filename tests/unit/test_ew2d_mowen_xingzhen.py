"""TW 63.1.1.79, server-only draft. Keep transfer and UI events distinct."""
from copy import deepcopy
import unittest

from generated import common_pb2 as pb
from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.services import guides, p8_renwuzhi as story, story_engine
from hjyy.services.tw_data import TwData
from hjyy.services.visibility import Actor, Stationary, frame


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
