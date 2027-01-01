"""TW 63.1.1.79. Fresh creation to Jinling over TCP, disposable SQLite. server-only draft."""
import json
import math

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import bath, chapter, chapter_rules as rules, dungeon_cues, story_engine as story, tasks
from hjyy.sync.schema import View
from tests.integration.pure_solo import IDX_MAP, ShaolinJourney
from tests.unit.test_generic_main_story import position_for_objective


def answers(tw, question, preferred):
    """DebatePanel._real_select_answer:623. Preserve the original slot even after a shuffle."""
    pending = [(1, {})]
    while pending:
        step, clicks = pending.pop(0)
        entry = tw.get('debate_idx', f'{question}_{step}')
        line = tw.get('debate', entry['debate_idx'])
        if line['id'] in clicks:
            continue
        for slot in (preferred, *(i for i in range(1, 5) if i != preferred)):
            if not line.get(f'ans_{slot}'):
                continue
            path = {**clicks, line['id']: slot}
            kind = line.get(f'type_{slot}', 0)
            param = list(map(int, line[f'param_{slot}']))
            if kind == 1 or kind == 0 and param == [-1]:
                return param, path, []
            if kind == 0 and param[0] > 0:
                pending.append((param[0], path))
    raise AssertionError(question)


class SchoolJourney(ShaolinJourney):
    async def boot(self, *, create=False):
        await super().boot(create=create)
        if self.props[chapter.FINISHED].get(6020):
            # A tracked second-chapter drama now resumes before the public hub.
            expected = self.tw.get('tasks', 6020)['target_space']
            if chapter.CURRENT in self.tasks:
                task = self.tw.get('tasks', self.active()[1])
                room = task.get('parallel_universes')
                if room and self.tw.get('scene_info', room)['space_type'] == 10:
                    expected = room
            self.assertEqual(self.peer.raw.map_no, expected)
        # Only report hits in the animation. Buff-owned hits use their own clock.
        clips = dungeon_cues.records()
        for skill, cues in self.cues.items():
            direct = {data.split(':')[0] for name, clip in clips.items()
                      if name.startswith(f'{skill}_') for _, kind, data in clip['events']
                      if kind == dungeon_cues.HIT}
            self.cues[skill] = [cue for cue in cues if str(cue) in direct]

    async def step_ashore(self):
        # The arrival frame itself is not a free movement sample. Some
        # schools have identical fetch and first destination coordinates.
        scene, start = rules.school_landing(self.tw, self.school)
        first, = [n for n in self.tw.get('tasks', rules.END)['post_task']
                  if self.school in self.tw.get('tasks', n)['school_no']]
        row, seen = self.tw.get('tasks', first), set()
        while chapter.CURRENT not in self.tasks:
            self.assertNotIn(row['no'], seen)
            seen.add(row['no'])
            for key in rules.requirements(self.tw, row):
                world, point = position_for_objective(self.tw, row, key)
                if (world == scene and key in (rules.DIALOG, rules.EVENT, rules.DESTINATION)
                        and math.dist(start, point) > .5):
                    await self.walk(point)
                    break
            else:
                child, = row['post_task']
                row = self.tw.get('tasks', child)
                continue
            break
        self.assertEqual(self.active()[1], first)

    async def objective(self, tid, row, key):
        if key == rules.DEBATE and row['task_type'] == 1:
            if row.get('ques_npc_no'):
                scene, pos = position_for_objective(self.tw, row, key)
                await self.visit(scene, pos)
                await self.walk(pos)
            args = answers(self.tw, row['ques_argue_no'], self.slot)
            await self.rpc('finish_task_debate', tid.encode(), *args)
            if row['no'] == 2733:
                self.assertEqual(args, ([self.branch], {371: self.slot}, []))
                self.assertTrue(self.tasks[tid][key])
                self.assertNotIn(rules.AFTER_TASKS, self.tasks[tid])
                await self.restart()
                self.assertEqual(self.active(), (tid, 2733))
                stored = self.role.actor.properties.snapshot_root(chapter.TASKS, View.STORE)
                self.assertEqual(stored[tid][rules.AFTER_TASKS], [self.branch])
                self.assertNotIn(tasks.CHOICES, self.tasks)
                self.assertEqual(stored[tasks.CHOICES][371], self.slot)
                self.assertEqual(self.peer.raw.map_no, row['parallel_universes'])
            return
        if key in (tasks.POETRY, tasks.TOKEN):
            npc = row.get('give_task_npc_no') or row['finish_npc_no']
            point, = story.npc_points(self.tw, row['task_npc_world'], npc)
            await self.walk(point)
            return await self.rpc(next(n for n, f in tasks.EXTRA_REQUESTS.items() if f == key),
                                  tid.encode())
        if key == rules.GAMEPLAY and row['task_type'] == 1:
            play, = row['task_play_finish']
            if play == rules.PLAY_EVENTS[bath.EVENT]:
                body = self.role.actor.body
                spot, = [no for no in self.tw.rows['bath_place']
                         if bath.region(self.tw, no, body, False) == bath.OK]
                IDX_MAP[calculate_rpc_index('bath_do_event')] = 'bath_do_event'
                reply, = await self.rpc('bath_enter', spot, back='bath_do_event')
                self.assertEqual(reply, dict(event=bath.ENTER, errcode=bath.OK))
                await self.peer.wait_for(lambda: self.tasks.get(tid, {}).get(key) == 1
                                         or self.props['tasks_finish_map'].get(row['no']), timeout=8)
                self.assertFalse(self.props['bath']['is_bathing'])
                return
            return await self.rpc('finish_task_gameplay', tid.encode(), play)
        if key == rules.DIALOG and row['task_type'] == 1 and row.get('finish_npc_no'):
            scene = row.get('parallel_universes') or story.dialog_scene(self.tw, row)
            points = story.npc_points(self.tw, scene, row['finish_npc_no'])
            if points:
                self.assertEqual(scene, self.peer.raw.map_no)
                await self.walk(points[0])
                return await self.rpc('finish_npc_dialog', tid.encode())
        await super().objective(tid, row, key)

    async def advance(self):
        tid, no = self.active()
        self.assertNotIn(no, self.completed)
        row = self.tw.get('tasks', no)
        self.assertGreaterEqual(self.experience()[0], row.get('open_level', 1))
        try:
            await self.finish(tid)
        except Exception as exc:
            exc.add_note(f'task={no} scene={self.peer.raw.map_no} exp={self.experience()} '
                         f'gaps={self.server.gaps.counts}')
            raise
        if row.get('finish_space_no'):
            self.assertEqual(self.peer.raw.map_no, row['finish_space_no'])
            point = row.get('finish_space_position') or self.tw.get(
                'scene_info', row['finish_space_no'])['entrance']
            self.assertLess(math.dist(self.role.actor.body.position, point), .01)
        if row.get('parallel_universes') == rules.SHIP and row.get('reward_stuff_by_school_no'):
            for number, _ in rules.school_items(self.tw, row, self.school):
                await self.equip(number)
        if no == 15410:
            await self.walk(self.role.actor.body.position)
            self.assertEqual(self.active()[1], 15411)
        return no

    async def journey(self, school, name, end, *, slot=1, branch=None):
        self.school, self.character_name = school, name
        self.slot, self.branch = slot, branch
        await self.boot(create=True)
        self.assertEqual(self.experience(), (1, 0))
        self.assertEqual(self.props['base']['school'], school)
        self.assertFalse(self.props[chapter.FINISHED])
        self.assertFalse(self.config.jinling_trial or self.config.skip_intro_rewards
                         or self.config.draft_kill_rewards or self.config.trial_charge_enabled)
        while self.active()[1] != 6020:
            no = await self.advance()
            if no == 15408:
                self.assertEqual(self.active()[1], 15409)
                self.assertEqual(self.experience(), (4, 630))
        ship = rules.route(self.tw, school)
        self.assertEqual(tuple(self.completed[:len(ship)]), ship)
        self.assertEqual(set(self.boss_hits), {81022, 81023})
        self.assertEqual(self.completed[-1], end)
        self.assertEqual(self.experience(), (8, 3300))
        await self.advance()
        self.assertEqual(self.peer.raw.map_no, 7)
        self.assertEqual(self.experience(), (9, 3600))
        self.assertEqual(self.active()[1], 6002)
        if branch:
            await self.mingge(2, 179)
            self.assertEqual(self.experience(), (11, 5500))
            start = len(self.completed)
            while chapter.CURRENT in self.tasks:
                before = self.props['character']['character_values'].get(22, 0)
                no = await self.advance()
                if no == 2733:
                    self.assertEqual(self.active()[1], branch)
                    delta = (5 if slot == 1 else -5)
                    self.assertEqual(self.props['character']['character_values'][22], before + delta)
                    await self.restart()
                    self.assertEqual(self.active()[1], branch)
                if no in (2879, 2739):
                    self.assertEqual(self.peer.raw.map_no, 7)
            self.assertEqual(self.completed[start:start + 8],
                             [2730, 2877, 2899, 2731, 2732, 2733, branch, 2736])
            self.assertEqual({2734, 2735}.intersection(self.props[chapter.FINISHED]), {branch})
            self.assertEqual(self.completed[-1], 2873)
            self.assertEqual(self.experience(), (19, 28700))
            self.assertLess(self.experience()[0], self.tw.get('tasks', 2874)['open_level'])
            await self.restart()
            self.assertNotIn(chapter.CURRENT, self.tasks)
        self.assertEqual(set(self.completed), set(self.props[chapter.FINISHED]))
        await self.stop()
        log = self.config.runtime / 'logs'
        records = [json.loads(line) for path in log.glob('protocol.jsonl*')
                   for line in path.read_text().splitlines()
                   if '"combat_timing"' in line or '"kill_checkpoint"' in line]
        self.assertTrue(any(e['event'] == 'kill_checkpoint' for e in records))
        timings = [e for e in records if e['event'] == 'combat_timing']
        hits = [e for e in timings if e['rpc_name'] == 'combat_hit']
        self.assertTrue(hits)
        self.assertTrue(all(e['push_ms'] > 0 for e in hits))
        self.assertTrue(all(e['commit_ms'] == 0 for e in timings))


class Preflight(SchoolJourney):
    async def test_canghai_help(self):
        await self.journey(6, '沧海观潮', 15446, branch=2734)

    async def test_yunmeng_call(self):
        await self.journey(3, '云梦听雨', 2373, slot=2, branch=2735)

    async def test_wudang(self):
        await self.journey(4, '武当清风', 14116)

    async def test_huashan(self):
        await self.journey(1, '华山听雪', 2483)
