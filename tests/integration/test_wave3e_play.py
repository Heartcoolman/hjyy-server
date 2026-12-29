"""TW 63.1.1.79 server-only draft. TCP peers and disposable SQLite only."""
from dataclasses import replace
import time
import sqlite3
from random import Random
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b2_pvp_social as school, chapter, item_routing
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.simulator.client import CHARACTER


class Play(Loopback):
    async def start(self):
        self.config = replace(self.config, users=tuple(f'test_user_{i:03d}' for i in range(1, 22)))
        return await super().start()

    def watch(self, *names):
        coop.IDX_MAP.update({calculate_rpc_index(name): name for name in names})

    async def test_both_adventurers_resume_the_same_parent_without_a_new_vote(self):
        for index, (number, scene) in enumerate(((377, 5), (378, 21), (379, 10), (380, 21))):
            with self.subTest(adventure=number):
                await self.adventurers(index * 2, number, scene)

    async def adventurers(self, offset, number, scene):
        row = self.tw.get('adventure', number)
        task = self.tw.get('tasks', row['add_task_no'])
        players = []
        for i, (sid, body) in enumerate(zip(row.get('school_limit', (2, 2)), row.get('shape_limit', (1, 1)))):
            self.assertIn(body, self.tw.get('school_show', sid)['bodytype'])
            with patch.dict(CHARACTER, school=sid, body_type=body):
                players.append(await self.new_peer(offset + i, level=task['open_level']))
        (a, first), (b, second) = players
        await self.rpc(a, 'team_create', 5, back='team_event')
        await a.call('team_invite', b.raw.entity.id, self.config.server_id)
        await b.wait_rpc('team_event', lambda args: args[0] == 3001)
        await b.call('team_deal_invite', a.raw.entity.id, '0', {})
        await b.wait_for(lambda: b.props['team']['team_id'] == a.props['team']['team_id'])
        vote, event = 'adventure_team_vote_choice', 'adventure_do_event'
        self.watch(event, 'task_event_from_server')
        xyz = next(r['position'] for r in self.tw.rows[f'spaces.s{scene}.trap'].values()
                   if r.get('news_no') == row['enter_trap_news_no'])
        with patch('hjyy.services.p9_jianghu_adventure.SystemRandom') as rng:
            rng.return_value.random.return_value = 0.
            await self.arrive(a, first, scene, xyz)
            self.assertFalse(a.has_rpc(event, lambda args: args[0]['event'] == 5))
            await self.arrive(b, second, scene, xyz)
            for peer in (a, b):
                await peer.wait_rpc(event, lambda args: args[0]['event'] == 5)
        await a.call(vote, number, 1)
        await b.wait_rpc(event, lambda args: args[0]['event'] == 6)
        for peer in (a, b):
            self.assertNotIn(row['add_task_no'], [x.get('No') for x in peer.props[chapter.TASKS].values()
                                                   if isinstance(x, dict)])
        if number == 377:
            # Fail the companion write inside the first character's transaction.
            with patch('hjyy.services.p10_scene.save_opponent', side_effect=sqlite3.IntegrityError):
                await b.call(vote, number, 1)
                await b.wait_rpc(event, lambda args: args[0]['errcode'] == 5)
            for actor in (first, second):
                state = self.snapshot(actor)
                self.assertNotIn(number, state.get('adventure', {}).get('finished', {}))
                self.assertFalse(any(task['No'] == row['add_task_no']
                                     for _, task in chapter.instances(state[chapter.TASKS])))
        await b.call(vote, number, 1)
        ids = []
        for peer in (a, b):
            answer, = await peer.wait_rpc(event, lambda args: args[0]['event'] == 7)
            self.assertTrue(answer['data']['suc'])
            bag = peer.props[chapter.TASKS]
            tid = bag[chapter.CURRENT][1]
            ids.append(tid)
            await peer.wait_rpc('task_event_from_server',
                                lambda args: args[:3] == [tid, {'task_no': row['add_task_no']}, chapter.INSERT])
            self.assertEqual(bag[tid.decode()], dict(ID=tid, No=row['add_task_no'], state=chapter.DOING))
        await self.restart()
        for index, tid in enumerate(ids):
            peer, role = await self.resume(offset + index)
            self.assertEqual(peer.props[chapter.TASKS][tid.decode()]['No'], row['add_task_no'])
            self.assertEqual(peer.props['adventure']['finished'][number], 1)
            self.assertNotIn(number, peer.props['adventure'].get('finally_finished', {}))
            self.assertNotIn('vote', role.b3_story)
            await peer.close()
            self.open_peers.remove(peer)

    async def board(self, peer, name, page=1):
        data, = await self.rpc(peer, 'rank_get_ranklist', name, page, back='rank_rpc_get_ranklist')
        return data

    async def test_building_donations_sorted_personal_and_restart(self):
        peers = [await self.new_peer(i, level=78, school=1) for i in range(2)]
        def donate(data, times):
            school._school_draw(data, self.tw, 1, 1, Random(1))
            row = self.tw.get('school_donate', '1_1')
            for i in range(times):
                band, pick = data['school_play']['donate_need_map'][1][i]
                no = row[f'itemlist_{i + 1}_stuff_no'][band][pick]
                num = row[f'itemlist_{i + 1}_stuff_num'][band][pick]
                item_routing.grant_stacks(data, self.tw, [(no, num)], bind=1)
                school.donation(data, self.tw, 1, i, int(time.time()))
        for i, (_, player) in enumerate(peers):
            await self.edit(player, lambda data: donate(data, i + 1))
        expected = [p.actor.properties.snapshot_root('school_play', View.STORE)['week_build_exp'][1]
                    for _, p in peers]
        name = 'feats_1_1'
        first = peers[0][0]
        reply = await self.board(first, name)
        self.assertEqual([r['score'] for r in reply['rank']], expected[::-1])
        self.assertEqual(reply['my_rank'], 1)
        self.assertEqual(reply['my_data'], reply['rank'][1])
        self.assertEqual((await self.board(first, name, 2))['rank'], [])
        self.assertEqual((await self.board(first, 'feats_2_1'))['rank'], [])
        mine, token = await self.rpc(first, 'rank_get_my_data', name, b'mine', back='rank_rpc_get_my_data')
        self.assertEqual((mine['my_rank'], token), (1, b'mine'))
        self.assertEqual((await self.rpc(first, 'rank_get_rank_index', name, peers[1][0].raw.entity.id,
                                         back='rank_rpc_get_rank_idx'))[-1], 0)
        # 19 more equal, higher scores cross the real 20-row page boundary.
        # Log each one out after the contribution to include offline rankings.
        for i in range(2, 21):
            other, role = await self.new_peer(i, level=78, school=1)
            await self.edit(role, lambda data: donate(data, 2))
            await other.close()
            self.open_peers.remove(other)
        page = await self.board(first, name, 2)
        self.assertEqual((len(page['rank']), page['my_rank']), (1, 20))
        self.assertEqual(page['rank'][0], reply['my_data'])
        self.assertEqual(len((await self.board(first, name))['rank']), 20)
        await self.restart()
        first, _ = await self.resume(0)
        self.assertEqual(await self.board(first, name, 2), page)

    async def test_timed_dummy_hit_survives_exit_and_cold_start(self):
        peer, role = await self.new_peer(0, level=78, school=1)
        row = next(r for r in self.tw.rows['dummy_npcs'].values() if r['school'] == 1)
        point = self.tw.get(f"spaces.s{row['scene']}.npc", row['NPC_no'])
        await self.arrive(peer, role, row['scene'], point['position'])
        peer.take('on_teleport_in')
        await peer.call('apply_enter_space', row['instance'], b'', {})
        await self.acknowledge_transfer([peer], [role])
        mgr = self.world.p11_team
        now = mgr.clock()
        mgr.clock = lambda: now
        self.watch('rpc_dummy_stat_end')
        await self.rpc(peer, 'rpc_dummy_stat_start', 30, 1, back='rpc_dummy_stat_start')
        room = mgr.dummy.instance_for_player(role)
        actor, = room.monsters.values()
        await self.hit(peer, role, actor)
        await peer.wait_for(lambda: room.stat['sum_damage'] > 0)
        name = 'wood_pile_1_1_1'
        self.assertEqual((await self.board(peer, name))['rank'], [])
        now += 30
        code, result = await self.read_event(peer, 'rpc_dummy_stat_end')
        self.assertEqual(code, 0)
        score = result['sum_damage']
        self.assertGreater(score, 0)
        await peer.call('apply_quit_space')
        await self.acknowledge_transfer([peer], [role])
        await self.restart()
        peer, _ = await self.resume(0)
        panel = await self.board(peer, name)
        self.assertEqual((panel['my_rank'], panel['rank'][0]['score']), (0, score))
        self.assertEqual((await self.board(peer, 'wood_pile_1_2_1'))['rank'], [])
