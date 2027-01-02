"""EW10 Android movement, water state and monster wall snapshots on loopback."""
import math

from hjyy.protocol.entity_id import new_id
from hjyy.services import actions, airborne, airwalls, chapter, p10_scene_rides, p10_scene_seats, qinggong
from hjyy.services.visibility import Stationary
from tests.integration.test_route1_1_android_wire import LoopbackWire, crossing
from tests.unit.test_ew10a_frames import MAIN, PURE


class Wire(LoopbackWire):
    async def setup_path(self, school, scene, trace, first):
        self.peer, self.role = await self.new_peer(0, school=school)
        await self.arrive(self.peer, self.role, scene, trace[first][1])
        await self.pause_ticks(self.role)
        self.clock()
        await self.move_to(self.role, trace[first][1])
        await self.barrier()
        await self.peer.drain(0.05)
        self.peer.transforms.clear()

    async def sample(self, n, trace=PURE):
        xyz = trace[n][1]
        yaw = trace[n][2] if len(trace[n]) > 2 else None
        await self.pose(xyz, yaw if yaw is not None else self.role.actor.body.yaw)
        self.assertLess(math.dist(self.role.actor.body.position, xyz), .001, n)

    async def test_ground_drop_and_following_moves_commit(self):
        await self.setup_path(6, 23, PURE, 10686)
        x, y, z = self.role.actor.body.position
        await self.pose((x, y-3., z))
        self.assertAlmostEqual(self.role.actor.body.position[1], y-3., places=3)
        await self.peer.call(actions.GROUND, 0)
        await self.peer.call(actions.GROUND, 1)
        await self.barrier()
        await self.pose((x, y-6., z))
        self.assertAlmostEqual(self.role.actor.body.position[1], y-6., places=3)
        self.assertFalse(self.peer.transforms)
        self.clean()

    async def test_ferry_follow_moves_actor_without_owner_transform_push(self):
        self.peer, self.role = await self.new_peer(0, school=4)
        row = p10_scene_seats._ferry(self.world, 34)
        await self.arrive(self.peer, self.role, 34, row['point6'])
        await self.pause_ticks(self.role)
        p = self.role
        self.clock()
        await self.peer.drain(0.05)
        self.peer.transforms.clear()
        async with p.lock:
            driver = Stationary(row['point1'], row['orientation'])
            await p10_scene_rides.follow(self.world, p, driver, source='ferry')
            self.assertFalse(await p.air.tick(p, self.now() + movement_timeout()))
            self.assertEqual(p.actor.body.position, driver.position)
        self.assertFalse(self.peer.transforms)
        self.clean()

    async def test_room_wall_snapshot_reaches_mobile_monster(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        flow = inst.flow
        gate = next(w for w in airwalls.scene(flow.scene).values()
                    if not w.get('is_loaded') and airwalls.ordinary(w))
        a, b = crossing(gate)
        async with self.role.lock:
            mob = flow._station(self.world, inst, 4)
            await self.world.flush_owner(self.role)
            self.assertEqual(mob.body.private_space, inst.space_id)
            mob.body.position = a
            flow.active_walls.add(gate['serial_id'])
            flow._publish_walls()
            self.assertFalse(mob.body._move(self.world, b, 1.))
            self.assertEqual(mob.body.position, a)
            flow.active_walls.remove(gate['serial_id'])
            flow._publish_walls()
            self.assertTrue(mob.body._move(self.world, b, 1.))
            self.assertEqual(mob.body.position, b)
        self.assertEqual(self.server.counters['position_corrections'], 0)

    async def test_p18630_to_p18650_water_transitions_and_positions_commit(self):
        await self.setup_path(3, 19286, PURE, 18617)
        for n in sorted(k for k in PURE if 18617 < k <= 18650):
            value = PURE[n][1]
            if n in (18630, 18644):
                await self.peer.call(value[0], value[1], 19286)
                await self.barrier()
            elif type(value) is tuple:
                await self.sample(n)
        x, y, z = self.role.actor.body.position
        await self.pose((x, y+1.5, z))
        self.assertAlmostEqual(self.role.actor.body.position[1], y+1.5, places=3)
        self.assertFalse(self.peer.transforms)
        self.clean()


def movement_timeout():
    from hjyy.services.movement import DELIVERY_TIMEOUT
    return DELIVERY_TIMEOUT


class Deck(LoopbackWire):
    async def start(self):
        from dataclasses import replace
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def test_late_story_start_cannot_consume_the_exit_recheck(self):
        self.peer, p = await self.checkpoint(6, chapter.rules.END, 1)
        await self.pause_ticks(p)
        self.clock()
        tid = self.active(p, chapter.rules.END)
        number, = self.tw.get('tasks', chapter.rules.END)['animation_no']
        movie = chapter.StoryMovie(number, tid, p.view.epoch)
        async with p.lock:
            p.air.arm_pending_movie(p, movie, self.now())
        self.at(1000*airborne.MOVIE_START_TIMEOUT)
        await self.keyword_call(self.peer, 'rpc_start_cutscene', cutscene_no=number,
                                cutscene_id=new_id(), skill_id_interrupted=0)
        await self.barrier()
        async with p.lock:
            self.assertIsNone(p.air.playback)
            self.assertIs(p.air.expire_pending_movie(p, self.now()), movie)
            self.assertIsNone(p.story_movie)
        self.assertNotIn(number, p.watched_movies)
        self.assertEqual(self.active(p, chapter.rules.END), tid)
        self.clean()
