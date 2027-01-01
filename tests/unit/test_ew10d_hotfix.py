"""Only the server-authored TW 63.1.1.79 login patch, with a local helper double."""
import unittest
from unittest.mock import Mock

from hjyy.services import client_hotfix
from tests.unit import test_wave1e_offline as offline


class ProfileCompletion(unittest.TestCase):
    def setUp(self):
        h = self.h = offline.LoginV3()
        h.setUp()
        self.assertEqual(client_hotfix.RANK_HOTFIX['version'], 7)
        cls = type(h.service)
        cls._hjyy_profiles_v6 = dict(client_hotfix.PROFILE_KEYS)
        h.apply_patch()
        self.assertIsNot(cls.query_player_info, h.original)
        self.assertEqual(cls._hjyy_profiles_v7, client_hotfix.PROFILE_KEYS)
        self.addCleanup(h.original.assert_not_called)

    def test_failure_before_send_or_during_send_replies_once(self):
        for target in (self.h.merged.hefu_dest, self.h.service.get_net_helper, self.h.net.call_server):
            with self.subTest(target=target):
                callback = Mock()
                target.side_effect = RuntimeError('offline')
                self.h.service.query_player_info(b'valid', callback)
                target.side_effect = None
                callback.assert_called_once_with({})
        self.h.net.call_server.assert_called_once()
        self.assertEqual(self.h.config._hjyy_offline_gaps, {'query_player_info': 3})

    def test_late_reply_after_registered_send_raises_is_ignored(self):
        registered = []

        def send(*args, **kwargs):
            registered.append(kwargs['callback'])
            raise RuntimeError('send failed')

        self.h.net.call_server.side_effect = send
        callback = Mock()
        self.h.service.query_player_info(b'valid', callback)
        callback.assert_called_once_with({})
        registered[0]({b'valid': {}})
        callback.assert_called_once_with({})

    def test_successful_registration_waits_and_only_first_response_counts(self):
        callback = Mock()
        self.h.service.query_player_info(b'valid', callback)
        callback.assert_not_called()
        self.h.checked_callback(callback)
        self.assertFalse(self.h.config._hjyy_offline_gaps)

    def test_synchronous_callback_exception_is_not_a_send_failure(self):
        data = {b'valid': {}}
        self.h.net.call_server.side_effect = lambda *a, **kw: kw['callback'](data)
        callback = Mock(side_effect=RuntimeError('callback failed'))
        with self.assertRaisesRegex(RuntimeError, 'callback failed'):
            self.h.service.query_player_info(b'valid', callback)
        self.h.net.call_server.call_args.kwargs['callback']({})
        callback.assert_called_once_with(data)
        self.assertFalse(self.h.config._hjyy_offline_gaps)
