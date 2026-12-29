"""Run local loopback tests from any working directory (server-only draft)."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
SLOW_MODULES = frozenset({
    'tests.integration.test_dungeon_branches',
    'tests.integration.test_dungeon_playable_all15',
    'tests.integration.test_dungeon_coop',
    'tests.integration.test_dungeon_party_play',
    'tests.integration.test_pure_solo_journey',
})
# Keep worker outcomes distinct from unexpected interpreter exits (usually 1).
FAILED, SKIPPED = 10, 11
RESULT = '\nE2E_RESULT '


def only_loopback(event, args):
    if event in {'socket.connect', 'socket.bind', 'socket.sendto'}:
        address = args[1]
        if not isinstance(address, tuple) or address[0] != '127.0.0.1':
            raise PermissionError('E2E only permits IPv4 loopback')
    if event == 'socket.getaddrinfo' and args[0] != '127.0.0.1':
        raise PermissionError('E2E does not need DNS')


def iter_cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from iter_cases(test)
        else:
            yield test


def case_ids(suite):
    return (test.id() for test in iter_cases(suite))


def discover(targets, all_tests=False, slow=False):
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
    if not targets and not slow:
        print('默认跳过长实战模块：' + ', '.join(sorted(SLOW_MODULES)) +
              '。用 --all --slow 包含全部，或直接指定文件、模块或用例。', flush=True)
        suite = unittest.TestSuite(t for t in iter_cases(suite) if type(t).__module__ not in SLOW_MODULES)
    return suite


def priority(case):
    for index, name in enumerate(('test_2126', 'test_2127', 'test_pure_solo_journey',
                                  'test_dungeon_branches')):
        if name in case.split('.'):
            return index
    return 4


def group_cases(cases, jobs, granularity):
    # Keep the exact selection even for partial classes and overlapping targets.
    modules = {}
    cases = sorted(dict.fromkeys(cases), key=priority)
    for case in cases:
        modules.setdefault(case.rsplit('.', 2)[0], []).append(case)
    if granularity == 'case' or (granularity == 'auto' and len(modules) < jobs):
        return [[case] for case in cases]
    return list(modules.values())


class CaseResult(unittest.TextTestResult):
    def startTestRun(self):
        self.started = set()

    def startTest(self, test):
        self.started.add(test.id())
        super().startTest(test)


def run_suite(suite):
    cases = list(case_ids(suite))
    result = unittest.TextTestRunner(verbosity=2, resultclass=CaseResult).run(suite)
    # A method with several subtest failures or a teardown error counts once.
    outcomes = {case: 'PASS' if case in result.started else 'ERROR' for case in cases}
    for test in result.unexpectedSuccesses:
        outcomes[test.id()] = 'FAIL'
    for status, records in (('SKIP', result.skipped), ('FAIL', result.failures), ('ERROR', result.errors)):
        for test, _ in records:
            name = getattr(test, 'test_case', test).id()
            if name in outcomes:
                outcomes[name] = status
            else:
                # unittest reports fixture errors/skips as "setUpClass (module.Class)".
                prefix = name.partition(' (')[2].removesuffix(')') + '.'
                affected = [case for case in cases if case.startswith(prefix)]
                if not affected:
                    raise RuntimeError(f'Unexpected unittest result: {name}')
                for case in affected:
                    outcomes[case] = status
    return Counter(outcomes.values())


def exit_code(counts):
    if counts['ERROR']:
        return 1
    if counts['FAIL']:
        return FAILED
    return 0 if counts['PASS'] else SKIPPED


def worker(cases):
    suite = unittest.defaultTestLoader.loadTestsFromNames(cases)
    if list(case_ids(suite)) != cases:
        print(f'Could not reload tests: {cases}', file=sys.stderr)
        return 1
    counts = run_suite(suite)
    print(RESULT + json.dumps(counts), flush=True)
    return exit_code(counts)


def run_group(cases):
    start = time.perf_counter()
    output = ''
    try:
        proc = subprocess.run([sys.executable, '-B', str(SCRIPT), '--worker', *cases],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              errors='replace')
        output, marker, raw = proc.stdout.rpartition(RESULT)
        if not marker:
            output = proc.stdout
            raise ValueError(f'Worker exited with code {proc.returncode} without results')
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.keys() - {'PASS', 'FAIL', 'ERROR', 'SKIP'}
                or not all(type(n) is int and n > 0 for n in data.values())):
            raise ValueError(f'Invalid worker results: {raw}')
        counts = Counter(data)
        if sum(counts.values()) != len(cases) or proc.returncode != exit_code(counts):
            raise ValueError(f'Inconsistent worker results: {raw}, exit={proc.returncode}')
    except (OSError, ValueError) as exc:
        counts = Counter(ERROR=len(cases))
        output += f'\n{exc}\n'
    return counts, time.perf_counter() - start, output


def summary(counts):
    return (f"passed={counts['PASS']} failed={counts['FAIL']} "
            f"errors={counts['ERROR']} skipped={counts['SKIP']}")


def parallel(suite, jobs, granularity):
    groups = group_cases(case_ids(suite), jobs, granularity)
    print(f'Running {sum(map(len, groups))} tests with {jobs} workers in {len(groups)} groups', flush=True)
    totals = Counter()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = {pool.submit(run_group, group): group for group in groups}
        for index, future in enumerate(as_completed(pending), 1):
            counts, elapsed, output = future.result()
            totals.update(counts)
            group = pending[future]
            label = group[0] if len(group) == 1 else group[0].rsplit('.', 2)[0]
            status = {0: 'PASS', FAILED: 'FAIL', SKIPPED: 'SKIP', 1: 'ERROR'}[exit_code(counts)]
            print(output.rstrip())
            print(f'[{index}/{len(groups)}] {status} {label} {elapsed:.3f}s {summary(counts)}', flush=True)
    return totals


def main():
    start = time.perf_counter()
    parser = argparse.ArgumentParser(description='运行本地环回测试')
    parser.add_argument('--all', action='store_true', help='未指定目标时同时运行单元和集成测试')
    parser.add_argument('--slow', action='store_true', help='包含所选范围内的长实战模块')
    parser.add_argument('--granularity', choices=('auto', 'module', 'case'), default='auto',
                        help='按模块或用例并发，默认在模块数少于进程数时按用例并发')
    parser.add_argument('-j', '--jobs', type=int, default=1, help='并发子进程数，默认单进程')
    parser.add_argument('targets', nargs='*', help='测试文件、目录、模块或用例名')
    parser.add_argument('--worker', nargs='+', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('--jobs 必须是正整数')
    if args.worker:
        return worker(args.worker)
    suite = discover(args.targets, args.all, args.slow)
    if not suite.countTestCases():
        raise SystemExit('No tests discovered')
    if args.jobs > 1 or args.granularity != 'auto':
        # Discovery errors have synthetic IDs that cannot be reloaded by name.
        if unittest.defaultTestLoader.errors:
            print(*unittest.defaultTestLoader.errors, sep='\n', file=sys.stderr)
            return 1
        totals = parallel(suite, args.jobs, args.granularity)
    else:
        selected = {test.id(): test for test in iter_cases(suite)}
        totals = run_suite(unittest.TestSuite(selected.values()))
    print(f"Total={sum(totals.values())} {summary(totals)} wall={time.perf_counter() - start:.3f}s")
    return int(bool(totals['FAIL'] or totals['ERROR']))


if __name__ == '__main__':
    sys.addaudithook(only_loopback)
    sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
    raise SystemExit(main())
