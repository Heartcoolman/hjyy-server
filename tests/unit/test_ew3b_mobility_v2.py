"""TW 63.1.1.79 server-only draft. Roll JP payment, tutorial drop and finite-bounds safety."""
from hashlib import sha256
import json
import math
import unittest
from unittest.mock import patch

from hjyy.services import actions, chapter, chapter_rules, dungeon_cues, qinggong
from hjyy.services.combat import Cast
from hjyy.services.movement import MoveError
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.services.world import Space
from hjyy.sync.schema import View
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from tests.unit import requires_archive, test_jinling_air as jinling


class Projection(unittest.TestCase):
    @requires_archive
    def test_dungeon_cues_all_translations_preserve_previous_projection(self):
        from scripts.prepare_tw_dungeon_cues import generate
        raw = generate()
        self.assertEqual(raw, dungeon_cues.FILE.read_bytes())
        doc = json.loads(raw)
        self.assertEqual(doc.pop('translations'), 89382)
        count = sum(len(trans) for _, trans in doc.pop('motion').values())
        count += sum(len(clip.pop('trans')) for clip in doc['rows'].values())
        self.assertEqual(count, 89382)
        legacy = json.dumps(doc, sort_keys=True, separators=(',', ':')).encode() + b'\n'
        self.assertEqual(sha256(legacy).hexdigest(),
                         'f8fa0ee6f851d8282604d8a89d96002ee347da24a4ee536698908e033c7479bf')
        for model, back in ((1003, -7.73), (1009, -7.72)):
            clip = dungeon_cues.timeline(407, model)
            self.assertAlmostEqual(clip['trans'][-1][2][2], back, places=5)
            self.assertEqual(clip['events'][0][1:], (104, '40701'))
            spell = dungeon_cues.timeline(420, model)
            self.assertEqual(spell['events'], ((0., 5, '420001'),))
            self.assertFalse(spell['trans'])


class Mobility(unittest.IsolatedAsyncioTestCase):
    setUp = jinling.JinlingAir.setUp
    jump = jinling.JinlingAir.jump
    move = jinling.JinlingAir.move

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def authorize(self, skill, tid=1):
        p = self.p
        row = self.tw.get('skill', f'{skill}_1')
        p.combat.cast = Cast(row, None, skill, tid, p.view.epoch, b'', 2., yaw=0.)
        p.travel.begin_skill(self.tw, p, 1.)
        return p.combat.cast

    async def pay(self, when):
        with patch.object(qinggong.time, 'time', return_value=when):
            await qinggong.handle_locked(self.world, self.p, actions.ROLL_COST, [], received_at=when)

    async def test_every_model_uses_its_own_single_paid_roll(self):
        p = self.p
        models = set()
        for school in self.tw.rows['jump_resume']:
            show = self.tw.get('school_show', school)
            roll = self.tw.get('jump_cost', f'{school}_roll_1')
            for body, model in zip(show['bodytype'], show['model_id_2'], strict=True):
                with self.subTest(school=school, model=model):
                    p.actor.body.school, p.actor.body.body_type = school, body
                    p.state['jump']['JP'] = 300.
                    cast = self.authorize(roll['id'])
                    motion = p.travel.unpaid_roll(p, 1.05)
                    self.assertIsNotNone(motion)
                    self.assertFalse(motion.paid)
                    self.assertIs(motion.cast, cast)
                    trans = dungeon_cues.timeline(roll['id'], model)['trans']
                    self.assertGreaterEqual(len(trans), 1)
                    self.assertGreater(math.hypot(*trans[-1][2][::2]), 1.)
                    await self.pay(1.1)
                    self.assertAlmostEqual(p.state['jump']['JP'], 300. - 30.)
                    self.assertIsNone(p.travel.unpaid_roll(p, 1.15))
                    await self.pay(1.15)
                    self.assertAlmostEqual(p.state['jump']['JP'], 270.)
                    p.travel.end_skill(cast, 1.2)
                    self.assertIsNone(p.travel._skill)
                    self.assertIsNone(p.travel.unpaid_roll(p, 1.2))
                    models.add(model)
        self.assertEqual(len(models), 22)

    def test_check_only_rejects_nonfinite_or_outside_world_or_yaw(self):
        p = self.p
        x, y, z = self.home.position
        cast = self.authorize(407)
        for pos in ((x+80, y, z), (x-60, y+2, z+40)):
            self.assertEqual(self.move(1.65, pos), False)
            self.assertEqual(self.home.position, pos)
        for xyz, yaw in (((x, float('nan'), z), 0.), ((float('inf'), y, z), 0.),
                         ((-5000., y, z), 0.), ((x, y, z), math.tau + .01)):
            with self.subTest(xyz=xyz, yaw=yaw):
                with self.assertRaises(MoveError):
                    p.travel.check(self.home.position, xyz, yaw, 0., 1.7, player=p)
                self.assertNotEqual(self.home.position[0], float('nan'))
        p.combat.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
        p.combat.cast = None
        p.travel.end_skill(cast, 1.8)
        self.assertIsNone(p.travel._skill)

    async def test_finite_airborne_poses_apply_and_nonfinite_rejected(self):
        await self.jump(1., 305)
        self.p.air.contact(self.p, False, 1.05)
        x, y, z = self.home.position
        self.move(1.12, (x, y+1, z))
        self.move(1.35, (x, y+2, z))
        self.move(2.59, (x, y+4.52, z+.124))
        self.assertEqual(self.home.position, (x, y+4.52, z+.124))
        for bad in ((float('nan'), y+6.6, z), (x, float('inf'), z)):
            with self.assertRaises(MoveError):
                self.move(2.6, bad)
            self.assertEqual(self.home.position, (x, y+4.52, z+.124))

    async def test_realtime_interrupt_updates_owner_without_sqlite(self):
        p = self.p
        await self.jump(1., 305)
        roots = {k: p.state[k] for k in ('attr', 'jump', 'mount')}
        props = p.actor.properties = Properties(p.guid, CATALOG, LIVE_VERSION, roots, entity_id=self.home.id)
        with patch.object(self.world, 'change_locked', side_effect=AssertionError('hot write')):
            async with p.lock:
                self.assertTrue(await qinggong.cancel_flight_locked(self.world, p, realtime=True))
        self.assertEqual((props.revision, props.delivery_revision), (0, 1))
        self.assertIsNotNone(props.dirty_since)
        self.assertIn((sync_event('JumpEnd'), {'jump_state': 0}), p.synced)
        live_jump = props.snapshot_root('jump', View.OWNER)
        live_attrs = props.snapshot_root('attr', View.OWNER)
        normal_rate = qinggong.resume_speed(self.tw, self.home.school, live_attrs,
                                           0, p.combat.in_battle)
        self.assertEqual(live_jump['JP_resume_speed'], normal_rate)
        self.assertFalse(p.air.active)
        self.assertEqual(p.air.jump_state, 0)
        self.assertIs(p.actor.body, self.home)

    def tutorial(self):
        p = self.p
        s = p.session
        s.entity = p.actor.entity
        self.home.school = 6
        entry = self.tw.get('xinshou_info', 6)
        route = chapter_rules.route(self.tw, 6)
        tasks = p.state[chapter.TASKS] = {}
        tid = chapter._start(tasks, 15240)
        p.state[chapter.FINISHED] = dict.fromkeys(route[:route.index(15240)], True)
        self.home.spaceno = entry['space_no'][0]
        s.app.space = Space(self.home.spaceno)
        p.space_id = s.app.space.id
        self.home.position = (393.501923, 62.348354, 381.179047)
        return entry, tasks[tid]

    async def test_tutorial_drop_revives_at_client_pose_without_boundary_pullback(self):
        entry, _ = self.tutorial()
        p = self.p
        ground = self.home.position
        await qinggong.tutorial_drop(p.session, 'rpc_xinshou_drop_die', [])
        self.assertEqual(p.actor.body.position, ground)
        self.assertEqual(p.travel.tutorial_recovery, (p.view.epoch, ground))
        revive = [data for code, data in p.synced if code == sync_event('Revive')]
        self.assertEqual(len(revive), 1)
        self.assertEqual(revive[0]['pos'], list(ground))
        self.assertTrue(revive[0]['no_harm_text'])
        self.assertFalse(p.air.active)
        outside = (ground[0] + 40., ground[1], ground[2] + 30.)
        self.move(2., outside)
        self.assertEqual(p.actor.body.position, outside)
        self.assertEqual(self.world.app.gaps.method_calls, [])

    async def test_drop_refuses_unrelated_scene_inactive_task_combat_and_repeats(self):
        entry, task = self.tutorial()
        p, s = self.p, self.p.session
        done = p.state[chapter.FINISHED]
        notice = 'rpc_xinshou_drop_die'

        async def rejected():
            await qinggong.tutorial_drop(s, notice, [])
            self.assertFalse(p.synced)

        with patch.object(self.home, 'spaceno', 7):
            await rejected()
        with patch.object(p, 'space_id', Space(self.home.spaceno).id):
            await rejected()
        with patch.object(self.home, 'position', self.tw.get('scene_info', 7)['entrance']):
            await rejected()
        with patch.dict(task, state=chapter.INIT):
            await rejected()
        with patch.dict(done, {entry['abandon_task']: True}):
            await rejected()
        with patch.dict(p.state['attr'], HP=0):
            await rejected()
        for attr in ('dead', 'in_battle'):
            with patch.object(p.combat, attr, True):
                await rejected()
        for _ in range(2):
            await qinggong.tutorial_drop(s, notice, [])
        self.assertEqual([event for event, _ in p.synced], [11])
        self.assertNotIn(11, p.combat.effects)
        self.assertFalse(p.combat.dead)

    def test_relocate_clears_landing_and_skill_without_restricting_coordinates(self):
        p = self.p
        row = self.tw.get('spaces.s2040.trap', 51)
        old, new = row['position'], row['chuansong_zuobiao']
        p.actor.body.position = new
        self.authorize(407)
        p.travel.record_landing(p, 4., 1.)
        p.travel.relocate(1.)
        self.assertIsNone(p.travel.landing)
        self.assertIsNone(p.travel._skill)
        far = self.tw.get('spaces.s2040.monster', 8)['position']
        self.move(1.05, far)
        self.assertEqual(p.actor.body.position, far)
