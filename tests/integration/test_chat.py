"""Check roster lifecycle against the local World, without a chat transport adapter."""
from dataclasses import replace
import json

from hjyy.services.chat import Chat, roster
from hjyy.services.console import Console
from hjyy.services.tables import DEFAULT_TABLES
from tests.e2e.support import OfflineTest


class ChatRoster(OfflineTest):
    async def test_visit_uses_guest_position_and_relogin_discards_inflight_payloads(self):
        table = json.loads(DEFAULT_TABLES.read_text())
        table['tables']['placements'] = []
        path = self.root / 'roster.json'
        path.write_text(json.dumps(table))
        self.config = replace(self.config, framework=True, travel_checks=True, spaceno=74,
                              id_format='base64', world_table=path)
        world = (await self.start()).world
        chat, codec = Chat(), self.server.codec
        async with self.client() as a, self.client() as b:
            for i, client in enumerate((a, b), 1):
                await client.login(f'test_user_{i:03d}')
                await client.enter(await client.create(f'弈者{i}'))
                await client.time_sync()
            first, second = codec.parse(a.entity.id), codec.parse(b.entity.id)
            peers = roster(world)
            self.assertCountEqual(peers, (first, second))
            owner, before = peers[first], peers[second]
            self.assertEqual(before.profile.nickname, '弈者2')
            self.assertEqual(before.instance, codec.parse(b.space_id))
            initial = chat.send(peers, owner.session_id, 'space', '出发')
            self.assertEqual(initial.recipients, (owner, before))
            await Console(world).execute('@map 2104', guid=before.guid)
            self.assertEqual(await b.transferred(), 2104)
            self.assertNotIn(second, roster(world))
            self.assertIsNone(chat.payload(roster(world), initial, before, codec))
            await b.send(b.movement(*b.xyz, yaw=b.yaw, speed=0))
            await b.time_sync()
            peers = roster(world)
            guest = peers[second]
            self.assertEqual((guest.pid, guest.session_id), (before.pid, before.session_id))
            self.assertNotEqual(guest.epoch, before.epoch)
            self.assertNotEqual(guest.instance, before.instance)
            self.assertEqual(guest.instance, codec.parse(b.space_id))
            self.assertEqual(guest.position, world.players[guest.guid].actor.body.position)
            self.assertNotEqual(guest.position, world.players[guest.guid].session.char.position)
            self.assertIsNone(chat.payload(peers, initial, before, codec))
            message = chat.send(peers, owner.session_id, 'personal', '归期', target=second)
            self.assertEqual(message.recipients, (owner, guest))
            self.assertIsNotNone(chat.payload(peers, message, guest, codec))
        await self.wait_empty()
        self.assertEqual(roster(world), {})
        async with self.client() as b:
            [row] = await b.login('test_user_002')
            await b.enter(row['id'])
            await b.time_sync()
            peers = roster(world)
            self.assertEqual(list(peers), [second])
            back = peers[second]
            self.assertNotEqual(back.session_id, guest.session_id)
            self.assertEqual(back.instance, before.instance)
            self.assertIsNone(chat.payload(peers, message, guest, codec))
            self.assertEqual(chat.unread(peers, back.session_id, first), 1)
            self.assertEqual(chat.send(peers, guest.session_id, 'world', '旧连接').status,
                             'not_online')
        await self.wait_empty()
