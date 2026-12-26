"""Exercise reload via a real loopback connection and a disposable server source tree."""
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services.console import Console
from tests.unit.test_avatar_members import member_dir
from .world_case import WorldCase


class MemberFlow(WorldCase):
    async def start(self):
        server = await super().start()
        self.path = member_dir(self.root)
        server.avatar_members = Registry(directory=self.path)
        self.console = Console(self.world, chat_controls=True)
        return server

    async def say(self, actor, text, **options):
        await actor.call('chat_send_message', dict(c='space', msg=text, **options))

    async def test_new_method_replacement_syntax_error_and_removal_without_relogin(self):
        server = await self.start()
        path = self.path / 'imp_probe.py'
        method = calculate_rpc_index('local_probe')
        source = """from .registry import Method
async def handle(session, name, args):
    session.app.counters['example'] += 1
ROUTES = {'local_probe': Method(handle, (0,))}
"""
        async with self.client() as a:
            await self.enter(a)
            async def probe(count):
                await a.call(method)
                await a.time_sync()
                self.assertEqual(server.counters['example'], count)
            await probe(0)
            path.write_text(source)
            result = await self.console.execute('@reload imp_probe')
            self.assertEqual(result['methods'], 1)
            await probe(1)
            path.write_text(source.replace('+= 1', '+= 2'))
            await self.console.execute('@reload imp_probe')
            await probe(3)
            path.write_text('bad code !')
            with self.assertRaises(SyntaxError):
                await self.console.execute('@reload imp_probe')
            await probe(5)
            path.write_text('ROUTES = {}')
            await self.console.execute('@reload imp_probe')
            await probe(5)
            self.assertEqual(server.counters['unknown_rpc'], 2)
        await self.wait_empty()

    async def test_chat_reload_is_session_scoped_and_feedback_is_private(self):
        server = await self.start()
        async with self.client() as a, self.client() as b:
            first, second = await self.pair(a, b)
            command = '@reload imp_chat'
            with self.assertRaises(ValueError):
                await self.admin.execute('@gm 1', guid=first.actor.guid)
            await self.console.execute('@gm 1', guid=first.actor.guid)
            await self.say(b, command)
            for c in (a, b):
                self.assertEqual((await self.chat(c))['msg'], command.encode())
            self.assertEqual(server.avatar_members.current.generation, 1)
            await self.say(a, command)
            self.assertIn(b'2', (await self.chat(a))['msg'])
            self.assertEqual(server.avatar_members.current.generation, 2)
            for line in ('@reload ../imp_chat', '@gm 1', '@as 2 @tp home',
                         '@reload imp_missing', '@spawn 1', '@fixture gold 999'):
                await self.say(a, line)
                self.assertEqual((await self.chat(a))['msg'], '本機指令不可用'.encode())
            self.assertIsNone(second.session.lab_console)
            (self.path / 'imp_chat.py').write_text('bad code !')
            await self.say(a, command)
            self.assertEqual((await self.chat(a))['msg'], '本機指令未執行'.encode())
            self.assertEqual(server.avatar_members.current.generation, 2)
            await b.time_sync()
        await self.wait_empty()
        self.assertIsNone(first.session.lab_console)
        async with self.client() as a:
            await self.enter(a)
            await self.say(a, command)
            self.assertEqual((await self.chat(a))['msg'], command.encode())
            self.assertEqual(server.avatar_members.current.generation, 2)
        await self.wait_empty()

    async def test_teleport_feedback_cannot_target_another_role_or_run_from_world(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            await self.console.execute('@gm 1')
            await self.say(a, '@tp side', to_pid=a.entity.id)
            await a.time_sync()
            await a.call('chat_send_message', dict(c='world', msg='@tp side'))
            self.assertEqual((await self.chat(a))['msg'], b'@tp side')
            before = player.actor.pose
            await self.say(a, '@tp 123 1 23')
            self.assertEqual((await self.chat(a))['msg'], '本機指令未執行'.encode())
            self.assertEqual(player.actor.pose, before)
            await self.say(a, '@tp side')
            xyz, yaw = await a.correction()
            self.assertEqual((xyz, yaw), self.world.tables.marker(74, 'side'))
            self.assertEqual((await self.chat(a))['msg'], '已定位'.encode())
            await self.console.execute('@gm 0')
            await self.say(a, '@tp home')
            self.assertEqual((await self.chat(a))['msg'], b'@tp home')
            self.assertEqual(player.actor.pose[:3], xyz)
        await self.wait_empty()
