"""Evidence-backed preflight gates. Full scan: scripts/client_preflight_audit.py --sample."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.services import beginner_treasury, item_routing, p11_battlefield
from hjyy.services.tw_contracts import EXPORT, property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync import panel_defaults
from hjyy.sync.live import CATALOG, restore_p8, restore_p9p11
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from scripts import preflight_routing, preflight_server
from scripts.client_preflight_audit import critical, history
from tests.integration.preflight_realm import SAMPLE, snapshots
from tests.unit import requires_archive


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = RpcCatalog.load(EXPORT, compat=EXPORT / 'rpc_names_compat.json')

    def test_every_task_history_writer_has_an_assigned_login_validator(self):
        # A new writer must exercise its own story_view or deliberately join
        # the main history. Never permit arbitrary table rows as a fallback.
        paths = {p for p, _, _ in preflight_server.task_writes()}
        self.assertEqual(paths, {
            'chapter.py', 'jinling_trial.py', 'adventure.py', 'tasks.py', 'p8_renwuzhi.py', 'p9_guanshan.py',
            'p9_zongpai.py', 'p9_jianghu_adventure.py', 'p9_jianghu_guide.py',
        })

    @requires_archive
    def test_real_bytecode_tracks_aliases_dotted_paths_and_variable_subscripts(self):
        from scripts import preflight_client

        paths = [p for p in preflight_client.standard.module_paths() if p.endswith((
            '/valentine_service.py', '/persona_drawcard_main.py', '/persona_xy_lottery.py',
            '/renwuzhi_task_service.py', '/damage_test_show.py', '/schedule2_exp_info.py',
            '/simple_chat_panel.py', '/imp_stuffs.py', '/imp_daheng_business.py'))]
        roots = property_schema()['root_entities']['avatar']['properties']
        counts, reads, signatures = preflight_client.scan(roots, self.catalog, paths)
        self.assertEqual(counts['modules'], len(paths))
        self.assertTrue(any(key[1] == 'stock_trade_do_event' for key in signatures))
        evidence = {(Path(r.module).name, r.line, r.operation, r.path[1:]) for r in reads}
        for item in (
            ('valentine_service.py', 68, 'attribute', ('valentine', 'pre_task_finished')),
            ('persona_drawcard_main.py', 1811, 'index', ('renwuzhi_draw_card', '?')),
            ('persona_drawcard_main.py', 717, 'index',
             ('renwuzhi_draw_card', '?', 'total_draw_times_reward', 'fanli_reward')),
            ('renwuzhi_task_service.py', 473, 'index', ('renwuzhi_draw_card', 1)),
            ('damage_test_show.py', 69, 'divide', ('dummy_stat_data', 'time_limit')),
            ('schedule2_exp_info.py', 79, 'divide', ('base', 'today_max_base_exp')),
            ('simple_chat_panel.py', 242, 'attribute', ('match_team_data', 'get_tag_team')),
        ):
            self.assertIn(item, evidence)

    def test_declarations_callbacks_and_snapshot_envelopes(self):
        counts, issues, sites = preflight_server.audit(self.catalog, [], set(CATALOG.children))
        self.assertGreater(counts['reply_checked'], 200)
        self.assertGreater(counts['sync_event'], 0)
        self.assertFalse([x for x in issues if x[0] in ('snapshot_review', 'duration', 'arity', 'scalar',
                                                        'event', 'sync_envelope', 'tuple_review')])
        room, = [s for s in sites if s[2] == repr('rpc_cloakroom_event_back')]
        self.assertTrue(room[0].startswith('imp_outfits.py:'))
        self.assertEqual(self.catalog.by_name['rpc_cloakroom_event_back'].s2c_decls[0].arg_types, ('Dict',))
        for method, types in (('stock_trade_do_event', ('Int', 'Int', 'Dict')),
                              ('rpc_stuff_operation_back', ('Int', 'Int', 'Dict')),
                              ('rpc_show_client_tip', ('Dict',))):
            self.assertIn(types, [d.arg_types for d in self.catalog.by_name[method].s2c_decls])
        method, payload = p11_battlefield.client_tip(p11_battlefield.fair.CLOSED)
        decl = self.catalog.by_name[method].s2c_decls
        for fields in ({}, dict(payload, hint_time=None), dict(payload, hint_time=0.0)):
            self.assertTrue(list(preflight_server.compare('tip', method, [fields], decl, {})))
        self.assertFalse(list(preflight_server.compare('tip', method, [payload], decl, {})))

    def test_detect_wrapped_and_unwrapped_stock_calls_and_missing_dict_keys(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp)
            service = preflight_server.SOURCE / 'services/xingdang_specials.py'
            (source / service.name).write_bytes(service.read_bytes())
            handler = source / 'imp_gifts.py'
            handler.write_text("""from hjyy.services import xingdang_specials as stock
def query(props, tw, now):
    part = props.snapshot_root('identity', View.STORE) if props.has_root('identity') else {}
    stock.build_stock_pull_info(part, tw, now)
    stock.build_stock_pull_info({'identity': part}, tw, now)
""")
            _, warnings, _ = preflight_server.audit(self.catalog, [], set(CATALOG.children), source=source)
            flagged = [x[1] for x in warnings if x[0] == 'snapshot_review']
            self.assertEqual(flagged, ['imp_gifts.py:4'])
        decl = self.catalog.by_name['rpc_show_client_tip'].s2c_decls
        result = list(preflight_server.compare('tip', 'rpc_show_client_tip', [{'hint_time': 5.0}],
                      decl, {('rpc_show_client_tip', 0): {'text_id': 'imp_bumper_boats.py:21'}}))
        self.assertEqual(result[0][0], 'key_review')

    def test_partial_legacy_panels_preserve_claims_and_do_not_grant_paid_slots(self):
        verify_permissions(CATALOG)
        data = {'base': {'school': 4, 'level': 129},
                'renwuzhi_draw_card': {1: {'total_draw_times_reward': {'draw_times': 11}}},
                'numerical_plan': {1: {'name': '副本'}}}
        self.assertTrue(restore_p8(data, self.tw))
        restore_p9p11(data)
        before = CATALOG.project(data, View.STORE)
        self.assertFalse(restore_p8(data, self.tw))
        restore_p9p11(data)
        self.assertEqual(CATALOG.project(data, View.STORE), before)
        self.assertEqual(before['numerical_plan'], {1: {'name': '副本'}})
        self.assertEqual(before['renwuzhi_draw_card'][1]['total_draw_times_reward']['draw_times'], 11)
        self.assertFalse(CATALOG.project(data, View.OBSERVER).keys() & panel_defaults.ROOTS.keys())

    @requires_archive
    def test_all_typed_tabs_and_all_rank_names_match_the_archive(self):
        report = preflight_routing.audit(self.tw)
        self.assertEqual(report['violations'], [])
        self.assertEqual(report['items']['total'], len(self.tw.rows['stuff_items']))
        self.assertEqual(sum(report['boards'].values()), len(self.tw.rows['rank_name_to_config']))
        self.assertEqual(report['boards']['local_closed'] + report['boards']['local_ranked'], 242)
        self.assertEqual(report['routes']['renwuzhi_stuffs_data'], 29)
        self.assertEqual(report['routes']['canbing_stuffs_data'], 88)
        self.assertTrue(set(item_routing.GRANT_BAGS) <= CATALOG.children.keys())


class Creation(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_real_login_wire_defaults_and_nonzero_divisors(self):
        owner, other = await snapshots()
        tw = TwData.load()
        self.assertEqual(list(critical(owner, other, tw)), [])
        self.assertEqual(owner['base']['level'], 1)
        owner['base']['today_max_base_exp'] = 0
        self.assertIn(('denominator', 'base', 'today_max_base_exp'), list(critical(owner, other, tw)))

    @unittest.skipUnless(SAMPLE.is_file(), 'requires the stopped local R6 sample')
    async def test_r6_actual_checkpoint_private_copy_and_history(self):
        before = sha256(SAMPLE.read_bytes()).digest()
        owner, other = await snapshots(SAMPLE)
        self.assertEqual(sha256(SAMPLE.read_bytes()).digest(), before)
        self.assertEqual(list(critical(owner, other, TwData.load())), [])
        paths = beginner_treasury.chains(TwData.load())
        self.assertTrue({n for key in (18, 19, 40) for n in paths[key]} <= owner['tasks_finish_map'].keys())
        logs = SAMPLE.parent.parent / 'logs'
        if logs.is_dir():
            result = history(None, logs, RpcCatalog.load(EXPORT))
            self.assertEqual(result['outside_member_registry'], [])
            self.assertEqual(result['signature_mismatches'], [])
