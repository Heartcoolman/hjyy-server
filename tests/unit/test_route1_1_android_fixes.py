"""TW 63.1.1.79 server-only draft. Dual Android, route1-android-20261231.

The fixture keys are main/pure protocol line numbers. Each value is the
receipt timestamp, XYZ or action, and yaw (missing on rejected poses).
Reuse the last verified yaw. Unlogged selections and STOP coordinates
are reconstructed from the same session's world rows and TW endpoints.
"""
import json
import math
import unittest
from pathlib import Path

from generated import common_pb2 as pb
from hjyy.services import movement, xianyu_roof as nav
from hjyy.services.tw_data import TwData
from tests.unit import test_jinling_air as air, test_route1_mobility_core as core
from tests.unit import test_autonav_qfly_engine as qfly
from tests.unit.test_school_skills_p1a import _monster


def ledger(side):
    fixture = Path(__file__).parents[1] / 'fixtures/route1_android_20261231.json'
    return {int(n): (t, tuple(value) if type(value) is list else value, yaw)
            for n, (t, value, yaw) in json.loads(fixture.read_text())[side].items()}


MAIN, PURE = ledger('main'), ledger('pure')


class Replay(unittest.IsolatedAsyncioTestCase):
    setUp = core.MobilityCore.setUp
    cast = core.MobilityCore.cast
    pay = core.MobilityCore.pay
    end = core.MobilityCore.end
    mount = core.MobilityCore.mount
    jump = air.JinlingAir.jump
    move = air.JinlingAir.move

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def reset(self, line, scene, ledger=MAIN):
        self.setUp()
        stamp, self.home.position, self.home.yaw = ledger[line]
        self.home.spaceno = scene
        self.move(stamp, self.home.position)

    def poses(self, first, last):
        for n, (stamp, point, yaw) in MAIN.items():
            if first <= n <= last and type(point) is tuple:
                self.move(stamp, point)
                if yaw is not None:
                    self.home.yaw = yaw

    def lock(self, placement):
        scene = self.home.spaceno
        row = self.tw.get(f'spaces.s{scene}.monster', placement)
        target = _monster(self.tw, no=row['monster_no'], pos=row['position'], scene=scene)
        self.p.combat.target = target.entity.wire_id
        return self.world.add_monster(target)

    async def roll(self, start, payment):
        self.cast(400, start, MAIN[start][0])
        await self.pay(MAIN[payment][0])
        self.assertTrue(self.t.roll.paid)

    def test_kill_clears_selection_and_visibility_but_keeps_animation(self):
        for source, start, killed, end, serial in ((14665, 14666, 14676, 14694, 9),
                                                   (15392, 15393, 15405, 15418, 3)):
            with self.subTest(start=start):
                self.reset(source, 2040)
                target = self.lock(serial)
                self.assertEqual(target.template, MAIN[killed][1])
                self.cast(407, start, MAIN[start][0], target=target, yaw=self.home.yaw)
                self.poses(start, killed)
                target.body.died, target.body.attrs['HP'] = MAIN[killed][0], 0
                self.p.combat.target = b''
                del self.p.view.members[target.guid]
                self.poses(killed, end)
                self.assertAlmostEqual(self.t.skill.used, self.t.skill.distance, places=4)
                self.p.combat.target = self.p.actor.entity.wire_id
                self.assertIsNone(self.t._active_skill(self.p, MAIN[end][0]))
                self.cast(407, end, MAIN[end][0], target=target)
                self.assertIsNone(self.t.skill)

    def test_pure_late_first_pose_of_ended_locked_root(self):
        for fault in (None, 'expiry', 'epoch', 'missing_end', 'second_cast'):
            with self.subTest(fault=fault):
                self.reset(6080, 74, PURE)
                self.home.school, self.home.body_type = 6, self.tw.get('school_show', 6)['bodytype'][0]
                # Pure W2491, the final Monster motion before P6127.
                target = self.world.add_monster(_monster(self.tw, no=81022, scene=74,
                                                         pos=(40.1634, -26.505, 70.9617)))
                self.cast(607, 1, PURE[6126][0], target=target)
                if fault != 'missing_end':
                    self.end(PURE[6138][0])
                self.cast(601, 2, PURE[6140][0], target=target)
                t, dest, _ = PURE[6143]
                if fault == 'expiry':
                    t += 1.
                if fault == 'epoch':
                    self.p.view.epoch += 1
                if fault == 'second_cast':
                    self.cast(602, 3, t, target=target)
                if fault:
                    with self.assertRaises(movement.MoveError):
                        self.move(t, dest)
                    continue
                self.move(t, dest)
                self.assertIsNone(self.t._previous)
                self.move(*PURE[6146][:2])
                with self.assertRaises(movement.MoveError):
                    self.move(t+.05, PURE[6080][1])

    def test_targetless_return_is_private_and_cannot_move_the_actor(self):
        self.reset(12484, 2040)
        self.t.local_move(self.p, True, [self.p.session.app.codec.wire(self.p.space_id)], MAIN[12486][0])
        self.cast(420, 1, MAIN[12540][0], yaw=self.home.yaw)
        self.poses(12545, 12549)
        before = self.home.position, self.t.remaining, self.t.updated
        for n in (12552, 12553, 12556, 12557, 12567, 12568, 12569):
            stamp, xyz, _ = MAIN[n]
            info = pb.PositionInfo(pos=pb.Position(x=xyz[0], y=xyz[1], z=xyz[2]))
            self.assertEqual(self.t.discard_late_packet(self.p, info, xyz, stamp), 'local_skill_pose', n)
            self.assertEqual(before, (self.home.position, self.t.remaining, self.t.updated))
        self.poses(12572, 12575)
        self.assertEqual(before[0], self.home.position)
        with self.assertRaises(movement.MoveError):
            self.move(MAIN[12575][0], MAIN[12556][1])

    def test_retry_only_after_another_rejection_outside_local_movement(self):
        self.reset(15392, 2040)
        t = self.t
        bad = MAIN[15416][1]
        t.local_move(self.p, True, [self.p.session.app.codec.wire(self.p.space_id)], MAIN[15393][0])
        def reject(n):
            return t.record_rejection(self.p, 'distance_limit', bad, n)

        self.assertEqual(reject(MAIN[15416][0]), 'defer')
        now = MAIN[15421][0]
        self.assertIsNone(t.take_pending_correction(self.p, now))
        t.local_move(self.p, False, [list(bad), 1], now)
        self.assertEqual(t.take_pending_correction(self.p, now), 'distance_limit')
        t.mark_correction_sent(now)
        t.mount_changed(self.p, True)
        for dt in (MAIN[15425][0]-now, MAIN[15427][0]-now, .5, .999):
            self.assertEqual(reject(now+dt), 'suppress')
        self.assertIsNone(t.take_pending_correction(self.p, now+1.))
        for dt in (1., MAIN[14890][0]-MAIN[14679][0], MAIN[15276][0]-MAIN[14679][0]):
            self.assertEqual(reject(now+dt), 'correct')
            t.mark_correction_sent(now+dt)
            self.assertEqual(reject(now+dt+.25), 'suppress')
        self.move(now+38., self.home.position)
        self.assertIsNone(t._recovery)

    async def test_jinling_paid_roll_and_gravity(self):
        self.reset(6514, 7)
        await self.roll(6516, 6520)
        self.poses(6525, 6530)
        self.assertAlmostEqual(self.t.roll.used, 10., places=4)
        await self.roll(6531, 6536)
        self.p.air.on_land = False
        self.poses(6541, 6555)
        self.p.air.on_land = True
        self.poses(6558, 6559)
        # Old correction feedback restarts the fall from the old server Y.
        self.reset(6552, 7)
        self.poses(6568, 6581)
        self.reset(6899, 7)
        self.poses(6900, 6910)
        await self.roll(6911, 6915)
        self.poses(6920, 6928)
        self.reset(6901, 7)
        await self.roll(6911, 6915)
        self.poses(6920, 6920)
        x, y, z = self.home.position
        for drop in (-100., 1.5):
            with self.assertRaises(movement.MoveError):
                self.move(MAIN[6920][0]+1., (x, y+drop, z))

    def test_shoreline_and_fixed_xz_rise(self):
        self.reset(6860, 5)
        self.poses(6868, 6868)
        self.poses(6876, 6879)
        self.mount()
        self.poses(6942, 6987)
        x, y, z = self.home.position
        for i in range(1, 40):
            try:
                self.move(MAIN[6987][0]+i*.1, (x, y+i*.05, z))
            except movement.MoveError:
                break
        self.assertLessEqual(self.home.position[1]-y, movement.GROUND_CLEARANCE)

    async def test_dummy_slide_then_locked_endpoint_and_tiny_first_sample(self):
        for src, start, payment, stop, dash, finish in ((8697, 8743, 8747, 8756, 8777, 8789),
                                                        (8996, 9047, 9051, 9061, 9083, 9095)):
            with self.subTest(first=start):
                self.reset(src, 811)
                await self.roll(start, payment)
                self.poses(payment, stop)
                target = self.lock(1)
                self.cast(420, dash, MAIN[dash][0], target=target)
                self.poses(dash, finish)
                self.assertLess(self.t.skill.deviation(self.home.position), 1e-5)
                self.assertAlmostEqual(self.t.skill.used, self.t.skill.distance)
        self.reset(10180, 811)
        await self.roll(10203, 10207)
        self.poses(10212, 10217)
        self.assertLess(self.t.roll.used, self.t.roll.distance)

    async def test_dummy_backstep_roll_then_target(self):
        self.reset(9208, 811)
        target = self.lock(1)
        self.cast(407, 1, MAIN[9240][0], target=target, yaw=MAIN[9247][2])
        self.poses(9247, 9249)
        self.end(MAIN[9250][0])
        self.cast(401, 2, MAIN[9252][0], target=target)
        self.cast(402, 3, MAIN[9258][0], target=target)
        self.end(MAIN[9263][0])
        await self.roll(9267, 9271)
        self.poses(9276, 9280)
        self.end(MAIN[9281][0])
        self.cast(420, 9283, MAIN[9283][0], target=target)
        self.poses(9292, 9293)
        self.assertLess(math.dist(self.home.position, target.body.position), .001)

    async def test_no_full_roll_at_zero_even_with_a_previous_pose(self):
        self.reset(6514, 7)
        await self.roll(6516, 6520)
        with self.assertRaises(movement.MoveError):
            self.move(MAIN[6516][0], MAIN[6529][1])

    async def test_yunmeng_land_to_run_to_fall(self):
        self.reset(7864, 17)
        self.home.school, self.home.body_type = 3, 0
        for n, (t, value, yaw) in MAIN.items():
            if not 7882 <= n <= 8011:
                continue
            if type(value) is tuple:
                self.move(t, value)
            elif n in (7895, 7952, 7992, 8004):
                self.p.air.contact(self.p, bool(value), t)
            elif type(value) is int:
                deadline = self.p.air.deadline
                await self.jump(t, value)
                if n == 7988:
                    self.assertEqual(self.p.air.jump_state, 4352)
                    self.assertEqual(deadline, self.p.air.deadline)
                    self.assertEqual(self.home.position, MAIN[7864][1])
        self.p.session.app.gaps.record.assert_not_called()
        self.assertFalse(self.p.air.active)
        self.assertEqual(self.home.position, MAIN[8011][1])

    async def test_same_node_jumpdes_after_verified_incoming_edge(self):
        for receipt, start, event, stop in ((11931, 11944, 11957, 11969), (11982, 11993, 12016, 12034),
                                            (14288, 14301, 14310, 14324), (14336, 14347, 14370, 14382)):
            with self.subTest(event=event):
                qfly.PublicFlight.setUp(self)
                self.home.spaceno, self.home.position = 2040, MAIN[start][1]
                p = self.p
                dest = MAIN[receipt][1]
                edge = next(e for e in nav.edges(self.tw, 2040) if e.dest == dest and e.choice == 2)
                path = nav.Route(nav.scope(p), edge.start, edge, p.session, character=self.home.id)
                data = self.data | dict(flag=2, dest=list(MAIN[event][1]))
                flight = await qfly.PublicFlight.begin(self, MAIN[event-2][0])
                self.assertIsNone(flight.arm(p, data, now=MAIN[event][0]))
                p.air.qfly_landing = nav.QflyLanding(path.scope, dest, MAIN[receipt][0], path=path)
                if event in (12016, 14370):
                    p.air.play(p, 204005, b'', MAIN[start][0])
                    p.air.playback.close(p, stopped=MAIN[event-2][0])
                    flight = await qfly.PublicFlight.begin(self, MAIN[event-2][0])
                self.assertIsNone(flight.arm(p, data | dict(flag=3), now=MAIN[event][0]))
                self.assertIsNotNone(flight.arm(p, data, now=MAIN[event][0]))
                for n, (t, point, yaw) in MAIN.items():
                    if event < n < stop and type(point) is tuple:
                        self.assertTrue(flight.sample(p, point, yaw or self.home.yaw, 0., t))
                        self.assertEqual(self.home.position, MAIN[start][1])
                self.assertTrue(flight.can_stop(p, [list(dest), 1], MAIN[stop][0]))

    def test_deck_delayed_third_copy_never_publishes_height(self):
        # STOP payload absent. Reconstruct its XYZ from the third repeated pose.
        p, t = self.p, self.t
        self.home.spaceno = 74
        self.home.position = (-45.352840423583984, 1.9367163181304932, 48.60128402709961)
        self.home.school, self.home.body_type = 6, self.tw.get('school_show', 6)['bodytype'][0]
        p.air.on_land = False
        spec = self.tw.get('guider_task', 200)['special_list']
        path = nav.Route(nav.scope(p), self.home.position, nav.Edge(200, self.home.position, spec[:3], 0))
        guide = nav.ScriptedJump((path,), PURE[6687][0], path=path, last=self.home.position, closed=True)
        t.guide_stop = guide, PURE[6687][0]
        t.local_move(p, True, [p.session.app.codec.wire(p.space_id)], PURE[6688][0])
        self.cast(6201, 1, PURE[6689][0])
        self.assertIsNotNone(t.air_skill)
        tail = PURE[6709][1]
        t.local_move(p, False, [list(tail), 1], PURE[6705][0])
        before = self.home.position, t.updated, t.remaining
        for n in (6706, 6707, 6709):
            self.assertTrue(t.discard_air_skill_tail(p, tail, PURE[n][0]))
            self.assertEqual(before, (self.home.position, t.updated, t.remaining))
        self.assertFalse(t.discard_air_skill_tail(p, tail, PURE[6709][0]+.01))
        with self.assertRaises(movement.MoveError):
            self.move(PURE[6709][0]+.02, tail)
        self.move(*PURE[6712][:2])
