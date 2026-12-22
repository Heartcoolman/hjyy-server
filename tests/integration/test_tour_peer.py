"""Drive the companion exclusively through disposable loopback worlds and stdin."""
import asyncio
from dataclasses import replace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.services.tables import DEFAULT_TABLES
from scripts import tour_peer as peer
from tests.e2e.world_case import WorldCase


class TourPeer(WorldCase):
    def setUp(self):
        super().setUp()
        self.config = replace(self.config, users=(self.config.users[0], peer.USER))
        self.stdin = asyncio.StreamReader()
        self.out = asyncio.Queue()

    async def expect_line(self, expected):
        async with asyncio.timeout(3):
            self.assertEqual(await self.out.get(), expected)

    def command(self, text):
        self.stdin.feed_data((text + '\n').encode())

    def test_only_accepts_project_tour_on_loopback_without_invoking_process_tools(self):
        pid = 'p72\n'
        listener = pid + 'n127.0.0.1:19001\n'
        cwd = pid + 'n' + str(peer.ROOT) + '\n'
        command = 'python3 -B scripts/serve_lab.py --tour\n'
        with patch.object(peer.subprocess, 'check_output', side_effect=[listener, cwd, command]):
            peer.check_tour()
        for responses in ([pid + 'n*:19001\n'], [listener, cwd, command.replace('tour', 'pair')],
                          [listener, pid + 'n/tmp\n', command], [listener + listener]):
            with patch.object(peer.subprocess, 'check_output', side_effect=responses):
                with self.assertRaises(ValueError):
                    peer.check_tour()

    async def test_private_round_trip_nearby_and_departure_with_no_private_output(self):
        await self.start()
        async with self.client() as other, self.client() as helper:
            await self.enter(other, name='访客保密')
            guid = other.entity.guid
            session = asyncio.create_task(peer.run(helper, self.stdin, self.out.put_nowait))
            try:
                await self.expect_line(peer.HELP)
                await self.appears(other, helper)
                await self.expect_line(f'附近可选编号 {guid}')
                self.command('list')
                await self.expect_line(f'附近可选编号 {guid}')
                self.command('pm ' + other.entity.id.decode('ascii') + ' 禁止追加正文')
                await self.expect_line(peer.HELP)
                self.command(f'pm {helper.entity.guid}')
                await self.expect_line('目标不在附近可选列表中')
                self.command(f'pm {guid}')
                data = await self.chat(other)
                self.assertEqual((data['channel'], data['msg']), (b'personal', peer.TEXT.encode()))
                self.assertEqual(data['entity_id'], helper.entity.id)
                self.assertEqual(data['to_pid'], other.entity.id)
                await self.expect_line('回显 私聊')
                await other.call('chat_send_message', dict(c='personal', msg='不要打印此正文',
                                                            to_pid=helper.entity.id))
                await self.chat(other)
                await self.expect_line('收到 私聊')
                self.command('near')
                data = await self.chat(other)
                self.assertEqual((data['channel'], data['msg']), (b'space', peer.TEXT.encode()))
                await self.expect_line('回显 当前频道')
                self.assertGreaterEqual(self.server.counters['avatar_heartbeats'], 1)
                await self.admin.execute('@mute 1', guid=helper.entity.guid)
                self.command('near')
                await self.expect_line('本次发言未通过')
                await self.admin.execute('@mute 0', guid=helper.entity.guid)
                await self.admin.execute('@tp far', guid=guid)
                await other.correction()
                removed = await other.expect(9, pb.AoiGuid)
                self.assertEqual(list(removed.leave), [helper.entity.guid])
                await self.expect_line('附近可选编号 暂无')
                self.command(f'pm {guid}')
                await self.expect_line('目标不在附近可选列表中')
                await other.time_sync()
                self.command('quit')
            finally:
                self.stdin.feed_eof()
                await asyncio.wait_for(session, 3)
            self.assertTrue(self.out.empty())
        await self.wait_empty()
        async with self.client() as again:
            await peer.enter(again)
            self.assertEqual(again.entity.id, helper.entity.id)
            self.assertEqual(len(again.avatars), 1)
        await self.wait_empty()

    async def test_connection_loss_interrupts_idle_stdin_and_stops_heartbeat(self):
        await self.start()
        async with self.client() as helper:
            session = asyncio.create_task(peer.run(helper, self.stdin, self.out.put_nowait))
            await self.expect_line(peer.HELP)
            await self.world.players[helper.entity.guid].session.conn.close()
            await asyncio.wait_for(session, 3)
            await self.expect_line('连接已断开')
        await self.wait_empty()

    async def test_nearby_npc_is_never_offered_as_a_private_target(self):
        self.config = replace(self.config, world_table=DEFAULT_TABLES)
        await self.start()
        async with self.client() as helper:
            session = asyncio.create_task(peer.run(helper, self.stdin, self.out.put_nowait))
            try:
                await self.expect_line(peer.HELP)
                async with asyncio.timeout(3):
                    while helper.history[-2:] != [9, 12]:
                        await asyncio.sleep(0.005)
                self.command('list')
                await self.expect_line('附近可选编号 暂无')
                self.command(f'pm {self.world.npcs[3].guid}')
                await self.expect_line('目标不在附近可选列表中')
            finally:
                self.stdin.feed_eof()
                await asyncio.wait_for(session, 3)
        await self.wait_empty()

    async def test_refuses_other_character_even_when_helper_account_is_reused(self):
        await self.start()
        async with self.client() as other:
            await other.login(peer.USER)
            await other.create('不同角色')
        await self.wait_empty()
        async with self.client() as helper:
            with self.assertRaisesRegex(ValueError, '不匹配'):
                await peer.enter(helper)
            self.assertEqual(len(helper.avatars), 1)
            self.assertFalse(self.world.players)
        await self.wait_empty()

    async def test_refuses_online_helper_and_multiple_roles(self):
        await self.start()
        async with self.client() as first:
            await peer.enter(first)
            async with self.client() as second:
                with self.assertRaisesRegex(ValueError, '已在线'):
                    await peer.enter(second)
                self.assertEqual(list(self.world.players), [first.entity.guid])
                await second.create('额外角色')
        await self.wait_empty()
        async with self.client() as later:
            with self.assertRaisesRegex(ValueError, '多个角色'):
                await peer.enter(later)
            self.assertFalse(self.world.players)
        await self.wait_empty()
