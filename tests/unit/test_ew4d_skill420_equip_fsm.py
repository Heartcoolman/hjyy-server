"""TW 63.1.1.79, server-only draft. Equip projection and light motion state."""
from hashlib import sha256
import unittest
from types import SimpleNamespace

from hjyy.services import airborne, b1_equip_combat, equipment, movement
from hjyy.services.combat import Cast
from hjyy.services.p10_scene_fall import _observed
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
        cast = Cast(row, None, number, 1, self.p.view.epoch,
                    target.entity.wire_id, 4., yaw=-.9425751)
        self.p.combat.cast = cast
        self.p.travel.begin_skill(self.tw, self.p, 1., target=target if valid else self.p.actor)
        return position

    def move(self, when, point):
        body = self.p.actor.body
        body.position = self.p.travel.check(body.position, point, body.yaw, 0., when, player=self.p)
        return body.position

    def test_skill_tracking_container_and_end_clear_without_distance_gate(self):
        for number in (401, 420):
            with self.subTest(skill=number):
                self.setUp()
                travel = self.p.travel
                travel.begin_skill(self.tw, self.p, 1.)
                self.assertIsNone(travel._skill)
                dest = self.lock(number, valid=False)
                cast = self.p.combat.cast
                self.assertIs(travel._skill.cast, cast)
                # Long-range client positions are accepted and do not consume a budget.
                self.move(1.717, dest)
                self.assertEqual(self.home.position, dest)
                travel.end_skill(cast, 1.8)
                self.assertIsNone(travel._skill)

    def test_interrupted_or_unpaid_skill_state_clears_on_interrupt_and_relocate(self):
        self.setUp()
        travel = self.p.travel
        self.lock(407)
        self.assertIsNotNone(travel._skill)
        travel.interrupt('cutscene')
        self.assertIsNone(travel._skill)
        self.lock(400)
        travel.relocate(2., source=self.home.position, anchor=self.home.position)
        self.assertIsNone(travel._skill)
        with self.assertRaises(movement.MoveError):
            travel.check(self.home.position, (travel.limits.maximum[0] + 1., 0., 0.), 0., 0., 2.1)

    def test_landing_receipt_and_cutscene_and_relocation_lifecycle(self):
        self.setUp()
        p, air, travel = self.p, self.p.air, self.p.travel
        data = SimpleNamespace(dropped=0., drop_until=0.)
        travel.record_landing(p, 3., 5.)
        self.assertIsNotNone(travel.landing)
        self.assertEqual(_observed(p, data, 5.1), 3.)
        self.assertEqual(_observed(p, data, 7.1), 0.)

        # Active airborne, playback or pending arrival masks an old landing receipt.
        travel.record_landing(p, 3., 5.)
        air.active = True
        self.assertEqual(_observed(p, data, 5.2), 0.)
        air.active = False
        air.play(p, 1, b'', 5.3)
        self.assertIsNotNone(air.playback)
        self.assertEqual(_observed(p, data, 5.4), 0.)

        # A relocation drops the previous landing receipt and keeps positions clean.
        p.air.cancel(p, 5.4)
        travel.record_landing(p, 4., 5.5)
        travel.relocate(5.6, source=self.home.position, anchor=self.home.position)
        self.assertIsNone(travel.landing)
        self.assertEqual(_observed(p, data, 5.7), 0.)
