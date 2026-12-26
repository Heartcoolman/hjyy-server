import json
from pathlib import Path
import tempfile
import unittest

from hjyy.config import Config
from hjyy.services import chapter, jinling_trial, story_engine
from hjyy.services.tw_data import TwData
from scripts.jinling_trial import MARKER, configure, identity


class JinlingTrial(unittest.TestCase):
    def test_all_schools_reach_the_same_story_without_payout(self):
        tw = TwData.load()
        for school in range(1, 11):
            with self.subTest(school=school):
                data = dict(base=dict(school=school, level=11), tasks_data={})
                jinling_trial.initialize(data, tw)
                chapter.validate_offer(data, tw)
                done = set(data['tasks_finish_map'])
                self.assertEqual(story_engine.next_candidates(tw, school, done, level=11), [6020])
                self.assertEqual(story_engine.next_candidates(tw, school, done | {6020}, level=11), [2730])
                self.assertEqual(data['base'], dict(school=school, level=11))

    def test_trial_marker_bound_to_empty_realm(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = Config(runtime=Path(root).resolve() / 'catalog-fresh-abcdef12', users=('local',),
                         spaceno=74, framework=True, catalog_items=True, auto_chapter=True)
            cfg.database.parent.mkdir(parents=True)
            cfg.database.touch()
            self.assertIs(configure(cfg), cfg)
            (cfg.runtime / MARKER).write_text(json.dumps(identity(cfg)))
            self.assertTrue(configure(cfg).jinling_trial)
            cfg.database.rename(cfg.database.with_suffix('.old'))
            cfg.database.touch()
            with self.assertRaises(ValueError):
                configure(cfg)
