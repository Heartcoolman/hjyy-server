"""TW 63.1.1.79. Release boundaries independent of the loopback suite."""
import asyncio
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from hjyy.config import ROOT
from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import ACCOUNT_CATALOG, ACCOUNT_ONLY
from hjyy.entities.avatar_members.registry import Registry, reviewed_indirect
from hjyy.gateway.session import Session
from hjyy.protocol import rpc_router
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import dungeon, level_cap, life_skills, p11_dmj as dmj
from hjyy.services import p12_festival_rules as rules, p13_frozen_fallback as frozen, skill_panel
from hjyy.services import tw_export
from hjyy.services.p12_festival_catalog import Catalog, InvalidPlan
from hjyy.services.p12_festival_plan import Window, rotation
from hjyy.services.tw_data import TwData
from hjyy.storage import p12_festival as store
from hjyy.sync import p11_dmj_pve
from tests.unit import test_p12_festival as fixtures


def digest(names):
    return sha256(''.join(n + '\n' for n in sorted(names)).encode()).hexdigest()


class Gates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_locked_generation_has_no_duplicate_or_redirected_table(self):
        lock = tw_export.supplement_lock()
        actual = self.tw.rows.entries
        base = tw_export.catalog_files(m2=True)
        names = [name for group in lock.values() for name in group]
        self.assertEqual(len(names), len(set(names)))
        # M2DE has one byte-identical legacy copy. The live loader explicitly
        # selects EXTRA/move_speed, leaving 95 distinct base-only names.
        self.assertEqual(base.keys() & set(names), {'move_speed'})
        self.assertEqual(len(base.keys() - set(names)), 95)
        self.assertEqual(set(actual), base.keys() | set(names))
        self.assertEqual((len(lock), len(actual)), (134, 2639))
        letter = lock[tw_export.EW10C_SCLETTER.name]['scletter_setting']
        self.assertEqual(letter['source_ref'], 'HD/bin_table/index218#80')
        self.assertEqual(letter['sha256'], '0e617edc8bb2c9a29d6dad09efa2956f110803c47c67105f8cfa29a1f4a15809')
        self.assertEqual(self.tw.get('scletter_setting', 1)['agree_limit'], 8)
        bath = {**lock[tw_export.EW9C_BATH.name], **lock[tw_export.EW9C_WATER.name]}
        self.assertEqual({name: row['sha256'] for name, row in bath.items()}, {
            'bath_place': '7c79059532d41a3224e547dcc839a5aad66a47f82b5199f9510cc756cf0cd7da',
            'bath_perfume': 'b87befd4da590ed087744dfca1edf789148933ba40f496aa3bd8549b9bc169bc',
            'bath_water_8': 'dbc139f8d4ad44cc3090b074d09a92a3fc9887e698e4edf2adeeef36a3907f77',
        })
        for folder in tw_export.SUPPLEMENTS:
            self.assertFalse(any(p.is_symlink() for p in folder.rglob('*')), folder)
            for name, item in lock[folder.name].items():
                path = actual[name].path
                self.assertEqual(path.parent.parent, folder)
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), item['file_sha256'], name)
        for entry in actual.values():
            self.assertEqual(entry.path.resolve(), entry.path)
        self.assertEqual(sha256((ROOT / 'data/rpc_names.json').read_bytes()).hexdigest(),
                         '35bb3fc4e191a314a84ffc0df0346fdc00acbfec3c3e461a5a4d6d3b6ff07ab5')

    def test_live_ownership_and_all_registered_wire_forms(self):
        names = load_rpc_names(ROOT / 'data/rpc_names.json')
        catalog = RpcCatalog.load(tw_export.EXPORT)
        registry = Registry(names, catalog=catalog).current
        active, blocked, indirect = set(), set(), set()
        for owner, methods in registry.modules.items():
            for name, route in methods.items():
                self.assertNotIn(name, active | blocked)
                self.assertEqual(registry.by_index[calculate_rpc_index(name)], name)
                (blocked if route.handler is frozen.reject else active).add(name)
                row = catalog.get(name)
                if row is None:
                    self.assertTrue(reviewed_indirect(owner, name, route), name)
                    indirect.add(name)
                else:
                    self.assertIn('C2S', row.directions)
                    self.assertFalse(route.signatures - set(row.sampled_arities), name)
        self.assertEqual(blocked, set(frozen.DECLARATIONS))
        self.assertFalse(active & blocked)
        self.assertEqual(active | blocked, registry.by_name.keys())
        self.assertEqual((len(active), len(blocked), len(indirect)), (1646, 658, 49))
        self.assertEqual(len(registry.by_index), 2304)
        self.assertEqual(ACCOUNT_ONLY, {'fetch_used_names', 'get_chat_face_info', 'get_chat_nickname',
                                        'set_chat_nickname', 'account_reset_face_info'})
        self.assertEqual(ACCOUNT_CATALOG, ACCOUNT_ONLY | {'face_info_share', 'face_info_fetch_data'})
        self.assertTrue(ACCOUNT_CATALOG <= active)
        self.assertTrue(registry.by_name.keys().isdisjoint(rpc_router._INBOUND))
        self.assertEqual(len(rpc_router._INBOUND), 11)
        for index, name in registry.by_index.items():
            for entity, state, allowed in (('Account', 'CHARACTER_SELECT', name in ACCOUNT_CATALOG),
                                           ('PlayerAvatar', 'IN_GAME', name not in ACCOUNT_ONLY)):
                if allowed:
                    self.assertEqual(rpc_router.resolve(entity, state, index, members=registry), name)
                else:
                    with self.assertRaises(ValueError, msg=name):
                        rpc_router.resolve(entity, state, index, members=registry)

    def test_post_p11_priority_and_remaining_audit_sets(self):
        # Sorted UTF-8 names from the original audit_findings.json. Keep the
        # local scan out of the test dependencies and exclude P13 rejections.
        lock = tw_export.supplement_lock()
        live = Registry(load_rpc_names(ROOT / 'data/rpc_names.json'),
                        catalog=RpcCatalog.load(tw_export.EXPORT)).current
        a_tables = lock[tw_export.P12_CORE_GAPS.name].keys() | lock[tw_export.P12_CORE_PYC.name].keys()
        a_calls = set().union(*(live.modules['imp_p12_' + module] for module in
                                ('growth_trade', 'combat_dungeon', 'pvp_guild')))
        waves = ('b1', 'b2', 'b3', 'b4')
        b_tables = {n for g, rows in lock.items() if g.startswith(tuple(f'tw-typed-{w}-' for w in waves))
                    for n in rows}
        b_calls = {n for m, routes in live.modules.items() if m.startswith(tuple(f'imp_{w}_' for w in waves))
                   for n in routes}
        self.assertEqual((len(a_tables), len(b_tables), len(a_calls), len(b_calls)), (56, 558, 107, 519))
        self.assertTrue(a_tables.isdisjoint(b_tables))
        self.assertTrue(a_calls.isdisjoint(b_calls))
        self.assertTrue((a_calls | b_calls).isdisjoint(frozen.DECLARATIONS))
        self.assertIn('rpc_exchange_equip_jinwu', b_calls)
        self.assertEqual(digest(a_tables), '62e6252cdeb5b8825336df55c4ddd48c1e59f825212f4ebd02975e786304bea0')
        self.assertEqual(digest(a_calls), '28bb2b4aa376855272db2921c37d13709c781e7e7ac801164e1779dd8ac05640')
        self.assertEqual(digest(a_tables | b_tables), '41292dfc08b8fe485b25d67e8132bfe640698311a3b2f60fc536f8be8e6db1a8')
        self.assertEqual(digest((a_calls | b_calls) - {'rpc_exchange_equip_jinwu'}),
                         '34e0c77c81b2e4d1a116ea9ed5562793d7cf8f614da3a66c71bea5403b76cee2')
        self.assertEqual(digest(a_calls | b_calls), '75f4e429db92e454a91f5323556ffc62de68bcc1acec6b42f5002b14024c39da')

    def test_wave_b2_reviewed_scope_and_all_wire_forms(self):
        # Compare against the independent 302-call archive scan, including keyword order.
        groups = {g[12:]: entries for g, entries in tw_export.supplement_lock().items()
                  if g.startswith('tw-typed-b2-')}
        self.assertEqual({k: len(v) for k, v in groups.items()}, {
            'guild-force': 45, 'xingdang-jail': 32, 'zongmen': 28, 'pvp-social': 34, 'pyc': 1})
        tables = {n: v for entries in groups.values() for n, v in entries.items()}
        self.assertEqual(digest(tables), '99bb84fc2d468f8dc3cfd94d4b65f61106a879669e14a17a78dd803630091098')
        self.assertEqual(set(groups['pyc']), {'disciple_book_exp'})
        self.assertEqual(tables['disciple_book_exp']['key_type'], 'tuple')
        self.assertEqual(tw_export.SCRIPT_KEYS[tw_export.B2_PYC], ('tuple',))
        binary = [v['key_type'] for v in tables.values() if 'source' not in v]
        self.assertEqual((binary.count('int'), binary.count('str')), (129, 10))
        catalog = RpcCatalog.load(tw_export.EXPORT)
        names = load_rpc_names(ROOT / 'data/rpc_names.json')
        live = Registry(names, catalog=catalog).current
        owners = {k: v for k, v in live.modules.items() if k.startswith('imp_b2_')}
        self.assertEqual({k: len(v) for k, v in owners.items()}, {
            'imp_b2_guild_force': 78, 'imp_b2_xingdang_jail': 40,
            'imp_b2_zongmen': 28, 'imp_b2_pvp_social': 65})
        routes = {n: m for methods in owners.values() for n, m in methods.items()}
        self.assertEqual(len(routes), 211)
        self.assertEqual(digest(routes), '04255f501fb7c9c6ece35f5b0cbb1e01b220b6b1246649d5139b47fb5f7e27db')
        forms = []
        for name, method in routes.items():
            row = catalog.get(name)
            self.assertEqual(names[row.index], name)
            self.assertEqual(method.requires, 'catalog', name)
            self.assertIsNot(method.handler, frozen.reject)
            self.assertEqual(method.signatures, set(row.sampled_arities), name)
            forms.extend(f"{name} {n}:{','.join(keys)}" for n, keys in method.wire_signatures)
        self.assertEqual(len(forms), 212)
        self.assertEqual(digest(forms), '5a242a843e3a365e27294d4fdc3e63a70de2931fb44f5ec874c3e9300cf59705')

    def test_wave_b1_exact_scope_and_wire_signatures(self):
        # Independently frozen from the structural audit, not the registry.
        lock = tw_export.supplement_lock()
        tables = [n for g, rows in lock.items() if g.startswith('tw-typed-b1-') for n in rows]
        self.assertEqual(len(tables), 138)
        self.assertEqual(digest(tables), '10d7d4f4badbbec06a228a2312c2f2ddfd17170ac037e401c40badfacaec5143')
        catalog = RpcCatalog.load(tw_export.EXPORT)
        names = load_rpc_names(ROOT / 'data/rpc_names.json')
        live = Registry(names, catalog=catalog).current
        owners = {'imp_b1_skills_wuxue': 24, 'imp_b1_equip_combat': 47, 'imp_b1_bag_daily': 56}
        self.assertEqual({k: len(v) for k, v in live.modules.items() if k.startswith('imp_b1_')}, owners)
        routes = {k: method for owner in owners for k, method in live.modules[owner].items()}
        self.assertIn('rpc_exchange_equip_jinwu', routes)
        self.assertEqual(digest(routes.keys() - {'rpc_exchange_equip_jinwu'}),
                         '07ffb7abe8badeb38e81c6a032502e4127029beb58d3f39c15803b1d56f23c18')
        self.assertEqual(digest(routes), '3dbdfba499e98922f31f7a6ebc2b5425cc96bd14077618f8bb825b1999dedf82')
        for name, method in routes.items():
            row = catalog.get(name)
            self.assertEqual(names[row.index], name)
            self.assertEqual(method.requires, 'catalog', name)
            self.assertEqual(method.signatures, set(row.sampled_arities), name)
            self.assertIsNot(method.handler, frozen.reject)
        self.assertEqual(routes['buff_rpc_add'].signatures, {(1, 0), (3, 0)})
        self.assertCountEqual(routes['query_player_equips'].wire_signatures,
                              ((0, ('pid', 'callback', 'hostnum')), (0, ('pid', 'callback_id', 'hostnum'))))
        for name, keys in (('combat_report_skill_cue', ('eid', 'skill_seq', 'cue_seq', 'skill_id',
                                                       'cue_type', 'cue_data', 'pos', 'yaw')),
                           ('wanfa_do_event', ('mid', 'event', 'data'))):
            self.assertEqual(routes[name].wire_signatures, ((0, keys),))
            with self.assertRaises(ValueError):
                routes[name].match_keywords(0, {**dict.fromkeys(keys), 'reward': 1})
        self.assertEqual({n for n, (group, _) in frozen.DECLARATIONS.items()
                          if group == frozen.CAP_CATEGORY},
                         {'rpc_created_skill_by_seg', 'rpc_formation_activate', 'canbing_open_menu',
                          'rpc_equip_cuifeng'})

    def test_wave_b3_b4_exact_scope_and_wire_signatures(self):
        # Independent, sorted name digests from the original audit_findings data.
        lock = tw_export.supplement_lock()
        groups = {k: v for k, v in lock.items() if k.startswith(('tw-typed-b3-', 'tw-typed-b4-'))}
        tables = {n: item for group in groups.values() for n, item in group.items()}
        self.assertEqual((len(groups), len(tables)), (6, 280))
        self.assertEqual(digest(tables), '8e6080d2c131e22187565e932ea8980759519eeae07044d4fada88a2df3ecbb9')
        scripts = {name: item['key_type'] for name, item in tables.items()
                   if item.get('source', '').startswith('pyc_static:')}
        self.assertEqual(scripts, {'collect_main_task_story_npc_dialogs': 'str',
                                   'renwuzhi_card_link_reverse': 'tuple',
                                   'renwuzhi_card_miaowu_link_reverse': 'tuple',
                                   'connected_spaces': 'int', 'makeup_school': 'tuple'})
        self.assertEqual(scripts.keys(), groups['tw-typed-b3-pyc'].keys())
        binary = [item['key_type'] for n, item in tables.items() if n not in scripts]
        self.assertEqual((binary.count('int'), binary.count('str')), (264, 11))
        catalog = RpcCatalog.load(tw_export.EXPORT)
        names = load_rpc_names(ROOT / 'data/rpc_names.json')
        live = Registry(names, catalog=catalog).current
        owners = {'imp_b3_jianghu_story': 46, 'imp_b3_collect_look': 50,
                  'imp_b3_scene_interact': 72, 'imp_b4_scenes_team_login': 13}
        self.assertEqual({k: len(v) for k, v in live.modules.items()
                          if k.startswith(('imp_b3_', 'imp_b4_'))}, owners)
        routes = {n: method for owner in owners for n, method in live.modules[owner].items()}
        self.assertEqual(digest(routes), 'c57456cf05f5455e284c2ca5faa969903cb6a8947380a8d96f8c7737bc4e1d5a')
        for name, method in routes.items():
            row = catalog.get(name)
            self.assertEqual(names[row.index], name)
            self.assertEqual(method.requires, 'catalog', name)
            self.assertEqual(method.signatures, set(row.sampled_arities), name)
            self.assertIsNot(method.handler, frozen.reject)
        for name, keys in (('rpc_stop_prologue', ('prologue_id',)),
                           ('rpc_check_cutscene_in_team', ('cutscene_no',)),
                           ('call_other_team_members', ('rpc_name', 'args', 'kwargs')),
                           ('navigate_get_pos', ('id', 'callback_id')),
                           ('navigate_get_pos_speed', ('id', 'callback_id'))):
            self.assertIn((0, keys), routes[name].wire_signatures)
            with self.assertRaises(ValueError):
                routes[name].match_keywords(0, {**dict.fromkeys(keys), 'extra': 1})

    def test_all_instances_and_level_seal(self):
        guides = self.tw.rows['instance_guide']
        practice = {k for k, v in guides.items() if '修习一' in v.get('instance_name', '')
                    and v.get('level_limit', 130) <= 129}
        self.assertEqual(practice, {*range(2146, 2157), 2159, 2160, 2193})
        raids = {2081, 2082, 2084, 2126, 2127}
        five = {2040, 2041, 2042, 2050, 2060, 2070, 2085, 2090, 2091, 2092}
        self.assertEqual(dungeon.SUPPORTED_SPACENOS, raids | five)
        self.assertFalse(practice & (raids | five))
        for n in raids | five:
            self.assertEqual(guides[n]['member_limit'], 10 if n in raids else 5)
            self.assertLessEqual(guides[n]['level_limit'], 129)
        self.assertEqual(level_cap.HARD_CAP, 129)
        for n in (70, 89, 100, 109, 129, 130):
            base = dict(level=n - 1, exp=self.tw.level_start(n) - 1)
            level_cap.grant_exp_capped(self.tw, base, 1, 129)
            self.assertEqual((base['level'], base['exp']), (min(n, 129), self.tw.level_start(n) - (n == 130)))
        for n, row in self.tw.rows['gameplay_opening_rule'].items():
            if row.get('level', 0) >= 130:
                self.assertFalse(skill_panel.can_acknowledge(self.tw, {'base': base}, n), n)

    def test_matrix_and_server_draft_policy(self):
        catalog = Catalog(self.tw)
        report = catalog.matrix(details=True)
        self.assertEqual(report, Catalog(self.tw).matrix(details=True))
        self.assertEqual((len(report['entries']), len(report['activities'])), (114, 1195))
        self.assertEqual(report['missing'], [155, 159, 160, 163, 571, 708, 913, 915, 942])
        for mode in report['missing']:
            entry = next(k for k, v in report['entries'].items() if mode in v['modes'])
            with self.assertRaises(InvalidPlan):
                catalog.validate(entry, [mode])
        # Only the GM can select slots. Never admit disabled modes or accept
        # invented quota keys, overlapping grace periods or client prices.
        for slot in (fixtures.window(1006, [671]), fixtures.window(1003, [552]),
                     fixtures.window(dynamic_limits={3024007: 1}), fixtures.window(price=0)):
            with self.assertRaises(InvalidPlan):
                Window.parse(catalog, slot)
        with self.assertRaises(InvalidPlan):
            rotation(catalog, [fixtures.window(), fixtures.window(84, [968])])
        w = Window.parse(catalog, fixtures.window())
        self.assertEqual([w.phase(t) for t in (w.start_ts - 1, w.start_ts, w.end_ts, w.exchange_until)],
                         ['not_started', 'running', 'exchange_only', 'ended'])
        self.assertTrue({'batch_id', 'server_limits', 'revision'}.isdisjoint(w.public(catalog, w.start_ts)))

    def test_every_paid_slot_one_coin_short_is_read_only(self):
        state = {'base': {'gold': 0}}
        for n in range(1, 7):
            fee = self.tw.get('life_suit_unlock_cost', n).get('fee', 0)
            if fee:
                state['base']['gold'] = fee - 1
                before = deepcopy(state)
                self.assertEqual(life_skills.open_suit_fangan(state, self.tw), life_skills.FANGAN_NO_GOLD)
                self.assertEqual(state, before)
            state['base']['gold'] = fee
            self.assertEqual(life_skills.open_suit_fangan(state, self.tw), 0)
            self.assertEqual(state['base']['gold'], 0)

    def test_rollover_reentry_and_stale_week_do_not_duplicate_mail(self):
        old = dmj.week_start(self.tw, fixtures.START)
        char = SimpleNamespace(id=new_id())
        player = SimpleNamespace(session=SimpleNamespace(char=char))
        world = SimpleNamespace(tw=self.tw)
        state = p11_dmj_pve.restore(dict(base=dict(level=109)))
        for mode in dmj.TRIALS:
            state[mode].update(_week_start=old, _earned_level=1, _earned_tier=1, trial_week_max_level=1,
                               duanwei=1)
        letters = []
        for stamp in (old + 604800, old + 604800, old, old + 1209600):
            dmj._weekly(world, player, state, letters, stamp, 1)
            self.assertEqual(len(letters), 2)
            self.assertEqual({r['idempotency_key'] for r in letters},
                             {f'p11:{char.id.hex()}:week:{old}:{mode}' for mode in dmj.TRIALS})

    def test_last_stock_stale_reader_cannot_write_receipt(self):
        with TemporaryDirectory() as tmp:
            db = sqlite3.connect(Path(tmp) / 'stock.db')
            try:
                db.executescript((ROOT / 'migrations/015_p12_festival.sql').read_text())
                plan = rotation(Catalog(self.tw), [fixtures.window(84, [968], server_limits={3024001: 1})])
                current, _ = store.publish(db, 'stock', 1, 'new', plan, fixtures.START, lambda _: None)
                pub = current['stock']
                buyers = [new_id(), new_id()]
                pending = [store.read(db, pub, 84, k) for k in buyers]
                for change in pending:
                    change.add('stock', 3024001, 1, shared=True)
                def buy(i):
                    with db:
                        db.execute('BEGIN IMMEDIATE')
                        pending[i].commit(db, buyers[i], 'buy', rules.SHOP, 3024001, fixtures.START, '{}')
                buy(0)
                with self.assertRaises(InvalidPlan):
                    buy(1)
                self.assertIsNone(store.prior(db, pub, 84, buyers[1], 'buy'))
                self.assertEqual(store.read(db, pub, 84, buyers[1]).get('stock', 3024001, shared=True), 1)
            finally:
                db.close()


class Sessions(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_releases_role_even_on_cancelled_logout(self):
        entered, closed = asyncio.Event(), asyncio.Event()
        async def save_positions(_):
            entered.set()
            await asyncio.Event().wait()
        async def close():
            closed.set()

        char = SimpleNamespace(id=new_id(), position=(), yaw=0)
        app = SimpleNamespace(world=None, space=SimpleNamespace(occupants={char.id: char}),
                              db=SimpleNamespace(save_positions=save_positions),
                              logs=SimpleNamespace(write=lambda *a, **kw: None))
        session = Session(app, SimpleNamespace(close=close))
        session.char = char
        async with asyncio.timeout(2):
            cleanup = asyncio.create_task(session.cleanup())
            await entered.wait()
            self.assertIn(char.id, app.space.occupants)
            cleanup.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await cleanup
        self.assertNotIn(char.id, app.space.occupants)
        self.assertTrue(closed.is_set())


class DrawReplay(unittest.IsolatedAsyncioTestCase):
    # Reuse the seeded festival fixture, not its test methods.
    setUpClass = classmethod(fixtures.Festival.setUpClass.__func__)
    asyncSetUp = fixtures.Festival.asyncSetUp
    player, edit = fixtures.Festival.player, fixtures.Festival.edit
    create, entity = fixtures.Festival.create, fixtures.Festival.entity
    connect, load = fixtures.Festival.connect, fixtures.Festival.load
    operate, relogin = fixtures.Festival.operate, fixtures.Festival.relogin
    state = fixtures.Festival.state

    async def test_draw_read_after_reconnect_does_not_advance_rng(self):
        await self.engine.publish('cloth', 1, **fixtures.window(84, [974]))
        result, receipt = await self.operate(self.a, rules.DRAW, 1, key='draw')
        self.assertIsNotNone(receipt)
        before, rng = self.state(self.a), self.engine.rng.getstate()
        self.a = await self.relogin(self.a)
        again, pending = await self.operate(self.a, rules.DRAW, 1, key='draw')
        self.assertEqual((again, pending), (result, None))
        self.assertEqual(self.engine.rng.getstate(), rng)
        self.assertEqual(self.state(self.a), before)
