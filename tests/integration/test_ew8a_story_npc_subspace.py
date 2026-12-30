"""TW 63.1.1.79. Fresh roles, loopback TCP and a disposable SQLite restart. server-only draft."""
from collections import Counter
import math
from unittest.mock import patch

from hjyy.services import chapter, chapter_rules as rules, coach, story_engine as story
from hjyy.services.dungeon import ERR_ENTER_SPACE_OF_INVALID_SPACENO
from tests.integration import test_ew7b_l1a02_story_preflight as school
from tests.integration.lv129_support import Loopback
from tests.integration.pure_solo import Traveller
from tests.unit.test_generic_main_story import ancestor_done


FLAGS = dict(call_from_client=True, not_has_map_change=True)


class Offers(Loopback):
    async def test_fetch_changes_entry_permission_and_missing_room_cannot_become_proxy(self):
        peer, role = await self.new_peer(0, school=6, level=5)
        done = ancestor_done(self.tw, 6, 15417)

        def offer(state):
            state[chapter.FINISHED] = dict.fromkeys(done, True)
            state[chapter.TASKS].clear()
            chapter._offer(state[chapter.TASKS], 15418)

        await self.edit(role, offer)
        tid = self.active(role, 15418)
        await self.arrive(peer, role, 23)
        denied = await self.rpc(peer, 'apply_enter_space', 15111, b'', FLAGS, back='rpc_enter_space_back')
        self.assertEqual(denied, [15111, ERR_ENTER_SPACE_OF_INVALID_SPACENO, {}])
        reply = await self.rpc(peer, 'fetch_task', tid, back='fetch_task_back')
        self.assertEqual(reply, [1, 0])
        await peer.wait_for(lambda: peer.raw.map_no == 15111)
        await peer.confirm_arrival()
        await peer.call('apply_exit_space')
        await peer.wait_for(lambda: peer.raw.map_no == 23)
        await peer.confirm_arrival()
        with patch.object(role.session, 'missing_maps', frozenset({15111})):
            denied = await self.rpc(peer, 'apply_enter_space', 13, b'', FLAGS, back='rpc_enter_space_back')
            self.assertEqual(denied, [13, ERR_ENTER_SPACE_OF_INVALID_SPACENO, {}])
        self.assertEqual(peer.raw.map_no, 23)
        self.assertEqual(self.active(role, 15418), tid)
        await peer.call('apply_enter_space', 15111, b'', FLAGS)
        await peer.wait_for(lambda: peer.raw.map_no == 15111)
        await peer.confirm_arrival()
        self.assertNotIn(13, [t[0] for t in peer.teleports])


class Rooms(school.SchoolJourney):
    async def open_at(self, school_no, name, number):
        self.school, self.character_name, self.slot = school_no, name, 1
        self.creates = Counter()
        handle = Traveller._handle

        def record(peer, method, msg):
            handle(peer, method, msg)
            if method == 12 and msg.name in (b'Npc', b'BattleNpc'):
                fields = peer.scene_objects[msg.guid][2]
                self.creates[peer, peer.raw.space_id, fields['No']] += 1

        self.enterContext(patch.object(Traveller, '_handle', record))
        await self.boot(create=True)
        while self.active()[1] != number:
            await self.advance()

    async def land(self, scene):
        self.assertEqual(self.peer.raw.map_no, scene)
        self.assertTrue(self.role.pending)
        await self.arrive()
        await self.rpc('loading_completed', {})
        self.assertFalse(self.peer.has_rpc('rpc_enter_space_back'))

    async def contact(self, scene, serial, number, kind):
        point = self.tw.get(f'spaces.s{scene}.npc', serial)
        self.assertEqual(point['npc_no'], number)
        self.assertEqual(self.peer.raw.map_no, scene)
        await self.walk(point['position'])

        def matches():
            return [(g, eid, d) for g, (cls, eid, d) in self.peer.scene_objects.items()
                    if cls == kind and d['No'] == number]

        await self.peer.wait_for(matches, desc=str(number))
        (guid, eid, fields), = matches()
        self.assertEqual(fields['serial_id'], serial)
        actor = self.role.view.members[guid].actor
        self.assertEqual(actor.pose, (*point['position'], point['orientation']))
        for action in ('chat_with_npc_begin', 'chat_with_npc_end'):
            await self.rpc(action, dict(npc_id=eid, npc_no=number))
            self.assertIs(self.role.view.dialog_npc, actor if action.endswith('begin') else None)
        self.assertEqual(self.creates[self.peer, self.peer.raw.space_id, number], 1)
        return guid

    async def test_canghai_tower_cold_coach_reentry_reset_and_jinling(self):
        await self.open_at(6, '潮落听风', 15417)
        await self.advance()
        tid, number = self.active()
        self.assertEqual(number, 15418)
        landing = self.tw.get('tasks', 15417)['finish_space_position']
        self.assertLess(math.dist(self.peer.raw.xyz, landing), .01)
        await self.contact(15111, 2, 15236, b'Npc')
        first = self.peer.raw.space_id
        await self.restart()
        self.assertEqual(self.active(), (tid, number))
        self.assertNotEqual(self.peer.raw.space_id, first)
        self.assertEqual([t[0] for t in self.peer.teleports], [15111])
        self.assertLess(math.dist(self.peer.raw.xyz, landing), .01)
        guid = await self.contact(15111, 2, 15236, b'Npc')
        await self.rpc('apply_quit_space')
        await self.land(23)
        self.assertNotIn(guid, self.peer.scene_objects)

        # P11767: the first leg names map_no_to_world_space[18].space_no.
        proxy = story.drama_world(self.tw, 15111)
        self.assertEqual(proxy, 13)
        stand, _ = coach.coach_stand_point(coach.coaches(self.tw, proxy)[0])
        await self.rpc('apply_enter_space', proxy, b'', dict(FLAGS, position=list(stand)))
        await self.land(15111)
        self.assertLess(math.dist(self.peer.raw.xyz, landing), .01)
        await self.rpc('apply_exit_space')
        await self.land(23)

        # P12105 resets this same task, then navigation can repeat the request.
        answer = await self.rpc('abandon_task', tid.encode(), back='abandon_task_back')
        self.assertEqual(answer, [1, 0, {'task_no': number}, 0])
        await self.land(15111)
        self.assertEqual(self.active(), (tid, number))
        guid = await self.contact(15111, 2, 15236, b'Npc')
        count = len(self.peer.teleports)
        await self.rpc('apply_enter_space', 15111, b'', FLAGS)
        self.assertFalse(self.peer.has_rpc('rpc_enter_space_back'))
        self.assertEqual(len(self.peer.teleports), count)
        self.assertNotIn(proxy, [t[0] for t in self.peer.teleports])
        await self.advance()
        self.assertEqual(self.active()[1], 15419)
        self.assertEqual(await self.contact(15111, 2, 15236, b'Npc'), guid)
        await self.advance()
        self.assertNotIn(guid, self.peer.scene_objects)
        self.assertEqual(self.peer.raw.map_no, 23)
        while self.active()[1] != 6020:
            await self.advance()
        await self.advance()
        self.assertEqual((self.peer.raw.map_no, self.active()[1]), (7, 6002))
        self.assertEqual(self.experience(), (9, 3600))
        await self.stop()

    async def test_yunmeng_answer_actor_is_private_and_removed_at_successor(self):
        await self.open_at(3, '杏林问药', 2342)
        self.assertFalse(self.creates[self.peer, self.peer.raw.space_id, 2120])
        await self.advance()
        tid, number = self.active()
        self.assertEqual(number, 2343)
        await self.contact(19286, 149, 2120, b'BattleNpc')
        await self.restart()
        self.assertEqual(self.active(), (tid, number))
        self.assertEqual(self.peer.raw.map_no, 19286)
        self.assertNotIn(19286, self.server.world.visits.instances)
        await self.rpc('apply_quit_space')
        await self.land(8)
        for scene, sid, flags in ((19286, self.peer.raw.space_id, FLAGS), (22004, b'', FLAGS),
                                  (19286, b'', dict(FLAGS, not_has_map_change=2))):
            error = await self.rpc('apply_enter_space', scene, sid, flags, back='rpc_enter_space_back')
            self.assertEqual(error, [scene, ERR_ENTER_SPACE_OF_INVALID_SPACENO, {}])
            self.assertEqual(self.peer.raw.map_no, 8)
        wrong = self.tw.get('scene_info', 8)['entrance']
        await self.rpc('apply_enter_space', 19286, b'', dict(FLAGS, position=list(wrong)))
        await self.land(19286)
        self.assertLess(math.dist(self.peer.raw.xyz, self.tw.get('tasks', 2340)['fetch_space_position']), .01)
        guid = await self.contact(19286, 149, 2120, b'BattleNpc')
        await self.rpc('try_transfer_to_task_inst', tid.encode())
        self.assertEqual(await self.contact(19286, 149, 2120, b'BattleNpc'), guid)

        # A second real socket has no quest. Check a denied request, then
        # place the observer at the identical point to test visibility itself.
        raw = await self.client().__aenter__()
        await raw.login(self.config.users[1])
        await raw.enter(await raw.create('谷中客'))
        other = Traveller(raw)
        self.stack.push_async_callback(other.close)
        await other.call('apply_enter_space', 19286, b'', FLAGS)
        await other.sync()
        self.assertEqual(other.expect_rpc('rpc_enter_space_back')[:2],
                         [19286, ERR_ENTER_SPACE_OF_INVALID_SPACENO])
        world = self.server.world
        observer = world.players[raw.entity.guid]
        async with observer.lock:
            await chapter._teleport_locked(world, observer, 19286, self.role.actor.body.position)
        await other.sync()
        await raw.send(raw.movement(*raw.xyz, yaw=raw.yaw, speed=0))
        await other.sync()
        self.assertFalse(observer.pending)
        self.assertNotEqual(self.peer.raw.space_id, raw.space_id)
        async with observer.lock:
            await world.flush_owner(observer)
            candidates = world.candidates(19286, viewer=observer)
            self.assertFalse(any(a.template == 2120 for a in candidates.values()))
        await other.sync()
        self.assertNotIn(self.role.actor.guid, other.nearby)
        self.assertEqual(self.creates[other, raw.space_id, 2120], 0)
        self.assertNotIn(guid, other.scene_objects)
        await self.advance()
        self.assertEqual(self.active()[1], 2344)
        self.assertNotIn(guid, self.peer.scene_objects)
        self.assertEqual(self.creates[self.peer, self.peer.raw.space_id, 2120], 1)
        await self.contact(19286, 153, 2124, b'BattleNpc')
        await self.restart()
        self.assertEqual(self.active()[1], 2344)
        await self.contact(19286, 153, 2124, b'BattleNpc')
        await self.stop()
