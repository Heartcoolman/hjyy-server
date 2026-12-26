"""Regression tests for task-specific monster levels and shared TW debate data."""
from itertools import count
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.services import chapter, story_engine, story_monsters
from hjyy.services.tw_data import TwData
from hjyy.sync.schema import View


class StoryTaskContext(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_unrelated_doing_task_cannot_override_main_story_monster_level(self):
        main = self.tw.get('tasks', 2742)
        side = self.tw.get('tasks', 2272)
        no, = main['kill_special_monsters_no']
        expected = self.tw.get('monsters', no)['level']
        self.assertEqual(side['create_monster_level_mode'], 1)
        self.assertNotEqual(expected, side['task_level'])

        main_id, side_id = new_id().hex(), new_id().hex()
        roots = {
            chapter.TASKS: {
                main_id: dict(ID=main_id, No=2742, state=chapter.DOING),
                side_id: dict(ID=side_id, No=2272, state=chapter.DOING),
            },
            chapter.FINISHED: {n: True for row in (main, side) for n in row['pre_task']},
        }
        props = SimpleNamespace(snapshot_root=lambda key, view: roots[key], revision=0)
        body = SimpleNamespace(spaceno=main['special_monsters_world'],
                               school=side['school_no'][0], level=side['open_level'])
        view = SimpleNamespace(private_monsters={}, expired_monsters=set())
        guids = count(1)
        app = SimpleNamespace(entity=lambda kind, eid: Entity(kind, eid, next(guids)))
        actor = SimpleNamespace(body=body, properties=props, entity=app.entity('Avatar', new_id()))
        player = SimpleNamespace(actor=actor, view=view)
        story_monsters.reconcile(SimpleNamespace(tw=self.tw, app=app), player)

        mob = view.private_monsters[main_id, no]
        self.assertEqual(mob.body.attrs['level'], expected)
        self.assertEqual(mob.properties.snapshot(View.OBSERVER)['base']['level'], expected)

    def test_debate_choices_share_the_cached_branch_walk(self):
        q = self.tw.get('tasks', 2733)['ques_argue_no']
        with patch.dict(self.tw._derived, {'debate': {}}), patch.object(
                story_engine, '_walk_debate', wraps=story_engine._walk_debate) as walk:
            self.assertEqual(story_engine.valid_debate_branches(self.tw, q), {(2734,), (2735,)})
            for choice in (2734, 2735):
                self.assertEqual(story_engine.debate_choice(self.tw, q, [choice], []),
                                 (True, [choice]))
            self.assertEqual(story_engine.debate_choice(self.tw, q, [2734, 2735], []),
                             (False, []))
            walk.assert_called_once_with(self.tw, q)
