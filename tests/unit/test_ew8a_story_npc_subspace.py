"""Static contracts on TW 63.1.1.79. No client runtime or character database."""
from collections import Counter
from itertools import count
from types import SimpleNamespace
import unittest

from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.services import chapter, chapter_rules as rules, entrance_npcs as npcs, story_engine as story
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.tables import position
from hjyy.services.tw_data import TwData
from hjyy.services.visits import public_scenes
from hjyy.sync.schema import View
from tests.unit.test_generic_main_story import ancestor_done


def chapters(tw):
    rows = tw.rows['tasks']
    todo = list(rows[rules.END]['post_task'])
    first = set()
    while todo:
        n = todo.pop()
        if n in first or n == 6020:
            continue
        first.add(n)
        todo.extend(rows[n].get('post_task', ()))
        for branch in story.valid_debate_branches(tw, rows[n].get('ques_argue_no')):
            todo.extend(branch)
    second = {n for n, r in rows.items() if r.get('task_type') == 1 and r.get('chapter_no') == 2}
    return first, second


class Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.scenes = SceneCatalog(cls.tw)
        cls.first, cls.second = chapters(cls.tw)
        ids = count(1)
        app = SimpleNamespace(entity=lambda kind, wire: Entity(kind, wire, next(ids)))
        cls.population = npcs.actors(app, cls.scenes)

    def owner(self, task, scene):
        bag = {}
        chapter._start(bag, task)
        props = SimpleNamespace(revision=0, has_root=lambda key: key == chapter.TASKS,
                                snapshot_root=lambda key, view: bag)
        actor = SimpleNamespace(body=SimpleNamespace(spaceno=scene), properties=props)
        return SimpleNamespace(actor=actor, view=SimpleNamespace(epoch=1), pending=False,
                               space_id=new_id()), bag

    def test_full_task_catalog_keeps_speakers_staging_and_allies_distinct(self):
        totals = Counter()
        for number, row in self.tw.rows['tasks'].items():
            links = self.scenes.task(number)['npcs']
            if number not in self.first | self.second:
                continue
            totals['nodes'] += bool(links)
            totals['links'] += len(links)
            self.assertTrue(all(link['has_template'] for link in links), number)
            for field in ('npc_come', 'npc_show_no'):
                for npc in row.get(field, ()):
                    link, = [v for v in links if v['npc'] == npc]
                    self.assertIn(field, link['roles'])
                    if npc not in row.get('create_local_npc', ()):
                        scene = row['target_space']
                        self.assertTrue(any(a.template == npc for a in self.population[scene].values()))
                    totals[field] += 1
        self.assertEqual(totals, dict(nodes=603, links=1571, npc_come=24, npc_show_no=2))
        self.assertEqual({r['npc']: r['roles'] for r in self.scenes.task(2343)['npcs']},
                         {2120: ('ques_npc_no',), 19644: ('battle_npcs_no',)})

    def test_all_school_and_chapter_two_contacts(self):
        # Construct expectations independently from the production role map.
        tw = self.tw
        self.assertEqual((len(self.first), len(self.second), len(self.first & self.second)), (577, 145, 0))
        self.assertEqual({s for n in self.first for s in tw.get('tasks', n).get('school_no', ())},
                         set(tw.rows['school_show']))
        fields = dict(finish_npc_no='task_npc_world', fetch_npc_no='task_npc_world',
                      ques_npc_no='ques_npc_spaceno', receiver_id='receiver_space_id',
                      follow_npc_id='follow_npc_scene', task_entrance_npc_no='task_npc_world')
        counts, nodes, points = Counter(), set(), set()
        for n in sorted(self.first | self.second):
            task = tw.get('tasks', n)
            expected = {k: task[k] for k in fields if k in task}
            contacts = list(npcs.task_contacts(tw, task))
            self.assertEqual({k: p['npc_no'] for k, _, _, p in contacts}, expected, n)
            for role, scene, serial, p in contacts:
                with self.subTest(task=n, role=role):
                    nodes.add(n)
                    template = expected[role]
                    dest = task.get('parallel_universes') or task.get(fields[role])
                    if not dest:
                        # The same speaker continues directly from the previous dialogue.
                        parents = [tw.get('tasks', t) for t in task['pre_task']]
                        self.assertTrue(all(r['finish_npc_no'] == template for r in parents))
                        dest, = {r['task_npc_world'] for r in parents}
                    self.assertEqual(scene, dest)
                    self.assertEqual(tw.get(f'spaces.s{scene}.npc', serial), p)
                    self.assertEqual(p['serial_id'], serial)
                    npc = tw.get('npcs', template)
                    viewer, _ = self.owner(n, scene)
                    visible = self.population.nearby(scene, viewer, None)
                    matches = [a for a in visible.values() if a.template == template]
                    if role == 'task_entrance_npc_no':
                        # StateEnterInstance:26, TaskManager:653. No npcs_show
                        # record, no talk_must. These markers name an instance.
                        self.assertNotIn(template, tw.rows['npcs_show'])
                        self.assertFalse(npc.get('talk_must'))
                        self.assertEqual(npc['instance_id'], task['fetch_space_no'])
                        self.assertEqual(p['position'], task['task_npc_pos'])
                        self.assertFalse(matches)
                        counts['portal'] += 1
                        continue
                    model = tw.get('npcs_show', template)['model_id']
                    self.assertEqual(tw.get('model', model)['model_id'], model)
                    if serial in self.population.serials.get(scene, ()):
                        counts['resident'] += 1
                    elif template in task.get('create_local_npc', ()) or npc.get('chang_task_1'):
                        # LocalNpcManager:501,548 must not get a second, network copy.
                        if p['is_loaded']:
                            self.assertIn('npc_show', npc)
                            self.assertTrue(npc['chang_task_1'])
                        else:
                            self.assertTrue(tw.get('local_npc_with_task', template)['is_local'])
                        self.assertFalse(matches)
                        counts['local'] += 1
                        continue
                    else:
                        self.assertEqual(p['is_loaded'], 1)
                        self.assertNotIn(scene, self.population)
                        counts['private'] += 1
                        points.add((scene, serial))
                    actor, = matches
                    self.assertEqual(actor.pose, (*p['position'], p['orientation']))
                    self.assertEqual(actor.placement, serial)
                    self.assertEqual(actor.properties.snapshot(View.OWNER)['No'], template)
                    self.assertEqual(actor.entity.kind, 'BattleNpc' if npc.get('is_battle_type') else 'Npc')
                    self.assertIs(self.population.nearby(scene, viewer, None)[actor.guid], actor)
        self.assertEqual((len(nodes & self.first), len(nodes & self.second)), (286, 50))
        self.assertEqual(counts, dict(resident=58, local=268, private=16, portal=2))
        self.assertEqual(len(points), 10)

    def test_all_client_events_local_groups_and_separate_battle_allies(self):
        tw = self.tw
        counts = Counter()
        for n in self.first | self.second:
            task = tw.get('tasks', n)
            for number in task.get('create_local_npc', ()):
                self.assertTrue(tw.get('local_npc_with_task', number)['is_local'])
                self.assertIn(tw.get('npcs_show', number)['model_id'], tw.rows['model'])
                self.assertIn(number, self.scenes._locations)
                counts['local'] += 1
            for number in tw.rows['task_create_npcs'].get(n, {}).get('npc_list', ()):
                self.assertIn(n, self.scenes._creators[number]['creation_rows'])
                counts['create'] += 1
            if event := task.get('event_npc_no'):
                self.assertIn(event, tw.rows['npcs'])
                self.assertIn(task['event_npc_world'], tw.rows['scene_info'])
                self.assertTrue(position(task['event_npc_pos']))
                counts['event'] += 1
            if numbers := task.get('battle_npcs_no'):
                scene = task['battle_npcs_world']
                viewer, _ = self.owner(n, scene)
                actors = self.population.nearby(scene, viewer, None)
                allies = [a for a in actors.values() if a.template in numbers]
                self.assertCountEqual([a.template for a in allies], numbers, n)
                origin = task
                while not origin.get('battle_npcs_pos'):
                    parent, = origin['pre_task']
                    origin = tw.get('tasks', parent)
                    self.assertEqual(origin['battle_npcs_no'], numbers)
                for i, actor in enumerate(allies):
                    self.assertEqual(actor.entity.kind, 'BattleNpc')
                    self.assertEqual(actor.pose, (*origin['battle_npcs_pos'][i], origin['battle_npcs_yaw'][i]))
                counts['ally'] += 1
        self.assertEqual(counts, dict(local=994, create=252, event=109, ally=16))

    def test_only_owned_doing_tasks_share_a_serial_and_retire_it(self):
        scene, number = 15111, 15236
        first, bag = self.owner(15418, scene)
        second, _ = self.owner(15418, scene)

        def actors(viewer):
            return [a.guid for a in self.population.nearby(scene, viewer, None).values()
                    if a.template == number]

        self.assertFalse(self.population.nearby(scene, None, None))
        guid, = actors(first)
        self.assertNotEqual(actors(second), [guid])
        props = first.actor.properties
        tid = bag[chapter.CURRENT]
        other = chapter._start(bag, 15419)
        props.revision += 1
        self.assertEqual(actors(first), [guid])
        del bag[other]
        for state in (chapter.FAILED, chapter.INIT):
            bag[tid]['state'] = state
            props.revision += 1
            self.assertFalse(actors(first))
        bag[tid]['state'] = chapter.DOING
        props.revision += 1
        replacement, = actors(first)
        self.assertNotEqual(guid, replacement)
        bag.clear()
        props.revision += 1
        self.assertFalse(actors(first))

    def test_drama_inventory_and_real_entry_poses(self):
        tw = self.tw
        rooms = set()
        tasks = Counter()
        for n, row in tw.rows['tasks'].items():
            if scene := story.drama_destination(tw, row):
                info = tw.get('scene_info', scene)
                self.assertEqual(info['space_type'], 10)
                self.assertFalse(info.get('is_persona') or info.get('is_dungeon'))
                self.assertNotIn(scene, public_scenes(self.scenes))
                self.assertEqual(tw.get('scene_info', story.drama_world(tw, scene))['map_no'], info['map_no'])
                route = story.drama_entry(tw, row, {})
                self.assertEqual(route.scene, scene)
                self.assertTrue(position(route.position))
                tasks[row['task_type']] += 1
                if n in self.first | self.second:
                    school = row.get('school_no', (6,))[0]
                    history = ancestor_done(tw, school, n) - {n}
                    restored = story.drama_entry(tw, row, dict.fromkeys(history, True))
                    self.assertEqual(restored.scene, scene)
                    self.assertTrue(any(dest in public_scenes(self.scenes)
                                        for dest, _ in story.drama_exits(tw, restored)), n)
                    rooms.add(scene)
                    tasks['early'] += 1
        self.assertEqual(tasks, {1: 1900, 2: 215, 7: 40, 'early': 296})
        self.assertEqual((len(rooms), len(story.drama_rooms(tw))), (15, 88))
        self.assertTrue({15110, 15111, 19286, 22004, 19291, 2731} <= rooms)
        row = tw.get('tasks', 15418)
        self.assertEqual(story.drama_entry(tw, row, {}).position, tw.get('scene_info', 15111)['entrance'])
        self.assertEqual(story.drama_entry(tw, row, {15417: True}),
                         story.DramaRoute(*story.finish_transfer_target(tw, tw.get('tasks', 15417)), 23))
        self.assertEqual(story.drama_world(tw, 15111), 13)
        self.assertFalse(story.drama_destination(tw, tw.get('tasks', 15417)))
        self.assertFalse(story.drama_destination(tw, tw.get('tasks', 42185)))
        self.assertFalse(story.drama_destination(tw, tw.get('tasks', 2822)))
