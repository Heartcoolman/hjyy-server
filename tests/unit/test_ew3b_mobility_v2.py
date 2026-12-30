"""TW 63.1.1.79 server-only draft. Authorization and invalidation at the pose boundary."""
from hashlib import sha256
import json
import math
import unittest
from unittest.mock import patch

from hjyy.services import chapter, chapter_rules, dungeon_cues, qinggong
from hjyy.services.combat import Cast
from hjyy.services.movement import MoveError
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.services.world import Space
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

    def test_every_model_uses_its_own_single_paid_roll(self):
        p = self.p
        models = set()
        for school in self.tw.rows['jump_resume']:
            show = self.tw.get('school_show', school)
            roll = self.tw.get('jump_cost', f'{school}_roll_1')
            for body, model in zip(show['bodytype'], show['model_id_2'], strict=True):
                with self.subTest(school=school, model=model):
                    p.actor.body.school, p.actor.body.body_type = school, body
                    cast = self.authorize(roll['id'])
                    motion = p.travel.roll
                    self.assertFalse(motion.paid)
                    self.assertIs(motion.cast, cast)
                    trans = dungeon_cues.timeline(roll['id'], model)['trans']
                    self.assertAlmostEqual(motion.distance, math.hypot(*trans[-1][2][::2]))
                    self.assertIsNone(p.travel._active_skill(p, 1.1))
                    motion.paid = True
                    self.assertIs(p.travel._active_skill(p, 1.1), motion)
                    p.travel.begin_skill(self.tw, p, 1.2)
                    self.assertIs(p.travel.roll, motion)
                    p.travel.end_skill(cast, 1.2)
                    self.assertTrue(p.travel.roll.ended)
                    self.assertIsNone(p.travel._active_skill(p, 1.6))
                    models.add(model)
        self.assertEqual(len(models), 22)

    def test_cast_direction_epoch_end_and_reuse(self):
        p = self.p
        x, y, z = self.home.position
        cast = self.authorize(407)
        for pos in ((x, y, z+6), (x+6, y, z), (x, y+5, z-5), (x, y, z-8)):
            with self.assertRaisesRegex(MoveError, 'distance_limit'):
                self.move(1.65, pos)
        self.move(1.65, (x, y, z-3))
        p.combat.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
        p.combat.cast = None
        p.travel.end_skill(cast, 1.7)
        self.move(1.75, (x, y, z-7.73))
        self.assertIsNone(p.travel.skill)
        with self.assertRaises(MoveError):
            self.move(1.76, (x, y, z))
        self.authorize(407, 2)
        p.view.epoch += 1
        with self.assertRaises(MoveError):
            self.move(1.89, (x, y, z-14))
        self.assertIsNone(p.travel.skill)

    def test_no_root_motion_or_unverified_target_means_no_dash(self):
        self.authorize(420)
        self.assertIsNone(self.p.travel.skill)
        x, y, z = self.home.position
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            self.move(1.8, (x, y, z+7))

    async def test_merged_frames_never_bank_sideways_or_infinite_height(self):
        await self.jump(1., 305)
        self.p.air.contact(self.p, False, 1.05)
        x, y, z = self.home.position
        self.move(1.12, (x, y+1, z))
        self.move(1.35, (x, y+2, z))
        await self.jump(1.60, 306)
        await self.jump(2.2, 307)
        self.move(2.59, (x, y+4.52, z))
        self.move(2.59, (x, y+6.54, z+.124))
        before = self.p.travel.updated, self.p.travel.remaining
        for bad in ((x+4, y+6.6, z), (x, y+14, z), (x, y-10, z)):
            with self.assertRaisesRegex(MoveError, 'distance_limit'):
                self.move(2.59, bad)
            self.assertEqual(before, (self.p.travel.updated, self.p.travel.remaining))
        self.assertTrue(await self.p.air.tick(self.p, self.p.air.deadline))
        self.assertEqual(self.p.actor.body.position, (x, y, z))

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
        self.assertEqual(p.synced[-1], (sync_event('JumpEnd'), {'jump_state': 0}))
        self.assertFalse(p.air.active)
        self.assertIs(p.actor.body, self.home)

    def tutorial(self):
        p = self.p
        s = p.session
        s.entity = p.actor.entity
        p.roof = p.roof_retry = None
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

    async def test_checked_boundary_exit_restores_only_the_last_safe_step(self):
        entry, _ = self.tutorial()
        p = self.p
        # One ground step across the east edge of the actual XZ polygon.
        a, b = entry['tag'][7:9]
        x, y, z = ((i+j)/2 for i, j in zip(a, b))
        before = self.home.position = (x-1, y, z)
        self.move(1., (x+1, y, z))
        await qinggong.tutorial_drop(p.session, 'rpc_xinshou_drop_die', [])
        self.assertEqual(p.actor.body.position, before)
        self.assertEqual(p.synced[-1][1]['pos'], list(before))
        self.assertFalse(p.air.active)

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

    def test_relocation_never_discards_unrelated_coordinates(self):
        p = self.p
        row = self.tw.get('spaces.s2040.trap', 51)
        old, new = row['position'], row['chuansong_zuobiao']
        p.actor.body.position = new
        p.travel.relocate(1., source=old, anchor=new)
        self.assertTrue(p.travel.stale_relocation(p, old, 1.01))
        far = self.tw.get('spaces.s2040.monster', 8)['position']
        self.assertFalse(p.travel.stale_relocation(p, far, 1.05))
        with self.assertRaisesRegex(MoveError, 'distance_limit'):
            self.move(1.05, far)
        self.assertEqual(p.actor.body.position, new)
        self.assertIsNotNone(p.travel.relocation)
        self.move(1.1, new)
        self.assertIsNone(p.travel.relocation)
