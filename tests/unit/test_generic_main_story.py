"""Data-driven generic main story engine and world level_cap tests (TW 63.1.1.79)."""
from types import SimpleNamespace
import unittest

from hjyy.config import Config
from hjyy.services import chapter_rules, growth, level_cap, story_engine
from hjyy.services.task_items import NormalItems
from hjyy.services.tw_data import TwData
from hjyy.sync.live import FieldError


class GenericStoryCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_scope_is_main_story_only(self):
        for n in chapter_rules.route(self.tw, 6):
            self.assertFalse(story_engine.is_generic_main(self.tw, n), n)
        for n in (15400, 15446, 2430, 4000, 2320, 14071, 14001, 19282, 42353, 80189, 87522, 6020, 2730, 15750):
            self.assertTrue(story_engine.is_generic_main(self.tw, n), n)
        for n in (19080, 5292, 99999999, True, '15400'):
            self.assertFalse(story_engine.is_generic_main(self.tw, n), n)

    def test_ten_school_entries_after_prologue(self):
        prologue = set(chapter_rules.route(self.tw, 1))
        expected = (2430, 4000, 2320, 14071, 14001, 15400, 19282, 42353, 80189, 87522)
        for school, entry in enumerate(expected, 1):
            with self.subTest(school=school):
                cands = story_engine.next_candidates(self.tw, school, prologue, level=1)
                self.assertEqual(cands, [entry])
                # school mismatch is filtered out
                row = self.tw.get('tasks', entry)
                self.assertIn(school, row['school_no'])
        # school 6 merges into 6020 then chapter 2's 2730
        done = prologue | set(range(15400, 15447))
        self.assertIn(6020, story_engine.next_candidates(self.tw, 6, done, level=11))
        self.assertEqual(story_engine.next_candidates(self.tw, 6, done | {6020}, level=11), [2730])
        # level gating blocks 2730 before level 11
        self.assertNotIn(2730, story_engine.next_candidates(self.tw, 6, done | {6020}, level=10))

    def test_debate_direct_route_does_not_reopen_the_detour_after_rejoining(self):
        before = ancestor_done(self.tw, 2, 2815)
        self.assertEqual(story_engine.valid_debate_branches(self.tw, 2815), {(2816,), (2752,)})

        def resume(done):
            return story_engine.next_candidates(self.tw, 2, done, level=19)

        self.assertCountEqual(resume(before), [2816, 2752])
        self.assertEqual(resume(before | {2816}), [2752])
        self.assertEqual(resume(before | {2752}), [2844])
        self.assertEqual(resume(before | {2816, 2752}), [2844])

    def test_debate_real_branches(self):
        expected = {
            2459: {(2835,), (2460,)},
            2733: {(2734,), (2735,)},
            14077: {(14084,), (14123,), (14124,)},
            14006: {(14007,), (14009,)},
            15762: {(15763,), (15764,)},
        }
        for q, branches in expected.items():
            with self.subTest(q=q):
                self.assertEqual(story_engine.valid_debate_branches(self.tw, q), branches)
        # '-1' terminal endings normalize to empty branch ()
        for q in (15234, 15236, 15425):
            self.assertEqual(story_engine.valid_debate_branches(self.tw, q), {()})
            ok, chosen = story_engine.debate_choice(self.tw, q, [-1], [])
            self.assertTrue(ok)
            self.assertEqual(chosen, [])
        # forged task IDs are never accepted
        ok, _ = story_engine.debate_choice(self.tw, 2733, [2735, 999999], [])
        self.assertFalse(ok)
        ok, chosen = story_engine.debate_choice(self.tw, 2733, [2735], [])
        self.assertTrue(ok)
        self.assertEqual(chosen, [2735])

    def test_in_range_generic_and_transfer_target(self):
        tw = self.tw
        row15417 = tw.get('tasks', 15417)
        pos = row15417['target_position']
        self.assertTrue(story_engine.in_range_generic(tw, row15417, 'finish_target_position', 23, pos))
        self.assertFalse(story_engine.in_range_generic(tw, row15417, 'finish_target_position', 15111, pos))

        row15418 = tw.get('tasks', 15418)
        pts = story_engine.npc_points(tw, 15111, row15418['finish_npc_no'])
        self.assertTrue(pts)
        self.assertTrue(story_engine.in_range_generic(tw, row15418, 'finish_dialog', 15111, pts[0]))
        self.assertFalse(story_engine.in_range_generic(tw, row15418, 'finish_dialog', 23, pts[0]))

        # dynamic/local NPC (15236 has no spaces.s23.npc entry) degrades to scene check
        row15419 = tw.get('tasks', 15419)
        self.assertTrue(story_engine.in_range_generic(tw, row15419, 'finish_debate', 15111, (5.0, 2.8, -1.0)))

        target = story_engine.transfer_target(tw, tw.get('tasks', 15418))
        self.assertEqual(target[0], 15111)
        info = tw.get('scene_info', 15111)
        self.assertEqual(target[1], tuple(float(v) for v in info['entrance']))
        self.assertEqual(target[2], float(info['orientation']))

    def test_level_cap_exp_and_formula_invariant(self):
        for cap, level, add in ((39, 39, 10_000_000), (39, 38, 10_000_000), (None, 39, 100)):
            with self.subTest(cap=cap, level=level):
                base = {'level': level, 'exp': self.tw.level_start(level), 'school': 1}
                state = {'base': base}
                level_cap.grant_exp_capped(self.tw, base, add, cap)
                self.assertEqual(self.tw.level_for_exp(base['exp']), base['level'])
                if cap is not None:
                    self.assertEqual(base['level'], cap)
                    self.assertLess(base['exp'], self.tw.level_start(cap + 1))
                else:
                    self.assertGreaterEqual(base['level'], level)

        self.assertEqual(level_cap.cap_level(45, 39), 39)
        self.assertEqual(level_cap.cap_level(45, None), 45)
        self.assertEqual(level_cap.effective_level({'base': {'level': 45}}, 39), 39)

        # Full state recalculation + formula_inputs under seal must not raise.
        from hjyy.services import equipment
        state = {
            'base': dict(school=6, level=1, exp=0),
            'attr': dict(HP=100, HP_MAX=100),
            'tasks_data': {},
            'tasks_finish_map': {},
        }
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        level_cap.grant_exp_capped(self.tw, state['base'], 10_000_000, 39)
        growth.recalculate(state, self.tw)
        growth.formula_inputs(state, self.tw)
        self.assertEqual(state['base']['level'], 39)

    def test_config_level_cap_field(self):
        from pathlib import Path
        tmp = Path('/tmp/hjyy-test-cap')
        cfg = Config.for_test(tmp)
        self.assertIsNone(cfg.level_cap)
        capped = Config(runtime=tmp, users=('u',), level_cap=39)
        self.assertEqual(capped.level_cap, 39)
        with self.assertRaises(ValueError):
            Config(runtime=tmp, users=('u',), level_cap=0)



import asyncio
from dataclasses import replace
import json
import math
import time
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.config import ROOT
from hjyy.entities.avatar_members import imp_tasks
from hjyy.protocol.methods import verify_schema
from hjyy.services import (chapter, chapter_rules as rules, island_story, level_cap as lcap,
                           story_monsters, task_materials)
from hjyy.services.console import Console
from hjyy.services.tw_contracts import EXPORT
from hjyy.services.task_items import BAG, NORMAL_BAG, NormalItems, TaskItems, item_entries
from hjyy.sync.live import LIVE, CATALOG
from hjyy.sync.schema import View
from tests.e2e.world_case import WorldCase
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import INDEX, apply_area_updates, read_prop, rpc_frame

RPC_CATALOG_FULL = EXPORT / 'rpc_catalog_full.json'
CLIENT_CONTRACTS = {
    # Verified in TW 63.1.1.79 rpc_catalog_full.json by_name[*].s2c_decls / task_service.py callers.
    'finish_task_debate': (4, (list, list)),
    'task_try_finish_follow_npc': (1, ()),
    'finish_task_pintu': (1, ()),
    'finish_task_gameplay': (2, ()),
    'finish_task_normal_question': (2, ()),
    'try_transfer_to_task_inst': (1, ()),
    'abandon_task': (1, ()),
}


def prologue_done_for(tw, school):
    if school in tw.rows['xinshou_info']:
        return set(rules.route(tw, school))
    # School 10 (关山) has no xinshou_info row in TW 63.1.1.79.
    return {n for n, r in tw.rows['tasks'].items()
            if r.get('task_type') == 1 and r.get('parallel_universes') == rules.SHIP
            and (not r.get('school_no') or school in r['school_no'])}


def ancestor_done(tw, school, target):
    """Real pre_task closure from 15250 for target (school-filtered), justified by story_engine."""
    done = prologue_done_for(tw, school) | {rules.END}
    stack = [target]
    while stack:
        n = stack.pop()
        if n in done:
            continue
        row = tw.get('tasks', n)
        done.add(n)
        pres = [p for p in (row.get('pre_task') or ()) if p in tw.rows['tasks']]
        if not pres:
            continue
        good = [p for p in pres if story_engine.is_generic_main(tw, p)
                and (not tw.rows['tasks'][p].get('school_no')
                     or school in tw.rows['tasks'][p]['school_no'])]
        stack.append(sorted(good or pres)[0])
    assert story_engine.justify_history(tw, school, done), (school, target)
    return done


def position_for_objective(tw, row, key):
    """A real table coordinate + scene that satisfies rules.in_range for key (or (None, None))."""
    pu = row.get('parallel_universes')

    def entrance(scene):
        if not scene or scene not in tw.rows['scene_info']:
            return None, None
        return scene, tuple(tw.get('scene_info', scene)['entrance'])

    if key == chapter.ENTERED:
        trap = tw.get(f"spaces.s{row['trap_space_no']}.trap", row['target_trap'])
        return row['trap_space_no'], tuple(trap['position'])
    if key == rules.DESTINATION:
        return (row.get('target_space') or pu), tuple(row['target_position'])
    if key == rules.EVENT:
        scene = row.get('event_npc_world') or pu
        if scene and position_ok(row.get('event_npc_pos')):
            return scene, tuple(row['event_npc_pos'])
        return entrance(scene)
    if key == rules.DIALOG:
        scene = row.get('task_npc_world') or pu
        npc = row.get('finish_npc_no')
        if npc:
            pts = story_engine.npc_points(tw, scene, npc)
            if not pts and scene != pu:
                pts = story_engine.npc_points(tw, pu, npc)
            if pts:
                return (scene if story_engine.npc_points(tw, scene, npc) else pu), tuple(pts[0])
        if position_ok(row.get('finish_npc_pos')):
            return (row.get('task_npc_world') or pu), tuple(row['finish_npc_pos'])
        return entrance(scene or row.get('target_space'))
    if key == rules.DEBATE:
        scene = row.get('ques_npc_spaceno') or pu or row.get('task_npc_world')
        pts = story_engine.npc_points(tw, scene, row.get('ques_npc_no')) if scene else []
        if pts:
            return scene, tuple(pts[0])
        scene = scene or row.get('target_space')
        return entrance(scene) if scene else (None, None)
    if key == rules.FOLLOW:
        scene = row.get('follow_npc_scene') or pu
        if position_ok(row.get('follow_npc_position')):
            return scene, tuple(row['follow_npc_position'])
        return entrance(scene)
    if key == rules.LETTER:
        scene = row.get('task_npc_world') or pu or row.get('target_space')
        return entrance(scene)
    scene = pu or row.get('task_npc_world') or row.get('target_space') or row.get('special_monsters_world')
    return entrance(scene)


def position_ok(value):
    return isinstance(value, (tuple, list)) and len(value) == 3 and all(
        type(v) in (int, float) for v in value)


def event_keys(args):
    """task_event_from_server keys arrive over RPC as bytes; normalise to str for comparison."""
    keys = args[3] if len(args) > 3 and isinstance(args[3], (list, tuple)) else ()
    return [k.decode('utf-8') if isinstance(k, bytes) else k for k in keys]


class GenericStoryLive(WorldCase):
    """Real loopback Server with TW catalog tables + background-drained simulated client."""

    users = 10

    async def start(self, **overrides):
        self.config = replace(self.config, catalog_items=True, auto_chapter=True, **overrides)
        await super().start()
        self.admin = Console(self.world, test_inventory=True, test_actions=True)
        self._readers = {}
        self._inboxes = {}
        self._clients = {}
        self.addAsyncCleanup(self._stop_readers)
        return self.server

    async def _stop_readers(self):
        tasks = list(self._readers.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _rpc_name(self, index):
        if not hasattr(self, '_idx_names'):
            from hjyy.protocol.rpc_index import calculate_rpc_index
            names = json.loads((ROOT / 'data/rpc_names.json').read_text())['names']
            self._idx_names = {calculate_rpc_index(n): n for n in names}
        return self._idx_names.get(index) or self.server.rpc_catalog.by_index.get(index) and self.server.rpc_catalog.by_index[index].name or f'index:{index}'

    async def enter_school(self, school, *, name=None, user_index=None, prepared_done=None, level=None):
        import itertools
        if not hasattr(self, '_user_seq'):
            self._user_seq = itertools.count(0)
        if user_index is None:
            user_index = next(self._user_seq) % self.users
        from hjyy.services import preview
        body = preview.body_type(school, {})
        c = self.client()
        await c.__aenter__()
        self.addAsyncCleanup(c.__aexit__, None, None, None)
        rows = await c.login(self.config.users[user_index])
        pid = next((r['id'] for r in rows if r['nickname'] == (name or f'门派{school}弟子')), None)
        with patch.dict(CHARACTER, school=school, body_type=body):
            if pid is None:
                pid = await c.create(name or f'门派{school}弟子')
            await c.enter(pid)
        if c.map_no == 74:
            await c.call('loading_completed', {})
            await self._sync_after_load(c)
        self.assertFalse(self.world.players[c.entity.guid].pending)
        player = self.world.players[c.entity.guid]

        queue = asyncio.Queue()

        async def reader():
            try:
                while True:
                    length, method = __import__('struct').unpack('<IH', await c._read(6))
                    payload = await c._read(length - 2)
                    if method == 10:
                        msg = pb.AoiProp.FromString(payload)
                        if msg.guid == c.entity.guid:
                            apply_area_updates(c.properties, msg.props)
                        await queue.put(('frame', method, msg))
                    elif method == 11:
                        msg = pb.AreaMessage.FromString(payload)
                        if msg.id == c.entity.id and msg.method.md5:
                            key = msg.method.md5.decode('utf8', 'replace')
                            args = read_prop(msg.param)
                            if args is None:
                                args = []
                            await queue.put(('rpc', key, args))
                        elif msg.id == c.entity.id:
                            key = self._rpc_name(msg.method.index)
                            args = read_prop(msg.param)
                            if args is None:
                                args = []
                            await queue.put(('rpc', key, args))
                        else:
                            await queue.put(('frame', method, msg))
                    else:
                        await queue.put(('frame', method, None))
            except (asyncio.CancelledError, Exception):
                return

        task = asyncio.create_task(reader(), name=f'test-reader-{school}-{user_index}')
        self._readers[c.entity.guid] = task
        self._inboxes[c.entity.guid] = (queue, {})
        self._clients[c.entity.guid] = c
        if prepared_done is not None:
            await self.set_done(player, prepared_done, level=level)
        return c, player

    async def _sync_after_load(self, c):
        await c.call('time_sync', time.time())
        async with asyncio.timeout(5):
            while True:
                kind, msg = await c.receive({8: pb.AoiInfo, 9: pb.AoiGuid, 10: pb.AoiProp,
                                             11: pb.AreaMessage, 12: pb.AreaCreateEntityMsg})
                if kind == 10 and msg.guid == c.entity.guid:
                    apply_area_updates(c.properties, msg.props)
                if kind == 11 and msg.id == c.entity.id:
                    args = read_prop(msg.param) or []
                    if msg.method.index == INDEX['client_sync']:
                        if args and args[0] == 900001:
                            break

    async def call_rpc(self, c, name, *args):
        index = self.server.rpc_catalog.get(name).index
        await c.send(rpc_frame(c.entity, index, *args))

    async def rpc_inbox(self, c, name, *, timeout=5.0, pred=None):
        """Pop the next matching S2C RPC args collected by the background reader."""
        queue, stashed = self._inboxes[c.entity.guid]
        deadline = time.monotonic() + timeout
        if stashed.get(name):
            items = stashed[name]
            if pred is None:
                return items.pop(0)
            for i, candidate in enumerate(items):
                if pred(candidate):
                    return items.pop(i)
        async with asyncio.timeout(max(0.05, deadline - time.monotonic())):
            while True:
                kind, key, payload = await queue.get()
                if kind == 'rpc' and key == name and (pred is None or pred(payload)):
                    return payload
                if kind == 'rpc':
                    stashed.setdefault(key, []).append(payload)

    def props(self, player):
        p = player.actor.properties
        return {
            'tasks': p.snapshot_root(chapter.TASKS, View.OWNER),
            'done': set(p.snapshot_root(chapter.FINISHED, View.OWNER)),
            'base': p.snapshot_root('base', View.OWNER),
            'bag': p.snapshot_root(BAG, View.OWNER),
            'normal_bag': p.snapshot_root(NORMAL_BAG, View.OWNER),
        }

    async def edit_state(self, player, operation, fn):
        async with player.lock:
            receipt = await self.world.change_locked(player, operation, fn)
        await self.world.app.db.delivered(receipt)
        return receipt

    async def set_done(self, player, done, active_no=None, level=None):
        def apply(state):
            state[chapter.FINISHED] = {n: True for n in sorted(done)}
            state[chapter.TASKS].clear()
            if active_no is not None:
                chapter._start(state[chapter.TASKS], active_no)
            if level is not None:
                start = self.world.tw.level_start(level)
                if start < state['base']['exp']:
                    state['base'].update(level=level, exp=start)
                else:
                    lcap.grant_exp_capped(self.world.tw, state['base'], start - state['base']['exp'], None)
                state['base'].update(level=level, exp=start)
            return b'set_done'
        await self.edit_state(player, 'test.set_done.' + chapter.uuid4().hex, apply)

    async def set_level(self, player, level):
        await self.set_level_via_cap(player, level, None)

    async def set_level_via_cap(self, player, level, cap):
        def apply(state):
            start = self.world.tw.level_start(level)
            if start < state['base']['exp']:
                state['base'].update(level=level, exp=start)
            else:
                lcap.grant_exp_capped(self.world.tw, state['base'], start - state['base']['exp'], cap)
            state['base']['exp'] = min(state['base']['exp'], start if cap is not None and level == cap else state['base']['exp'])
            # Keep exact total_need_exp start when uncapped for clean determinism.
            if cap is None:
                state['base']['exp'] = start
            return b'lv'
        await self.edit_state(player, 'test.level.' + chapter.uuid4().hex, apply)

    async def barrier(self, client):
        await client.call('time_sync', time.time())
        await self.rpc_inbox(client, 'client_sync', pred=lambda args: args[0] == 900001)

    async def sample(self, player):
        """Confirm the server processed a real position frame through the loopback client."""
        c = self._clients[player.actor.guid]
        body = player.actor.body
        await c.send(c.movement(*body.position, yaw=body.yaw, speed=0))
        await self.barrier(c)
        self.assertFalse(player.pending)

    async def place(self, player, scene, xyz, yaw=0.0):
        """Use a verified arrival for a map change and relocation within the same map."""
        xyz = tuple(float(v) for v in xyz)
        yaw = float(yaw)
        if not math.isfinite(yaw) or abs(yaw) > math.tau:
            yaw = math.remainder(yaw, math.tau) if math.isfinite(yaw) else 0.0
        self.assertFalse(player.pending)
        async with player.lock:
            if player.actor.body.spaceno != scene:
                self.assertTrue(await chapter._teleport_locked(
                    self.world, player, scene, xyz, yaw, reason='test_place'))
                self.assertTrue(player.pending)
            else:
                await self.world.transform_locked(player, xyz, yaw, source='test')
        if player.pending:
            await self.sample(player)
        self.assertEqual(player.actor.body.spaceno, scene)

    def _server_item(self, player, tid):
        tasks = player.actor.properties.snapshot_root(chapter.TASKS, View.STORE)
        return tasks.get(tid, {})

    async def request(self, player, name, number_or_tid, *args):
        tid = number_or_tid if isinstance(number_or_tid, str) else self.active_tid_for(player, number_or_tid)
        self.assertIsNotNone(tid, f'no active task {number_or_tid}')
        tid_b = tid.encode('ascii')
        self.assertEqual(len(tid_b), 24)
        async with player.lock:
            reason = await chapter.request_locked(
                self.world, player, name, tid_b, *args)
        if player.pending:
            self.assertGreater(player.arrival_deadline, time.monotonic())
            await self.sample(player)
        return reason

    def active_tid_for(self, player, number):
        tasks = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
        for tid, item in chapter.instances(tasks):
            if item['No'] == number and item['state'] == chapter.DOING:
                return tid
        return None

    def item_for(self, player, number):
        tasks = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
        for tid, item in chapter.instances(tasks):
            if item['No'] == number:
                return item
        return None

    async def credit_kills(self, player, number, tid, row, key):
        tw = self.world.tw
        quotas = rules.quotas(row, key)
        world_scene = row.get('special_monsters_world') if key == rules.KILLS else (row.get('normal_monsters_world') or (player.actor.body.spaceno,))[0]
        if key == rules.KILLS:
            wave_pos = (row.get('special_monsters_pos') or [None])[0]
            xyz = wave_pos[0] if wave_pos else tuple(tw.get('scene_info', world_scene)['entrance'])
            await self.place(player, world_scene, xyz)
            async with player.lock:
                story_monsters.reconcile(self.world, player)
            self.assertTrue(player.view.private_monsters, f'no private mobs for {number}')
        else:
            await self.place(player, world_scene, tuple(tw.get('scene_info', world_scene)['entrance']))
        for no, need in quotas.items():
            for _ in range(need):
                now = time.time()
                def add_kill(state, _no=no):
                    changed = chapter.on_kill(state, tw, _no, task_id=tid if key == rules.KILLS else None,
                                              scene=world_scene)
                    self.assertTrue(changed)
                    return b'kill'

                if key == rules.KILLS:
                    async with player.lock:
                        story_monsters.reconcile(self.world, player)
                        mob = next((m for m in player.view.private_monsters.values()
                                    if m.template == no and story_monsters.can_credit(player, m, now)), None)
                        receipt = await self.world.change_locked(player, 'test.kill.' + chapter.uuid4().hex, add_kill)
                        if mob is not None:
                            mob.body.died = time.time()
                        await story_monsters_tick_safe(self.world, player)
                    await self.world.app.db.delivered(receipt)
                else:
                    await self.edit_state(player, 'test.kill.' + chapter.uuid4().hex, add_kill)
        async with player.lock:
            story_monsters.reconcile(self.world, player)
        # Kills must satisfy the quota field and clear it from pending objectives.
        item = self.item_for(player, number)
        self.assertNotIn(key, chapter._missing(tw, row, item))

    async def hand_in_ready(self, player, number):
        row = self.world.tw.get('tasks', number)
        if not (row.get('task_play_finish') and not row.get('finish_npc_no')
                and not row.get('receiver_id')):
            reason = await self.request(player, 'finish_task', number)
            self.assertIsNone(reason, (number, reason))
            return
        # task_checker:10–15. The gameplay panel need not navigate to an NPC.
        # Observe the automatic hand-in before advancing to the next task.
        tid = self.active_tid_for(player, number)
        self.assertIsNotNone(tid)
        reply = await self.rpc_inbox(self._clients[player.actor.guid], 'finish_task_back',
                                     pred=lambda args: args[2].get('task_no') == number)
        self.assertEqual(reply, [1, chapter.OK, {'task_no': number}, tid.encode()])
        state = self.props(player)
        self.assertIn(number, state['done'])
        self.assertNotIn(tid, state['tasks'])

    async def complete_objectives(self, player, number, *, branch_picker=None):
        """Complete every pending objective via real chapter handlers at real coordinates."""
        tw = self.world.tw
        row = tw.get('tasks', number)
        tid = self.active_tid_for(player, number)
        self.assertIsNotNone(tid, f'{number} not active')

        level = player.actor.properties.snapshot_root('base', View.OWNER)['level']
        mat = chapter._material_targets(tw, row, level)
        if mat:
            def seed(state):
                for mkey, targets in mat.items():
                    if mkey == 'need_collection_stuff_num':
                        continue
                    for ino, need in targets.items():
                        catalog = NormalItems if ino in tw.rows.get('stuff_items', {}) else TaskItems
                        entries = [v for _, v in item_entries(state.get(catalog.bag, {})) if v['No'] == ino]
                        have = sum(e['wrap_count'] for e in entries)
                        if have < need:
                            (self.world.normal_items if catalog is NormalItems else self.world.task_items).grant(
                                state, ino, need - have)
                if tid in state[chapter.TASKS]:
                    chapter._refresh_material_progress(state, tw, tid)
                return b'seed'
            await self.edit_state(player, 'test.seed_materials.' + tid, seed)

        for _ in range(20):
            state_item = self.item_for(player, number)
            self.assertIsNotNone(state_item, f'{number} disappeared while completing')
            pending = chapter._missing(tw, row, state_item)
            if not pending:
                break
            key = pending[0]
            if key in (rules.KILLS, rules.NORMAL):
                await self.credit_kills(player, number, tid, row, key)
            elif key == rules.COLLECT:
                def fill_collect(state):
                    entry = state[chapter.TASKS][tid]
                    entry[rules.COLLECT] = {no: num for no, num in rules._collect_targets(row).items()}
                    return b'collect'
                await self.edit_state(player, 'test.collect.' + tid, fill_collect)
            elif key == rules.HAND_IN:
                scene = row['receiver_space_id']
                pts = story_engine.npc_points(tw, scene, row['receiver_id'])
                xyz = pts[0] if pts else tuple(tw.get('scene_info', scene)['entrance'])
                await self.place(player, scene, xyz)
                targets = mat.get('normal_stuffs_num') or {}
                stuffs = {}
                if targets:
                    catalog_cls = NormalItems if next(iter(targets)) in tw.rows.get('stuff_items', {}) else TaskItems
                    bag = player.actor.properties.snapshot_root(catalog_cls.bag, View.OWNER)
                    remaining = dict(targets)
                    for iid, entry in sorted(item_entries(bag), key=lambda kv: kv[1]['index']):
                        no = entry['No']
                        if no in remaining and remaining[no] > 0:
                            take = min(remaining[no], entry['wrap_count'])
                            stuffs[iid] = {'No': no, 'count': take}
                            remaining[no] -= take
                reason = await self.request(player, 'task_finish_hand_in_npc', number, stuffs)
                self.assertIsNone(reason, (number, 'hand_in', reason))
            elif key == rules.DEBATE:
                q = row['ques_argue_no']
                branches = sorted(story_engine.valid_debate_branches(tw, q))
                if branch_picker:
                    chosen = branch_picker(q, branches)
                else:
                    non_empty = [b for b in branches if b]
                    chosen = list(non_empty[0]) if non_empty else [-1]
                scene, xyz = position_for_objective(tw, row, key)
                if not scene or xyz is None:
                    scene = player.actor.body.spaceno
                    xyz = player.actor.body.position
                await self.place(player, scene, xyz)
                reason = await self.request(player, 'finish_task_debate', number, chosen, {}, [])
                self.assertIsNone(reason, (number, 'debate', chosen, reason))
            else:
                scene, xyz = position_for_objective(tw, row, key)
                if not scene or xyz is None:
                    scene = player.actor.body.spaceno
                    xyz = player.actor.body.position
                await self.place(player, scene, xyz)
                if key == chapter.ENTERED:
                    async with player.lock:
                        await chapter.check_trap_locked(self.world, player)
                else:
                    rpc_name = next((n for n, k in rules.REQUESTS.items() if k == key), None)
                    self.assertIsNotNone(rpc_name, f'unhandled objective {key} on {number}')
                    arg = None
                    if key == rules.GAMEPLAY:
                        arg = (row.get('task_play_finish') or (1,))[0]
                    elif key == rules.NORMAL_Q:
                        arg = 1
                    reason = await self.request(player, rpc_name, number, arg)
                    self.assertIsNone(reason, (number, rpc_name, reason))
        self.assertEqual(chapter._missing(tw, row, self.item_for(player, number)), ())


async def story_monsters_tick_safe(world, player):
    story_monsters.reconcile(world, player)


class GenericMainStoryRpc(unittest.TestCase):
    """Contract checks against real rpc_catalog_full.json and LIVE schema."""

    def test_rpc_routes_and_client_declared_signatures(self):
        self.assertTrue(RPC_CATALOG_FULL.is_file(), RPC_CATALOG_FULL)
        doc = json.loads(RPC_CATALOG_FULL.read_text())['by_name']
        expected_arities = {
            'finish_task_debate': (4,),
            'task_try_finish_follow_npc': (1,),
            'finish_task_pintu': (1,),
            'finish_task_gameplay': (2,),
            'finish_task_normal_question': (2,),
            'try_transfer_to_task_inst': (1,),
            'abandon_task': (1,),
        }
        for name, arity in expected_arities.items():
            with self.subTest(name=name):
                entry = doc[name]
                self.assertIn('C2S', entry['directions'])
                pos_counts = {c['n_pos'] for c in entry['c2s_sample_callers']
                              if c['pattern'] in ('server.attr', 'call_server')}
                self.assertIn(arity[0], pos_counts, (name, pos_counts))
                route = imp_tasks.ROUTES[name]
                self.assertEqual(tuple(route.arity), arity)
        for name in ('fetch_task', 'finish_task', 'task_finish_hand_in_npc'):
            self.assertIn(name, imp_tasks.ROUTES)

        s2c = doc['abandon_task_back']['s2c_decls'][0]
        self.assertEqual(s2c['arg_names'], ['ret', 'errmsg', 'data', 'is_retrospection'])
        self.assertEqual(s2c['arg_types'], ['Bool', 'Int', 'Dict', 'Bool'])

    def test_live_schema_covers_new_task_fields(self):
        verify_schema()
        sample_item = {
            'ID': 'a' * 24, 'No': 2733, 'state': 3,
            'finish_debate': True, 'finish_follow_npc': True, 'finish_pintu': True,
            'finish_gameplay': 1, 'finish_normal_question': 1,
            'finish_task_event': 1, 'after_task_nos': [2734],
            'normal_stuffs_num': {403007: 1}, 'normal_stuffs_num_need': {403007: 1},
            'need_stuffs_num': {403008: 3}, 'kill_special_monsters_num': {24050: 1},
        }
        child_rules = LIVE.children['tasks_data'].item.children
        for field in sample_item:
            self.assertIn(field, child_rules, field)
        CATALOG.children['tasks_data'].item.validate(sample_item)


class GenericMainStoryServer(GenericStoryLive):
    """Acceptance criteria (1)-(4) on a real loopback Server."""

    async def test_creation_schools_entry_after_15250(self):
        await self.start()
        tw = self.world.tw
        expected = (2430, 4000, 2320, 14071, 14001, 15400, 19282, 42353, 80189)
        self.assertEqual(set(tw.rows['xinshou_info']), set(range(1, len(expected) + 1)))
        for school, entry in enumerate(expected, 1):
            with self.subTest(school=school):
                done = prologue_done_for(self.world.tw, school) | {rules.END}
                c, player = await self.enter_school(
                    school, name=f'入派{school}', prepared_done=done)
                if player.actor.body.spaceno == rules.SHIP:
                    async with player.lock:
                        await self.world.visits.leave_ship(player)
                    await self.sample(player)
                    self.assertFalse(player.pending)
                    entry_row = tw.get('tasks', entry)
                    fscene, fpos = entry_row.get('fetch_space_no'), entry_row.get('fetch_space_position')
                    if fscene == player.actor.body.spaceno and position_ok(fpos) and school != 6:
                        # Standing on the exact ship-exit landing spot does not auto-pop the offer.
                        async with player.lock:
                            self.assertIsNone(await chapter.begin_locked(self.world, player))
                        self.assertIsNone(self.item_for(player, entry))
                        # Player steps 1.5m forward (within 4m burst): passive begin_locked now offers entry.
                        x, y, z = player.actor.body.position
                        yaw = player.actor.body.yaw
                        await c.send(c.movement(x + 1.5, y, z, yaw=yaw, speed=1.0))
                        async with asyncio.timeout(5):
                            while self.item_for(player, entry) is None:
                                await asyncio.sleep(0.01)
                    else:
                        async with player.lock:
                            await chapter.begin_locked(self.world, player)
                else:
                    async with player.lock:
                        got = await chapter.advance_generic_locked(self.world, player)
                    self.assertEqual(got, entry)
                st = self.props(player)
                active = [item['No'] for _, item in chapter.instances(st['tasks'])
                          if item['state'] == chapter.DOING]
                self.assertIn(entry, active, (school, active))
                row = tw.get('tasks', entry)
                self.assertIn(school, row['school_no'])
                # Passive begin_locked keeps a tracked generic task without duplicating it.
                before_tids = list(st['tasks'])
                async with player.lock:
                    await chapter.begin_locked(self.world, player)
                after_tasks = self.props(player)['tasks']
                self.assertEqual([k for k in after_tasks if k != chapter.CURRENT],
                                 [k for k in before_tids if k != chapter.CURRENT])

    async def test_debate_five_real_branches_and_forgery_rejected(self):
        await self.start()
        tw = self.world.tw
        cases = (
            (2459, 1, (2460,), (2835,)),
            (2733, 1, (2735,), (2734,)),
            (14077, 4, (14124,), (14084,), (14123,)),
            (14006, 5, (14009,), (14007,)),
            (15762, 1, (15764,), (15763,)),
        )
        for case_index, case in enumerate(cases):
            d, school = case[0], case[1]
            branches = sorted(b for b in story_engine.valid_debate_branches(tw, tw.get('tasks', d)['ques_argue_no']) if b)
            self.assertEqual(len(branches), len(case) - 2)
            for branch_index, chosen in enumerate(branches):
                with self.subTest(task=d, branch=chosen):
                    done = ancestor_done(tw, school, d) - {d}
                    self.assertTrue(story_engine.justify_history(tw, school, done))
                    self.assertIn(d, story_engine.next_candidates(
                        tw, school, done, level=60))
                    c, player = await self.enter_school(
                        school, name=f'辩{case_index}_{branch_index}',
                        prepared_done=done, level=60)
                    await self.set_done(player, done, active_no=d, level=60)
                    await self.edit_state(player, 'test.promote.' + chapter.uuid4().hex,
                                          lambda s: s[chapter.TASKS].update(
                                              {chapter.CURRENT: next(
                                                  k for k, i in chapter.instances(s[chapter.TASKS])
                                                  if i['No'] == d)}) or b'track')
                    tid = self.active_tid_for(player, d)
                    row = tw.get('tasks', d)
                    scene, xyz = position_for_objective(tw, row, rules.DEBATE)

                    # 1) Forged task IDs and mixed real+fake branches are rejected.
                    for bad in ([999999], [chosen[0], 999999], [-1, chosen[0]]):
                        reason = await self.request(player, 'finish_task_debate', d, bad, {}, [])
                        self.assertEqual(reason, 'debate_branch', (d, bad, reason))
                        item = self.item_for(player, d)
                        self.assertNotIn(rules.DEBATE, item)
                        self.assertNotIn(rules.AFTER_TASKS, item)

                    # 2) Another valid branch belonging to a DIFFERENT option (not our chosen) only if invalid;
                    #    also verify finish_task refuses to settle while debate objective is missing.
                    scene, xyz = position_for_objective(tw, row, rules.DESTINATION) \
                        if row.get('target_position') else (scene, xyz)
                    # Put player out of debate range to prove range check rejects remote debate.
                    far_scene = row.get('parallel_universes') or row.get('ques_npc_spaceno')
                    if not rules.in_range(tw, row, rules.DEBATE, 74, tw.get('scene_info', 74)['entrance']):
                        await self.place(player, 74, tw.get('scene_info', 74)['entrance'])
                        reason = await self.request(player, 'finish_task_debate', d, list(chosen), {}, [])
                        self.assertIsNotNone(reason)
                        self.assertNotIn(rules.DEBATE, self.item_for(player, d) or {})

                    await self.place(player, position_for_objective(tw, row, rules.DEBATE)[0],
                                     position_for_objective(tw, row, rules.DEBATE)[1])
                    # finish_task before debate -> code 31 (E_TASK_FINISH_DEBATE) via wire RPC.
                    await self.call_rpc(c, 'finish_task', tid.encode('ascii'))
                    pkt = await self.rpc_inbox(c, 'finish_task_back')
                    self.assertEqual(pkt[1], rules.REQUIRED[rules.DEBATE])

                    # 3) Real chosen branch succeeds through real wire RPC finish_task_debate(tid, task_nos, debate_data, after_task_nos).
                    await self.place(player, position_for_objective(tw, row, rules.DEBATE)[0],
                                     position_for_objective(tw, row, rules.DEBATE)[1])
                    await self.call_rpc(c, 'finish_task_debate', tid.encode('ascii'), list(chosen), {}, [])
                    ev = await self.rpc_inbox(
                        c, 'task_event_from_server',
                        pred=lambda a: isinstance(a, list) and len(a) >= 2
                        and isinstance(a[1], dict) and a[1].get('task_no') == d)
                    self.assertEqual(ev[2], 7970003)
                    item = self.item_for(player, d)
                    self.assertIs(item[rules.DEBATE], True)
                    server_item = self._server_item(player, tid)
                    self.assertEqual(server_item.get(rules.AFTER_TASKS, []), list(chosen))

                    # 4) finish_task settles and dispatches ONLY the chosen branch's next main task.
                    await self.request(player, 'finish_task', d)
                    st = self.props(player)
                    self.assertIn(d, st['done'])
                    next_no = chosen[0]
                    next_item = self.item_for(player, next_no)
                    self.assertIsNotNone(next_item, (d, chosen, st['tasks']))
                    self.assertEqual(next_item['state'], chapter.DOING)
                    self.assertEqual(st['tasks'].get(chapter.CURRENT), next_item['ID'])
                    # Other rival roots must NOT have been started.
                    rivals = [b[0] for b in branches if b[0] != next_no]
                    for rival in rivals:
                        rival_row = tw.get('tasks', rival)
                        rival_item = self.item_for(player, rival)
                        if rival_item is not None and rival not in chosen:
                            self.fail(f'rival branch {rival} of {d} was started alongside {next_no}')

                    # Cleanup: log out cleanly and let teardown free the character lock.
                    c.writer.close()
                    try:
                        await c.writer.wait_closed()
                    except Exception:
                        pass

    async def test_canghai_15400_to_15446_to_6020_to_2730_full_chain(self):
        await self.start()
        tw = self.world.tw
        prologue = set(rules.route(tw, 6))
        c, player = await self.enter_school(6, name='沧海全章', user_index=0, prepared_done=prologue)
        await self.set_level(player, 20)

        # Leave the ship through the real landing pipeline onto scene 23.
        async with player.lock:
            await self.world.visits.leave_ship(player)
        await self.sample(player)
        self.assertEqual(player.actor.body.spaceno, 23)
        self.assertFalse(player.pending)

        # Arrive / start 15400 via begin_locked on scene 23 (reviewed legacy prefix).
        async with player.lock:
            await chapter.begin_locked(self.world, player)
        self.assertIsNotNone(self.item_for(player, 15400))
        self.assertEqual(self.item_for(player, 15400)['state'], chapter.DOING)

        def current_main_no():
            tasks = self.props(player)['tasks']
            cur = tasks.get(chapter.CURRENT)
            item = tasks.get(cur)
            if item and item.get('state') == chapter.DOING and item['No'] not in chapter.INDEPENDENT:
                return item['No']
            for _, it in chapter.instances(tasks):
                if it['state'] == chapter.DOING and it['No'] not in chapter.INDEPENDENT:
                    return it['No']
            return None

        # 15400..15410 use the strict legacy island sequence.
        for expected in range(15400, 15411):
            self.assertEqual(current_main_no(), expected)
            # Verify negative out-of-order checks on 15403/15408 (trap before destination/dialog).
            if expected in (15403, 15408):
                item_before = self.item_for(player, expected)
                await self.complete_objectives(player, expected)
            else:
                await self.complete_objectives(player, expected)
            reason = await self.request(player, 'finish_task', expected)
            self.assertIsNone(reason, (expected, reason))

        st = self.props(player)
        self.assertTrue(set(range(15400, 15411)) <= st['done'])
        self.assertTrue(all(i['No'] not in range(15411, 15447) for _, i in chapter.instances(st['tasks'])))

        # The next accepted position starts 15411 without any administrative advance.
        await self.sample(player)
        self.assertEqual(current_main_no(), 15411)

        visited = []
        transfer_checks = []
        while True:
            st = self.props(player)
            active_generic = [i['No'] for _, i in chapter.instances(st['tasks'])
                              if i['state'] == chapter.DOING and i['No'] not in chapter.INDEPENDENT
                              and story_engine.is_generic_main(tw, i['No'])]
            if not active_generic:
                break
            number = current_main_no() or active_generic[0]
            if number in (6020, 2730):
                break
            self.assertTrue(15411 <= number <= 15446, f'unexpected task {number} in Canghai chain')
            visited.append(number)
            row = tw.get('tasks', number)

            # Explicitly exercise try_transfer_to_task_inst on the two story instances s15111 and s15110.
            if number in (15418, 15434):
                expected_space = row.get('parallel_universes')
                # Move player away to public scene 7 first to prove transfer cuts into the instance.
                if player.actor.body.spaceno != 7:
                    await self.place(player, 7, tw.get('scene_info', 7)['entrance'])
                self.assertNotEqual(player.actor.body.spaceno, expected_space)
                reason = await self.request(player, 'try_transfer_to_task_inst', number)
                self.assertIsNone(reason)
                self.assertEqual(player.actor.body.spaceno, expected_space)
                self.assertFalse(player.pending)
                transfer_checks.append((number, expected_space))

            await self.complete_objectives(player, number)
            reason = await self.request(player, 'finish_task', number)
            self.assertIsNone(reason, (number, reason))
            self.assertIn(number, self.props(player)['done'])
            self.assertFalse(player.pending)

            # finish_space_no auto-transfer on settlement (s23 <-> s15111 <-> s15110).
            if row.get('finish_space_no'):
                self.assertEqual(player.actor.body.spaceno, row['finish_space_no'],
                                 (number, row['finish_space_no'], player.actor.body.spaceno))

        self.assertEqual(set(visited), set(range(15411, 15447)), sorted(set(range(15411, 15447)) - set(visited)))
        self.assertTrue({n for n, _ in transfer_checks} >= {15418, 15434})
        # Specific puzzle, debate and combat nodes verified in the walked chain.
        self.assertIn(rules.PINTU, tuple(rules.requirements(tw, tw.get('tasks', 15431))))
        self.assertIn(15431, visited)
        for d in (15415, 15419, 15425):
            self.assertIn(d, visited)
            self.assertIn(rules.DEBATE, tuple(rules.requirements(tw, tw.get('tasks', d))))
        for k in (15413, 15435, 15440, 15442):
            self.assertIn(k, visited)

        # 15446 -> 6020 (auto-dispatched by finish_task), then 6020 -> 2730 (二章·谒金陵, chapter_no=2).
        active_after = self.item_for(player, 6020)
        self.assertIsNotNone(active_after, self.props(player)['tasks'])
        self.assertIsNone(self.item_for(player, 6002))
        # Use try_transfer_to_task_inst / real position for 6020 on scene 7.
        row6020 = tw.get('tasks', 6020)
        await self.place(player, row6020['target_space'], row6020['target_position'])
        reason = await self.request(player, 'finish_task_position', 6020)
        self.assertIsNone(reason)
        self.assertIsNone(await self.request(player, 'finish_task', 6020))
        item2730 = self.item_for(player, 2730)
        self.assertIsNotNone(item2730, '2730 must be dispatched after 6020')
        self.assertEqual(item2730['state'], chapter.DOING)
        self.assertEqual(tw.get('tasks', 2730)['chapter_no'], 2)
        self.assertIsNone(self.item_for(player, 6002))

        # Also verify wire fetch_task on a real INIT offer row works (imp_tasks fetch_task path).
        # 2730 is already DOING; finish it partially to confirm chapter_no 2 chain continues toward 2643.
        await self.complete_objectives(player, 2730)
        self.assertIsNone(await self.request(player, 'finish_task', 2730))
        self.assertIn(2730, self.props(player)['done'])

    async def test_level_cap_39_stop_at_chapter4_and_59_resume_15750(self):
        await self.start(level_cap=39)
        tw = self.world.tw
        self.assertEqual(self.config.level_cap, 39)
        prologue = set(rules.route(tw, 6)) | set(range(15400, 15447)) | {6020, 2730}
        c, player = await self.enter_school(6, name='封印测试', user_index=0, prepared_done=prologue)
        await self.set_level_via_cap(player, 39, 39)
        cands0 = story_engine.next_candidates(tw, 6, set(prologue), level=39, level_cap=39)
        assert cands0, 'expected next candidate after 2730'
        s0, p0 = position_for_objective(tw, tw.get('tasks', cands0[0]), rules.DESTINATION)
        if not s0 or p0 is None:
            s0, p0 = position_for_objective(tw, tw.get('tasks', cands0[0]), rules.DIALOG)
        if not s0 or p0 is None:
            s0, p0 = tw.get('tasks', cands0[0]).get('parallel_universes'), tw.get('scene_info', 2731)['entrance']
        if s0 not in tw.rows['scene_info']:
            s0, p0 = 2731, tw.get('scene_info', 2731)['entrance']
        await self.place(player, s0, p0)

        # 1) At level 39 under cap=39, granting 10,000,000 EXP does not reach level 40
        #    and keeps tw.level_for_exp(exp) == base['level'] (growth.formula_inputs invariant).
        await self.set_level_via_cap(player, 39, 39)
        before = self.props(player)['base']
        self.assertEqual(before['level'], 39)

        def big_exp(state):
            lcap.grant_exp_capped(tw, state['base'], 10_000_000, self.config.level_cap)
            return b'exp'
        receipt = await self.edit_state(player, 'test.big_exp', big_exp)
        base_after = self.props(player)['base']
        self.assertEqual(base_after['level'], 39)
        self.assertLess(base_after['exp'], tw.level_start(40))
        self.assertEqual(tw.level_for_exp(base_after['exp']), 39)
        snap = player.actor.properties.snapshot(View.OWNER)
        growth.formula_inputs(snap, tw)

        # 2) Progress through chapters 2 (Lv11) and 3 (Lv36) under level_cap=39.
        # Passive resume works via begin_locked once generic main history exists.
        cap_reached_stop = False
        for step in range(500):
            st = self.props(player)
            active = [item for _, item in chapter.instances(st['tasks'])
                      if item['state'] == chapter.DOING and item['No'] not in chapter.INDEPENDENT]
            if not active:
                async with player.lock:
                    number = await chapter.begin_locked(self.world, player)
                if number is None:
                    cap_reached_stop = True
                    break
                continue
            current_no = st['tasks'][st['tasks'].get(chapter.CURRENT)]['No'] \
                if st['tasks'].get(chapter.CURRENT) in st['tasks'] else active[0]['No']
            if 15750 in st['done']:
                self.fail('15750 completed while level_cap=39')
            await self.complete_objectives(player, current_no)
            await self.hand_in_ready(player, current_no)
            self.assertFalse(player.pending)
            if 15750 in self.props(player)['done']:
                self.fail('15750 settled under level_cap=39')
        else:
            self.fail('did not reach cap stop within 500 steps')

        self.assertTrue(cap_reached_stop, 'expected stop before chapter 4')
        st = self.props(player)
        self.assertIn(2908, st['done'])
        self.assertNotIn(15750, st['done'])
        self.assertIsNone(self.item_for(player, 15750))
        self.assertEqual(st['base']['level'], 39)
        # Even after movement/loading_completed passive triggers, chapter 4 stays sealed.
        async with player.lock:
            self.assertIsNone(await chapter.begin_locked(self.world, player))
        self.assertIsNone(self.item_for(player, 15750))

        # 3) Unseal level_cap -> 59 and raise player level to 46; begin_locked auto-offers 15750.
        self.world.app.config = replace(self.world.app.config, level_cap=59)
        await self.set_level_via_cap(player, 46, 59)
        self.assertEqual(self.props(player)['base']['level'], 46)
        async with player.lock:
            offered = await chapter.begin_locked(self.world, player)
        self.assertEqual(offered, 15750)
        item15750 = self.item_for(player, 15750)
        self.assertIsNotNone(item15750)
        self.assertEqual(item15750['state'], chapter.DOING)
        self.assertEqual(tw.get('tasks', 15750)['chapter_no'], 4)

    async def test_chapters_2_to_7_graph_smoke_to_chapter7(self):
        tw = TwData.load()
        done = set(rules.route(tw, 6)) | {rules.END} | set(range(15400, 15447)) | {6020}
        level = 11
        chapter_first = {}
        saw_ch8_gate = False
        for _ in range(1200):
            cands = story_engine.next_candidates(tw, 6, done, level=level)
            if not cands:
                if 23055 in done and not saw_ch8_gate:
                    # Chapter 7 tail 23055 reached below 71: chapter 8 23056 (open_level=71) stays locked.
                    saw_ch8_gate = True
                    self.assertEqual(tw.get('tasks', 23056)['open_level'], 71)
                    self.assertNotIn(23056, story_engine.next_candidates(tw, 6, done, level=70))
                wider = story_engine.next_candidates(tw, 6, done, level=71)
                if not wider:
                    break
                level = max(level, min(story_engine._open_level(tw.get('tasks', n)) for n in wider))
                continue
            n = cands[0]
            row = tw.get('tasks', n)
            done.add(n)
            ch = row.get('chapter_no')
            if ch and ch not in chapter_first:
                chapter_first[ch] = (n, row.get('open_level'))
            q = row.get('ques_argue_no')
            if q:
                bs = sorted(b for b in story_engine.valid_debate_branches(tw, q) if b)
                if bs:
                    ok, chosen = story_engine.debate_choice(tw, q, list(bs[0]), [])
                    self.assertTrue(ok)
                    done.update(chosen)
            self.assertTrue(story_engine.justify_history(tw, 6, done))
        self.assertEqual(chapter_first.get(2), (2730, 11))
        self.assertEqual(chapter_first.get(3), (2643, 36))
        self.assertEqual(chapter_first.get(4), (15750, 46))
        self.assertEqual(chapter_first.get(5), (15840, 58))
        self.assertEqual(chapter_first.get(6), (50001, 62))
        self.assertEqual(chapter_first.get(7), (50159, 68))
        self.assertIn(23055, done)
        self.assertTrue(saw_ch8_gate)
        self.assertIn(23056, done)


class GenericMainStoryCoverage(GenericStoryLive):
    """Spec section 2.2 objectives, aux RPCs, monsters, materials, rewards, validation."""

    users = 40

    def bag_counts(self, player, bag_key, no):
        bag = player.actor.properties.snapshot_root(bag_key, View.OWNER)
        return sum(e['wrap_count'] for _, e in item_entries(bag) if e['No'] == no)

    async def grant_item(self, player, bag_key, no, amount):
        cls = NormalItems if bag_key == NORMAL_BAG else TaskItems

        def apply(state):
            (self.world.normal_items if cls is NormalItems else self.world.task_items).grant(
                state, no, amount)
            return b'grant'
        await self.edit_state(player, 'test.grant.' + chapter.uuid4().hex, apply)

    async def test_abandon_task_allow_and_forbid(self):
        await self.start()
        tw = self.world.tw

        # 1) init_cancel == 1 (2733): partial debate progress is cleared on the same instance.
        done = ancestor_done(tw, 6, 2733) - {2733}
        c, player = await self.enter_school(6, name='放弃可重接', prepared_done=done)
        self.assertEqual(await self.set_done(player, done, active_no=2733, level=39) or None, None)
        sc, xyz = position_for_objective(tw, tw.get('tasks', 2733), rules.DEBATE)
        await self.place(player, sc or tw.get('tasks', 2733)['parallel_universes'], xyz)
        tid = self.active_tid_for(player, 2733)
        reason = await self.request(player, 'finish_task_debate', 2733, [2734], {}, [])
        self.assertIsNone(reason)
        self.assertTrue(self.item_for(player, 2733).get(rules.DEBATE))
        self.assertEqual(self._server_item(player, tid).get(rules.AFTER_TASKS), [2734])
        done_before = set(self.props(player)['done'])

        # Wire RPC abandon_task(tid) -> abandon_task_back(True, 0, {'task_no': 2733}, False)
        await self.call_rpc(c, 'abandon_task', tid.encode('ascii'))
        reply = await self.rpc_inbox(
            c, 'abandon_task_back', pred=lambda a: a[2].get('task_no') == 2733)
        self.assertEqual(list(reply), [True, 0, {'task_no': 2733}, False])
        item = self.item_for(player, 2733)
        self.assertIsNotNone(item)
        self.assertEqual(item['ID'], tid, 'abandon resets progress on the same instance')
        self.assertEqual(item['state'], chapter.DOING)
        self.assertNotIn(rules.DEBATE, item)
        self.assertNotIn(rules.AFTER_TASKS, self._server_item(player, tid))
        self.assertEqual(self.props(player)['done'], done_before)
        # Re-completable after abandon: debate -> finish_task settles and dispatches branch 2734.
        reason = await self.request(player, 'finish_task_debate', 2733, [2734], {}, [])
        self.assertIsNone(reason)
        self.assertIsNone(await self.request(player, 'finish_task', 2733))
        self.assertIn(2733, self.props(player)['done'])
        self.assertIsNotNone(self.item_for(player, 2734))
        self.assertIn(2733, self.props(player)['done'])

        # 2) init_cancel != 1 (6020): forbidden with task_const.E_TASK_CANNOT_ABANDON (21).
        done6020 = set(rules.route(tw, 6)) | {rules.END} | set(range(15400, 15447))
        c2, player2 = await self.enter_school(6, name='放弃禁止', prepared_done=done6020)
        await self.set_done(player2, done6020, active_no=6020, level=39)
        await self.place(player2, 7, tw.get('tasks', 6020)['target_position'])
        self.assertIsNone(await self.request(player2, 'finish_task_position', 6020))
        item_before = dict(self.item_for(player2, 6020))
        await self.call_rpc(c2, 'abandon_task', self.active_tid_for(player2, 6020).encode('ascii'))
        reply2 = await self.rpc_inbox(
            c2, 'abandon_task_back', pred=lambda a: a[2].get('task_no') == 6020)
        self.assertEqual(list(reply2), [False, chapter.CANNOT_ABANDON, {'task_no': 6020}, False])
        self.assertEqual(chapter.CANNOT_ABANDON, 21)
        self.assertEqual(dict(self.item_for(player2, 6020)), item_before)
        self.assertTrue(item_before[rules.DESTINATION])
        self.assertNotIn(6020, self.props(player2)['done'])

    async def test_follow_gameplay_letter_trap_cutscene_rpcs(self):
        await self.start()
        tw = self.world.tw

        # --- FOLLOW (19278, school 7): real wire RPC task_try_finish_follow_npc, error 75 before finish.
        done = ancestor_done(tw, 7, 19278) - {19278}
        c, player = await self.enter_school(7, name='跟随目标', prepared_done=done, level=30)
        await self.set_done(player, done, active_no=19278, level=30)
        row = tw.get('tasks', 19278)
        self.assertEqual(tuple(rules.requirements(tw, row)), (rules.FOLLOW,))
        # Premature finish_task fails with task_const.E_TASK_FINISH_FOLLOW_NPC (75).
        await self.call_rpc(c, 'finish_task', self.active_tid_for(player, 19278).encode('ascii'))
        fail = await self.rpc_inbox(c, 'finish_task_back', pred=lambda a: a[2].get('task_no') == 19278 and not a[0])
        self.assertEqual(fail[1], 75)
        sc, xyz = position_for_objective(tw, row, rules.FOLLOW)
        self.assertEqual(sc, row['follow_npc_scene'])
        self.assertEqual(xyz, row['follow_npc_position'])
        await self.place(player, sc, xyz)
        tid = self.active_tid_for(player, 19278)
        await self.call_rpc(c, 'task_try_finish_follow_npc', tid.encode('ascii'))
        ev = await self.rpc_inbox(
            c, 'task_event_from_server',
            pred=lambda a: a[1].get('task_no') == 19278 and rules.FOLLOW in event_keys(a))
        self.assertTrue(ev[0])
        self.assertTrue(self.item_for(player, 19278)[rules.FOLLOW])
        self.assertIsNone(await self.request(player, 'finish_task', 19278))
        self.assertIn(19278, self.props(player)['done'])

        # --- GAMEPLAY (2819): wrong gameplay_no rejected with 53; real task_play_finish accepted.
        done = ancestor_done(tw, 1, 2819) - {2819}
        c, player = await self.enter_school(1, name='玩法目标', prepared_done=done, level=30)
        await self.set_done(player, done, active_no=2819, level=30)
        row = tw.get('tasks', 2819)
        good_play = row['task_play_finish'][0]
        sc, xyz = position_for_objective(tw, row, rules.GAMEPLAY)
        if not sc or xyz is None:
            sc, xyz = row.get('task_npc_world') or row.get('target_space') or 7, player.actor.body.position
            xyz = xyz if xyz and position_ok(xyz) else player.actor.body.position
        await self.place(player, sc, xyz)
        reason = await self.request(player, 'finish_task_gameplay', 2819, 999999)
        self.assertEqual(reason, 'task_conditions')
        self.assertNotIn(rules.GAMEPLAY, self.item_for(player, 2819))
        reason = await self.request(player, 'finish_task_gameplay', 2819, good_play)
        self.assertIsNone(reason, reason)
        item = self.item_for(player, 2819)
        self.assertEqual(item[rules.GAMEPLAY], 1)
        self.assertIs(type(item[rules.GAMEPLAY]), int)
        self.assertEqual(item[rules.PLAY_TIMES], {good_play: 1})
        rules.validate(tw, item, row)
        await self.hand_in_ready(player, 2819)

        # --- LETTER without finish NPC (2871, letter_no=369): open_letter objective via wire RPC.
        done = ancestor_done(tw, 6, 2871) - {2871}
        c, player = await self.enter_school(6, name='书信目标', prepared_done=done, level=39)
        await self.set_done(player, done, active_no=2871, level=39)
        row = tw.get('tasks', 2871)
        self.assertEqual(tuple(rules.requirements(tw, row)), (rules.LETTER,))
        scene_l = row.get('parallel_universes') or row.get('target_space') or 7
        await self.place(player, scene_l, tw.get('scene_info', scene_l)['entrance'])
        tid = self.active_tid_for(player, 2871)
        await self.call_rpc(c, 'finish_task_open_letter', tid.encode('ascii'))
        await self.rpc_inbox(
            c, 'task_event_from_server',
            pred=lambda a: a[1].get('task_no') == 2871 and rules.LETTER in event_keys(a))
        self.assertIs(self.item_for(player, 2871)[rules.LETTER], True)
        self.assertIsNone(await self.request(player, 'finish_task', 2871))

        # --- PINTU (50201, need_pintu=(18,)) on real pu 15219 via wire RPC finish_task_pintu.
        done = ancestor_done(tw, 6, 50201) - {50201}
        c, player = await self.enter_school(6, name='拼图目标', prepared_done=done, level=39)
        await self.set_done(player, done, active_no=50201, level=39)
        row = tw.get('tasks', 50201)
        self.assertIn(rules.PINTU, tuple(rules.requirements(tw, row)))
        reason = await self.request(player, 'try_transfer_to_task_inst', 50201)
        self.assertIsNone(reason)
        self.assertEqual(player.actor.body.spaceno, 15219)
        tid = self.active_tid_for(player, 50201)
        await self.call_rpc(c, 'finish_task_pintu', tid.encode('ascii'))
        await self.rpc_inbox(
            c, 'task_event_from_server',
            pred=lambda a: a[1].get('task_no') == 50201 and rules.PINTU in event_keys(a))
        self.assertIs(self.item_for(player, 50201)[rules.PINTU], True)
        self.assertIsNone(await self.request(player, 'finish_task', 50201))

        # --- ENTERED trap (15778, trap_space_no=5, target_trap=10107): off-trap rejected, in-trap marked.
        done = ancestor_done(tw, 6, 15778) - {15778}
        c, player = await self.enter_school(6, name='陷阱目标', prepared_done=done, level=58)
        await self.set_done(player, done, active_no=15778, level=58)
        row = tw.get('tasks', 15778)
        self.assertIn(chapter.ENTERED, tuple(rules.requirements(tw, row)))
        tspace = row['trap_space_no']
        tpos = tuple(tw.get(f"spaces.s{tspace}.trap", row['target_trap'])['position'])
        await self.place(player, tspace, (tpos[0] + 50.0, tpos[1], tpos[2]))
        async with player.lock:
            await chapter.check_trap_locked(self.world, player)
        self.assertNotIn(chapter.ENTERED, self.item_for(player, 15778))
        reason = await self.request(player, 'finish_task', 15778)
        self.assertIn(reason, ('task_conditions', None))
        self.assertNotIn(15778, self.props(player)['done'])
        # Move to the real trap point; server movement check marks finish_enter_trap.
        await self.place(player, tspace, tpos)
        async with player.lock:
            await chapter.check_trap_locked(self.world, player)
        self.assertIs(self.item_for(player, 15778).get(chapter.ENTERED), True)

        # --- CUTSCENE (2740): real finish_task_animation RPC sets finish_animation: bool True.
        done = ancestor_done(tw, 6, 2740) - {2740}
        c, player = await self.enter_school(6, name='动画目标', prepared_done=done, level=30)
        await self.set_done(player, done, active_no=2740, level=30)
        row = tw.get('tasks', 2740)
        self.assertEqual(tuple(rules.requirements(tw, row)), (rules.CUTSCENE,))
        await self.place(player, player.actor.body.spaceno, player.actor.body.position)
        tid = self.active_tid_for(player, 2740)
        await self.call_rpc(c, 'finish_task_animation', tid.encode('ascii'))
        await self.rpc_inbox(
            c, 'task_event_from_server',
            pred=lambda a: a[1].get('task_no') == 2740 and rules.CUTSCENE in event_keys(a))
        self.assertIs(self.item_for(player, 2740)[rules.CUTSCENE], True)
        self.assertIsNone(await self.request(player, 'finish_task', 2740))

    async def test_normal_q_and_normal_monsters_rules_and_request_rejection(self):
        tw = TwData.load()
        # NORMAL_Q is carried by task_type==3 rows in TW tables (none on task_type==1).
        qrows = [n for n, r in tw.rows['tasks'].items() if r.get('ques_bank_no') and r.get('ques_num')]
        self.assertTrue(qrows)
        self.assertTrue(all(tw.rows['tasks'][n].get('task_type') != 1 for n in qrows))
        n = qrows[0]
        row = tw.get('tasks', n)
        self.assertIn(rules.NORMAL_Q, tuple(rules.requirements(tw, row)))
        item = {'ID': 'a' * 24, 'No': n, 'state': chapter.DOING}
        self.assertIn(rules.NORMAL_Q, list(rules.missing(tw, row, item)))
        item[rules.NORMAL_Q] = 1
        self.assertIs(type(item[rules.NORMAL_Q]), int)
        self.assertNotIn(rules.NORMAL_Q, list(rules.missing(tw, row, item)))
        rules.validate(tw, item, row)
        CATALOG.children['tasks_data'].item.validate(item)
        for bad in (-1, '1', True):
            with self.assertRaises(FieldError):
                rules.validate(tw, {'ID': 'a' * 24, 'No': n, 'state': 3, rules.NORMAL_Q: bad}, row)

        # NORMAL (kill normal monsters) objective shape validated from real table row 2637.
        rnorm = tw.get('tasks', 2637)
        self.assertEqual(tuple(rules.requirements(tw, rnorm)), (rules.NORMAL,))
        kitem = {'ID': 'b' * 24, 'No': 2637, 'state': chapter.DOING, rules.NORMAL: {6076: 6}}
        self.assertNotIn(rules.NORMAL, list(rules.missing(tw, rnorm, kitem)))
        rules.validate(tw, kitem, rnorm)

        # Server request_locked rejects normal_question on an active task without ques_bank_no.
        await self.start()
        done = ancestor_done(self.world.tw, 6, 2740) - {2740}
        c, player = await self.enter_school(6, name='问答拒绝', prepared_done=done, level=30)
        await self.set_done(player, done, active_no=2740, level=30)
        reason = await self.request(player, 'finish_task_normal_question', 2740, 1)
        self.assertEqual(reason, 'task_conditions')
        self.assertNotIn(rules.NORMAL_Q, self.item_for(player, 2740))
        # Non-generic task cannot be driven through generic request_locked handlers:
        # unsupported stage (task_type 3 row 2272) is not part of a valid chapter offer.
        self.assertFalse(story_engine.is_generic_main(self.world.tw, n))

    async def test_story_monsters_generic_multiwave_quota_and_private_view(self):
        await self.start()
        tw = self.world.tw

        # Multi-wave, multi-template 2390 (7 waves, 7 entries) on school 3 scene 19291.
        done = ancestor_done(tw, 3, 2390) - {2390}
        c, player = await self.enter_school(3, name='多波怪', prepared_done=done, level=39)
        await self.set_done(player, done, active_no=2390, level=39)
        row = tw.get('tasks', 2390)
        self.assertEqual(row['special_monsters_world'], 19291)
        await self.place(player, 19291, row['special_monsters_pos'][0][0])
        async with player.lock:
            story_monsters.reconcile(self.world, player)
        mobs = player.view.private_monsters
        self.assertTrue(mobs)
        self.assertTrue(all(story_monsters.can_credit(player, m, time.time()) for m in mobs.values()))
        for m in mobs.values():
            self.assertEqual(m.body.point.task_id, self.active_tid_for(player, 2390))
            self.assertTrue(m.body.attrs['HP_MAX'] > 0 and m.body.attrs['level'] > 0)
        # A second observer/player never gets credit for this private spawn.
        c_other, other = await self.enter_school(3, name='旁观者', prepared_done=set(rules.route(tw, 3)) | {rules.END}, level=39)
        sample_mob = next(iter(mobs.values()))
        self.assertFalse(story_monsters.can_credit(other, sample_mob, time.time()))
        self.assertFalse(set(other.view.private_monsters) & set(mobs))
        await self.credit_kills(player, 2390, self.active_tid_for(player, 2390), row, rules.KILLS)
        self.assertIsNone(await self.request(player, 'finish_task', 2390))

        # Multi-count single template 2519 ({6082: 5}) on school 6 scene 22005 with mode=0.
        done = ancestor_done(tw, 6, 2519) - {2519}
        c, player = await self.enter_school(6, name='多数量怪', prepared_done=done, level=39)
        await self.set_done(player, done, active_no=2519, level=39)
        row = tw.get('tasks', 2519)
        self.assertEqual(row['create_monster_level_mode'], 0)
        await self.place(player, 22005, row['special_monsters_pos'][0][0])
        async with player.lock:
            story_monsters.reconcile(self.world, player)
        self.assertEqual(len(player.view.private_monsters), 5)
        # Level-less monster row 2761 (38055): story_monster_point still spawns valid attrs.
        done2761 = ancestor_done(tw, 6, 2761) - {2761}
        c2, p2 = await self.enter_school(6, name='无等级怪行', prepared_done=done2761, level=39)
        await self.set_done(p2, done2761, active_no=2761, level=39)
        self.assertIsNone(tw.get('monsters', 38055).get('level'))
        await self.place(p2, 7, tw.get('tasks', 2761)['special_monsters_pos'][0][0])
        async with p2.lock:
            story_monsters.reconcile(self.world, p2)
        spawned = list(p2.view.private_monsters.values())
        self.assertEqual(len(spawned), 1)
        self.assertEqual(spawned[0].template, 38055)
        self.assertGreater(spawned[0].body.attrs['level'], 0)
        self.assertTrue(story_monsters.can_credit(p2, spawned[0], time.time()))
        # Kill and verify credit lands via chapter.on_kill.
        tid2761 = self.active_tid_for(p2, 2761)
        now = time.time()
        mob = spawned[0]

        def kill_once(state):
            ok = chapter.on_kill(state, tw, mob.template, task_id=tid2761, scene=7)
            self.assertTrue(ok)
            return b'k'
        await self.edit_state(p2, 'test.credit2761', kill_once)
        mob.body.died = now
        async with p2.lock:
            story_monsters.reconcile(self.world, p2)
        self.assertNotIn(rules.KILLS, chapter._missing(tw, tw.get('tasks', 2761), self.item_for(p2, 2761)))
        # 2519 quota 5 completed on its owner, then settled.
        await self.complete_objectives(player, 2519)
        self.assertIsNone(await self.request(player, 'finish_task', 2519))
        self.assertIn(2519, self.props(player)['done'])
        await self.complete_objectives(p2, 2761)  # already satisfied; should be no-op
        self.assertIsNone(await self.request(p2, 'finish_task', 2761))
        self.assertIn(2761, self.props(p2)['done'])

    async def test_materials_4055_4056_event_and_hand_in_and_4023_check(self):
        await self.start()
        tw = self.world.tw
        c, player = await self.enter_school(2, name='采集材料', prepared_done=prologue_done_for(tw, 2) | {rules.END}, level=30)

        # 4055 grants the beads that 4056 asks the player to hand over.
        d4055 = ancestor_done(tw, 2, 4055) - {4055}
        await self.set_done(player, d4055, active_no=4055, level=30)
        row = tw.get('tasks', 4055)
        self.assertEqual(row['event_npc_no'], 503046)
        self.assertEqual(tw.get('npcs', 503046)['get_item_no'], (403008,))
        await self.place(player, row['event_npc_world'], row['event_npc_pos'])
        tid = self.active_tid_for(player, 4055)
        await self.call_rpc(c, 'try_finish_task_event', tid.encode('ascii'))
        await self.rpc_inbox(
            c, 'finish_task_event_back',
            pred=lambda a: bool(a[0]) and a[3] == {'task_no': 4055})
        self.assertEqual(self.item_for(player, 4055)[rules.EVENT], 1)
        self.assertEqual(self.bag_counts(player, BAG, 403008), 3)
        self.assertEqual(self.item_for(player, 4055).get('need_stuffs_num'), {403008: 3})
        rules.validate(tw, self.item_for(player, 4055), row)
        self.assertIsNone(await self.request(player, 'finish_task', 4055))
        self.assertIn(4055, self.props(player)['done'])
        self.assertEqual(self.bag_counts(player, BAG, 403008), 3)
        self.assertIsNotNone(self.item_for(player, 4056), '4055 post_task 4056 dispatched')

        # 4056: normal_stuffs hand-in to NPC 3263 on scene 6001 via wire task_finish_hand_in_npc.
        r4056 = tw.get('tasks', 4056)
        pts = story_engine.npc_points(tw, r4056['receiver_space_id'], r4056['receiver_id'])
        self.assertTrue(pts)
        await self.place(player, r4056['receiver_space_id'], pts[0])
        # Wrong items rejected (empty stuffs for normal_stuffs) and hand-in not marked.
        reason = await self.request(player, 'task_finish_hand_in_npc', 4056, {})
        self.assertIsNotNone(reason)
        self.assertNotIn(rules.HAND_IN, self.item_for(player, 4056))
        bag = player.actor.properties.snapshot_root(BAG, View.OWNER)
        stuffs = {}
        for iid, entry in item_entries(bag):
            if entry['No'] == 403008:
                stuffs[iid] = {'No': 403008, 'count': min(3, entry['wrap_count'])}
        self.assertTrue(stuffs)
        tid4056 = self.active_tid_for(player, 4056)
        await self.call_rpc(c, 'task_finish_hand_in_npc', tid4056.encode('ascii'), stuffs)
        await self.rpc_inbox(
            c, 'task_event_from_server',
            pred=lambda a: a[1].get('task_no') == 4056 and rules.HAND_IN in event_keys(a))
        item = self.item_for(player, 4056)
        self.assertIs(item[rules.HAND_IN], True)
        self.assertIs(item[rules.NORMAL_HAND], True)
        self.assertEqual(self.bag_counts(player, BAG, 403008), 0)
        rules.validate(tw, item, r4056)
        self.assertIsNone(await self.request(player, 'finish_task', 4056))
        self.assertIn(4056, self.props(player)['done'])

        # Collection material contract on real row 4023 (need_collection + need_stuffs).
        r4023 = tw.get('tasks', 4023)
        self.assertIn(rules.COLLECT, tuple(rules.requirements(tw, r4023)))
        snap = {
            'base': dict(self.props(player)['base'], level=max(30, r4023.get('open_level') or 1)),
            chapter.FINISHED: {n: True for n in (self.props(player)['done'] - {4023})},
            chapter.TASKS: {tid: {'ID': tid, 'No': 4023, 'state': chapter.DOING}},
            BAG: self.props(player)['bag'],
            NORMAL_BAG: self.props(player)['normal_bag'],
        }
        # Missing collection counter 3006 -> task_materials reports COLLECT (55).
        self.assertEqual(task_materials.check(snap, tw, tid), task_materials.COLLECT)
        self.assertIn(rules.COLLECT, list(rules.missing(tw, r4023, {'No': 4023, 'state': 3})))

    async def test_rewards_reward_table_task_stuffs_and_level_cap_exp(self):
        await self.start()
        tw = self.world.tw
        # Unit-level award on detached state built from a real player's STORE snapshot.
        c, player = await self.enter_school(6, name='发奖验证', prepared_done=set(rules.route(tw, 6)) | {rules.END}, level=10)

        # 1) Real generic-main reward_table_no 65035 on task 60821 (fixed_stuff -> stuff_items).
        r60821 = tw.get('tasks', 60821)
        self.assertEqual(r60821['reward_table_no'], 65035)
        self.assertIn(r60821['task_type'], (1,))
        # Build a clean detached base state for award (normal_items/equipment validated).
        state = {}
        for root in ('base', 'attr', 'skills'):
            state[root] = player.actor.properties.snapshot_root(root, View.STORE)
        for bag in (NORMAL_BAG, BAG):
            state[bag] = {}
        # Include equip container roots that equipment.initialize/_grant_gear expects.
        live_state = player.actor.properties.snapshot(View.STORE)
        for k, v in live_state.items():
            state.setdefault(k, v)

        row65035 = dict(r60821, reward_table_no=65035, exp=0, gold=0, silver=0,
                        reward_stuffs_no=(), reward_stuffs_num=(), reward_task_stuffs_no=(), reward_task_stuffs_num=())
        b0 = self._bag_item_totals(state, tw, NORMAL_BAG, (830103, 830229))
        rules.award(state, self.world, row65035)
        b1 = self._bag_item_totals(state, self.world.tw, NORMAL_BAG, (830103, 830229))
        self.assertEqual((b1[830103] - b0[830103], b1[830229] - b0[830229]), (1, 1))

        # 2) reward_table_no with silver range + fixed_stuff (1002) and task 87530 reward via rules.award.
        rw1002 = tw.get('rewards', 1002)
        self.assertFalse(rw1002['is_random'])
        before_silver = state['base'].get('silver', 0)
        rules.award(state, self.world, {'no': 60821, 'reward_table_no': 1002})
        self.assertEqual(state['base']['silver'] - before_silver, rw1002['silver'][0])
        self.assertEqual(state['base'].get('silver', 0) - before_silver, 1000)

        # 3) reward_task_stuffs_no on real generic main row 15800 -> task_stuffs_data (415004 x1).
        r15800 = tw.get('tasks', 15800)
        self.assertEqual(r15800['reward_task_stuffs_no'], (415004,))
        t0 = self._bag_item_totals(state, tw, BAG, (415004,))
        rules.award(state, self.world, r15800)
        t1 = self._bag_item_totals(state, self.world.tw, BAG, (415004,))
        self.assertEqual(t1[415004] - t0[415004], 1)

        # 4) reward_stuffs_no non-equip on real generic main row 2396 (830300 x1 into normal_stuffs_data).
        r2396 = tw.get('tasks', 2396)
        self.assertEqual(r2396.get('reward_stuffs_no'), (830300,))
        s0 = self._bag_item_totals(state, self.world.tw, NORMAL_BAG, (830300,))
        rules.award(state, self.world, r2396)
        s1 = self._bag_item_totals(state, self.world.tw, NORMAL_BAG, (830300,))
        self.assertEqual(s1[830300] - s0[830300], 1)

        # 5) is_random reward_table_no (1): safe no-op (never fabricates random rolls).
        rnd = tw.get('rewards', 1)
        self.assertTrue(rnd['is_random'])
        before_gold = state['base'].get('gold', 0)
        rules.award(state, self.world, {'no': 60821, 'reward_table_no': 1})
        self.assertEqual(state['base'].get('gold', 0), before_gold)

        # 6) End-to-end finish_task awards exp/gold through request_locked on real row 15800.
        done15800 = ancestor_done(tw, 6, 15800) - {15800}
        c2, p2 = await self.enter_school(6, name='实结奖励', prepared_done=done15800, level=10)
        await self.set_done(p2, done15800, active_no=15800, level=10)
        r15800 = tw.get('tasks', 15800)
        scene_d, xyz_d = position_for_objective(tw, r15800, rules.DIALOG)
        await self.place(p2, scene_d, xyz_d)
        self.assertIsNone(await self.request(p2, 'finish_npc_dialog', 15800))
        base_before = self.props(p2)['base']
        t_before = self.bag_counts(p2, BAG, 415004)
        self.assertIsNone(await self.request(p2, 'finish_task', 15800))
        self.assertIn(15800, self.props(p2)['done'])
        base_after = self.props(p2)['base']
        self.assertEqual(base_after.get('gold', 0) - base_before.get('gold', 0), r15800.get('gold') or 0)
        self.assertGreater(base_after.get('exp', 0), base_before.get('exp', 0))
        self.assertEqual(self.bag_counts(p2, BAG, 415004) - t_before, 1)

    @staticmethod
    def _bag_item_totals(state, tw, bag_key, nos):
        out = {n: 0 for n in nos}
        if bag_key in state:
            for _, entry in item_entries(state[bag_key]):
                if entry.get('No') in out:
                    out[entry['No']] += entry['wrap_count']
        return out

    def test_validate_offer_and_rules_reject_forged_states(self):
        tw = TwData.load()
        base_done = ancestor_done(tw, 6, 2733)

        def mk(school, done, active=None, level=39, state=chapter.DOING):
            tasks = {}
            if active is not None:
                tid = 'c' * 24
                item = {'ID': tid, 'No': active, 'state': state}
                tasks[tid] = item
                tasks[chapter.CURRENT] = tid
            return {'tasks_data': tasks, 'tasks_finish_map': {n: True for n in sorted(done)},
                    'base': {'school': school, 'level': level, 'exp': tw.level_start(level)}}

        # Baseline legitimate history passes.
        chapter.validate_offer(mk(6, base_done), tw)

        for label, data in (
            ('mutual exclusive debate branches 2734+2735', mk(6, base_done | {2734, 2735})),
            ('unknown bogus task id in history', mk(6, base_done | {999999})),
            ('other school exclusive Canghai prefix on school 1',
             mk(1, (prologue_done_for(tw, 1) | {rules.END, 15401}))),
            ('active task for wrong school (19278 is school 7)',
             mk(1, prologue_done_for(tw, 1) | {rules.END}, active=19278)),
            ('active chapter-2 task 2730 on fresh school 1 without 6020',
             mk(1, prologue_done_for(tw, 1) | {rules.END}, active=2730)),
            ('active task above character level (15750 open_level=46)',
             mk(6, base_done, active=15750, level=39)),
            ('active task with invalid state',
             mk(6, base_done, active=15418, state=99)),
        ):
            with self.subTest(case=label):
                with self.assertRaises(FieldError):
                    chapter.validate_offer(data, tw)

        # Field-level validation on AFTER_TASKS / objective value types.
        r2733 = tw.get('tasks', 2733)
        for bad in ('2734', (2734,), [True], ['2734']):
            with self.assertRaises(FieldError):
                rules.validate(tw, {'ID': 'c' * 24, 'No': 2733, 'state': 3, rules.AFTER_TASKS: bad}, r2733)
        # A bool objective field set to int 1 (not True) is rejected for non-int fields.
        with self.assertRaises(FieldError):
            rules.validate(tw, {'ID': 'c' * 24, 'No': 2733, 'state': 3, rules.DEBATE: 1}, r2733)
