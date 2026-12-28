"""TW 63.1.1.79 server-only draft. No client or external service involved."""
from collections import ChainMap
from datetime import datetime
from itertools import count
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.base import Entity
from hjyy.services import b3_jianghu_story as story, chapter, day_play, p9_jianghu as jianghu
from hjyy.services import p9_jianghu_adventure as adventure, p9_jianghu_world as world
from hjyy.services import xiuwei_rank as rank
from hjyy.services.tw_data import TwData
from tests.unit import requires_archive, test_p9a_jianghu as old, test_rank_p4e as base

TW = old.TW


class Contracts(unittest.TestCase):
    def test_every_subboard_and_closed_metrics(self):
        expected = {f'feats_{school}_{i}' for school in range(1, 11) for i in range(1, 7)}
        expected.update(f'wood_pile_{school}_{mode}_{kind}' for school in range(1, 11)
                        for mode in range(1, 5) for kind in ((1, 2) if school == 3 else (1,)))
        expected.update(f'CHARACTER{i}' for i in range(1, 5))
        supported, empty = set(), set()
        for name, row in TW.rows['rank_name_to_config'].items():
            if row.get('hostnum_type') != 0:
                continue
            try:
                board = rank._board(TW, name)
            except rank.Rejected:
                continue
            supported.add(name)
            if board.metric == 'empty':
                empty.add(name)
            if name in expected:
                self.assertEqual(board.limit, row['PE_limit_num'])
                self.assertEqual(TW.get('rank_data', row['rank_no'])['real_sub_tag'][row['offset']], name)
        self.assertEqual(len(expected), 108)
        self.assertTrue(expected <= supported)
        self.assertIn('arena', supported)
        # TW rank_data[14] has four hostnum_type=0 chip subboards. They
        # accept queries but have no local score source.
        self.assertEqual(empty, set(TW.get('rank_data', 14)['real_sub_tag']))
        self.assertEqual(len(supported - empty), 141)
        self.assertEqual(len(supported), 145)
        for name in ('camp_rank', 'self_skill', 'instance_2042', 'this_service_hot_list',
                     'lunjian5', 'lunjian6', 'lunjian7', 'lunjian8'):
            self.assertNotIn(name, supported)

    def test_week_boundary_sign_and_page_two(self):
        stamp = old.NOW
        week = day_play.week_of(day_play.game_day(TW, stamp))
        board = rank._board(TW, 'feats_1_1')
        rows = []
        for i in range(1, 32):
            saved = dict(school_play=dict(day_play_refresh_time=stamp, week_build_exp={1: i}))
            value = rank._points(board, saved, TW, week)
            rows.append(dict(base.row(i, 0), construction=value))
        panel = rank.ranklist(TW, rows, base.pid(2), board.name, 2, host=base.HOST, wire=base.CODEC.wire)[1]
        self.assertEqual([v['score'] for v in panel['rank']], list(range(11, 1, -1)))
        self.assertEqual((panel['my_rank'], panel['my_data']['score']), (29, 2))
        saved['school_play']['day_play_refresh_time'] -= 7 * 86400
        self.assertIsNone(rank._points(board, saved, TW, week))
        values = {17: -2, 13: 3, 10: 4}
        data = dict(character=dict(character_values=values))
        self.assertEqual([rank._points(rank._board(TW, f'CHARACTER{i}'), data, TW, week)
                          for i in range(1, 5)], [None, 2, 3, 4])

    def test_all_team_parents_validate_without_enabling_solo_completion(self):
        for idx, no in zip(range(377, 381), (30081, 30101, 30121, 30141), strict=True):
            state = old.player(TW.get('tasks', no)['open_level'])
            state['base']['school'] = TW.get('adventure', idx).get('school_limit', (1,))[0]
            self.assertTrue(adventure.team_start(state, TW, idx, old.NOW))
            tid = state[chapter.TASKS][chapter.CURRENT]
            self.assertEqual(state[chapter.TASKS][tid], dict(No=no, ID=tid, state=chapter.DOING))
            self.assertFalse(adventure.team_start(state, TW, idx, old.NOW))
            self.assertFalse(adventure.owns(TW, no))
            self.assertEqual(adventure.story_view(state, TW)[chapter.TASKS], {})
            state[chapter.TASKS][tid]['state'] = chapter.INIT
            with self.assertRaises(jianghu.FieldError):
                adventure.story_view(state, TW)

    def test_diagnosis_preserves_old_error_and_does_not_pay_expired_effects(self):
        for seen, radius, outcome in ((old.witness(5, 406006, distance=2.126), 2, 'out_of_range'),
                                      (old.witness(5, 406006, distance=1.538), 2, 'expired'),
                                      (old.witness(5, 406006), 5, 'no_match')):
            with self.assertRaises(jianghu.Rejected) as failure:
                old.request(old.player(), 'rpc_bigjianghu_enter_range', (old.WIRE, radius), seen)
            self.assertEqual(failure.exception.outcome, outcome)
        with self.assertRaises(jianghu.Rejected) as failure:
            world._effect(jianghu.Plan(old.player()), TW, seen, 855, old.WIRE, 406006, None)
        self.assertEqual(failure.exception.outcome, 'unsupported_effect')

    def test_captive_contact_is_not_a_kill_or_a_completed_escort(self):
        kills = {no for row in TW.rows['xiayi_clue'].values() for no in row['kill_npc_finish_no']}
        self.assertEqual(len(TW.rows['xiayi_rescue']), 14)
        for scene, rule in TW.rows['xiayi_rescue'].items():
            no = rule['save_npc_no']
            self.assertNotIn(no, kills)
            xyz = TW.get('scene_info', scene)['entrance']
            seen = jianghu.Observed(scene, xyz, old.NOW, old.ENTITY, {old.WIRE: (no, xyz)})
            local = {}
            with self.assertRaises(story.Rejected) as failure:
                story._collision(SimpleNamespace(tw=TW), None, seen, local,
                                 'rpc_bigjianghu_collision_happen', [old.WIRE])
            self.assertEqual(failure.exception.reason, 'xiayi_rescue_requires_instance_completion')
            self.assertFalse(local)

    def test_original_festival_calendar(self):
        # festival_activity_util:110–137,172, manager:978. The ordinary
        # entrance uses strict time bounds. Relative and special rows are separate.
        rows = TW.rows['festival_activity_entrance_config']
        self.assertEqual(len(rows), 114)
        self.assertEqual([k for k, row in rows.items() if 'time_server' in row], [1003])
        now = datetime(2026, 12, 27, tzinfo=day_play.TZ)
        self.assertFalse([k for k, row in rows.items() if row.get('start_time')
                          and datetime(*row['start_time'], tzinfo=day_play.TZ) < now
                          < datetime(*row['end_time'], tzinfo=day_play.TZ)])
        modes = TW.rows['festival_activity_table']
        self.assertEqual(sum(bool(v.get('switch')) for v in modes.values()), 1189)
        self.assertIn('20079', modes[148]['initial_func'])
        self.assertNotIn(20079, TW.rows['tasks'])

    def test_patrol_points_from_locked_90292(self):
        self.assertEqual([len(world.route_points(row)) for row in TW.rows['spaces.s90292.patrol'].values()],
                         [22, 24, 16])
        self.assertFalse(TW.get('npcs', 9231).get('route_id'))

    @requires_archive
    def test_frozen_routes_pause_and_resume(self):
        # The shared export registry may not yet include the optional patrol
        # tables. Verify with the original read-only TW exporter where installed.
        tools = Path.home() / 'Projects/hjyy-server-research/tools'
        if not (tools / 'export_tw_tables.py').is_file():
            self.skipTest('offline TW exporter unavailable')
        with patch.object(sys, 'path', [str(tools), *sys.path]):
            from export_tw_tables import TWTableExporter
            from tw_archive import DEFAULT_BACKUP_DIR, DEFAULT_INDEX_CACHE
        if not DEFAULT_BACKUP_DIR.is_dir() or not DEFAULT_INDEX_CACHE.is_file():
            self.skipTest('offline TW static index unavailable')
        scenes = (5, 8, 10, 11, 12, 17, 47, 19369, 19370, 21012)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        copyfile(DEFAULT_INDEX_CACHE, root / DEFAULT_INDEX_CACHE.name)
        with TWTableExporter(DEFAULT_BACKUP_DIR, root) as exp:
            extra = {name: dict(exp.read_table(name)['rows']) for name in
                     ('guren_zhisi', *(f'spaces.s{i}.patrol' for i in scenes))}
        self.assertEqual(len(extra['guren_zhisi']), 28)
        tw = TwData(ChainMap(extra, TW.rows))
        npc = tw.get('npcs', 19006)
        points = world.route_points(tw.get('spaces.s5.patrol', npc['route_id']))
        start = tw.get('spaces.s5.npc', 616)
        guids = count(1)
        app = SimpleNamespace(entity=lambda kind, uid: Entity(kind, uid, next(guids)))
        realm = SimpleNamespace(app=app, tw=tw, players={}, entrance_npcs={})
        for scene in scenes:
            self.assertTrue(world._patrols(realm, scene, 0.), scene)
        patrols = realm._patrols[5]
        actor = next(r.actor for r in patrols.values() if r.actor.template == 19006)
        wire = actor.entity.wire_id
        local = {}
        member = SimpleNamespace(actor=actor)
        player = SimpleNamespace(actor=SimpleNamespace(body=SimpleNamespace(
            spaceno=5, position=start['position'])), pending=False, space_id=None,
            b3_story=dict(epoch=(1, 5, None), local=local),
            view=SimpleNamespace(epoch=1, members={actor.guid: member}))
        realm.players[1] = player
        with patch.object(world, 'time') as clock:
            clock.monotonic.side_effect = [.5, 1., 10., 11., 11.6]
            world.patrol_candidates(realm, 5)
            self.assertNotEqual(actor.body.position, start['position'])
            paused = actor.body
            seen = jianghu.Observed(5, start['position'], old.NOW, old.ENTITY,
                                    {wire: (19006, paused.position)})
            story._patrol(tw, seen, local, 'npc_pause_patrol', [wire])
            world.patrol_candidates(realm, 5)
            world.patrol_candidates(realm, 5)
            self.assertEqual(actor.body, paused)
            story._patrol(tw, seen, local, 'npc_restart_patrol', [wire])
            world.patrol_candidates(realm, 5)
            world.patrol_candidates(realm, 5)
            self.assertEqual(actor.body.position, points[0])
