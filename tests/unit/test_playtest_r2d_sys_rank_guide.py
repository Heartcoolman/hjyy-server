"""Playtest round 2 (R2-D): system routes, known boards and guide convergence.

No pytest. The client evidence for each route and state transition is in the
module docstrings of imp_system_r2d.py, xiuwei_rank.py and guides.py.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
import time
import unittest

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import IdCodec
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import guides, xiuwei_rank
from hjyy.services.tw_data import TwData
from hjyy.sync.schema import View
from tests.e2e.world_case import WorldCase
from tests.simulator.protocol import apply_area_updates, read_prop

CODEC = IdCodec('base64')
SYSTEM = {
    'logout_manually': (657494043, 0),
    'rpc_get_kefu_sprite_token': (500022028, 1),
    'rpc_kefu_sprite_read_msg': (2101336459, 0),
    'report_click': (369725821, 1),
    'rpc_anti_hangup_dprf_log': (1820230114, 1),
    'rpc_report_us_recmend_log': (19130082, 1),
}
KEFU_EVENT = 44978494
EMPTY_BOARD = dict(r=0, page=1, rank=[], my_rank=-1, my_data={})


class GuideConvergence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.state = dict(base=dict(level=25, school=1), tasks_data={}, tasks_finish_map={})
        self.progress = guides.Progress()
        self.scene = 74

    def apply(self, name, *args, now=100.5, dead=False):
        return guides.apply(self.state, self.tw, self.scene, self.progress, name, args, now,
                            dead=dead)

    def reject(self, reason, name, *args, **kw):
        before = deepcopy((self.state, self.progress))
        with self.assertRaises(guides.GuideError) as caught:
            self.apply(name, *args, **kw)
        self.assertEqual(caught.exception.args[0], reason)
        self.assertEqual((self.state, self.progress), before)

    def records(self):
        return [v for k, v in self.state.get('guides', {}).items()
                if k not in ('capacity', 'count')]

    def test_finish_all_converges_prerequisite_and_repeat_reports(self):
        self.state['base']['level'] = 1
        self.progress.expected[99] = 1
        self.progress.active = (99, 1)
        self.assertTrue(guides.finish_all(self.state, self.tw, self.progress, 200.0))
        self.assertEqual((self.progress.expected, self.progress.active), ({}, None))
        self.assertEqual((self.progress.begun, self.progress.resumed), ({}, set()))
        guides.validate(self.state, self.tw)
        before = deepcopy(self.state)
        for call in ((guides.START, 1), (guides.STEP, 1, 1, 1), (guides.FINISH, 1),
                     (guides.START, 16), (guides.STEP, 16, 30, 1), (guides.FINISH, 16)):
            self.assertFalse(self.apply(*call))
        self.assertEqual(self.state, before)
        self.assertFalse(guides.finish_all(self.state, self.tw, self.progress, 300.0))
        self.assertEqual(self.state, before)

    def test_skipped_early_section_prerequisite_needs_no_record(self):
        # Section 9 stops at level 5; section 35 (level 25) runs at level 25
        # without a saved section 9 record, after its related task completed.
        self.state['tasks_finish_map'][2748] = True
        self.assertTrue(self.apply(guides.START, 35))
        self.assertEqual([(v['No'], v['is_finished']) for v in self.records()], [(35, False)])

    def test_mid_section_resume_after_epoch_reset(self):
        self.assertTrue(self.apply(guides.START, 16))
        self.assertFalse(self.apply(guides.STEP, 16, 30, 1))
        self.assertFalse(self.apply(guides.STEP, 16, 30, 0))
        self.progress = self.progress.for_epoch(1)
        before = deepcopy(self.state)
        self.assertFalse(self.apply(guides.STEP, 16, 31, 1))
        self.assertEqual(self.state, before)
        self.assertFalse(self.apply(guides.STEP, 16, 31, 0))
        self.assertFalse(self.apply(guides.STEP, 16, 32, 1))
        self.assertFalse(self.apply(guides.STEP, 16, 32, 0))
        self.assertFalse(self.apply(guides.STEP, 16, 33, 1))
        self.assertTrue(self.apply(guides.FINISH, 16))
        self.assertFalse(self.apply(guides.STEP, 16, 33, 0))
        self.assertEqual(self.progress.expected, {})
        self.assertIsNone(self.progress.active)
        self.assertEqual([(v['No'], v['is_finished']) for v in self.records()], [(16, True)])
        self.assertEqual(self.state['guides']['count'], 1)

    def test_resume_never_accepts_first_step_start_or_finish(self):
        self.assertTrue(self.apply(guides.START, 16))
        self.assertFalse(self.apply(guides.STEP, 16, 30, 1))
        self.progress = self.progress.for_epoch(1)
        before = deepcopy(self.state)
        self.reject('not_started', guides.STEP, 16, 30, 1)
        self.reject('not_started', guides.STEP, 16, 30, 0)
        self.reject('not_started', guides.STEP, 16, 31, 0)
        self.reject('not_started', guides.FINISH, 16)
        self.assertEqual(self.state, before)
        self.assertFalse(self.apply(guides.STEP, 16, 31, 1))

    def test_resumed_step_still_checks_eligibility_without_cursor_change(self):
        # Section 17 tasks allow worlds (5, 7, 8, ...) and reject water mode.
        self.state['base']['level'] = 25
        self.scene = 7
        self.assertTrue(self.apply(guides.START, 17))
        self.progress = self.progress.for_epoch(1)
        self.scene = 23
        self.reject('scene', guides.STEP, 17, 35, 1)
        self.scene = 7
        self.state['jump'] = {'InWater': 1}
        self.reject('in_water', guides.STEP, 17, 35, 1)
        self.state.pop('jump')
        self.assertFalse(self.apply(guides.STEP, 17, 35, 1))
        self.assertTrue(self.apply(guides.FINISH, 17))
        self.assertEqual([(v['No'], v['is_finished']) for v in self.records()], [(17, True)])

    def test_forward_skip_over_begun_steps_and_repeat_begin(self):
        self.assertTrue(self.apply(guides.START, 16))
        self.assertFalse(self.apply(guides.STEP, 16, 30, 1))
        self.assertFalse(self.apply(guides.STEP, 16, 30, 0))
        self.assertFalse(self.apply(guides.STEP, 16, 31, 1))
        # Playtest c23c05b5: step 32, 33 and a repeated 33 begin, then finish.
        self.assertFalse(self.apply(guides.STEP, 16, 32, 1))
        self.assertFalse(self.apply(guides.STEP, 16, 33, 1))
        self.assertFalse(self.apply(guides.STEP, 16, 33, 1))
        self.assertTrue(self.apply(guides.FINISH, 16))
        self.assertFalse(self.apply(guides.STEP, 16, 33, 0))
        self.assertEqual(self.progress.expected, {})
        self.assertIsNone(self.progress.active)
        self.assertEqual((self.progress.begun, self.progress.resumed), ({}, set()))
        self.assertEqual(self.state['guides']['count'], 1)

    def test_reconnect_only_relaxes_the_first_begin(self):
        self.assertTrue(self.apply(guides.START, 16))
        self.progress = self.progress.for_epoch(1)
        self.assertFalse(self.apply(guides.STEP, 16, 31, 1))
        self.reject('invalid_step', guides.STEP, 16, 33, 1)

    def test_forward_skip_over_unreported_step_is_refused(self):
        self.assertTrue(self.apply(guides.START, 16))
        self.reject('invalid_step', guides.STEP, 16, 32, 1)
        self.reject('invalid_step', guides.STEP, 16, 33, 1)
        self.assertFalse(self.apply(guides.STEP, 16, 30, 1))
        self.reject('invalid_step', guides.STEP, 16, 32, 1)
        self.assertFalse(self.apply(guides.STEP, 16, 31, 1))
        self.reject('invalid_step', guides.STEP, 16, 33, 1)
        self.reject('invalid_step', guides.STEP, 16, 30, 1)
        self.assertFalse(self.apply(guides.STEP, 16, 32, 1))
        self.assertFalse(self.apply(guides.STEP, 16, 32, 0))
        self.assertFalse(self.apply(guides.STEP, 16, 33, 1))
        self.assertTrue(self.apply(guides.FINISH, 16))


class RankKnownBoard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_known_board_covers_every_declared_board_only(self):
        names = self.tw.rows['rank_name_to_config']
        self.assertEqual(len(names), 430)
        self.assertTrue(all(xiuwei_rank.known_board(self.tw, name) for name in names))
        for name in ('wei_total', 'rank_gold', 'shengya_1', 'feats_1_1', 'lunjian1', 'war_camp'):
            self.assertTrue(xiuwei_rank.known_board(self.tw, name), name)
        for name in ('xiuwei', 'wei_school0', 'wei_school11', 'lunjian', 'WEI_TOTAL', '',
                     'rank_gold\x00'):
            self.assertFalse(xiuwei_rank.known_board(self.tw, name), name)
        self.assertFalse(xiuwei_rank.known_board(self.tw, b'wei_total'))
        self.assertFalse(xiuwei_rank.known_board(self.tw, 7))
        with self.assertRaises(xiuwei_rank.Rejected) as caught:
            xiuwei_rank.standings(self.tw, [], 'rank_gold')
        self.assertEqual(caught.exception.reason, 'unavailable_board')


class SystemRankGuideServer(WorldCase):
    share = False
    users = 1

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def call_collect(self, client, name, *args):
        await client.call(calculate_rpc_index(name), *args)
        await client.call('time_sync', time.time())
        events = []
        async with asyncio.timeout(5):
            while True:
                kind, msg = await client.receive({9: pb.AoiGuid, 10: pb.AoiProp,
                                                  11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg})
                if kind == 10 and msg.guid == client.entity.guid:
                    apply_area_updates(client.properties, msg.props)
                    events.append(('prop', None))
                elif kind == 11:
                    if msg.method.md5 == b'client_sync':
                        return [e for e in events if e[0] != 'prop']
                    events.append((msg.method.md5.decode(), read_prop(msg.param)))

    def log_lines(self, name):
        path = self.root / 'logs' / name
        return [json.loads(line) for line in path.read_text().splitlines() if line]

    async def expect_eof(self, client):
        async with asyncio.timeout(3):
            try:
                while True:
                    kind, msg = await client.receive({9: pb.AoiGuid, 10: pb.AoiProp,
                                                      11: pb.AreaMessage,
                                                      12: pb.AreaCreateEntityMsg})
                    if kind == 11:
                        self.fail(f'unexpected server reply before close: {msg.method.index}')
            except (EOFError, ConnectionResetError, asyncio.IncompleteReadError):
                pass

    async def test_system_routes_answer_offline_without_unknown_rpc(self):
        await self.start()
        catalog = self.server.rpc_catalog
        routes = self.server.avatar_members.current.by_name
        module = self.server.avatar_members.current.modules['imp_system_r2d']
        for name, (index, arity) in SYSTEM.items():
            self.assertEqual(calculate_rpc_index(name), index)
            self.assertEqual((routes[name].arity, routes[name].requires),
                             ((arity,), 'catalog'))
            self.assertIs(routes[name], module[name])
            evidence = catalog.get(index)
            self.assertEqual(evidence.name, name)
            self.assertIn('C2S', evidence.directions)
            self.assertEqual(evidence.s2c_decls, ())
        event = catalog.get(KEFU_EVENT)
        self.assertEqual(event.name, 'rpc_kefu_sprite_event')
        self.assertEqual(event.directions, ('S2C',))
        self.assertEqual(event.s2c_decls[0].arg_types, ('Dict',))
        self.assertNotIn('rpc_kefu_sprite_event', routes)

        async with self.client() as a:
            await self.enter(a)
            before_unknown = self.server.counters['unknown_rpc']
            before_tel = self.server.counters['offline_telemetry_dropped']
            for name, value in (('report_click', [1, b'x', {'k': 1}]),
                                ('rpc_anti_hangup_dprf_log', {'k': 1}),
                                ('rpc_report_us_recmend_log', {'event': 1})):
                self.assertEqual(await self.call_collect(a, name, value), [])
            self.assertEqual(self.server.counters['offline_telemetry_dropped'], before_tel + 3)
            for name, bad in (('report_click', b'x'), ('rpc_anti_hangup_dprf_log', []),
                              ('rpc_report_us_recmend_log', 7)):
                self.assertEqual(await self.call_collect(a, name, bad), [])
            self.assertEqual(self.server.counters['offline_telemetry_dropped'], before_tel + 3)
            self.assertEqual(await self.call_collect(a, 'rpc_kefu_sprite_read_msg'), [])
            self.assertEqual(
                await self.call_collect(a, 'rpc_get_kefu_sprite_token', b'others'),
                [('rpc_kefu_sprite_event',
                  [dict(event=1, errcode=0, data=dict(token=b'', body=b''))])])
            self.assertEqual(
                await self.call_collect(a, 'rpc_get_kefu_sprite_token', b'x' * 65), [])
            self.assertEqual(await self.call_collect(a, 'rpc_get_kefu_sprite_token', 5), [])
            self.assertEqual(self.server.counters['unknown_rpc'], before_unknown)
            self.assertFalse([k for k in self.server.gaps.counts if k[0] == 'rpc'])
            received = {row.get('rpc_name') for row in self.log_lines('protocol.jsonl')
                        if row.get('event') == 'receive'}
            self.assertLessEqual(set(SYSTEM) - {'logout_manually'}, received)
            self.assertEqual((self.root / 'logs' / 'errors.log').read_text(), '')
            self.assertEqual(self.server.counters['rejected_sessions'], 0)

    async def test_manual_logout_saves_and_closes_like_disconnect(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            guid = player.actor.guid
            await self.admin.execute('@lv 60', guid=guid)
            self.assertEqual(
                player.actor.properties.snapshot_root('base', View.OWNER)['level'], 60)
            delta = await a.expect(10, pb.AoiProp)
            self.assertEqual(delta.guid, guid)
            self.assertEqual(apply_area_updates(a.properties, delta.props)['base']['level'], 60)
            await self.call_collect(a, 'rpc_kefu_sprite_read_msg')
            await self.arrived(a)
            saved = a.xyz
            await a.call(calculate_rpc_index('logout_manually'))
            await self.expect_eof(a)
            self.assertNotIn(player.session.char.id, self.server.space.occupants)
            self.assertNotIn(guid, self.server.world.players)
            await self.wait_left(guid)
            await self.wait_empty()
        sessions = self.log_lines('sessions.jsonl')
        closed = {row['session_id'] for row in sessions
                  if row.get('event') == 'state' and row.get('state') == 'CLOSED'}
        protocol = self.log_lines('protocol.jsonl')
        self.assertTrue(any(row.get('event') == 'receive'
                            and row.get('rpc_name') == 'logout_manually' for row in protocol))
        logout = [row for row in protocol if row.get('event') == 'manual_logout']
        self.assertEqual(len(logout), 1)
        self.assertIn(logout[0]['session_id'], closed)
        self.assertTrue(any(row.get('event') == 'movement_total'
                            and row['session_id'] == logout[0]['session_id']
                            for row in protocol))
        self.assertEqual((self.root / 'logs' / 'errors.log').read_text(), '')
        self.assertEqual(self.server.counters['rejected_sessions'], 0)
        async with self.client() as b:
            again = await self.enter(b)
            self.assertEqual(
                again.actor.properties.snapshot_root('base', View.OWNER)['level'], 60)
            for saved_v, now_v in zip(saved, again.actor.body.position):
                self.assertAlmostEqual(saved_v, now_v, places=4)

    async def test_guide_finish_all_makes_later_reports_silent_noops(self):
        await self.start()
        async with self.client() as a:
            await self.enter(a)
            self.assertEqual(await self.call_collect(a, 'rpc_guide_finish_all_guide'), [])
            self.assertTrue(any(v.get('is_finished') for k, v in a.properties['guides'].items()
                                if isinstance(v, dict)))
            for name, args in (('guide_start', (1,)), ('guide_process_step', (1, 1, 1)),
                               ('guide_finish', (1,)), ('rpc_guide_finish_all_guide', ())):
                self.assertEqual(await self.call_collect(a, name, *args), [])
            self.assertFalse([k for k in self.server.gaps.counts if k[0] == 'guide'])
            transitions = [row for row in self.log_lines('protocol.jsonl')
                           if row.get('event') == 'guide_transition']
            self.assertTrue(transitions)
            self.assertLessEqual({row['result'] for row in transitions}, {'saved', 'no_write'})
            self.assertEqual((self.root / 'logs' / 'errors.log').read_text(), '')

    async def test_guide_mid_section_resume_after_manual_logout(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            guid = player.actor.guid
            await self.admin.execute('@lv 25', guid=guid)
            await self.call_collect(a, 'rpc_kefu_sprite_read_msg')
            self.assertEqual(await self.call_collect(a, 'guide_start', 16), [])
            self.assertEqual(await self.call_collect(a, 'guide_process_step', 16, 30, 1), [])
            self.assertEqual(await self.call_collect(a, 'guide_process_step', 16, 30, 0), [])
            bag = a.properties['guides']
            record, = [v for k, v in bag.items() if k not in ('capacity', 'count')]
            self.assertEqual((record['No'], record['is_finished']), (16, 0))
            await a.call(calculate_rpc_index('logout_manually'))
            await self.expect_eof(a)
            await self.wait_left(guid)
            await self.wait_empty()
        async with self.client() as b:
            await self.enter(b)
            # The persisted client Guider resumes mid-section without guide_start.
            self.assertEqual(await self.call_collect(b, 'guide_process_step', 16, 31, 1), [])
            self.assertEqual(await self.call_collect(b, 'guide_process_step', 16, 31, 0), [])
            self.assertEqual(await self.call_collect(b, 'guide_process_step', 16, 32, 1), [])
            self.assertEqual(await self.call_collect(b, 'guide_process_step', 16, 32, 0), [])
            self.assertEqual(await self.call_collect(b, 'guide_process_step', 16, 33, 1), [])
            events = await self.call_collect(b, 'guide_finish', 16)
            self.assertEqual(events, [('guide_finish_back', [16])])
            bag = b.properties['guides']
            self.assertEqual(bag['count'], 1)
            record, = [v for k, v in bag.items() if k not in ('capacity', 'count')]
            self.assertEqual((record['No'], record['is_finished']), (16, 1))
        self.assertFalse([k for k in self.server.gaps.counts if k[0] == 'guide'])
        transitions = [row for row in self.log_lines('protocol.jsonl')
                       if row.get('event') == 'guide_transition']
        self.assertLessEqual({row['result'] for row in transitions}, {'saved', 'no_write'})
        self.assertEqual((self.root / 'logs' / 'errors.log').read_text(), '')

    async def test_known_unimplemented_boards_get_empty_reply_and_gap(self):
        await self.start()
        async with self.client() as a:
            player = await self.enter(a)
            await self.admin.execute('@lv 89', guid=player.actor.guid)
            key = ('xiuwei_rank', 'rank_get_ranklist', 'unavailable_board')
            events = await self.call_collect(a, 'rank_get_ranklist', b'rank_gold', 1)
            self.assertEqual(events, [('rank_rpc_get_ranklist',
                                       [dict(EMPTY_BOARD, rank_name=b'rank_gold')])])
            self.assertEqual(self.server.gaps.counts[key], 1)
            events = await self.call_collect(a, 'rank_get_ranklist', b'camp_rank', 2)
            self.assertEqual(events, [('rank_rpc_get_ranklist',
                                       [dict(EMPTY_BOARD, page=2, rank_name=b'camp_rank')])])
            self.assertEqual(self.server.gaps.counts[key], 2)
            # Names absent from rank_name_to_config stay unanswered.
            for bad in (b'xiuwei', b'wei_school0', b'wei_school11'):
                self.assertEqual(await self.call_collect(a, 'rank_get_ranklist', bad, 1), [])
            self.assertEqual(self.server.gaps.counts[key], 2)
            self.assertEqual(self.server.gaps.counts[(*key[:2], 'unknown_board')], 3)
            self.assertEqual(
                await self.call_collect(a, 'rank_get_my_data', b'rank_gold', b'req-1'),
                [('rank_rpc_get_my_data', [dict(my_rank=-1, my_data={}), b'req-1'])])
            pid = CODEC.wire(player.session.char.id)
            self.assertEqual(
                await self.call_collect(a, 'rank_get_rank_index', b'rank_gold', pid),
                [('rank_rpc_get_rank_idx', [b'rank_gold', pid, -1])])
            self.assertEqual(self.server.gaps.counts[('xiuwei_rank', 'rank_get_my_data',
                                                      'unavailable_board')], 1)
            self.assertEqual(self.server.gaps.counts[('xiuwei_rank', 'rank_get_rank_index',
                                                      'unavailable_board')], 1)
            # The implemented xiuwei board is unchanged.
            events = await self.call_collect(a, 'rank_get_ranklist', b'wei_total', 1)
            self.assertEqual(len(events), 1)
            data, = events[0][1]
            self.assertEqual((events[0][0], data['r'], data['rank_name'], data['page'],
                              data['my_rank']), ('rank_rpc_get_ranklist', 1, b'wei_total', 1, 0))
            self.assertEqual(len(data['rank']), 1)
            # Below level 45 the known board is still locked but gets the same empty reply.
            await self.admin.execute('@lv 44', guid=player.actor.guid)
            events = await self.call_collect(a, 'rank_get_ranklist', b'rank_gold', 1)
            self.assertEqual(events, [('rank_rpc_get_ranklist',
                                       [dict(EMPTY_BOARD, rank_name=b'rank_gold')])])
            self.assertEqual(self.server.gaps.counts[('xiuwei_rank', 'rank_get_ranklist',
                                                      'locked')], 1)
            self.assertEqual(await self.call_collect(a, 'rank_get_ranklist', b'xiuwei', 1), [])
            self.assertEqual(self.server.gaps.counts[('xiuwei_rank', 'rank_get_ranklist',
                                                      'locked')], 2)
            self.assertEqual((self.root / 'logs' / 'errors.log').read_text(), '')


if __name__ == '__main__':
    unittest.main()
