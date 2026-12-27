"""Static TW integrity and deadlock checks independent of the network suite."""
import unittest

from hjyy.services import dungeon_flow, world_traps
from hjyy.services.dungeon import SUPPORTED_SPACENOS, formal_scenes
from hjyy.services.tw_data import TwData
from scripts import dungeon_topology as graph


class Topology(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_every_formal_route_has_an_exit_and_all_awards(self):
        self.assertEqual(formal_scenes(self.tw), SUPPORTED_SPACENOS)
        reports = [graph.inspect(self.tw.rows, s) for s in sorted(SUPPORTED_SPACENOS)]
        self.assertEqual(len(reports), 15)
        self.assertEqual(sum(r['counts']['event'] for r in reports), 1069)
        self.assertEqual(sum(r['counts']['quest'] for r in reports), 279)
        self.assertEqual(sum(len(r['scenarios']) for r in reports), 27)
        self.assertEqual(sum(r['minimum_kills']['combinations'] for r in reports), 2005)
        self.assertEqual(sum(len(r['unreachable']) for r in reports), 113)
        self.assertEqual(sum(len(r['unassigned_quests']) for r in reports), 17)
        self.assertEqual(sum(len(r['unreachable_gates']) for r in reports), 8)
        # Snow Ridge's trap 5 is only created by unreachable wait 43.
        self.assertEqual({r['scene'] for r in reports if 43 in r['unreachable_gates']
                          and 5 in r['inactive_traps']}, {2081, 2082, 2084})
        self.assertEqual({r['scene']: r['inactive_revives'] for r in reports if r['inactive_revives']},
                         {2090: [103], 2091: [103], 2092: [103]})
        portals = 0
        for report in reports:
            scene = report['scene']
            with self.subTest(scene=scene):
                self.assertFalse(report['unsupported'])
                self.assertFalse(report['cycles'])
                self.assertFalse(report['minimum_kills']['deadlocks'])
                self.assertFalse(report['no_solo_entry'])
                locations = self.tw.rows[f'spaces.s{scene}.navipoint']
                for serial in report['revives']:
                    self.assertEqual(locations[serial]['No'], 11)
                doors = {k: v['chuansong_zuobiao'] for k, v in self.tw.rows[f'spaces.s{scene}.trap'].items()
                         if v.get('type') == world_traps.TELEPORT_TO_POINT}
                portals += len(doors)
                for k, target in doors.items():
                    self.assertEqual(world_traps.teleport_target(self.tw, scene, k), (scene, target))
                for run in report['scenarios']:
                    self.assertTrue(run['over'])
                    self.assertFalse(run['waiting'])
                    self.assertFalse(run['unrewarded'])
                    self.assertCountEqual(run['portals'], doors)
                    self.assertEqual(len(run['quests']) + len(report['unassigned_quests']),
                                     report['counts']['quest'])
        self.assertEqual(portals, 43)

    def test_missing_dependencies_do_not_simulate_a_clear(self):
        # Remove a real dependency from a private table view, never from a
        # loaded generation. No fabricated successor can repair these paths.
        for scene, name, key in ((2040, 'monster', 70), (2050, 'npc', 3), (2081, 'interactPointStuff', 1)):
            with self.subTest(scene=scene, missing=(name, key)):
                rows = dict(self.tw.rows)
                table = f'spaces.s{scene}.{name}'
                rows[table] = {n: r for n, r in rows[table].items() if n != key}
                report = graph.inspect(rows, scene)
                self.assertTrue(report['broken'])
                for run in report['scenarios']:
                    self.assertFalse(run['over'])
                    self.assertTrue(run['waiting'] or run['unrewarded'])

    def test_a_missing_exit_blocks_only_that_room(self):
        rows = dict(self.tw.rows)
        rows['spaces.s2053.npc'] = {}
        report = graph.inspect(rows, 2060)
        for run in report['scenarios']:
            self.assertEqual(run['over'], run['room'] != 2053)
            if run['room'] == 2053:
                stalled = [self.tw.get('spaces.s2060.event', n)['No'] for n in run['waiting']]
                self.assertIn(dungeon_flow.DETECT_GAMEPLAY, stalled)
