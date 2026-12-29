"""TW mobile section and task relationships, snapshots and cursor checks."""
from base64 import b64decode
from copy import deepcopy
import unittest

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import new_id
from hjyy.services import guides
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.services.visibility import changed_fields
from hjyy.sync.guides import FIELDS, GUIDES
from hjyy.sync.live import CATALOG, FieldError, LIVE
from hjyy.sync.nested import child_writes
from hjyy.sync.schema import View


class MobileGuides(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.state = dict(base=dict(level=1, school=1), tasks_data={}, tasks_finish_map={})
        self.progress = guides.Progress()
        self.scene = 74

    def apply(self, name, *args, now=100.5):
        return guides.apply(self.state, self.tw, self.scene, self.progress, name, args, now)

    def reject(self, reason, name, *args):
        before = deepcopy((self.state, self.progress))
        with self.assertRaisesRegex(guides.GuideError, '^' + reason + '$'):
            self.apply(name, *args)
        self.assertEqual((self.state, self.progress), before)

    def complete(self, no):
        row = self.tw.get('guider_section', no)
        begin, end = row['period_range']
        self.assertTrue(self.apply(guides.START, no))
        for step in range(begin, end + 1):
            self.assertFalse(self.apply(guides.STEP, no, step, 1))
            if self.tw.get('guider_task', step).get('end_mark'):
                self.assertTrue(self.apply(guides.FINISH, no, now=104.5))
            self.assertFalse(self.apply(guides.STEP, no, step, 0))

    def test_bag_key_and_field_permissions_match_client(self):
        schema = property_schema()
        root = schema['root_entities']['avatar']['properties']['guides']
        self.assertEqual(int(GUIDES.flags), root['flag_mask'])
        mod = schema['modules']['hexm/common/property_define/avatar/guide.py']
        task, = (c for c in mod['classes'] if c['name'] == 'GuideTask')
        for prop in task['properties']:
            self.assertEqual(int(GUIDES.item.children[prop['name']].flags), prop['flag_mask'])
        self.assertNotIn('guides', LIVE.children)
        self.assertNotIn('guides', CATALOG.project(self.state, View.OWNER))
        self.complete(72)
        bag = self.state['guides']
        key, = bag.keys() - set(FIELDS)
        self.assertEqual(len(b64decode(key, validate=True)), 12)
        self.assertEqual((bag['capacity'], bag['count']), (1000, 1))
        self.assertEqual(bag[key], dict(ID=key, No=72, is_finished=True, begin_time=100.5,
                                        finish_time=104.5, begin_role_level=1))
        guides.validate(self.state, self.tw)
        for view in (View.OWNER, View.STORE):
            self.assertEqual(CATALOG.project(self.state, view)['guides'], bag)
        self.assertNotIn('guides', CATALOG.project(self.state, View.OBSERVER))

    def test_terminal_step_finish_precedes_stop_and_replays_are_idempotent(self):
        self.reject('not_started', guides.FINISH, 27)
        self.reject('not_started', guides.STEP, 27, 63, 1)
        self.assertTrue(self.apply(guides.START, 27))
        self.assertFalse(self.apply(guides.START, 27))
        self.reject('invalid_step', guides.STEP, 27, 64, 1)
        self.reject('invalid_step_end', guides.STEP, 27, 63, 0)
        self.reject('invalid_step', guides.STEP, 27, 63, 2)
        self.reject('invalid_step', guides.STEP, 27, 63, b'1')
        self.reject('invalid_step', guides.STEP, 27, '63', 1)
        self.apply(guides.STEP, 27, 63, 1)
        self.apply(guides.STEP, 27, 63, 1)
        self.reject('premature_finish', guides.FINISH, 27)
        self.apply(guides.STEP, 27, 63, 0)
        self.reject('invalid_step', guides.STEP, 27, 63, 1)
        self.reject('premature_finish', guides.FINISH, 27)
        self.apply(guides.STEP, 27, 64, 1)
        self.reject('invalid_step_end', guides.STEP, 27, 64, 0)
        self.assertTrue(self.apply(guides.FINISH, 27, now=103.25))
        before = deepcopy(self.state)
        self.assertFalse(self.apply(guides.STEP, 27, 64, 0))
        self.assertFalse(self.apply(guides.FINISH, 27, now=120.))
        self.assertFalse(self.apply(guides.START, 27))
        self.assertEqual(self.state, before)

    def test_section_and_task_checks_never_grant_the_linked_task(self):
        self.reject('prerequisite', guides.START, 1)
        self.complete(72)
        self.complete(1)
        self.complete(2)
        self.reject('task_state', guides.START, 3)
        linked = self.tw.get('guider_task', 3)['related_task_id']
        self.assertEqual(linked, 15252)
        self.state['tasks_finish_map'][linked] = True
        self.complete(3)
        self.assertEqual(self.state['tasks_finish_map'], {linked: True})
        self.assertEqual(self.state['tasks_data'], {})
        self.assertEqual(self.state['guides']['count'], 4)

    def test_school_active_task_world_switch_and_level(self):
        self.reject('level', guides.START, 18)
        self.reject('task_state', guides.START, 79)
        self.reject('school', guides.START, 80)
        task = self.tw.get('guider_task', 182)['related_task_id']
        key = new_id().hex()
        self.state['tasks_data'][key] = {'No': task, 'state': 2}
        self.reject('task_state', guides.START, 79)
        self.state['tasks_data'][key]['state'] = 3
        self.complete(79)
        self.state['base']['level'] = 25
        self.reject('level', guides.START, 72)
        self.reject('scene', guides.START, 17)
        self.scene = 7
        self.state['jump'] = {'InWater': 1}
        self.reject('in_water', guides.START, 17)
        self.state['jump']['InWater'] = 0
        self.complete(17)

    def test_level_filtered_prerequisite_and_ready_task(self):
        self.state['base']['level'] = 3
        task = self.tw.get('guider_task', 3)['related_task_id']
        self.state['tasks_data'][new_id().hex()] = {'No': task, 'state': 5}
        self.complete(3)
        self.assertEqual(self.state['guides']['count'], 1)
        self.assertFalse(any(v['No'] == 2 for v in guides._records(self.state['guides'])))

    def test_interrupted_step_can_resume_after_another_guide_starts(self):
        with self.assertRaisesRegex(guides.GuideError, '^dead$'):
            guides.apply(self.state, self.tw, self.scene, self.progress,
                         guides.START, (72,), 100., dead=True)
        self.assertNotIn('guides', self.state)
        self.apply(guides.START, 72)
        self.apply(guides.STEP, 72, 154, 1)
        self.apply(guides.START, 27)
        self.apply(guides.STEP, 27, 63, 1)
        self.reject('step_busy', guides.STEP, 72, 154, 1)
        self.assertFalse(self.apply(guides.START, 72))
        self.reject('invalid_step_end', guides.STEP, 27, 63, 0)
        self.apply(guides.STEP, 72, 154, 1)
        self.assertTrue(self.apply(guides.FINISH, 72))
        self.assertEqual(self.state['guides']['count'], 2)

    def test_r6_switch_world_restart_first_step_and_resume_verified_middle(self):
        # R6: guide 166 began 1077 before crossing 7 -> 5. It replayed
        # 1076, interleaved other sections, and then went straight to 1078.
        self.state['base']['level'] = 129
        self.scene = 7
        for step in (1076, 1091):
            self.state['tasks_finish_map'][self.tw.get('guider_task', step)['related_task_id']] = True
        self.apply(guides.START, 166)
        self.apply(guides.STEP, 166, 1076, 1)
        self.apply(guides.STEP, 166, 1076, 0)
        self.apply(guides.STEP, 166, 1077, 1)
        self.scene = 5
        self.progress = self.progress.for_epoch(1)
        self.reject('not_started', guides.FINISH, 166)
        self.apply(guides.START, 166)
        self.apply(guides.STEP, 166, 1076, 1)
        self.apply(guides.STEP, 166, 1076, 0)
        self.reject('invalid_step_end', guides.STEP, 166, 1077, 0)
        self.apply(guides.START, 167)
        self.apply(guides.STEP, 167, 1091, 1)
        self.apply(guides.STEP, 167, 1091, 0)
        self.reject('invalid_step', guides.STEP, 166, 1079, 1)
        self.apply(guides.STEP, 166, 1078, 1)
        self.apply(guides.STEP, 167, 1092, 1)
        self.apply(guides.STEP, 166, 1078, 0)
        self.assertEqual(self.progress.active, (167, 1092))
        self.assertEqual(self.progress.expected[166], 1079)
        self.reject('premature_finish', guides.FINISH, 166)
        self.assertFalse(any(v['is_finished'] for v in guides._records(self.state['guides'])))

    def test_stale_world_or_aborted_guide_cannot_be_finished(self):
        self.apply(guides.START, 72)
        self.apply(guides.STEP, 72, 154, 1)
        self.apply(guides.START, 27)
        self.reject('premature_finish', guides.FINISH, 72)
        self.progress = self.progress.for_epoch(1)
        self.reject('not_started', guides.FINISH, 72)
        self.reject('not_started', guides.STEP, 72, 154, 1)
        self.assertFalse(self.apply(guides.START, 72))
        self.apply(guides.STEP, 72, 154, 1)
        self.assertTrue(self.apply(guides.FINISH, 72))
        self.assertEqual(self.state['guides']['count'], 2)

    def test_malformed_archive_links_and_saved_bags_are_not_replaced(self):
        for no in (True, '72', 0, 217):
            self.reject('invalid_section', guides.START, no)
        self.reject('missing_steps', guides.START, 20)
        self.reject('invalid_request', guides.START, 72, new_id())
        self.reject('invalid_request', 'guide_finish_all', 72)
        self.complete(72)
        bag = self.state['guides']
        key, = bag.keys() - set(FIELDS)
        for invalid in (dict(bag, count=0), dict(bag, capacity=0), {key: bag[key]},
                        dict(bag, **{new_id().hex(): bag[key]})):
            with self.assertRaises(FieldError):
                guides.validate({'guides': invalid}, self.tw)
        for changes in (dict(No=217), dict(ID=new_id().hex()), dict(begin_role_level=0),
                        dict(is_finished=False), dict(finish_time=0.), dict(begin_time=200.)):
            invalid = {**bag, key: dict(bag[key], **changes)}
            with self.assertRaises(FieldError):
                guides.validate({'guides': invalid}, self.tw)

    def test_instance_ids_never_appear_in_changed_field_names(self):
        self.apply(guides.START, 72)
        before = deepcopy(self.state['guides'])
        writes = pb.AoiProp(props=child_writes('guides', guides.empty_bag(), before))
        self.assertEqual(set(changed_fields(writes)), {'guides.count', 'guides.item'})
        self.apply(guides.STEP, 72, 154, 1)
        self.apply(guides.FINISH, 72, now=105.25)
        writes = pb.AoiProp(props=child_writes('guides', before, self.state['guides']))
        self.assertEqual(set(changed_fields(writes)),
                         {'guides.item.is_finished', 'guides.item.finish_time'})
