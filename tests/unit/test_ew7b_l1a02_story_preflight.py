"""TW 63.1.1.79. Verify school paths, live spawn inputs and chapter-two recovery."""
from collections import Counter
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from hjyy.protocol.entity_id import new_id
from hjyy.services import (chapter, chapter_rules as rules, monsters, story_engine as story,
                           story_monsters, task_collection, task_materials, tasks)
from hjyy.services.task_items import BAG, item_entries
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError
from tests.unit.test_generic_main_story import ancestor_done


class Archive(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_every_school_path_reaches_the_public_handoff(self):
        tw = self.tw
        rows = tw.rows['tasks']
        seen = set()
        entries = rows[rules.END]['post_task']
        self.assertEqual({rows[n]['school_no'][0] for n in entries}, set(tw.rows['school_show']))
        for first in entries:
            school, = rows[first]['school_no']
            if school not in tw.rows['xinshou_info']:
                # The second school has an exit but no character creation route.
                self.assertIn(school, tw.rows['second_school_base_config'])
                self.assertEqual(rows[first]['post_task'], (6020,))
                seen.add(first)
                continue
            ship = rules.route(tw, school)
            self.assertEqual(story.next_candidates(tw, school, ship), [first])
            todo = [(first, set(ship), 0)]
            while todo:
                n, done, exp = todo.pop()
                self.assertNotIn(n, done)
                row = rows[n]
                self.assertIn(school, row.get('school_no', (school,)))
                self.assertLessEqual(row.get('open_level', 1), tw.level_for_exp(exp))
                self.assertIn(n, story.next_candidates(tw, school, done, level=tw.level_for_exp(exp)))
                done = done | {n}
                exp += row.get('exp', 0)
                if floor := row.get('bottom_exp'):
                    exp = max(exp, tw.get('task_bottom_exp', floor)['bottom_exp'])
                if n == 6020:
                    self.assertEqual(exp, tw.level_start(9))
                    self.assertEqual(story.next_candidates(tw, school, done, level=9), [6002])
                    self.assertEqual(story.completed_school_hub(tw, dict.fromkeys(done, True))[0], 7)
                    continue
                seen.add(n)
                edges = set(row.get('post_task', ()))
                for branch in story.valid_debate_branches(tw, row.get('ques_argue_no')):
                    edges.update(branch)
                self.assertTrue(edges, n)
                todo.extend((child, done, exp) for child in edges)
        self.assertEqual(len(seen), 577)
        self.assertIsNone(story.completed_school_hub(tw, {6020: True}))

    def test_every_live_spawn_and_interaction_has_archived_inputs(self):
        tw = self.tw
        rows = tw.rows['tasks']
        pending = list(rows[rules.END]['post_task'])
        pending.extend(n for n, row in rows.items()
                       if row.get('task_type') == 1 and row.get('chapter_no') == 2)
        seen, sparse = set(), set()
        while pending:
            number = pending.pop()
            if number in seen:
                continue
            seen.add(number)
            row = rows[number]
            if number != 6020 and row.get('chapter_no') != 2:
                pending.extend(row.get('post_task', ()))
                for branch in story.valid_debate_branches(tw, row.get('ques_argue_no')):
                    pending.extend(branch)
            for field in ('event_npc_no', 'finish_npc_no', 'ques_npc_no', 'receiver_id'):
                if npc := row.get(field):
                    self.assertEqual(tw.get('npcs', npc)['npc_id'], npc)
                    if field != 'event_npc_no':
                        scene = (row.get('receiver_space_id') or row.get('ques_npc_spaceno')
                                 or row.get('parallel_universes') or story.dialog_scene(tw, row))
                        self.assertTrue(story.npc_points(tw, scene, npc), (number, scene, npc))
            if row.get('need_collection_stuff_no'):
                self.assertTrue(task_collection.placement(tw, row, {}, row['collection_stuff_world']))
            if row.get('animation_type'):
                self.assertEqual(len(row['animation_type']), len(row['animation_no']))
            if not row.get('kill_special_monsters_no'):
                continue
            scene = row['special_monsters_world']
            self.assertEqual(row.get('parallel_universes', scene), scene)
            entries = story_monsters._entries(row, number)
            self.assertLessEqual(Counter(rules.quotas(row)), Counter(e[0] for e in entries))
            player = SimpleNamespace(pending=False, combat=SimpleNamespace(dead=False, effects={}),
                                     actor=SimpleNamespace(body=SimpleNamespace(spaceno=scene, level=1)))
            for no, pos, yaw, duration in entries:
                point = story_monsters.story_monster_point(
                    tw, player.actor, row, scene, no, pos, yaw, duration, new_id().hex())
                self.assertGreater(point.attrs['HP_MAX'], 0)
                self.assertGreater(duration, 0)
                if 'reservation_range' in point.template:
                    continue
                sparse.add(number)
                mob = monsters.Monster(point, pos, yaw, point.attrs.copy())
                player.actor.body.position = pos
                self.assertTrue(mob._eligible(player), (number, no))
                leash = point.template.get('release_range') or point.template['sight_range']
                player.actor.body.position = (pos[0] + 2 * leash, *pos[1:])
                self.assertFalse(mob._eligible(player), (number, no))
                self.assertNotIn('reservation_range', tw.get('monsters', no))
        self.assertEqual(len(seen), 577 + 1 + 145)
        self.assertEqual(len(sparse), 9)

    def test_task_monster_without_any_pursuit_range_still_has_kill_credit(self):
        row = self.tw.get('tasks', 60631)
        no, pos, yaw, duration = story_monsters._entries(row, row['no'])[0]
        scene = row['special_monsters_world']
        tid = new_id().hex()
        actor = SimpleNamespace(body=SimpleNamespace(level=row['open_level'], spaceno=scene, position=pos))
        point = story_monsters.story_monster_point(self.tw, actor, row, scene, no, pos, yaw, duration, tid)
        body = monsters.Monster(point, pos, yaw, point.attrs.copy(), expires=duration)
        mob = SimpleNamespace(body=body, template=no)
        player = SimpleNamespace(actor=actor, pending=False, combat=SimpleNamespace(dead=False, effects={}),
                                 view=SimpleNamespace(private_monsters={(tid, no): mob}))
        self.assertFalse(body._eligible(player))
        self.assertTrue(story_monsters.can_credit(player, mob, 0))

    def test_quick_item_survives_intermediate_steps_and_is_consumed_once(self):
        row = self.tw.get('tasks', 19312)
        school, = row['school_no']
        state = dict(base=dict(school=school, level=1, exp=0), tasks_data={},
                     tasks_finish_map=dict.fromkeys(ancestor_done(self.tw, school, 19311), True))
        world = SimpleNamespace(tw=self.tw)
        chapter.award_story(state, world, self.tw.get('tasks', 19310))
        tid = chapter._start(state[chapter.TASKS], row['no'])
        self.assertEqual([s['No'] for _, s in item_entries(state[BAG])], list(row['need_stuffs_no']))
        args = dict(scene=row['receiver_space_id'], npc_no=row['receiver_id'])
        self.assertEqual(task_materials.hand_in(state, self.tw, tid, {}, **args), task_materials.OK)
        self.assertFalse(list(item_entries(state[BAG])))
        self.assertNotEqual(task_materials.hand_in(state, self.tw, tid, {}, **args), task_materials.OK)
        self.assertEqual(task_materials.settle(state, self.tw, tid), task_materials.OK)

    def test_cold_frontier_follows_all_inserted_steps_and_honors_legacy_history(self):
        for first, chain, join in ((2754, (2818, 2819), 2755), (2770, (2886, 2887), 2773),
                                   (2771, (2888, 2889), 2773)):
            done = ancestor_done(self.tw, 6, first) | {6002}
            legacy = done | {join}
            for number in (*chain, join):
                self.assertEqual(story.next_candidates(self.tw, 6, done, level=19), [number])
                done.add(number)
            self.assertFalse(set(chain).intersection(story.next_candidates(self.tw, 6, legacy, level=19)))

    def test_ending_meter_survives_the_level_gate_and_excludes_the_other_ending(self):
        # TW debate[381] slot 1/2 awards rewards[40002/40004].ending_value,
        # evaluated at tasks[2806/2826] even though the question has no branch.
        done = ancestor_done(self.tw, 6, 2805) | {6002}
        for slot, expected in ((1, 2806), (2, 2826)):
            clicks = {k: 1 for k in range(379, 385)}
            clicks[381] = slot
            self.assertEqual(tasks._outcome(self.tw, 2752, clicks), ())
            prior = self.tw.get('tasks', 2805)
            for current in (prior, None):
                self.assertEqual(story.next_candidates(
                    self.tw, 6, done, current_row=current, level=24, choices=clicks), [expected])
            self.assertEqual(story.next_candidates(self.tw, 6, done | {expected}, level=24), [2870])

    def test_archive_only_both_prison_routes_beyond_the_natural_level_stop(self):
        # Check eligibility at the declared bounds. Never grant a player XP.
        tw = self.tw
        gate = tw.get('tasks', 2874)['open_level']
        self.assertEqual((gate, tw.level_start(gate) - 28700), (24, 27300))
        seen = set()
        for slot, prison, ending in ((1, 4902, 2806), (2, 4903, 2826)):
            done = ancestor_done(tw, 6, 2873) | {6002}
            self.assertFalse(story.next_candidates(tw, 6, done, level=gate - 1))
            clicks = dict.fromkeys(range(379, 385), 1)
            clicks[381] = slot
            trail = []
            while True:
                options = story.next_candidates(tw, 6, done, level=gate, choices=clicks)
                if not options:
                    break
                if len(options) > 1:
                    decision = story._debate_row(tw, 2821, 1)
                    self.assertEqual(set(options), {2822, 2823})
                    number = int(decision[f'param_{slot}'][0])
                    self.assertEqual(story.transfer_target(tw, tw.get('tasks', number))[0], prison)
                else:
                    number, = options
                self.assertNotIn(number, done)
                done.add(number)
                trail.append(number)
            self.assertIn(ending, trail)
            self.assertEqual(trail[-1], 2810)
            self.assertEqual(story.next_candidates(tw, 6, done, level=36, choices=clicks), [2643])
            seen.update(trail)
        self.assertEqual(len(seen), 48)

    def test_private_click_map_cannot_contradict_active_or_retired_branch(self):
        done = ancestor_done(self.tw, 6, 2733)
        state = dict(base=dict(school=6, level=11), tasks_data={tasks.CHOICES: {371: 1}},
                     tasks_finish_map=dict.fromkeys(done, True))
        tid = chapter._start(state[chapter.TASKS], 2734)
        chapter.validate_offer(state, self.tw)
        state[chapter.TASKS][tasks.CHOICES][371] = 2
        with self.assertRaises(FieldError):
            chapter.validate_offer(state, self.tw)
        state[chapter.TASKS][tid].update(No=2733, finish_debate=True, after_task_nos=[2734])
        del state[chapter.FINISHED][2733]
        with self.assertRaises(FieldError):
            chapter.validate_offer(state, self.tw)

    async def test_late_callbacks_and_contradictory_clicks_never_advance_the_new_owner(self):
        row = self.tw.get('tasks', 2733)
        bag = {}
        stale = chapter._start(bag, row['pre_task'][0])
        del bag[stale]
        tid = chapter._start(bag, row['no'])
        roots = dict(tasks_data=bag, base=dict(level=11, school=6), attr=dict(HP=1))
        props = SimpleNamespace(snapshot_root=lambda key, view: roots[key])
        actor = SimpleNamespace(properties=props, body=SimpleNamespace(spaceno=row['parallel_universes']))
        session = SimpleNamespace(reply=AsyncMock())
        player = SimpleNamespace(actor=actor, session=session, pending=True)
        world = SimpleNamespace(tw=self.tw, change_locked=AsyncMock())
        for name in ('finish_npc_dialog', 'finish_task'):
            self.assertEqual(await chapter.request_locked(world, player, name, tid.encode()), 'transition')
        player.pending = False
        self.assertEqual(await chapter.request_locked(world, player, 'finish_task', stale.encode()),
                         'no_owner_task')
        self.assertEqual(await chapter.request_locked(world, player, 'finish_task', tid.encode()),
                         'task_conditions')
        session.reply.assert_awaited_once_with('finish_task_back', False, 31, {'task_no': 2733}, tid)
        for clicks in ({371: 2}, {371: 1, 372: 1}, {372: 1}):
            reason = await chapter.request_locked(world, player, 'finish_task_debate', tid.encode(),
                                                  [2734], clicks, [])
            self.assertEqual(reason, 'debate_branch')
        self.assertEqual(bag[chapter.CURRENT], tid)
        world.change_locked.assert_not_awaited()
