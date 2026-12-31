"""63.1.1.79 server-only draft, route1-1-android-20261231.

Fixture keys are protocol line numbers. Timestamp, XYZ/code and yaw are copied
from the two sessions. Rejected poses omit yaw. STOP arguments, targets and
discarded XYZ are not logged. Reconstructions are identified at their use.
Old server corrections are outputs, never fresh movement inputs.
"""
import json
import math
from pathlib import Path
import unittest

from generated import common_pb2 as pb
from hjyy.services import guides, movement, qinggong, story_navigation as story, xianyu_roof as nav
from hjyy.services.tw_data import TwData
from tests.unit import test_route1_1_android_fixes as prior
from tests.unit.test_school_skills_p1a import _monster


def ledger():
    fixture = Path(__file__).parents[1] / 'fixtures/route1_1_android_20261231.json'
    logs = json.loads(fixture.read_text())
    return ({int(n): (t, tuple(v) if type(v) is list else v, yaw)
             for n, (t, v, yaw) in logs[side].items()} for side in ('main', 'pure'))


MAIN, PURE = ledger()


def info(xyz):
    return pb.PositionInfo(pos=pb.Position(x=xyz[0], y=xyz[1], z=xyz[2]))


class Replay(unittest.IsolatedAsyncioTestCase):
    setUp = prior.Replay.setUp
    move = prior.Replay.move
    cast = prior.Replay.cast
    end = prior.Replay.end
    pay = prior.Replay.pay
    jump = prior.Replay.jump
    lock = prior.Replay.lock

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def reset(self, n, scene, log=MAIN):
        self.setUp()
        self.log = log
        self.p.roof = None
        self.world.app.codec = self.p.session.app.codec
        self.home.spaceno = scene
        if log is PURE:
            self.home.school, self.home.body_type = 6, 2
        stamp, self.home.position, self.home.yaw = log[n]
        self.pose(n)

    def pose(self, n, xyz=None, stamp=None):
        when, point, yaw = self.log[n]
        point = xyz or point
        when = stamp or when
        p, body = self.p, self.p.actor.body
        yaw = body.yaw if yaw is None else yaw
        try:
            extra = p.air.check(p, point, when)
            body.position = self.t.check(body.position, point, yaw, 0., when, player=p,
                                         speed_limit=p.air.speed_limit, vertical_return=extra)
        except movement.MoveError as exc:
            raise AssertionError((n, exc.detail, body.position, point)) from exc
        body.yaw = yaw
        p.air.observe(p, when)

    def local(self, n, point=None):
        args = [self.p.session.app.codec.wire(self.p.space_id)] if point is None else [list(point), 1]
        self.t.local_move(self.p, point is None, args, self.log[n][0])

    async def test_dummy_backwards_setup_clipped_roll_and_held_target(self):
        for origin, start, paid, end, restore in ((8255, 8268, 8271, 8288, None),
                                                 (8551, 8566, 8569, 8589, 8593),
                                                 (9199, 9214, 9217, 9237, 9241)):
            with self.subTest(start=start):
                self.reset(origin, 811)
                if start != 8268:
                    self.p.air.contact(self.p, False, MAIN[8558 if start == 8566 else 9201][0])
                self.cast(400, start, MAIN[start][0])
                await self.pay(MAIN[paid][0])
                roll = self.t.roll
                self.assertTrue(roll.paid)
                for n, (stamp, v, _) in MAIN.items():
                    if not paid < n < end:
                        continue
                    if type(v) is tuple:
                        self.pose(n)
                    elif type(v) is bool:
                        self.p.air.contact(self.p, bool(v), stamp)
                self.assertLessEqual(roll.used, roll.distance)
                self.end(MAIN[end][0])
                if not restore:
                    self.cast(420, 8291, MAIN[8291][0], target=self.lock(1))
                    for n in (8297, 8300, 8303, 8304):
                        self.pose(n)
                    self.assertLess(self.t.skill.deviation(self.home.position), 1e-4)
                    continue
                self.pose(restore-2)
                self.pose(restore-1)
                self.pose(restore)
                self.assertLess(math.dist(self.home.position, MAIN[origin][1]), .001)
                self.assertIsNone(self.t._roll_return)
                # Follow the restored upper track. Lower poses after the old
                # corrections belong to the displaced server's feedback loop.
                last = 8685 if restore == 8593 else 9574
                upper = []
                for n, (stamp, point, yaw) in MAIN.items():
                    if restore < n <= last:
                        if n == 9410:
                            self.assertFalse(await self.p.air.tick(self.p, stamp))
                        elif type(point) is tuple and yaw is None:
                            self.pose(n)
                            upper.append(n)
                self.assertEqual(upper[-1], last)

    def test_local_round_trip_early_key_and_return(self):
        self.reset(6274, 17)
        self.local(6778)
        self.cast(420, 1, MAIN[6780][0], yaw=self.home.yaw)
        for n in range(6786, 6791):
            self.pose(n)
        saved = self.home.position, self.t.updated, self.t.remaining
        for n in (6791, 6792, 6797, 6798, 6799, 6800, 6801, 6802):
            stamp, point, _ = MAIN[n]
            if n in (6792, 6797):
                # The two discarded XYZs are missing. Evaluate the archived
                # key at the packet's age using the checked stationary pose.
                action = self.t._action
                age = stamp-action.start
                distance = min(action.local_track[2], key=lambda k: abs(k[0]-age))[3]
                x, y, z = saved[0]
                point = x+math.sin(action.heading)*distance, y, z+math.cos(action.heading)*distance
            self.assertEqual(self.t.discard_late_packet(self.p, info(point), point, stamp),
                             'local_skill_pose', n)
            self.assertEqual(saved, (self.home.position, self.t.updated, self.t.remaining))
        for n in (6803, 6804):
            stamp, point, _ = MAIN[n]
            self.assertIsNone(self.t.discard_late_packet(self.p, info(point), point, stamp))
            self.pose(n)
        self.assertFalse(self.t._action.local_track)
        self.assertLess(math.dist(self.home.position, saved[0]), 1e-5)
        when, fake, _ = MAIN[6798]
        self.assertIsNone(self.t.discard_late_packet(self.p, info(fake), fake, when+5))
        with self.assertRaises(movement.MoveError):
            self.t.check(self.home.position, fake, self.home.yaw, 0., when+5, player=self.p)

    async def test_yunmeng_platform_and_all_paid_rounds(self):
        self.reset(7356, 17)
        self.home.school, self.home.body_type = 3, 0
        p = self.p
        repeated = {7620: 7713, 7624: 7722, 7626: 7723, 7628: 7724, 7633: 7729, 7635: 7730}
        for n, (stamp, value, _) in MAIN.items():
            if not 7399 <= n <= 7915:
                continue
            if n in (7565, 7768):
                self.assertFalse(await p.air.tick(p, stamp))
            elif type(value) is tuple:
                self.pose(n)
            elif type(value) is bool:
                p.air.contact(p, bool(value), stamp)
            elif type(value) is int:
                await self.jump(stamp, value)
                if value & qinggong.START:
                    self.assertEqual(p.air.jump_state, value, n)
            elif n in repeated:
                # Match the six missing pre-7640 samples to the adjacent
                # repeat of the same 305/306 from the same floor.
                self.pose(n, MAIN[repeated[n]][1])
            elif n in (7597, 7602, 7683, 7690):
                # Old rollback discarded the two terminal contact pairs
                # without logging coordinates. Reuse the next verified floor.
                self.pose(n, MAIN[7749][1])
        p.session.app.gaps.record.assert_not_called()
        self.assertFalse(p.air.active)
        self.assertEqual(self.home.position, MAIN[7915][1])

    async def test_locked_root_near_unarmed_navigation_then_boarding(self):
        self.reset(2288, 74, PURE)
        p = self.p
        self.local(2289)
        await nav.local_locked(self.world, p, True, [self.world.app.codec.wire(p.space_id)], PURE[2289][0])
        self.assertEqual(p.air.scripted.nav, 45)
        self.assertFalse(p.air.scripted.armed)
        # Last monster movement before the cast, pure-world W1178.
        # The lock is inferred. P2289 also created an unarmed candidate.
        target = self.world.add_monster(_monster(self.tw, no=81022, scene=74,
                                                pos=(37.9568, -26.1676, 68.7308)))
        p.combat.target = target.entity.wire_id
        for n in (2291, 2302, 2307, 2316, 2329):
            if n in (2316, 2329):
                self.end(PURE[n-3][0])
            self.cast(PURE[n][1], n, PURE[n][0], target=target)
        self.assertIsNotNone(self.t._previous)
        for n in (2331, 2332, 2334, 2335, 2336, 2339, 2340):
            self.pose(n)
            self.assertIsNone(self.t._previous)
        self.end(PURE[2341][0])
        p.state['move_data']['speed'] = self.tw.get('move_speed', 1)['crash']
        for n in range(2678, 2698):
            if n in PURE:
                self.pose(n)

    def test_chapter_contact_once(self):
        self.reset(2697, 74, PURE)
        stamp, point, yaw = PURE[2710]
        self.home.position = point
        self.t.relocate(stamp, settle=True)
        self.t.relocation = None  # local_locked already confirmed STOP
        for n in (2711, 2722, 2723):
            self.pose(n)
        x, y, z = self.home.position
        with self.assertRaises(movement.MoveError):
            self.t.check(self.home.position, (x, y+1.54, z), yaw, 0., PURE[2723][0], player=self.p)

    async def test_active_guide_flag_does_not_change_the_edge(self):
        from tests.unit import test_ew7a_mobility_tails_and_mf as lessons
        from tests.unit import test_autonav_qfly_engine as qfly
        qfly.PublicFlight.setUp(self)
        self.p.session.app.codec = self.world.app.codec
        self.t, self.log = self.p.travel, PURE
        lessons.Replay.lesson(self, 50605, (2052, *PURE[2052][:2]))
        p = self.p
        p.guide_progress = guides.Progress(epoch=p.view.epoch, active=(11, 14))
        p.session.frame_received_at = PURE[2054][0]
        await story.local_move(p.session, story.START, [self.world.app.codec.wire(p.space_id)])
        flight = p.roof
        self.assertEqual(flight.nav, 22)
        stamp, point, _ = PURE[2057]
        model = movement._model(self.tw, self.home)
        data = dict(flag=0, dest=list(point), graph=self.tw.get('model', model)['navigation_fly_graph'].encode(),
                    anim_name=b'qfly')
        p.guide_progress.active = (11, 13)
        self.assertIsNone(flight.arm(p, data, now=stamp))
        p.guide_progress.active = (11, 14)
        self.assertIsNone(flight.arm(p, data | dict(dest=list(PURE[2157][1])), now=stamp))
        self.assertIsNone(flight.arm(p, data | dict(flag=3), now=stamp))
        self.assertIsNotNone(flight.arm(p, data, now=stamp))
        self.assertEqual(flight.path.dest, PURE[2077][1])
        self.assertEqual(flight.path.edge.choice, 1)
        self.assertEqual(self.home.position, PURE[2052][1])

    def test_double_local_stop_map_echo_is_not_a_teleport(self):
        self.reset(2160, 74, PURE)
        for n in (2186, 2209):
            stamp, point, _ = PURE[n]
            saved = self.home.position, self.t.updated, self.t.remaining
            # Reconstruct STOP from the following speedless physics pose.
            self.local(n-4)
            self.local(n-3, point)
            self.local(n-2)
            self.local(n-1, point)
            self.assertEqual(self.t.discard_late_packet(self.p, info(point), point, stamp), 'local_stop')
            self.assertEqual((self.home.position, self.t.updated, self.t.remaining), saved)
            self.assertIsNone(self.t.discard_late_packet(self.p, info(point), point, stamp))
            with self.assertRaises(movement.MoveError):
                self.t.check(self.home.position, point, self.home.yaw, 0., stamp, player=self.p)
            self.pose(n+3)
            self.pose(n+4)

    def test_delayed_regular_sender_on_deck(self):
        for case in ('live', 'expired', 'early_end', 'other_cast', 'late', 'shift', 'land'):
            with self.subTest(case=case):
                self.reset(2790, 74, PURE)
                p, travel = self.p, self.t
                p.air.on_land = False
                spec = self.tw.get('guider_task', 200)['special_list']
                edge = nav.Edge(200, self.home.position, spec[:3], 0)
                path = nav.Route(nav.scope(p), self.home.position, edge)
                at = PURE[2800][0]
                guide = nav.ScriptedJump((path,), at, path=path, last=self.home.position, closed=True)
                travel.guide_stop = guide, at
                self.local(2801)
                cast = self.cast(6201, 1, PURE[2802][0])
                cast.expiry = PURE[2803][0]+self.tw.get('operation_config', 1)['skill_save_time']
                stamp, tail, _ = PURE[2821]
                # STOP, P2819 and P2820 have no logged XYZ. Hold P2821's
                # coordinates at all three receipts as in the 1.1 replay.
                self.local(2818, tail)
                saved = self.home.position, travel.updated, travel.remaining
                for n in (2819, 2820):
                    self.assertTrue(travel.discard_air_skill_tail(p, tail, PURE[n][0]))
                if case == 'expired':
                    p.combat._expire_cast(p, cast.expiry)
                if case == 'early_end':
                    self.end(PURE[2820][0])
                if case == 'other_cast':
                    self.cast(601, 2, stamp)
                if case == 'late':
                    stamp = PURE[2824][0]
                if case == 'shift':
                    tail = PURE[2824][1]
                if case == 'land':
                    p.air.contact(p, True, stamp)
                self.assertEqual(travel.discard_air_skill_tail(p, tail, stamp), case in ('live', 'expired'))
                self.assertFalse(travel.discard_air_skill_tail(p, tail, stamp+.001))
                self.assertEqual(saved, (self.home.position, travel.updated, travel.remaining))
                if case == 'live':
                    for n in (2824, 2825, 2827, 2828, 2829, 2830):
                        self.pose(n)

    async def test_paid_stage_one_during_contact_keeps_original_rollback(self):
        for code in (305, 337, 401):
            for fault in (None, 'deadline', 'empty'):
                with self.subTest(code=code, fault=fault):
                    self.reset(7356, 17)
                    p, home = self.p, self.home.position
                    await self.jump(MAIN[7399][0], 305)
                    p.air.contact(p, False, MAIN[7404][0])
                    self.pose(7409)
                    p.air.contact(p, True, MAIN[7411][0])
                    self.pose(7411, MAIN[7407][1])
                    await self.jump(MAIN[7411][0], 2081)
                    deadline = p.air.deadline
                    when = deadline if fault == 'deadline' else MAIN[7415][0]
                    if fault == 'empty':
                        p.state['jump'].update(JP=0., JP_resume_ts=when)
                    jp = p.state['jump']['JP']
                    await self.jump(when, code)
                    if fault:
                        self.assertEqual((p.air.jump_state, p.air.deadline, p.state['jump']['JP']),
                                         (0, deadline, jp))
                    else:
                        self.assertEqual(p.air.jump_state, code)
                        self.assertLess(p.state['jump']['JP'], jp)
                    self.assertIsNot(p.actor.body, self.home)
                    self.assertEqual(self.home.position, home)
                    self.assertTrue(await p.air.tick(p, p.air.deadline))
                    self.assertEqual(p.actor.body.position, home)

    def test_floor_contact_requires_one_recent_grounded_transform(self):
        stamp, anchor, yaw = PURE[2710]
        now, landed, _ = PURE[2711]
        for case in ('rollback', 'air', 'epoch', 'horizontal', 'high', 'second', 'late'):
            with self.subTest(case=case):
                self.reset(2697, 74, PURE)
                p, t = self.p, self.t
                self.home.position = anchor
                t.relocate(stamp, settle=case != 'rollback')
                x, y, z = landed
                if case == 'second':
                    self.pose(2711, anchor, stamp+.01)
                if case == 'air':
                    p.air.contact(p, False, stamp)
                if case == 'epoch':
                    p.view.epoch += 1
                if case == 'horizontal':
                    x += movement.ARRIVAL_RADIUS + .01
                if case == 'high':
                    y += y-anchor[1]
                with self.assertRaises(movement.MoveError):
                    t.check(anchor, (x, y, z), yaw, 0., PURE[2722][0] if case == 'late' else now, player=p)
                self.assertEqual(self.home.position, anchor)

    async def test_old_timeout_feedback_cannot_fund_an_unpaid_ascent(self):
        # A displaced server sent P9327 down to the old lower floor.
        # Replay its subsequent RUN/FALL separately. The upper stream
        # is not an 8.56 m rise grant for somebody still on that floor.
        self.reset(9330, 811)
        for n, (stamp, value, _) in MAIN.items():
            if 9330 < n <= 9362:
                if type(value) is bool:
                    self.p.air.contact(self.p, value, stamp)
                elif type(value) is int:
                    await self.jump(stamp, value)
                elif type(value) is tuple:
                    self.pose(n)
        when, upper, _ = MAIN[9363]
        with self.assertRaises(movement.MoveError):
            extra = self.p.air.check(self.p, upper, when)
            body = self.p.actor.body
            self.t.check(body.position, upper, body.yaw, 0., when, player=self.p, vertical_return=extra)
        self.assertEqual(self.home.position, MAIN[9330][1])
        self.assertTrue(await self.p.air.tick(self.p, MAIN[9410][0]))
        self.assertEqual(self.home.position, MAIN[9330][1])

    async def test_reverse_setup_cannot_buy_another_roll_or_turn(self):
        self.reset(8551, 811)
        self.p.air.contact(self.p, False, MAIN[8558][0])
        self.cast(400, 1, MAIN[8566][0])
        await self.pay(MAIN[8569][0])
        self.pose(8574)
        self.pose(8575)
        roll = self.t.roll
        self.assertTrue(roll.reverse_setup)
        before = self.p.state['jump']['JP'], self.t.remaining, roll.used
        await self.pay(MAIN[8578][0])
        self.assertEqual((self.p.state['jump']['JP'], self.t.remaining, roll.used), before)
        x, y, z = self.home.position
        for angle in (roll.heading, roll.heading + math.pi / 2):
            length = roll.distance-roll.used+movement.ARRIVAL_RADIUS
            bad = x+math.sin(angle)*length, y, z+math.cos(angle)*length
            with self.assertRaises(movement.MoveError):
                self.t.check(self.home.position, bad, angle, 0., MAIN[8583][0], player=self.p)
        self.assertEqual((self.p.state['jump']['JP'], self.t.remaining, roll.used), before)
