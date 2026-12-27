"""Archive-wide checks for task placements, rewards and private combat scope."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
import unittest

from hjyy.protocol.entity_id import new_id
from hjyy.services import battle_effects, battle_math, story_monsters, task_collection, tasks
from hjyy.services.tw_data import TwData


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_extra_chapter_templates_and_counts(self):
        tw = self.tw
        sections = Counter()
        roles = tasks.role_segments(tw)[1]
        actor = SimpleNamespace(body=SimpleNamespace(level=89))
        for number, row in tw.rows['tasks'].items():
            if not (tasks.is_task(tw, number) and row['task_type'] == 2
                    and row.get('kill_special_monsters_no')):
                continue
            with self.subTest(number=number):
                sections[row['chapter_no']] += 1
                if row['chapter_no'] == 57:
                    self.assertIn(number, roles)
                scene = row['special_monsters_world']
                placements = story_monsters._placements(row, number)
                self.assertEqual(Counter(m[0] for m in placements), story_monsters.quotas_of(row))
                for no, xyz, yaw, duration in placements:
                    point = story_monsters.story_monster_point(
                        tw, actor, row, scene, no, xyz, yaw, duration, new_id().hex())
                    self.assertGreater(point.attrs['HP_MAX'], 0)
                    self.assertEqual(point.attrs['HP'], point.attrs['HP_MAX'])
                    self.assertIn(duration, row['special_monsters_live_time'])
        self.assertEqual(sections, {57: 10, 59: 3})

    def test_missing_fenxi_reward_preserves_all_independent_fields(self):
        rows = [row for row in self.tw.rows['tasks'].values()
                if row.get('chapter_no') == 57 and row.get('reward_table_no') == 350112]
        self.assertEqual(len(rows), 47)
        self.assertNotIn(350112, self.tw.rows['rewards'])
        for row in rows:
            self.assertEqual(tasks.missing_reward(self.tw, row), 350112)
            payout = tasks.reward_row(self.tw, row)
            self.assertEqual(payout, {k: v for k, v in row.items() if k != 'reward_table_no'})
            self.assertGreater(payout['gold'], 0)

    def test_every_authored_collection_pose_is_scene_bound(self):
        rows = [row for row in self.tw.rows['tasks'].values()
                if row.get('need_collection_stuff_no') and row.get('collection_stuff_pos')]
        self.assertEqual(len(rows), 18)
        for row in rows:
            with self.subTest(number=row['no']):
                scene = row['collection_stuff_world']
                target = task_collection.placement(self.tw, row, {}, scene)
                self.assertEqual(target, (row['collection_stuff_no'][0], row['collection_stuff_pos'],
                                          row['collection_stuff_yaw']))
                self.assertIsNone(task_collection.placement(self.tw, row, {}, 74))

    def test_scene_rate_requires_live_private_boss_and_current_entry_effect(self):
        tw = self.tw
        row = tw.get('tasks', 50607)
        scene = row['special_monsters_world']
        tid = new_id().hex()
        no, xyz, yaw, lifetime = story_monsters._placements(row, row['no'])[0]
        actor = SimpleNamespace(body=SimpleNamespace(spaceno=scene, level=1))
        point = story_monsters.story_monster_point(tw, actor, row, scene, no, xyz, yaw, lifetime, tid)
        mob = SimpleNamespace(template=no, body=SimpleNamespace(point=point, died=None,
                                                               retired=False, expires=lifetime))
        view = SimpleNamespace(private_monsters={(tid, no): mob})
        player = SimpleNamespace(actor=actor, view=view)
        effects = battle_effects.enter_scene({}, tw, scene, 0, dead=False)
        attrs = battle_effects.against(tw, tw.get('avatar_attrs', '1_1_0'), effects, point.template)
        hit = battle_math.calculate(tw, 'player', attrs, point.attrs, tw.get('skill', '101_1'),
                                    tw.get('skill_dmg', '101_1'), tw.get('hit_points', '101_1_10101'),
                                    boss=True)
        apply = story_monsters.entry_hit
        boosted = apply(tw, player, mob, effects, hit, 0)
        rate = tw.get('buffs', '31188_1')['RATE_UP_FINAL_REAL']
        self.assertEqual(boosted, replace(hit, amount=int(hit.amount * (1 + rate))))
        self.assertIs(apply(tw, player, mob, {}, hit, 0), hit)
        self.assertIs(apply(tw, player, mob, effects, hit, lifetime), hit)
        view.private_monsters.clear()
        self.assertIs(apply(tw, player, mob, effects, hit, 0), hit)
        mob.body.point = replace(point, task_id=None)
        self.assertIs(apply(tw, player, mob, effects, hit, 0), hit)
