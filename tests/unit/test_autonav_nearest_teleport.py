"""TW 63.1.1.79 server-only draft. Locked maps and disposable characters."""
import math
import unittest
from unittest.mock import PropertyMock, patch

from hjyy.entities.avatar_members.imp_instance import normalize_control
from hjyy.protocol.entity_id import new_id
from hjyy.services import coach, xianyu_roof
from hjyy.services.movement import ARRIVAL_RADIUS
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


class LocalMove(combat.Arena):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tw = self.world.tw
        self.rows = self.tw.rows['spaces.s5.transportation_npc']
        self.start = coach.coach_stand_point(self.rows[1])[0]
        self.stop = list(coach.coach_stand_point(self.rows[7])[0])
        self.a.actor.body.position = self.start
        self.sid = self.app.codec.wire(self.a.space_id)

    async def move(self, start, *args, now=1.0):
        async with self.a.lock:
            await xianyu_roof.local_locked(self.world, self.a, start, args, now)

    async def test_stop_is_single_use_and_requires_true_change_flag(self):
        for flag in (None, False, 0, 1.0, 2, '1'):
            with self.subTest(flag=flag):
                await self.move(True, self.sid)
                self.assertIsNotNone(self.a.air.scripted)
                await self.move(False, self.stop, flag)
                await self.move(False, self.stop, 1)
                self.assertIsNone(self.a.air.scripted)
                self.assertEqual(self.a.actor.body.position, self.start)

    async def test_scope_anchor_timeout_and_current_state_checked_again_at_stop(self):
        p = self.a
        for obj, field, changed in (
                (p, 'space_id', new_id()), (p.view, 'epoch', p.view.epoch + 1),
                (p.actor.body, 'spaceno', 7), (p.actor.body, 'position', self.rows[1]['position']),
                (p, 'arrival_deadline', 2.0), (p, 'story_movie', object()), (p.air, 'on_land', False),
                (p.combat, 'dead', True), (p.combat, 'in_battle', True)):
            with self.subTest(field=field):
                await self.move(True, self.sid)
                self.assertIsNotNone(p.air.scripted)
                with patch.object(obj, field, changed):
                    before = p.actor.body.position
                    await self.move(False, self.stop, True)
                    self.assertEqual(p.actor.body.position, before)
                    self.assertIsNone(p.air.scripted)
        await self.move(True, self.sid)
        await self.move(False, self.stop, True, now=6.0)
        self.assertEqual(p.actor.body.position, self.start)

    async def test_origin_radius_and_strict_local_destination(self):
        origin = self.rows[1]
        x, y, z = origin['position']
        radius = origin['radius'] + ARRIVAL_RADIUS
        self.assertEqual(coach.departure(self.tw, 5, (x + radius, y, z)), origin)
        self.a.actor.body.position = (x + radius + .01, y, z)
        await self.move(True, self.sid)
        self.assertIsNone(self.a.air.scripted)
        self.a.actor.body.position = self.start
        x, y, z = self.rows[7]['position']
        for pos in (self.start, self.tw.get('spaces.s5.npc', 25)['position'],
                    (x, y + coach.MAX_DY + .01, z), (x + self.rows[7]['radius'] + coach.SLACK + .01, y, z),
                    (x, math.nan, z), (x, True, z), (x, z)):
            with self.subTest(pos=pos):
                await self.move(True, self.sid)
                await self.move(False, list(pos), 1)
                self.assertEqual(self.a.actor.body.position, self.start)
        self.a.session.reply.assert_not_awaited()

    async def test_occupied_and_controlled_players_cannot_start_or_leave(self):
        for blocked in (patch('hjyy.services.visits.occupied', return_value=True),
                        patch.object(self.a.combat, 'dead', True),
                        patch.object(self.a.combat, 'in_battle', True),
                        patch.object(type(self.a.combat), 'forbid_move', new_callable=PropertyMock,
                                     return_value=True),
                        patch.object(self.a, 'story_movie', object()),
                        patch.object(self.a.air, '_ground', self.a.session.char),
                        patch.object(self.a.air, 'on_land', False)):
            with blocked:
                await self.move(True, self.sid)
                self.assertIsNone(self.a.air.scripted)
                await coach.enter(self.world, self.a.session, 7, b'', {})
                self.assertEqual(self.a.actor.body.position, self.start)
                self.assertFalse(self.a.pending)

    async def test_intervening_movement_or_jump_event_consumes_the_warp(self):
        await self.move(True, self.sid)
        x, y, z = self.start
        self.assertFalse(self.a.air.scripted.sample(self.a, (x + .1, y, z), 0., 0., 1.1))
        self.assertIsNone(self.a.air.scripted)
        await self.move(True, self.sid)
        self.assertIsNone(self.a.air.scripted.arm(self.a, {}))
        await self.move(False, self.stop, True)
        self.assertEqual(self.a.actor.body.position, self.start)
