"""TW 63.1.1.79, server-only draft. No client clock or archive assets in gameplay."""
from hashlib import sha256
from itertools import pairwise
import json
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import airwalls, movement, navigation_data, xianyu_roof as nav
from hjyy.services.tables import BUILD, TableError
from hjyy.services.tw_data import TwData
from tests.unit import requires_archive, test_jinling_air


class Projection(unittest.TestCase):
    @requires_archive
    def test_full_archive_rebuild(self):
        from scripts import prepare_tw_navigation
        self.assertEqual(prepare_tw_navigation.generate(), navigation_data.FILE.read_bytes())

    def test_checksums_version_and_immutable_projection(self):
        load = navigation_data.load
        raw = navigation_data.FILE.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), navigation_data.DIGEST)
        doc = json.loads(raw)
        self.assertEqual(doc['build'], BUILD)
        checksum = doc.pop('sha256')
        self.assertEqual(sha256(json.dumps(doc, sort_keys=True, separators=(',', ':')).encode()
                                ).hexdigest(), checksum)
        for fault in (None, 'build', 'sha256'):
            load.cache_clear()
            changed = raw + b' ' if not fault else json.dumps(doc | {'sha256': checksum, fault: ''}).encode()
            digest = navigation_data.DIGEST if not fault else sha256(changed).hexdigest()
            with (patch.object(Path, 'read_bytes', return_value=changed),
                  patch.object(navigation_data, 'DIGEST', digest), self.assertRaises(TableError)):
                load()
        with self.assertRaises(TypeError):
            load()['edges']['7'][0]['choice'] = 0

    def test_directed_intersection_and_gaps(self):
        doc = navigation_data.load()
        counts = doc['counts']
        self.assertEqual(counts['v1'] + counts['v2'], 1157)
        self.assertEqual((counts['navipoint'], counts['scenes'], counts['nonzero']), (1181, 351, 8489))
        self.assertEqual((counts['unmatched'], counts['zero'], counts['gaps']), (508, 50, 558))
        self.assertEqual(len(doc['edges']), 336)
        self.assertEqual(sum(map(len, doc['edges'].values())), 7981)
        self.assertEqual(counts['nonzero'] - counts['unmatched'], counts['authorized'])
        self.assertTrue(all(e['start'] != e['dest'] and e['nav'] and e['choice'] in range(5)
                            for rows in doc['edges'].values() for e in rows))
        self.assertFalse(any(set(e['nodes']) == {104, 105} for e in doc['edges']['15233']))
        nodes = {e['nodes'] for e in doc['edges']['2731']}
        self.assertIn((583, 585), nodes)
        self.assertIn((585, 584), nodes)
        self.assertNotIn((585, 583), nodes)

    def test_model_bindings_and_all_motion_tracks(self):
        tw = TwData.load()
        models = navigation_data.load()['models']
        self.assertEqual((len({r['school'] for r in models.values()}), len(models)), (10, 22))
        self.assertEqual(sum(len(r['choices']) for r in models.values()), 110)
        for model, data in models.items():
            school = tw.get('school_show', data['school'])
            self.assertEqual(school['model_id_2'][school['bodytype'].index(data['body'])], int(model))
            self.assertEqual(tw.get('model', int(model))['navigation_fly_graph'], data['graph'])
            self.assertEqual(set(data['choices']), set('01234'))
            for flag, clip in data['choices'].items():
                with self.subTest(model=model, choice=flag):
                    self.assertGreater(clip['forward'], 0)
                    self.assertAlmostEqual(clip['end_sec'],
                                           clip['duration'] * clip['time_per'] / clip['play_speed'])
                    self.assertTrue(0 < clip['reach_dest_sec'] <= clip['end_sec'])
                    self.assertEqual(clip['frames'][0], (0, 0, 0, 0))
                    self.assertEqual(clip['frames'][-1][1], 1.)
                    self.assertTrue(clip['path'].endswith('.anim'))
                    self.assertEqual(len(clip['sha256']), 64)
        clip = models['1003']['choices']['3']
        self.assertTrue(clip['path'].endswith('/jump_all.anim'))
        self.assertAlmostEqual(clip['play_speed'], .8)
        self.assertAlmostEqual(clip['reach_dest_sec'], 3.375, places=5)
        self.assertAlmostEqual(clip['end_sec'], 5.530, places=3)

    def test_each_branch_crosses_ascending_descending_and_level_edges(self):
        doc = navigation_data.load()
        routes = {}
        for choice in range(5):
            matching = [r for rows in doc['edges'].values() for r in rows if r['choice'] == choice]
            ordered = sorted(matching, key=lambda r: r['dest'][1] - r['start'][1])
            routes[str(choice)] = (ordered[0], ordered[-1],
                                   min(ordered, key=lambda r: abs(r['dest'][1] - r['start'][1])))
        for model, data in doc['models'].items():
            for flag, clip in data['choices'].items():
                for row in routes[flag]:
                    with self.subTest(model=model, choice=flag, edge=row['nodes']):
                        motion = nav.Qfly.bind(int(model), clip, row['start'], row['dest'])
                        passed = False
                        for (t, a), (u, b) in pairwise(motion.keys):
                            if t >= motion.reach:
                                break
                            steps = math.ceil((u-t) / .24)
                            for i in range(1, steps+1):
                                xyz = tuple(x + (y-x) * i/steps for x, y in zip(a, b))
                                passed |= motion.check(xyz, t + (u-t) * i/steps)
                        self.assertTrue(passed)
                        self.assertGreaterEqual(motion.phase, motion.reach)
                        self.assertTrue(motion.live(motion.end))


class PublicFlight(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        test_jinling_air.JinlingAir.setUp(self)
        self.p.session.entity = self.p.actor.entity
        self.p.space_id = new_id()
        self.world.app.codec = IdCodec('base64')
        self.world.dungeons = None
        self.world.transform_locked = AsyncMock()
        self.origin = self.home.position = (-1140.3843994140625, -1.5867595672607422, -196.8513641357422)
        self.end = self.tw.get('spaces.s7.navipoint', 630)['qinggong_coordinate']
        self.data = dict(graph=self.tw.get('model', 1003)['navigation_fly_graph'].encode(),
                         flag=3, anim_name=b'qfly', dest=list(self.end))

    async def begin(self, stamp=1., *, space=None):
        sid = self.world.app.codec.wire(space or self.p.space_id)
        await nav.local_locked(self.world, self.p, True, [sid], stamp)
        return self.p.air.scripted

    async def arm(self):
        flight = await self.begin()
        self.assertIsNotNone(flight.arm(self.p, self.data, now=1.2))
        self.assertEqual(flight.started, 1.2)
        return flight

    async def stop(self, now, pos=None):
        await nav.local_locked(self.world, self.p, False, [list(pos or self.end), True], now)

    def sample(self, flight, dt, xyz):
        return flight.sample(self.p, xyz, 0., 0., flight.started + dt)

    def to_roof(self, flight):
        for t, xyz in flight.motion.keys:
            if t > flight.motion.reach + 1e-6:
                break
            self.assertTrue(self.sample(flight, t, xyz))
        self.assertTrue(flight.passed)
        self.assertEqual(self.home.position, self.origin)

    async def test_wrong_map_copy_epoch_character_origin_graph_choice_and_destination(self):
        await self.begin(space=new_id())
        self.assertIsNone(self.p.air.scripted)
        p = self.p
        for obj, key, value in ((self.home, 'spaceno', 5), (p, 'space_id', new_id()),
                                (p.view, 'epoch', p.view.epoch+1), (self.home, 'position', self.end),
                                (self.home, 'id', new_id()),
                                (self.home, 'body_type', 3), (p.session, 'state', 'CLOSED')):
            flight = await self.begin()
            with self.subTest(field=key), patch.object(obj, key, value):
                self.assertIsNone(flight.arm(p, self.data, now=1.1))
        with patch.dict(self.world.players, {}, clear=True):
            self.assertIsNone(flight.arm(p, self.data, now=1.1))
        for bad in ({'graph': b''}, {'anim_name': b'jump_all'}, {'flag': 0}, {'flag': True},
                    {'dest': list(self.origin)}, {'dest': [math.nan]*3}, {'extra': 1}):
            flight = await self.begin()
            self.assertIsNone(flight.arm(p, self.data | bad, now=1.1))
            self.assertFalse(flight.armed)
        with patch.object(navigation_data, 'curve', return_value=None):
            self.assertIsNone(flight.arm(p, self.data, now=1.1))

    async def test_single_direction_despite_coincident_nodes_and_unwitnessed_long_edge(self):
        self.home.spaceno = 2731
        one, = (e for e in nav.edges(self.tw, 2731) if e.nav == 784)
        self.home.position = one.start
        flight = await self.begin()
        payload = self.data | dict(flag=one.choice, dest=list(one.dest))
        self.assertIsNotNone(flight.arm(self.p, payload, now=1.1))
        self.home.position = one.dest
        reverse = await self.begin()
        if reverse:
            self.assertIsNone(reverse.arm(self.p, payload | dict(dest=list(one.start)), now=1.1))
        self.assertFalse(any(e.start == one.dest and e.dest == one.start for e in nav.edges(self.tw, 2731)))
        self.home.spaceno = 15233
        self.home.position = (273.0497, -230.8384, 230.4125)  # nav_data 105→104, missing No=2
        dest = (156.9573, -209.5105, -3574.7336)
        self.assertFalse(any(r.dest == dest for r in nav.routes(self.p, scripted=True)))
        self.world.transform_locked.assert_not_called()

    async def test_start_stop_and_expired_or_premature_stop_never_commit(self):
        unarmed = await self.begin()
        self.assertFalse(unarmed.armed)
        await self.stop(1.0004)
        flight = await self.arm()
        await self.stop(flight.started + flight.motion.end)
        for dt, pos in ((3.6, self.end), (6.5, self.end), (5.54, self.origin)):
            flight = await self.arm()
            self.to_roof(flight)
            await self.stop(flight.started + dt, pos)
            self.assertTrue(self.p.air.on_land)
            self.assertIsNone(self.p.air.scripted)
        self.world.transform_locked.assert_not_called()

    async def test_step_height_lateral_progress_and_idle_cannot_fund_displacement(self):
        for bad in ('advance', 'side', 'height', 'delay', 'backward', 'instant'):
            flight = await self.arm()
            frames = flight.motion.keys
            t, xyz = frames[6]
            self.assertTrue(self.sample(flight, t, xyz))
            self.assertFalse(self.p.air.on_land)
            dt, (x, y, z) = frames[12]
            invalid = dict(advance=(dt, frames[29][1]), side=(dt, (x+5., y, z)),
                           height=(dt, (x, y+8., z)), delay=frames[50],
                           backward=(dt, self.origin), instant=(t, self.end))
            with self.subTest(reason=bad), self.assertRaises(movement.MoveError):
                self.sample(flight, *invalid[bad])
            self.assertIsNone(self.p.air.scripted)
            self.assertTrue(self.p.air.on_land)
            self.assertEqual(self.home.position, self.origin)

    async def test_tick_cancels_stale_or_interrupted_flight(self):
        p = self.p
        for obj, field, value in ((p, 'pending', True), (p.combat, 'dead', True),
                                  (p.session, 'state', 'CLOSED'), (p, 'space_id', new_id()),
                                  (p.view, 'epoch', p.view.epoch+1), (self.home, 'spaceno', 5),
                                  (self.home, 'body_type', 3)):
            flight = await self.arm()
            self.sample(flight, *flight.motion.keys[5])
            with self.subTest(field=field), patch.object(obj, field, value):
                await p.air.tick(p, 1.5)
                self.assertIsNone(p.air.scripted)
                self.assertTrue(p.air.on_land)
        await self.arm()
        await p.air.tick(p, 9.)
        self.assertIsNone(p.air.scripted)
        await self.arm()
        with patch.object(type(p.combat), 'forbid_move', True):
            await p.air.tick(p, 1.3)
            self.assertIsNone(p.air.scripted)

    async def test_live_gate_during_motion_and_after_terminal_sample(self):
        flight = await self.arm()
        self.sample(flight, *flight.motion.keys[5])
        with patch.object(nav, 'blocked_segment', return_value=True):
            await self.p.air.tick(self.p, 1.5)
            self.assertIsNone(self.p.air.scripted)
        flight = await self.arm()
        self.to_roof(flight)
        with patch.object(nav, 'blocked_segment', return_value=True) as gate:
            await self.stop(6.74)
            gate.assert_called_with(self.p, self.origin, self.end)
        self.world.transform_locked.assert_not_called()

    async def test_real_instance_gate_overrides_an_exact_public_boundary_crossing(self):
        scene = self.home.spaceno = 2002
        point = self.tw.get('spaces.s2002.navipoint', 93)
        self.home.position = point['position']
        end = point['qinggong_coordinate']
        flow = SimpleNamespace(scene=scene, ended=False)
        wall = airwalls.scene(scene)[32]
        scope = scene, self.p.space_id
        self.assertTrue(airwalls.crosses_wall(wall, self.home.position, end))
        inst = SimpleNamespace(flow=flow, members_in_space={self.p.session.entity.wire_id})
        self.world.dungeons = SimpleNamespace(instance_for_player=lambda _: inst)
        data = self.data | dict(dest=list(end), flag=point['qinggong_choice'])
        for during in (True, False):
            airwalls.ledger(self.world).set_active(scope, ())
            flight = await self.begin()
            self.assertIsNotNone(flight.arm(self.p, data, now=1.))
            self.p.air.on_land = False
            mid = tuple((a+b)/2 for a, b in zip(self.home.position, end))
            self.assertTrue(self.sample(flight, 1.1, mid))
            if not during:
                self.assertTrue(self.sample(flight, 2.2, end))
                self.assertTrue(flight.can_stop(self.p, [list(end), True], 3.3))
            airwalls.ledger(self.world).set_active(scope, (wall,))
            if during:
                await self.p.air.tick(self.p, 2.15)
            else:
                await self.stop(3.3, end)
            self.assertIsNone(self.p.air.scripted)
            self.world.transform_locked.assert_not_called()

    async def test_terminal_hold_and_late_duplicate_cannot_consume_next_candidate(self):
        flight = await self.arm()
        self.to_roof(flight)
        self.p.air.contact(self.p, True, flight.started + 3.5)
        self.assertFalse(self.p.air.on_land)
        for t in (3.6, 4., 5., 5.5):
            self.assertTrue(self.sample(flight, t, self.end))
            self.assertEqual(self.home.position, self.origin)
        await self.stop(6.74)
        self.assertFalse(flight.armed)
        self.assertFalse(flight.can_stop(self.p, [list(self.end), True], 6.74))
        self.world.transform_locked.assert_awaited_once_with(self.p, self.end, self.home.yaw,
                                                             source='navigation_flight')
        self.home.position = self.end  # mock transform receipt
        await self.stop(25.422, self.origin)
        next_flight = await self.begin(26.)
        self.assertIsNotNone(next_flight)
        await self.stop(26.1)
        self.assertIs(self.p.air.scripted, next_flight)
        self.assertFalse(next_flight.armed)
        self.world.transform_locked.assert_awaited_once()
