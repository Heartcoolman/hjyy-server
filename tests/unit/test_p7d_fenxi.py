"""P7-D 万里长歌分线: real TW 63.1.1.79 tables, pure rules and C2S routes."""
import asyncio
import copy
import unittest
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import fenxi
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import p7_fenxi
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE, LIVE_VERSION
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions

ROOT = p7_fenxi.ROOT
UNLOCK = 'rpc_fenxi_unlock_story_line'
CHANGE = 'rpc_fenxi_change_story_line'
NAVIGATE = 'navigate_set_to_pos'


class Tables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_constants_match_the_tw_client_declaration(self):
        self.assertEqual((fenxi.STATE_LOCK, fenxi.STATE_UNLOCK, fenxi.STATE_CAN_UNLOCK,
                          fenxi.STATE_FINISH), (0, 1, 2, 3))
        self.assertEqual((fenxi.FENXI_VERSION, fenxi.NPC_NOT_SELECTED, fenxi.FENXI_CHAPTER,
                          fenxi.FENXI_ROLE_NUM, fenxi.FENXI_LINE_PLAYER), (1, 0, 57, 6, 1))
        self.assertEqual((fenxi.ERR_OK, fenxi.ERR_FENXI_NPC_LOCKED, fenxi.ERR_FENXI_NPC_FINISHED,
                          fenxi.ERR_FENXI_TASK_LOCKED, fenxi.ERR_FENXI_SAME_NPC_NO,
                          fenxi.ERR_FENXI_NOT_START, fenxi.ERR_NOT_IN_FENXI),
                         (0, 164043, 164044, 164045, 164046, 164047, 164048))
        self.assertEqual((fenxi.FENXI_CHANGE_LINE, fenxi.FENXI_FINISH_LINE,
                          fenxi.FENXI_FINISH_CHAPTER, fenxi.FENXI_CAN_UNLOCK_NPC,
                          fenxi.FENXI_UNLOCK_STORY, fenxi.FENXI_CAN_UNLOCK_STORY,
                          fenxi.FENXI_ABANDON_TASK, fenxi.FENXI_FINISH), (0, 1, 2, 3, 4, 5, 6, 7))

    def test_config_roles_chapters_and_tasks_come_from_the_archived_tables(self):
        tw = self.tw
        self.assertEqual(sorted(tw.rows['fenxi_config']), [1])
        config = tw.rows['fenxi_config'][1]
        self.assertEqual(config['task_no'], 90123)
        self.assertEqual(config['start_time'], (2022, 7, 18, 10, 0, 0))
        self.assertEqual(len(config['change_buffs']), 10)
        roles = tw.rows['fenxi_role_play_order']
        self.assertEqual(sorted(roles), [1, 2, 3, 4, 5, 6])
        self.assertEqual({k: v['npc_unlock_task'] for k, v in roles.items()},
                         {1: 0, 2: 92161, 3: 92161, 4: 88044, 5: 88217, 6: 90074})
        self.assertEqual(roles[6].get('npc_change_task'), 90061)
        self.assertEqual(roles[1]['chapter_id_order'], (10, 11, 12, 13, 14))
        self.assertEqual(roles[2]['chapter_id_order'], (1, 2, 3, 4, 5, 6, 7, 8, 9))
        self.assertEqual(roles[6]['chapter_id_order'], (39, 40, 41, 42, 43, 44))
        chapters = tw.rows['fenxi_chapter_unlock_system']
        self.assertEqual(sorted(chapters), list(range(1, 45)))
        tasks = tw.rows['fenxi_tasks']
        self.assertEqual(len(tasks), 370)
        ordered = [task for row in chapters.values() for task in row['chapter_task_order']]
        self.assertEqual(len(ordered), 371)
        self.assertEqual(set(ordered), set(tasks))
        # The client table lists task 88255 twice in chapter 29.
        self.assertEqual(chapters[29]['chapter_task_order'],
                         (88253, 88254, 88255, 88255, 88256, 88257))
        self.assertEqual(chapters[44]['chapter_task_order'], (90122,))
        self.assertEqual(chapters[10]['chapter_unlock_task'], 0)
        for chapter_no, row in chapters.items():
            self.assertEqual(row['chapter_id'], chapter_no)
            self.assertIn(row.get('chapter_unlock_task') or 0, set(tasks) | {0})
            for task_no in set(row['chapter_task_order']):
                task = tasks[task_no]
                self.assertEqual(task['task_no'], task_no)
                self.assertEqual(task['chapter_id'], chapter_no)
                self.assertIn(chapter_no, roles[task['npc_id']]['chapter_id_order'])
        for npc, role in roles.items():
            first = chapters[role['chapter_id_order'][0]]
            self.assertEqual(first.get('chapter_unlock_task') or 0, role['npc_unlock_task'])
        covered = [chapter_no for role in roles.values()
                   for chapter_no in role['chapter_id_order']]
        self.assertEqual(sorted(covered), list(range(1, 45)))

    def test_accessors_read_the_loaded_tw_tables(self):
        self.assertEqual(fenxi.roles(self.tw), self.tw.rows['fenxi_role_play_order'])
        self.assertEqual(fenxi.chapters(self.tw), self.tw.rows['fenxi_chapter_unlock_system'])
        self.assertEqual(fenxi.tasks(self.tw), self.tw.rows['fenxi_tasks'])


class Root(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = replace(LIVE, children={**LIVE.children, ROOT: p7_fenxi.ROOTS[ROOT]})

    def test_schema_matches_the_tw_property_declaration(self):
        self.assertIs(p7_fenxi.ROOTS[ROOT], p7_fenxi.ROOTS['fenxi_main_line'])
        verify_permissions(self.schema)

    def test_defaults_initialize_and_view_projection(self):
        self.assertEqual(p7_fenxi.defaults(), {'version': 1, 'selected_npc': 0,
                                               'in_main_line': 0, 'story_bag': {}})
        plain = {}
        p7_fenxi.initialize(plain)
        self.assertEqual(plain, {ROOT: p7_fenxi.defaults()})
        state = {'base': {'level': 1}}
        p7_fenxi.initialize(state, self.tw)
        bag = state[ROOT]['story_bag']
        self.assertEqual(sorted(bag), [1, 2, 3, 4, 5, 6])
        self.assertEqual({npc: line['state'] for npc, line in bag.items()},
                         {1: fenxi.STATE_CAN_UNLOCK, 2: fenxi.STATE_LOCK, 3: fenxi.STATE_LOCK,
                          4: fenxi.STATE_LOCK, 5: fenxi.STATE_LOCK, 6: fenxi.STATE_LOCK})
        for npc, line in bag.items():
            self.assertEqual(line['npc_no'], npc)
            self.assertEqual(line['cur_task'], 0)
        props = Properties(1, self.schema, LIVE_VERSION, state)
        stored = props.snapshot_root(ROOT, View.STORE)
        self.assertEqual(stored['version'], 1)
        self.assertEqual((stored['story_bag'][1]['cur_chapter'],
                          stored['story_bag'][1]['finished_chapters'],
                          stored['story_bag'][1]['finished_tasks']), (0, [], []))
        self.assertNotIn(ROOT, props.snapshot(View.OBSERVER))
        self.assertIn(ROOT, props.snapshot(View.OWNER))
        owner = props.snapshot_root(ROOT, View.OWNER)
        self.assertEqual(owner, {
            'version': 1, 'selected_npc': 0, 'in_main_line': 0,
            'story_bag': {npc: {'npc_no': npc, 'cur_task': 0, 'state': line['state']}
                          for npc, line in bag.items()}})


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def fresh(self):
        state = {}
        fenxi.ensure(state, self.tw)
        return state

    def test_unlock_story_line_validates_npc_prerequisites_and_is_idempotent(self):
        tw, state = self.tw, self.fresh()
        for bad in (None, '1', True, 0, 7, -1):
            self.assertEqual(fenxi.unlock_story_line(state, tw, bad),
                             {'event': fenxi.FENXI_UNLOCK_STORY,
                              'errcode': fenxi.ERR_FENXI_NPC_LOCKED, 'npc_id': bad})
        self.assertEqual(fenxi.unlock_story_line(state, tw, 2),
                         {'event': fenxi.FENXI_UNLOCK_STORY,
                          'errcode': fenxi.ERR_FENXI_NPC_LOCKED, 'npc_id': 2})
        self.assertEqual(state[ROOT]['story_bag'][2]['state'], fenxi.STATE_LOCK)
        payload = fenxi.unlock_story_line(state, tw, 1)
        self.assertEqual(payload, {'event': fenxi.FENXI_UNLOCK_STORY, 'errcode': fenxi.ERR_OK,
                                   'npc_id': 1, 'target_story': 1, 'unlock_task': 0,
                                   'cur_task': 92158})
        line = state[ROOT]['story_bag'][1]
        self.assertEqual((line['state'], line['cur_chapter'], line['cur_task']),
                         (fenxi.STATE_UNLOCK, 10, 92158))
        before = copy.deepcopy(line)
        self.assertEqual(fenxi.unlock_story_line(state, tw, 1), payload)
        self.assertEqual(line, before)

    def test_change_story_line_rejects_lock_finished_same_npc_and_gated_chapter(self):
        tw, state = self.tw, self.fresh()
        self.assertEqual(fenxi.change_story_line(state, tw, 1),
                         {'event': fenxi.FENXI_CHANGE_LINE,
                          'errcode': fenxi.ERR_FENXI_NPC_LOCKED, 'npc_id': 1})
        self.assertEqual(fenxi.task_error(state, tw, 92158), fenxi.ERR_FENXI_NOT_START)
        fenxi.unlock_story_line(state, tw, 1)
        self.assertEqual(fenxi.change_story_line(state, tw, 1),
                         {'event': fenxi.FENXI_CHANGE_LINE, 'errcode': fenxi.ERR_OK,
                          'npc_id': 1, 'cur_task': 92158})
        self.assertEqual(state[ROOT]['selected_npc'], 1)
        self.assertEqual(fenxi.change_story_line(state, tw, 1),
                         {'event': fenxi.FENXI_CHANGE_LINE,
                          'errcode': fenxi.ERR_FENXI_SAME_NPC_NO, 'npc_id': 1})
        self.assertEqual(state[ROOT]['selected_npc'], 1)
        for task in (92158, 92160, 92161):
            fenxi.on_fenxi_task_finish(state, tw, task)
        line = state[ROOT]['story_bag'][1]
        self.assertEqual((line['cur_chapter'], line['cur_task']), (11, 0))
        fenxi.unlock_story_line(state, tw, 2)
        self.assertEqual(fenxi.change_story_line(state, tw, 2),
                         {'event': fenxi.FENXI_CHANGE_LINE, 'errcode': fenxi.ERR_OK,
                          'npc_id': 2, 'cur_task': 88020})
        self.assertEqual(state[ROOT]['selected_npc'], 2)
        # Role 1's chapter 11 is gated by task 88263, so it cannot be resumed yet.
        self.assertEqual(fenxi.change_story_line(state, tw, 1),
                         {'event': fenxi.FENXI_CHANGE_LINE,
                          'errcode': fenxi.ERR_FENXI_TASK_LOCKED, 'npc_id': 1})
        self.assertEqual(state[ROOT]['selected_npc'], 2)
        self.assertEqual(fenxi.task_error(state, tw, 88020), fenxi.ERR_OK)
        self.assertEqual(fenxi.task_error(state, tw, 88044), fenxi.ERR_FENXI_TASK_LOCKED)
        self.assertEqual(fenxi.task_error(state, tw, 92160), fenxi.ERR_FENXI_TASK_LOCKED)
        self.assertEqual(fenxi.task_error(state, tw, 123), fenxi.ERR_NOT_IN_FENXI)
        self.assertEqual(fenxi.task_error(state, tw, '88020'), fenxi.ERR_NOT_IN_FENXI)

    def test_chapter_finish_events_advance_line_and_promote_unlockable_roles(self):
        tw, state = self.tw, self.fresh()
        fenxi.unlock_story_line(state, tw, 1)
        fenxi.change_story_line(state, tw, 1)
        # Out-of-order finishes neither skip the current task nor delay role
        # promotion: prereq 92161 is already finished on the global set.
        events = fenxi.on_fenxi_task_finish(state, tw, 92161)
        self.assertEqual(events, [
            {'event': fenxi.FENXI_CAN_UNLOCK_NPC, 'errcode': 0, 'unlock_npc': 2, 'npc_id': 2,
             'unlock_task': 92161},
            {'event': fenxi.FENXI_CAN_UNLOCK_NPC, 'errcode': 0, 'unlock_npc': 3, 'npc_id': 3,
             'unlock_task': 92161},
        ])
        line = state[ROOT]['story_bag'][1]
        self.assertEqual(line['cur_task'], 92158)
        self.assertEqual(fenxi.on_fenxi_task_finish(state, tw, 92158), [])
        self.assertEqual(line['cur_task'], 92160)
        self.assertEqual(line['finished_chapters'], [])
        self.assertEqual(fenxi.on_fenxi_task_finish(state, tw, 999999), [])
        self.assertEqual(fenxi.on_fenxi_task_finish(state, tw, '92160'), [])
        events = fenxi.on_fenxi_task_finish(state, tw, 92160)
        self.assertEqual(events, [
            {'event': fenxi.FENXI_FINISH_CHAPTER, 'errcode': 0, 'finished_chapter': 10,
             'finished_npc': 1, 'npc_id': 1},
        ])
        self.assertEqual((line['state'], line['cur_chapter'], line['cur_task'],
                          line['finished_chapters']),
                         (fenxi.STATE_UNLOCK, 11, 0, [10]))
        self.assertEqual(line['finished_tasks'], [92161, 92158, 92160])
        self.assertEqual(state[ROOT]['story_bag'][2]['finished_tasks'], [])
        self.assertEqual({n: state[ROOT]['story_bag'][n]['state'] for n in (2, 3)},
                         {2: fenxi.STATE_CAN_UNLOCK, 3: fenxi.STATE_CAN_UNLOCK})

    def test_gated_chapter_reopens_with_can_unlock_story_event(self):
        tw, state = self.tw, self.fresh()
        fenxi.unlock_story_line(state, tw, 1)
        for task in (92158, 92160, 92161):
            fenxi.on_fenxi_task_finish(state, tw, task)
        events = fenxi.on_fenxi_task_finish(state, tw, 88263)
        self.assertEqual(events, [{'event': fenxi.FENXI_CAN_UNLOCK_STORY, 'errcode': 0,
                                   'unlock_task': 88263, 'npc_id': 1, 'chapter_id': 11,
                                   'cur_task': 92167}])
        line = state[ROOT]['story_bag'][1]
        self.assertEqual((line['cur_chapter'], line['cur_task']), (11, 92167))

    def test_ensure_promotes_lines_from_persisted_finished_tasks(self):
        tw = self.tw
        state = {ROOT: {'version': 1, 'selected_npc': 2, 'in_main_line': 1, 'story_bag': {
            1: {'npc_no': 1, 'cur_task': 0, 'state': fenxi.STATE_FINISH, 'cur_chapter': 14,
                'finished_chapters': [10, 11, 12, 13, 14],
                'finished_tasks': [92158, 92160, 92161, 88044, 88217, 90074]},
        }}}
        root = fenxi.ensure(state, tw)
        self.assertEqual(sorted(root['story_bag']), [1, 2, 3, 4, 5, 6])
        self.assertEqual({n: root['story_bag'][n]['state'] for n in range(1, 7)},
                         {1: fenxi.STATE_FINISH, 2: fenxi.STATE_CAN_UNLOCK,
                          3: fenxi.STATE_CAN_UNLOCK, 4: fenxi.STATE_CAN_UNLOCK,
                          5: fenxi.STATE_CAN_UNLOCK, 6: fenxi.STATE_CAN_UNLOCK})
        self.assertEqual((root['selected_npc'], root['in_main_line']), (2, 1))
        self.assertEqual(root['story_bag'][1]['finished_chapters'], [10, 11, 12, 13, 14])
        self.assertTrue(all(root['story_bag'][n]['finished_tasks'] == []
                            for n in (2, 3, 4, 5, 6)))

    def test_all_six_lines_finish_on_the_real_tables(self):
        tw = self.tw
        state = {}
        root = fenxi.ensure(state, tw)
        payloads = []
        while True:
            for npc in sorted(fenxi.roles(tw)):
                if root['story_bag'][npc]['state'] == fenxi.STATE_CAN_UNLOCK:
                    payload = fenxi.unlock_story_line(state, tw, npc)
                    self.assertEqual(payload['errcode'], fenxi.ERR_OK)
                    payloads.append(payload)
            line = root['story_bag'].get(root['selected_npc'])
            if line is None or line['state'] != fenxi.STATE_UNLOCK or not line['cur_task']:
                ready = [npc for npc in sorted(fenxi.roles(tw))
                         if root['story_bag'][npc]['state'] == fenxi.STATE_UNLOCK
                         and root['story_bag'][npc]['cur_task']]
                if not ready:
                    break
                payload = fenxi.change_story_line(state, tw, ready[0])
                self.assertEqual(payload['errcode'], fenxi.ERR_OK)
                payloads.append(payload)
                line = root['story_bag'][ready[0]]
            payloads.extend(fenxi.on_fenxi_task_finish(state, tw, line['cur_task']))
        for npc in range(1, 7):
            line = root['story_bag'][npc]
            order = list(fenxi.roles(tw)[npc]['chapter_id_order'])
            self.assertEqual(line['state'], fenxi.STATE_FINISH)
            self.assertEqual(line['cur_task'], 0)
            self.assertEqual(line['cur_chapter'], order[-1])
            self.assertEqual(line['finished_chapters'], order)
        done = {task for line in root['story_bag'].values() for task in line['finished_tasks']}
        self.assertEqual(done, set(fenxi.tasks(tw)))
        self.assertEqual(sum(len(line['finished_tasks']) for line in root['story_bag'].values()),
                         370)
        counts = Counter(payload['event'] for payload in payloads)
        self.assertEqual(dict(counts), {fenxi.FENXI_FINISH_CHAPTER: 44,
                                        fenxi.FENXI_CHANGE_LINE: 28,
                                        fenxi.FENXI_CAN_UNLOCK_STORY: 22,
                                        fenxi.FENXI_UNLOCK_STORY: 6,
                                        fenxi.FENXI_FINISH_LINE: 6,
                                        fenxi.FENXI_CAN_UNLOCK_NPC: 5,
                                        fenxi.FENXI_FINISH: 1})
        self.assertEqual(payloads[-3:], [
            {'event': fenxi.FENXI_FINISH_CHAPTER, 'errcode': 0, 'finished_chapter': 44,
             'finished_npc': 6, 'npc_id': 6},
            {'event': fenxi.FENXI_FINISH_LINE, 'errcode': 0, 'finished_npc': 6, 'npc_id': 6},
            {'event': fenxi.FENXI_FINISH, 'errcode': 0},
        ])
        chapters = fenxi.chapters(tw)
        finished_chapters = [p for p in payloads if p['event'] == fenxi.FENXI_FINISH_CHAPTER]
        self.assertEqual({p['finished_chapter'] for p in finished_chapters}, set(chapters))
        for payload in finished_chapters:
            self.assertEqual(payload['finished_npc'], payload['npc_id'])
            self.assertIn(payload['finished_chapter'],
                          fenxi.roles(tw)[payload['finished_npc']]['chapter_id_order'])
        unlock_npcs = {p['unlock_npc'] for p in payloads
                       if p['event'] == fenxi.FENXI_CAN_UNLOCK_NPC}
        self.assertEqual(unlock_npcs, {2, 3, 4, 5, 6})
        for payload in payloads:
            if payload['event'] != fenxi.FENXI_CAN_UNLOCK_STORY:
                continue
            chapter = chapters[payload['chapter_id']]
            task = fenxi.tasks(tw)[payload['unlock_task']]
            self.assertEqual(chapter['chapter_unlock_task'], payload['unlock_task'])
            self.assertEqual(task['task_no'], payload['unlock_task'])
            self.assertIn(payload['chapter_id'],
                          fenxi.roles(tw)[payload['npc_id']]['chapter_id_order'])
            self.assertIn(payload['cur_task'], chapter['chapter_task_order'])
        self.assertEqual(fenxi.unlock_story_line(state, tw, 1),
                         {'event': fenxi.FENXI_UNLOCK_STORY,
                          'errcode': fenxi.ERR_FENXI_NPC_FINISHED, 'npc_id': 1})
        self.assertEqual(fenxi.change_story_line(state, tw, 1),
                         {'event': fenxi.FENXI_CHANGE_LINE,
                          'errcode': fenxi.ERR_FENXI_NPC_FINISHED, 'npc_id': 1})


class Routes(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = replace(LIVE, children={**LIVE.children, ROOT: p7_fenxi.ROOTS[ROOT]})
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.routes = Registry(catalog=cls.catalog).current.by_name

    def setUp(self):
        props = Properties(1, self.schema, LIVE_VERSION, {'base': {'level': 1}})
        self.props = props
        receipts = self.receipts = []
        order = self.order = []
        world = self.world = SimpleNamespace(
            tw=self.tw, flushed=0, receipts=receipts, order=order, players={})

        async def change_locked(player, operation, mutate):
            with props.edit() as draft:
                result = mutate(draft)
            receipt = f'receipt-{len(receipts)}'
            receipts.append((operation, result))
            return receipt

        async def flush_owner(player):
            world.flushed += 1
            order.append('flush')

        world.change_locked = change_locked
        world.flush_owner = flush_owner
        world.app = SimpleNamespace(db=SimpleNamespace(delivered=AsyncMock()), world=world)
        session = self.session = SimpleNamespace(
            reply=AsyncMock(side_effect=lambda *args: order.append(('reply', *args))),
            conn=SimpleNamespace(abort=Mock()), state='IN_GAME', app=world.app, log=Mock(),
            entity=SimpleNamespace(guid=1))
        actor = SimpleNamespace(properties=props,
                                body=SimpleNamespace(spaceno=5, position=(0.0, 0.0, 0.0)))
        self.player = SimpleNamespace(
            actor=actor, session=session, lock=asyncio.Lock(), pending=False,
            combat=SimpleNamespace(dead=False), travel=True, story_movie=None)
        world.players[1] = self.player

    async def call(self, name, *args):
        self.session.reply.reset_mock()
        self.world.order.clear()
        await self.routes[name].handler(self.session, name, args)

    def test_routes_follow_catalog_evidence_and_imp_fenxi_owns_them(self):
        registry = Registry(catalog=self.catalog).current
        self.assertEqual(set(registry.modules['imp_fenxi']), {UNLOCK, CHANGE, NAVIGATE})
        for name, index in ((UNLOCK, 422162377), (CHANGE, 1850570369),
                            (NAVIGATE, 1488594703)):
            method = self.catalog.by_name[name]
            self.assertEqual(method.index, index)
            route = registry.by_name[name]
            self.assertEqual(route.requires, 'catalog')
            self.assertTrue(route.signatures.issubset(set(method.sampled_arities)))
        unlock, change = registry.by_name[UNLOCK], registry.by_name[CHANGE]
        navigate = registry.by_name[NAVIGATE]
        self.assertEqual((unlock.arity, unlock.wire_signatures), ((1,), ((1, ()),)))
        self.assertEqual((change.arity, change.wire_signatures), ((1,), ((1, ()),)))
        self.assertEqual(navigate.wire_signatures, ((0, ()), (1, ()), (0, ('pos',))))
        self.assertEqual(navigate.signatures, {(0, 0), (1, 0), (0, 1)})
        self.assertEqual(navigate.match_keywords(0, {'pos': [1, 2, 3]}), ('pos',))
        self.assertEqual(self.catalog.by_name[NAVIGATE].sampled_arities, ((0, 0), (0, 1), (1, 0)))
        self.assertEqual(self.catalog.by_name[UNLOCK].sampled_arities, ((1, 0),))
        self.assertEqual(self.catalog.by_name[CHANGE].sampled_arities, ((1, 0),))

    async def test_unlock_and_change_routes_persist_flush_then_reply(self):
        self.assertFalse(self.props.has_root(ROOT))
        await self.call(UNLOCK, 1)
        payload = {'event': fenxi.FENXI_UNLOCK_STORY, 'errcode': 0, 'npc_id': 1,
                   'target_story': 1, 'unlock_task': 0, 'cur_task': 92158}
        self.session.reply.assert_awaited_once_with('rpc_fenxi_back', payload)
        self.assertEqual(self.world.order, ['flush', ('reply', 'rpc_fenxi_back', payload)])
        self.assertEqual(self.world.flushed, 1)
        self.world.app.db.delivered.assert_awaited_once_with('receipt-0')
        stored = self.props.snapshot_root(ROOT, View.STORE)
        line = stored['story_bag'][1]
        self.assertEqual((line['state'], line['cur_chapter'], line['cur_task']),
                         (fenxi.STATE_UNLOCK, 10, 92158))
        owner = self.props.snapshot_root(ROOT, View.OWNER)
        self.assertEqual(owner['story_bag'][1],
                         {'npc_no': 1, 'cur_task': 92158, 'state': fenxi.STATE_UNLOCK})
        self.assertEqual(owner['story_bag'][2],
                         {'npc_no': 2, 'cur_task': 0, 'state': fenxi.STATE_LOCK})
        await self.call(CHANGE, 1)
        payload = {'event': fenxi.FENXI_CHANGE_LINE, 'errcode': 0, 'npc_id': 1,
                   'cur_task': 92158}
        self.session.reply.assert_awaited_once_with('rpc_fenxi_back', payload)
        self.assertEqual(self.world.order, ['flush', ('reply', 'rpc_fenxi_back', payload)])
        self.assertEqual(self.world.flushed, 2)
        self.assertEqual(len(self.world.receipts), 2)
        operations = [operation for operation, _ in self.world.receipts]
        self.assertEqual([operation.split(':')[:2] for operation in operations],
                         [['fenxi', UNLOCK], ['fenxi', CHANGE]])
        self.assertTrue(all(len(operation.split(':')) == 3 and len(operation.split(':')[2]) == 32
                            for operation in operations))
        self.assertEqual(self.props.snapshot_root(ROOT, View.OWNER)['selected_npc'], 1)
        self.assertEqual(self.props.snapshot_root(ROOT, View.STORE)['selected_npc'], 1)
        await self.call(UNLOCK, 1)
        same = {'event': fenxi.FENXI_UNLOCK_STORY, 'errcode': 0, 'npc_id': 1,
                'target_story': 1, 'unlock_task': 0, 'cur_task': 92158}
        self.session.reply.assert_awaited_once_with('rpc_fenxi_back', same)
        self.assertEqual(self.world.order, [('reply', 'rpc_fenxi_back', same)])
        self.assertEqual((self.world.flushed, len(self.world.receipts)), (2, 2))

    async def test_second_role_unlock_change_and_same_npc_rejection(self):
        await self.call(UNLOCK, 1)
        await self.call(CHANGE, 1)
        with self.props.edit() as draft:
            self.assertEqual(fenxi.on_fenxi_task_finish(draft, self.tw, 92158), [])
            self.assertEqual(fenxi.on_fenxi_task_finish(draft, self.tw, 92160), [])
            events = fenxi.on_fenxi_task_finish(draft, self.tw, 92161)
            self.assertEqual([event['event'] for event in events],
                             [fenxi.FENXI_FINISH_CHAPTER, fenxi.FENXI_CAN_UNLOCK_NPC,
                              fenxi.FENXI_CAN_UNLOCK_NPC])
        receipts = len(self.world.receipts)
        await self.call(UNLOCK, 2)
        payload = {'event': fenxi.FENXI_UNLOCK_STORY, 'errcode': 0, 'npc_id': 2,
                   'target_story': 2, 'unlock_task': 92161, 'cur_task': 88020}
        self.session.reply.assert_awaited_once_with('rpc_fenxi_back', payload)
        self.assertEqual(self.world.flushed, 3)
        self.assertEqual(len(self.world.receipts), receipts + 1)
        await self.call(CHANGE, 2)
        payload = {'event': fenxi.FENXI_CHANGE_LINE, 'errcode': 0, 'npc_id': 2,
                   'cur_task': 88020}
        self.session.reply.assert_awaited_once_with('rpc_fenxi_back', payload)
        self.assertEqual(self.props.snapshot_root(ROOT, View.OWNER)['selected_npc'], 2)
        await self.call(CHANGE, 2)
        self.session.reply.assert_awaited_once_with(
            'rpc_fenxi_back', {'event': fenxi.FENXI_CHANGE_LINE,
                               'errcode': fenxi.ERR_FENXI_SAME_NPC_NO, 'npc_id': 2})
        self.assertEqual(self.world.order, [('reply', 'rpc_fenxi_back',
                                             {'event': fenxi.FENXI_CHANGE_LINE,
                                              'errcode': fenxi.ERR_FENXI_SAME_NPC_NO,
                                              'npc_id': 2})])
        # Role 1 waits on gated chapter 11 (unlock task 88263).
        await self.call(CHANGE, 1)
        self.session.reply.assert_awaited_once_with(
            'rpc_fenxi_back', {'event': fenxi.FENXI_CHANGE_LINE,
                               'errcode': fenxi.ERR_FENXI_TASK_LOCKED, 'npc_id': 1})
        self.assertEqual(self.props.snapshot_root(ROOT, View.OWNER)['selected_npc'], 2)
        self.assertEqual((self.world.flushed, len(self.world.receipts)),
                         (4, receipts + 2))

    async def test_rejected_story_requests_reply_errors_without_writing(self):
        cases = [((UNLOCK, 2), fenxi.FENXI_UNLOCK_STORY, fenxi.ERR_FENXI_NPC_LOCKED, 2),
                 ((UNLOCK,), fenxi.FENXI_UNLOCK_STORY, fenxi.ERR_FENXI_NPC_LOCKED, None),
                 ((UNLOCK, 'x'), fenxi.FENXI_UNLOCK_STORY, fenxi.ERR_FENXI_NPC_LOCKED, 'x'),
                 ((CHANGE, 1), fenxi.FENXI_CHANGE_LINE, fenxi.ERR_FENXI_NPC_LOCKED, 1),
                 ((CHANGE, 9), fenxi.FENXI_CHANGE_LINE, fenxi.ERR_FENXI_NPC_LOCKED, 9)]
        for args, event, errcode, npc in cases:
            with self.subTest(args=args):
                await self.call(*args)
                payload = {'event': event, 'errcode': errcode, 'npc_id': npc}
                self.session.reply.assert_awaited_once_with('rpc_fenxi_back', payload)
                self.assertEqual(self.world.order, [('reply', 'rpc_fenxi_back', payload)])
        self.assertFalse(self.props.has_root(ROOT))
        self.assertEqual(self.world.receipts, [])
        self.assertEqual(self.world.flushed, 0)
        self.world.app.db.delivered.assert_not_awaited()

    async def test_routes_ignore_missing_pending_or_out_of_game_players(self):
        self.player.pending = True
        await self.call(UNLOCK, 1)
        await self.call(CHANGE, 1)
        self.session.reply.assert_not_awaited()
        self.player.pending = False
        self.session.state = 'LOGIN'
        await self.call(UNLOCK, 1)
        self.session.reply.assert_not_awaited()
        self.session.state = 'IN_GAME'
        self.world.players.clear()
        await self.call(UNLOCK, 1)
        await self.call(CHANGE, 1)
        self.session.reply.assert_not_awaited()
        self.assertFalse(self.props.has_root(ROOT))
        self.assertEqual(self.world.receipts, [])
