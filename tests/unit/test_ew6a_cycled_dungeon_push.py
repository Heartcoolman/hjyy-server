"""TW 63.1.1.79. School choices and ordered character checkpoints. server-only draft."""
from copy import deepcopy
from random import Random
import time
from types import SimpleNamespace
import unittest

from hjyy.services import cycled_tasks as cycles, dungeon, dungeon_flow
from hjyy.sync.engine import Properties
from hjyy.sync.schema import View
from tests.unit.test_daily_p4b import SCHEMA, TW, character, ENTITY, GUID


class SchoolChoices(unittest.TestCase):
    def test_all_sequences_resume_only_the_existing_choice_and_stop_at_limit(self):
        now, rng = time.time(), Random(0)
        tested = set()
        for school, loop in cycles.school_loops(TW).items():
            numbers = cycles._sequences(TW, loop)
            limit = cycles._limit(TW, loop)
            for choice in numbers:
                state = character(school)
                entry = cycles.refresh_day(state, TW, now, rng)
                other = next(n for n in numbers if n != choice)
                entry['random_list'] = [choice, other, next(n for n in numbers if n not in (choice, other))]
                tid = entry['ID']
                for index in range(1, limit + 1):
                    if index > 1:
                        before = deepcopy(state)
                        self.assertEqual(cycles.start(state, TW, loop, other, now, rng), (cycles.STATE, 0))
                        self.assertEqual(state, before)
                    code, no = cycles.start(state, TW, loop, choice, now, rng)
                    self.assertEqual(code, cycles.OK)
                    pool = 'random_task_base2' if index == limit else 'random_task_base'
                    self.assertIn(no, TW.get('loop_task_sequence', choice)[pool])
                    self.assertEqual(cycles.start(state, TW, loop, choice, now, rng), (cycles.STATE, 0))
                    self.assertEqual(cycles.fetch_task(state, TW, tid, now, rng), no)
                    self.assertIs(cycles.finish_task(state, TW, tid, no, now, rng=rng), index == limit)
                self.assertEqual(cycles.start(state, TW, loop, choice, now, rng), (cycles.STATE, 0))
                self.assertIsNone(cycles.fetch_task(state, TW, tid, now, rng))
                tested.add((school, choice))
        self.assertEqual((len(cycles.school_loops(TW)), len(tested)), (10, 180))


class OrderedWrites(unittest.TestCase):
    def test_ack_does_not_replace_a_later_live_edit_or_advance_a_cursor(self):
        props = Properties(GUID, SCHEMA, 1, character(), entity_id=ENTITY)
        who = props.join('owner', 1, GUID)
        props.sent(props.prepare(who))

        def advance(state):
            state['base']['level'] += 1
            return b'combat'

        def persist(draft):
            with draft.edit(persist=lambda *_: None, record_result=True):
                pass

        first, _ = props.stage_checkpoint(advance)
        delivery = props.prepare(who)
        second, _ = props.stage_checkpoint(advance)
        props.edit_live(('base',), advance)
        self.assertEqual((first.revision, second.revision, props.confirmed_revision), (0, 1, 0))
        self.assertEqual(props.revision, 2)
        self.assertEqual(props.fork().revision, 2)
        persist(second)
        with self.assertRaises(ValueError):
            props.confirm_checkpoint(second)
        persist(first)
        props.confirm_checkpoint(first)
        self.assertEqual((props.revision, props.confirmed_revision), (2, 1))
        props.confirm_checkpoint(second)
        self.assertEqual((props.revision, props.confirmed_revision), (2, 2))
        self.assertFalse(props.pending_mirror)
        self.assertIsNotNone(props.dirty_since)
        self.assertEqual(props.snapshot_root('base', View.STORE)['level'], 22)
        props.sent(delivery)
        self.assertIsNotNone(props.prepare(who))

    def test_invalid_edit_reserves_nothing(self):
        props = Properties(GUID, SCHEMA, 1, character(), entity_id=ENTITY)
        before = props.snapshot(View.STORE)
        with self.assertRaises(ValueError):
            props.stage_checkpoint(lambda data: data['base'].update(level=None) or b'combat')
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertEqual((props.fork().revision, props.delivery_revision, props.dirty_since), (0, 0, None))


class DungeonExit(unittest.TestCase):
    def test_all_formal_scenes_close_their_own_over_timer_and_leave_team_flow_running(self):
        scenes = dungeon.formal_scenes(TW)
        self.assertEqual(len(scenes), 15)
        for scene in scenes:
            with self.subTest(scene=scene):
                guide = TW.get('instance_guide', scene)
                owner = SimpleNamespace(spaceno=scene, avg_level=guide['level_limit'],
                                        boss_numbers=guide['all_boss_id'])
                flow = dungeon_flow.DungeonFlow.for_instance(SimpleNamespace(tw=TW), owner)
                end, = (n for n, row in flow.events.items() if row['No'] == dungeon_flow.OVER)
                wait = next(row['next_event_delay'][row['next_event'].index(end)]
                            for row in flow.events.values() if end in row.get('next_event', ()))
                now = time.monotonic()
                owner.finish_at = now + guide.get('reward_finish_count_down', wait)
                flow._schedule(end, now + wait)
                flow._open_countdown(owner, now, time.time())
                ops = flow.clear_ops()
                self.assertIn(('space_del', f'forsee_space_events_{end}'), ops)
                self.assertIn(('space', f'space_events_{end}', end), ops)
                self.assertIn(('prop_del', 'fuben_info'), ops)
                for key in ('quest_no', 'monster_target', 'trap_target', 'fuben_info'):
                    self.assertIn(('space_del', key), ops)
                self.assertEqual(ops[-1], ('rpc', 'rpc_one_team_dungeon_destroy'))
                self.assertFalse(flow.ended)
                self.assertIsNotNone(flow.countdown)
