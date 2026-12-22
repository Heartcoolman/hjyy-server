from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from scripts.script_report import main, summarize


class ScriptReports(unittest.TestCase):
    def test_container_types_are_separate_from_exception_text(self):
        report = summarize([
            '1700000000 TypeError hexm/client/task_manager.py:create_my_branch_tasks:1383+438 '
            'NoneType tasks_data=Tasks tasks_finish_map=FinishTasks',
            '1700000001 TypeError hexm/client/task_service.py:check_task_finished:1828 '
            'int not iterable tasks_data=Tasks tasks_finish_map=FinishTasks jingmai_data=JingMaiBag',
            '1700000002 call hexm/client/task_service.py:check_task_finished',
        ])
        self.assertEqual(report['trace_exceptions'], 2)
        self.assertEqual(report['trace_sites'], {
            'create_my_branch_tasks:1383': 1, 'check_task_finished:1828': 1})
        self.assertEqual(report['observed_fields'], {
            'tasks_data': ['Tasks'], 'tasks_finish_map': ['FinishTasks'],
            'jingmai_data': ['JingMaiBag']})
        self.assertEqual(report['dump_markers'], 0)

    def test_adjacent_markers_keep_duplicates_and_order(self):
        stamps = ['12-21 23:59:59.990', '12-22 00:00:00.040', '12-22 00:00:00.040',
                  '12-22 00:00:00.091', '12-22 00:00:00.042', '99-45 13:00:00.000']
        report = summarize(stamp + ' Messiah Dump:' for stamp in stamps)
        self.assertEqual(report['dump_markers'], 5)
        self.assertEqual(report['burst_sizes'], [3, 1, 1])
        self.assertEqual(report['trace_exceptions'], 0)

    def test_new_year_midnight_preserves_burst_then_clock_reset_starts_another(self):
        stamps = ['12-31 23:59:59.995', '01-01 00:00:00.010',
                  '01-01 00:00:00.035', '01-01 00:00:00.015']
        report = summarize(stamp + ' Messiah Dump:' for stamp in stamps)
        self.assertEqual(report['dump_markers'], 4)
        self.assertEqual(report['burst_sizes'], [3, 1])

    def test_rotated_logs_are_not_combined_or_auto_discovered(self):
        with tempfile.TemporaryDirectory() as tmp:
            current = Path(tmp) / 'sample.log'
            previous = Path(tmp) / 'sample.log.1'
            overlap = '12-22 00:00:00.005 Messiah Dump:\n'
            previous.write_text('12-21 23:59:59.990 Messiah Dump:\n' + overlap)
            current.write_text(overlap)
            for paths, expected in [([current], [[1]]), ([previous, current], [[2], [1]])]:
                out = io.StringIO()
                with redirect_stdout(out):
                    main([str(p) for p in paths])
                self.assertEqual([r['burst_sizes'] for r in json.loads(out.getvalue())], expected)

    def test_unknown_strings_and_raw_payloads_never_appear(self):
        report = summarize([
            '1700000000 PrivateError hexm/client/PrivateModule.py:PrivateFunc:16 '
            'tasks_data=PrivateName token=SecretMessage',
            '1700000001 AttributeError hexm/client/anim.py:apply_synced_graph_params:770 '
            'PrivateName tasks_data=dict tasks_data=Tasks',
            '12-22 00:00:00.012 Messiah Dump: SecretMessage',
            'extra text 12-22 00:00:00.012 Messiah Dump:',
        ])
        self.assertEqual(report['observed_fields']['tasks_data'], ['Tasks', 'dict', 'other'])
        self.assertEqual(report['exception_types'], {'AttributeError': 1, 'other': 1})
        self.assertEqual(report['trace_sites'], {'apply_synced_graph_params:770': 1, 'other': 1})
        self.assertEqual(report['dump_markers'], 1)
        for raw in ('Private', 'SecretMessage', '1700000000', '12-22', 'hexm/'):
            self.assertNotIn(raw, json.dumps(report))

    def test_cli_keeps_files_separate_and_never_prints_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'SecretName-errors.txt'
            path.write_text('12-22 00:00:00.012 Messiah Dump:\n')
            out = io.StringIO()
            with redirect_stdout(out):
                main([str(path), str(path)])
            self.assertEqual([r['dump_markers'] for r in json.loads(out.getvalue())], [1, 1])
            self.assertNotIn('SecretName', out.getvalue())
            err = io.StringIO()
            with self.assertRaises(SystemExit), redirect_stderr(err):
                main([str(path.with_suffix('.bin'))])
            self.assertNotIn('SecretName', err.getvalue())
