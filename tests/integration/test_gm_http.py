"""Loopback HTTP integration tests for GmServer in offline and live world modes."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from hjyy.gm import GmServer, GmService
from hjyy.gm.security import CSRF_HEADER, SESSION_COOKIE, TOKEN_HEADER
from hjyy.services import equipment as equipment_service
from hjyy.services.console import Console
from hjyy.sync.schema import View
from tests.e2e.world_case import WorldCase


async def raw_http(port: int, method: str, target: str, *, headers=None, body: bytes = b''):
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    try:
        hdrs = {'Host': f'127.0.0.1:{port}', 'Connection': 'close'}
        if body:
            hdrs['Content-Length'] = str(len(body))
        if headers:
            hdrs.update(headers)
        lines = [f'{method} {target} HTTP/1.1'] + [f'{k}: {v}' for k, v in hdrs.items()]
        writer.write(('\r\n'.join(lines) + '\r\n\r\n').encode('latin1') + body)
        await writer.drain()
        raw = await reader.read()
        head_raw, _, payload = raw.partition(b'\r\n\r\n')
        head_lines = head_raw.decode('latin1').split('\r\n')
        status = int(head_lines[0].split(' ')[1])
        resp_headers = {}
        for line in head_lines[1:]:
            k, v = line.split(':', 1)
            resp_headers[k.strip().lower()] = v.strip()
        return status, resp_headers, payload
    finally:
        writer.close()
        await writer.wait_closed()


class GmOfflineHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_security_csp_offline_catalog_and_readonly_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = GmService(mode='offline', repo_root=Path(tmp))
            async with GmServer(svc, port=0) as gm:
                # Bad Host blocked.
                status, _, _ = await raw_http(gm.port, 'GET', '/', headers={'Host': 'evil.local:1'})
                self.assertEqual(status, 403)

                # Static HTML has strict CSP without unsafe-inline.
                status, hdrs, body = await raw_http(gm.port, 'GET', '/')
                self.assertEqual(status, 200)
                self.assertIn("script-src 'self'", hdrs['content-security-policy'])
                self.assertNotIn('unsafe-inline', hdrs['content-security-policy'])
                self.assertIn(b'id="authGate"', body)

                # Path traversal blocked.
                status, _, _ = await raw_http(gm.port, 'GET', '/../../etc/passwd')
                self.assertEqual(status, 404)

                # Unauthenticated API returns 401.
                status, _, _ = await raw_http(gm.port, 'GET', '/api/overview')
                self.assertEqual(status, 401)

                # Query token exchanges for HttpOnly SameSite=Strict cookie.
                status, hdrs, _ = await raw_http(gm.port, 'GET', f'/?token={gm.auth.launch_token}')
                self.assertEqual(status, 302)
                self.assertEqual(hdrs['location'], '/')
                cookie = hdrs['set-cookie']
                self.assertIn('HttpOnly', cookie)
                self.assertIn('SameSite=Strict', cookie)
                sid_pair = cookie.split(';', 1)[0]
                self.assertTrue(sid_pair.startswith(SESSION_COOKIE + '='))

                # Cookie auth works on GET, gets CSRF token.
                status, _, data = await raw_http(gm.port, 'GET', '/api/session',
                                                 headers={'Cookie': sid_pair})
                self.assertEqual(status, 200)
                sess = json.loads(data)
                self.assertFalse(sess['live'])
                csrf = sess['csrf']

                # Mutating POST without CSRF is rejected with 403.
                status, _, _ = await raw_http(
                    gm.port, 'POST', '/api/action',
                    headers={'Cookie': sid_pair, 'Content-Type': 'application/json'},
                    body=b'{"action":"lv","level":2}',
                )
                self.assertEqual(status, 403)

                # Bad Origin rejected with 403.
                status, _, _ = await raw_http(
                    gm.port, 'POST', '/api/action',
                    headers={'Cookie': sid_pair, CSRF_HEADER: csrf,
                             'Origin': 'http://attacker.example', 'Content-Type': 'application/json'},
                    body=b'{"action":"lv","level":2}',
                )
                self.assertEqual(status, 403)

                # Valid CSRF POST in offline mode returns 409 Conflict.
                status, _, data = await raw_http(
                    gm.port, 'POST', '/api/action',
                    headers={'Cookie': sid_pair, CSRF_HEADER: csrf,
                             'Content-Type': 'application/json'},
                    body=b'{"action":"lv","level":2}',
                )
                self.assertEqual(status, 409)
                self.assertIn('离线只读模式', json.loads(data)['error'])

                # Catalog search works offline via cookie auth.
                status, _, data = await raw_http(
                    gm.port, 'GET', '/api/catalog/search?category=school_show&q=',
                    headers={'Cookie': sid_pair},
                )
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(data)['data']['total'], 10)

    async def test_offline_rejects_v2_actions_and_exposes_mount_unlocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = GmService(mode='offline', repo_root=Path(tmp))
            async with GmServer(svc, port=0) as gm:
                status, hdrs, _ = await raw_http(
                    gm.port, 'GET', f'/?token={gm.auth.launch_token}')
                self.assertEqual(status, 302)
                sid_pair = hdrs['set-cookie'].split(';', 1)[0]
                status, _, data = await raw_http(
                    gm.port, 'GET', '/api/session', headers={'Cookie': sid_pair})
                self.assertEqual(status, 200)
                csrf = json.loads(data)['csrf']
                headers = {'Cookie': sid_pair, CSRF_HEADER: csrf,
                           'Content-Type': 'application/json'}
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
                        status, _, data = await raw_http(
                            gm.port, 'POST', '/api/action', headers=headers,
                            body=json.dumps(payload).encode('utf8'),
                        )
                        self.assertEqual(status, 409, data)
                        self.assertIn('离线只读模式', json.loads(data)['error'])

                # New POST paths must not bypass auth or CSRF.
                status, _, _ = await raw_http(
                    gm.port, 'POST', '/api/action',
                    headers={'Cookie': sid_pair, 'Content-Type': 'application/json'},
                    body=b'{"action":"outfit_grant_suit","suit_id":43}',
                )
                self.assertEqual(status, 403)

                status, _, data = await raw_http(
                    gm.port, 'GET', '/api/catalog/detail?category=ride_data&key=39',
                    headers={'Cookie': sid_pair},
                )
                self.assertEqual(status, 200)
                unlocks = json.loads(data)['data']['links']['mount_unlocks']
                self.assertEqual(unlocks['stuff_nos'], [206043, 206083])
                self.assertTrue(all(item['name'] for item in unlocks['items']))


    async def test_v3_growth_controls_use_safe_dom_and_expose_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = GmService(mode='offline', repo_root=Path(tmp))
            async with GmServer(svc, port=0) as gm:
                status, headers, body = await raw_http(gm.port, 'GET', '/app.js')
                self.assertEqual(status, 200)
                self.assertIn('javascript', headers['content-type'])
                script = body.decode('utf8')
                for forbidden in ('innerHTML', 'insertAdjacentHTML', 'eval(', 'new Function'):
                    self.assertNotIn(forbidden, script)
                for needed in (
                    'equipment_detail', 'skills_detail', 'potential_summary', 'social_summary',
                    '穿戴与装备养成', '武学与绝学心得', '潜能加点面板', '队伍状态',
                    '备齐 68 级测试环境', 'window.confirm', 'preset_growth_lab',
                    'grant_money_cap', '10,000', '50,000', '100,000',
                ):
                    self.assertIn(needed, script)


class GmLiveHttpTests(WorldCase):
    async def test_gm_requires_isolation_before_opening_game_db(self):
        from scripts import serve_lab
        with self.assertRaisesRegex(ValueError, '隔离'):
            await serve_lab.main(catalog=True, gm_port=19080)

    async def test_tw_grants_persist_and_scene_controls_use_current_world(self):
        self.config = replace(self.config, catalog_items=True, auto_chapter=True, chat_tariff=True)
        await self.start()
        console = Console(self.world, test_balances=True, chat_controls=True, test_settlement=True)
        svc = GmService(app=self.server, console=console, mode='catalog-copy', repo_root=self.root)
        async with GmServer(svc, port=0) as gm:
            headers = {TOKEN_HEADER: gm.auth.launch_token, 'Content-Type': 'application/json'}

            async def request(path, **action):
                body = json.dumps(action).encode() if action else b''
                status, _, response = await raw_http(gm.port, 'POST' if action else 'GET',
                                                      '/api/' + path, headers=headers, body=body)
                self.assertEqual(status, 200, response)
                return json.loads(response)

            async with self.client() as client:
                player = await self.enter(client)
                guid = player.actor.guid
                self.assertTrue((await request('overview'))['data']['flags']['auto_chapter'])
                status, _, _ = await raw_http(gm.port, 'GET', '/api/db?db=catalog', headers=headers)
                self.assertEqual(status, 403)
                for number in (313001, 202043, 206043, 303002):
                    await request('action', action='add', guid=guid, item_no=number, qty=1)
                await request('action', action='equip', guid=guid, equip_no=101172)
                await request('action', action='fixture', guid=guid, currency='gold', amount=50000)
                exp = self.world.tw.level_start(40)
                await request('action', action='exp', guid=guid, amount=exp)
                await request('action', action='monster', scene=2104, serial=1)
                self.assertEqual((await request('scene?scene_id=2104'))['data']['monsters'][0]['template'], 3061)
                self.assertFalse((await request('scene?scene_id=74'))['data']['monsters'])
                entry, = (await request('players'))['data']['players']
                self.assertEqual((entry['level'], entry['equipment_count'], entry['gem_stacks']), (40, 1, 1))
                self.assertEqual((await request('db'))['data']['selected_key'], 'active')
            await self.wait_empty()
            async with self.client() as client:
                player = await self.enter(client)
                dump = (await request(f'player/dump?guid={player.actor.guid}'))['data']
                self.assertEqual((dump['gold'], dump['exp']), (50000, exp))
                self.assertEqual({v['no'] for v in dump['normal_items_named']}, {313001, 202043, 206043})
                self.assertEqual(dump['diamond_items_named'][0]['no'], 303002)
                self.assertIn(101172, [x['No'] for x in client.properties['equip_stuffs_data'].values()
                                       if isinstance(x, dict)])

    async def test_live_player_actions_commands_and_audit(self):
        self.config = replace(self.config, chat_tariff=True)
        await self.start()
        self.admin = Console(self.world, test_inventory=True, test_actions=True,
                             test_balances=True, chat_controls=True)
        svc = GmService(app=self.server, console=self.admin, mode='lab-test', repo_root=self.root)
        async with GmServer(svc, port=0) as gm, self.client() as client:
            player = await self.enter(client, 1, name='测试侠客')
            guid = player.actor.guid
            hdrs = {TOKEN_HEADER: gm.auth.launch_token, 'Content-Type': 'application/json'}

            status, _, data = await raw_http(gm.port, 'GET', '/api/overview', headers=hdrs)
            self.assertEqual(status, 200)
            ov = json.loads(data)['data']
            self.assertTrue(ov['live'])
            self.assertEqual(ov['counts']['online'], 1)

            status, _, data = await raw_http(gm.port, 'GET', '/api/players', headers=hdrs)
            self.assertEqual(status, 200)
            plist = json.loads(data)['data']['players']
            self.assertEqual(plist[0]['guid'], guid)
            self.assertEqual(plist[0]['nickname'], '测试侠客')

            # Level, HP, fixture balance, weapon toggle via /api/action.
            for payload in (
                {'action': 'lv', 'guid': guid, 'level': 3},
                {'action': 'hp', 'guid': guid, 'hp': 42},
                {'action': 'weapon', 'guid': guid, 'hidden': 1},
                {'action': 'fixture', 'guid': guid, 'currency': 'gold', 'amount': 2500},
                {'action': 'mute', 'guid': guid, 'enabled': 1},
                {'action': 'gm', 'guid': guid, 'enabled': 1},
            ):
                st, _, resp = await raw_http(gm.port, 'POST', '/api/action',
                                             headers=hdrs, body=json.dumps(payload).encode('utf8'))
                self.assertEqual(st, 200, resp.decode('utf8'))
                self.assertTrue(json.loads(resp)['ok'])

            status, _, data = await raw_http(gm.port, 'GET', f'/api/player/dump?guid={guid}', headers=hdrs)
            self.assertEqual(status, 200)
            dump = json.loads(data)['data']
            self.assertEqual(dump['level'], 3)
            self.assertEqual(dump['hp'], 42)
            self.assertTrue(dump['hide_weapon'])
            self.assertEqual(dump['gold'], 2500)

            # @quit is explicitly refused via Web GM.
            status, _, data = await raw_http(
                gm.port, 'POST', '/api/command', headers=hdrs,
                body=json.dumps({'line': '@quit'}).encode('utf8'),
            )
            self.assertEqual(status, 400)

            # @status and @reload training work and write audit entries.
            status, _, data = await raw_http(
                gm.port, 'POST', '/api/command', headers=hdrs,
                body=json.dumps({'line': '@status'}).encode('utf8'),
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(json.loads(data)['result']['players']), 1)

            status, _, data = await raw_http(gm.port, 'GET', '/api/audit?limit=20', headers=hdrs)
            self.assertEqual(status, 200)
            items = json.loads(data)['data']['items']
            self.assertGreaterEqual(len(items), 7)
            self.assertTrue(svc.audit.path.is_file())

    async def test_live_v2_player_dump_outfit_inspect_and_grant_suit(self):
        self.config = replace(self.config, catalog_items=True, auto_chapter=True, chat_tariff=True)
        await self.start()
        console = Console(self.world, test_balances=True, chat_controls=True, test_settlement=True)
        svc = GmService(app=self.server, console=console, mode='catalog-copy', repo_root=self.root)
        async with GmServer(svc, port=0) as gm:
            headers = {TOKEN_HEADER: gm.auth.launch_token, 'Content-Type': 'application/json'}

            async def request(path, **payload):
                body = json.dumps(payload).encode() if payload else b''
                status, _, response = await raw_http(
                    gm.port, 'POST' if payload else 'GET', '/api/' + path, headers=headers, body=body)
                return status, json.loads(response)

            async with self.client() as client:
                player = await self.enter(client)
                guid = client.entity.guid
                for number, qty in ((313001, 3), (303002, 1)):
                    status, data = await request('action', action='add', guid=guid,
                                                 item_no=number, qty=qty)
                    self.assertEqual(status, 200, data)
                    self.assertTrue(data['ok'])
                status, data = await request('action', action='equip', guid=guid, equip_no=101172)
                self.assertEqual(status, 200, data)

                status, data = await request(f'player/dump?guid={guid}')
                self.assertEqual(status, 200, data)
                dump = data['data']
                for key in ('attr', 'max_xiuwei', 'equipment', 'diamond_items', 'exp', 'gold',
                            'normal_items', 'task_items', 'tasks', 'tracking', 'attr_summary',
                            'normal_items_named', 'diamond_items_named', 'task_items_named'):
                    self.assertIn(key, dump)
                self.assertEqual(dump['normal_items_named'], [{
                    'no': 313001, 'name': '干粮·绿饭团', 'source': 'stuff_items',
                    'count': 3, 'index': 1,
                }])
                self.assertEqual(dump['diamond_items_named'], [{
                    'no': 303002, 'name': '1级天河石', 'source': 'stuff_items',
                    'count': 1, 'index': 1,
                }])
                self.assertEqual(dump['diamond_items'], [[303002, 1, 1]])
                self.assertEqual(dump['normal_items'], [[313001, 3, 1]])
                summary = dump['attr_summary']
                self.assertEqual(set(summary), {
                    'XIUWEI', 'max_xiuwei', 'HP', 'HP_MAX', 'MP', 'MP_MAX', 'QINGGONG_VALUE',
                    'P_ATK_MIN', 'P_ATK_MAX', 'M_ATK_MIN', 'M_ATK_MAX', 'P_DEF', 'M_DEF',
                    'CRI', 'HIT',
                })
                self.assertEqual(summary['max_xiuwei'], dump['max_xiuwei'])
                for key in summary:
                    if key == 'max_xiuwei':
                        continue
                    self.assertEqual(summary[key], dump['attr'].get(key), key)
                self.assertIsInstance(summary['HP'], int)
                self.assertEqual(dump['equipment'], equipment_service.bonuses(
                    player.actor.properties.snapshot(View.OWNER), self.world.tw))

                cat = await svc.get_catalog()
                base = player.actor.properties.snapshot(View.OWNER)['base']
                members = list(self.world.outfits.suit(43, base=base))
                expected_items = []
                by_no = {}
                for view_no in members:
                    numbers = list(self.world.outfits.eligible_items(base, view_no))
                    for number in numbers:
                        if number in by_no:
                            by_no[number]['views'].append(view_no)
                            continue
                        name, source = cat.item_name(number)
                        by_no[number] = {
                            'no': number, 'name': name, 'source': source, 'views': [view_no],
                        }
                        expected_items.append(by_no[number])
                self.assertTrue(expected_items)

                missing_suit = max(self.world.tw.rows['equip_view_suits']) + 1
                missing_guid = guid + 1000000
                for payload, fragment in (
                    ({'guid': guid, 'suit_id': 0}, 'suit_id 不能小于 1'),
                    ({'guid': guid}, 'suit_id 必须是整数'),
                    ({'guid': guid, 'suit_id': 'abc'}, 'suit_id 必须是整数'),
                    ({'guid': guid, 'suit_id': True}, 'suit_id 必须是整数'),
                    ({'guid': missing_guid, 'suit_id': 43}, 'Select one online character'),
                    ({'guid': guid, 'suit_id': missing_suit}, 'unknown_suit'),
                ):
                    status, data = await request('action', action='outfit_inspect', **payload)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertIn(fragment, data['error'])

                status, data = await request('action', action='outfit_inspect', guid=guid, suit_id=43)
                self.assertEqual(status, 200, data)
                self.assertTrue(data['ok'])
                self.assertEqual(data['audit']['action'], 'outfit_inspect')
                result = data['result']
                self.assertEqual(result['suit'], 43)
                self.assertEqual([entry['view'] for entry in result['views']], members)
                for entry in result['views']:
                    self.assertEqual(entry['items'],
                                     list(self.world.outfits.eligible_items(base, entry['view'])))
                self.assertEqual(result['items'], expected_items)

                status, data = await request('action', action='outfit_grant_suit', guid=guid, suit_id=43)
                self.assertEqual(status, 200, data)
                self.assertTrue(data['ok'])
                self.assertEqual(data['suit_id'], 43)
                self.assertEqual([entry['no'] for entry in data['granted']],
                                 [item['no'] for item in expected_items])
                for got, want in zip(data['granted'], expected_items):
                    for key in ('no', 'name', 'source', 'views'):
                        self.assertEqual(got[key], want[key])
                    self.assertEqual(got['result']['command'], 'add')
                    self.assertEqual(got['audit']['action'], 'outfit_grant_suit')
                    self.assertTrue(got['audit']['ok'])
                self.assertEqual(data['skipped'], [])
                self.assertEqual(len(data['audits']), 1 + len(expected_items))
                self.assertTrue(all(a['action'] == 'outfit_grant_suit' and a['ok']
                                    for a in data['audits']))
                self.assertEqual(data['audit'], data['audits'][-1])

                status, data = await request('audit?limit=100')
                self.assertEqual(status, 200, data)
                actions = [item['action'] for item in data['data']['items']]
                self.assertGreaterEqual(actions.count('outfit_grant_suit'),
                                        1 + len(expected_items))
                self.assertIn('outfit_inspect', actions)
                self.assertTrue(svc.audit.path.is_file())

                status, data = await request(f'player/dump?guid={guid}')
                self.assertEqual(status, 200, data)
                counts = {item['no']: item['count']
                          for item in data['data']['normal_items_named']}
                self.assertEqual(counts.get(313001), 3)
                for item in expected_items:
                    self.assertEqual(counts.get(item['no']), 1)

                for payload, fragment in (
                    ({'guid': guid, 'suit_id': 0}, 'suit_id 不能小于 1'),
                    ({'guid': guid}, 'suit_id 必须是整数'),
                    ({'guid': guid, 'suit_id': 'abc'}, 'suit_id 必须是整数'),
                ):
                    status, data = await request('action', action='outfit_grant_suit', **payload)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertIn(fragment, data['error'])
                for payload, fragment in (
                    ({'guid': guid, 'suit_id': missing_suit}, 'unknown_suit'),
                    ({'guid': missing_guid, 'suit_id': 43}, 'Select one online character'),
                ):
                    status, data = await request('action', action='outfit_grant_suit', **payload)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertEqual(data['suit_id'], payload['suit_id'])
                    self.assertEqual((data['granted'], data['skipped']), ([], []))
                    self.assertEqual(len(data['audits']), 1)
                    self.assertEqual(data['audits'][0]['action'], 'outfit_grant_suit')
                    self.assertFalse(data['audits'][0]['ok'])
                    self.assertIn(fragment, data['error'])
            await self.wait_empty()

    async def test_live_v3_observation_cards_and_safe_presets(self):
        self.config = replace(self.config, catalog_items=True, auto_chapter=True, chat_tariff=True)
        await self.start()
        console = Console(self.world, test_balances=True, chat_controls=True, test_settlement=True)
        svc = GmService(app=self.server, console=console, mode='catalog-copy', repo_root=self.root)
        async with GmServer(svc, port=0) as gm:
            headers = {TOKEN_HEADER: gm.auth.launch_token, 'Content-Type': 'application/json'}

            async def request(path, **payload):
                body = json.dumps(payload).encode() if payload else b''
                status, _, response = await raw_http(
                    gm.port, 'POST' if payload else 'GET', '/api/' + path, headers=headers, body=body)
                return status, json.loads(response)

            async with self.client() as client:
                player = await self.enter(client)
                guid = client.entity.guid

                # Read-only observation blocks do not mutate the player revision.
                revision = player.actor.properties.revision
                status, data = await request(f'player/dump?guid={guid}')
                self.assertEqual(status, 200, data)
                dump = data['data']
                self.assertEqual(player.actor.properties.revision, revision)
                for key in ('equipment_detail', 'skills_detail', 'potential_summary', 'social_summary'):
                    self.assertIn(key, dump)
                self.assertEqual(dump['equipment_detail'], [])
                potential = dump['potential_summary']
                self.assertTrue(potential['available'])
                self.assertEqual(potential['total_potential_point'], 0)
                self.assertEqual(potential['potential_plan'], {'0': {}})
                self.assertEqual(potential['potential_point'], {'0': 0})
                self.assertEqual(dump['social_summary'], {'in_team': False})
                self.assertTrue(dump['skills_detail'])
                self.assertTrue(all(set(item) == {'no', 'name', 'level', 'exp', 'in_slot'}
                                    for item in dump['skills_detail']))
                basic = next(item for item in dump['skills_detail'] if item['no'] == 101)
                self.assertEqual((basic['name'], basic['level'], basic['in_slot'], basic['exp']),
                                 ('鸣剑诀', 1, True, None))

                status, data = await request('action', action='equip', guid=guid, equip_no=101172)
                self.assertEqual(status, 200, data)
                status, data = await request(f'player/dump?guid={guid}')
                self.assertEqual(status, 200, data)
                equipment_rows = data['data']['equipment_detail']
                self.assertEqual(len(equipment_rows), 1)
                row = equipment_rows[0]
                self.assertEqual(set(row), {
                    'id', 'no', 'name', 'worn', 'slot', 'enhance_level',
                    'refine_count', 'diamonds', 'power',
                })
                bag = player.actor.properties.snapshot(View.OWNER)['equip_stuffs_data']
                item_id = next(key for key in bag if key != 'capacity')
                self.assertEqual(row, {
                    'id': item_id, 'no': 101172, 'name': '震岳剑', 'worn': False, 'slot': 0,
                    'enhance_level': 0, 'refine_count': 0, 'diamonds': [], 'power': 0,
                })

                # Safe test-currency shortcut reuses @fixture and records audit.
                for currency, amount in (('gold', 10000), ('silver', 50000)):
                    status, data = await request(
                        'action', action='grant_money_cap', guid=guid,
                        currency=currency, amount=amount)
                    self.assertEqual(status, 200, data)
                    self.assertTrue(data['ok'])
                    self.assertEqual(data['result']['command'], 'fixture')
                    self.assertEqual(data['audit']['action'], 'grant_money_cap')
                    snapshot = player.actor.properties.snapshot(View.OWNER)
                    self.assertEqual(snapshot['base'][currency], amount)

                before = player.actor.properties.revision
                for payload, fragment in (
                    ({'currency': 'copper', 'amount': 10}, 'currency 仅支持 gold 或 silver'),
                    ({'currency': 'gold', 'amount': -1}, 'amount 不能小于 0'),
                    ({'currency': 'gold', 'amount': 100001}, 'amount 不能大于 100000'),
                    ({'currency': 'gold', 'amount': True}, 'amount 必须是整数'),
                    ({'amount': 10}, 'currency 必须是字符串'),
                ):
                    status, data = await request(
                        'action', action='grant_money_cap', guid=guid, **payload)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertIn(fragment, data['error'])
                self.assertEqual(player.actor.properties.revision, before)

                # One-click 68 growth lab resolves the sole online player by default.
                status, data = await request('action', action='preset_growth_lab')
                self.assertEqual(status, 200, data)
                self.assertTrue(data['ok'])
                self.assertEqual(data['guid'], guid)
                self.assertEqual(len(data['steps']), 4)
                self.assertEqual([step['result']['command'] for step in data['steps']],
                                 ['lv', 'fixture', 'add', 'add'])
                self.assertTrue(all(step['ok'] and step['audit']['action'] == 'preset_growth_lab'
                                    and step['audit']['target_guid'] == guid
                                    for step in data['steps']))
                self.assertEqual(data['audits'], [step['audit'] for step in data['steps']])
                self.assertEqual(data['audit'], data['steps'][-1]['audit'])

                status, data = await request(f'player/dump?guid={guid}')
                self.assertEqual(status, 200, data)
                dump = data['data']
                self.assertEqual((dump['level'], dump['gold']), (68, 100000))
                self.assertEqual(dump['potential_summary']['total_potential_point'], 196)
                self.assertEqual(dump['potential_summary']['potential_point'], {'0': 196})
                named = {item['no']: item for item in dump['normal_items_named']}
                self.assertEqual((named[306001]['name'], named[306001]['count']), ('玉珀', 5))
                self.assertEqual((named[324001]['name'], named[324001]['count']), ('心得丹', 10))

                status, data = await request('audit?limit=100')
                self.assertEqual(status, 200, data)
                actions = [item['action'] for item in data['data']['items']]
                self.assertGreaterEqual(actions.count('preset_growth_lab'), 4)
                self.assertIn('grant_money_cap', actions)
                self.assertTrue(svc.audit.path.is_file())

                # Missing console/catalog switches produce explicit business errors.
                svc.console = Console(self.world, test_balances=False)
                for action_name, extra in (
                    ('preset_growth_lab', {}),
                    ('grant_money_cap', {'currency': 'gold', 'amount': 100}),
                ):
                    status, data = await request('action', action=action_name, guid=guid, **extra)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertIn('test_balances', data['error'])
                svc.console = console
                svc.app = SimpleNamespace(
                    config=replace(self.server.config, catalog_items=False, auto_chapter=False),
                    world=self.world)
                status, data = await request('action', action='preset_growth_lab', guid=guid)
                self.assertEqual(status, 400, data)
                self.assertFalse(data['ok'])
                self.assertIn('catalog_items', data['error'])
            await self.wait_empty()

    async def test_live_v2_stack_reservation_and_boundaries(self):
        self.config = replace(self.config, catalog_items=True, auto_chapter=True, chat_tariff=True)
        await self.start()
        console = Console(self.world, test_balances=True, chat_controls=True, test_settlement=True)
        svc = GmService(app=self.server, console=console, mode='catalog-copy', repo_root=self.root)
        async with GmServer(svc, port=0) as gm:
            headers = {TOKEN_HEADER: gm.auth.launch_token, 'Content-Type': 'application/json'}

            async def request(path, **payload):
                body = json.dumps(payload).encode() if payload else b''
                status, _, response = await raw_http(
                    gm.port, 'POST' if payload else 'GET', '/api/' + path, headers=headers, body=body)
                return status, json.loads(response)

            async with self.client() as client:
                player = await self.enter(client)
                guid = client.entity.guid

                async def stacks():
                    status, data = await request(f'player/dump?guid={guid}')
                    self.assertEqual(status, 200, data)
                    dump = data['data']
                    return dump, {(item['index'], item['count'])
                                  for item in dump['normal_items_named']}

                status, data = await request('action', action='add', guid=guid,
                                             item_no=313001, qty=10)
                self.assertEqual(status, 200, data)
                self.assertEqual(data['result']['command'], 'add')
                dump, pairs = await stacks()
                self.assertEqual(pairs, {(1, 10)})
                rev0 = dump['revision']

                for payload, fragment in (
                    ({'source': 0, 'split': 4, 'target': 8}, 'source 不能小于 1'),
                    ({'source': 1, 'split': 4}, 'target 必须是整数'),
                    ({'source': 1, 'target': 8}, 'split 必须是整数'),
                    ({'source': 1, 'split': True, 'target': 8}, 'split 必须是整数'),
                    ({'source': 1, 'split': 10, 'target': 8}, 'invalid_quantity'),
                    ({'source': 1, 'split': 4, 'target': 1}, 'invalid_slot'),
                    ({'source': 1, 'split': 4, 'target': 41}, 'invalid_slot'),
                ):
                    status, data = await request('action', action='stack_split', guid=guid, **payload)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertIn(fragment, data['error'])
                dump, pairs = await stacks()
                self.assertEqual(dump['revision'], rev0)
                self.assertEqual(pairs, {(1, 10)})

                status, data = await request('action', action='stack_split', guid=guid,
                                             source=1, split=4, target=8)
                self.assertEqual(status, 200, data)
                self.assertEqual(data['result']['command'], 'split')
                dump, pairs = await stacks()
                self.assertEqual(pairs, {(1, 6), (8, 4)})
                rev1 = dump['revision']
                self.assertGreater(rev1, rev0)
                self.assertEqual(data['result']['revision'], rev1)

                for payload, fragment in (
                    ({'source': 0, 'target': 7}, 'source 不能小于 1'),
                    ({'source': 8}, 'target 必须是整数'),
                    ({'source': 8, 'target': 8}, 'invalid_slot'),
                    ({'source': 9, 'target': 7}, 'invalid_slot'),
                    ({'source': 8, 'target': 41}, 'invalid_slot'),
                ):
                    status, data = await request('action', action='stack_move', guid=guid, **payload)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertIn(fragment, data['error'])
                dump, pairs = await stacks()
                self.assertEqual(dump['revision'], rev1)
                self.assertEqual(pairs, {(1, 6), (8, 4)})

                status, data = await request('action', action='stack_move', guid=guid,
                                             source=8, target=7)
                self.assertEqual(status, 200, data)
                self.assertEqual(data['result']['command'], 'move')
                dump, pairs = await stacks()
                self.assertEqual(pairs, {(1, 6), (7, 4)})
                rev2 = dump['revision']
                self.assertGreater(rev2, rev1)
                self.assertEqual(data['result']['revision'], rev2)

                for payload, fragment in (
                    ({'source': 1, 'target': 2}, 'incompatible_stack'),
                    ({'source': 1, 'target': 1}, 'invalid_slot'),
                    ({'source': 1, 'target': 41}, 'invalid_slot'),
                    ({'source': 0, 'target': 1}, 'source 不能小于 1'),
                ):
                    status, data = await request('action', action='stack_merge', guid=guid, **payload)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertIn(fragment, data['error'])
                dump, pairs = await stacks()
                self.assertEqual(dump['revision'], rev2)
                self.assertEqual(pairs, {(1, 6), (7, 4)})

                status, data = await request('action', action='stack_merge', guid=guid,
                                             source=7, target=1)
                self.assertEqual(status, 200, data)
                self.assertEqual(data['result']['command'], 'merge')
                dump, pairs = await stacks()
                self.assertEqual(pairs, {(1, 10)})
                rev3 = dump['revision']
                self.assertGreater(rev3, rev2)
                self.assertEqual(data['result']['revision'], rev3)

                for action_name in ('reservation', 'unreservation'):
                    for payload, fragment in (
                        ({}, 'scene 必须是整数'),
                        ({'scene': 5}, 'serial 必须是整数'),
                        ({'scene': 0, 'serial': 10006}, 'scene 不能小于 1'),
                        ({'scene': 5, 'serial': 0}, 'serial 不能小于 1'),
                        ({'scene': 5, 'serial': True}, 'serial 必须是整数'),
                    ):
                        status, data = await request('action', action=action_name,
                                                     guid=guid, **payload)
                        self.assertEqual(status, 400, data)
                        self.assertFalse(data['ok'])
                        self.assertIn(fragment, data['error'])

                status, data = await request('action', action='reservation', guid=guid,
                                             scene=5, serial=999999)
                self.assertEqual(status, 400, data)
                self.assertFalse(data['ok'])
                self.assertTrue(data.get('error'))
                self.assertNotIn((5, -999999), self.world.monsters)

                point = self.world.tw.get('spaces.s5.reservation', 10006)
                template = point['monsters_No'][0]
                status, data = await request('action', action='reservation', guid=guid,
                                             scene=5, serial=10006)
                self.assertEqual(status, 200, data)
                self.assertTrue(data['ok'])
                res = data['result']
                self.assertEqual((res['scene'], res['serial'], res['template']),
                                 (5, 10006, template))
                mob = self.world.monsters.get((5, -10006))
                self.assertIsNotNone(mob)
                self.assertEqual((mob.guid, mob.template), (res['guid'], template))
                self.assertIn('pose', res)
                status, data = await request('scene?scene_id=5')
                self.assertEqual(status, 200, data)
                shown = [m for m in data['data']['monsters'] if m['guid'] == res['guid']]
                self.assertEqual(len(shown), 1)
                self.assertEqual((shown[0]['scene'], shown[0]['template']), (5, template))

                status, data = await request('action', action='unreservation', guid=guid,
                                             scene=5, serial=10006)
                self.assertEqual(status, 200, data)
                self.assertEqual(data['result'], {'removed': True})
                self.assertNotIn((5, -10006), self.world.monsters)
                status, data = await request('action', action='unreservation', guid=guid,
                                             scene=5, serial=10006)
                self.assertEqual(status, 200, data)
                self.assertEqual(data['result'], {'removed': False})

                status, data = await request('audit?limit=100')
                self.assertEqual(status, 200, data)
                actions = {item['action'] for item in data['data']['items']}
                for name in ('stack_split', 'stack_move', 'stack_merge',
                             'reservation', 'unreservation'):
                    self.assertIn(name, actions)
                self.assertTrue(svc.audit.path.is_file())
            await self.wait_empty()

    async def test_live_v2_chapter_actions_and_map_boundaries(self):
        self.config = replace(self.config, catalog_items=True, auto_chapter=True, chat_tariff=True)
        await self.start()
        console = Console(self.world, test_balances=True, chat_controls=True, test_settlement=True)
        svc = GmService(app=self.server, console=console, mode='catalog-copy', repo_root=self.root)
        async with GmServer(svc, port=0) as gm:
            headers = {TOKEN_HEADER: gm.auth.launch_token, 'Content-Type': 'application/json'}

            async def request(path, **payload):
                body = json.dumps(payload).encode() if payload else b''
                status, _, response = await raw_http(
                    gm.port, 'POST' if payload else 'GET', '/api/' + path, headers=headers, body=body)
                return status, json.loads(response)

            async with self.client() as client:
                player = await self.enter(client)
                guid = client.entity.guid
                missing_guid = guid + 1000000

                for payload, fragment in (
                    ({'guid': 0}, 'guid 不能小于 1'),
                    ({'guid': 'abc'}, 'guid 必须是整数'),
                ):
                    status, data = await request('action', action='chapter_status', **payload)
                    self.assertEqual(status, 400, data)
                    self.assertIn(fragment, data['error'])

                status, data = await request('action', action='chapter_status', guid=guid)
                self.assertEqual(status, 200, data)
                self.assertTrue(data['ok'])
                result = data['result']
                self.assertEqual(set(result), {'completed', 'active', 'tracking'})
                self.assertIsInstance(result['completed'], list)
                self.assertIsInstance(result['active'], list)
                self.assertIsInstance(result['tracking'], bool)

                status, data = await request('action', action='chapter_replay', guid=guid)
                self.assertEqual(status, 400, data)
                self.assertFalse(data['ok'])
                self.assertIn('No active task', data['error'])

                status, data = await request('action', action='chapter_side_19080', guid=guid)
                self.assertEqual(status, 400, data)
                self.assertFalse(data['ok'])
                self.assertIn('Unavailable quest', data['error'])

                for dest in ('abc', '0'):
                    status, data = await request('action', action='map', guid=guid, dest=dest)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertTrue(data.get('error'))
                self.assertEqual(int(player.actor.body.spaceno), 74)

                status, data = await request('action', action='map', guid=guid, dest='5')
                self.assertEqual(status, 200, data)
                self.assertTrue(data['ok'])
                self.assertEqual(data['result']['destination'], 5)
                self.assertEqual(await client.transferred(), 5)
                await self.arrived(client)

                status, data = await request('action', action='chapter_side_19080', guid=guid)
                self.assertEqual(status, 200, data)
                self.assertTrue(data['ok'])
                self.assertEqual(data['result'], {'task': 19080})
                status, data = await request('action', action='chapter_side_19080', guid=guid)
                self.assertEqual(status, 400, data)
                self.assertIn('Unavailable quest', data['error'])

                status, data = await request('action', action='chapter_status', guid=guid)
                self.assertEqual(status, 200, data)
                self.assertTrue(any(t.get('No') == 19080 for t in data['result']['active']))

                revision = player.actor.properties.revision
                status, data = await request('action', action='chapter_replay', guid=guid)
                self.assertEqual(status, 200, data)
                self.assertTrue(data['ok'])
                replay = data['result']
                self.assertEqual(set(replay), {'completed', 'active', 'tracking'})
                self.assertTrue(any(t.get('No') == 19080 for t in replay['active']))
                self.assertEqual(player.actor.properties.revision, revision)

                for action_name in ('chapter_status', 'chapter_replay', 'chapter_side_19080'):
                    status, data = await request('action', action=action_name, guid=missing_guid)
                    self.assertEqual(status, 400, data)
                    self.assertFalse(data['ok'])
                    self.assertTrue(data.get('error'))

                status, data = await request('audit?limit=100')
                self.assertEqual(status, 200, data)
                actions = [item['action'] for item in data['data']['items']]
                for name in ('chapter_status', 'chapter_replay', 'chapter_side_19080', 'map'):
                    self.assertIn(name, actions)
                self.assertTrue(svc.audit.path.is_file())
            await self.wait_empty()


if __name__ == '__main__':
    unittest.main()
