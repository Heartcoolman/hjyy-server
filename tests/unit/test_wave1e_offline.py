"""Exercise only our fixed login patch against a stand-in, never real client code."""
from functools import partial
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from hjyy.services.client_hotfix import entries


class OfflineReads(unittest.TestCase):
    def test_non_forced_reads_stop_before_request_or_callback(self):
        calls = []

        class Helper:
            def post_to_uwsgi(self, path, data, callback, force, need_dump, gzip):
                calls.append((self.path, path, data, callback, force, need_dump, gzip))
                return 'forwarded'

        config = ModuleType('config')
        config.client = ModuleType('config.client')
        helper = ModuleType('hexm.client.util.uwsgi_http_helper')
        helper.UwsgiHttpHelper = Helper
        [item] = entries(SimpleNamespace(catalog_items=True))
        self.assertEqual(item['version'], 7)
        handle = Helper()
        callback = Mock(side_effect=AssertionError('no synthetic callback'))
        with patch.dict(sys.modules, {'config': config, helper.__name__: helper}):
            exec(item['content'], {})
            original = Helper.post_to_uwsgi
            exec(item['content'], {})
            self.assertIs(Helper.post_to_uwsgi, original)
        self.assertFalse(config.client.ENABLE_RANK_UWSGI or config.client.ENABLE_RANK_UWSGI_WHOLE)

        # Both known and unknown offline requests terminate locally.
        suppressed = [('/cloakroom/', 'cloakroom_get_tasks'), ('/cloakroom/', 'get_cloakroom'),
                      ('/cloakroom/', 'get_unread_count'), ('/community/', 'get_red_point'),
                      ('/tui_song/', 'get_tui_song_data_by_cs0hostnum')]
        for handle.path, method in suppressed:
            self.assertIsNone(handle.post_to_uwsgi(method, {}, callback))
        self.assertFalse(calls)
        callback.assert_not_called()
        for handle.path, method in [
                ('/storage/', 'find_one'), ('/storage/', 'update_one'),
                ('/emails/', 'get_email_favorites_lst'), ('/community/', 'filter_by_range'),
                ('/redis_player/', 'get_players_info'), ('/storage/', 'get_red_point')]:
            self.assertIsNone(handle.post_to_uwsgi(method, {}, callback))
        handle.path = '/cloakroom/'
        handle.post_to_uwsgi('get_unread_count', {}, callback, force=True, need_dump=False, gzip=True)
        self.assertFalse(calls)
        callback.assert_not_called()
        self.assertEqual(config.client._hjyy_offline_gaps['UwsgiHttpHelper'], 12)


class LoginV3(unittest.TestCase):
    def setUp(self):
        config = ModuleType('config')
        config.client = SimpleNamespace(HTTP_REDIS=True)
        self.config = config.client
        self.http = ModuleType('hexm.client.util.uwsgi_http_helper')
        self.misc = ModuleType('hexm.client.service.misc')
        self.menu = ModuleType('hexm.client.gui.controller.team.float_menu')
        self.modules = {m.__name__: m for m in (config, self.http, self.misc, self.menu)}
        self.forward = Mock(return_value='posted')
        self.original = Mock(return_value='original')
        self.event = Mock(return_value='handled')
        self.ids = Mock()
        self.ids.is_valid_id.side_effect = lambda pid: pid == b'valid'
        self.merged = Mock()
        self.net = Mock()

        class Http:
            path = '/storage/'
            post_to_uwsgi = self.forward

        class Service:
            query_player_info = self.original
            get_net_helper = Mock(return_value=self.net)

        class Menu:
            do_event = self.event
            close = Mock(return_value='closed')

        self.http.UwsgiHttpHelper = Http
        self.misc.misc_service = SimpleNamespace(MiscService=Service, IdManager=self.ids,
                                                 hefu_map_consts=self.merged)
        self.menu.FloatMenu = Menu
        self.handle, self.service, self.panel = Http(), Service(), Menu()
        self.install = Mock(wraps=setattr)
        [item] = entries(SimpleNamespace(catalog_items=True))
        self.content = item['content']

    def checked_callback(self, callback, request=None):
        """Exercise the v7 one-shot wrapper and check the original recipient."""
        wrapped = (request or self.net.call_server.call_args).kwargs['callback']
        self.assertIsNot(wrapped, callback)
        target, args = (callback.func, callback.args) if isinstance(callback, partial) else (callback, ())
        before = target.call_count
        data = {b'valid': {}}
        wrapped(data)
        wrapped({})
        self.assertEqual(target.call_count, before + 1)
        target.assert_called_with(*args, data)
        return wrapped

    def apply_patch(self):
        with patch.dict(sys.modules, self.modules):
            exec(self.content, {'setattr': self.install})

    def test_first_login_installs_once_and_never_claims_a_manual_save(self):
        self.apply_patch()
        self.assertTrue(self.handle._hjyy_offline_v2 and self.handle._hjyy_cloth_v3)
        self.assertTrue(self.service._hjyy_team_lookup_v3 and self.panel._hjyy_close_menu_v3)
        self.assertTrue(self.config.HTTP_REDIS)
        for name in ('post_to_uwsgi', 'query_player_info', 'do_event'):
            self.assertEqual(sum(c.args[1] == name for c in self.install.call_args_list), 1)
        self.install.reset_mock()
        self.apply_patch()
        self.install.assert_not_called()

        def _on_init_save_player_data_back(*args):
            self.fail('the offline client must not claim a successful save')

        init = _on_init_save_player_data_back
        plan = {'ns': 'equip_view_plan'}
        self.assertIsNone(self.handle.post_to_uwsgi('update_one', plan, init, force=True))
        self.forward.assert_not_called()
        for service, path, data, callback, force in (
                ('/storage/', 'update_one', plan, init, False),
                ('/storage/', 'update_one', plan, self.fail, True),
                ('/storage/', 'update_one', plan, None, True),
                ('/storage/', 'update_one', {}, init, True),
                ('/storage/', 'update_one', None, init, True),
                ('/storage/', 'find_one', plan, init, True),
                ('/community/', 'update_one', plan, init, True)):
            self.handle.path = service
            result = self.handle.post_to_uwsgi(path, data, callback, force, need_dump=False, gzip=True)
            self.assertIsNone(result)
            self.forward.assert_not_called()

    def test_upgrade_replaces_existing_v2_network_adapter(self):
        http = type(self.handle)
        http._hjyy_offline_v2 = True
        self.forward.return_value = None
        self.apply_patch()
        upgraded = http.post_to_uwsgi
        self.apply_patch()
        self.assertIs(http.post_to_uwsgi, upgraded)
        init = Mock(__name__='_on_init_save_player_data_back')
        self.handle.post_to_uwsgi('update_one', {'ns': 'equip_view_plan'}, init, True)
        self.forward.assert_not_called()
        init.assert_not_called()
        self.handle.path = '/cloakroom/'
        self.handle.post_to_uwsgi('get_unread_count')
        self.forward.assert_not_called()

    def test_valid_player_lookups_are_independent_of_system(self):
        self.apply_patch()
        callback, fields = Mock(), ['appearance']
        for system, host in (('float_menu', None), ('team_action_list', 12)):
            self.service.query_player_info(b'valid', callback, host, system, fields)
            self.net.call_server.assert_called_with('query_player_info', pid=b'valid',
                                                    callback=self.checked_callback(callback),
                                                    hostnum=self.merged.hefu_dest.return_value)
        self.assertEqual(self.merged.hefu_dest.call_args_list, [call(0), call(12)])
        self.original.assert_not_called()
        callback.reset_mock()
        for pid, system in ((None, 'float_menu'), (b'invalid', 'team_action_list')):
            result = self.service.query_player_info(pid, callback, 12, system, fields)
            self.assertIsNone(result)
            self.original.assert_not_called()
        self.assertEqual(callback.call_args_list, [call({}), call({})])
        self.assertEqual(self.ids.is_valid_id.call_args_list, [call(b'valid'), call(b'valid'), call(b'invalid')])
        for system in ('chat', ''):
            self.assertIsNone(self.service.query_player_info(b'valid', callback, system=system))
        self.assertEqual(self.net.call_server.call_count, 4)
        self.assertIsNone(self.service.query_player_info(b'valid', None))
        self.original.assert_not_called()

    def test_close_only_for_successful_self_kick_or_leave(self):
        self.apply_patch()
        for action in ('kick', 'leave'):
            self.assertEqual(self.panel.do_event('team', dict(action=action, errcode=1)), 'closed')
        self.event.assert_not_called()
        for data in (None, [], {}, dict(action='kick', errcode=0), dict(action='leave', errcode=2),
                     dict(action='followed', errcode=1), dict(action='kicked', errcode=1)):
            self.assertEqual(self.panel.do_event('team', data), 'handled')
            self.event.assert_called_with(self.panel, 'team', data)
        self.assertEqual(self.panel.close.call_count, 2)

    def test_optional_imports_are_independent(self):
        with patch.dict(self.modules, {self.misc.__name__: None, self.http.__name__: None}):
            self.apply_patch()
        self.assertTrue(self.panel._hjyy_close_menu_v3)
        self.assertFalse(hasattr(self.service, '_hjyy_team_lookup_v3'))
        with patch.dict(self.modules, {self.menu.__name__: None}):
            self.apply_patch()
        self.assertTrue(self.service._hjyy_team_lookup_v3 and self.handle._hjyy_cloth_v3)
