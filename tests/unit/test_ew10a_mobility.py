"""63.1.1.79 mobility gameplay contracts kept after anti-cheat removal."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hjyy.entities import player_avatar
from hjyy.entities.avatar_members import imp_cutscene
from hjyy.protocol.entity_id import new_id
from hjyy.services import airborne, airwalls, chapter, monsters, p10_scene_rides
from hjyy.services import p10_scene_seats, qinggong
from hjyy.services.tw_data import TwData
from hjyy.sync.schema import View
from tests.unit import test_ew9a_mobility_walls as prev
from tests.unit.test_ew10a_frames import MAIN, PURE


class Replay(unittest.IsolatedAsyncioTestCase):
    cast = prev.Mobility.cast
    end = prev.Mobility.end
    lock = prev.Mobility.lock
    move = prev.Mobility.move
    anchor = prev.Mobility.anchor
    step = prev.Mobility.pose

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        prev.Mobility.setUp(self)
        self.world.app.codec = self.p.session.app.codec

    def local(self, at, point=None):
        args = [self.world.app.codec.wire(self.p.space_id)] if point is None else [list(point), 1]
        self.t.local_move(self.p, point is None, args, at)

    def position(self, frame):
        when, point, *yaw = frame
        self.step(when, point, yaw[0] if yaw else self.home.yaw)

    def jump_root(self):
        return self.p.actor.properties.snapshot_root('jump', View.OWNER)

    def test_p2206_combo_chain_and_local_move_positions_commit_without_rejection(self):
        self.home.school, self.home.body_type = 6, 2
        self.p.state['move_data']['speed'] = self.tw.get('move_speed', 1)['crash']
        self.anchor(74, *PURE[1594])
        for n, (when, value, *_) in PURE.items():
            if not 1594 < n <= 2230:
                continue
            if value == 'start_local_move':
                self.local(when)
            elif value == 'stop_local_move':
                self.local(when, PURE[2209][1])
            elif value == 'rpc_combat_skill_end':
                if self.p.combat.cast is not None:
                    self.end(when)
            elif type(value) is int:
                if self.p.combat.cast is not None:
                    self.end(when)
                main = value if value == 607 else 601
                row = self.tw.get('skill', f'{value}_1')
                from hjyy.services.combat import Cast
                self.p.combat.cast = Cast(row, None, main, n, self.p.view.epoch, b'',
                                          when + 5., yaw=self.home.yaw)
                self.t.begin_skill(self.tw, self.p, when)
            else:
                self.position(PURE[n])
                self.assertEqual(self.home.position, PURE[n][1])
        self.local(PURE[2209][0] + 1., self.home.position)
        self.assertFalse(self.t.local_moving)
        self.assertEqual(self.home.position, PURE[2230][1])

    async def test_p18645_shallow_and_deep_water_flags_follow_water_events(self):
        self.home.school, self.home.body_type = 3, 0
        scene = 19286
        self.anchor(scene, *PURE[18617])
        before_speed = self.home.position
        await qinggong.handle_locked(self.world, self.p, qinggong.WATER, [0, scene], received_at=1.)
        self.assertEqual(self.jump_root()['InWater'], 1)
        await qinggong.handle_locked(self.world, self.p, qinggong.WATER, [1, scene], received_at=1.3)
        self.assertEqual(self.jump_root()['InWater'], 0)
        # Positions across the water line commit without height or room pullbacks.
        self.position(PURE[18645])
        self.assertEqual(self.home.position, PURE[18645][1])
        self.assertEqual(before_speed, PURE[18617][1])

    def test_monster_chase_and_return_respect_own_private_gates(self):
        point = monsters.MonsterPoint.load(self.tw, 2085, 50)
        gates = tuple(w for w in airwalls.scene(point.scene).values()
                      if point.number in w.get('related_boss_no', ()))
        self.assertEqual([w['serial_id'] for w in gates], [1, 2, 3, 4])
        dest = self.tw.get('spaces.s2085.navipoint', 1)['position']
        self.anchor(point.scene, 1., dest, 0.)
        p = self.p
        key = point.scene, p.space_id
        ledger = airwalls.ledger(self.world)
        ledger.set_active(key, gates)
        ledger.set_active((point.scene, new_id()), ())
        mob = monsters.Monster(point, point.location.position, point.location.yaw, point.attrs.copy(),
                               private_space=self.world.app.codec.wire(p.space_id))
        actor = SimpleNamespace(guid=new_id(), sync=Mock())
        mob.hate[p.guid] = 1
        with patch.object(monsters.Monster, 'publish'):
            for i in range(1, 51):
                old = mob.position
                mob.advance(self.world, p, actor, i/10)
                self.assertFalse(airwalls.blocked_segment(self.world, *key, old, mob.position))
            self.assertNotEqual(mob.position, point.location.position)
            self.assertTrue(airwalls.blocked_segment(self.world, *key, mob.position, dest))
            ledger.set_active(key, ())
            for i in range(51, 135):
                mob.advance(self.world, p, actor, i/10)
            ledger.set_active(key, gates)
            self.assertTrue(airwalls.blocked_segment(self.world, *key, mob.position, point.location.position))
            p.space_id = new_id()  # Lost aggro and a different viewer cannot open the old room.
            mob.attrs['HP'] -= 1
            for i in range(135, 231):
                old = mob.position
                mob.advance(self.world, None, actor, i/10)
                self.assertFalse(airwalls.blocked_segment(self.world, *key, old, mob.position))
            self.assertTrue(mob.returning)
            self.assertNotEqual(mob.attrs['HP'], mob.attrs['HP_MAX'])
            ledger.remove(key, [w['serial_id'] for w in gates])
            mob.advance(self.world, None, actor, 35.)
            self.assertFalse(mob.returning)
            self.assertEqual(mob.position, point.location.position)
            self.assertEqual(mob.attrs['HP'], mob.attrs['HP_MAX'])
        special = airwalls.scene(7)[1]
        ledger.set_active((7, p.space_id), (special,))
        self.assertFalse(airwalls.blocked_segment(self.world, 7, p.space_id, *prev.crossing(special)))

    async def test_controlled_ferry_refresh_and_explicit_transform_have_distinct_delivery(self):
        boat = self.tw.get('public_boat_data', 1)
        self.assertEqual(boat['stop_time'], 30)
        duration = math.ceil(math.dist(boat['point6'], boat['point1'])
                             / self.tw.get('move_speed', 1)['boat_speed_normal'])
        with patch.object(p10_scene_seats, 'realm',
                                        return_value=SimpleNamespace(opened=0.)):
            end = boat['stop_time'] + boat['pay_time'] + duration
            old, target = (p10_scene_seats._journey(self.world, boat, t)[2] for t in (end-1, end))
        self.assertGreater(math.dist(old, target), self.t.limits.burst)
        self.anchor(34, end-1, old, 0.)
        p = self.p
        p.session.app.counters = {'position_corrections': 0}
        async with p.lock:
            driver = SimpleNamespace(position=target, yaw=self.home.yaw)
            await p10_scene_rides.follow(self.world, p, driver, source='ferry')
            self.assertEqual(self.home.position, target)
            self.assertIsNone(self.t.landing)
            p.session.reply.assert_not_awaited()
            # Ordinary movement after a ferry step commits directly without a correction.
            self.step(self.t.updated + .1, old, self.home.yaw)
            self.assertEqual(self.home.position, old)
            p.session.reply.assert_not_awaited()
            await player_avatar.apply_local_pose_locked(self.world, p, target, self.home.yaw,
                                                        self.t.updated, source='landing', notify_self=True)
            self.assertEqual(self.home.position, target)
            p.session.reply.assert_awaited_once_with('on_transform_updated', list(target), self.home.yaw)
            self.assertEqual(p.session.app.counters['position_corrections'], 0)

    async def test_story_start_and_playback_timeouts_never_forge_a_watch(self):
        p, air = self.p, self.p.air
        p.watched_movies = set()
        p.session.entity = p.actor.entity
        number, = self.tw.get('tasks', 15250)['animation_no']
        movie = chapter.StoryMovie(number, new_id().hex(), p.view.epoch)
        callback = new_id()
        self.home.spaceno = chapter.rules.SHIP
        self.world.app.config = SimpleNamespace(auto_chapter=True)
        p.state[chapter.TASKS] = {}
        p.state[chapter.FINISHED] = {number: True}
        done = p.state[chapter.FINISHED].copy()
        args = [number, callback, 0]
        start = 1.
        deadline = start + airborne.MOVIE_START_TIMEOUT
        air.arm_pending_movie(p, movie, start)
        self.assertIsNone(air.expire_pending_movie(p, deadline-.001))
        air.arm_pending_movie(p, movie, deadline-.001)
        p.session.frame_received_at = deadline
        await imp_cutscene.prologue(p.session, imp_cutscene.START, args)
        self.assertIsNone(air.playback)
        self.assertIs(air.expire_pending_movie(p, deadline), movie)
        self.assertIsNone(air.expire_pending_movie(p, deadline))
        self.assertIsNone(p.story_movie)
        air.arm_pending_movie(p, movie, deadline)
        other = chapter.StoryMovie(number, new_id().hex(), p.view.epoch)
        p.story_movie = other
        self.assertIsNone(air.expire_pending_movie(p, deadline+airborne.MOVIE_START_TIMEOUT))
        self.assertIs(p.story_movie, other)
        air.arm_pending_movie(p, other, deadline)
        p.session.frame_received_at = deadline+.1
        await imp_cutscene.prologue(p.session, imp_cutscene.START, args)
        self.assertEqual(other.client_id, callback)
        end = air.playback.deadline
        self.assertIsNone(air.expire_pending_movie(p, end))
        self.assertIsNone(air.expire_playback(p, end-.001))
        p.session.frame_received_at = end
        await imp_cutscene.prologue(p.session, imp_cutscene.STOP, [number, callback, 0, 1])
        self.assertIs(air.expire_playback(p, end), other)
        self.assertIsNone(air.expire_playback(p, end))
        self.assertIsNone(p.story_movie)
        self.assertFalse(p.watched_movies)
        self.assertEqual(p.state[chapter.FINISHED], done)
