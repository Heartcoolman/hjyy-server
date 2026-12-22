"""Run the complete local simulator suite from any working directory."""

import argparse
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


def only_loopback(event, args):
    if event in {'socket.connect', 'socket.bind', 'socket.sendto'}:
        address = args[1]
        if not isinstance(address, tuple) or address[0] != '127.0.0.1':
            raise PermissionError('E2E only permits IPv4 loopback')
    if event == 'socket.getaddrinfo' and args[0] != '127.0.0.1':
        raise PermissionError('E2E does not need DNS')


if __name__ == '__main__':
    sys.addaudithook(only_loopback)
    sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
    parser = argparse.ArgumentParser(description='运行本地环回测试')
    parser.add_argument('--all', action='store_true', help='同时运行单元和集成测试')
    args = parser.parse_args()
    directory = ROOT / ('tests' if args.all else 'tests/e2e')
    suite = unittest.defaultTestLoader.discover(str(directory), top_level_dir=str(ROOT))
    if not suite.countTestCases():
        raise SystemExit('No tests discovered')
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
