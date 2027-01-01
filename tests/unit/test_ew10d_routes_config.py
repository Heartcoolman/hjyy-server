"""TW 63.1.1.79 source, registered routes and disposable lab settings only."""
import argparse
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.config import Config
from hjyy.entities.avatar_members import imp_local_queries
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import bath
from hjyy.services.tw_contracts import sync_event
from scripts import client_in_audit, serve_lab
from tests.unit.test_avatar_members import member_dir


class Schedule(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.parser = argparse.ArgumentParser()
        serve_lab.add_trial_options(self.parser)

    def test_debug_only_even_for_direct_construction(self):
        default = Config.for_test(self.lab)
        self.assertIs(default.ignore_pvp_schedule, False)
        self.assertIs(replace(default, ignore_pvp_schedule=True).ignore_pvp_schedule, True)
        for value in (1, 'false', None):
            with self.assertRaises(ValueError):
                replace(default, ignore_pvp_schedule=value)
        for mode in ('pure', 'trial'):
            with self.assertRaisesRegex(ValueError, 'ignore_pvp_schedule'):
                replace(default, runtime_mode=mode, ignore_pvp_schedule=True)
            self.assertIs(replace(default, runtime_mode=mode).ignore_pvp_schedule, False)

    def options(self, *args):
        return serve_lab.trial_options(self.parser.parse_args(args))

    def test_pure_and_trial_refused_before_creating_directories(self):
        for args in (('--pure',), ()):
            with self.assertRaisesRegex(ValueError, 'debug'):
                serve_lab.lab_config(self.lab, False, catalog_fresh=True,
                                     **self.options(*args, '--ignore-pvp-schedule'))
        self.assertEqual(list(self.lab.iterdir()), [])

    def test_debug_option_is_per_launch_and_cannot_override_pure_resume(self):
        keys = self.lab / 'server/keys'
        keys.mkdir(parents=True)
        for filename in ('private.pem', 'public.pem'):
            (keys / filename).touch()
        (self.lab / 'emulator.toml').write_text('users=["test_user_001"]\nport=19001\nspaceno=74\n')
        run = self.lab / 'catalog-copy-abcdefgh'
        (run / 'data').mkdir(parents=True)
        (run / 'data/hjyy.sqlite3').touch()
        (run / '.lab-session').write_text(run.name)
        switch = run / '.lab-switches.json'
        with patch.object(serve_lab, 'require_runtime_data'):
            def resume(*args):
                return serve_lab.lab_config(self.lab, False, catalog_resume=run.name, **self.options(*args))[0]

            self.assertEqual(resume().runtime_mode, 'pure')
            with self.assertRaisesRegex(ValueError, 'debug'):
                resume('--ignore-pvp-schedule')
            cfg = Config.for_test(run)
            serve_lab._lab_settings(cfg, {}, resume=False, pure=False)
            before = switch.read_bytes()
            enabled = resume('--ignore-pvp-schedule')
            self.assertEqual(enabled.runtime_mode, 'debug')
            self.assertIs(enabled.ignore_pvp_schedule, True)
            self.assertIs(resume().ignore_pvp_schedule, False)
            self.assertEqual(switch.read_bytes(), before)


class Routing(unittest.IsolatedAsyncioTestCase):
    async def test_delegates_use_the_reloaded_member_without_reloading_the_caller(self):
        directory = member_dir(Path(self.enterContext(TemporaryDirectory())))
        registry = Registry(directory=directory)
        session = SimpleNamespace(app=SimpleNamespace(avatar_members=registry),
                                  log=Mock(), entity=SimpleNamespace(guid=1), seen=[])
        body = SimpleNamespace(spaceno=74)
        player = SimpleNamespace(session=session, pending=False, actor=SimpleNamespace(body=body))
        session.app.world = SimpleNamespace(players={session.entity.guid: player})
        original = registry.current
        for owner, symbol, requests in (
                ('imp_p9_jianghu', 'handle', [('npc_find_all_collections', ()),
                                              ('rpc_bigjianghu_enter_space', (body.spaceno,))]),
                ('imp_outfits', 'cloakroom_event', [('rpc_cloakroom_event', ({},))])):
            file = directory / (owner + '.py')
            source = file.read_text()
            header = f'async def {symbol}(session, name, args):'
            for revision in range(2):
                code = f'\n    session.seen.append(({revision}, name, args))\n    return'
                file.write_text(source.replace(header, header + code))
                registry.reload(owner)
                for rpc, args in requests:
                    method = registry.current.by_name[rpc]
                    self.assertIs(method, original.by_name[rpc])
                    await method.handler(session, rpc, args)
                    self.assertEqual(session.seen.pop(), (revision, rpc, args))

    async def test_bath_hook_receives_only_a_valid_envelope(self):
        session = SimpleNamespace(log=Mock())
        for key in ('Bath', 'BathEnd'):
            event = sync_event(key)
            with patch.object(bath, 'observer_sync', AsyncMock(return_value=True), create=True) as hook:
                for data in ([], [b'bad'], [{}, {}], [{}]):
                    await imp_local_queries.sync(session, 'call_other_clients',
                                                 (b'client_sync', [], dict(event=event, data=data)))
                hook.assert_awaited_once_with(session, event, {})
        session.log.assert_not_called()


class Audit(unittest.TestCase):
    def test_delegated_errors_and_reads_are_classified_separately(self):
        snapshot = Registry().current
        handlers = client_in_audit.handler_info(snapshot)
        panel = snapshot.modules['imp_p13_panel_queries']
        reads = {'client_get_server_time_for_activity', 'get_tianji_equips', 'arena_get_result',
                 'rpc_mobile_binding_get_binding_status', 'rpc_get_self_skill_detail'}
        self.assertEqual({rpc for rpc in panel if handlers[rpc]['status'] == 'implemented'}, reads)
        for rpc in panel.keys() - reads:
            self.assertEqual(handlers[rpc]['status'], 'fixed_stub', rpc)
            self.assertRegex(handlers[rpc]['rejection'], r'^p13_panel_queries\.py:\d+$')
        self.assertEqual(handlers['rpc_formation_get_all_benefit_event']['status'], 'implemented')
        self.assertEqual(handlers['rpc_gadget_trans_from_stuff']['status'], 'fixed_stub')
        self.assertEqual(handlers['rpc_shop_buy']['status'], 'implemented')
        self.assertTrue(all(handlers[rpc]['status'] == 'p13_frozen_fallback'
                            for rpc in snapshot.modules[client_in_audit.FROZEN_OWNER]))
