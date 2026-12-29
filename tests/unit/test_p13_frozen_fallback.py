"""TW 63.1.1.79. Exercise every reviewed denial and its exact wire shape."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from hjyy.config import Config, ROOT
from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p13_frozen_fallback as member
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import dungeon, level_cap, p13_frozen_fallback as frozen, skill_panel
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from tests.unit.test_avatar_members import member_dir


class Frozen(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.names = load_rpc_names(ROOT / 'data/rpc_names.json')
        cls.catalog = RpcCatalog.load(EXPORT)

    def test_exact_audit_set_and_catalog(self):
        actual = member.routes(installed=self.names, catalog=self.catalog)
        self.assertEqual(set(actual), set(member.ROUTES))
        self.assertEqual(len(actual), 658)
        # Original audit digest includes the two consent replies now handled
        # by imp_actions. Verify their live owner and keep the historical hash.
        migrated = {'action_state_reply_agree', 'action_state_reply_disagree'}
        self.assertTrue(migrated.isdisjoint(actual))
        live = Registry(self.names, catalog=self.catalog).current
        for name in migrated:
            method = live.modules['imp_actions'][name]
            self.assertIsNot(method.handler, frozen.reject)
            self.assertEqual(method.signatures, set(self.catalog.get(name).sampled_arities))
        extra = {'rpc_created_skill_by_seg', 'rpc_formation_activate',
                 'canbing_open_menu', 'rpc_equip_cuifeng'}
        self.assertEqual({n for n, (k, _) in frozen.DECLARATIONS.items()
                          if k == frozen.CAP_CATEGORY}, extra)
        self.assertEqual(sha256(''.join(n + '\n' for n in sorted((actual.keys() - extra) | migrated)).encode()).hexdigest(),
                         'afcf122d332c0f2cb853677a574fd86552ad9251691df3f4cba2a40cbed922ed')
        self.assertEqual(Counter(k for k, _ in frozen.DECLARATIONS.values()), {
            '宅邸、家园及装修': 364, '侠缘休闲': 59, '乐坊及乐器': 34, '宠物': 46,
            '停工休闲玩法': 147, '面对面交易': 4, '等级上限': 4})
        for name, route in actual.items():
            self.assertIs(route.handler, frozen.reject)
            self.assertEqual(route.requires, 'catalog')
            self.assertEqual(route.signatures, set(self.catalog.get(name).sampled_arities))
            self.assertEqual(self.names[calculate_rpc_index(name)], name)
        self.assertEqual(actual['homeworld_change_home_name'].wire_signatures,
                         ((2, ()), (2, ('flag',))))
        self.assertEqual(actual['treasure_single_summon_pet'].wire_signatures, ((1, ('pos',)),))
        self.assertNotIn('rpc_jieyuan_enter_dead', actual)
        self.assertNotIn('rpc_check_cross_pvp_rank', actual)

    def test_active_owner_and_absent_name_are_skipped(self):
        names = dict(self.names)
        missing, active = 'homeworld_get_tourist_site_with_tag', '_homeworld_apply_saved_model'
        del names[calculate_rpc_index(missing)]
        result = member.routes(installed=names, active={active}, catalog=self.catalog)
        self.assertEqual(set(member.ROUTES) - set(result), {missing, active})
        self.assertEqual(member.routes(installed={}), {})

    def test_partial_diagnostics_cannot_remove_routes_and_alternate_forms_are_counted(self):
        from scripts.verify_tw_rpc import registrations
        partial = {calculate_rpc_index('rpc_estate_shop_refresh'): 'rpc_estate_shop_refresh'}
        report = registrations(self.catalog, partial)
        self.assertTrue(report['routes_unchanged'])
        self.assertFalse(member.ROUTES.keys() & report['sampled_arity_differences'].keys())
        self.assertEqual(report['inbound_missing'], [])
        self.assertEqual(report['direction_mismatches'], [])

    def test_live_owner_takes_precedence_across_reloads(self):
        with TemporaryDirectory() as tmp:
            path = member_dir(Path(tmp))
            routes = Registry(self.names, directory=path, catalog=self.catalog)
            owner, name = 'imp_p13_frozen_fallback', 'rpc_estate_shop_refresh'
            original = routes.current
            method = original.modules[owner][name]
            file = path / 'imp_reopened.py'
            file.write_text('from .registry import Method\n'
                            'async def handle(session, name, args): pass\n'
                            f'ROUTES = {{"{name}": Method(handle, {method.arity!r}, "catalog")}}\n')
            current = routes.reload(file.stem)
            self.assertNotIn(name, current.modules[owner])
            self.assertIs(current.by_name[name], current.modules[file.stem][name])
            self.assertIs(original.by_name[name].handler, frozen.reject)
            self.assertNotIn(name, routes.reload(owner).modules[owner])
            file.write_text('ROUTES = {}\n')
            self.assertIs(routes.reload(file.stem).by_name[name].handler, frozen.reject)

    async def test_all_request_forms_return_only_declared_denials(self):
        # No DB, inventory, world, user account, room or timers are available.
        # Even malformed values must never become a reward or enter the audit log.
        session = SimpleNamespace(state='IN_GAME', log=Mock(), reply=AsyncMock())
        signals = 0
        for name, method in member.ROUTES.items():
            for count, keys in method.wire_signatures:
                with self.subTest(name=name, keys=keys):
                    args = (b'private-input',) * (count + len(keys))
                    await method.handler(session, name, args)
                    self.assertEqual(session.log.call_count, 1)
                    self.assertNotIn('private-input', repr(session.log.call_args))
                    fields = session.log.call_args.kwargs
                    self.assertEqual(fields['event'], 'frozen_feature_rejected')
                    self.assertEqual(fields['rpc_name'], name)
                    self.assertEqual(fields['category_name'], frozen.DECLARATIONS[name][0])
                    self.assertIn(session.reply.await_count, (1, 2))
                    for call in session.reply.await_args_list:
                        reply, *values = call.args
                        declarations = self.catalog.get(reply).s2c_decls
                        shape = tuple({dict: 'Dict', list: 'List', int: 'Int'}[type(v)] for v in values)
                        self.assertIn(shape, [d.arg_types for d in declarations])
                        if fields['category_name'] == frozen.CAP_CATEGORY:
                            self.assertEqual(fields['reason'], 'level_cap')
                            self.assertEqual(call.args, ('rpc_notice_pop', frozen.LEVEL, []))
                            continue
                        self.assertTrue(frozen.CLOSED in values or any(
                            type(v) is dict and frozen.CLOSED in v.values() for v in values))
                    signals += 1
                    session.log.reset_mock()
                    session.reply.reset_mock()
        self.assertEqual(signals, 662)

    async def test_ui_wait_release_uses_real_event_ids_and_shapes(self):
        session = SimpleNamespace(state='IN_GAME', log=Mock(), reply=AsyncMock())
        code = frozen.CLOSED
        for name, args, expected in (
            ('rpc_xy_party_write_invitation_msg', (), ('rpc_xy_party_operation_callback', 7, code, {})),
            ('rpc_xy_party_update_invitation_msg', (), ('rpc_xy_party_operation_callback', 8, code, {})),
            ('rpc_xy_double_instance_reply_adventure', (), ('rpc_xy_double_instance_do_event', {
                'event': 'e_other_reply_adventure', 'e_c': code, 'data': {}})),
            ('rpc_estate_shop_buy', (1, 2), ('rpc_estate_shop_buy', code, [1, 2])),
            ('rpc_estate_shop_get_all', (), ('rpc_estate_shop_get_all', code, [[], 0])),
            ('rpc_homeworld_bank_unexpand_capacity', (b'', 1, b'id'),
             ('rpc_homeworld_bank_unexpand_capacity_back', code, {'gadget_id': b'id'})),
        ):
            await frozen.reject(session, name, args)
            self.assertEqual(session.reply.await_args_list[0].args, expected)
            session.reply.reset_mock()
        session.state = 'CLOSED'
        await frozen.reject(session, 'rpc_launch_face_deal', ())
        session.reply.assert_not_awaited()


class ReleaseCeiling(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_all_fourteen_practice_instances_fail_before_team_or_room_access(self):
        manager = dungeon.DungeonManager(SimpleNamespace(tw=self.tw))
        guides = self.tw.rows['instance_guide']
        practice = {n for n, v in guides.items() if '修习一' in v.get('instance_name', '')
                    and v.get('level_limit', 130) <= level_cap.HARD_CAP}
        self.assertEqual(practice, {*range(2146, 2157), 2159, 2160, 2193})
        self.assertTrue(practice.isdisjoint(dungeon.SUPPORTED_SPACENOS))
        for scene in practice:
            self.assertFalse(manager.supported(scene))
            self.assertEqual(manager._validate_entry_locked(None, scene),
                             (dungeon.ERR_ENTER_SPACE_OF_INVALID_SPACENO, []))
        self.assertEqual(len([k for k in guides if manager.supported(k)]), 15)
        self.assertEqual((manager.instances, manager.pending_votes), ({}, {}))

    def test_every_seal_and_default_stop_before_next_exp_row(self):
        tw = self.tw
        for cap in [None, *range(1, 130)]:
            cfg = Config(runtime=Path('.'), users=('local',), level_cap=cap)
            bound = level_cap.realm_cap(tw, cfg)
            self.assertEqual(bound, cap or 129)
            base = dict(level=1, exp=tw.level_start(1))
            level_cap.grant_exp_capped(tw, base, tw.level_start(130), bound)
            self.assertEqual(base, dict(level=bound, exp=tw.level_start(bound + 1) - 1))
            self.assertEqual(tw.level_for_exp(base['exp']), bound)
            level_cap.grant_exp_capped(tw, base, 1, bound)
            self.assertEqual(base['exp'], tw.level_start(bound + 1) - 1)
        for invalid in (True, 0, 130, 200):
            with self.assertRaises(ValueError):
                Config(runtime=Path('.'), users=('local',), level_cap=invalid)

    def test_all_upper_level_buttons_remain_closed(self):
        high = {n for n, rule in self.tw.rows['gameplay_opening_rule'].items()
                if rule.get('level', 0) >= 130}
        self.assertTrue({66, 137, 118, 155, 68, 105, 111, 148} <= high)
        for number in high:
            self.assertFalse(skill_panel.can_acknowledge(self.tw, {'base': {'level': 129}}, number))
