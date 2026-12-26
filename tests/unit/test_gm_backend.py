"""Unit tests for Web GM auth, audit log, read-only DB browser, and TW catalog index."""
from contextlib import closing
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import stat
import tempfile
import unittest

from hjyy.gm import GmService, db_view
from hjyy.gm.audit import AuditLog
from hjyy.gm.catalog import GmCatalog
from hjyy.gm.security import CSRF_HEADER, SESSION_COOKIE, TOKEN_HEADER, GmAuth
from hjyy.gm.service import (
    _equipment_detail, _potential_summary, _skills_detail, _social_summary,
)


class GmAuthTests(unittest.TestCase):
    def test_host_origin_and_cookie_csrf_checks(self):
        auth = GmAuth(port=19080)
        self.assertTrue(auth.check_host({'host': '127.0.0.1:19080'}))
        self.assertTrue(auth.check_host({'host': 'localhost:19080'}))
        self.assertFalse(auth.check_host({'host': '192.0.2.5:19080'}))
        self.assertFalse(auth.check_host({'host': 'evil.example:19080'}))
        self.assertTrue(auth.check_origin({}))
        self.assertTrue(auth.check_origin({'origin': 'http://127.0.0.1:19080'}))
        self.assertFalse(auth.check_origin({'origin': 'http://evil.example'}))

        self.assertFalse(auth.authenticate({})[0])
        self.assertTrue(auth.authenticate({TOKEN_HEADER: auth.launch_token}, mutating=True)[0])
        self.assertFalse(auth.authenticate({TOKEN_HEADER: 'wrong'}, mutating=True)[0])

        session = auth.issue_session()
        cookie_headers = {'cookie': f'{SESSION_COOKIE}={session.session_id}'}
        self.assertTrue(auth.authenticate(cookie_headers, mutating=False)[0])
        self.assertFalse(auth.authenticate(cookie_headers, mutating=True)[0])
        ok, got = auth.authenticate({**cookie_headers, CSRF_HEADER: session.csrf_token}, mutating=True)
        self.assertTrue(ok)
        self.assertIs(got, session)


class AuditLogTests(unittest.TestCase):
    def test_records_bounded_memory_and_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = AuditLog(Path(tmp), max_memory=2)
            log.record(action='lv', target_guid=1, summary='设置等级 → 2', ok=True, elapsed_ms=1.25, revision=3)
            log.record(action='hp', target_guid=1, summary='设置生命值 → 42', ok=True, elapsed_ms=0.8, revision=4)
            log.record(action='bad', target_guid=None, summary='非法操作', ok=False, elapsed_ms=0.2, error='bad')
            recent = log.recent(10)
            self.assertEqual([r['action'] for r in recent], ['bad', 'hp'])
            lines = log.path.read_text(encoding='utf8').strip().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertEqual(json.loads(lines[-1])['error'], 'bad')
            mode = stat.S_IMODE(os.stat(log.path).st_mode)
            self.assertEqual(mode & 0o077, 0)


class DbViewTests(unittest.TestCase):
    def test_read_only_never_creates_missing_db_and_reads_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / 'absent.sqlite3'
            self.assertFalse(db_view.read_overview(missing)['exists'])
            self.assertFalse(missing.exists())

            db_path = root / 'sample.sqlite3'
            pid = bytes.fromhex('0102030405060708090a0b0c')
            aid = bytes.fromhex('a1a2a3a4a5a6a7a8a9aaabac')
            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.executescript('''
                    CREATE TABLE schema_versions(version INTEGER PRIMARY KEY);
                    INSERT INTO schema_versions VALUES (1), (2);
                    CREATE TABLE accounts(id BLOB PRIMARY KEY, local_uid TEXT, created_at INTEGER, last_login_at INTEGER, status INTEGER);
                    CREATE TABLE avatars(id BLOB PRIMARY KEY, account_id BLOB, server_id INTEGER, nickname TEXT,
                        level INTEGER, school INTEGER, body_type INTEGER, spaceno INTEGER,
                        pos_x REAL, pos_y REAL, pos_z REAL, yaw REAL, created_at INTEGER, last_login_at INTEGER, remove_ts INTEGER);
                    CREATE TABLE sync_state(entity BLOB PRIMARY KEY, schema_version INTEGER, revision INTEGER, document TEXT);
                    CREATE TABLE sync_results(entity BLOB, operation TEXT, revision INTEGER, result BLOB, delivered INTEGER);
                ''')
                conn.execute('INSERT INTO accounts VALUES (?,?,?,?,?)', (aid, 'test_user_001', 1, 2, 1))
                conn.execute('INSERT INTO avatars VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                             (pid, aid, 1001, '阿青', 40, 1, 1, 74, 416.6, 58.1, 324.0, 0.5, 1, 2, 0))
                doc = json.dumps({'map': [['base', {'map': [['level', 40]]}]]})
                conn.execute('INSERT INTO sync_state VALUES (?,?,?,?)', (pid, 2, 9, doc))
                conn.execute('INSERT INTO sync_results VALUES (?,?,?,?,?)', (pid, 'op1', 9, b'lv', 1))

            ov = db_view.read_overview(db_path)
            self.assertTrue(ov['exists'])
            self.assertEqual(ov['schema_versions'], [1, 2])
            self.assertEqual(ov['tables']['avatars'], 1)
            avatars = db_view.read_avatars(db_path)
            self.assertEqual(avatars[0]['nickname'], '阿青')
            self.assertEqual(avatars[0]['sync_revision'], 9)
            detail = db_view.read_avatar_detail(db_path, pid.hex())
            self.assertEqual(detail['checkpoint']['revision'], 9)
            self.assertEqual(detail['checkpoint']['state']['base']['level'], 40)
            self.assertEqual(detail['recent_results'][0]['delivered'], True)


class GmCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = GmCatalog()

    def test_tw_view_and_mount_sources(self):
        outfit = self.catalog.detail('equip_views', '176')['links']['outfit_info']
        self.assertIn(202043, outfit['verified_items'])
        suit = self.catalog.detail('equip_view_suits', '43')['links']['suit_views']
        self.assertIn(176, {part['view_no'] for part in suit})
        ride = self.catalog.detail('ride_data', '39')
        self.assertEqual(ride['data']['stuff_no'], 206043)
        unlocks = ride['links']['mount_unlocks']
        self.assertEqual(unlocks['table'], 'mount_stuffs')
        self.assertTrue(unlocks['found'])
        self.assertEqual(unlocks['stuff_nos'], [206043, 206083])
        self.assertEqual({item['no'] for item in unlocks['items']}, {206043, 206083})
        self.assertTrue(all(item['name'] for item in unlocks['items']))
        self.assertTrue(all(item['source'] == 'stuff_items' for item in unlocks['items']))
        missing = self.catalog.detail('ride_data', '17')['links']['mount_unlocks']
        self.assertFalse(missing['found'])
        self.assertEqual((missing['stuff_nos'], missing['items']), ([], []))
        self.assertEqual(self.catalog.search('ride_data', '桃花驹')['items'][0]['key'], '39')

    def test_real_chinese_search_and_detail_across_tw_tables(self):
        cats = {c['id']: c['count'] for c in self.catalog.categories()}
        self.assertGreater(cats['stuff_items'], 20000)
        self.assertGreater(cats['scene_info'], 1000)
        self.assertEqual(cats['school_show'], 10)
        self.assertEqual(cats['rpc'], 6787)

        res = self.catalog.search('scene_info', '玄沙舵')
        self.assertTrue(any(it['key'] == '74' and it['name'] == '玄沙舵' for it in res['items']))
        detail = self.catalog.detail('scene_info', '74')
        self.assertEqual(detail['data']['name'], '玄沙舵')
        self.assertEqual(detail['links']['scene_summary']['scene'], 74)

        items = self.catalog.search('stuff_items', '313001')
        self.assertEqual(items['items'][0]['key'], '313001')
        self.assertTrue(items['items'][0]['name'])
        self.assertNotIn('#E', items['items'][0]['subtitle'])
        raw_item = self.catalog.detail('stuff_items', '313001')
        self.assertIn('name', raw_item['data'])

        mobs = self.catalog.scene_monster_points(2104, '慕启明')
        self.assertTrue(mobs['exists'])
        self.assertGreaterEqual(mobs['total'], 1)
        self.assertEqual(mobs['items'][0]['monster_no'], 3061)

        npcs = self.catalog.scene_npc_points(74, only_spawnable=True)
        self.assertTrue(npcs['exists'])
        self.assertGreaterEqual(npcs['total'], 1)

        rpc = self.catalog.search('rpc', 'fetch_task')
        self.assertTrue(any(it['key'] == 'fetch_task' for it in rpc['items']))
        rpc_detail = self.catalog.detail('rpc', 'fetch_task')
        self.assertIn('C2S', rpc_detail['data']['directions'])


class GmObservationHelperTests(unittest.TestCase):
    @staticmethod
    def fake_catalog(rows):
        class FakeCatalog:
            tw = SimpleNamespace(rows=rows)

            @staticmethod
            def item_name(item_no):
                for table in ('equips', 'stuff_items'):
                    row = rows.get(table, {}).get(item_no)
                    if row:
                        return row.get('name'), table
                return None, None
        return FakeCatalog()

    def test_equipment_detail_includes_gems_refine_and_worn_slot(self):
        cat = self.fake_catalog({
            'equips': {101172: {'name': '震岳剑', 'subtype': 1}},
            'stuff_items': {303002: {'name': '1级天河石'}},
        })
        state = {
            'equips_data': {
                'aaaa': {
                    'No': 101172, 'enhance_level': 2, 'power': 18,
                    'refine_info': {1: [10, 5], 2: [11, 6]},
                    'diamond_info': {1: 303002},
                },
            },
            'equip_stuffs_data': {
                'capacity': 40,
                'bbbb': {'No': 101172, 'index': 3, 'BASE_ATTR': {}, 'BASE_ATTR_RATE': {}},
            },
        }
        self.assertEqual(_equipment_detail(state, cat), [
            {
                'id': 'aaaa', 'no': 101172, 'name': '震岳剑', 'worn': True, 'slot': 1,
                'enhance_level': 2, 'refine_count': 2,
                'diamonds': [{'slot': 1, 'no': 303002, 'name': '1级天河石'}], 'power': 18,
            },
            {
                'id': 'bbbb', 'no': 101172, 'name': '震岳剑', 'worn': False, 'slot': 3,
                'enhance_level': 0, 'refine_count': 0, 'diamonds': [], 'power': 0,
            },
        ])

    def test_skills_detail_uses_panel_order_and_keeps_optional_exp(self):
        cat = self.fake_catalog({
            'avatar_skill_base': {101: {'name': '鸣剑诀'}, 123: {'name': '快雪时晴'}},
            'skill_panel': {
                (1, 0): {'default_skill': 101},
                (1, 9): {'default_skill': 123},
            },
        })
        state = {
            'base': {'school': 1},
            'skills': {
                'slot': [101],
                101: {'skill_id': 101, '_level': 3},
                123: {'skill_id': 123, '_level': 5, 'exp': 7},
            },
        }
        self.assertEqual(_skills_detail(state, cat), [
            {'no': 101, 'name': '鸣剑诀', 'level': 3, 'exp': None, 'in_slot': True},
            {'no': 123, 'name': '快雪时晴', 'level': 5, 'exp': 7, 'in_slot': False},
        ])

    def test_potential_summary_is_defensive_and_normalizes_maps(self):
        self.assertEqual(_potential_summary({}), {'available': False})
        self.assertEqual(_potential_summary({'base': {}}), {'available': False})
        summary = _potential_summary({'base': {
            'total_potential_point': 50,
            'used_potential_plan': 1,
            'last_potential_plan': 0,
            'wash_time': 2,
            'exp_potential': 5,
            'open_potential_plan': {1: True},
            'potential_plan': {0: {'STR': 10}, 1: {'CON': 20}},
            'potential_point': {0: 40, 1: 30},
            'diamond': 3,
            'free_diamond': 4,
        }})
        self.assertTrue(summary['available'])
        self.assertEqual(summary['total_potential_point'], 50)
        self.assertEqual(summary['used_potential_plan'], 1)
        self.assertEqual(summary['wash_time'], 2)
        self.assertEqual(summary['potential_plan'], {'0': {'STR': 10}, '1': {'CON': 20}})
        self.assertEqual(summary['potential_point'], {'0': 40, '1': 30})
        self.assertEqual(summary['open_potential_plan'], {'1': True})
        self.assertEqual((summary['diamond'], summary['free_diamond']), (3, 4))

    def test_social_summary_reads_team_directory_without_mutation(self):
        wire = b'0123456789abcdef01234567'
        player = SimpleNamespace(actor=SimpleNamespace(entity=SimpleNamespace(wire_id=wire)))
        world = SimpleNamespace(teams=SimpleNamespace(by_member={}))
        self.assertEqual(_social_summary(world, player), {'in_team': False})
        team = SimpleNamespace(leader=wire, slots=[wire, b'', b''], base={'target': 3})
        world.teams.by_member[wire] = team
        self.assertEqual(_social_summary(world, player), {
            'in_team': True, 'is_leader': True, 'capacity': 3,
            'member_count': 1, 'target': 3,
        })


class GmServiceOfflineTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_service_refuses_new_actions_and_dump(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = GmService(mode='offline', repo_root=Path(tmp))
            self.assertFalse(svc.live)
            payloads = (
                {'action': 'chapter_status'},
                {'action': 'chapter_replay'},
                {'action': 'chapter_side_19080'},
                {'action': 'outfit_inspect', 'suit_id': 43},
                {'action': 'outfit_grant_suit', 'suit_id': 43},
                {'action': 'reservation', 'scene': 5, 'serial': 10006},
                {'action': 'unreservation', 'scene': 5, 'serial': 10006},
                {'action': 'stack_split', 'source': 1, 'split': 2, 'target': 2},
                {'action': 'stack_move', 'source': 1, 'target': 2},
                {'action': 'stack_merge', 'source': 1, 'target': 2},
                {'action': 'preset_growth_lab'},
                {'action': 'grant_money_cap', 'currency': 'gold', 'amount': 100},
            )
            for payload in payloads:
                with self.subTest(action=payload['action']):
                    with self.assertRaisesRegex(RuntimeError, '离线只读模式'):
                        await svc.run_action(payload)
            with self.assertRaisesRegex(RuntimeError, '离线只读模式'):
                await svc.player_dump(1)


if __name__ == '__main__':
    unittest.main()
