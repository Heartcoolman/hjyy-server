"""TW 63.1.1.79. Loopback TCP and disposable SQLite. server-only draft."""
from dataclasses import replace
import math

from hjyy.services import bath, chapter, chapter_rules as rules
from tests.integration import test_ew6c_story_shops_growth as story
from hjyy.protocol.rpc_index import calculate_rpc_index
from tests.integration.lv129_support import Loopback, coop


def events(peer, tid):
    return [(args[2], args[-1]) for name, args in peer.inbox
            if name == 'task_event_from_server' and args[0] == tid.encode()]


def track_events():
    for name in ('task_event_from_server', 'finish_task_back'):
        coop.IDX_MAP[calculate_rpc_index(name)] = name


class BathFlow(Loopback):
    checkpoint = story.Opening.checkpoint

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def test_all_public_first_chapter_steps_on_relogin(self):
        saved = []
        for index, number in enumerate((2831, 2832, 2341, 2372, 2373, 2395, 2396, 19291)):
            row = self.tw.get('tasks', number)
            _, role = await self.new_peer(index, school=row['school_no'][0], level=9)
            saved.append((number, await self.checkpoint(role, number)))
        await self.restart()
        for index, (number, tid) in enumerate(saved):
            with self.subTest(number=number):
                peer, role = await self.resume(index)
                row = self.tw.get('tasks', number)
                dest = row.get('parallel_universes') or row['fetch_space_no']
                await peer.call('loading_completed', {})
                await peer.wait_for(lambda: peer.raw.map_no == dest, desc=str(number))
                await peer.confirm_arrival()
                self.assertEqual(self.active(role, number), tid)
                self.assertFalse(self.world.visits.is_dungeon(dest))

    async def test_perfume_consumption_rejection_and_cooldown(self):
        from time import time
        from hjyy.services.task_items import NORMAL_BAG, item_entries

        peer, role = await self.new_peer(0, school=3, level=7)
        spot, place = next(iter(self.tw.rows['bath_place'].items()))
        await self.arrive(peer, role, place['map_id'], place['bath_pos'])
        perfume, = self.tw.get('tasks', 2830)['reward_stuffs_no'][:1]
        coke, = [n for n, r in self.tw.rows['bath_perfume'].items() if r['item_type'] == bath.COKE]

        def supplies(state):
            for no in (perfume, coke):
                self.world.normal_items.grant(state, no, 1)

        def quantity(no):
            return sum(row['wc'] for _, row in item_entries(peer.props[NORMAL_BAG])
                       if row['No'] == no)

        async def request(name, *args):
            result, = await self.rpc(peer, name, *args, back='bath_do_event')
            return result['errcode']

        await self.edit(role, supplies)
        self.assertEqual(await request('bath_request_use_coke', coke), bath.NO_CD)
        self.assertEqual(quantity(coke), 1)
        self.assertEqual(await request('bath_equip_perfume', perfume), bath.OK)
        self.assertEqual(quantity(perfume), 1)
        self.assertEqual(await request('bath_enter', spot), bath.OK)
        self.assertEqual(quantity(perfume), 0)
        self.assertEqual(peer.props['bath']['current_perfume'], perfume)
        self.assertEqual(await request('bath_perfume_request', perfume, spot), bath.PERFUME_CD)
        async with role.lock:
            role.bath_session = replace(role.bath_session, deadline=0)
            await bath.tick_locked(self.world, role)
        await self.read_event(peer, 'bath_do_event')
        deadline = peer.props['bath']['next_bath_time']
        self.assertGreater(deadline, int(time()))
        self.assertEqual(await request('bath_enter', spot), bath.IN_CD)
        self.assertEqual(await request('bath_request_use_coke', coke), bath.OK)
        self.assertEqual(quantity(coke), 0)
        self.assertEqual(peer.props['bath']['next_bath_time'],
                         deadline - self.tw.get('bath_perfume', coke)['debuff_time'])
        async with role.lock:
            role.perfume_expiry = int(time())
            await bath.tick_locked(self.world, role)
        await peer.wait_for(lambda: peer.props['bath']['current_perfume'] == 0)

    async def test_cold_ew9_gameplay_snapshot_resumes_without_another_bath(self):
        _, role = await self.new_peer(0, school=3, level=7)
        tid = await self.checkpoint(role, 2832)
        await self.edit(role, lambda d: d[chapter.TASKS][tid].update(finish_gameplay=1))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props[chapter.TASKS][tid][rules.PLAY_TIMES], {25: 1})
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: peer.raw.map_no == 8)
        await peer.confirm_arrival()
        await peer.wait_for(lambda: peer.props[chapter.FINISHED].get(2832))
        self.assertTrue(self.active(role, 2370))

    async def test_public_school_landing_bath_and_cold_restart(self):
        track_events()
        peer, role = await self.new_peer(0, school=3, level=7)
        tid = await self.checkpoint(role, 2832)
        await self.restart()
        peer, role = await self.resume(0)
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: peer.raw.map_no == 8, desc='public pool map')
        await peer.confirm_arrival()
        self.assertEqual(self.active(role, 2832), tid)
        self.assertFalse(self.world.visits.is_dungeon(8))
        self.assertEqual(self.world.visits.instances[8], peer.raw.space_id)
        self.assertLess(math.dist(role.actor.body.position, self.tw.get('tasks', 2830)['finish_space_position']), .01)

        async def enter():
            event, = await self.rpc(peer, 'bath_enter', 1, back='bath_do_event')
            return event

        self.assertEqual((await enter())['errcode'], bath.REGION)
        await self.arrive(peer, role, 8, self.tw.get('tasks', 2831)['target_position'])
        await peer.call('finish_task_gameplay', tid, 25)
        result = await self.rpc(peer, 'finish_task', tid, back='finish_task_back')
        self.assertNotEqual(result[1], 0)
        self.assertEqual(await enter(), dict(event=bath.ENTER, errcode=0))
        self.assertTrue(peer.props['bath']['is_bathing'])
        self.assertEqual((await enter())['errcode'], bath.ALREADY)
        stop, = await self.rpc(peer, 'bath_interrupt', back='bath_do_event')
        self.assertEqual(stop, dict(event=bath.INTERRUPT, errcode=0))
        self.assertNotIn(rules.GAMEPLAY, self.snapshot(role)[chapter.TASKS][tid])
        self.assertEqual((await enter())['errcode'], 0)
        stop, = await self.read_event(peer, 'bath_do_event', timeout=8)
        self.assertEqual(stop['event'], bath.INTERRUPT)
        self.assertEqual(peer.props['bath']['is_bathing'], 0)
        self.assertEqual(peer.props[chapter.TASKS][tid][rules.GAMEPLAY], 1)
        self.assertEqual(peer.props[chapter.TASKS][tid][rules.PLAY_TIMES], {25: 1})
        await peer.call('bath_interrupt')
        await peer.wait_for(lambda: peer.props[chapter.FINISHED].get(2832))
        follow = self.active(role, 2370)
        await peer.wait_for(lambda: events(peer, follow))
        self.assertEqual(events(peer, tid)[-2:], [
            (chapter.MODIFY, [rules.GAMEPLAY.encode(), rules.PLAY_TIMES.encode()]),
            (chapter.DELETE, [])])
        self.assertEqual(events(peer, follow)[0], (chapter.INSERT, []))
        self.assertFalse(peer.has_rpc('bath_do_event', lambda a: a[0]['errcode'] == bath.NOT_BATHING))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertNotIn(tid, peer.props[chapter.TASKS])
        self.assertTrue(self.active(role, 2370))


class FaceFlow(Loopback):
    def stage_exchange(self, data, number):
        from hjyy.services import p8_mingge, p9_jianghu_adventure as adventure
        from tests.unit.test_generic_main_story import ancestor_done

        tw, tasks = self.tw, data[chapter.TASKS]
        tasks.clear()
        row = tw.get('tasks', number)
        done = data[chapter.FINISHED] = {}
        if number in adventure.direct_exchanges(tw):
            done.update(dict.fromkeys(row['pre_task'], True))
        else:
            # Replay a real graph prefix and its branch, up to the seller.
            graphs, reverse = adventure._catalog(tw)
            idx = reverse[number]
            guide = adventure._selection_task(tw)
            done.update(dict.fromkeys(ancestor_done(tw, data['base']['school'], guide['pre_task'][0]), True))
            done[guide['no']] = True
            owner = data.setdefault('adventure', {})
            for ident in (adventure.SELECTION, idx):
                adventure._force(owner, tw.get('adventure', ident), 1798171200)
            cursor = tw.get('adventure', idx)['add_task_no']
            preset = tw.get('tasks', cursor)['choose_char_goal']
            chapter._start(tasks, guide['no'])
            self.assertEqual(p8_mingge.confirm_yushe(data, tw, preset)['error_code'], 0)
            tasks.clear()
            owner.setdefault('finally_finished', {})[adventure.SELECTION] = 1
            while cursor != number:
                done[cursor] = True
                options = graphs[idx][cursor]
                target = min(options)
                if len(options) > 1:
                    data.setdefault(adventure.JOURNAL, {}).setdefault('choice', {})[cursor] = target
                    data.setdefault(adventure.FAVOR, {}).setdefault('adventure_branch_tasks', {})[idx] = [target]
                cursor = target
        chapter._start(tasks, number)
        offer, = tw.get('npcshop_stuffs', row['seller_stuff_no'][0])['items_no']
        goods = tw.get('npcshop_items', offer)
        self.world.normal_items.grant(data, goods['currency_type'], goods['price'])

    async def test_six_exchanges_fast_use_wear_restart_and_settle(self):
        from hjyy.services import p8_mingge, shop
        from hjyy.services.task_items import NORMAL_BAG, item_entries

        track_events()
        saved = []
        for index, no in enumerate((14803, 14815, 14823, 14833, 14844, 18160)):
            peer, role = await self.new_peer(index, school=6, level=10)
            await self.edit(role, lambda data: self.stage_exchange(data, no))
            tid = self.active(role, no)
            row = self.tw.get('tasks', no)
            item, = row['seller_stuff_no']
            goods, = self.tw.get('npcshop_stuffs', item)['items_no']
            face = self.tw.get('stuff_items', item)['face_id']
            await self.arrive(peer, role, 7, self.tw.get('spaces.s7.npc', 394)['position'])
            buy = await self.rpc(peer, 'npcshop_buy', goods, 1, back='rpc_npcshop')
            self.assertEqual(buy[1], shop.OK)
            await peer.wait_for(lambda: peer.props[chapter.FINISHED].get(no))
            follow, = row['post_task']
            wear = self.active(role, follow)
            self.assertNotIn(tid, peer.props[chapter.TASKS])
            await peer.wait_for(lambda: events(peer, wear))
            self.assertEqual(events(peer, tid)[-2:], [(chapter.MODIFY, [b'seller_stuff_num']),
                                                     (chapter.DELETE, [])])
            self.assertEqual(events(peer, wear)[0], (chapter.INSERT, []))
            iid, = [k for k, v in item_entries(peer.props[NORMAL_BAG]) if v['No'] == item]
            used = await self.rpc(peer, 'rpc_use_stuff', iid, back='rpc_stuff_operation_back')
            self.assertEqual(used[:2], [1, 0])
            self.assertNotIn(iid, peer.props[NORMAL_BAG])
            self.assertEqual(self.active(role, follow), wear)
            slot = p8_mingge.face_slot(self.tw, face)
            await peer.call('character_equip_face', slot, face)
            await peer.wait_for(lambda: peer.props['character']['equip_faces'].get(slot) == face)
            await peer.wait_for(lambda: peer.props[chapter.FINISHED].get(follow))
            self.assertNotIn(wear, peer.props[chapter.TASKS])
            self.assertEqual(events(peer, wear)[-2:], [
                (chapter.MODIFY, [rules.GAMEPLAY.encode(), rules.PLAY_TIMES.encode()]),
                (chapter.DELETE, [])])
            again = await self.rpc(peer, 'npcshop_buy', goods, 1, back='rpc_npcshop')
            self.assertEqual(again[1], shop.LIMIT)
            saved.append((tid, row['post_task'][0], item, goods))

        await self.restart()
        for index, (tid, follow, item, goods) in enumerate(saved):
            peer, role = await self.resume(index)
            self.assertNotIn(tid, peer.props[chapter.TASKS])
            self.assertTrue(peer.props[chapter.FINISHED][follow])
            self.assertEqual(peer.props['npcshop_data'][goods]['count'], 1)
            self.assertFalse(any(v['No'] == item for _, v in item_entries(peer.props[NORMAL_BAG])))


class ObjectiveFlow(Loopback):
    async def test_missing_material_cannot_pay_and_task_letter_is_atomic(self):
        from hjyy.services import beginner_treasury, mail, task_materials

        peer, role = await self.new_peer(0, level=120)
        chain = beginner_treasury.chains(self.tw)[beginner_treasury.guides(self.tw)[29056]]

        def stage(data, no):
            data[chapter.TASKS].clear()
            data[chapter.FINISHED] = dict.fromkeys(chain[:chain.index(no)], True)
            key = chapter._start(data[chapter.TASKS], no)
            data[chapter.TASKS][key][rules.DIALOG] = True

        await self.edit(role, lambda data: stage(data, 29054))
        tid = self.active(role, 29054)
        result = await self.rpc(peer, 'finish_task', tid, back='finish_task_back')
        self.assertEqual(result[:2], [0, task_materials.SPECIAL])
        self.assertEqual(self.active(role, 29054), tid)
        await self.edit(role, lambda data: stage(data, 29056))
        tid = self.active(role, 29056)
        owner = role.session.char.id.hex()
        await self.finish(peer, tid)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertTrue(self.snapshot(role)[chapter.FINISHED][29056])
        messages = await self.world.app.db.chat(mail.store.list_emails, owner, mail.SYS_EMAIL, 0)
        letters = [m for m in messages if m['template_no'] == 1571]
        self.assertEqual(len(letters), 1)
        self.assertEqual(letters[0]['idempotency_key'], f'task:{owner}:{tid}:1571')

    async def test_eight_self_reports_rejected_and_all_right_question(self):
        from hjyy.services import p9_zongpai as school
        from tests.unit.test_p9b_zongpai_cap129 import paths

        def stage(data, no, kind):
            route = next(list(dict(route)) for route in paths(data['base']['school'], kind)
                         if no in dict(route))
            data[chapter.FINISHED] = dict.fromkeys(route[:route.index(no)], True)
            data[chapter.TASKS].clear()
            chapter._start(data[chapter.TASKS], no)
            if kind == school.ZONG:
                for slot in school.WUXUE_SLOTS:
                    data['skills'][data['skills']['slot'][slot]]['_level'] = self.tw.get(
                        'tasks', no)['skill_level']

        peer, role = await self.new_peer(0, school=6, level=89)
        await self.edit(role, lambda data: stage(data, 15473, school.CHANGE))
        tid = self.active(role, 15473)
        play, = self.tw.get('tasks', 15473)['task_play_finish']
        for _ in range(8):
            await peer.call('finish_task_gameplay', tid, play)
        attempt = await self.rpc(peer, 'finish_task', tid, back='finish_task_back')
        self.assertEqual(attempt[:2], [0, rules.REQUIRED[rules.GAMEPLAY]])
        self.assertNotIn(rules.GAMEPLAY, peer.props[chapter.TASKS][tid])
        self.assertNotIn(rules.PLAY_TIMES, peer.props[chapter.TASKS][tid])
        peer, role = await self.new_peer(1, school=3, level=89)
        await self.edit(role, lambda data: stage(data, 21447, school.ZONG))
        tid = self.active(role, 21447)
        await peer.call('finish_task_normal_question', tid, 0.)
        attempt = await self.rpc(peer, 'finish_task', tid, back='finish_task_back')
        self.assertEqual(attempt[:2], [0, rules.REQUIRED[rules.NORMAL_Q]])
        await self.objective(peer, tid, 'finish_task_normal_question', rules.NORMAL_Q, 1.)
        await self.finish(peer, tid)
