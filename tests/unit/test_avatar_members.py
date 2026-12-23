import asyncio
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members.registry import ROOT, Registry
from hjyy.protocol import rpc_index, rpc_router


def member_dir(root):
    path = root / 'avatar_members'
    path.mkdir()
    for file in ROOT.glob('imp_*.py'):
        shutil.copyfile(file, path / file.name)
    return path


SOURCE = """from .registry import Method
async def run(session, name, args):
    session.started.set()
    await session.ready.wait()
    return 1
ROUTES = {'local_example': Method(run, (1,))}
"""


class Reload(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = member_dir(Path(tmp.name))
        self.file = self.path / 'imp_work.py'
        self.routes = Registry(directory=self.path)

    def replace(self, source):
        self.file.write_text(source)
        return self.routes.reload('imp_work')

    async def test_inflight_call_keeps_old_body_and_only_future_requests_change(self):
        old = self.replace(SOURCE)
        request = SimpleNamespace(started=asyncio.Event(), ready=asyncio.Event())
        method = old.by_name['local_example']
        async with asyncio.timeout(2):
            task = asyncio.create_task(method.handler(request, 'local_example', (0,)))
            await request.started.wait()
            try:
                current = self.replace(SOURCE.replace('return 1', 'return 2'))
            finally:
                request.ready.set()
            self.assertEqual(await task, 1)
            changed = current.by_name['local_example']
            self.assertEqual(await changed.handler(request, 'local_example', (0,)), 2)
        self.assertEqual(current.generation, old.generation + 1)
        self.assertIs(current.by_name['time_sync'], old.by_name['time_sync'])
        self.assertNotIn('local_example', Registry().current.by_name)
        with self.assertRaises(TypeError):
            current.modules['imp_work']['junk'] = method

    def test_add_remove_and_arity_are_single_generation(self):
        current = self.replace(SOURCE)
        number = rpc_index.calculate_rpc_index('local_example')
        self.assertEqual(rpc_router.resolve('PlayerAvatar', 'IN_GAME', number, members=current),
                         'local_example')
        for entity, state in [('PlayerAvatar', 'CLOSED'), ('Account', 'IN_GAME')]:
            with self.assertRaises(ValueError):
                rpc_router.resolve(entity, state, number, members=current)
        with self.assertRaises(ValueError):
            rpc_router.validate_arity('local_example', [], members=current)
        rpc_router.validate_arity('local_example', [1], members=current)
        after = self.replace('ROUTES = {}')
        self.assertIsNone(rpc_router.resolve('PlayerAvatar', 'IN_GAME', number, members=after))
        self.assertNotIn('local_example', after.by_name)

    def test_alternative_signatures_match_exact_keys_in_declared_order(self):
        source = SOURCE.replace('(1,)', "(1,), alternatives=((1, ('second', 'first')), (2, ()))")
        current = self.replace(source)
        method = current.by_name['local_example']
        self.assertEqual(method.match_keywords(1, {}), ())
        self.assertEqual(method.match_keywords(1, {'first': 1, 'second': 2}), ('second', 'first'))
        rpc_router.validate_arity('local_example', [1, 2], members=current)
        with self.assertRaises(ValueError):
            method.match_keywords(2, {'second': 2, 'first': 1})
        for invalid in ("((1, ()),)", "((2, ('a', 'a')),)", "((True, ()),)",
                        "((2, ('a', 'b')), (2, ('b', 'a')))"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.replace(SOURCE.replace('(1,)', '(1,), alternatives=' + invalid))
            self.assertIs(self.routes.current, current)

    def test_bad_candidates_are_atomic(self):
        prior = self.replace(SOURCE)
        cases = [
            ('async def', SyntaxError), ('ROUTES = []', ValueError),
            (SOURCE.replace('local_example', 'player_login'), ValueError),
            (SOURCE.replace('local_example', 'client_sync'), ValueError),
            (SOURCE.replace('local_example', 'time_sync'), ValueError),
            (SOURCE.replace('async def', 'def').replace('await session.ready.wait()', 'pass'),
             ValueError),
            (SOURCE.replace('session, name, args', 'session, name'), ValueError),
            (SOURCE.replace('(1,)', '(False,)'), ValueError),
            (SOURCE.replace('(1,)', '(1,), "base"'), ValueError),
        ]
        for candidate, error in cases:
            with self.subTest(candidate=candidate), self.assertRaises(error):
                self.replace(candidate)
            self.assertIs(self.routes.current, prior)
        (self.path / 'imp_chat.py').write_text('ROUTES = {}')
        with self.assertRaises(ValueError):
            self.routes.reload('imp_chat')
        self.assertIs(self.routes.current, prior)

    def test_ambiguous_method_or_diagnostic_number_rejected(self):
        prior = self.replace(SOURCE)
        (self.path / 'imp_extra.py').write_text(SOURCE)
        with self.assertRaises(ValueError):
            self.routes.reload('imp_extra')
        self.assertIs(self.routes.current, prior)
        (self.path / 'imp_extra.py').unlink()
        with self.assertRaises(ValueError):
            Registry({rpc_index.calculate_rpc_index('local_example'): 'another'}, directory=self.path)
        with patch.object(rpc_index, 'calculate_rpc_index', return_value=1234):
            with self.assertRaises(ValueError):
                self.replace(SOURCE)
        self.assertIs(self.routes.current, prior)

    def test_reload_only_names_server_modules_inside_the_member_directory(self):
        self.file.symlink_to(self.path / 'imp_chat.py')
        for value in ['imp_work', 'imp_bad', 'imp_work.py', '../imp_chat', '/tmp/imp_x',
                      'imp_', 'imp_x.y', 'chat']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.routes.reload(value)
        self.assertEqual(self.routes.current.generation, 1)
