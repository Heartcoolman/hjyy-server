"""TW 63.1.1.79 server-only draft. Local TCP, disposable SQLite and real owner deltas."""
from collections import Counter
import math
from unittest.mock import patch

from hjyy.gm.service import GmService
from hjyy.services import beginner_treasury as book, chapter, chapter_rules as rules, tasks, visits
from hjyy.services import p11_guild_bandit_pve as guild
from hjyy.services.console import Console
from hjyy.services.visibility import distance
from tests.integration import test_wave9a_guides as guides
from tests.integration.lv129_support import Loopback


class TableEngines(Loopback):
    guide = guides.Guides.guide
    fetch = guides.Guides.fetch
    do_task = guides.Guides.do_task

    async def test_noncontiguous_and_single_step_guides_survive_restart(self):
        peer, role = await self.new_peer(0, level=45)
        await self.edit(role, lambda s: s[book.TREASURY]['tasks'].update({22: 1}))
        await self.restart()
        peer, role = await self.resume(0)
        first = await self.fetch(peer, role, 22)
        other = await self.fetch(peer, role, 8)
        self.assertFalse((await self.rpc(peer, 'finish_task', first, back='finish_task_back'))[0])
        await self.do_task(peer, role, 31310, [rules.LETTER, rules.DIALOG])
        next_id = self.active(role, 31312)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, 31312), next_id)
        self.assertEqual(self.active(role, 16004), other)
        await self.do_task(peer, role, 31312, [rules.DIALOG])
        self.assertNotIn(31311, tasks._active(self.snapshot(role)[chapter.TASKS]))
        await self.do_task(peer, role, 16004, [tasks.ACCESS])
        self.assertEqual((await self.guide(peer, 22, 'get_reward'))[:2], [1, book.OK])
        reply = await self.rpc(peer, 'rpc_beginner_treasury_get_all_reward',
                               back='rpc_beginner_treasury_do_event')
        self.assertEqual(reply[2]['ids'], [8])
        claimed = self.snapshot(role)[book.TREASURY]
        await self.restart()
        peer, role = await self.resume(0)
        for key in (8, 22):
            self.assertEqual((await self.guide(peer, key, 'get_reward'))[1], book.ERR_HAS_GET)
        self.assertEqual(self.snapshot(role)[book.TREASURY], claimed)

    async def test_linear_debate_checkpoint_restarts_before_hand_in(self):
        peer, role = await self.new_peer(0, level=41)
        await self.fetch(peer, role, 20)
        await self.do_task(peer, role, 14658, [rules.DESTINATION])
        await self.do_task(peer, role, 14659, [rules.DIALOG])
        tid = self.active(role, 14660)
        # debate_idx 14660_1..3: listen twice, then type 0/-1 (no branch).
        await self.objective(peer, tid, 'finish_task_debate', rules.DEBATE, [-1], {1: 1, 2: 1, 3: 1}, [])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, 14660), tid)
        await self.finish(peer, tid)
        await self.do_task(peer, role, 14661, [rules.DIALOG])
        self.assertEqual((await self.guide(peer, 20, 'get_reward'))[:2], [1, book.OK])

    def gm(self):
        return GmService(app=self.server, console=Console(self.world), mode='catalog-copy', repo_root=self.root)

    async def test_catalog_routes_across_worlds_and_cold_home(self):
        peer, role = await self.new_peer(0)
        service = self.gm()
        home, xyz = self.world.visits.home, role.session.char.position
        maps = service._available_scenes()
        self.assertEqual([s['id'] for s in maps], [home, *sorted(visits.public_scenes(self.world.scenes))])
        self.assertTrue(all(s['name'] for s in maps))
        for entry in [*maps[1:], maps[0]]:
            scene = entry['id']
            previous = role.actor.body.spaceno
            response = await service.run_action(dict(action='map', guid=role.actor.guid,
                                                     dest='home' if scene == home else scene))
            self.assertTrue(response['ok'], (scene, response))
            self.assertEqual(response['result']['source'], previous)
            self.assertTrue(role.pending)
            await peer.wait_for(lambda: peer.raw.map_no == scene, desc=entry['name'])
            await peer.confirm_arrival()
            await peer.wait_for(lambda: not role.pending, desc=entry['name'])
            self.assertEqual(role.actor.body.spaceno, scene)
            target = xyz if scene == home else self.tw.get('scene_info', scene)['entrance']
            self.assertLess(math.dist(role.actor.body.position, target), 0.001)  # float32 movement
            self.assertEqual(role.session.char.spaceno, home)
        await service.run_action(dict(action='map', guid=role.actor.guid, dest=46))
        await peer.wait_for(lambda: peer.raw.map_no == 46)
        await peer.confirm_arrival()
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(role.actor.body.spaceno, home)
        self.assertLess(math.dist(role.actor.body.position, xyz), 0.001)

    async def test_gm_rejects_private_busy_missing_pending_and_preserves_recovery(self):
        peer, role = await self.new_peer(0)
        service = self.gm()

        async def travel(scene):
            return await service.run_action(dict(action='map', guid=role.actor.guid, dest=scene))

        for scene in (1005, 2104, 2096, 19286, 260007, 230019):
            self.assertFalse((await travel(scene))['ok'])
        with patch.object(role.combat, 'in_battle', True):
            self.assertFalse((await travel(46))['ok'])
        with patch.dict(self.world.p11_team.dummy.rooms, {role.session.entity.wire_id: object()}):
            self.assertFalse((await travel(46))['ok'])
        await peer.call('space_sync_not_download', [self.tw.get('scene_info', 46)['map_no']])
        await peer.wait_for(lambda: 46 in role.session.missing_maps)
        self.assertEqual((await travel(46))['error'], 'map_unavailable')
        self.assertIn(46, (await service.players())['players'][0]['missing_maps'])
        self.assertFalse(peer.teleports)
        self.assertTrue((await travel(7))['ok'])
        self.assertEqual((await travel(5))['error'], 'awaiting_arrival')
        self.assertEqual((await travel('home'))['error'], 'awaiting_arrival')
        async with role.lock:
            await self.world.visits.failed(role, 'arrival_timeout')
            self.assertEqual(role.actor.body.spaceno, self.world.visits.home)
            await self.world.visits.failed(role, 'arrival_timeout')
            self.assertTrue(role.return_unconfirmed)
        self.assertFalse((await travel(5))['ok'])
        await peer.wait_for(lambda: len(peer.teleports) == 2)
        await peer.confirm_arrival()
        self.assertFalse(role.pending)

    async def test_resident_radius_hysteresis_and_unique_scoped_entities(self):
        peer, role = await self.new_peer(0)
        population = self.world.entrance_npcs
        self.assertFalse(population.loaded)
        scene = 7
        point = self.tw.get('spaces.s7.npc', 100)
        await self.arrive(peer, role, scene, point['position'])
        # Landing precedes the first visibility tick. Do not index Residents
        # here: that would load the scene on behalf of the server.
        await peer.wait_for(lambda: scene in population.loaded, desc='lazy resident population')
        self.assertEqual(set(population.loaded), {scene})
        contact = self.tw.get('play_index', guild.JINLING_PLAY)['npc_id']
        portal = self.tw.get('tasks', guild.JINLING_TASK)['task_entrance_npc_no']
        for template in (contact, portal):
            match, = (a for a in population[scene].values() if a.template == template)
            self.assertEqual(match.placement is None, template == portal)
        actor, = (a for a in population[scene].values() if a.placement == point['serial_id'])
        info = self.world.visits.scene(scene)
        expected = {g for g, a in population[scene].items()
                    if distance(a.body.position, role.actor.body.position) <= info['enter']}
        await peer.wait_for(lambda: expected <= peer.scene_objects.keys(), desc='resident creation frames')
        self.assertEqual(peer.scene_objects[actor.guid][2]['No'], point['npc_no'])
        close = population.nearby(scene, role, info['leave'])
        self.assertLess(len(close), len(population[scene]))
        self.assertEqual(population[scene].keys() & peer.scene_objects.keys(), expected)
        x, y, z = point['position']
        for delta, visible in ((info['leave'], True), (info['leave'] + 1, False),
                               (info['leave'], False), (info['enter'], True)):
            async with role.lock:
                await self.world.transform_locked(role, (x + delta, y, z), point['orientation'], source='marker')
                await self.world.flush_owner(role)
            self.assertEqual(actor.guid in role.view.members, visible)
            await peer.wait_for(lambda: (actor.guid in peer.scene_objects) == visible)
        for area in (scene, 5, 8, 46):
            await self.arrive(peer, role, area)
            candidates = self.world.candidates(area, viewer=role)
            counts = Counter(a.placement for a in candidates.values()
                             if a.entity.kind in ('Npc', 'BattleNpc') and a.placement)
            self.assertEqual(max(counts.values()), 1, area)
            if area == 5:
                self.assertIn(self.world.piaomiaolu_npc.guid, candidates)
                for row in self.tw.rows['xingshang_npc_space'].values():
                    if row['space_no'] == area:
                        source = self.tw.get('spaces.s5.npc', row['npc_sid'])
                        self.assertEqual(counts[row['npc_sid']], source['is_loaded'])
