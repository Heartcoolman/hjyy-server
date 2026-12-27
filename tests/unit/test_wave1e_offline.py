"""Exercise only our fixed login patch against a stand-in, never real client code."""
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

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
        self.assertEqual(item['version'], 2)
        handle = Helper()
        callback = Mock(side_effect=AssertionError('no synthetic callback'))
        with patch.dict(sys.modules, {'config': config, helper.__name__: helper}):
            exec(item['content'], {})
            original = Helper.post_to_uwsgi
            exec(item['content'], {})
            self.assertIs(Helper.post_to_uwsgi, original)
        self.assertFalse(config.client.ENABLE_RANK_UWSGI or config.client.ENABLE_RANK_UWSGI_WHOLE)

        # All ten R6 path pairs. Same operation at another service is not blocked.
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
            self.assertEqual(handle.post_to_uwsgi(method, {}, callback), 'forwarded')
            self.assertEqual(calls[-1], (handle.path, method, {}, callback, False, True, False))
        handle.path = '/cloakroom/'
        handle.post_to_uwsgi('get_unread_count', {}, callback, force=True, need_dump=False, gzip=True)
        self.assertEqual(calls[-1], (handle.path, 'get_unread_count', {}, callback, True, False, True))
