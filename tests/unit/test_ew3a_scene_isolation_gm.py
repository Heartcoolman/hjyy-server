"""TW 63.1.1.79 server-only draft. Locked tables and temporary characters."""
from dataclasses import replace
from types import SimpleNamespace
import time
import unittest
from unittest.mock import AsyncMock, patch

from hjyy.gm.service import _pose
from hjyy.protocol.entity_id import new_id
from hjyy.services import coach, p8_renwuzhi as persona, visits
from hjyy.services.movement import MoveError
from hjyy.services.tw_data import TwData
from tests.unit import test_p5_combat as combat


class Catalog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_coach_near_point_and_walk_target_use_the_same_height_window(self):
        info = self.tw.get('scene_info', 5)
        row = self.tw.get('spaces.s5.transportation_npc', 7)
        origin = info['entrance']
        stand, _ = coach.coach_stand_point(row)
        walk = self.tw.get('spaces.s5.npc', 25)['position']
        for x, y, z in (stand, walk):
            for direction in (-1, 1):
                edge = (x, y + direction * coach.MAX_DY, z)
                bad = (x, edge[1] + direction * .01, z)
                expected = edge if x == stand[0] else stand
                self.assertEqual(coach.landing(self.tw, 5, edge)[0], expected)
                self.assertEqual(coach.same_map_landing(self.tw, 5, origin, edge)[0], expected)
                self.assertEqual(coach.landing(self.tw, 5, bad), (origin, info['orientation']))
                self.assertIsNone(coach.same_map_landing(self.tw, 5, origin, bad))

    def test_gm_preserves_all_nullable_orientations_and_coordinates(self):
        missing = {}
        for scene in (5, 7, 11):
            for serial, row in self.tw.rows[f'spaces.s{scene}.npc'].items():
                if row.get('orientation') is None:
                    pose = _pose(row['position'], None)
                    self.assertIsNone(pose['yaw'])
                    self.assertEqual(pose['position'], [round(v, 3) for v in row['position']])
                    missing.setdefault(scene, []).append(serial)
        self.assertEqual(missing, {5: [1829, 1830], 7: [300488], 11: [353, 354, 355, 356, 357]})
        self.assertEqual(_pose(None, None), dict(position=None, yaw=None))
        x, _, z = self.tw.get('scene_info', 7)['entrance']
        self.assertEqual(_pose((x, None, z), 0), dict(position=[round(x, 3), None, round(z, 3)], yaw=0.0))


class Transfers(combat.Arena):
    def entrance(self, scene):
        row = self.world.scenes.entrance(scene)
        return scene, row['entrance'], row['yaw']

    async def test_every_persona_map_allocates_private_instances_even_at_the_same_pose(self):
        w, first, second = self.world, self.a, await self.login('二')
        w.app.config = replace(w.app.config, share_avatars=True)
        scenes = [n for n, r in w.tw.rows['scene_info'].items() if r.get('is_persona')]
        self.assertEqual(len(scenes), 52)
        for scene in scenes:
            with self.subTest(scene=scene):
                for p in (first, second):
                    async with p.lock:
                        await w.visits.story_transfer(p, *self.entrance(scene), 'persona')
                        w.visits.landed(p)
                self.assertNotIn(scene, w.visits.instances)
                self.assertNotEqual(first.space_id, second.space_id)
                self.assertNotIn(second.actor.guid, w._avatars(scene, first))
                self.assertIn(second.actor.guid, w._avatars(scene, None))
        # Legacy fixtures can omit the field. Never mix such a player with a private room.
        peer = SimpleNamespace(actor=second.actor, pending=False)
        with patch.dict(w.players, {peer.actor.guid: peer}):
            self.assertNotIn(peer.actor.guid, w._avatars(scene, first))
            self.assertIn(peer.actor.guid, w._avatars(scene, SimpleNamespace()))
            peer.pending = True
            self.assertNotIn(peer.actor.guid, w._avatars(scene, SimpleNamespace()))

    async def test_rejected_saved_pose_and_entrance_never_cross_maps(self):
        v, p = self.world.visits, self.a
        door = self.entrance(811)
        self.assertEqual(v.return_point(p, door), self.entrance(5))
        p.session.missing_maps.add(7)
        self.assertEqual(v.return_point(p, self.entrance(7)), self.entrance(5))
        p.session.missing_maps.clear()
        limits = v.limits_for

        def reject(scene):
            if scene in rejected:
                raise MoveError('outside_test_area')
            return limits(scene)

        with patch.object(v, 'limits_for', reject):
            rejected = {7}
            for saved in (self.entrance(7), (7, None, None)):
                self.assertEqual(v.return_point(p, saved), self.entrance(5))
            rejected.add(5)
            self.assertEqual(v.return_point(p, self.entrance(7)), self.entrance(v.home))

    async def test_persona_default_exit_normalizes_flags_and_rejects_client_pose(self):
        w, p = self.world, self.a
        scene = next(n for n, r in w.tw.rows['scene_info'].items()
                     if r.get('is_persona') and not r.get('out_space_no_online') and r.get('entrance'))
        async with p.lock:
            await persona._enter(w, p, self.entrance(scene))
            w.visits.landed(p)
        dest, pos, yaw = self.entrance(visits.DEFAULT_RETURN_SCENE)
        for invalid in ({'position': pos}, {'call_from_client': 2}):
            self.assertFalse(await persona.travel(p.session, 'apply_enter_space', (dest, b'', invalid)))
        self.assertTrue(await persona.travel(p.session, 'apply_enter_space', (dest, b'', {'call_from_client': 0})))
        self.assertEqual((p.actor.body.spaceno, p.actor.body.position, p.actor.body.yaw), (dest, pos, yaw))

    async def test_arrival_callbacks_require_lock_deduplicate_and_recheck_after_each_await(self):
        v, p = self.world.visits, self.a
        seen = []

        async def again():
            self.assertTrue(p.lock.locked())
            self.assertFalse(p.pending)
            seen.append(p.view.epoch)
            await v.change(p, v.home)

        stale = AsyncMock()
        async with p.lock:
            await v.change(p, 7)
            epoch = p.view.epoch
            self.assertFalse(v.defer_until_landed(p, 'invalid', lambda: None))
            self.assertTrue(v.defer_until_landed(p, 'travel', again))
            self.assertFalse(v.defer_until_landed(p, 'travel', stale))
            self.assertTrue(v.defer_until_landed(p, 'after', stale))
            await v.run_arrival_actions_locked(p)
            self.assertFalse(seen)
        with self.assertRaises(RuntimeError):
            v.defer_until_landed(p, 'unlocked', stale)
        async with p.lock:
            v.landed(p)
            await v.run_arrival_actions_locked(p)
            self.assertTrue(p.pending)
            self.assertFalse(p.arrival_actions)
            v.landed(p)
            await v.run_arrival_actions_locked(p)
            self.assertFalse(v.defer_until_landed(p, 'late', stale))
        self.assertEqual(seen, [epoch])
        stale.assert_not_awaited()

    async def test_stale_session_instance_epoch_and_arrival_deadline_discard_actions(self):
        v, p = self.world.visits, self.a
        stale = AsyncMock()
        async with p.lock:
            for holder, attr, value in ((p.session, 'session_id', new_id().hex()), (p, 'space_id', new_id()),
                                        (p.view, 'epoch', next(self.world.epochs)),
                                        (p, 'arrival_deadline', time.monotonic() - 1)):
                await v.story_transfer(p, *self.entrance(7), 'coach')
                self.assertTrue(v.defer_until_landed(p, 'start', stale))
                with patch.object(holder, attr, value):
                    v.landed(p)
                    await v.run_arrival_actions_locked(p)
                    self.assertFalse(p.arrival_actions)
            await v.story_transfer(p, *self.entrance(7), 'coach')
            self.assertTrue(v.defer_until_landed(p, 'start', stale))
            await v.failed(p, 'arrival_timeout')
            self.assertFalse(p.arrival_actions)
            self.assertTrue(v.defer_until_landed(p, 'return', stale))
            await v.failed(p, 'arrival_timeout')
            self.assertTrue(p.return_unconfirmed)
            self.assertFalse(p.arrival_actions)
            self.assertFalse(v.defer_until_landed(p, 'return', stale))
        stale.assert_not_awaited()
