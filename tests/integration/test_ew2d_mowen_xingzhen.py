"""TW 63.1.1.79 server-only draft. Real TCP, disposable SQLite, no Android."""
from contextlib import asynccontextmanager
import math
from unittest.mock import patch

from hjyy.services import chapter, chapter_rules, guides, p8_renwuzhi as story
from tests.integration import test_wave10a_story_motion as motion
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import read_prop


class PersonaWire(Loopback):
    enter = motion.Stories.enter
    land = motion.Stories.land
    walk = motion.Stories.walk
    advance = motion.Stories.advance
    animation = motion.Stories.animation

    @asynccontextmanager
    async def transfer_batch(self, peer, role):
        handle = peer._handle
        packets = []

        def record(method, msg):
            handle(method, msg)
            if not packets and (method != 11 or msg.method.md5 != b'on_teleport_out'):
                return
            if len(packets) < 3:
                packets.append((len(peer.raw.history), msg))

        with patch.object(peer, '_handle', record):
            yield
            await peer.wait_for(lambda: len(packets) == 3, desc='owner pose after teleport')
        (start, out), (_, entry), (end, update) = packets
        # Include even notices filtered out by the peer's background reader.
        self.assertEqual(peer.raw.history[start - 1:end], [11, 11, 8])
        self.assertEqual(entry.method.md5, b'on_teleport_in')
        dest, _, xyz, yaw = read_prop(entry.param)
        self.assertEqual(read_prop(out.param), [dest])
        peer.raw.check_transfer_pose(update, xyz, yaw)
        self.assertEqual(update.pos[0], role.actor.transform())

    async def movie_transfer(self, peer, role, number, successor):
        row = self.tw.get('tasks', number)
        room = self.tw.get('scene_info', self.tw.get('tasks', successor)['parallel_universes'])
        old = self.active(role, number)
        self.assertEqual(peer.raw.map_no, row['parallel_universes'])
        old_space = peer.raw.space_id

        # TaskService:101–111 reads slot 1 of the owner's CustomListType.
        def tracked():
            return peer.props[chapter.TASKS].get(chapter.CURRENT, [b'', b''])[1]

        await peer.call('rpc_change_current_task', [tracked(), old.encode()])
        # The projection may already track this task while its INSERT is
        # still queued. Drain that callback before capturing the movie batch.
        await peer.call('time_sync', number)
        await peer.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == number)
        self.assertEqual(tracked(), old.encode())
        events = []
        handle = peer._handle

        def record(method, msg):
            handle(method, msg)
            if method == 12:
                events.append(('create', msg.name))
            if method != 11:
                return
            name = msg.method.md5.decode()
            # Inspect the owner projection at the instant of each callback.
            # Visibility sends DELETE inside its batch, outside session.reply.
            if name == 'task_event_from_server':
                tid, info, action, keys = read_prop(msg.param)
                item = peer.props[chapter.TASKS].get(tid.decode(), {})
                events.append((action, info['task_no'], item.get('No'), item.get('state'),
                               bool(peer.props[chapter.FINISHED].get(number)), keys))
            elif name in ('finish_task_back', 'on_teleport_out', 'on_teleport_in'):
                events.append(name)

        peer.inbox.clear()
        with patch.object(peer, '_handle', record):
            async with self.transfer_batch(peer, role):
                await self.animation(peer, old, number)
                await peer.call('sa_logger_cg_action', dict(cg_id=row['animation_no'][0]))
                dest, space, xyz, yaw = await peer.wait_rpc('on_teleport_in')
        self.assertEqual(events, [
            (chapter.MODIFY, number, number, chapter.DOING, False, [chapter_rules.CUTSCENE.encode()]),
            (chapter.DELETE, number, number, 4, True, []),
            'finish_task_back',
            (chapter.INSERT, successor, successor, chapter.DOING, True, []),
            'on_teleport_out', 'on_teleport_in',
        ])
        self.assertEqual(peer.take('on_teleport_out'), [[dest]])
        self.assertEqual(dest, room['space_no'])
        self.assertNotEqual(old_space, space)
        self.assertLess(math.dist(xyz, row.get('finish_space_position', room['entrance'])), .001)
        self.assertAlmostEqual(yaw, room['orientation'], places=5)
        next_id = self.active(role, successor)
        self.assertNotIn(old, peer.props[chapter.TASKS])
        self.assertEqual(tracked(), next_id.encode())
        # Only visible story nodes append to the two route lists. The
        # first room transition and the return differ here, not in RPC order.
        route = peer.props[story.TASK_ROOT]['stories'][row['persona_id']]
        visible = number in self.tw.get('renwuzhi_task_story', row['persona_id'])['show_task']
        self.assertEqual(route['continue_task_no'], successor)
        for field in ('finish_task', 'now_route'):
            self.assertEqual(number in route[field], visible)
        self.assertFalse(peer.scene_objects)
        self.assertTrue(role.pending)
        # WorldLoad:638–640 may request local movement during navigation
        # fallback. This pair alone is not a confirmed arrival.
        await self.keyword_call(peer, 'start_local_move', space_id=space)
        await self.keyword_call(peer, 'stop_local_move', pos=list(room['entrance']), b=True)
        await self.rpc(peer, 'message_board_get_msg', b'', back='rpc_message_board_event')
        self.assertTrue(role.pending)
        await peer.confirm_arrival()
        await peer.wait_for(lambda: not role.pending)
        return next_id

    async def test_first_room_cold_resume_and_return_from_jiangnan(self):
        peer, role = await self.new_peer(0, level=129, school=3)
        self.assertEqual(await self.rpc(peer, 'renwuzhi_task_start', 1, back='renwuzhi_task_start_back'),
                         [0, {}])
        number = self.tw.get('renwuzhi_task_story', 1)['show_task'][0]
        await self.enter(peer, role, number, number)
        for expected in (42261, 42182, 42184):
            number = await self.advance(peer, role, number)
            self.assertEqual(number, expected)
        tid = await self.movie_transfer(peer, role, number, 42185)
        room = peer.raw.map_no
        self.assertEqual(room, 21045)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.active(role, 42185), tid)
        # P7959–7960: after reconnect the owner requests the room from Jinling.
        await self.arrive(peer, role, 7)
        peer.inbox.clear()
        flags = dict(call_from_client=True, not_has_map_change=True)
        async with self.transfer_batch(peer, role):
            entry = await self.rpc(peer, 'apply_enter_space', room, b'', flags, back='on_teleport_in')
        self.assertEqual(entry[0], room)
        self.assertEqual(peer.take('on_teleport_out'), [[room]])
        self.assertLess(math.dist(entry[2], self.tw.get('scene_info', room)['entrance']), .001)
        self.assertFalse(peer.seen('task_event_from_server'))
        await peer.confirm_arrival()
        await peer.wait_for(lambda: not role.pending)
        number = 42185
        seen = set()
        while number != 42198:
            self.assertNotIn(number, seen)
            seen.add(number)
            number = await self.advance(peer, role, number)
        self.assertEqual(peer.raw.map_no, 21046)
        await self.movie_transfer(peer, role, number, 42199)

    async def test_card_save_and_guide_end_are_independent_across_restarts(self):
        peer, role = await self.new_peer(0, level=129, school=3)
        drag = self.tw.get('guider_task', 1081)
        section = drag['period']
        first, last = self.tw.get('guider_section', section)['period_range']
        quest = self.tw.get('guider_task', first)['related_task_id']
        # Set up only the completed quest chain and its real school box.
        history = {}
        number = self.tw.get('beginner_treasury_task', 18)['initiating_task']
        while number != quest:
            self.assertNotIn(number, history)
            history[number] = True
            number, = self.tw.get('tasks', number)['post_task']
        history[quest] = True
        await self.edit(role, lambda state: state[chapter.FINISHED].update(history))
        school = self.base(role)['school']
        box, = self.tw.get('tasks', quest)['reward_stuff_by_school_no'][school - 1]
        key = await self.grant(role, box)
        await peer.call(guides.START, section)
        for step in range(first, drag['id']):
            await peer.call(guides.STEP, section, step, 1)
            await peer.call(guides.STEP, section, step, 0)
        await peer.call(guides.STEP, section, drag['id'], 1)
        await peer.wait_for(lambda: role.guide_progress.active == (section, drag['id']))
        self.assertFalse(list(story._iter_cards(peer.props[story.CARDS_ROOT])))
        code = await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
        self.assertEqual(code[:2], [1, 0])
        cards = {v['No']: k for k, v in story._iter_cards(peer.props[story.CARDS_ROOT])}
        priority = next(row[1:] for row in self.tw.get('renwuzhi_consts', 1)['priority'] if row[0] == school)
        plan = {cards[no]: slot for slot, no in enumerate(priority, 1)}
        self.assertEqual(len(plan), story.EQUIP_PLAN_SLOT_NUM)
        save = 'rpc_renwuzhi_card_plan_save'
        self.assertEqual(await self.rpc(peer, save, 1, plan, 0, back=save + '_back'), [0])
        gid, = [k for k, v in peer.props['guides'].items() if isinstance(v, dict) and v['No'] == section]
        self.assertFalse(peer.props['guides'][gid]['is_finished'])
        self.assertEqual(role.guide_progress.active, (section, drag['id']))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertFalse(peer.props['guides'][gid]['is_finished'])
        self.assertTrue(plan.items() <= peer.props[story.CARDS_ROOT]['equip_plans'][1].items())
        # Guider.end_task:780–787 sends finish before the last step(False).
        await peer.call(guides.START, section)
        for step in range(first, last + 1):
            await peer.call(guides.STEP, section, step, 1)
            if self.tw.get('guider_task', step).get('end_mark'):
                self.assertEqual(await self.rpc(peer, guides.FINISH, section, back='guide_finish_back'),
                                 [section])
                self.assertTrue(peer.props['guides'][gid]['is_finished'])
            await peer.call(guides.STEP, section, step, 0)
        finished = dict(peer.props['guides'][gid])
        await peer.call(guides.FINISH, section)
        self.assertEqual(await self.rpc(peer, save, 1, plan, 0, back=save + '_back'), [0])
        self.assertFalse(peer.seen('guide_finish_back'))
        self.assertFalse([k for k in self.server.gaps.counts if k[0] == 'guide'])
        await self.restart()
        peer, _ = await self.resume(0)
        self.assertEqual(peer.props['guides'][gid], finished)
        root = peer.props[story.CARDS_ROOT]
        self.assertEqual(root['current_plan'], 1)
        self.assertTrue(plan.items() <= root['equip_plans'][1].items())
