"""Verify the complete user-supplied diagnostic export, never a text excerpt."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.rpc_index import calculate_rpc_index
from scripts import build_rpc_catalog as tool
from scripts.verify_tw_rpc import summarize, verify


FULL = tool.EXPORT / 'rpc_catalog_full.json'
COMPAT = tool.EXPORT / 'rpc_names_compat.json'


def edited(*paths):
    """Substitute only the requested damaged documents in memory."""
    changes = dict(paths)
    read_text = Path.read_text

    def read(path, *args, **kwargs):
        if path in changes:
            return json.dumps(changes[path])
        return read_text(path, *args, **kwargs)

    return patch.object(Path, 'read_text', read)


class RpcCatalog(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_complete_export_and_installed_list_agree_without_registering_methods(self):
        before = Registry().current.by_index
        result = tool.catalog(check=tool.INSTALLED)
        self.assertEqual(result, json.loads(COMPAT.read_text()))
        self.assertEqual(result, json.loads(tool.INSTALLED.read_text()))
        self.assertEqual(len(result['names']), 6787)
        names = load_rpc_names(COMPAT)
        self.assertEqual(Registry(names).current.by_index, before)
        self.assertEqual(names[355002958], 'rpc_jump_state_change')
        self.assertEqual(names[949056428], 'chat_rpc_receive_chat_message')
        self.assertNotIn(949056428, before)

    def test_complete_pair_is_required_and_other_files_are_never_scanned(self):
        opened = []
        original = Path.open

        def record(path, *args, **kwargs):
            opened.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, 'open', record):
            tool.catalog()
        self.assertCountEqual(opened, [FULL, COMPAT])
        for path in (FULL, self.root):
            with self.assertRaises(ValueError):
                tool.catalog(path)
        (self.root / FULL.name).symlink_to(FULL)
        (self.root / COMPAT.name).symlink_to(COMPAT)
        with self.assertRaises(ValueError):
            tool.catalog(self.root)

    def test_mismatched_evidence_and_a_missing_compat_entry_are_rejected(self):
        full, compat = json.loads(FULL.read_text()), json.loads(COMPAT.read_text())
        full['by_name']['chat_rpc_receive_chat_message']['s2c_decls'].clear()
        compat['names'].remove('rpc_jump_state_change')
        for damaged in ((FULL, full), (COMPAT, compat)):
            with self.subTest(file=damaged[0].name), edited(damaged), self.assertRaises(ValueError):
                tool.catalog()

    def test_even_a_consistent_subset_cannot_replace_the_complete_export(self):
        full, compat = json.loads(FULL.read_text()), json.loads(COMPAT.read_text())
        name, row = next((name, row) for name, row in full['by_name'].items()
                         if row['directions'] == ['S2C']
                         and str(row['index']) not in full['emulator_unknown_check'])
        del full['by_name'][name], full['by_index'][str(row['index'])]
        full['stats']['total_unique_rpc_names'] -= 1
        full['stats']['s2c_only'] -= 1
        full['stats']['total_s2c_decls'] -= len(row['s2c_decls'])
        compat['names'].remove(name)
        partial = tool.RpcCatalog.from_document(full)
        self.assertIsNone(partial.callback_candidate(1189085090))
        with edited((FULL, full), (COMPAT, compat)):
            with self.assertRaisesRegex(ValueError, 'Incomplete TW RPC export'):
                tool.catalog()

    def test_sampled_indices_exclude_payloads_guesses_and_bad_records(self):
        path = self.root / 'sample.jsonl'
        names = load_rpc_names(COMPAT)
        index = next(i for i, name in names.items() if name == 'start_local_move')
        rows = [('entity', index), ('entity', index), ('game', index), ('entity', True),
                ('entity', str(index)), ('entity', 1 << 31), ('entity', -1)]
        path.write_text(''.join(json.dumps(dict(channel=c, rpc_index=i, rpc_name='time_sync',
                                                arguments=['ignored'])) + '\n'
                                for c, i in rows) + 'null\n{"channel":')
        self.assertEqual(list(tool._indices(path)), [index, index])
        link = self.root / 'link.jsonl'
        link.symlink_to(path)
        with self.assertRaises(ValueError):
            list(tool._indices(link))

    def test_cli_round_trip_is_exact_and_does_not_overwrite(self):
        output = self.root / 'generated.json'
        with redirect_stdout(StringIO()) as status:
            tool.main(['--output', str(output)])
        self.assertEqual(json.loads(status.getvalue())['action'], 'created')
        self.assertEqual(output.read_bytes(), COMPAT.read_bytes())
        with redirect_stdout(StringIO()) as stdout:
            tool.main(['--stdout'])
        self.assertEqual(stdout.getvalue(), output.read_text())
        with redirect_stdout(StringIO()) as status:
            tool.main(['--check', str(output)])
        self.assertEqual(json.loads(status.getvalue())['action'], 'checked')
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            tool.main(['--output', str(output)])
        self.assertEqual(output.read_bytes(), COMPAT.read_bytes())

    def test_failed_validation_writes_nothing_and_reports_no_path(self):
        output = self.root / 'generated.json'
        compat = json.loads(COMPAT.read_text())
        compat['names'].pop()
        with edited((COMPAT, compat)), redirect_stderr(StringIO()) as err, \
                redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit):
            tool.main(['--output', str(output)])
        self.assertFalse(output.exists())
        self.assertEqual(out.getvalue(), '')
        self.assertNotIn(str(self.root), err.getvalue())


class CallbackDiagnostics(unittest.TestCase):
    # The four unresolved entity indices observed in the first catalog-server sample.
    observed = {
        1189085090: ('rpc_set_food_blood_back', 11),
        593932299: ('rpc_set_food_magic_back', 15),
        1859001287: ('rpc_set_drug_blood_back', 19),
        419142673: ('rpc_set_drug_magic_back', 23),
    }

    @classmethod
    def setUpClass(cls):
        cls.catalog = tool.RpcCatalog.load(FULL, compat=COMPAT)

    def test_unverified_hints_point_to_real_callback_declarations_only(self):
        installed = load_rpc_names(tool.INSTALLED)
        routes = Registry(installed).current.by_index
        for index, (callback, line) in self.observed.items():
            method = self.catalog.get(callback)
            self.assertEqual(method.directions, ('S2C',))
            decl, = method.s2c_decls
            self.assertEqual((decl.arg_names, decl.arg_types), (('action', 'errcode'),
                                                                ('Int', 'Int')))
            hint = self.catalog.callback_candidate(index)
            self.assertEqual((hint['index'], hint['status']), (index, 'unverified'))
            self.assertEqual(hint['candidate_name'], callback.removesuffix('_back'))
            self.assertEqual(calculate_rpc_index(hint['candidate_name']), index)
            self.assertEqual(hint['callback'], dict(
                name=callback, index=method.index, lineno=line, class_name='PlayerAvatarMember',
                module='hexm/client/net/entities/avatar_members/imp_player_setting.py'))
            self.assertIsNone(self.catalog.get(index))
            self.assertIsNone(self.catalog.get(hint['candidate_name']))
            self.assertIsNone(self.catalog.describe(index))
            self.assertNotIn(index, installed)
            # The catalog still supplies no route. A separate reviewed UI
            # and getattr chain now authorizes the catalog-only registration.
            self.assertEqual(routes[index], hint['candidate_name'])
            hint['callback'].clear()
            self.assertEqual(self.catalog.callback_candidate(index)['callback']['name'], callback)
        self.catalog.verify_names(installed)
        self.assertEqual(Registry(installed).current.by_index, routes)

    def test_exact_names_bad_keys_and_multi_declaration_callbacks_have_no_hint(self):
        direct = self.catalog.get('abandon_task')
        self.assertIsNotNone(self.catalog.get('abandon_task_back'))
        for key in (direct.index, True, '1189085090', 1189085090.0, -1, 2**31):
            self.assertIsNone(self.catalog.callback_candidate(key))
        for name in ('rpc_guild_dec_guild_money_back', 'rpc_trial_single_back'):
            self.assertEqual(len(self.catalog.get(name).s2c_decls), 2)
            index = calculate_rpc_index(name.removesuffix('_back'))
            self.assertIsNone(self.catalog.get(index))
            self.assertIsNone(self.catalog.callback_candidate(index))

    def test_coverage_keeps_unverified_indices_unresolved(self):
        # Keep only counts from the sample. This does not depend on a growing live log.
        samples = Counter({i: 5 for i in self.observed})
        part = summarize(self.catalog, samples, set())
        self.assertEqual((part['records'], part['unique'], part['resolved']), (20, 4, 0))
        self.assertEqual(part['unresolved'], sorted(self.observed))
        self.assertEqual(part['remaining_unresolved'], part['unresolved'])
        self.assertEqual(part['verified_indirect'], [])
        hints = part['callback_candidates']
        self.assertEqual([h['index'] for h in hints], part['unresolved'])
        self.assertTrue(all(h['records'] == 5 and h['status'] == 'unverified' for h in hints))
        baseline = Counter(self.catalog.observed)
        prior = summarize(self.catalog, baseline, self.catalog.observed.keys())
        self.assertEqual((prior['resolved'], prior['callback_candidates']), (63, []))
        both = summarize(self.catalog, baseline + samples, self.catalog.observed.keys())
        self.assertEqual((both['unique'], both['resolved']), (67, 63))
        self.assertEqual(both['callback_candidates'], hints)
        self.assertEqual(both['unresolved'], part['unresolved'])

    def test_registered_dispatch_only_explains_corroborated_indices(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / 'm1g-server/logs/unknown_rpc.jsonl'
            journal.parent.mkdir(parents=True)
            samples = [*self.catalog.observed, *self.observed]
            journal.write_text(''.join(json.dumps(dict(channel='entity', rpc_index=i)) + '\n'
                                       for i in samples))
            # Removing all callback hints cannot change the independent UI evidence.
            with patch.object(tool.RpcCatalog, 'callback_candidate', return_value=None):
                report = verify(tool.EXPORT, Path(tmp), tool.INSTALLED)
            self.assertTrue(report['ok'])
            self.assertFalse(report['catalog_only_ok'])
            self.assertEqual(report['installed_names'], 6787)
            checked = report['coverage']['all']
            self.assertEqual(checked['callback_candidates'], [])
            self.assertEqual(checked['unresolved'], sorted(self.observed))
            self.assertEqual((checked['resolved'], checked['resolved_with_indirect']), (63, 67))
            self.assertEqual(checked['remaining_unresolved'], [])
            for entry in checked['verified_indirect']:
                self.assertEqual(calculate_rpc_index(entry['name']), entry['index'])
            with journal.open('a') as output:
                print(json.dumps(dict(channel='entity', rpc_index=42)), file=output)
            report = verify(tool.EXPORT, Path(tmp), tool.INSTALLED)
            self.assertFalse(report['ok'])
            self.assertEqual(report['coverage']['all']['remaining_unresolved'], [42])
