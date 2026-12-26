"""Actual loopback clients for the runtime, independent of the server's wire encoders."""
import asyncio
from dataclasses import replace
import json
import sqlite3
from threading import Event
from contextlib import closing
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.services.console import Console
from hjyy.services.tables import DEFAULT_TABLES, TableError
from hjyy.sync.live import FieldError
from tests.simulator.peer import PeerView, NOTICES
from tests.simulator.protocol import game_frame, read_area_fields
from scripts.emulator_report import world_report
from .support import OfflineTest


class Framework(OfflineTest):
    def setUp(self):
        super().setUp()
        self.tables = self.root / 'world.json'
        data = json.loads(DEFAULT_TABLES.read_text())
        for row in data['tables']['placements']:
            row['active'] = False
        self.tables.write_text(json.dumps(data))
        self.empty_world = data
        self.config = replace(self.config, framework=True, spaceno=74, id_format='base64',
                              tick_seconds=0.025, world_table=self.tables)

    async def enter(self, c, number=1):
        rows = await c.login(f'test_user_{number:03d}')
        pid = rows[0]['id'] if rows else await c.create(f'测试{number}')
        await c.enter(pid)
        self.assertEqual(c.map_no, 74)
        return c.entity.guid

    async def nearby(self, client, field, target):
        packet = await client.expect(9, pb.AoiGuid)
        self.assertEqual(packet.guid, client.entity.guid)
        self.assertEqual(list(getattr(packet, field)), [target])
        self.assertNotIn(0, getattr(packet, field))
        self.assertNotIn(packet.guid, getattr(packet, field))

    async def created(self, client, guid, kind=b'Npc'):
        msg = await client.expect(12, pb.AreaCreateEntityMsg)
        self.assertEqual((msg.name, msg.type), (kind, pb.AreaCreateEntityMsg.CT_ENTITY))
        self.assertEqual((msg.guid, msg.props.guid, msg.props.pos.guid), (guid, guid, guid))
        self.assertEqual(msg.props.pos.eid, msg.id)
        return read_area_fields(msg.props.props)

    async def update(self, client, target):
        msg = await client.expect(10, pb.AoiProp)
        self.assertEqual(msg.guid, target)
        result = {}
        for item in msg.props:
            path = [value.svalue.decode('ascii') for value in item.path]
            leaf, = read_area_fields([item]).items()
            key, value = leaf
            if path:
                self.assertIn((*path, key), {('attr', 'HP'), ('base', 'level'),
                                             ('base', 'gold'), ('equip_views', 'hide_weapon')})
                self.assertEqual(item.oper, 6)
                result.setdefault(path[0], {})[key] = value
            else:
                result[key] = value
        return result

    async def test_spawn_deduplicate_leave_reenter_remove_and_relogin(self):
        world = (await self.start()).world
        console = Console(world)
        async with self.client() as c:
            me = await self.enter(c)
            self.assertEqual(c.xyz, (416.635, 58.157, 324.037))
            npc = await console.execute('@spawn 1')
            self.assertEqual(npc, await console.execute('@spawn 1'))
            target = npc['guid']
            await self.nearby(c, 'init', target)
            initial = await self.created(c, target)
            self.assertEqual((initial['No'], initial['serial_id']), (315038, 1))
            x, y, z, _ = npc['pose']
            await c.send(c.movement(x+9, y, z))
            await c.time_sync()
            self.assertIn(target, world.players[me].view.members)
            await c.send(c.movement(x+14, y, z))
            await self.nearby(c, 'leave', target)
            await c.send(c.movement(x+9, y, z))
            await c.time_sync()
            self.assertNotIn(target, world.players[me].view.members)
            await c.send(c.movement(x+3, y, z))
            await self.nearby(c, 'enter', target)
            self.assertEqual(await self.created(c, target), initial)
        await self.wait_empty()
        self.assertFalse(world.players)
        async with self.client() as c:
            self.assertNotEqual(await self.enter(c), me)
            await self.nearby(c, 'init', target)
            self.assertEqual(await self.created(c, target), initial)
            self.assertTrue((await console.execute('@despawn 1'))['removed'])
            await self.nearby(c, 'remove', target)
            self.assertFalse((await console.execute('@despawn 1'))['removed'])
            await c.time_sync()
        await self.wait_empty()
        self.assertFalse(any(t.get_name().startswith('world-view-') for t in asyncio.all_tasks()))

    async def test_commands_commit_once_restart_and_rollback(self):
        async with Server(self.config) as self.server:
            admin = Console(self.server.world, test_inventory=True)
            async with self.client() as c:
                guid = await self.enter(c)
                key = 'training-award'
                first = await admin.execute('@add 1 3', operation=key)
                inventory = (await self.update(c, guid))['normal_stuffs_data']
                self.assertEqual(inventory[1]['wrap_count'], 3)
                self.assertEqual(await admin.execute('@add 1 3', operation=key), first)
                with self.assertRaises(ValueError):
                    await admin.execute('@add 1 98')
                with self.assertRaises(FieldError):
                    await admin.execute('@hp 101')
                self.assertEqual((await admin.execute('@dump'))['revision'], 1)
                await admin.execute('@hp 65')
                self.assertEqual(await self.update(c, guid), {'attr': {'HP': 65}})
                await admin.execute('@lv 4')
                self.assertEqual(await self.update(c, guid), {'base': {'level': 4}})
            await self.wait_empty()
        async with Server(self.config) as self.server:
            async with self.client() as c:
                await self.enter(c)
                self.assertEqual(c.avatars[0]['level'], 4)
                self.assertEqual(c.properties['base']['level'], 4)
                self.assertEqual(c.properties['attr']['HP'], 65)
                self.assertEqual(c.properties['normal_stuffs_data'], inventory)
                admin = Console(self.server.world, test_inventory=True)
                self.assertEqual(await admin.execute('@add 1 3', operation=key), first)
                self.assertEqual((await admin.execute('@dump'))['revision'], 3)
                await c.time_sync()
            await self.wait_empty()

    async def test_peer_updates_scoped_by_visibility_and_new_snapshot(self):
        self.config = replace(self.config, share_avatars=True)
        world = (await self.start()).world
        admin = Console(world, test_inventory=True)
        async with self.client() as a, self.client() as b:
            first = await self.enter(a)
            second = await self.enter(b, 2)
            for c, other in ((a, second), (b, first)):
                await self.nearby(c, 'init', other)
                values = await self.created(c, other, b'Avatar')
                self.assertEqual(set(values), {'base', 'equip_views', 'attr'})
                self.assertEqual(values['attr'], {'HP': 1, 'HP_MAX': 1})
                self.assertEqual(set(values['base']), {'nickname','school','body_type','level'})
            with self.assertRaises(ValueError):
                await admin.execute('@hp 22')
            await admin.execute('@hp 52', guid=first)
            self.assertEqual((await self.update(a, first))['attr']['HP'], 52)
            await admin.execute('@add 1 2', guid=first)
            self.assertIn('normal_stuffs_data', await self.update(a, first))
            await admin.execute('@weapon 1', guid=first)
            for c in (a, b):
                self.assertEqual(await self.update(c, first), {'equip_views': {'hide_weapon': 1}})
            x, y, z = a.xyz
            await a.send(a.movement(x+1, y, z, yaw=1.25))
            pos, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual(pos.guid, first)
            self.assertAlmostEqual(pos.pos.x, x+1, places=4)
            self.assertEqual(pos.dir.yaw, 1.25)
            await a.send(a.movement(x+30, y, z))
            await self.nearby(b, 'leave', first)
            await self.nearby(a, 'leave', second)
            await admin.execute('@weapon 0', guid=first)
            await self.update(a, first)
            await a.send(a.movement(x, y, z))
            await self.nearby(b, 'enter', first)
            back = await self.created(b, first, b'Avatar')
            self.assertEqual(back['equip_views']['hide_weapon'], 0)
            self.assertEqual(back['attr'], {'HP': 1, 'HP_MAX': 1})
            self.assertNotIn('normal_stuffs_data', back)
        await self.wait_empty()

    async def pair(self, a, b):
        first = await self.enter(a)
        second = await self.enter(b, 2)
        for c, other in ((a, second), (b, first)):
            await self.nearby(c, 'init', other)
            props = await self.created(c, other, b'Avatar')
            self.assertEqual(props['attr'], {'HP': 1, 'HP_MAX': 1})
        return first, second

    async def test_turn_in_place_stop_only_and_idle_suppression(self):
        self.config = replace(self.config, share_avatars=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            first, _ = await self.pair(a, b)
            x, y, z = a.xyz
            await a.send(a.movement(x+1, y, z, yaw=1.25, speed=4))
            run, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual((run.guid, run.speed), (first, 4))
            stop = game_frame(7, pb.ForwardPosInfo(entityid=a.entity.id, pos=pb.PositionInfo(speed=0)))
            await a.send(stop)
            still, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual((still.pos, still.dir), (run.pos, run.dir))
            self.assertTrue(still.HasField('speed'))
            self.assertEqual(still.speed, 0)
            await a.send(stop)
            await a.call('rpc_stop_run')
            await a.time_sync()
            await asyncio.sleep(3*self.config.tick_seconds)
            await b.time_sync()  # No repeated stop or idle updates before the response.
            turn = pb.PositionInfo(dir=pb.Direction(yaw=-0.75))
            await a.send(game_frame(7, pb.ForwardPosInfo(entityid=a.entity.id, pos=turn)))
            turned, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual((turned.pos, turned.dir.yaw, turned.speed), (run.pos, -0.75, 0))
        await self.wait_empty()

    async def test_android_omitted_speed_then_explicit_stop_and_lost_stop(self):
        self.config = replace(self.config, share_avatars=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            first, _ = await self.pair(a, b)
            x, y, z = a.xyz
            # Android reports explicit coordinates but usually no speed, guid or eid.
            info = pb.PositionInfo(pos=pb.Position(x=x+2, z=z), dir=pb.Direction(yaw=-1.5))
            await a.send(game_frame(7, pb.ForwardPosInfo(entityid=a.entity.id, pos=info)))
            moving, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual(moving.guid, first)
            self.assertAlmostEqual(moving.pos.y, y, places=4)
            self.assertFalse(moving.HasField('speed'))
            await a.call('rpc_stop_run')
            stopped, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual(self.server.counters['run_stops'], 1)
            self.assertTrue(stopped.HasField('speed'))
            self.assertEqual((stopped.pos, stopped.speed), (moving.pos, 0))
            await a.send(a.movement(x+3, y, z, speed=2.5))
            moving, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual(moving.speed, 2.5)
            # No stop arrives. The observer must still stop at the last accepted point.
            stopped, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertTrue(stopped.HasField('speed'))
            self.assertEqual((stopped.pos, stopped.speed), (moving.pos, 0))
            await asyncio.sleep(3*self.config.tick_seconds)
            await b.time_sync()
        await self.wait_empty()

    async def test_android_final_coordinates_follow_stop_before_a_quick_reversal(self):
        self.config = replace(self.config, share_avatars=True)
        await self.start()
        async with self.client() as a, self.client() as b:
            await self.pair(a, b)
            x, y, z = a.xyz

            async def sample(offset, yaw):
                info = pb.PositionInfo(pos=pb.Position(x=x+offset, y=y, z=z), dir=pb.Direction(yaw=yaw))
                await a.send(game_frame(7, pb.ForwardPosInfo(entityid=a.entity.id, pos=info)))
                result, = (await b.expect(8, pb.AoiInfo)).pos
                self.assertAlmostEqual(result.pos.x, x+offset, places=4)
                return result

            self.assertFalse((await sample(1, 1.57)).HasField('speed'))
            await a.call('rpc_stop_run')
            stopped, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual(stopped.speed, 0)
            for offset in (2.1, 2.4):
                result = await sample(offset, 1.58)
                self.assertTrue(result.HasField('speed'))
                self.assertEqual(result.speed, 0)
            self.assertFalse((await sample(1.8, -1.57)).HasField('speed'))
            await a.call('rpc_stop_run')
            await b.expect(8, pb.AoiInfo)
            await a.send(a.movement(x+1.6, y, z, yaw=-1.57, speed=2.5))
            fresh, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual(fresh.speed, 2.5)
        await self.wait_empty()

    async def test_peer_disconnect_relogin_and_independent_wire_audit(self):
        self.config = replace(self.config, share_avatars=True)
        world = (await self.start()).world
        admin = Console(world, test_inventory=True)
        async with self.client() as a:
            first = await self.enter(a)
            view = PeerView(first)

            async def notice(event):
                async with asyncio.timeout(3):
                    result = view.consume(*await a.receive(NOTICES))
                self.assertEqual(result['event'], event)
                return result

            async with self.client() as b:
                second = await self.enter(b, 2)
                self.assertEqual((await notice('visibility'))['entering'], [second])
                self.assertIn('alive', (await notice('create'))['fields'])
                await self.nearby(b, 'init', first)
                await self.created(b, first, b'Avatar')
                for line in ('@hp 42', '@add 1 3', '@weapon 1'):
                    await admin.execute(line, guid=second)
                    await self.update(b, second)
                self.assertEqual((await notice('peer_update'))['fields'], ['equip_views.hide_weapon'])
                await a.time_sync()
            self.assertEqual((await notice('visibility'))['removed'], [second])
            self.assertFalse(view.present)
            async with self.client() as b:
                third = await self.enter(b, 2)
                self.assertNotEqual(third, second)
                self.assertEqual(b.properties['attr']['HP'], 42)
                self.assertEqual(b.properties['normal_stuffs_data'][1]['wrap_count'], 3)
                self.assertEqual((await notice('visibility'))['entering'], [third])
                self.assertIn('alive', (await notice('create'))['fields'])
                self.assertEqual(list(view.present), [third])
                self.assertEqual(list(world.players[first].view.members), [third])
                await a.time_sync()
            self.assertEqual((await notice('visibility'))['removed'], [third])
        await self.wait_empty()

    async def test_mixed_public_level_and_private_balance_inventory_across_relogin(self):
        self.config = replace(self.config, share_avatars=True)
        world = (await self.start()).world
        async with self.client() as a, self.client() as b:
            first, second = await self.pair(a, b)
            self.assertNotIn('gold', a.properties['base'])

            def change(data):
                data['base'].update(level=2, gold=713)
                data['normal_stuffs_data'][1] = {'No': 1, 'index': 1, 'wrap_count': 4}
                return b'mixed'

            receipt = await world.change(first, 'test-mixed', change)
            await world.app.db.delivered(receipt)
            owner = await self.update(a, first)
            self.assertEqual(owner['base'], {'level': 2, 'gold': 713})
            self.assertEqual(owner['normal_stuffs_data'][1]['wrap_count'], 4)
            self.assertEqual(await self.update(b, first), {'base': {'level': 2}})

            def spend(data):
                data['base']['gold'] -= 13
                return b'private'

            receipt = await world.change(first, 'test-private', spend)
            await world.app.db.delivered(receipt)
            self.assertEqual(await self.update(a, first), {'base': {'gold': 700}})
            await Console(world).execute('@weapon 1', guid=first)
            for client in (a, b):
                self.assertEqual(await self.update(client, first), {'equip_views': {'hide_weapon': 1}})
            self.assertNotEqual(first, second)
        await self.wait_empty()
        async with self.client() as a, self.client() as b:
            first = await self.enter(a)
            self.assertEqual(a.properties['base']['gold'], 700)
            self.assertEqual(a.properties['normal_stuffs_data'][1]['wrap_count'], 4)
            await self.enter(b, 2)
            await self.nearby(b, 'init', first)
            other = await self.created(b, first, b'Avatar')
            self.assertEqual(other['base']['level'], 2)
            self.assertEqual(other['equip_views']['hide_weapon'], 1)
            self.assertNotIn('gold', other['base'])
            self.assertNotIn('normal_stuffs_data', other)
            self.assertNotIn('gold', b.properties['base'])
            await b.time_sync()
        await self.wait_empty()

    async def test_invalid_balances_roll_back_with_their_public_changes(self):
        world = (await self.start()).world
        async with self.client() as c:
            guid = await self.enter(c)
            for value in (-1, True, 1 << 63, 2.5):
                def invalid(data):
                    data['base'].update(level=20, gold=value)
                    return b'bad'
                with self.assertRaises(FieldError) as caught:
                    await world.change(guid, 'bad-balance', invalid)
                self.assertEqual(caught.exception.path, ('base', 'gold'))
            self.assertEqual((await Console(world).execute('@dump'))['level'], 1)
            await c.time_sync()
        await self.wait_empty()
        async with self.client() as c:
            await self.enter(c)
            self.assertNotIn('gold', c.properties['base'])
            self.assertEqual(c.properties['base']['level'], 1)
        await self.wait_empty()

    async def test_pair_marker_is_same_space_and_preserves_other_character(self):
        self.config = replace(self.config, share_avatars=True)
        world = (await self.start()).world
        admin = Console(world)
        async with self.client() as a, self.client() as b:
            first, second = await self.pair(a, b)
            with self.assertRaises(TableError):
                await admin.execute('@tp elsewhere', guid=first)
            self.assertEqual(world.players[first].actor.body.position, a.xyz)
            result = await admin.execute('@tp side', guid=first)
            self.assertEqual(result['map'], 74)
            self.assertEqual(world.players[second].actor.body.position, b.xyz)
            correction = await a.expect(11, pb.AreaMessage)
            self.assertEqual(correction.method.index, 1448340713)
            update, = (await b.expect(8, pb.AoiInfo)).pos
            self.assertEqual((update.guid, update.speed), (first, 0))
            self.assertAlmostEqual(update.pos.x, result['position'][0], places=4)
            await admin.execute('@tp far', guid=first)
            await a.expect(11, pb.AreaMessage)
            await self.nearby(b, 'leave', first)
            await self.nearby(a, 'leave', second)
            await admin.execute('@tp home', guid=first)
            await a.expect(11, pb.AreaMessage)
            await self.nearby(b, 'enter', first)
            await self.created(b, first, b'Avatar')
        await self.wait_empty()

    async def test_reload_and_problem_reporting(self):
        world = (await self.start()).world
        admin = Console(world, test_inventory=True)
        original = world.tables
        self.tables.write_text('{}')
        with self.assertRaises(TableError):
            await admin.execute('@reload tables')
        self.assertIs(world.tables, original)
        new = self.empty_world
        new['tables']['placements'][0]['active'] = True
        self.tables.write_text(json.dumps(new))
        await admin.execute('@reload tables')
        self.assertEqual(len(world.npcs), 1)
        await admin.execute('@reload tables')
        self.assertEqual(len(world.npcs), 1)
        before = admin.handlers
        with patch('hjyy.services.console.load_handlers', side_effect=SyntaxError):
            with self.assertRaises(SyntaxError):
                await admin.execute('@reload training')
        self.assertIs(admin.handlers, before)
        with self.assertRaises(ValueError):
            await admin.execute('@reload ../anything')
        await admin.execute('@reload training')
        self.assertIsNot(admin.handlers, before)
        async with self.client() as c:
            guid = await self.enter(c)
            npc = world.npcs[1].guid
            await self.nearby(c, 'init', npc)
            await self.created(c, npc)
            def missing(data):
                data['attr']['unregistered'] = 12
                return b'NOT_COMMITTED'
            with self.assertRaises(FieldError):
                await world.change(guid, 'bad', missing)
            with self.assertRaises(TableError):
                await admin.execute('@add 999 1')
            await c.call(2147483646, {'secret': 'NEVER_PRINT_ME'})
            for _ in range(3):
                # Observed name is for diagnostics only. It must not produce a reply.
                await c.call(1052507898)
            await c.time_sync()
            await admin.execute('@hp 77')
            self.assertEqual((await self.update(c, guid))['attr']['HP'], 77)
        await self.wait_empty()
        log = (self.root/'logs/gaps.jsonl').read_text()
        for name in ['unregistered', 'items.999', '2147483646']:
            self.assertIn(name, log)
        for secret in ['NEVER_PRINT_ME', 'NOT_COMMITTED']:
            self.assertNotIn(secret, log)
        result = world_report(self.root/'logs')
        self.assertEqual((result['unhandled_methods'], result['unresolved_methods']), (2, 1))
        self.assertEqual(result['unhandled'][0]['method'], 'npc_find_all_collections')
        self.assertEqual(result['unhandled'][0]['calls_at_least'], 3)
        with closing(sqlite3.connect(self.config.database)) as db:
            self.assertEqual(db.execute('select count(*) from sync_results').fetchone()[0], 1)

    async def test_default_lab_automatic_spawn_and_reloading(self):
        self.tables.write_bytes(DEFAULT_TABLES.read_bytes())
        world = (await self.start()).world
        admin = Console(world)
        async with self.client() as c:
            await self.enter(c)
            target = world.npcs[3].guid
            await self.nearby(c, 'init', target)
            initial = await self.created(c, target)
            self.assertEqual((initial['No'], initial['serial_id']), (15147, 90003))
            with self.assertRaises(ValueError):
                await admin.execute('@add 1 1')
            await admin.execute('@reload tables')
            self.assertEqual((await admin.execute('@spawn 3'))['guid'], target)
            await c.time_sync()
            self.tables.write_text(json.dumps(self.empty_world))
            await admin.execute('@reload tables')
            await self.nearby(c, 'remove', target)
            self.tables.write_bytes(DEFAULT_TABLES.read_bytes())
            await admin.execute('@reload tables')
            other = world.npcs[3].guid
            self.assertNotEqual(target, other)
            await self.nearby(c, 'enter', other)
            self.assertEqual(await self.created(c, other), initial)
        await self.wait_empty()
        result = world_report(self.root/'logs')
        self.assertEqual(result['world']['events'], {'create': 2, 'remove': 1})
        self.assertFalse(result['world']['sequence_issues'])
        self.assertEqual(result['world']['npc_events'][0]['template'], 15147)

    async def test_same_key_writes_once_and_merges_two_paths(self):
        world = (await self.start()).world
        admin = Console(world, test_inventory=True)
        async with self.client() as c:
            guid = await self.enter(c)
            receipts = await asyncio.gather(*(
                admin.execute('@add 1 1', operation='one-starter') for _ in range(8)))
            self.assertTrue(all(r == receipts[0] for r in receipts))
            self.assertEqual((await self.update(c, guid))['normal_stuffs_data'][1]['wrap_count'], 1)

            def change(data):
                data['attr']['HP'] = 40
                data['attr']['HP'] += 5
                data['base']['level'] = 2
                return b'both'

            await world.change(guid, 'two-fields', change)
            self.assertEqual(await self.update(c, guid), {'attr': {'HP': 45}, 'base': {'level': 2}})
            await admin.execute('@hp 45')
            await asyncio.sleep(0.08)
            await c.time_sync()
            self.assertEqual(self.server.counters['world_update'], 2)

    async def test_cancel_in_flight_commit_keeps_runtime_and_sql_together(self):
        world = (await self.start()).world
        entered, resume = Event(), Event()

        def suspended(data):
            entered.set()
            if not resume.wait(4):
                raise ValueError('Test deadline')
            data['base']['level'] = 5
            return b'changed'

        async with self.client() as c:
            guid = await self.enter(c)
            task = asyncio.create_task(world.change(guid, 'cancel-once', suspended))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                self.assertFalse(task.done())
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(await self.update(c, guid), {'base': {'level': 5}})
            self.assertEqual(world.players[guid].actor.body.level, 5)
            replay = await world.change(guid, 'cancel-once', lambda d: self.fail('executed twice'))
            self.assertEqual(replay.revision, 1)
            await c.time_sync()
        await self.wait_empty()
        async with self.client() as c:
            await self.enter(c)
            self.assertEqual(c.properties['base']['level'], 5)

    async def test_storage_failure_rolls_back_the_level_and_delivery(self):
        world = (await self.start()).world
        admin = Console(world)
        async with self.client() as c:
            guid = await self.enter(c)
            with closing(sqlite3.connect(self.config.database)) as db:
                db.execute("CREATE TRIGGER stop_test BEFORE INSERT ON sync_results "
                           "BEGIN SELECT RAISE(ABORT,'test'); END")
                with self.assertRaises(sqlite3.IntegrityError):
                    await admin.execute('@lv 5')
                self.assertEqual((await admin.execute('@dump'))['revision'], 0)
                self.assertEqual(db.execute('SELECT level FROM avatars').fetchone(), (1,))
                self.assertEqual(db.execute('SELECT count(*) FROM sync_state').fetchone(), (0,))
                db.execute('DROP TRIGGER stop_test')
            await admin.execute('@hp 40')
            self.assertEqual(await self.update(c, guid), {'attr': {'HP': 40}})

    async def test_delivery_error_only_disconnects_that_viewer(self):
        world = (await self.start()).world
        admin = Console(world)
        async with self.client() as a, self.client() as b:
            first = await self.enter(a)
            second = await self.enter(b, 2)
            broken = world.players[first]
            with patch.object(broken.session.conn, 'send_batch', side_effect=ConnectionError):
                npc = await admin.execute('@spawn 3')
                await self.nearby(b, 'init', npc['guid'])
                await self.created(b, npc['guid'])
                await self.expect_closed(a)
                async with asyncio.timeout(2):
                    while first in world.players or broken.view.members:
                        await asyncio.sleep(0.005)
            self.assertEqual(set(world.players), {second})
            await b.time_sync()
        await self.wait_empty()
        self.assertEqual(self.server.counters['world_create'], 1)
