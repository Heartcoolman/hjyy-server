"""TW qianjinzhui uses start and combo to identify the landing skill."""
import unittest

from hjyy.services import battle_hits, skill_panel
from hjyy.services.tw_data import TwData
from tests.unit.test_school_skills_p1a import _World, _cast_args, _character


class DropFollowupTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setup_drop(self, school):
        world = _World(self.tw)
        player, = world.add(_character(self.tw, school=school, level=1))
        main, = (p['default_skill'] for _, p in skill_panel.rows(self.tw, school)
                 if p['skill_slot'] == 'qianjinzhui')
        landing = self.tw.get('skill', f'{main}_1')['combo']
        return world, player, main, landing

    async def test_all_schools_chain_and_report_main_cooldown(self):
        for school in range(1, 11):
            for end_first in (False, True):
                with self.subTest(school=school, end_first=end_first):
                    w, p, start, land = self.setup_drop(school)
                    c = p.combat
                    self.assertIsNone(await c.begin(w, p, _cast_args(start), 100))
                    if end_first:
                        self.assertIsNone(c.end(p, [start, land, 2], 100.3))
                    self.assertIsNone(await c.begin(w, p, _cast_args(land, 2, waiting=1), 100.6))
                    self.assertEqual((c.cast.main, c.cast.row['id']), (start, land))
                    self.assertEqual(p.replies[-1], ('rpc_combat_skill_begin_succ', {'skill_tid': 2}))
                    self.assertIsNone(c.start_cd([start], 100.7))
                    self.assertIsNone(c.end(p, [land, 0, 3], 100.8))
                    self.assertEqual(set(c.deadlines), {start})
                    self.assertEqual(await c.begin(w, p, _cast_args(land, 3), 101),
                                     'unavailable_skill')

    async def test_wudang_rejects_repeated_sequence_and_unbound_damage(self):
        w, p, start, land = self.setup_drop(4)
        c = p.combat
        self.assertIsNone(await c.begin(w, p, _cast_args(start), 100))
        self.assertEqual(await c.begin(w, p, _cast_args(land), 100.6), 'invalid_cast')
        self.assertIsNone(await c.begin(w, p, _cast_args(land, 2), 100.6))
        self.assertEqual(await c.begin(w, p, _cast_args(land, 3), 100.7), 'unavailable_skill')
        cue, = c.cast.row['hitpoint']
        args = [3, [land, cue, 0, 0, [], b''], {}]
        self.assertEqual(await battle_hits.report(w, p, args, 100.8), 'invalid_hit_point')
        self.assertIsNone(c.end(p, [start, 0, 3], 100.9))
        self.assertIsNone(c.start_cd([start], 101))
        self.assertEqual(c.deadlines[start], 100.9)

    async def test_wudang_landing_animation_accepts_only_one_empty_hit(self):
        w, p, start, land = self.setup_drop(4)
        c = p.combat
        self.assertIsNone(await c.begin(w, p, _cast_args(start), 100))
        self.assertIsNone(await c.begin(w, p, _cast_args(land, 2), 100.6))
        data = [land, b'4102_1_210101', list(p.actor.body.position), 0.0, [], b'']
        before = (p.revision, len(p.synced))
        for wrong in (b'4102_1_110101', b'2101_1_210101', b'101_1_10101'):
            self.assertEqual(await battle_hits.report(w, p, [3, [land, wrong, *data[2:]], {}], 100.62),
                             'invalid_hit_point')
        self.assertEqual(await battle_hits.report(w, p, [3, [*data[:4], [[b'mob']], b''], {}], 100.62),
                         'missing_drop_hit_definition')
        self.assertIsNone(await battle_hits.report(w, p, [3, data, {}], 100.63))
        self.assertEqual(c.cast.points, {210101})
        self.assertEqual(await battle_hits.report(w, p, [3, data, {}], 100.64), 'invalid_hit_point')
        self.assertEqual((p.revision, len(p.synced)), before)

    async def test_wudang_cannot_skip_start_or_cross_scene(self):
        for case in ('no_start', 'expired', 'scene', 'ended_scene', 'cooldown', 'interrupted'):
            with self.subTest(case=case):
                w, p, start, land = self.setup_drop(4)
                c = p.combat
                now = 100.6
                if case != 'no_start':
                    self.assertIsNone(await c.begin(w, p, _cast_args(start), 100))
                if case == 'expired':
                    now = c.cast.expiry
                elif case in ('scene', 'ended_scene'):
                    if case == 'ended_scene':
                        self.assertIsNone(c.end(p, [start, 0, 2], 100.3))
                    p.view.epoch += 1
                elif case == 'cooldown':
                    self.assertIsNone(c.start_cd([start], 100.3))
                elif case == 'interrupted':
                    c.stop(p, 100.3)
                self.assertEqual(await c.begin(w, p, _cast_args(land, 2), now),
                                 'unavailable_skill')
