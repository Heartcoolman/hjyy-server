"""TW tutorial buttons change cast eligibility, never the saved loadout."""
from copy import deepcopy
import unittest

from hjyy.entities.avatar_members import imp_combat
from hjyy.services import skill_panel
from hjyy.services.combat import SCHOOL_RES_MAX
from hjyy.services.tw_data import TwData
from tests.unit.test_school_skills_p1a import _World, _character, _cast_args


class PrologueSkills(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.world = _World(self.tw)

    def player(self, school=4, *, scene=74, level=1, done=(15236,)):
        p = _character(self.tw, school=school, level=level, scene=scene)
        p.state['tasks_finish_map'] = dict.fromkeys(done, True)
        self.world.add(p)
        return p

    async def cast(self, p, no, tid=1):
        return await p.combat.begin(self.world, p, _cast_args(no, tid), 100.0)

    async def test_default_buttons_for_every_school_with_prologue(self):
        entries = self.tw.rows['xinshou_info']
        self.assertEqual(set(entries), set(range(1, 10)))
        for school, info in entries.items():
            for _, panel in skill_panel.rows(self.tw, school):
                slot = panel['skill_slot']
                if not (slot.startswith('skill_') or slot in ('fly_skill_1', 'big_skill_1')):
                    continue
                with self.subTest(school=school, slot=slot):
                    p = self.player(school, scene=info['space_no'][0], done=(info['unlock_task_no'],))
                    p.state['attr']['SCHOOL_RES'] = SCHOOL_RES_MAX
                    original = deepcopy(p.state['skills'])
                    self.assertIsNone(await self.cast(p, panel['default_skill']))
                    self.assertEqual(p.state['skills'], original)
                    self.assertEqual(p.state['base']['level'], 1)

    async def test_start_end_and_departure_use_live_progress(self):
        p = self.player(done=())
        self.assertEqual(await self.cast(p, 420), 'locked_skill')
        p.state['tasks_finish_map'][15236] = True
        self.assertIsNone(await self.cast(p, 420))
        p.actor.body.spaceno = 19
        self.assertEqual(await self.cast(p, 421, 2), 'locked_skill')
        p.actor.body.spaceno = 74
        p.state['tasks_finish_map'][2118] = True
        self.assertEqual(await self.cast(p, 421, 2), 'locked_skill')
        self.assertIsNone(await self.cast(self.player(scene=5, level=2, done=()), 420))

    async def test_no_fallback_to_other_school_or_missing_progress(self):
        panel = self.tw.get('skill_panel', (10, 1))
        self.assertEqual(await self.cast(self.player(10), panel['default_skill']), 'locked_skill')
        p = self.player()
        self.assertFalse(skill_panel.prologue_cast(self.tw, p.actor, self.tw.get('skill_panel', (4, 10))))
        del p.state['tasks_finish_map']
        self.assertEqual(await self.cast(p, 420), 'locked_skill')

    async def test_temporary_buttons_do_not_grant_permanent_unlocks_or_waive_costs(self):
        p = self.player()
        slots = p.state['skills']['slot']
        swap = slots.copy()
        swap[1], swap[2] = swap[2], swap[1]
        self.assertEqual(skill_panel.slot_error(self.tw, p.state['base'], slots, swap), skill_panel.LOCKED)
        self.assertFalse(skill_panel.can_acknowledge(self.tw, p.state, skill_panel.SKILL_NOTICE + 420))
        self.assertEqual(await self.cast(p, 413), 'insufficient_school_res')
        p.state['skills']['slot'] = swap
        self.assertEqual(await self.cast(p, 420), 'locked_skill')
        p.state['skills']['slot'] = slots
        p.state['attr']['MP'] = 0
        self.assertEqual(await self.cast(p, 420), 'insufficient_mp')

    async def test_rejection_trace_distinguishes_requested_skill_from_active_cast(self):
        p = self.player(done=())
        self.assertIsNone(await self.cast(p, 401))
        imp_combat._rejected_cue(p.session, p.combat, 'combat_skill_begin',
                                 [_cast_args(420, 2)], 'locked_skill')
        entry = p.logs[-1][1]
        self.assertEqual((entry['skill'], entry['requested_skill']), (401, 420))
        self.assertNotIn('target', entry)
