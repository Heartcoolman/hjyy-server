"""Cross-check the user's read-only export. Do not duplicate its rows in fixtures."""
from collections import ChainMap
import json
from types import MappingProxyType
import unittest

from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT, ExportRows


class ExportedScenes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = SceneCatalog(cls.tw)

    def test_scene_summary_and_noncontiguous_serials(self):
        info = self.catalog.scene(74)
        self.assertEqual((info['map_no'], info['points'], info['templates']), (78, 88, 33))
        self.assertEqual((info['loaded'], info['unloaded'], info['load_unknown']), (72, 16, 0))
        self.assertEqual(info['entrance'], self.tw.get('scene_info', 74)['entrance'])
        points = self.catalog.points(74)
        self.assertEqual([p['serial'] for p in points], sorted(self.tw.rows['spaces.s74.npc']))
        self.assertEqual(sum(not p['has_template'] for p in points), 9)
        self.assertEqual(sum(p['model_id'] is None for p in points), 10)
        self.assertEqual([p['serial'] for p in points if not p['blocked']], [64])
        with self.assertRaises(TableError):
            self.catalog.point(74, 54)
        with self.assertRaises(TableError):
            self.catalog.placement(74, 87)

    def test_explicit_single_placement_keeps_original_numbers_and_pose(self):
        raw = self.tw.get('spaces.s74.npc', 64)
        point = self.catalog.point(74, 64)
        self.assertEqual((point['npc'], point['model_id'], point['is_loaded']), (15150, 5069, 0))
        row = self.catalog.placement(74, 64)
        self.assertEqual((row['id'], row['serial'], row['npc']), (64, 64, raw['npc_no']))
        self.assertEqual((row['position'], row['yaw']), (raw['position'], raw['orientation']))
        self.assertEqual((row['source'], row['active']), ('server', False))
        row['serial'] = 0
        self.assertEqual(self.catalog.placement(74, 64)['serial'], 64)
        self.assertNotIn('notes', json.dumps(point))

    def test_template_show_and_spot_are_independent_keys(self):
        points = self.catalog.points(74, npc=315038)
        self.assertEqual([p['serial'] for p in points], [1, 6, 11, 23, 24, 31])
        self.assertEqual(self.tw.get('npcs', 315038)['npc_show'], 1)
        self.assertEqual(points[0]['model_id'], self.tw.get('npcs_show', 315038)['model_id'])
        self.assertEqual(points[0]['task_conditions']['chang_task_1'], (15250,))
        for p in points:
            with self.assertRaisesRegex(TableError, 'is_loaded'):
                self.catalog.placement(74, p['serial'])
        self.assertEqual(self.catalog.points(74, npc=324023), ())
        away = self.catalog.points(2104, npc=324023)
        self.assertEqual([p['serial'] for p in away], [3, 4, 5])
        self.assertNotEqual(away[0]['position'], self.catalog.scene(2104)['entrance'])
        with self.assertRaisesRegex(TableError, 'is_loaded'):
            self.catalog.placement(2104, 3)

    def test_local_creation_is_not_the_old_manual_lab_placement(self):
        point, = self.catalog.points(74, npc=15147)
        self.assertEqual((point['serial'], point['local_tasks']), (63, (15240,)))
        self.assertIn('local_tasks', point['blocked'])
        with self.assertRaises(TableError):
            self.catalog.placement(74, 63)
        task = self.catalog.task(15240)
        self.assertEqual(task['create_local_npc'], (15146, 15147))
        self.assertEqual((task['event_npc_world'], task['event_npc_no']), (74, 515101))
        links = {row['npc']: row for row in task['npcs']}
        self.assertEqual(links[15147]['points'], ((74, 63),))
        self.assertEqual(links[15147]['roles'], ('create_local_npc',))
        self.assertIsNone(links[515101]['model_id'])
        self.assertEqual((task['pre_task'], task['post_task']), ((15239,), (15256,)))
        self.assertNotEqual(self.catalog.task(15147)['finish_npc_no'], 15147)

    def test_battle_coordinates_are_not_replaced_by_static_point(self):
        point = self.catalog.point(74, 66)
        self.assertEqual((point['npc'], point['battle_tasks']), (15908, (15229,)))
        self.assertIn('battle_type', point['blocked'])
        self.assertIn('battle_tasks', point['blocked'])
        task = self.catalog.task(15229)
        self.assertEqual(task['battle_npcs_world'], 74)
        self.assertEqual(task['battle_npcs_no'], (15908,))
        self.assertNotEqual(task['battle_npcs_pos'][0], point['position'])
        with self.assertRaises(TableError):
            self.catalog.placement(74, 66)

    def test_task_creation_list_does_not_manufacture_an_instance_or_coordinates(self):
        self.assertEqual(self.tw.get('branch_task_data', 1)['begin_quest'], 14281)
        task = self.catalog.task(14281)
        self.assertEqual(task['npc_list'], (14711,))
        npc, = task['npcs']
        self.assertEqual((npc['roles'], npc['points']), (('task_create_npcs',), ()))
        self.assertEqual(npc['model_id'], self.tw.get('npcs_show', 14711)['model_id'])
        self.assertNotIn('event_npc_pos', task)
        odd = self.catalog.task(34396)
        large, = [x for x in odd['npcs'] if x['npc'] >= 2**31]
        self.assertIn(large['npc'], self.tw.get('tasks', 34396)['create_local_npc'])
        self.assertFalse(large['has_template'])
        self.assertEqual(large['points'], ())

    def test_lookup_rejects_ambiguous_ids_and_keeps_unexported_tables_distinct(self):
        for invalid in (True, 0, -1, 1., '1'):
            with self.subTest(value=invalid):
                for lookup in (self.catalog.scene, self.catalog.task,
                               lambda key: self.catalog.point(74, key),
                               lambda key: self.catalog.points(74, key)):
                    with self.assertRaises(TableError):
                        lookup(invalid)
        self.assertEqual(self.catalog.scene(2001)['points'], 0)
        self.assertEqual(self.catalog.points(2001), ())
        other = next(k for k in self.tw.rows['scene_info']
                     if f'spaces.s{k}.npc' not in self.tw.rows)
        self.assertIsNone(self.catalog.scene(other)['points'])
        with self.assertRaises(TableError):
            self.catalog.points(other)

    def test_other_scenes_and_existing_trigger_fields(self):
        # Different maps use the same local filter. This creates no entities.
        self.assertEqual(self.catalog.placement(2104, 79)['npc'],
                         self.tw.get('spaces.s2104.npc', 79)['npc_no'])
        for scene, serial, reason in [
                (74, 57, 'creation_rows'), (74, 77, 'local_or_event'), (2104, 3, 'timed_spawn'),
                (7, 300507, 'event_tasks'), (5, 1075, 'unknown_load_state'),
                (5, 1829, 'missing_orientation')]:
            with self.subTest(scene=scene, serial=serial):
                self.assertIn(reason, self.catalog.point(scene, serial)['blocked'])
                with self.assertRaises(TableError):
                    self.catalog.placement(scene, serial)

    def test_even_an_identical_second_source_cannot_shadow_primary_placements(self):
        with self.assertRaisesRegex(TableError, 'duplicate_table_source'):
            ExportRows(EXPORT, extra=EXPORT)

    def test_reject_missing_or_mistyped_fields_without_altering_the_export(self):
        # Deliberately corrupt one field in an in-memory view only.
        for table, key, field, bad in [
                ('spaces.s74.npc', 64, 'serial_id', None),
                ('spaces.s74.npc', 64, 'npc_no', True),
                ('spaces.s74.npc', 64, 'is_loaded', False),
                ('spaces.s74.npc', 64, 'position', ()),
                ('spaces.s74.npc', 64, 'orientation', None),
                ('npcs_show', 15150, 'model_id', None),
                ('npcs', 15150, 'npc_id', None),
                ('tasks', 15240, 'create_local_npc', (True,))]:
            original = self.tw.get(table, key)
            broken = MappingProxyType({**original, field: bad})
            rows = ChainMap({key: broken}, self.tw.rows[table])
            catalog = SceneCatalog(TwData(ChainMap({table: rows}, self.tw.rows)))
            with self.subTest(field=field), self.assertRaises(TableError):
                catalog.placement(74, 64)
            self.assertIs(self.tw.get(table, key), original)
