"""TW 63.1.1.79 server-only draft. Locked maps and disposable characters."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import asyncio
from hjyy.services.movement import Limits, Travel

from hjyy.entities.avatar_members.imp_instance import normalize_control
from hjyy.protocol.entity_id import new_id
from hjyy.services import coach
from tests.unit import test_p5_combat as combat


class Destinations(unittest.TestCase):
    tw = combat.TW

    def test_nearest_uses_height_and_never_returns_a_remote_client_position(self):
        for scene, npc, flat, spatial in ((5, 379, 16, 17), (7, 1530, 2, 6)):
            with self.subTest(scene=scene):
                pos = self.tw.get(f'spaces.s{scene}.npc', npc)['position']
                rows = self.tw.rows[f'spaces.s{scene}.transportation_npc']
                a, b = rows[flat]['position'], rows[spatial]['position']
                self.assertLess(math.dist(pos[::2], a[::2]), math.dist(pos[::2], b[::2]))
                self.assertGreater(math.dist(pos, a), math.dist(pos, b))
                self.assertGreater(math.dist(pos, b), coach.NEAR_ENTRANCE_RADIUS)
                self.assertEqual(coach.landing(self.tw, scene, pos), coach.coach_stand_point(rows[spatial]))
                self.assertIsNone(coach.same_map_landing(self.tw, scene, a, pos))

    def test_unactivated_transport_is_neither_origin_nor_destination(self):
        rows = self.tw.rows['spaces.s45.transportation_npc']
        inactive = rows[2]['position']
        self.assertFalse(rows[2].get('is_actived'))
        self.assertIsNone(coach.departure(self.tw, 45, inactive))
        self.assertEqual(coach.landing(self.tw, 45, inactive), coach.coach_stand_point(rows[1]))
        self.assertIsNone(coach.same_map_landing(self.tw, 45, rows[1]['position'], inactive,
                                                origin_coach=rows[1]))

    def test_read_only_hints_never_forward_line_follow_or_facing(self):
        pos = list(self.tw.get('spaces.s7.npc', 1530)['position'])
        flags = dict(call_from_client=1, not_has_map_change=True, require_max_sepline_no=2,
                     force_enter_sepline=True, from_follow=1, direction=0.0)
        self.assertEqual(normalize_control(flags), {})
        self.assertIsNone(normalize_control(dict(flags, position=pos)))
        self.assertEqual(normalize_control(dict(flags, position=pos), coach_trip=True), {'position': pos})
        for bad in (dict(direction=True), dict(direction=math.inf), dict(direction=[0, 1]),
                    dict(force_enter_sepline=2), dict(from_follow=1.0), dict(require_max_sepline_no=True),
                    dict(require_max_sepline_no=-1), dict(require_max_sepline_no='1'),
                    dict(position=[*pos[:2], math.nan]), dict(position=[*pos[:2], False]),
                    dict(backup_space={}), dict(no_limit_in_arena=True), dict(owner=True)):
            with self.subTest(bad=bad):
                self.assertIsNone(normalize_control(flags | bad, coach_trip=True))


class LocalMove(unittest.IsolatedAsyncioTestCase):
    async def test_local_move_toggles_flag_without_teleport_and_respects_pending(self):
        from hjyy.entities.avatar_members import imp_story_navigation as mod
        body = SimpleNamespace(position=(100., 20., 300.))
        travel = Travel.start(Limits((-2000,)*3, (2000,)*3, 14., 4.), 1.)
        player = SimpleNamespace(session=None, lock=asyncio.Lock(), pending=False,
                                 combat=SimpleNamespace(dead=False), travel=travel)
        session = SimpleNamespace(entity=SimpleNamespace(guid=1), state='IN_GAME', app=None)
        actor = SimpleNamespace(stop_run=Mock())
        player.actor = actor
        player.session = session
        session.app = SimpleNamespace(world=SimpleNamespace(players={1: player}))
        world = session.app.world

        async def call(name, args):
            with patch.object(mod, 'time', SimpleNamespace(monotonic=lambda: 2.)):
                await mod.local_move(session, name, args)

        await call(mod.START, [b'sid'])
        self.assertTrue(travel.local_moving)
        player.pending = True
        await call(mod.STOP, [list(body.position), 1])
        self.assertTrue(travel.local_moving)
        player.pending = False
        await call(mod.STOP, [list((1., 2., 3.)), 1])
        self.assertFalse(travel.local_moving)
        self.assertEqual(body.position, (100., 20., 300.))
        self.assertEqual(actor.stop_run.call_count, 1)
        player.combat.dead = True
        await call(mod.START, [b'sid'])
        self.assertFalse(travel.local_moving)
