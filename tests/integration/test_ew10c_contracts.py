"""TW 63.1.1.79. Local TCP and disposable SQLite, server-only draft."""
import asyncio
from unittest.mock import AsyncMock, patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (beginner_treasury, chapter, chapter_rules as rules, p8_renwuzhi,
                           p9_zongpai, scletter, story_engine)
from hjyy.services.task_items import BAG, item_entries
from hjyy.sync.schema import View
from tests.integration.lv129_support import Loopback, coop
from tests.unit.test_p9b_zongpai_cap129 import paths


class Contracts(Loopback):
    async def test_cold_face_already_worn_survives_consumed_item_and_sold_out(self):
        from tests.integration.test_ew9c_quest_bath_currency import FaceFlow
        from hjyy.services import p8_mingge
        from hjyy.services.task_items import NORMAL_BAG

        number = 14803
        seller = self.tw.get('tasks', number)
        wear, = seller['post_task']
        item, = seller['seller_stuff_no']
        offer, = self.tw.get('npcshop_stuffs', item)['items_no']
        face = self.tw.get('stuff_items', item)['face_id']
        peer, role = await self.new_peer(0, school=6, level=10)
        # Reproduce the old save with the real buy, use and equip RPCs, delaying
        # only the new automatic settlement until after the simulated cold login.
        with patch.object(chapter, 'settle_ready_locked', AsyncMock()):
            await self.edit(role, lambda state: FaceFlow.stage_exchange(self, state, number))
            tid = self.active(role, number)
            await self.arrive(peer, role, 7, self.tw.get('spaces.s7.npc', 394)['position'])
            await self.rpc(peer, 'npcshop_buy', offer, 1, back='rpc_npcshop')
            iid, = [k for k, v in item_entries(peer.props[NORMAL_BAG]) if v['No'] == item]
            await self.rpc(peer, 'rpc_use_stuff', iid, back='rpc_stuff_operation_back')
            slot = p8_mingge.face_slot(self.tw, face)
            await peer.call('character_equip_face', slot, face)
            await peer.wait_for(lambda: peer.props['character']['equip_faces'].get(slot) == face)
            self.assertNotIn(iid, peer.props[NORMAL_BAG])
            self.assertEqual(peer.props[chapter.TASKS][tid]['seller_stuff_num'][item], 1)
            await self.restart()
        peer, role = await self.resume(0)
        await peer.wait_for(lambda: peer.props[chapter.FINISHED].get(wear))
        self.assertTrue(peer.props[chapter.FINISHED][number])
        self.assertEqual(peer.props['npcshop_data'][offer]['count'], 1)
        self.assertNotIn(iid, peer.props[NORMAL_BAG])

    async def test_same_school_letter_across_restart_and_concurrent_signatures(self):
        number = 21469
        row = self.tw.get('tasks', number)
        school, = row['school_no']
        route = next(list(dict(route)) for route in paths(school, p9_zongpai.CHANGE)
                     if number in dict(route))

        def stage(state):
            state[chapter.TASKS].clear()
            state[chapter.FINISHED] = dict.fromkeys(route[:route.index(number)], True)
            tid = chapter._start(state[chapter.TASKS], number)
            # An EW9 scalar is not evidence that any schoolmate actually signed.
            state[chapter.TASKS][tid][rules.GAMEPLAY] = rules.play_quota(row)

        owner, role = await self.new_peer(0, school=school, level=89)
        await self.edit(role, stage)
        tid = self.active(role, number)
        self.assertNotIn(rules.GAMEPLAY, self.snapshot(role)[chapter.TASKS][tid])
        pid = role.session.entity.wire_id
        peers = [await self.new_peer(i, school=school) for i in range(1, 9)]
        foreign, _ = await self.new_peer(9, school=6)

        async def call(peer, action, *args):
            name = 'rpc_scletter_' + action
            return await self.rpc(peer, name, pid, *args, back=name)

        for name in ('chat_rpc_receive_chat_message', 'task_event_from_server', 'finish_task_back'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        data = dict(entity_id=pid, c='school', school_id=school, school_letter=True,
                    letter_msg=self.tw.get('scletter_setting', 1)['talk_text'])
        self.assertEqual((await call(peers[0][0], 'post', data))[0], scletter.BAD_POST)
        code, posts = await call(owner, 'post', data)
        self.assertEqual((code, posts[0]['ID'], posts[0]['replies']), (0, pid, {}))
        notice, = await peers[0][0].wait_rpc('chat_rpc_receive_chat_message',
                                            lambda a: a[0].get('school_letter'))
        self.assertEqual((notice['entity_id'], notice['school_id']), (pid, school))
        self.assertFalse(foreign.has_rpc('chat_rpc_receive_chat_message',
                                         lambda a: a[0].get('school_letter')))
        self.assertEqual((await call(owner, 'reply', 1))[0], scletter.SELF)
        self.assertEqual((await call(foreign, 'reply', 1))[0], scletter.BAD_POST)
        self.assertEqual((await call(foreign, 'refresh'))[0], scletter.BAD_POST)
        self.assertEqual((await call(owner, 'post', data))[0], scletter.CHAT_ERROR)
        self.assertEqual((await call(peers[0][0], 'reply', 1))[0], 0)
        await self.restart()
        owner, role = await self.resume(0)
        peers = [await self.resume(i) for i in range(1, 9)]
        self.assertEqual(owner.props[chapter.TASKS][tid][rules.PLAY_TIMES], {scletter.GAME: 1})
        self.assertNotIn('scletter_data', role.actor.properties.snapshot(View.OBSERVER))
        self.assertEqual((await call(peers[0][0], 'reply', 1))[0], 0)
        code, posts = await call(peers[0][0], 'refresh')
        self.assertEqual(code, 0)
        signer = peers[0][1].session.entity.wire_id
        self.assertEqual(list(posts[0]['replies']), [signer])
        self.assertEqual(posts[0]['replies'][signer]['pid'], signer)
        replies = await asyncio.gather(*(call(peer, 'reply', 1) for peer, _ in peers[1:7]))
        self.assertTrue(all(code == 0 for code, _ in replies))
        result = await self.rpc(owner, 'finish_task', tid, back='finish_task_back')
        self.assertEqual(result[:2], [0, rules.REQUIRED[rules.GAMEPLAY]])
        self.assertEqual(owner.props[chapter.TASKS][tid][rules.PLAY_TIMES], {scletter.GAME: 7})
        code, posts = await call(peers[7][0], 'reply', 1)
        self.assertEqual((code, len(posts[0]['replies'])), (0, 8))
        done = await owner.wait_rpc('finish_task_back', lambda a: a[-1] == tid.encode())
        self.assertEqual(done[:2], [True, 0])
        self.assertTrue(self.active(role, row['post_task'][0]))
        self.assertEqual(self.snapshot(role)['scletter_data'], {'posts': {}})

    async def test_all_five_delivery_steps_and_single_mail(self):
        peer, role = await self.new_peer(0, level=120)
        chain = beginner_treasury.chains(self.tw)[beginner_treasury.guides(self.tw)[29054]]
        self.assertEqual(tuple(chain), tuple(range(29052, 29057)))
        await self.edit(role, lambda state: beginner_treasury._start(state, self.tw, chain[0]))
        for number in chain:
            row = self.tw.get('tasks', number)
            tid = self.active(role, number)
            if row.get('letter_no'):
                await self.objective(peer, tid, 'finish_task_open_letter', rules.LETTER)
            else:
                scene = row['task_npc_world']
                point, = story_engine.npc_points(self.tw, scene, row['finish_npc_no'])
                if role.actor.body.spaceno != scene:
                    await self.arrive(peer, role, scene, point)
                else:
                    await self.move_to(role, point)
                await self.objective(peer, tid, 'finish_npc_dialog', rules.DIALOG)
            await self.finish(peer, tid)
            self.assertTrue(peer.props[chapter.FINISHED][number])
            items = [item['No'] for _, item in item_entries(self.snapshot(role).get(BAG, {}))]
            self.assertEqual(items.count(414006), int(number == 29053))
        from hjyy.services import mail
        messages = await self.world.app.db.chat(mail.store.list_emails, role.session.char.id.hex(),
                                                mail.SYS_EMAIL, 0)
        self.assertEqual(sum(m['template_no'] == 1571 for m in messages), 1)

    async def test_persona_requires_three_correct_answers(self):
        peer, role = await self.new_peer(0, level=40)
        number = 25569
        row = self.tw.get('tasks', number)
        sid = p8_renwuzhi._story_id(self.tw, number)

        def stage(state):
            p8_renwuzhi.task_start(state, self.tw, sid)
            story = state[p8_renwuzhi.TASK_ROOT]['stories'][sid]
            p8_renwuzhi._accept(state, self.tw, story, number)

        await self.edit(role, stage)
        tid = self.active(role, number)
        await self.arrive(peer, role, row['parallel_universes'])
        for ratio in (0., 1/3, 2/3):
            await peer.call('finish_task_normal_question', tid, ratio)
            back = await self.rpc(peer, 'finish_task', tid, back='finish_task_back')
            self.assertNotEqual(back[1], 0)
            self.assertNotIn(rules.NORMAL_Q, self.snapshot(role)[chapter.TASKS][tid])
        await self.objective(peer, tid, 'finish_task_normal_question', rules.NORMAL_Q, 1.)
        self.assertEqual(peer.props[chapter.TASKS][tid][rules.NORMAL_Q], 1)


class SchoolShop(Loopback):
    async def test_purchase_without_finish_npc_replaces_the_same_loop_id(self):
        from tests.integration.test_ew5a_tails_shield_cycle import Lessons

        first = self.tw.get('tasks', 21315)
        peer, role, tid = await Lessons.accept(self, first['no'])
        scene = first['task_npc_world']
        point, = story_engine.npc_points(self.tw, scene, first['finish_npc_no'])
        await self.arrive(peer, role, scene, point)
        await self.objective(peer, tid, 'finish_npc_dialog', rules.DIALOG)
        await Lessons.advance(self, peer, tid)
        row = self.tw.get('tasks', first['post_task'][0])
        point, = story_engine.npc_points(self.tw, scene, row['seller_id'])
        await self.move_to(role, point)
        item, = row['seller_stuff_no']
        goods, = (g for g in self.tw.rows['npcshop_items'].values() if g['prop_equip_no'] == item)
        await self.edit(role, lambda d: d['base'].update(gold=goods['price']))
        self.changes.clear()
        reply = await self.rpc(peer, 'npcshop_buy', goods['goods_no'], 1, back='rpc_npcshop')
        self.assertEqual(reply[1], 0)
        await peer.wait_for(lambda: peer.props[chapter.TASKS][tid]['No'] == row['post_task'][0])
        self.assertEqual([event[0] for event in self.changes],
                         [chapter.MODIFY, chapter.DELETE, chapter.INSERT])
        self.assertNotIn(row['no'], peer.props[chapter.FINISHED])
