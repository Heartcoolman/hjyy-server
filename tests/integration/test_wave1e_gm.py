"""Local GM with a disposable world, real TW item routes and HTTP error responses."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from unittest.mock import patch

from hjyy.app import Server
from hjyy.gm import GmServer, GmService
from hjyy.gm.audit import AuditLog
from hjyy.gm.security import TOKEN_HEADER
from hjyy.services.console import Console
from tests.e2e.world_case import WorldCase
from tests.integration.test_gm_http import raw_http


class GmWrites(WorldCase):
    share = False

    @asynccontextmanager
    async def realm(self):
        config = replace(self.config, catalog_items=True, auto_chapter=True, chat_tariff=True)
        async with Server(config) as server:
            self.attach(server)
            console = Console(self.world, test_balances=True)
            self.gm = GmService(app=server, console=console, mode='catalog-copy')
            async with GmServer(self.gm, port=0) as http, self.client() as client:
                self.port = http.port
                self.headers = {TOKEN_HEADER: http.auth.launch_token, 'Content-Type': 'application/json'}
                self.player = await self.enter(client)
                self.guid = self.player.actor.guid
                yield

    async def post(self, path='action', **payload):
        status, _, raw = await raw_http(self.port, 'POST', '/api/' + path,
                                        headers=self.headers, body=json.dumps(payload).encode())
        return status, json.loads(raw)

    async def inventory(self, guid=None):
        dump = await self.gm.player_dump(guid or self.guid)
        return {item['no']: item['count'] for item in dump['normal_items_named']}

    def fail_step(self, number):
        original = self.world.change

        async def change(guid, operation, mutate):
            if operation.endswith(f':{number}'):
                raise ValueError('发放中断')
            return await original(guid, operation, mutate)

        return patch.object(self.world, 'change', change)

    async def test_preset_restarts_and_concurrent_retries_never_regrant(self):
        payload = dict(action='preset_growth_lab', batch_id='lab-retry')
        async with self.realm():
            with self.fail_step(2):
                status, first = await self.post(**payload)
            self.assertEqual(status, 400, first)
            self.assertEqual(first['batch_id'], payload['batch_id'])
            self.assertTrue(first['committed'])
            self.assertEqual([s['ok'] for s in first['steps']], [True, True, False, True])
            self.assertEqual(first['failed'], [first['steps'][2]])
            self.assertTrue(all(a['target_guid'] == self.guid and a['batch_id'] == 'lab-retry'
                                for a in first['audits']))
            self.assertEqual((await self.inventory()).get(324001), 10)
            self.assertNotIn(306001, await self.inventory())
            # Replaying the balance step would overwrite this later adjustment.
            await self.post(action='fixture', currency='gold', amount=0)
        async with self.realm():
            with patch.object(self.world, 'change', wraps=self.world.change) as change:
                replies = await asyncio.gather(self.post(**payload), self.post(**payload))
                self.assertEqual(change.await_count, 1)
            for status, data in replies:
                self.assertEqual(status, 200, data)
                self.assertTrue(all(step['ok'] for step in data['steps']))
                self.assertTrue(data['steps'][3]['replayed'])
                self.assertEqual(data['steps'][3]['result'], first['steps'][3]['result'])
            items = await self.inventory()
            self.assertEqual((items[306001], items[324001]), (5, 10))
            self.assertEqual((await self.gm.player_dump(self.guid))['gold'], 0)
            status, data = await self.post(action='outfit_grant_suit', suit_id=43, batch_id='lab-retry')
            self.assertEqual(status, 400, data)
            self.assertIn('绑定', data['error'])
            async with self.client() as other:
                second = await self.enter(other, 2)
                status, _ = await self.post(**payload, guid=second.actor.guid)
                self.assertEqual(status, 400)
                self.assertNotIn(324001, await self.inventory(second.actor.guid))

    async def test_suit_keeps_both_lists_and_retries_only_missing_items(self):
        async with self.realm():
            payload = dict(action='outfit_grant_suit', suit_id=43)
            with self.fail_step(1):
                status, result = await self.post(**payload)
            self.assertEqual(status, 400, result)
            self.assertTrue(result['granted'])
            self.assertEqual(result['failed'], [result['steps'][1]])
            self.assertEqual(result['failed'][0]['error'], '发放中断')
            self.assertEqual(result['skipped'], [])
            before = await self.inventory()
            self.assertNotIn(result['failed'][0]['no'], before)
            self.assertTrue(all(before[item['no']] == 1 for item in result['granted']))
            payload['batch_id'] = result['batch_id']
            for _ in range(2):
                status, done = await self.post(**payload)
                self.assertEqual(status, 200, done)
                self.assertEqual(done['failed'], [])
                self.assertEqual(len(done['granted']), len(result['granted']) + 1)
                after = await self.inventory()
                self.assertTrue(all(after[item['no']] == 1 for item in done['granted']))

    async def test_implicit_and_explicit_actor_match_the_audit_file(self):
        async with self.realm():
            status, info = await self.post('command', line='@status')
            self.assertEqual(status, 200)
            self.assertFalse(info['committed'])
            self.assertIsNone(info['audit']['target_guid'])
            line = '@add 306001 5'
            status, result = await self.post('command', line=line)
            self.assertEqual(status, 200, result)
            self.assertEqual(result['guid'], self.guid)
            self.assertEqual(result['audit']['target_guid'], self.guid)
            self.assertEqual(result['audit']['char_id_hex'], self.player.actor.properties.entity_id.hex())
            for invalid in (True, 'broken', 0):
                self.assertEqual((await self.post('command', line=line, guid=invalid))[0], 400)
            async with self.client() as other:
                second = await self.enter(other, 2)
                target = second.actor.guid
                explicit = f'@as {target} {line}'
                for value in (self.guid, str(self.guid)):
                    status, result = await self.post('command', line=explicit, guid=value)
                    self.assertEqual(status, 400, result)
                    self.assertIn('冲突', result['error'])
                self.assertEqual((await self.post('command', line=line))[0], 400)
                self.assertNotIn(306001, await self.inventory(target))
                for value in (None, str(target)):
                    status, result = await self.post('command', line=explicit, guid=value)
                    self.assertEqual(status, 200, result)
                    self.assertEqual(result['audit']['target_guid'], target)
                self.assertEqual((await self.inventory())[306001], 5)
                self.assertEqual((await self.inventory(target))[306001], 10)
                audits = [json.loads(s) for s in self.gm.audit.path.read_text().splitlines()]
                self.assertEqual([a['target_guid'] for a in audits if a['ok'] and a['action'] == 'cmd:add'],
                                 [self.guid, target, target])

    async def test_broken_audit_directory_does_not_turn_a_batch_into_a_failure(self):
        async with self.realm():
            directory = self.root / 'blocked-audit'
            self.gm.audit = AuditLog(directory)
            directory.write_text('not a directory')
            status, data = await self.post(action='preset_growth_lab', guid=self.guid)
            self.assertEqual(status, 200, data)
            self.assertTrue(data['committed'] and data['audit_warning'])
            self.assertTrue(all(s['committed'] and s['audit_warning'] for s in data['steps']))
            self.assertEqual(len(self.gm.audit.recent()), 4)
            self.assertEqual((await self.inventory())[306001], 5)
            self.assertEqual(directory.read_text(), 'not a directory')

    async def test_failed_export_is_a_warning_and_does_not_hide_commit_or_rejection(self):
        async with self.realm():
            with patch.object(self.gm.audit, '_append', side_effect=PermissionError) as write:
                status, result = await self.post(action='add', item_no=306001, qty=5)
            self.assertEqual(status, 200, result)
            self.assertTrue(result['ok'] and result['committed'])
            self.assertTrue(result['audit_warning'])
            self.assertEqual(result['result']['command'], 'add')
            self.assertEqual(self.gm.audit.recent(), [result['audit']])
            self.assertEqual(write.call_count, 1)
            with patch.object(self.gm.audit, 'record', side_effect=OSError) as record:
                status, result = await self.post('command', line='@add 306001 5')
                self.assertEqual(status, 200, result)
                self.assertTrue(result['committed'] and result['audit_warning'])
                self.assertEqual(record.call_count, 1)
                status, result = await self.post('command', line='@add')
                self.assertEqual(status, 400, result)
                self.assertFalse(result['committed'])
                self.assertIn('error', result)
                self.assertEqual(record.call_count, 2)
            self.assertEqual((await self.inventory())[306001], 10)
        async with self.realm():
            self.assertEqual((await self.inventory())[306001], 10)

    async def test_relogin_requires_reselection_before_single_and_batch_grants(self):
        async def online():
            status, _, raw = await raw_http(self.port, 'GET', '/api/players', headers=self.headers)
            self.assertEqual(status, 200)
            return {p['guid']: p['char_id_hex'] for p in json.loads(raw)['data']['players']}

        async with self.realm():
            async with self.client() as second:
                old = (await self.enter(second, 2)).actor.guid
                char_id = (await online())[old]
            grant = dict(action='add', item_no=306001, qty=5, char_id_hex=char_id)
            await self.wait_left(old)
            status, data = await self.post(guid=old, **grant)
            self.assertEqual((status, data['code']), (400, 'player_offline'))
            self.assertNotIn(old, await online())
            async with self.client() as returning:
                current = (await self.enter(returning, 2)).actor.guid
                self.assertNotEqual(old, current)
                self.assertEqual((await online())[current], char_id)
                batch = dict(action='preset_growth_lab', batch_id='relogin', char_id_hex=char_id)
                suit = dict(action='outfit_grant_suit', suit_id=43, batch_id='old-suit', char_id_hex=char_id)
                for guid, action in ((old, grant), (old, batch), (old, suit), (self.guid, grant),
                                     (old, dict(path='command', line='@add 306001 5', char_id_hex=char_id))):
                    status, data = await self.post(guid=guid, **action)
                    self.assertEqual((status, data['code'], data['current_guid']),
                                     (400, 'player_session_expired', current))
                    self.assertFalse(data['committed'])
                    self.assertFalse(data['audit']['ok'])
                    self.assertIn('重新确认', data['error'])
                    if 'batch_id' in action:
                        self.assertEqual(data['batch_id'], action['batch_id'])
                        self.assertEqual(data['steps'], [])
                for guid in (self.guid, current):
                    self.assertNotIn(306001, await self.inventory(guid))
                self.assertEqual((await self.post(guid=current, **grant))[0], 200)
                self.assertEqual((await self.inventory(current))[306001], 5)
                self.assertNotIn(306001, await self.inventory(self.guid))
