"""63.1.1.79 server-only draft, route1-1-android-20261231.

Fixture keys are protocol line numbers. Old rejected poses, pullbacks and
roof trajectory gates were removed by Plan A. These tests replay recorded
finite poses through Travel.check and keep local-move and jump state checks.
"""
import math
import unittest

from generated import common_pb2 as pb
from hjyy.services import movement
from hjyy.services.tw_data import TwData
from tests.unit import test_route1_1_android_fixes as prior


def ledger():
    import json
    from pathlib import Path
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
    ground = prior.Replay.ground
    lock = prior.Replay.lock

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def reset(self, n, scene, log=MAIN):
        self.setUp()
        self.log = log
        self.world.app.codec = self.p.session.app.codec
        self.home.spaceno = scene
        if log is PURE:
            self.home.school, self.home.body_type = 6, self.tw.get('school_show', 6)['bodytype'][0]
        stamp, point, yaw = log[n]
        if type(point) is tuple:
            self.home.position = point
        if yaw is not None:
            self.home.yaw = yaw

    def pose(self, n, xyz=None, stamp=None):
        when, point, yaw = self.log[n]
        point = xyz or point
        when = stamp or when
        p, body = self.p, self.p.actor.body
        yaw = body.yaw if yaw is None else yaw
        try:
            body.position = self.t.check(body.position, point, yaw, 0., when, player=p)
        except movement.MoveError as exc:
            raise AssertionError((n, body.position, point)) from exc
        body.yaw = yaw
        p.air.observe(p, when)

    def local(self, n, point=None):
        args = [self.p.session.app.codec.wire(self.p.space_id)] if point is None else [list(point), 1]
        self.t.local_move(self.p, point is None, args, self.log[n][0])

    def test_recorded_finite_poses_all_apply_without_pullback(self):
        points = [(n, t, p, yaw) for n, (t, p, yaw) in MAIN.items()
                  if type(p) is tuple and all(-1500. < v < 1500. for v in p)
                  and (yaw is None or abs(yaw) <= math.tau)]
        self.assertGreater(len(points), 20)
        first_n, first_t, first_p, first_yaw = points[0]
        self.reset(first_n, 7, MAIN)
        for n, t, point, yaw in points[1:60]:
            self.pose(n, stamp=t)
            self.assertEqual(self.p.actor.body.position, point)

    def test_local_move_start_stop_flags(self):
        keys = sorted(n for n, v in MAIN.items() if type(v[1]) is tuple)
        self.reset(keys[0], 7, MAIN)
        self.local(keys[1], None)
        self.assertTrue(self.t.local_moving)
        self.local(keys[2], self.p.actor.body.position)
        self.assertFalse(self.t.local_moving)

    async def test_jump_pays_jp_and_ground_contact_resets_airborne(self):
        await self.jump(10., 305)
        self.assertTrue(self.p.air.active)
        self.assertEqual(self.p.air.mode(self.p, 10.1), movement.Motion.FREE_JUMP)
        jp = self.p.state['jump']['JP']
        self.assertTrue(self.p.air.contact(self.p, True, 10.5))
        self.assertFalse(self.p.air.active)
        self.assertTrue(self.p.air.on_land)
        self.assertEqual(self.p.air.mode(self.p, 10.5), movement.Motion.GROUND)
        self.assertLess(self.p.state['jump']['JP'], 300.)
