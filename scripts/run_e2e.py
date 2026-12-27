"""Run local loopback tests from any working directory."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
# Keep worker outcomes distinct from unexpected interpreter exits (usually 1).
FAILED, SKIPPED = 10, 11


def only_loopback(event, args):
    if event in {'socket.connect', 'socket.bind', 'socket.sendto'}:
        address = args[1]
        if not isinstance(address, tuple) or address[0] != '127.0.0.1':
            raise PermissionError('E2E only permits IPv4 loopback')
    if event == 'socket.getaddrinfo' and args[0] != '127.0.0.1':
        raise PermissionError('E2E does not need DNS')


def discover(targets, all_tests=False):
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite()
    for target in targets or ['tests' if all_tests else 'tests/e2e']:
        path = Path(target)
        if not path.exists():
            path = ROOT / path
        if path.is_dir():
            suite.addTests(loader.discover(str(path.resolve()), top_level_dir=str(ROOT)))
        else:
            if path.is_file():
                target = '.'.join(path.resolve().relative_to(ROOT).with_suffix('').parts)
            suite.addTests(loader.loadTestsFromName(target))
    return suite


def case_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from case_ids(test)
        else:
            yield test.id()


def priority(case):
    for index, name in enumerate(('test_2126', 'test_2127', 'test_pure_solo_journey')):
        if name in case.split('.'):
            return index
    return 3


def worker(case):
    suite = unittest.defaultTestLoader.loadTestsFromName(case)
    if suite.countTestCases() != 1:
        print(f'Expected exactly one test for {case}', file=sys.stderr)
        return 1
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.errors:
        return 1
    if not result.wasSuccessful():
        return FAILED
    return SKIPPED if result.skipped else 0


def run_case(case):
    start = time.perf_counter()
    try:
        proc = subprocess.run([sys.executable, '-B', str(SCRIPT), '--worker', case],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              errors='replace')
    except OSError as exc:
        return 'ERROR', time.perf_counter() - start, str(exc)
    status = {0: 'PASS', FAILED: 'FAIL', SKIPPED: 'SKIP'}.get(proc.returncode, 'ERROR')
    output = proc.stdout
    if status == 'ERROR':
        output += f'Worker exited with code {proc.returncode}\n'
    return status, time.perf_counter() - start, output


def parallel(suite, jobs, start):
    # Discovery errors have synthetic IDs that cannot be reloaded by name.
    if unittest.defaultTestLoader.errors:
        print(*unittest.defaultTestLoader.errors, sep='\n', file=sys.stderr)
        return 1
    cases = sorted(dict.fromkeys(case_ids(suite)), key=priority)
    print(f'Running {len(cases)} tests with {jobs} workers', flush=True)
    totals = Counter()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = {pool.submit(run_case, case): case for case in cases}
        for index, future in enumerate(as_completed(pending), 1):
            status, elapsed, output = future.result()
            totals[status] += 1
            # Keep each test's diagnostics, including its stdout, together.
            print(output.rstrip())
            print(f'[{index}/{len(cases)}] {status} {pending[future]} {elapsed:.3f}s', flush=True)
    print(f"Total={len(cases)} passed={totals['PASS']} failed={totals['FAIL']} "
          f"errors={totals['ERROR']} skipped={totals['SKIP']} wall={time.perf_counter() - start:.3f}s")
    return int(bool(totals['FAIL'] or totals['ERROR']))


def main():
    start = time.perf_counter()
    parser = argparse.ArgumentParser(description='运行本地环回测试')
    parser.add_argument('--all', action='store_true', help='未指定目标时同时运行单元和集成测试')
    parser.add_argument('-j', '--jobs', type=int, default=1, help='并发子进程数，默认单进程')
    parser.add_argument('targets', nargs='*', help='测试文件、目录、模块或用例名')
    parser.add_argument('--worker', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('--jobs 必须是正整数')
    if args.worker:
        return worker(args.worker)
    suite = discover(args.targets, args.all)
    if not suite.countTestCases():
        raise SystemExit('No tests discovered')
    if args.jobs > 1:
        return parallel(suite, args.jobs, start)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.addaudithook(only_loopback)
    sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
    raise SystemExit(main())
