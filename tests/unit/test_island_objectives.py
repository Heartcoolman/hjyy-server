"""TW 63.1.1.79 Canghai chapter objectives on detached task instances."""
import math
import unittest

from hjyy.services import chapter, chapter_rules as rules
from hjyy.services.tables import TableError
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION, FieldError, replacements
from hjyy.sync.schema import View


class IslandObjectives(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_each_task_exposes_only_its_real_objectives(self):
        expected = {
            15400: (rules.CUTSCENE,), 15401: (rules.EVENT,),
            15402: (rules.LETTER, rules.DIALOG), 15403: (rules.ENTERED, rules.DESTINATION),
            15404: (rules.DIALOG,), 15405: (rules.KILLS,), 15406: (rules.DIALOG,),
            15407: (rules.DIALOG,), 15408: (rules.ENTERED, rules.DIALOG),
            15409: (rules.EVENT,), 15410: (rules.DIALOG, rules.CUTSCENE),
        }
        for number, targets in expected.items():
            with self.subTest(task=number):
                row = self.tw.get('tasks', number)
                item = dict(No=number, state=chapter.DOING)
                self.assertEqual(tuple(rules.requirements(self.tw, row)), targets)
                self.assertEqual(tuple(rules.missing(self.tw, row, item)), targets)
                rules.validate(self.tw, item, row)
                self.assertEqual(item, dict(No=number, state=chapter.DOING))
        self.assertEqual(self.tw.get('pre_task_dialogs', 15401)['type'], 1)
        event = self.tw.get('tasks', 15401)
        self.assertEqual(rules.destination(self.tw, event, rules.EVENT),
                         (self.tw.get('tasks', 15400)['fetch_space_position'], 23))

    def test_letter_and_monologue_are_separate_owner_only_checkpoints(self):
        row = self.tw.get('tasks', 15402)
        letter = self.tw.get('task_letters', row['letter_no'])
        self.assertEqual((letter['no'], letter['type']), (259, 3))
        self.assertEqual(self.tw.get('task_letters_template', 3)['paper'], 'piaomiaolu_letter_black2')
        dialog = self.tw.get('finish_task_dialogs', row['no'])
        self.assertEqual([line['npc_no'] for line in dialog['talk_content']], [0, 0])
        with self.assertRaises(TableError):
            rules.destination(self.tw, row, rules.DIALOG)
        self.assertEqual(rules.REQUESTS['finish_task_open_letter'], rules.LETTER)
        self.assertEqual((rules.REQUIRED[rules.LETTER], rules.REQUIRED[rules.DIALOG]), (50, 10))
        classes = property_schema()['modules']['hexm/common/property_define/avatar/tasks.py']['classes']
        task = next(c for c in classes if c['name'] == 'Task')
        declaration = next(p for p in task['properties'] if p['name'] == rules.LETTER)
        self.assertIs(declaration['default'], False)
        self.assertEqual(CATALOG.children[chapter.TASKS].item.children[rules.LETTER].flags,
                         declaration['flag_mask'])

        tasks = {}
        tid = chapter._start(tasks, row['no'])
        state = {chapter.TASKS: tasks}
        for field, pending in ((rules.LETTER, (rules.DIALOG,)), (rules.DIALOG, ())):
            props = Properties(1, CATALOG, LIVE_VERSION, state)
            owner, peer = props.join('self', 1, 1), props.join('other', 1, 2)
            for audience in (owner, peer):
                props.sent(props.prepare(audience))
            with props.edit() as draft:
                draft[chapter.TASKS][tid][field] = True
            change, = replacements(props, props.prepare(owner)).props
            self.assertEqual([k.svalue for k in change.path], [b'tasks_data', tid.encode()])
            self.assertEqual((change.name.svalue, change.value.ivalue), (field.encode(), 1))
            self.assertIsNone(props.prepare(peer))
            state = props.snapshot(View.STORE)
            resumed = state[chapter.TASKS][tid]
            rules.validate(self.tw, resumed, row)
            self.assertEqual(tuple(rules.missing(self.tw, row, resumed)), pending)
            self.assertIs(CATALOG.project(state, View.OWNER)[chapter.TASKS][tid][field], True)
            self.assertNotIn(chapter.TASKS, CATALOG.project(state, View.OBSERVER))
        resumed[rules.LETTER] = 1
        with self.assertRaises(ValueError):
            CATALOG.validate(state)

    def test_invalid_or_out_of_order_objectives_are_rejected(self):
        for number, fields in (
                (15402, {rules.DIALOG: True}), (15402, {rules.LETTER: 1}),
                (15402, {rules.LETTER: False}), (15402, {rules.LETTER: True, 'state': chapter.INIT}),
                (15403, {rules.DESTINATION: True}), (15403, {rules.DIALOG: True}),
                (15404, {rules.LETTER: True}), (15406, {rules.LETTER: True}),
                (15408, {rules.DIALOG: True}), (15408, {rules.DESTINATION: True}),
                (15409, {rules.DIALOG: True}), (15410, {rules.CUTSCENE: True})):
            with self.subTest(task=number, fields=fields), self.assertRaises(FieldError):
                rules.validate(self.tw, dict(No=number, state=chapter.DOING) | fields,
                               self.tw.get('tasks', number))

    def test_trap_slide_resumes_navigation_and_does_not_credit_arrival(self):
        row = self.tw.get('tasks', 15403)
        self.assertEqual((row['trap_state'], row['trap_necessary']), (0, 1))
        self.assertEqual(self.tw.get('slide_task_dialogs', row['no'])['type'], 3)
        center, scene = rules.destination(self.tw, row, rules.ENTERED)
        target, space = rules.destination(self.tw, row, rules.DESTINATION)
        self.assertEqual((scene, space), (23, 23))
        self.assertTrue(chapter._inside(self.tw, row, center))
        self.assertFalse(chapter._inside(self.tw, row, target))
        self.assertFalse(rules.in_range(self.tw, row, rules.DESTINATION, scene, center))
        item = {'No': row['no'], 'state': chapter.DOING, rules.ENTERED: True}
        rules.validate(self.tw, item, row)
        self.assertEqual(tuple(rules.missing(self.tw, row, item)), (rules.DESTINATION,))
        near = self.tw.get('spaces.s23.navipoint', 75)['position']
        self.assertTrue(rules.in_range(self.tw, row, rules.DESTINATION, scene, near))
        self.assertFalse(rules.in_range(self.tw, row, rules.DESTINATION, rules.SHIP, near))
        item[rules.DESTINATION] = True
        rules.validate(self.tw, item, row)
        self.assertFalse(tuple(rules.missing(self.tw, row, item)))

    def test_guard_requires_the_same_scene_and_three_dimensional_distance(self):
        row = self.tw.get('tasks', 15404)
        npc = self.tw.get('spaces.s23.npc', 116)
        self.assertEqual((npc['npc_no'], row['finish_npc_no']), (15227, 15227))
        self.assertEqual(rules.destination(self.tw, row, rules.DIALOG), (npc['position'], 23))
        point = self.tw.get('tasks', 15403)['target_position']
        self.assertTrue(rules.in_range(self.tw, row, rules.DIALOG, 23, point))
        self.assertFalse(rules.in_range(self.tw, row, rules.DIALOG, rules.SHIP, point))
        x, y, z = npc['position']
        self.assertTrue(rules.in_range(self.tw, row, rules.DIALOG, 23, (x, y + 5, z)))
        beyond = math.nextafter(y + 5, math.inf)
        self.assertFalse(rules.in_range(self.tw, row, rules.DIALOG, 23, (x, beyond, z)))

    def test_trap_four_then_dialog_and_final_dialog_before_animation(self):
        trap = self.tw.get('spaces.s23.trap', 4)
        row = self.tw.get('tasks', 15408)
        self.assertEqual(rules.destination(self.tw, row, rules.ENTERED), (trap['position'], 23))
        self.assertTrue(chapter._inside(self.tw, row, trap['position']))
        npc = self.tw.get('spaces.s23.npc', 118)
        self.assertEqual(rules.destination(self.tw, row, rules.DIALOG), (npc['position'], 23))
        self.assertFalse(chapter._inside(self.tw, row, npc['position']))
        self.assertTrue(rules.in_range(self.tw, row, rules.DIALOG, 23, npc['position']))
        item = dict(No=row['no'], state=chapter.DOING)
        self.assertEqual(tuple(rules.missing(self.tw, row, item)), (rules.ENTERED, rules.DIALOG))
        item[rules.ENTERED] = True
        rules.validate(self.tw, item, row)
        self.assertEqual(tuple(rules.missing(self.tw, row, item)), (rules.DIALOG,))
        item[rules.DIALOG] = True
        rules.validate(self.tw, item, row)
        self.assertFalse(tuple(rules.missing(self.tw, row, item)))

        event = self.tw.get('tasks', 15409)
        self.assertEqual(rules.destination(self.tw, event, rules.EVENT),
                         (event['event_npc_pos'], 23))
        self.assertTrue(rules.in_range(self.tw, event, rules.EVENT, 23, event['event_npc_pos']))
        self.assertFalse(rules.in_range(self.tw, event, rules.EVENT, rules.SHIP, event['event_npc_pos']))

        final = self.tw.get('tasks', 15410)
        self.assertEqual(rules.destination(self.tw, final, rules.DIALOG), (npc['position'], 23))
        with self.assertRaises(TableError):
            rules.destination(self.tw, final, rules.CUTSCENE)
        saved = dict(No=final['no'], state=chapter.DOING, **{rules.DIALOG: True})
        rules.validate(self.tw, saved, final)
        self.assertEqual(tuple(rules.missing(self.tw, final, saved)), (rules.CUTSCENE,))
        saved[rules.CUTSCENE] = True
        rules.validate(self.tw, saved, final)
        self.assertFalse(tuple(rules.missing(self.tw, final, saved)))

    def test_only_story_monster_matches_the_saved_quota(self):
        row = self.tw.get('tasks', 15405)
        self.assertEqual(rules.quotas(row), {24050: 1})
        task = dict(No=row['no'], state=chapter.DOING)
        self.assertEqual(tuple(rules.missing(self.tw, row, task)), (rules.KILLS,))
        npc = self.tw.get('tasks', 15404)['finish_npc_no']
        for counts in ({npc: 1}, {24050: 0}, {24050: 2}):
            with self.subTest(counts=counts), self.assertRaises(FieldError):
                rules.validate(self.tw, task | {rules.KILLS: counts}, row)
        saved = task | {rules.KILLS: {24050: 1}}
        rules.validate(self.tw, saved, row)
        self.assertFalse(tuple(rules.missing(self.tw, row, saved)))
