"""Wave P3-B: story NPC scenes, trap geometry, interactive traps and start spawns."""
from collections import ChainMap
from types import MappingProxyType, SimpleNamespace
import unittest

from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import story_engine, world_traps
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from scripts import build_rpc_catalog as rpc_tool
from tests.unit import test_generic_main_story as story

# scene: (map_no, points, loaded, unloaded)
STORY_SCENES = {
    4902: (23, 5, 1, 4), 4903: (23, 9, 1, 8), 12235: (88, 11, 11, 0), 12236: (88, 11, 11, 0),
    15207: (89, 5, 5, 0), 15213: (18, 1, 1, 0), 15214: (4, 9, 9, 0), 15215: (18, 3, 3, 0),
    15216: (28, 1, 1, 0), 15218: (89, 2, 0, 2), 21000: (18, 2, 0, 2), 21001: (18, 7, 0, 7),
    21037: (4, 39, 15, 24),
}
PRESS = 'rpc_instance_press_interactive_trap'
PROMPT = 'rpc_trigger_interactive_trap'
LEAVE = 'rpc_leave_interactive_trap'
FAR = (99999.0, 0.0, 99999.0)


def changed(tw, table, key=None, **fields):
    """TwData with one row edited (or removed when no field is given)."""
    rows = dict(tw.rows[table])
    if fields:
        rows[key] = MappingProxyType({**rows[key], **fields})
    else:
        del rows[key]
    return TwData(ChainMap({table: MappingProxyType(rows)}, tw.rows))


class StoryScenes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = SceneCatalog(cls.tw)

    def test_thirteen_scenes_load_every_point(self):
        for scene, expected in STORY_SCENES.items():
            with self.subTest(scene=scene):
                info = self.catalog.scene(scene)
                self.assertEqual((info['map_no'], info['points'], info['loaded'],
                                  info['unloaded']), expected)
                points = self.catalog.points(scene)
                self.assertEqual(len(points), info['points'])
                for point in points:
                    self.assertEqual(self.catalog.point(scene, point['serial']), point)
                    self.assertIsNotNone(point['yaw'])
                    self.assertIsNotNone(point['model_id'])

    def test_main_story_distance_checks_use_real_npc_points(self):
        checked = {}
        for number, row in self.tw.rows['tasks'].items():
            if row.get('task_type') != 1 or (row.get('open_level') or 1) > 69:
                continue
            for key, npc_field, scene_fields in (
                    ('finish_dialog', 'finish_npc_no', ('parallel_universes', 'task_npc_world')),
                    ('finish_debate', 'ques_npc_no',
                     ('ques_npc_spaceno', 'parallel_universes', 'task_npc_world'))):
                for scene in (row.get(f) for f in scene_fields):
                    points = story_engine.npc_points(self.tw, scene, row.get(npc_field))
                    if scene not in STORY_SCENES or not points:
                        continue
                    with self.subTest(task=number, key=key, scene=scene):
                        self.assertTrue(story_engine.in_range_generic(
                            self.tw, row, key, scene, points[0]))
                        self.assertFalse(story_engine.in_range_generic(
                            self.tw, row, key, scene, FAR))
                    checked[number] = scene
                    break
        self.assertLessEqual({(15931, 15207), (50024, 15214), (50091, 15213), (50187, 15218)},
                             set(checked.items()))


class SceneTables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = SceneCatalog(cls.tw)

    def test_rows_are_ordered_and_validated(self):
        for kind, scene, count in (('traps', 2050, len(self.tw.rows['spaces.s2050.trap'])),
                                   ('monsters', 4902, 21), ('reservations', 47, 28)):
            with self.subTest(kind=kind):
                rows = getattr(self.catalog, kind)(scene)
                serials = [r['serial_id'] for r in rows]
                self.assertEqual((len(rows), serials), (count, sorted(serials)))
        with self.assertRaises(TableError):
            self.catalog.reservations(4902)     # a missing table is not an empty one
        with self.assertRaises(TableError):
            self.catalog.traps(999999)
        table = 'spaces.s4902.monster'
        serial = min(self.tw.rows[table])
        for field, bad in (('serial_id', serial + 1000), ('position', (1.0, 2.0))):
            with self.subTest(field=field), self.assertRaises(TableError):
                SceneCatalog(changed(self.tw, table, serial, **{field: bad})).monsters(4902)

    def test_start_loaded_spawns_skip_weather_and_unloaded_rows(self):
        for scene, count in ((47, 27), (7, 0), (31, 1), (19287, 26), (19369, 0)):
            with self.subTest(reservation=scene):
                self.assertEqual(len(world_traps.load_world_reservations(self.tw, scene)), count)
        for scene, count in ((4902, 12), (4903, 12), (19287, 1), (19369, 10), (19370, 10)):
            with self.subTest(monster=scene):
                self.assertEqual(len(world_traps.load_world_monsters(self.tw, scene)), count)
        first = {r['serial_id']: r for r in world_traps.load_world_reservations(self.tw, 47)}
        self.assertEqual(first[2]['monsters_No'], (81053,))
        broken = changed(self.tw, 'spaces.s47.reservation', 2, monsters_No=())
        self.assertEqual(len(world_traps.load_world_reservations(broken, 47)), 26)
        self.assertEqual(world_traps.load_world_reservations(self.tw, 74), ())


class TrapGeometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_enter_leave_and_server_armed_rows(self):
        row = self.tw.get('spaces.s2040.trap', 5)
        self.assertEqual((row['type'], row['is_loaded']), (world_traps.TRIGGER, 0))
        x, y, z = row['position']
        self.assertTrue(world_traps.inside(row, (x + row['radius'], y + row['height'], z)))
        self.assertFalse(world_traps.inside(row, (x + row['radius'] + 0.01, y, z)))
        self.assertFalse(world_traps.inside(row, (x, y + row['height'] + 0.01, z)))
        self.assertFalse(world_traps.inside(row, (x, y)))
        self.assertNotIn(5, world_traps.evaluate_traps(self.tw, 2040, row['position']).inside)
        entered = world_traps.evaluate_traps(self.tw, 2040, row['position'], armed={5})
        self.assertIn(5, entered.entered)
        self.assertFalse(entered.left)
        left = world_traps.evaluate_traps(self.tw, 2040, FAR, entered.inside, armed={5})
        self.assertEqual((left.inside, left.left), (frozenset(), entered.inside))
        self.assertEqual(world_traps.evaluate_traps(self.tw, 999999, FAR).inside, frozenset())

    def test_teleport_points_come_from_the_scene_row_only(self):
        row = self.tw.get('spaces.s2050.trap', 6)
        self.assertEqual(world_traps.teleport_target(self.tw, 2050, 6),
                         (2050, tuple(map(float, row['chuansong_zuobiao']))))
        for scene, serial in ((2040, 5), (2050, 999999), (999999, 6), (2050, True)):
            with self.subTest(scene=scene, serial=serial):
                self.assertIsNone(world_traps.teleport_target(self.tw, scene, serial))
        for tw in (changed(self.tw, 'scene_info', 2050),
                   changed(self.tw, 'spaces.s2050.trap', 6, chuansong_zuobiao=(1.0, 2.0))):
            self.assertIsNone(world_traps.teleport_target(tw, 2050, 6))


class InteractiveTraps(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.sent = []

        async def reply(name, *args):
            self.sent.append((name, *args))

        self.row = self.tw.get('spaces.s2040.trap', 5)
        body = SimpleNamespace(spaceno=2040, position=self.row['position'])
        self.player = SimpleNamespace(
            session=SimpleNamespace(state='IN_GAME', reply=reply), pending=False,
            view=SimpleNamespace(epoch=1), combat=SimpleNamespace(dead=False),
            actor=SimpleNamespace(body=body))
        self.instance = None
        self.world = SimpleNamespace(tw=self.tw, dungeons=SimpleNamespace(
            instance_for_player=lambda player: self.instance))

    async def enter(self, serial=5):
        return await world_traps.enter_interactive(self.world, self.player, serial)

    async def press(self, trap_id):
        return await world_traps.press_interactive(self.world, self.player, trap_id)

    async def test_prompt_then_press_once(self):
        trap_id = await self.enter()
        self.assertIsNone(await self.enter())                    # already prompted
        self.assertEqual(await self.press(trap_id.encode()), 5)  # C2S Str arrives as bytes
        self.assertEqual(self.sent, [(PROMPT, trap_id, '5'), (LEAVE, trap_id, '5')])
        self.assertIsNone(await self.press(trap_id))
        self.assertIsNone(await self.enter())                    # already triggered
        self.instance = SimpleNamespace(space_id='other dungeon space')
        self.assertIsNotNone(await self.enter())

    async def test_illegal_and_remote_presses_are_ignored(self):
        body = self.player.actor.body
        for bad in ('nope', b'\xff', 5, None, ['x'], {}):
            self.assertIsNone(await self.press(bad))
        self.assertEqual(self.sent, [])
        for label, spoil in (
                ('far', lambda: setattr(body, 'position', FAR)),
                ('scene', lambda: setattr(body, 'spaceno', 2041)),
                ('transfer', lambda: setattr(self.player.view, 'epoch', 2)),
                ('dead', lambda: setattr(self.player.combat, 'dead', True)),
                ('pending', lambda: setattr(self.player, 'pending', True))):
            with self.subTest(label):
                self.setUp()
                body = self.player.actor.body
                trap_id = await self.enter()
                spoil()
                self.assertIsNone(await self.press(trap_id))
                self.assertEqual([m[0] for m in self.sent], [PROMPT])
                self.assertFalse(self.player.session.trap_memory.triggered)
                self.assertFalse(self.player.session.trap_memory.prompts)

    async def test_only_interactive_rows_in_range_are_prompted(self):
        body = self.player.actor.body
        for scene, serial, kind in ((19287, 10088, world_traps.LOCAL),
                                    (2050, 6, world_traps.TELEPORT_TO_POINT)):
            row = self.tw.get(f'spaces.s{scene}.trap', serial)
            self.assertEqual(row['type'], kind)
            body.spaceno, body.position = scene, row['position']
            self.assertIsNone(await self.enter(serial))
        body.spaceno, body.position = 2040, FAR
        self.assertIsNone(await self.enter())
        body.spaceno, body.position = 74, self.row['position']
        self.assertIsNone(await self.enter())
        self.assertEqual(self.sent, [])

    async def test_leave_withdraws_the_prompt(self):
        self.assertFalse(await world_traps.leave_interactive(self.world, self.player, 5))
        trap_id = await self.enter()
        self.assertTrue(await world_traps.leave_interactive(self.world, self.player, 5))
        self.assertEqual(self.sent[-1], (LEAVE, trap_id, '5'))
        self.assertIsNone(await self.press(trap_id))

    async def test_leave_only_withdraws_same_serial_in_current_scene(self):
        previous = await self.enter()
        body = self.player.actor.body
        body.spaceno = 2041
        body.position = self.tw.get('spaces.s2041.trap', 5)['position']
        self.assertFalse(await world_traps.leave_interactive(self.world, self.player, 5))
        current = await self.enter()
        self.assertTrue(await world_traps.leave_interactive(self.world, self.player, 5))
        self.assertEqual(self.sent, [(PROMPT, previous, '5'), (PROMPT, current, '5'),
                                     (LEAVE, current, '5')])
        self.assertIn(previous, self.player.session.trap_memory.prompts)

    def test_registry_accepts_the_client_signature(self):
        snapshot = Registry(load_rpc_names(rpc_tool.INSTALLED),
                            catalog=RpcCatalog.load(rpc_tool.EXPORT)).current
        method = snapshot.by_name[PRESS]
        self.assertEqual(method.signatures, {(1, 0)})
        self.assertTrue(method.enabled(world=True, travel=False, simulator=False, catalog=True))
        self.assertFalse(method.enabled(world=True, travel=False, simulator=False))


class InteractiveTrapServer(story.GenericStoryLive):
    """Loopback wire round trip. The trap is armed by the test, not by a dungeon event."""

    async def test_press_over_the_wire_checks_the_server_position(self):
        await self.start()
        client, player = await self.enter_school(1, name='机关弟子')
        row = self.world.tw.get('spaces.s2040.trap', 5)
        x, y, z = row['position']
        stash = self._inboxes[client.entity.guid][1]

        async def prompt():
            await self.place(player, 2040, row['position'])
            async with player.lock:
                trap_id = await world_traps.enter_interactive(self.world, player, 5)
            self.assertIsNotNone(trap_id)
            await self.rpc_inbox(client, PROMPT)
            return trap_id

        trap_id = await prompt()
        await self.place(player, 2040, (x + row['radius'] + 3, y, z))
        for value in (trap_id, 'unknown', 7):
            await self.call_rpc(client, PRESS, value)
        await self.barrier(client)
        self.assertFalse(stash.get(LEAVE))
        self.assertFalse(player.session.trap_memory.triggered)

        trap_id = await prompt()
        await self.call_rpc(client, PRESS, trap_id)
        sent = await self.rpc_inbox(client, LEAVE)
        self.assertEqual([v.decode() if type(v) is bytes else v for v in sent], [trap_id, '5'])
        self.assertEqual({serial for _, serial in player.session.trap_memory.triggered}, {5})


if __name__ == '__main__':
    unittest.main()
