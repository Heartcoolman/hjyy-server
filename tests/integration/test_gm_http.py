"""Loopback HTTP integration tests for GmServer in offline and live world modes."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from hjyy.gm import GmServer, GmService
from hjyy.gm.security import CSRF_HEADER, SESSION_COOKIE, TOKEN_HEADER
from hjyy.services.console import Console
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


if __name__ == '__main__':
    unittest.main()
