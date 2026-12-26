"""Read-only checks against the local 63.1.1.79 typed export."""
from collections import ChainMap
import json
import unittest

from hjyy.services.opening import Opening
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData


class OpeningQueries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.lookup = Opening(cls.tw)

    def test_entire_button_index_matches_numeric_rules(self):
        buttons = self.tw.rows['gameplay_opening_btn_rule']
        rules = self.tw.rows['gameplay_opening_rule']
        self.assertEqual((len(buttons), len(rules)), (71, 125))
        for key, row in buttons.items():
            with self.subTest(button=key):
                info = self.lookup.button(key)
                self.assertEqual(info, json.loads(json.dumps(info)))
                self.assertEqual(row, rules[info['id']])
                self.assertEqual(info['rule_ids'], sorted(
                    n for n, r in rules.items() if r.get('button_id') == key))
                self.assertNotIn('unlocked', info)
                self.assertNotIn('open_description', info)
                self.assertNotIn('open_image', info)
        self.assertEqual(sum(v.get('need_task') == 15250 for v in buttons.values()), 11)

    def test_bag_dress_and_cloakroom_are_distinct(self):
        for key, expected in (('bag', 40), ('dress', 39)):
            info = self.lookup.button(key)
            self.assertEqual((info['id'], info['level'], info['need_task']), (expected, 1, 15250))
            self.assertEqual((info['hide'], info['skip'], info['notice_mode']), (0, 1, 5))
            self.assertEqual(info['chapter'], dict(id=1, type=1, task_start=15229,
                                                  task_finish=15250, record_count=10))
            self.assertNotIn('unlock_mode', info)
            self.assertFalse(info['ui_ids'] or info['config_ids'])
        other = self.lookup.button('cloakroom')
        self.assertEqual((other['id'], other['level'], other['unlock_mode']), (149, 40, 0))
        self.assertNotIn('need_task', other)

    def test_other_matches_are_not_folded_into_the_indexed_rule(self):
        equip = self.lookup.button('equip')
        self.assertEqual(equip['rule_ids'], [2, 4, 6, 7, 8, 148, 167])
        self.assertEqual(equip['id'], 167)
        self.assertNotIn('level', equip)
        self.assertEqual(self.lookup.button('friend')['ui_ids'], [24])
        timed = self.lookup.button('fenxi')
        self.assertEqual(timed['config_ids'], [19])
        row = self.tw.get('gameplay_opening_rule', 158)
        self.assertEqual(timed['start_time'], list(row['start_time']))
        master = self.lookup.button('master')
        self.assertEqual(master['need_task'], 87522)
        self.assertIsNone(master['chapter'])
        self.assertEqual(self.lookup.chain(master['need_task'])['pre_task'], [15250])

    def test_start_follows_the_declared_endpoint_without_inventing_a_task_instance(self):
        buttons = self.tw.rows['gameplay_opening_btn_rule']
        for key, row in buttons.items():
            if row.get('need_task') != 15250:
                continue
            with self.subTest(button=key):
                start = self.lookup.start(key)
                self.assertEqual(json.loads(json.dumps(start, allow_nan=False)), start)
                self.assertEqual((start['button_id'], start['id']), (key, row['id']))
                self.assertEqual(start['need_task'], start['chapter']['task_finish'])
                self.assertEqual(start['task'], start['chapter']['task_start'])
                self.assertEqual((start['task'], start['post_task']), (15229, [15251]))
                self.assertEqual((start['open_level'], start['chapter_no']), (1, 1))
                for field in ('ID', 'state', 'current_task_id', 'tasks_finish_map',
                              'school_no', 'pre_task', 'unlocked'):
                    self.assertNotIn(field, start)
        for key in ('cloakroom', 'master', 'email'):
            with self.assertRaises(TableError):
                self.lookup.start(key)

    def test_start_guide_uses_the_trap_without_substituting_a_navigation_target(self):
        result = self.lookup.start('bag')
        guide, trap, scene = result['guide'], result['trap'], result['scene']
        task = self.tw.get('tasks', 15229)
        for field in ('task_target_str', 'trap_name', 'task_name', 'defined_show_type'):
            self.assertEqual(guide[field], task[field])
        self.assertEqual(guide['animation_no'], [15226])
        self.assertEqual((guide['trap_space_no'], guide['target_trap']), (74, 7))
        self.assertEqual((guide['trap_type'], guide['trap_state'], guide['trap_necessary']),
                         (2, 1, 1))
        self.assertEqual((scene['space_no'], scene['map_no']), (74, 78))
        self.assertEqual(scene['entrance'], list(self.tw.get('scene_info', 74)['entrance']))
        self.assertEqual((trap['serial_id'], trap['type'], trap['is_loaded']), (7, 0, 1))
        self.assertEqual(trap['position'], list(self.tw.get('spaces.s74.trap', 7)['position']))
        self.assertNotEqual(trap['position'], scene['entrance'])
        nav = self.tw.get('spaces.s74.navipoint', 7)
        self.assertNotEqual(trap['position'], list(nav['position']))
        self.assertIn('target_position', self.tw.get('tasks', 50591))
        self.assertNotIn('target_position', guide)
        self.assertIn('target_position', result['gaps']['absent_target_fields'])

    def test_start_distinguishes_task_battle_position_and_static_locations(self):
        result = self.lookup.start('dress')
        battle = result['battle']
        links = {v['npc']: v for v in result['npcs']}
        self.assertEqual(battle['battle_npcs_no'], [15908])
        self.assertEqual(result['create_local_npc'], [93668, 93669])
        self.assertEqual(set(links), {15908, 93668, 93669})
        for npc, serial in ((15908, 66), (93668, 88), (93669, 89)):
            raw = self.tw.get('spaces.s74.npc', serial)
            point, = links[npc]['points']
            self.assertEqual((point['scene'], point['serial_id']), (74, serial))
            self.assertEqual((links[npc]['npc'], point['position']),
                             (raw['npc_no'], list(raw['position'])))
            self.assertEqual(links[npc]['model_id'], self.tw.get('npcs_show', npc)['model_id'])
        pos, = self.tw.get('tasks', 15229)['battle_npcs_pos']
        self.assertEqual(battle['battle_npcs_pos'], [list(pos)])
        self.assertNotEqual(battle['battle_npcs_pos'][0], links[15908]['points'][0]['position'])
        battle['battle_npcs_pos'][0].clear()
        self.assertEqual(self.lookup.start('bag')['battle']['battle_npcs_pos'], [list(pos)])

    def test_start_lists_both_branches_and_does_not_assign_school_ten(self):
        start = self.lookup.start('bag')
        branches = {b['task']: b for b in start['branches']}
        self.assertEqual(branches[15252]['from_tasks'], [50591])
        self.assertEqual(branches[15236]['from_tasks'], [15235])
        schools = dict(start['schools'])
        for join, branch in branches.items():
            for key in branch['pre_task']:
                row = self.tw.get('tasks', key)
                self.assertEqual(branch['from_tasks'], list(row['pre_task']))
                self.assertEqual([join], list(row['post_task']))
                self.assertEqual(schools[key], list(row['school_no']))
        self.assertEqual(start['gaps']['schools_not_listed'], [[15236, [10]], [15252, [10]]])
        self.assertEqual(start['gaps']['chain']['no_pre_task_num'], [15236, 15252])
        self.assertIn('initial_state', start['gaps']['unverified'])

    def test_missing_or_mismatched_trap_never_becomes_a_different_point(self):
        table = 'spaces.s74.trap'
        partial = dict(self.tw.rows[table])
        del partial[7]
        result = Opening(TwData(ChainMap({table: partial}, self.tw.rows))).start('bag')
        self.assertIsNone(result['trap'])
        self.assertEqual(result['gaps']['missing_start_trap'], [74, 7])
        self.assertEqual(result['gaps']['chain']['missing_traps'], [[74, 7]])
        partial[7] = self.tw.get(table, 8)
        with self.assertRaisesRegex(TableError, 'invalid_trap'):
            Opening(TwData(ChainMap({table: partial}, self.tw.rows))).start('dress')

    def test_prologue_reverse_graph_has_no_implied_school_choice(self):
        graph = self.lookup.chain(15250)
        self.assertEqual(json.loads(json.dumps(graph)), graph)
        self.assertEqual(graph['chapter'], self.lookup.button('bag')['chapter'])
        self.assertEqual(graph['pre_task'], [15248])
        self.assertEqual((graph['task_count'], graph['edge_count']), (42, 57))
        self.assertEqual(graph['roots'], [15229])
        self.assertEqual(len({tuple(edge) for edge in graph['edges']}), 57)
        tasks = {n for edge in graph['edges'] for n in edge}
        self.assertTrue(tasks.isdisjoint(graph['post_task']))
        for parent, child in graph['edges']:
            self.assertIn(parent, self.tw.get('tasks', child)['pre_task'])
            self.assertIn(child, self.tw.get('tasks', parent)['post_task'])
        schools = dict(graph['schools'])
        self.assertEqual([b['task'] for b in graph['branches']], [15236, 15252])
        for branch in graph['branches']:
            self.assertNotIn('pre_task_num', branch)
            self.assertEqual([schools[k] for k in branch['pre_task']], [[n] for n in range(1, 10)])
        post_schools = sorted(schools[k] for k in graph['post_task'])
        self.assertEqual(post_schools, [[n] for n in range(1, 11)])
        self.assertEqual(graph['gaps']['no_pre_task_num'], [15236, 15252])
        self.assertEqual(self.lookup.chain(2464)['pre_task_num'], 1)

    def test_direct_entities_are_distinct_from_all_predecessors_and_static_points(self):
        graph = self.lookup.chain(15250)
        self.assertEqual(graph['target_npcs'], {'task_create_npcs': [3248, 3249]})
        self.assertEqual(graph['npc_count'], 21)
        local = [point for point in graph['npc_points'] if point[1] == 74]
        self.assertEqual(len(local), 12)
        self.assertIn([15147, 74, 63], local)
        # P9 also locks the reuses in scenes 28 and 21012.
        other = [point for point in graph['npc_points'] if point[1] != 74]
        self.assertCountEqual(other, [
            [3247, 10, 121], [3248, 10, 122], [3249, 10, 123],
            [3247, 6000, 123], [3248, 6000, 124], [3249, 6000, 125],
            [3247, 6001, 123], [3248, 6001, 124], [3249, 6001, 125],
            [3247, 21012, 121], [3248, 21012, 122], [3249, 21012, 123],
            [60136, 28, 570], [60180, 28, 571], [60184, 28, 572],
        ])
        for npc, scene, serial in other:
            self.assertEqual(self.tw.get(f'spaces.s{scene}.npc', serial)['npc_no'], npc)
        direct = self.lookup.chain(15240)['target_npcs']
        self.assertEqual(direct['create_local_npc'], [15146, 15147])
        self.assertEqual(graph['npcs']['battle_npcs_no'], [15908, 96005])
        self.assertEqual(graph['gaps']['no_npc_model'], [515101])
        self.assertEqual(graph['gaps']['no_static_point'], [
            515099, 515100, 515101])
        self.assertNotIn('missing_post_task', graph['gaps'])
        self.assertNotIn('missing_tasks', graph['gaps'])
        self.assertNotIn('missing_traps', graph['gaps'])
        self.assertEqual(graph['traps'], [[74, n] for n in (7, 8, 9, 11, 12, 14, 18, 19)])
        self.assertEqual(len(graph['monsters']), 14)
        for monster in graph['monsters']:
            for table in ('monsters', 'monsters_show'):
                self.assertEqual(self.tw.get(table, monster)['No'], monster)

    def test_real_cycle_and_missing_references_are_reported_verbatim(self):
        loop = self.lookup.chain(14842)
        self.assertEqual(loop['task_count'], 1)
        self.assertEqual(loop['gaps']['cycle_example'], [14842, 14842])
        incomplete = self.lookup.chain(14244)
        self.assertEqual(incomplete['gaps']['missing_tasks'], [1424114242])
        self.assertIn([1424114242, 14244], incomplete['edges'])
        self.assertIn([14240, 14243], incomplete['gaps']['missing_post_task'])
        self.assertNotIn(1424114242, incomplete['roots'])

    def test_results_cannot_mutate_the_source_or_a_later_query(self):
        graph = self.lookup.chain(15250)
        graph['pre_task'].clear()
        graph['target_npcs']['task_create_npcs'].clear()
        self.assertEqual(self.tw.get('tasks', 15250)['pre_task'], (15248,))
        self.assertEqual(self.lookup.chain(15250)['target_npcs']['task_create_npcs'], [3248, 3249])
        self.lookup.button('fenxi')['start_time'].clear()
        self.assertTrue(self.lookup.button('fenxi')['start_time'])

    def test_invalid_lookup_and_mismatched_indexes_fail_closed(self):
        self.assertIn('email', self.tw.rows['unlock_buttons'])
        for value in ('email', '', True, 40):
            with self.assertRaises(TableError):
                self.lookup.button(value)
        for value in (True, 15250.0, '15250', 1424114242):
            with self.assertRaises(TableError):
                self.lookup.chain(value)
        table = 'gameplay_opening_rule'
        swapped = ChainMap({40: self.tw.get(table, 39)}, self.tw.rows[table])
        lookup = Opening(TwData(ChainMap({table: swapped}, self.tw.rows)))
        with self.assertRaisesRegex(TableError, 'index_mismatch'):
            lookup.button('bag')
