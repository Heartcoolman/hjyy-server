"""Roll cast and stamina charge stay intact; roll movement envelopes and pullbacks are gone."""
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
        p.actor.set_speed = lambda *a, **k: None
        p.view.collection = None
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

    def jump_jp(self):
        from hjyy.sync.schema import View
        return self.player.actor.properties.snapshot_root('jump', View.OWNER)['JP']

    async def sample(self, elapsed, z, *, x=0, y=0, yaw=0):
        s = self.player.session
        msg = pb.ForwardPosInfo(entityid=s.entity.wire_id, pos=pb.PositionInfo(
            pos=pb.Position(x=x, y=y, z=z), dir=pb.Direction(yaw=yaw)))
        with patch('hjyy.entities.player_avatar.time') as clock:
            clock.monotonic.return_value = 100. + elapsed
            await player_avatar.move(s, msg)

    async def test_roll_cost_deducts_jp_once_and_duplicate_cost_is_unmatched(self):
        p = await self.start(charge=False)
        before = self.jump_jp()
        await self.pay()
        after = self.jump_jp()
        self.assertLess(after, before)
        await self.pay()
        self.assertEqual(self.jump_jp(), after)
        self.assertEqual(p.session.app.counters['position_corrections'], 0)

    async def test_roll_envelope_no_longer_caps_distance_height_or_direction(self):
        p = await self.start(charge=False)
        poses = [(0.01, 18.0, 6.0, -15.0), (0.02, -19.0, 19.5, 19.0), (0.03, 17.5, -19.0, -18.0)]
        for elapsed, x, y, z in poses:
            await self.sample(elapsed, z, x=x, y=y, yaw=math.pi / 2)
            self.assertEqual(p.actor.body.position, (x, y, z))
        for call in p.session.reply.await_args_list:
            self.assertNotEqual(call.args[0], 'on_transform_updated')
        self.assertEqual(p.session.app.counters['position_corrections'], 0)
        self.assertEqual(p.session.app.counters['rejected_moves'], 0)


if __name__ == '__main__':
    unittest.main()
