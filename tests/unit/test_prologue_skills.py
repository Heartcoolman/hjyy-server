"""TW tutorial buttons change cast eligibility, never the saved loadout."""
from copy import deepcopy
import unittest

from hjyy.entities.avatar_members import imp_combat
from hjyy.services import battle_fields, skill_panel
from hjyy.services.combat import SCHOOL_RES_MAX
from hjyy.services.tw_data import TwData
from tests.unit.test_school_skills_p1a import _World, _character, _cast_args, _monster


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

    async def cast(self, p, no, tid=1, *, target=b''):
        return await p.combat.begin(self.world, p, _cast_args(no, tid, target), 100.0)

    def tutorial_enemy(self, p):
        task = self.tw.get('tasks', 15238)
        scene = task['special_monsters_world']
        self.assertEqual(scene, p.actor.body.spaceno)
        pos = task['special_monsters_pos'][0][0]
        p.actor.body.position = pos
        actor = self.world.add_monster(_monster(
            self.tw, no=task['special_monsters_no'][0][0], scene=scene, pos=pos))
        return actor.entity.wire_id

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
                    main = number = panel['default_skill']
                    row = self.tw.get('skill', f'{main}_1')
                    target = b''
                    # SkillUseHelper:64–74,562–569 selects a target and may
                    # replace the button's skill before reporting a cast.
                    # The tutorial only unlocks the slot, never free targeting.
                    if row.get('target_type') == 3 or (row.get('skill_class') == 4 and row.get('magic_ids')):
                        reason = 'cast_target_not_visible' if row.get('target_type') == 3 else 'cast_target_party'
                        self.assertEqual(await self.cast(p, main), reason)
                        self.assertIsNone(p.combat.cast)
                        mode, number = row['skill_change_on_start']
                        self.assertEqual(mode, 3)
                        replacement = self.tw.get('skill', f'{number}_1')
                        target = (p.actor.entity.wire_id if 4 in replacement['target_party']
                                  else self.tutorial_enemy(p))
                        self.assertEqual(await self.cast(p, main, target=target), reason)
                    self.assertIsNone(await self.cast(p, number, target=target))
                    self.assertEqual((p.combat.cast.main, p.combat.cast.row['id']), (main, number))
                    self.assertEqual(p.state['skills'], original)
                    self.assertEqual(p.state['base']['level'], 1)

    async def test_tutorial_support_buttons_keep_their_original_cast_for_eligible_allies(self):
        for number in (310, 327):
            with self.subTest(number=number):
                p = self.player(school=3)
                ally = _character(self.tw, guid=2, school=3, level=1, scene=p.actor.body.spaceno)
                if self.tw.get('skill', f'{number}_1')['target_type'] == 3:
                    ally.combat.dead = True
                    ally.state['attr']['HP'] = 0
                self.world.add(ally)
                original = deepcopy(p.state['skills'])
                self.assertIsNone(await self.cast(p, number, target=ally.actor.entity.wire_id))
                self.assertEqual(p.combat.cast.row['id'], number)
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

    async def test_wudang_leaving_422_allows_next_skill_but_keeps_own_cooldown(self):
        # Phone trace in 15238: end + stop_local_move at ~1.34s, before
        # the 1.9s common_cd. Both normal attack and 421 followed this exit.
        for skill, elapsed in ((401, 1.42), (421, 1.53)):
            with self.subTest(skill=skill):
                p = self.player()
                state = p.combat
                self.assertIsNone(await self.cast(p, 422))
                self.assertIsNone(state.start_cd([422], 100.05))
                self.assertEqual(state.end(p, [422, 0, 1], 101.3), 'unmatched_skill_end')
                self.assertEqual(state.common_end, 101.9)
                self.assertIsNone(state.end(p, [422, 0, 2], 101.34))
                self.assertEqual(state.deadlines[422], 116.05)
                self.assertEqual(await state.begin(self.world, p, _cast_args(422, 2), 101.4), 'cooldown')
                now = 100 + elapsed
                self.assertIsNone(await state.begin(self.world, p, _cast_args(skill, 3), now))
                if skill == 421:
                    self.assertIsNone(state.start_cd([421], now))
                    field = [b'', 421001, 1, b'', b'', b'', b'', b'', b'', b'',
                             b'create_1', 0.0, list(p.actor.body.position), 421, b'']
                    self.assertIsNone(battle_fields.create(self.world, p, field, now + .03))
                    self.assertEqual(state.fields[0].row['no'], 421001)
