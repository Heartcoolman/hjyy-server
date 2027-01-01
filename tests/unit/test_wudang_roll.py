"""TW 400. Use actual server cast, stamina transaction and Android position path."""
from collections import Counter
import math
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.services import actions, mounts, qinggong
from hjyy.services.airborne import Airborne
from hjyy.services.movement import Limits, Travel
from hjyy.services.tw_data import TwData
from tests.unit.test_school_skills_p1a import _World, _character, _cast_args


class WudangRoll(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    async def start(self, body=1, *, charge=True, skill=400):
        self.world = _World(self.tw)
        p = self.player = _character(self.tw, school=4, scene=74, level=1)
        self.world.add(p)
        p.actor.body.body_type = body
        p.actor.body.id = 1
        p.actor.moved_without_speed = lambda now: None
        p.view.collection = p.roof = p.roof_retry = None
        p.air = Airborne()
        p.travel = Travel.start(Limits((-20,) * 3, (20,) * 3, 14, 4), 100.)
        s = p.session
        s.move_count, s.char, s.entity = 0, p.actor.body, p.actor.entity
        s.reply = AsyncMock()
        s.app.space = SimpleNamespace(occupants={1: s.char})
        s.app.config = SimpleNamespace(auto_chapter=False, catalog_items=False)
        s.app.counters = Counter()
        s.app.gaps = SimpleNamespace(record=lambda *a, **kw: None)
        mounts.initialize(p.state, self.tw, 74, 100.)
        qinggong.initialize(p.state, self.tw, 100.)
        with patch('hjyy.services.combat.time') as clock:
            clock.monotonic.return_value = 100.
            self.assertIsNone(await p.combat.begin(self.world, p, _cast_args(skill), 100.))
        if charge:
            await self.pay()
        return p

    async def pay(self):
        with patch('hjyy.services.qinggong.time') as clock:
            clock.time.return_value = clock.monotonic.return_value = 100.
            await qinggong.handle_locked(self.world, self.player, actions.ROLL_COST, [])

    async def sample(self, elapsed, z, *, x=0, y=0, yaw=0, accepted=True):
        s = self.player.session
        msg = pb.ForwardPosInfo(entityid=s.entity.wire_id, pos=pb.PositionInfo(
            pos=pb.Position(x=x, y=y, z=z), dir=pb.Direction(yaw=yaw)))
        previous = s.move_count
        with patch('hjyy.entities.player_avatar.time') as clock:
            clock.monotonic.return_value = 100. + elapsed
            await player_avatar.move(s, msg)
        self.assertEqual(s.move_count - previous, int(accepted), (elapsed, x, y, z))

    async def test_paid_motion_uses_new_facing_and_only_one_distance(self):
        p = await self.start()
        await self.sample(.033, 0, x=.554, yaw=math.pi/2)
        await self.sample(.133, 0, x=6.064, yaw=math.pi/2)
        await self.pay()  # Repeated cost does not refresh the distance.
        await self.sample(.20, 0, x=10.5, yaw=math.pi/2, accepted=False)
        await self.sample(.233, 0, x=10, yaw=math.pi/2)
        await self.sample(.234, 0, x=11, yaw=math.pi/2, accepted=False)
        self.assertEqual(p.travel.remaining, 0)

    async def test_smaller_body_has_own_cap(self):
        await self.start(3)
        await self.sample(.10, 2.10)
        await self.sample(.233, 6.42)
        await self.sample(.266, 8.6, accepted=False)
        await self.sample(.266, 8.34)

    async def test_no_teleport_no_vertical_or_sideways_credit(self):
        await self.start()
        await self.sample(.01, 10, accepted=False)
        await self.sample(.02, .55)
        await self.sample(.021, 9, accepted=False)
        await self.sample(.13, -6, accepted=False)
        await self.sample(.13, .55, x=6, yaw=math.pi/2, accepted=False)
        await self.sample(.13, 6, y=5, accepted=False)
        await self.sample(.13, 6)
        await self.start()
        await self.sample(.20, .554)
        await self.sample(.201, 10, accepted=False)

    async def test_requires_matching_paid_live_cast_and_ground(self):
        for case in ('unpaid', 'insufficient', 'wrong_skill', 'model', 'end', 'epoch',
                     'relocate', 'air', 'expired', 'dead'):
            with self.subTest(case=case):
                p = await self.start(2 if case == 'model' else 1,
                                     charge=case not in ('unpaid', 'insufficient'),
                                     skill=401 if case == 'wrong_skill' else 400)
                if case == 'insufficient':
                    p.state['jump']['JP'] = 0.
                    await self.pay()
                await self.sample(.033, .554)
                if case == 'end':
                    # An early end freezes less than the next 6.064 m sample.
                    self.assertIsNone(p.combat.end(p, [400, 0, 2], 100.04, received_at=100.04))
                elif case == 'epoch':
                    p.view.epoch += 1
                elif case == 'relocate':
                    p.travel.relocate(100.04)
                elif case == 'air':
                    p.air._ground = p.actor.body
                elif case == 'dead':
                    p.combat.dead = True
                    p.actor.transform = lambda: pb.PositionInfo(pos=pb.Position(z=.554))
                await self.sample(1.468 if case == 'expired' else .133, 6.064, accepted=False)
