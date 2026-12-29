"""TW 63.1.1.79, server-only draft. Loopback TCP, disposable SQLite."""
from dataclasses import replace
import math
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (chapter, chapter_rules as rules, cycled_tasks as cycles,
                           lunjian_battle, piaomiaolu, potential, story_engine)
from hjyy.sync.equipment import WORN
from hjyy.sync.p9_equip_deep import iter_items
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as live
from tests.integration import test_dungeon_playable_all15 as driver, test_wave3a1_pve as pve
from tests.integration import test_wave3b_pvp as pvp
from tests.integration.lv129_support import Loopback


class Plans(Loopback):
    async def test_apply_saved_stat_plan_and_cold_restart(self):
        peer, role = await self.new_peer(0, level=89)
        fee = self.tw.get('numerical_plan_switch', 1)['new_fee'][1]
        cost = self.tw.get('potential', 1)['unlock_second_plan_cost']
        await self.edit(role, lambda s: s['base'].update(gold=fee + cost))
        back = 'rpc_numerical_plan_back'
        self.assertEqual((await self.rpc(peer, 'numerical_plan_unlock_one', 2, back=back))[1], 0)
        worn = {k: dict(refine_plan=0, teji_no=item.get('passive_skill', -1))
                for k, item in iter_items(self.snapshot(role)[WORN])}
        config = dict(potential_no=1, secret_plan_no=1, equip_plan=worn, dragon_diamond_plan={})
        self.assertEqual((await self.rpc(peer, 'numerical_plan_set_attr', 2, config, back=back))[1], 181219)
        for name, args in [('open_potential_plan', (1,)), ('allocate_potential', (1, {'CON': 1}))]:
            event, = await self.rpc(peer, name, *args, back='rpc_potential_do_event')
            self.assertEqual(event['errcode'], potential.ERR_OK)
        self.assertEqual((await self.rpc(peer, 'numerical_plan_set_attr', 2, config, back=back))[1], 0)
        self.assertEqual(self.base(role)['used_potential_plan'], 0)
        before = peer.props['attr']['CON']
        self.assertEqual((await self.rpc(peer, 'numerical_plan_apply_one', 2, back=back))[1], 0)

        def check(client):
            base, plan = client.props['base'], client.props['numerical_plan']
            self.assertEqual((plan['current_plan_no'], plan[2]['potential_no']), (2, 1))
            self.assertEqual((base['used_potential_plan'], base['last_potential_plan']), (1, 0))
            self.assertEqual(base['gold'], 0)
            self.assertEqual(client.props['attr']['CON'], before + 1)

        check(peer)
        await self.restart()
        peer, _ = await self.resume(0)
        check(peer)


class WoundedShield(Loopback):
    open_duel = pvp.Battles.open_duel
    open_spar = pvp.Battles.open_spar
    swing = pvp.Battles.swing
    packet = live.Realtime.packet
    cast = live.Realtime.cast
    records = live.Realtime.records
    stored = live.Realtime.stored

    async def new_peer(self, index, *, level):
        return await super().new_peer(index, level=level, school=3 if index == 1 else 1)

    async def exchange(self, a, source, b, target):
        coop.IDX_MAP[calculate_rpc_index('sync_by_id')] = 'sync_by_id'
        battle = lunjian_battle.duel_for(self.world, target)
        uid = target.session.entity.wire_id
        _, maximum = battle.vitals(target)
        await self.swing(a, source, target)
        damage = (await self.packet(a, 101, 10101, uid))[4]
        await b.wait_for(lambda: b.props['attr']['HP'] == maximum - damage)
        self.assertGreater(damage, 0)
        self.assertEqual(self.snapshot(target)['attr']['HP'], maximum)

        skill = self.tw.get('skill', '322_1')
        no, = [n for n in skill['skill_begin_buff'] if 'lost_hp_per_shield' in self.tw.get('buffs', f'{n}_1')]
        await self.cast(b, target, skill['id'], source.session.entity.wire_id)
        shield = target.combat.shields[no]
        self.assertEqual(shield, damage * self.tw.get('buffs', f'{no}_1')['lost_hp_per_shield'][0])
        self.assertGreater(shield, 0)
        await self.swing(a, source, target)
        remainder = (await self.packet(a, 101, 10101, uid))[4]
        self.assertEqual(remainder, math.ceil(damage - shield))
        self.assertLess(remainder, damage)
        await b.wait_for(lambda: b.props['attr']['HP'] == maximum - damage - remainder)
        self.assertNotIn(no, target.combat.shields)
        self.assertNotIn(no, target.combat.effects)
        rows = [r for r in self.records('protocol') if r['event'] == 'combat_timing'
                and r['rpc_name'] in ('combat_skill_begin', 'combat_hit')]
        self.assertEqual([r['commit_ms'] for r in rows], [0] * 5)
        self.assertTrue(all(r['push_ms'] > 0 for r in rows))
        self.assertEqual((await self.stored(target))['attr']['HP'], maximum)

    async def test_lunjian_wounded_cast_and_hit(self):
        a, _, b, _, battle = await self.open_duel(129)
        await a.call('arena_battle_end')
        await b.wait_for(lambda: battle.state == lunjian_battle.SETTLED)

    async def test_spar_wounded_cast_and_hit(self):
        (a, _), (b, _), _ = await self.open_spar()
        await a.call('arena_battle_end')
        await b.wait_for(lambda: not b.props['qiecuo']['is_in_qiecuo'])


class Lessons(Loopback):
    async def start(self):
        # Also replay the transient DELETE and final owner update against
        # the committed character, as the Android lab does.
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def accept(self, first):
        row = self.tw.get('tasks', first)
        school, = row['school_no']
        loop = cycles.school_loops(self.tw)[school]
        tid = str(loop)
        pool = cycles._sequences(self.tw, loop)
        sequence = next(n for n in pool if any(
            no == first and weight > 0 for no, weight in zip(
                self.tw.get('loop_task_sequence', n)['random_task_base'],
                self.tw.get('loop_task_sequence', n)['appear_ratio'], strict=True)))
        count = self.tw.get('loop_task', loop)['task_num1']
        draw = [sequence] + [n for n in pool if n != sequence][:count - 1]
        with patch.object(cycles, '_draw', return_value=draw):
            peer, role = await self.new_peer(0, level=row['open_level'], school=school)
        self.assertIn(sequence, peer.props[cycles.CYCLED][tid]['random_list'])
        self.tracked = peer.props[chapter.TASKS].get(chapter.CURRENT, [b'', tid.encode()])[1]
        event = 'task_event_from_server'
        coop.IDX_MAP[calculate_rpc_index(event)] = event
        handle = peer._handle
        self.changes = []

        def observe(method, msg):
            handle(method, msg)
            if method in (11, 13) and msg.method.index == calculate_rpc_index(event):
                key, info, action, _ = peer.inbox[-1][1]
                if key == tid.encode():
                    # imp_tasks._data_modify reads these fields inside the callback.
                    current = peer.props[chapter.TASKS].get(tid, {})
                    self.changes.append((action, info['task_no'], current.get('No'), current.get('state')))

        self.enterContext(patch.object(peer, '_handle', observe))
        with patch.object(cycles.RANDOM, 'choices', return_value=[first]):
            result = await self.rpc(peer, 'start_to_play_cycled_task', loop, sequence, back='start_to_play_back')
        self.assertEqual(result, [True, 0])
        self.assertEqual(self.changes, [(chapter.INSERT, first, first, chapter.DOING)])
        self.assertEqual(peer.props[cycles.CYCLED][tid]['random_result'], sequence)
        self.assertEqual(peer.props[chapter.TASKS][tid]['cycle_number'], 1)
        self.assertEqual(peer.props[chapter.TASKS][chapter.CURRENT][1], self.tracked)
        return peer, role, tid

    async def advance(self, peer, tid):
        old = peer.props[chapter.TASKS][tid]['No']
        self.changes.clear()
        await self.finish(peer, tid)
        expected = [(chapter.DELETE, old, old, 4)]
        if tid in peer.props[chapter.TASKS]:
            no = peer.props[chapter.TASKS][tid]['No']
            follow = self.tw.get('tasks', old).get('post_task', ())
            if follow:
                self.assertEqual(follow, (no,))
            expected.append((chapter.INSERT, no, no, chapter.DOING))
            self.assertEqual(peer.props[chapter.TASKS][chapter.CURRENT][1], self.tracked)
        self.assertEqual(self.changes, expected)
        self.assertNotIn(old, peer.props[chapter.FINISHED])

    async def test_wudang_first_pick_position_and_successor(self):
        peer, role, tid = await self.accept(14507)
        row = self.tw.get('tasks', 14507)
        await self.arrive(peer, role, row['target_space'], row['target_position'])
        await self.objective(peer, tid, 'finish_task_position', rules.DESTINATION)
        await self.advance(peer, tid)
        self.assertEqual(peer.props[chapter.TASKS][tid]['No'], 14508)
        self.assertNotIn(rules.DESTINATION, peer.props[chapter.TASKS][tid])

    async def test_yunmeng_purchases_painting_hand_in_and_next_ring(self):
        peer, role, tid = await self.accept(2310)
        row = self.tw.get('tasks', 2310)
        scene, seller = row['seller_space_id'], row['seller_id']
        point = story_engine.npc_points(self.tw, scene, seller)[0]
        await self.arrive(peer, role, scene, point)
        npc = self.tw.get('npcs', seller)
        shop, = [npc[k.replace('function', 'params')][0] for k, v in npc.items()
                 if k.startswith('button_') and k.endswith('_function') and v == 13]
        offers = [(r, count) for no, count in zip(row['seller_stuff_no'], row['seller_stuff_num'], strict=True)
                  for r in self.tw.rows['npcshop_items'].values() if r['prop_equip_no'] == no
                  and self.tw.get('npcshop_sub_types', r['npcshop_np'])['npcshop_type'] == shop]
        await self.edit(role, lambda s: s['base'].update(gold=sum(r['price'] * n for r, n in offers)))
        for goods, count in offers:
            result = await self.rpc(peer, 'npcshop_buy', goods['goods_no'], count, back='rpc_npcshop')
            self.assertEqual(result[1], 0)
            self.assertEqual(self.changes[-1], (chapter.MODIFY, 2310, 2310, chapter.DOING))
        await self.advance(peer, tid)
        await self.move_to(role, self.tw.get('tasks', 2311)['event_npc_pos'])
        await self.objective(peer, tid, 'try_finish_task_event', rules.EVENT)
        await self.objective(peer, tid, 'finish_task_animation', rules.CUTSCENE)
        await self.advance(peer, tid)
        await self.move_to(role, point)
        await self.objective(peer, tid, 'finish_npc_dialog', rules.DIALOG)
        await self.advance(peer, tid)
        self.assertEqual(peer.props[cycles.CYCLED][tid]['total_cnt'], 1)
        second = peer.props[chapter.TASKS][tid]
        self.assertEqual(second['cycle_number'], 2)
        self.assertEqual(self.changes[-1], (chapter.INSERT, second['No'], second['No'], chapter.DOING))
        self.changes.clear()
        self.assertEqual(await self.rpc(peer, 'fetch_task', tid, back='fetch_task_back'), [True, 0])
        self.assertEqual(peer.props[chapter.TASKS][tid], second)
        self.assertFalse(self.changes)
        self.changes.clear()
        self.assertEqual((await self.rpc(peer, 'abandon_task', tid, back='abandon_task_back'))[:2], [True, 0])
        self.assertEqual(self.changes, [(chapter.DELETE, second['No'], second['No'], 8)])
        self.assertEqual(peer.props[cycles.CYCLED][tid]['total_cnt'], 1)


class SoloReturn(driver.DungeonPlayer):
    attack = pve.Encounters.attack
    fight_to_end = pve.Encounters.fight_to_end
    travel = pve.Encounters.travel
    transfer = pve.Encounters.transfer
    piaomiao = pve.Encounters.piaomiao

    async def asyncSetUp(self):
        with patch.object(driver, 'Phone', pve.Client):
            await super().asyncSetUp()
        self.pve = self.world.p11_pve
        self.world.piaomiaolu.clock = self.clock.time
        self.world.piaomiaolu.auto = False

    async def test_two_waves_reward_then_return_to_jinling_without_exit_request(self):
        manager, peer = self.world.piaomiaolu, self.peer
        await self.travel(7)
        home = peer.raw.map_no, peer.raw.xyz
        idx = peer.props['piaomiaolu']['max_ins_avail']
        await self.piaomiao('add_ins', idx)
        _, scene = manager.routes.chains[idx // 100][idx % 100]
        await peer.call('apply_enter_space', scene, b'', {})
        await self.transfer(scene)
        end = self.clock.time() + self.tw.get('scene_info', scene)['duration']
        run = manager.instance_for_player(self.viewer)
        while self.clock.time() < end:
            await manager.tick()
            await self.step()
            if peer.has_rpc('piaomiaolu_do_event'):
                break
            mobs = [e for e in peer.entries.values() if e.kind == 'Monster' and e.hp]
            if mobs:
                mob = min(mobs, key=lambda e: math.dist(e.xyz, peer.raw.xyz))
                await self.fight_to_end(mob, end)
            else:
                self.clock.elapsed += 1
        self.assertTrue(run.settled)
        self.assertEqual(run.killed, set(self.tw.rows[f'spaces.s{scene}.monster']))
        self.assertEqual(peer.events, [run.script.over_event])
        self.assertEqual([r[0]['event'] for r in peer.take('piaomiaolu_do_event')],
                         [piaomiaolu.E_REWARD, piaomiaolu.E_INS_RESULT])
        self.assertEqual(peer.raw.map_no, scene)
        await manager.tick()
        await self.transfer(home[0])
        self.assertLess(math.dist(peer.raw.xyz, home[1]), .01)
        self.assertFalse(manager.runs)
        self.assertFalse(self.viewer.pending)
        await manager.tick()
        self.assertNotIn(10, peer.events)
        self.assertFalse(peer.take('piaomiaolu_do_event'))
        root = peer.props['piaomiaolu']
        self.assertEqual(root['fragment'], 1)
        self.assertIn(idx, root['ins_finish_before'])
        self.assertIn(idx, root['ins_finish_today'])
