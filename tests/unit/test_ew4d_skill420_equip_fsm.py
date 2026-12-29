"""TW 63.1.1.79, server-only draft. Negative controls for cast and landing receipts."""
from hashlib import sha256
import math
import unittest
from unittest.mock import patch

from hjyy.services import airborne, b1_equip_combat, dungeon_cues, equipment, movement
from hjyy.services import p10_scene, p10_scene_fall
from hjyy.services.combat import Cast
from hjyy.services.tw_data import TwData
from tests.unit import requires_archive, test_b1_equip_combat as gear, test_jinling_air as jinling
from tests.unit.test_school_skills_p1a import _character


class Projection(unittest.TestCase):
    @requires_archive
    def test_all_skeleton_bindings_and_motion_tracks_reproduce(self):
        from scripts.prepare_tw_jump_motion import generate
        raw = generate()
        self.assertEqual(sha256(raw).hexdigest(), airborne.JUMP_DIGEST)
        self.assertEqual(raw, airborne.JUMP_FILE.read_bytes())

    def test_worn_roll_is_detached_and_does_not_expose_pending_or_bag_items(self):
        tw = TwData.load()
        state = gear.fresh(tw)
        key = equipment.grant(state, tw, 101101)
        equipment.grant(state, tw, 101101)
        equipment.move(state, tw, key, remove=False)
        item = state[equipment.WORN][key]
        item['REBUILD_BASE_ATTR'] = item['BASE_ATTR'].copy()
        shown = b1_equip_combat.public_equips(state[equipment.WORN])
        self.assertEqual(set(shown), {key})
        self.assertEqual(shown[key]['BASE_ATTR'], item['BASE_ATTR'])
        self.assertTrue({'BASE_ATTR_RATE', 'REBUILD_BASE_ATTR', 'bind'}.isdisjoint(shown[key]))
        shown[key]['BASE_ATTR'].clear()
        self.assertTrue(item['BASE_ATTR'])


class Motion(unittest.IsolatedAsyncioTestCase):
    setUp = jinling.JinlingAir.setUp
    jump = jinling.JinlingAir.jump
    move = jinling.JinlingAir.move

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def lock(self, number, *, valid=True):
        row = self.tw.get('skill', f'{number}_1')
        show = self.tw.get('school_show', row['school'])
        self.home.school, self.home.body_type = row['school'], show['bodytype'][0]
        self.home.position = (293.971985, -216.026855, 580.397949)
        self.home.spaceno = 2040
        position = self.tw.get('spaces.s2040.monster', 11)['position']
        target = _character(self.tw, guid=2, scene=2040, pos=position).actor
        self.p.combat.cast = Cast(row, None, number, 1, self.p.view.epoch,
                                  target.entity.wire_id, 4., yaw=-.9425751)
        self.p.travel.begin_skill(self.tw, self.p, 1., target=target if valid else self.p.actor)
        return position

    def test_walk_chase_is_not_dash_authority_or_an_unverified_target(self):
        for number, valid in ((401, True), (420, False)):
            self.setUp()
            dest = self.lock(number, valid=valid)
            self.assertIsNone(self.p.travel.skill)
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(1.717, dest)

    def test_same_destination_control_on_two_schools_cannot_bank_or_cross_walls(self):
        for number in (130, 420):
            with self.subTest(skill=number):
                self.setUp()
                dest = self.lock(number)
                origin = self.home.position
                for when, pos in ((1., dest), (1.717, origin[::-1]),
                                  (1.717, tuple(a + 1.1*(b-a) for a, b in zip(origin, dest)))):
                    with self.assertRaises(movement.MoveError):
                        self.move(when, pos)
                self.assertEqual(self.p.travel.skill.used, 0)
                with patch.object(movement, '_active_walls',
                                  return_value=self.tw.rows['spaces.s2040.dynamic_airwall'].values()):
                    wall = next(w for w in movement._active_walls(self.p) if not w.get('type')
                                and not w.get('pitch') and w.get('collision_type') is None)
                    x, y, z = wall['barrier_position']
                    sx, sz = math.sin(wall['orientation']), math.cos(wall['orientation'])
                    # Move the checked segment to an actual plane for the wall test.
                    start = (x-sx, y+1, z-sz)
                    with self.assertRaisesRegex(movement.MoveError, 'active_airwall'):
                        self.p.travel.check(start, (x+sx, y+1, z+sz), 0., 0., 1.717, player=self.p)
                self.move(1.717, dest)
                with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                    self.move(1.718, origin)

    def test_backstep_keeps_signed_total_after_small_first_sample(self):
        self.lock(407)
        yaw = self.p.combat.cast.yaw
        origin = self.home.position

        def offset(amount):
            return origin[0] + amount*math.sin(yaw), origin[1], origin[2] + amount*math.cos(yaw)

        # P4170–4174. The small first step precedes a coalesced backstep.
        self.move(1.577, offset(-.27758))
        for bad in (7.452413, -8.):
            with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                self.move(1.659, offset(bad))
        self.move(1.659, offset(-.27758 - 6.63184))
        self.move(1.699, offset(-.27758 - 7.452413))

    def test_every_body_uses_its_own_charged_arc_and_drop_timeline(self):
        seen = set()
        for school, row in self.tw.rows['school_show'].items():
            drop = self.tw.get('jump_cost', f'{school}_drop_1')
            for body, model in zip(row['bodytype'], row['model_id_2'], strict=True):
                with self.subTest(school=school, model=model):
                    self.setUp()
                    self.home.school, self.home.body_type = school, body
                    self.home.yaw = 0.
                    air, travel = self.p.air, self.p.travel
                    self.assertTrue(air.begin(self.p, 1.))
                    air.contact(self.p, False, 1.)
                    x, y, z = self.home.position
                    self.move(1.2, (x, y+1, z))
                    for stage in (1, 2, 3):
                        track = airborne.fast_track(self.tw, self.home, stage)
                        self.assertEqual(track['skill'], self.tw.get('jump_cost', f'{school}_fast_{stage}')['id'])
                        self.assertGreater(track['frames'], 1)
                        self.assertGreater(track['rise'], 0)
                        air.set_fast_jump(1.2, stage, track)
                        with self.assertRaises(movement.MoveError):
                            self.move(1.21, (x + travel.limits.burst + 1, y+1, z))
                    self.assertIsNone(airborne.fast_track(self.tw, self.home, 4))
                    air.land(self.p, 1.5)
                    self.assertIsNone(air._drop_clip(self.p))
                    number = drop['id']
                    self.p.combat.cast = Cast(self.tw.get('skill', f'{number}_1'), None,
                                              number, 1, self.p.view.epoch, b'', 4.)
                    self.assertEqual(air._drop_clip(self.p), dungeon_cues.timeline(number, model, motion=True))
                    self.p.view.epoch += 1
                    self.assertIsNone(air._drop_clip(self.p))
                    seen.add(model)
        self.assertEqual(len(seen), 22)

    async def test_rollback_cutscene_and_relocation_never_create_a_free_fall(self):
        p = self.p
        local = p10_scene.local(self.world, p)
        x, y, z = self.home.position
        await self.jump(1., 401)
        p.air.contact(p, False, 1.)
        self.move(1.3, (x, y+3, z))
        p10_scene.observe(self.world, p, 1.3)
        self.assertTrue(await p.air.tick(p, p.air.deadline))
        p10_scene.observe(self.world, p, 5.)
        self.assertIsNone(p.travel.landing)
        self.move(5.01, self.home.position)
        p.travel.landing = movement.Landing(p.view.epoch, self.home.spaceno, 3., 5.)
        self.assertEqual(p10_scene_fall._observed(p, local, 5.1), 3.)
        self.assertEqual(p10_scene_fall._observed(p, local, 7.1), 0.)
        p.air.play(p, 1, b'', 5.1)
        self.assertIsNone(p.travel.landing)
        p.air.cancel(p, 5.2)
        p.travel.landing = movement.Landing(p.view.epoch, self.home.spaceno, 3., 5.2)
        p.travel.relocate(5.3, source=(x, y+3, z), anchor=self.home.position)
        self.assertIsNone(p.travel.landing)
        self.assertEqual(p10_scene_fall._observed(p, local, 5.4), 0.)
