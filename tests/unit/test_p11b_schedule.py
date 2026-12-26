"""Permanent Taiwan schedule and trusted Jianghu Road events. server-only draft."""
from copy import deepcopy
from datetime import datetime, timedelta
import unittest

from hjyy.services import beginner_treasury as road, day_play, equip_gems, equip_upgrade
from hjyy.services import p11_schedule as schedule
from hjyy.sync import daily, welfare
from tests.unit import test_equip_upgrade as equipment_case
from tests.unit import test_welfare_growup_p6c as fixtures


TW = fixtures.TW


def stamp(day, hour, minute=0):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=day_play.TZ).timestamp())


class Schedule(unittest.TestCase):
    def test_week_rollover_after_midnight_and_multiple_modes(self):
        monday = stamp(21, 22)
        for number in schedule.PERMANENT:
            self.assertIsNotNone(schedule.next_open(TW, number, monday), number)
        self.assertTrue(schedule.active_window(TW, 272, monday))
        self.assertTrue(schedule.active_window(TW, 272, stamp(22, 4, 59)))
        self.assertIsNone(schedule.active_window(TW, 272, stamp(22, 5)))
        self.assertEqual(schedule.next_open(TW, 272, stamp(22, 5)), stamp(25, 5))
        self.assertEqual(schedule.next_open(TW, 68, monday), stamp(22, 20, 30))
        self.assertIsNone(schedule.active_window(TW, 50, stamp(22, 0)))
        self.assertIsNotNone(schedule.active_window(TW, 50, stamp(22, 20, 30)))
        self.assertEqual(schedule.active_window(TW, 62, stamp(22, 3, 59)),
                         (stamp(21, 21, 30), stamp(22, 4)))
        self.assertIsNone(schedule.active_window(TW, 62, stamp(22, 4)))

    def test_stopped_games_and_no_generic_activity(self):
        for number in (35, 61, 236, 239, 999999):
            self.assertIsNone(schedule.next_open(TW, number, stamp(22, 20)))
            self.assertEqual(schedule.admission(TW, {}, number, stamp(22, 20)), 'unsupported')

    def test_ten_school_loops_level_and_playing_days(self):
        from hjyy.services.cycled_tasks import SCHOOL_LOOPS
        state = fixtures.character()
        for school, loop in SCHOOL_LOOPS.items():
            play = TW.get('loop_task', loop)['loop_task_relate_gameplay']
            state['base'].update(level=19, school=school)
            self.assertIsNone(schedule.admission(TW, state, play, stamp(23, 19)))
            state['base']['school'] = school % 10 + 1
            self.assertEqual(schedule.admission(TW, state, play, stamp(23, 19)), 'school')
        for level in (108, 109, 129, 130):
            state['base']['level'] = level
            for number in (129, 274):
                self.assertEqual(schedule.admission(TW, state, number, stamp(21, 15)),
                                 None if 109 <= level <= 129 else 'level')
        state['base']['level'] = 74
        self.assertEqual(schedule.admission(TW, state, 68, stamp(21, 21)), 'closed')
        self.assertIsNone(schedule.admission(TW, state, 68, stamp(22, 21)))

    def test_job_gate_team_size_and_unopened_guild_trials(self):
        state = fixtures.character(level=78)
        gate = lambda no, **kw: schedule.admission(TW, state, no, stamp(24, 19), **kw)
        self.assertIsNone(gate(48))
        self.assertEqual(gate(33, party_size=3), 'identity')
        state['identity'] = {'new_identity': 4}
        self.assertEqual(gate(48), 'identity')
        self.assertIsNone(gate(544))
        self.assertIsNone(gate(33, party_size=3))
        self.assertEqual(gate(33, party_size=2), 'party')
        self.assertEqual(gate(52, party_size=1), 'guild')
        state['guild'] = {'gid': b'guild'}
        self.assertEqual(gate(52, party_size=1, guild_scenes=(2071, 2105)), 'guild_instance')
        self.assertIsNone(gate(52, party_size=1, guild_scenes=(2044,)))


class Road(unittest.TestCase):
    def test_equipment_counts_only_successful_changes(self):
        case = equipment_case.Upgrade()
        case.setUpClass()
        case.setUp()
        data = case.state
        data['base'].update(level=40, exp=TW.level_start(40))
        daily.initialize(data, TW)
        welfare.initialize(data, TW, fixtures.NOW)
        args = data, TW, case.id
        def current(n):
            return data['green_hand']['task_stage'][1]['task'][n]['exec_progress']
        self.assertNotEqual(equip_upgrade.enhance(*args, 302001, 1), 0)
        self.assertEqual(current(4), 0)
        case.items.grant(data, 302001, 3)
        self.assertEqual(equip_upgrade.enhance(*args, 302001, 2), 0)
        self.assertEqual(current(4), 1)
        self.assertEqual(equip_upgrade.enhance(*args, 302001, 1), 0)
        self.assertEqual(current(4), 2)
        case.gems.grant(data, 303002, 2)
        for slot, expected in ((1, 1), (1, 1), (2, 2)):
            self.assertEqual(equip_gems.socket(*args, slot, 303002)[0], 0)
            self.assertEqual(current(5), expected)
        self.assertEqual(equip_gems.socket(*args, 2, remove=True)[0], 0)
        self.assertEqual(current(5), 2)

    def test_exact_dungeon_reward_claim_survives_login(self):
        state = fixtures.character(level=40)
        state['instance_data'] = {'finished_inst_no': {2041: 1}}
        def take():
            return road.green_hand_receive(state, TW, 1, 1, 105053, bound=True)[0]
        self.assertEqual(take(), road.GREEN_HAND_ALREADY)
        state['instance_data']['finished_inst_no'][2040] = int(fixtures.NOW)
        self.assertEqual(take(), road.OK)
        before = deepcopy(state[daily.NORMAL_BAG])
        welfare.initialize(state, TW, fixtures.NOW + 11)
        self.assertEqual(take(), road.GREEN_HAND_ALREADY)
        self.assertEqual(before, state[daily.NORMAL_BAG])

    def test_boss_battlefield_and_identity_completion_survive_rollover(self):
        state = fixtures.character(level=109)
        for offset in range(1, 6):
            welfare.initialize(state, TW, fixtures.NOW + offset * timedelta(days=1).total_seconds())
        then = fixtures.NOW + 5*86400
        for play in (7, 544, 25, 14):
            self.assertTrue(day_play.credit(state, TW, play, then))
        day_play.refresh(state, TW, then + 2*86400)
        road.refresh_green_hand(state, TW)
        for stage, tid in ((2, 9), (2, 10), (3, 19), (5, 32)):
            task = state['green_hand']['task_stage'][stage]['task'][tid]
            self.assertEqual(task['status'], road.FINISHED, (stage, tid))
        self.assertEqual(day_play.liveness(state), 0)
