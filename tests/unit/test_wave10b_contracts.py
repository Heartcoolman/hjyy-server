"""TW 63.1.1.79 server-only draft. Execute only our local patch with test doubles."""
from functools import partial
import unittest
from unittest.mock import Mock

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_b2_guild_force, imp_b2_pvp_social
from hjyy.services import client_hotfix
from hjyy.services.tw_export import EXPORT
from tests.unit import requires_archive, test_wave1e_offline


class Contracts(unittest.TestCase):
    def test_catalog_routes_and_response_types(self):
        cat = RpcCatalog.load(EXPORT)
        for module, request, response in (
                (imp_b2_guild_force, 'get_forces_event_diff_end', 'get_forces_event_diff_end'),
                (imp_b2_pvp_social, 'chaqi_invite', 'chaqi_do_event')):
            self.assertEqual(module.ROUTES[request].signatures, set(cat.get(request).sampled_arities))
            self.assertEqual(cat.get(response).s2c_decls[0].arg_types, ('Dict',))

    @requires_archive
    def test_tw_menu_queries_and_original_chef_click_target(self):
        from scripts import inspect_tw_archive as archive

        def method(path, name):
            owner, name = name.split('.')
            code = reader.load_module_code('hexm/client/' + path + '.py')
            return next(fn for cls in code.consts if isinstance(cls, archive.pyc_tool.Py2Code)
                        and cls.name.decode() == owner
                        for fn in cls.consts if isinstance(fn, archive.pyc_tool.Py2Code)
                        and fn.name.decode() == name)

        with archive.reader() as reader:
            for path, name, menu in (
                    ('gui/controller/common/skill_locking_target_info',
                     'SkillLockingTargetInfo.on_click_btn', b'COMMON_POP_PLAYER_INFO'),
                    ('gui/controller/chat/new_talk_popo/popo_component/head',
                     'HeadComponent._handle_click_player', b'COMMON_POP_PLAYER_INFO'),
                    ('gui/controller_new/controller_parts/guild/guild_member_panel',
                     'GuildMemberPanel._open_member_info_panel', b'GROUP_POP_PLAYER_INFO')):
                self.assertIn(menu, {n.data for n in method(path, name).names})
            for path, name, system in (
                    ('gui/controller/common/common_pop_player_info',
                     'CommonPopPlayerInfo.update_data', b'common_pop_player_info'),
                    ('gui/controller/common/skill_locking_target_info',
                     'SkillLockingTargetInfo.set_data', b'skill_locking_target_info'),
                    ('service/arena/arena_service', 'ArenaService.qiecuo_invite', b'arena_qiecuo'),
                    ('gui/controller_new/controller_parts/guild/guild_applicant_panel',
                     'GuildApplicantPanel._refresh_player_data', b'guild_applicant_panel')):
                self.assertIn(system, [getattr(v, 'data', None) for v in method(path, name).consts])
            shop = 'gui/controller/delivery/delivery_shop_list'
            self.assertTrue({b'_stuff_icon', b'_on_stuff_clicked', b'onClick'} <=
                            {n.data for n in method(shop, 'DishItem.refresh').names})
            self.assertNotIn(b'onClick', {n.data for n in method(shop, 'ShopItem.refresh').names})
            dish = method(shop, 'DishItem._on_stuff_clicked')
            self.assertTrue({b'E_ELITE_CHEF_SHOP_SELECT_ITEM', b'shop_pid', b'shop_info'} <=
                            {n.data for n in dish.names})
            page = method('gui/controller/delivery/delivery_shop_page', 'DeliveryShopPage._fetch_shop_detail')
            self.assertIn(b'shop_get_item_by_pid', {n.data for n in page.names})


class LoginV4(unittest.TestCase):
    def setUp(self):
        harness = test_wave1e_offline.LoginV3()
        harness.setUp()
        self.h = harness
        self.service = harness.service
        self.cls = type(self.service)
        self.cls.query_players_info = self.batch = Mock()
        self.cls.query_players_info_hostnum_pid = self.multi = Mock()

    def test_fresh_login_v7_and_repeated_install(self):
        self.assertEqual(client_hotfix.RANK_HOTFIX['version'], 7)
        self.h.apply_patch()
        self.assertTrue(self.service._hjyy_player_lookup_v4 and self.service._hjyy_guild_lookup_v4
                        and self.service._hjyy_member_lookup_v4 and self.service._hjyy_team_lookup_v3)
        self.assertTrue(self.h.config.HTTP_REDIS)
        self.h.install.reset_mock()
        self.h.apply_patch()
        self.h.install.assert_not_called()
        for system in ('skill_locking_target_info', 'common_pop_player_info', 'arena_qiecuo',
                       'guild_applicant_panel', 'guild_pull_mem', 'float_menu', 'team_action_list'):
            callback = Mock()
            self.service.query_player_info(b'valid', callback, None, system)
            self.h.net.call_server.assert_called_with(
                'query_player_info', pid=b'valid', hostnum=self.h.merged.hefu_dest.return_value,
                callback=self.h.checked_callback(callback))
            self.h.merged.hefu_dest.assert_called_with(0)
        self.h.original.assert_not_called()
        callback.reset_mock()
        self.service.query_player_info(b'invalid', callback, system='arena_qiecuo')
        self.h.original.assert_not_called()
        callback.assert_called_once_with({})

    def test_upgrade_preserves_installed_team_lookup(self):
        self.cls._hjyy_team_lookup_v3 = True
        self.h.apply_patch()
        installed = self.cls.query_player_info
        self.h.apply_patch()
        self.assertIs(self.cls.query_player_info, installed)
        callback = Mock()
        self.service.query_player_info(b'valid', callback, system='float_menu')
        self.h.original.assert_not_called()
        self.h.net.call_server.assert_called_once_with(
            'query_player_info', pid=b'valid', hostnum=self.h.merged.hefu_dest.return_value,
            callback=self.h.checked_callback(callback))
        self.h.net.call_server.reset_mock()
        self.service.query_player_info(b'valid', callback, system='common_pop_player_info')
        self.h.net.call_server.assert_called_once_with(
            'query_player_info', pid=b'valid', hostnum=self.h.merged.hefu_dest.return_value,
            callback=self.h.checked_callback(callback))

    def test_applicant_single_and_batch_keep_the_cache_callback(self):
        class GuildApplicantHandler:
            def _refresh_scroll_view(self, data):
                pass

        self.h.apply_patch()
        cache = partial(Mock(), None, GuildApplicantHandler()._refresh_scroll_view)
        self.service.query_player_info(b'valid', cache)
        self.h.net.call_server.assert_called_once_with(
            'query_player_info', pid=b'valid', hostnum=self.h.merged.hefu_dest.return_value,
            callback=self.h.checked_callback(cache))
        for system in ('guild_applicant_panel', 'guild_pull_mem', ''):
            self.service.query_players_info([b'valid'], cache, system=system)
            self.h.net.call_server.assert_called_with(
                'query_players_info', pids=[b'valid'], hostnum=self.h.merged.hefu_dest.return_value,
                callback=self.h.checked_callback(cache))
        self.batch.assert_not_called()
        other = partial(Mock(), None, self.setUp)
        self.service.query_players_info([], other)
        self.batch.assert_not_called()
        other.func.assert_called_once_with(*other.args, {})
        self.service.query_player_info(b'valid', other)
        self.h.net.call_server.assert_called_with(
            'query_player_info', pid=b'valid', hostnum=self.h.merged.hefu_dest.return_value,
            callback=self.h.checked_callback(other))
        self.h.original.assert_not_called()

    def test_only_single_host_guild_member_lookups_are_routed(self):
        self.h.apply_patch()
        callback = Mock()
        groups = {1: [b'valid']}
        for system in ('guild_member_handler', 'guild_member_detail_handler', ''):
            self.service.query_players_info_hostnum_pid(groups, None, callback, system=system)
            self.h.net.call_server.assert_called_with(
                'query_players_info', pids=groups[1], hostnum=self.h.merged.hefu_dest.return_value,
                callback=self.h.checked_callback(callback))
            self.h.merged.hefu_dest.assert_called_with(1)
        self.multi.assert_not_called()
        callback.reset_mock()
        for hosts, td, origin in ((groups, True, 'guild_member_handler'), (groups, True, ''),
                                  ({**groups, 2: []}, False, 'guild_member_handler')):
            self.service.query_players_info_hostnum_pid(hosts, None, callback, td, origin)
            self.multi.assert_not_called()
        self.assertEqual(callback.call_count, 3)
        callback.assert_called_with({})
