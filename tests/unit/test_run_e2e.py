"""Exercise the real runner, including its isolated child interpreters."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import run_e2e


class Runner(unittest.TestCase):
    def test_discovery_and_priority(self):
        path = 'tests/integration/test_dungeon_playable_all15.py'
        cases = list(run_e2e.case_ids(run_e2e.discover([path])))
        self.assertEqual(len(cases), 15)
        journey = 'tests.integration.test_pure_solo_journey.Journey.test_route'
        ordered = sorted([journey, *cases], key=run_e2e.priority)
        self.assertEqual([case.rsplit('.', 1)[-1] for case in ordered[:3]],
                         ['test_2126', 'test_2127', 'test_route'])
        self.assertEqual(list(run_e2e.case_ids(run_e2e.discover([cases[0], cases[1]]))), cases[:2])

    def test_worker_isolation_and_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'runner_cases.py').write_text('''
import os, sys, unittest
from pathlib import Path
import time

class Probe(unittest.TestCase):
    def check(self, mine, other):
        self.assertTrue(sys.dont_write_bytecode)
        with self.assertRaises(PermissionError):
            sys.audit('socket.getaddrinfo', 'invalid')
        Path(mine).write_text(str(os.getpid()))
        deadline = time.monotonic() + 5
        while not Path(other).exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(Path(other).exists())

    def test_a(self): self.check('a', 'b')
    def test_b(self): self.check('b', 'a')
    def test_skip(self): self.skipTest('fixture')
    def test_fail(self): self.fail('expected failure')
    def test_error(self): raise ValueError('expected error')
''')
            def launch(*targets):
                return subprocess.run([sys.executable, '-B', str(run_e2e.SCRIPT), '-j', '2', *targets],
                                      cwd=tmp, env=dict(os.environ, PYTHONPATH=tmp), timeout=20,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

            result = launch(*(f'runner_cases.Probe.test_{suffix}' for suffix in ('a', 'b', 'skip')))
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn('Total=3 passed=2 failed=0 errors=0 skipped=1', result.stdout)
            self.assertNotEqual(Path(tmp, 'a').read_text(), Path(tmp, 'b').read_text())
            result = launch('runner_cases.Probe.test_fail', 'runner_cases.Probe.test_error')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Total=2 passed=0 failed=1 errors=1 skipped=0', result.stdout)
