"""Check the supplied standard Python 2.7 files without executing them or making fixtures."""
import json
import os
import unittest

# This offline audit reads original bytecode, never shipped in a server checkout.
_AUDIT = os.environ.get('HJYY_BYTECODE_TESTS') == '1'
if _AUDIT:
    from scripts import inspect_tw_properties as inventory


ENTITIES = 'hexm/client/net/entities/'


@unittest.skipUnless(_AUDIT, 'Requires an optional private bytecode archive (HJYY_BYTECODE_TESTS=1)')
class PropertyInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = inventory.inventory()
        cls.summary = cls.data['summary']
        cls.modules = cls.data['modules']

    def test_index_has_all_definition_paths_and_distinct_counts(self):
        expected = {p for p in inventory.module_paths() if p.startswith(inventory.PROPERTIES)}
        self.assertEqual(self.summary['indexed_modules'], 62405)
        self.assertEqual(self.summary['indexed_property_modules'], 642)
        self.assertEqual(set(self.data['property_modules']), expected)
        self.assertEqual(self.data['property_groups']['avatar']['indexed'], 412)
        self.assertEqual(self.data['property_groups']['other_avatar']['indexed'], 101)
        self.assertEqual(sum(v['indexed'] for v in self.data['property_groups'].values()), 642)
        hits = sum(self.modules.get(p, {}).get('status') == 'parsed' for p in expected)
        self.assertEqual(self.summary['parsed_property_modules'], hits)
        self.assertEqual(self.summary['missing_property_bodies'],
                         len(expected - self.modules.keys()))

    def test_current_export_has_separate_input_and_parsed_totals(self):
        self.assertEqual(self.data['build'], '63.1.1.79')
        self.assertEqual(self.data['status'], 'server-only draft')
        self.assertEqual(self.summary['matched_files'], len(self.modules))
        self.assertEqual(self.summary['parsed_modules'] + self.summary['excluded_modules'],
                         self.summary['matched_files'])
        self.assertGreaterEqual(self.summary['matched_files'], 34)
        self.assertGreaterEqual(self.summary['parsed_modules'], 32)
        if self.summary['matched_files'] == 34:
            self.assertEqual(self.summary['objects'], {
                'method': 763, 'function': 155, 'class': 58, 'lambda': 48, 'expression': 15,
            })
            self.assertEqual(self.summary['parsed_property_modules'], 0)
            self.assertEqual(self.summary['property_declarations'], 0)
            self.assertEqual(self.summary['external_declarations'], 4)
            self.assertEqual(self.summary['references'], 171)

    def test_sources_with_inconsistent_nested_paths_are_excluded(self):
        for path, count in [('channel/client/login/login_sdk_sa.py', 10),
                            ('hexm/client/manager/serverlist_manager.py', 3)]:
            self.assertEqual(self.modules[path],
                             dict(status='source_mismatch', mismatched_objects=count))
            self.assertFalse(any(row['module'] == path for row in self.data['declarations']))
            self.assertFalse(any(row['module'] == path for row in self.data['consumers']))

    def test_wrong_module_and_filename_pair_is_rejected(self):
        fn = inventory.STANDARD / 'hexm__client__net__entities__avatar.pyc'
        with self.assertRaises(ValueError):
            inventory.inspect_body(fn, ENTITIES + 'player_avatar.py', set(inventory.TOPICS))
        self.assertEqual(inventory._flat_name('engine/Lib/bson/__init__.py'),
                         'engine__Lib__bson____init__.pyc')

    def test_class_body_declarations_do_not_export_defaults(self):
        declarations = self.modules['engine/client/ClientEntity.py']['declarations']
        self.assertEqual([(d['scope'], d['line'], d['name'], d['nargs']) for d in declarations],
                         [('ClientAreaEntity', 114, '_spaceid_', 3),
                          ('AvatarEntity', 211, 'hostnum', 3),
                          ('AvatarEntity', 212, 'crossservering', 3)])
        npc, = self.modules[ENTITIES + 'npc.py']['declarations']
        self.assertEqual((npc['scope'], npc['line'], npc['name'], npc['nargs']),
                         ('Npc', 17, 'No', 2))
        for d in self.data['declarations']:
            self.assertEqual(set(d), {'module', 'scope', 'name', 'line', 'offset', 'nargs'})

    def test_function_import_and_lowercase_property_are_not_declarations(self):
        engine = self.modules['engine/common/classutils.py']
        self.assertIn(dict(name='Property', line=346, kind='function'), engine['objects'])
        self.assertEqual(engine['declarations'], [])
        self.assertEqual(self.modules[ENTITIES + 'avatar.py']['declarations'], [])
        self.assertEqual(self.modules['engine/Lib/bson/objectid.py']['declarations'], [])

    def test_group_consumers_are_distinct_from_fields(self):
        for filename, line, group in [('avatar.py', 48, 'avatar'), ('npc.py', 14, 'npc'),
                                      ('player_avatar.py', 24, 'avatar')]:
            module = self.modules[ENTITIES + filename]
            call, = module['group_calls']
            self.assertEqual((call['line'], call['group']), (line, group))
            self.assertIn(dict(module=ENTITIES + filename, **call), self.data['consumers'])
            self.assertNotIn(group, [d['name'] for d in module['declarations']])

    def test_clear_list_constant_is_only_a_reference(self):
        player = self.modules[ENTITIES + 'player_avatar.py']
        scope = 'PlayerAvatar.call_client_clear_tiaoping_property'
        self.assertIn(dict(name=scope, line=221, kind='method'), player['objects'])
        ref, = [r for r in player['references'] if r['name'] == 'equip_views']
        self.assertEqual((ref['scope'], ref['op'], ref['method'], ref['line'], ref['offset']),
                         (scope, 'LOAD_CONST', 'append', 226, 33))
        target = self.data['topics']['equip_views']
        self.assertIn(dict(module=ENTITIES + 'player_avatar.py', **ref), target['references'])
        self.assertEqual(len(target['definition_paths']), 4)
        self.assertEqual(player['declarations'], [])

    def test_topics_do_not_promote_paths_to_calls(self):
        for name, topic in self.data['topics'].items():
            self.assertTrue(topic['definition_paths'])
            self.assertNotIn('not_indexed', topic['candidate_paths'].values())
            for p, status in {**topic['definition_paths'], **topic['candidate_paths']}.items():
                if p not in self.modules:
                    self.assertEqual(status, 'missing_body')
                    self.assertNotIn(p, [c['module'] for c in self.data['consumers']])
            if self.summary['matched_files'] == 34:
                self.assertEqual(topic['declarations'], [])
                if name != 'equip_views':
                    self.assertEqual(topic['references'], [])

    def test_result_is_deterministic_and_plain_json(self):
        self.assertEqual(json.loads(json.dumps(self.data, allow_nan=False)), inventory.inventory())
