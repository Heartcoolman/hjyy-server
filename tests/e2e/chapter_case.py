"""Real client task messages shared by the prologue and school chapter tests."""
from dataclasses import replace

from generated import common_pb2 as pb
from tests.simulator.protocol import apply_area_updates, game_frame, prop, read_prop
from .world_case import WorldCase


class ChapterCase(WorldCase):
    share = False

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True, auto_chapter=True)

    async def packet(self, c, name):
        want = self.server.rpc_catalog.get(name).index
        while True:
            message = await c.expect(11, pb.AreaMessage)
            if message.method.index == 1921597561 and want != 1921597561:
                continue
            self.assertEqual(message.method.index, want)
            return read_prop(message.param)

    async def delta(self, c):
        while True:
            kind, msg = await c.receive({10: pb.AoiProp, 11: pb.AreaMessage})
            if kind == 10:
                self.assertEqual(msg.guid, c.entity.guid)
                return apply_area_updates(c.properties, msg.props)
            self.assertEqual(msg.method.index, 1921597561)

    def tid(self, c, number):
        tasks = c.properties['tasks_data']
        previous, key = tasks['current_task_id']
        self.assertEqual(previous, b'')
        self.assertEqual(tasks[key.decode()]['No'], number)
        self.assertEqual(tasks[key.decode()]['state'], 3)
        return key

    async def call(self, c, name, *args):
        await c.call(self.server.rpc_catalog.get(name).index, *args)

    async def named(self, c, name, **values):
        request = pb.AreaMessage(type=pb.AreaMessage.MT_CLIENT_GAME, id=c.entity.id, guid=c.entity.guid,
                                 method=pb.Md5OrIndex(index=self.server.rpc_catalog.get(name).index),
                                 param=prop(values))
        await c.send(game_frame(9, request))

    async def notice(self, c, key, no, code, fields=()):
        self.assertEqual(await self.packet(c, 'task_event_from_server'),
                         [key, {'task_no': no}, code, list(fields)])

    async def completed(self, c, key, no):
        terminal = await self.delta(c)
        self.assertEqual(terminal['tasks_finish_map'][no], 1)
        shown = terminal['tasks_data']
        self.assertEqual(shown[key.decode()]['state'], 4)
        self.assertEqual(shown['current_task_id'][0], key)
        await self.notice(c, key, no, 7970005)
        # A bulk fixture may also finish unrelated intermediate tasks.
        packet = await c.expect(10, pb.AoiProp)
        self.assertEqual(packet.guid, c.entity.guid)
        self.assertFalse(any(len(p.path) == 1 and p.path[0].svalue == b'tasks_finish_map'
                             and p.name.ivalue == no for p in packet.props))
        result = apply_area_updates(c.properties, packet.props)
        self.assertNotIn(key.decode(), result['tasks_data'])
        return terminal | result

    async def finish(self, c, no, post):
        key = self.tid(c, no)
        for _ in range(2):
            await self.call(c, 'finish_task', key)
        result = await self.completed(c, key, no)
        self.assertEqual(result['tasks_finish_map'][no], 1)
        self.assertNotIn(key.decode(), result['tasks_data'])
        self.assertEqual(await self.packet(c, 'finish_task_back'), [1, 0, {'task_no': no}, key])
        await self.notice(c, self.tid(c, post), post, 7970002)
        await c.time_sync()
        return result

    async def approach(self, c):
        target = await self.admin.execute('@tp task', guid=c.entity.guid)
        xyz, yaw = await self.packet(c, 'on_transform_updated')
        for actual, expected in zip(xyz, target['position'], strict=True):
            self.assertAlmostEqual(actual, expected, places=3)
        await c.send(c.movement(*xyz, yaw=yaw, speed=0))

    async def last_stage(self, c, number=15250):
        from hjyy.services import chapter, chapter_rules

        def prepare(state):
            chain = chapter_rules.route(self.world.tw, state['base']['school'])
            state[chapter.FINISHED] = dict.fromkeys(chain[:chain.index(number)], True)
            tid = chapter._start(state[chapter.TASKS], number)
            if number == 15248:
                chapter.on_kill(state, self.world.tw, 81023, task_id=tid, scene=chapter_rules.SHIP)
            return b'prepared'

        receipt = await self.world.change(c.entity.guid, 'test.last_stage', prepare)
        await self.delta(c)
        await self.server.db.delivered(receipt)
        return self.tid(c, number)
