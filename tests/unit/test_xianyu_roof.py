"""Roof/local-move anti-cheat is deleted; JumpDes and local move stay session-scoped."""
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import actions, mounts, qinggong, world_traps
from hjyy.services.airborne import Airborne
from hjyy.services.movement import Limits, Travel
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.storage.models import Character
from hjyy.entities.avatar_members import imp_local_queries, imp_story_navigation
from tests.unit.test_school_skills_p1a import _World, _character


class XianyuRoof(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)
        self.world.app.gaps = Mock()
        p = self.p = _character(self.tw, school=4, scene=2040, level=50)
        self.world.add(p)
        p.air = Airborne()
        p.travel = Travel.start(Limits((-2000,) * 3, (2000,) * 3, 14, 4), 0.)
        p.session.entity = p.actor.entity
        p.session.state = 'IN_GAME'
        p.session.log = Mock()
        p.session.reply, p.session.app.gaps = AsyncMock(), Mock()
        p.space_id = new_id()
        self.world.app.codec = IdCodec('base64')
        self.flow = SimpleNamespace(quest=32, ended=False, **{
            attr: self.tw.rows[f'spaces.s2040.{name}'] for attr, name in
            (('navipoints', 'navipoint'), ('traps', 'trap'), ('quests', 'quest'))})
        self.inst = SimpleNamespace(flow=self.flow, members_in_space={p.session.entity.wire_id})
        self.world.dungeons = SimpleNamespace(instance_for_player=lambda _: self.inst)
        self.world.transform_locked = AsyncMock()
        self.origin = (320.40189, -217.75668, 592.41333)
        self.home = p.actor.body = Character(new_id(), '轻功', 50, 4, 1, {}, 2040, self.origin, 0., 1)
        qinggong.initialize(p.state, self.tw, 0.)
        mounts.initialize(p.state, self.tw, 2040, 0.)

    async def jump(self, when, code):
        clock = SimpleNamespace(time=lambda: when, monotonic=lambda: when)
        with patch.object(qinggong, 'time', clock):
            await qinggong.handle_locked(self.world, self.p, actions.JUMP, [code, [], 0.])

    def move(self, when, pos):
        p, body = self.p, self.p.actor.body
        body.position = p.travel.check(body.position, pos, body.yaw, 0., when, player=p)
        return p.air.observe(p, when)

    def test_anticheat_navigation_modules_are_removed(self):
        self.assertIsNone(importlib.util.find_spec('hjyy.services.xianyu_roof'))
        self.assertIsNone(importlib.util.find_spec('hjyy.services.story_navigation'))

    async def test_local_move_start_stop_update_local_state_without_route_checks(self):
        self.p.actor.stop_run = Mock()
        start = imp_story_navigation.START
        stop = imp_story_navigation.STOP
        await imp_story_navigation.local_move(self.p.session, start, (900.0, 400.0, -800.0))
        self.assertTrue(self.p.travel.local_moving)
        self.assertEqual(self.p.actor.body.position, self.origin)
        await imp_story_navigation.local_move(self.p.session, stop, [(900.0, 400.0, -800.0), False])
        self.assertFalse(self.p.travel.local_moving)
        self.p.actor.stop_run.assert_called_once()

        self.p.pending = True
        await imp_story_navigation.local_move(self.p.session, start, (1.0, 2.0, 3.0))
        self.assertFalse(self.p.travel.local_moving)
        self.assertEqual(self.p.actor.body.position, self.origin)

    async def test_jump_des_forwards_finite_dest_without_roof_route_and_rejects_malformed(self):
        event = sync_event('JumpDes')
        self.p.actor.sync = Mock(wraps=self.p.actor.sync)
        good = {'graph': b'any-graph', 'flag': 7, 'anim_name': b'qfly',
                'dest': [999.5, 123.25, -450.75]}
        await imp_local_queries._publish(self.p.session, event, good)
        self.p.actor.sync.assert_called_once_with(event, good, owner=False)
        self.assertEqual(self.p.actor.body.position, self.origin)

        self.p.actor.sync.reset_mock()
        bad = dict(good, dest=[float('nan'), 0.0, 0.0])
        await imp_local_queries._publish(self.p.session, event, bad)
        await imp_local_queries._publish(self.p.session, event, {'dest': [1.0]})
        self.p.actor.sync.assert_not_called()

    async def test_arbitrary_roof_flight_poses_accepted_and_traps_ignore_flight(self):
        target = (self.origin[0] + 150.0, self.origin[1] + 60.0, self.origin[2] - 120.0)
        self.move(8.0, target)
        self.assertEqual(self.p.actor.body.position, target)
        self.assertIs(world_traps.in_flight(self.p), False)
        self.p.air.jump_state = 401
        self.assertIs(world_traps.in_flight(self.p), True)
        self.p.session.reply.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
