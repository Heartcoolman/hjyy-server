"""TW 63.1.1.79 owner visibility, task RPCs and real combat on temporary saves."""
from dataclasses import replace
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (battle_hits, chapter, chapter_rules as rules, combat as combat_service,
                           story_engine, story_monsters, tasks)
from hjyy.services.task_items import BAG, item_entries
from hjyy.sync.schema import View
from tests.integration.lv129_support import Loopback, coop
from tests.unit.test_generic_main_story import ancestor_done, position_for_objective


class Story(Loopback):
    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def checkpoint(self, school, number, level):
        peer, role = await self.new_peer(0, level=level, school=school)

        def place(state):
            state[chapter.TASKS].clear()
            done = rules.route(self.tw, school)
            if number in done:
                done = done[:done.index(number)]
            elif number:
                done = ancestor_done(self.tw, school, number) - {number}
            state[chapter.FINISHED] = dict.fromkeys(done, True)
            if number:
                chapter._start(state[chapter.TASKS], number)

        await self.edit(role, place)
        return peer, role

    async def test_shaolin_collection_handover_and_reconnect(self):
        peer, role = await self.checkpoint(2, 4022, 30)
        row = self.tw.get('tasks', 4022)
        await self.arrive(peer, role, row['event_npc_world'], row['event_npc_pos'])
        tid = self.active(role, 4022)
        await self.objective(peer, tid, 'try_finish_task_event', rules.EVENT)
        await self.finish(peer, tid)
        tid = self.active(role, 4023)
        row = self.tw.get('tasks', 4023)
        await self.move_to(role, row['collection_stuff_pos'])

        def nodes():
            return [eid for kind, eid, fields in peer.scene_objects.values()
                    if kind == b'CollectedEntity' and fields['No'] == 3006]

        await peer.wait_for(nodes, desc='private herb basket')
        eid, = nodes()
        self.assertEqual((await self.rpc(peer, 'finish_task', tid, back='finish_task_back'))[:2], [0, 55])
        began = time.monotonic()
        bar = await self.rpc(peer, 'collect_in_task', eid, back='rpc_start_show_collect_bar')
        self.assertEqual(bar, [b'3006', eid])
        self.assertFalse(peer.props[chapter.TASKS][tid].get(rules.COLLECT))
        duration = self.tw.get('collection_stuffs', 3006)['duration']
        await peer.wait_for(lambda: peer.props[chapter.TASKS][tid].get(rules.COLLECT), timeout=duration + 3)
        self.assertGreaterEqual(time.monotonic() - began, duration)
        await peer.wait_for(lambda: not nodes(), desc='basket retired')
        peer, role = await self.reconnect(peer, role)
        item = peer.props[chapter.TASKS][tid]
        self.assertEqual(item[rules.COLLECT][3006], 1)
        self.assertEqual(item['need_stuffs_num'][403007], 1)
        await self.finish(peer, tid)
        tid = self.active(role, 4024)
        row = self.tw.get('tasks', 4024)
        point, = story_engine.npc_points(self.tw, row['receiver_space_id'], row['receiver_id'])
        await self.arrive(peer, role, row['receiver_space_id'], point)
        iid, = [i for i, stack in item_entries(peer.props[BAG]) if stack['No'] == 403007]
        await self.objective(peer, tid, 'task_finish_hand_in_npc', rules.HAND_IN,
                             {iid: dict(No=403007, count=1)})
        self.assertNotIn(iid, peer.props[BAG])
        await self.finish(peer, tid)
        peer, role = await self.reconnect(peer, role)
        self.assertNotIn(iid, peer.props[BAG])
        self.assertIn(self.active(role, 4025), peer.props[chapter.TASKS])
        self.assertTrue(all(peer.props[chapter.FINISHED][n] for n in (4022, 4023, 4024)))

    async def fight(self, peer, role, tid, row):
        scene = row['special_monsters_world']
        await self.arrive(peer, role, scene, row['special_monsters_pos'][0][0])
        quotas = rules.quotas(row)
        await peer.wait_for(lambda: sum(1 for k in role.view.private_monsters if k[0] == tid)
                            == sum(quotas.values()), desc=str(row['no']))
        now = max(time.time(), getattr(self, 'battle_time', 0))
        basic = next(no for no, skill_row in self.tw.rows['avatar_skill_base'].items()
                     if skill_row.get('school') == role.actor.body.school and skill_row.get('auto_attack')
                     and not skill_row.get('main_skill'))
        interval = self.tw.get('avatar_skill_base', basic)['cd']
        for key, mob in list(role.view.private_monsters.items()):
            if key[0] != tid:
                continue
            await self.approach(peer, role, mob)
            await peer.wait_for(lambda: mob.guid in peer.scene_objects)
            kind, target, fields = peer.scene_objects[mob.guid]
            self.assertEqual((kind, fields['task_data']['task_id']), (b'Monster', tid.encode()))
            self.assertEqual(mob.body.attrs['HP'], mob.body.attrs['HP_MAX'])
            async with role.lock:
                while mob.body.died is None:
                    self.assertLess(now, mob.body.expires)
                    actor, combat = role.actor, role.combat
                    xyz, yaw = list(actor.body.position), actor.body.yaw
                    seq = combat.last_tid + 1
                    skill = combat.combo or basic
                    begin = [yaw, xyz, b'', 0, target, b'', 0, 1, skill, seq, [], b'', []]
                    self.assertIsNone(await combat.begin(self.world, role, begin, now))
                    cue = next(p['hit_point'] for p in self.tw.rows['hit_points'].values()
                               if p.get('skill_id') == skill)
                    args = [seq + 1, [skill, cue, xyz, yaw, [[target]], target], {}]
                    self.assertIsNone(await battle_hits.report(self.world, role, args, now))
                    self.assertIsNone(combat.end(role, [skill, combat.combo or 0, seq + 1], now))
                    now += interval
                    if scene == rules.SHIP:
                        # Run the opponent's normal AI clock too. Do not skip
                        # incoming attacks while simulating the 600s lifetime.
                        self.battle_time = now
                        await combat.tick(role)
                        self.assertFalse(combat.dead)
        self.battle_time = now
        item = role.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)[tid]
        self.assertEqual(item[rules.KILLS], quotas)

    async def complete(self, peer, role, number):
        row = self.tw.get('tasks', number)
        tid = self.active(role, number)
        for key in rules.requirements(self.tw, row):
            if key == rules.KILLS:
                await self.fight(peer, role, tid, row)
                continue
            scene, pos = position_for_objective(self.tw, row, key)
            if scene and key not in (rules.LETTER, rules.CUTSCENE):
                await self.arrive(peer, role, scene, pos)
            args = {95231: ([95232], {1093: 1, 1096: 1}, []),
                    95257: ([95258], {1094: 1}, []),
                    95277: ([95278], {1095: 1}, [])}.get(number, ()) if key == rules.DEBATE else ()
            name = next(name for name, field in rules.REQUESTS.items() if field == key)
            await self.objective(peer, tid, name, key, *args)
        await self.finish(peer, tid)

    async def test_level_one_banquet_retry_and_following_boss(self):
        peer, role = await self.checkpoint(1, 50607, 1)
        row = self.tw.get('tasks', 50607)
        tid = self.active(role, 50607)
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: role.view.scene_loaded)
        await self.move_to(role, row['special_monsters_pos'][0][0])
        key = tid, 81022
        await peer.wait_for(lambda: key in role.view.private_monsters)
        old = role.view.private_monsters[key]
        ally = old.body.story_ally
        self.assertEqual(ally.template, 96005)
        await peer.wait_for(lambda: ally.guid in peer.scene_objects and old.guid in peer.scene_objects)
        self.assertEqual(old.body.attrs['HP_MAX'], 600000)
        self.assertFalse(getattr(self.world, 'banquet_trial', None))
        async with role.lock:
            story_monsters.tick(self.world, role, old.body.expires)
            self.assertNotIn(key, role.view.private_monsters)
            await self.world.flush_owner(role)
            self.battle_time = old.body.expires + self.config.tick_seconds
            # Subsequent spawns and combat must use the same clock as the retry.
            for module in (story_monsters, combat_service):
                clock = self.enterContext(patch.object(module, 'time', wraps=time))
                clock.time.side_effect = lambda: self.battle_time
            story_monsters.tick(self.world, role, self.battle_time)
            boss = role.view.private_monsters[key]
            self.assertNotEqual(boss.entity.wire_id, old.entity.wire_id)
            self.assertFalse(story_monsters.can_credit(role, old, self.battle_time))
            self.assertEqual(boss.body.expires, self.battle_time + row['special_monsters_live_time'][0])
            self.assertEqual(boss.body.attrs['HP'], 600000)
        await peer.wait_for(lambda: old.guid not in peer.scene_objects and ally.guid not in peer.scene_objects)
        self.assertIn(31188, role.combat.effects)
        await self.complete(peer, role, 50607)
        self.assertLess(boss.body.died, boss.body.expires)
        for number in (15258, 50608, 15246, 15247, 15248):
            await self.complete(peer, role, number)
        self.assertTrue(self.active(role, 15250))

    async def test_fenxi_unlock_and_three_patrols(self):
        peer, role = await self.checkpoint(1, None, 89)
        await self.arrive(peer, role, 47)
        for npc, numbers in ((1, (92158, 92160, 92161)), (2, (88020, 88021, 88022, 88023))):
            for name in ('rpc_fenxi_unlock_story_line', 'rpc_fenxi_change_story_line'):
                peer.take('rpc_fenxi_back')
                result, = await self.rpc(peer, name, npc, back='rpc_fenxi_back')
                self.assertEqual(result['errcode'], 0, result)
            for number in numbers:
                with self.subTest(number=number):
                    if number == 88022:
                        tid = self.active(role, number)
                        self.assertEqual(sum(k[0] == tid for k in role.view.private_monsters), 3)
                        for action in ('unlock', 'change'):
                            peer.take('rpc_fenxi_back')
                            response, = await self.rpc(peer, f'rpc_fenxi_{action}_story_line',
                                                       3, back='rpc_fenxi_back')
                            self.assertEqual(response['errcode'], 0)
                        await peer.wait_for(lambda: not any(k[0] == tid for k in role.view.private_monsters))
                        response, = await self.rpc(peer, 'rpc_fenxi_change_story_line', 2,
                                                   back='rpc_fenxi_back')
                        self.assertEqual(response['errcode'], 0)
                        self.assertEqual(self.active(role, number), tid)
                    await self.complete(peer, role, number)
        self.assertTrue(self.active(role, 88024))

    async def test_wuqi_from_offer_to_end(self):
        peer, role = await self.checkpoint(1, None, 89)
        # Landing clears pending before chapter_task_end_no[95287]'s offer
        # commits. Wait for the owner's offer, not just the map confirmation.
        event = 'task_event_from_server'
        coop.IDX_MAP[calculate_rpc_index(event)] = event
        await self.arrive(peer, role, 21)
        offer = await peer.wait_rpc(event, lambda a: a[1] == {'task_no': 95222})
        tid = self.active(role, 95222)
        self.assertEqual(offer, [tid.encode(), {'task_no': 95222}, chapter.CAN_TAKE, []])
        self.assertEqual(await self.rpc(peer, 'fetch_task', tid, back='fetch_task_back'), [True, 0])
        await self.complete(peer, role, 95222)
        await peer.call('try_transfer_to_task_inst', self.active(role, 95223))
        await peer.wait_for(lambda: peer.raw.map_no == 250002)
        await peer.confirm_arrival()
        for _ in range(71):
            active = tasks._active(role.actor.properties.snapshot_root(chapter.TASKS, View.OWNER))
            number, = [n for n in active if self.tw.get('tasks', n).get('chapter_no') == 59]
            try:
                await self.complete(peer, role, number)
            except Exception as exc:
                raise AssertionError((number, self.server.gaps.counts)) from exc
            if number == 95287:
                break
        done = role.actor.properties.snapshot_root(chapter.FINISHED, View.OWNER)
        self.assertTrue(all(done.get(n) for n in (95291, 95268, 95271, 95287)))
