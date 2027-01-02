"""TW 63.1.1.79 server-only draft. Disposable SQLite and two local TCP clients."""
import asyncio
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b3_scene_interact as scene, day_play, dyeing, mall
from hjyy.services.task_items import NORMAL_BAG, item_entries
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.integration import test_engine_e2_combat as live


class World(Loopback):
    def watch(self, *methods):
        coop.IDX_MAP.update({calculate_rpc_index(n): n for n in methods})

    async def pair(self, area, pos=None):
        owner, role = await self.new_peer(0, school=4)
        other, peer = await self.new_peer(1, school=4)
        if area != role.actor.body.spaceno:
            await self.arrive(owner, role, area, pos)
            await self.arrive(other, peer, area, pos)
        await other.wait_for(lambda: role.actor.guid in other.nearby)
        await owner.wait_for(lambda: peer.actor.guid in owner.nearby)
        return owner, role, other, peer

    async def walk(self, client, player, point):
        # Real PositionInfo from the authored map entrance. Do not assign a
        # pose, create an AOI member or modify the travel clock in the fixture.
        if not client.props['move_data']['run_mode']:
            await client.call('rpc_run_set_mode', 1)
            await client.wait_for(lambda: client.props['move_data']['run_mode'] == 1)
        speed = client.props['move_data']['speed']
        start = player.actor.body.position
        length = math.dist(start, point)
        steps = math.ceil(length / (player.travel.limits.burst / 2))
        for step in range(1, steps + 1):
            target = [a + (b - a) * step / steps for a, b in zip(start, point)]
            await asyncio.sleep(length / steps / speed)
            await client.raw.send(client.raw.movement(*target, speed=speed))
        await client.wait_for(lambda: math.dist(player.actor.body.position, point) < .01)
        await client.raw.send(client.raw.movement(*point, speed=0))
        self.assertFalse(client.transforms)

    async def purchase(self, client, role, kind, row):
        entry = mall.lookup(self.tw, kind, row)
        no = day_play.split_bound(entry['stuff_no'], self.tw)[0]
        self.assertEqual(await self.rpc(client, 'mall_buy', kind, row, 1, back='rpc_mall'),
                         [b'buy', 0, dict(type_no=kind, No=row, count=1)])
        return next(k for k, v in item_entries(self.snapshot(role)[NORMAL_BAG]) if v['No'] == no)

    async def use(self, client, key):
        result = await self.rpc(client, 'rpc_use_stuff', key, back='rpc_stuff_operation_back')
        self.assertEqual(result[:2], [1, 0], result)

    async def test_train_at_natural_spawn_across_restart(self):
        owner, role, other, peer = await self.pair(10)
        back = 'rpc_interactcom_ride_get_space_back'
        err, reply = await self.rpc(owner, 'interactcom_ride_get_space', 10, back=back)
        self.assertEqual(err, 0)
        row = self.tw.get('com_wild_animal', 4)
        spawn = reply['data'][str(row['no'])]
        self.assertEqual(len(spawn), 2)
        point = min((p for _, p in spawn), key=lambda p: math.dist(p, role.actor.body.position))
        self.assertGreater(math.dist(point, role.actor.body.position), row['interact_distance'])
        await asyncio.gather(self.walk(owner, role, point), self.walk(other, peer, point))

        def animal(client):
            return next((eid for kind, eid, props in client.scene_objects.values()
                         if kind == b'BattleNpc' and props.get('No') == row['battle_npc_no']), None)

        await owner.wait_for(lambda: animal(owner) and animal(other))
        wire = animal(owner)
        self.assertEqual(wire, animal(other))
        catch = 'rpc_interactcom_try_catch'
        # Spend actual stamina before any reservation. The second player
        # cannot finish eight answers within the remaining JP time budget.
        roll = self.tw.get('jump_cost', f'{peer.actor.body.school}_roll_1')['id']
        for _ in range(3):
            await live.Realtime.cast(self, other, peer, roll)
            await self.rpc(other, 'rpc_server_jump_cost_by_roll', back='rpc_client_jump_on_syn_info')
            await live.Realtime.end(self, other, peer, roll)
        budget = other.props['jump']['JP'] * row['qili_rate']
        self.assertLess(budget, (row['take_times_right']-1) * row['question_refresh_times'])
        self.assertNotEqual((await self.rpc(other, catch, wire, back=catch+'_back'))[0], 0)
        self.assertEqual((await self.rpc(owner, catch, wire, back=catch+'_back'))[:2], [0, wire])
        self.assertNotEqual((await self.rpc(other, catch, wire, back=catch+'_back'))[0], 0)
        self.watch('rpc_interactcom_tame_back')
        self.assertEqual(await self.rpc(owner, 'interactcom_tame_success_and_notify',
                                        back='rpc_interactcom_tame_back'), [108723])
        choose = 'rpc_interactcom_try_tame'
        for i in range(row['take_times_right']):
            if i:
                await asyncio.sleep(row['question_refresh_times'])
            self.assertEqual(await self.rpc(owner, choose, 1 + i % 2, back=choose+'_back'), [0, i+1])
            if not i:
                self.assertEqual(await self.rpc(owner, choose, 1, back=choose+'_back'), [108722, 1])
        self.assertEqual(await self.read_event(owner, 'rpc_interactcom_tame_back'), [0])
        self.assertEqual(await self.rpc(owner, 'interactcom_tame_success_and_notify',
                                        back='rpc_interactcom_tame_back'), [108723])
        self.assertEqual(self.item_count(role, row['collect_stuff']), 1)
        await other.wait_for(lambda: not animal(other))
        key = next(k for k, v in item_entries(self.snapshot(role)[NORMAL_BAG])
                   if v['No'] == row['collect_stuff'])
        for no in row['teacher_stuff']:
            await self.grant(role, no)
        before = int(time.time())
        self.assertEqual(await self.rpc(owner, 'tame_horse_tame', key, back='rpc_tame_horse_tame_back'),
                         [0, key.encode()])
        deadline = self.snapshot(role)['tame_horse'][key]['deadline_ts']
        self.assertIn(deadline - row['teacher_time'], range(before, int(time.time()) + 1))
        self.assertEqual(row['teacher_time'], 24 * 3600)
        self.assertNotIn('tame_horse', other.nearby[role.actor.guid])
        await self.restart()
        owner, role = await self.resume(0)
        self.assertEqual(self.snapshot(role)['tame_horse'][key]['deadline_ts'], deadline)
        for no in row['teacher_stuff']:
            self.assertEqual(self.item_count(role, no), 0)
        trained = row['teacher_suc_stuff']
        self.assertEqual(self.item_count(role, trained), 0)
        # Advance only the job service's wall clock, never the capture timer.
        with patch.object(scene, 'time', SimpleNamespace(time=lambda: deadline, monotonic=time.monotonic)):
            await owner.wait_for(lambda: self.item_count(role, trained) == 1)
        self.assertEqual(self.item_count(role, row['collect_stuff']), 0)
        self.assertFalse(self.snapshot(role)['tame_horse'])
        trained_key = next(k for k, v in item_entries(self.snapshot(role)[NORMAL_BAG]) if v['No'] == trained)
        await self.use(owner, trained_key)
        self.assertIn(self.tw.get('stuff_items', trained)['horse_change'], owner.props['mounts_data']['has_mounts'])

    async def test_outfit_sales_dyes_expiry_and_relog(self):
        owner, role, other, _ = await self.pair(74)
        self.watch('equips_do_event', 'rpc_notice_pop')
        await self.edit(role, lambda s: s['base'].update(diamond=10000, silver=1000000))
        before = self.snapshot(role)
        for row in (47, 48):
            response = await self.rpc(owner, 'mall_buy', 3, row, 1, back='rpc_mall')
            self.assertNotEqual(response[1], 0)
            self.assertEqual((await self.read_event(owner, 'rpc_notice_pop'))[0], 152216)
        for root in ('base', NORMAL_BAG, 'mall_data', 'equip_views'):
            self.assertEqual(self.snapshot(role)[root], before[root])
        # Row 3 is the female 采莲令冠. Its unlock_stuff_no excludes the
        # male shape selected for the two 武当 peers above.
        buyer, yunmeng = await self.new_peer(2, school=3)
        await self.edit(yunmeng, lambda s: s['base'].update(silver=300000))
        for row, view in ((53, 3003), (3, 181)):
            key = await self.purchase(buyer, yunmeng, 3, row)
            source = self.snapshot(yunmeng)[NORMAL_BAG][key]['No']
            duration = self.tw.get('stuff_items', source)['add_time_num'] * 86400
            start = int(time.time())
            await self.use(buyer, key)
            event, = await self.read_event(buyer, 'equips_do_event')
            self.assertEqual(event['data']['No'], view)
            end = buyer.props['equip_views']['has_views'][str(view)]
            self.assertLessEqual(start + duration, end)
            self.assertLessEqual(end, int(time.time()) + duration)
        self.assertEqual(self.base(yunmeng)['silver'], 0)
        params = [.25, .5, .75]
        for ids, views in (((110, 111), [1115, 1116]), ((37, 38), [190, 191])):
            for row, view in zip(ids, views):
                key = await self.purchase(owner, role, 3, row)
                await self.use(owner, key)
                event, = await self.read_event(owner, 'equips_do_event')
                self.assertEqual((event['event'], event['data']['No']), (1, view))
            response, = await self.rpc(owner, 'rpc_dress_equip_view', views, 0, back='equips_do_event')
            self.assertEqual(response['event'], 2)
            public = other.nearby[role.actor.guid]
            shirt = views[1]
            color = dyeing.render(self.tw, self.base(role), shirt, params)[2]
            material, count = dyeing.cost(self.tw.get('cloth_color', shirt),
                                          self.base(role)['body_type'], color)
            await self.grant(role, material, count)
            response, = await self.rpc(owner, 'rpc_equip_view_dyeing', shirt, 0, params,
                                       back='equips_do_event')
            self.assertEqual(response['event'], 9)
            self.assertEqual(self.item_count(role, material), 0)
            await other.wait_for(lambda: 'dyeing_color' in public['equip_views'].get(str(shirt), {}))
            visible = public['equip_views']
            self.assertEqual(visible['dress_views'], {'6': views[0], '7': shirt})
            self.assertEqual(visible[str(shirt)]['dyeing_color'], list(color))
            self.assertNotIn('dyeing', visible)
            self.assertNotIn('has_views', visible)
            self.assertTrue(visible[str(shirt)]['dyeing_param'])
        await self.restart()
        owner, role = await self.resume(0)
        other, _ = await self.resume(1)
        await other.wait_for(lambda: role.actor.guid in other.nearby)
        visible = other.nearby[role.actor.guid]
        self.assertIn('dyeing_color', visible['equip_views']['191'])
        end = max(self.snapshot(role)['equip_views']['has_views'].values())
        async with role.lock:
            await self.world.outfits.expire(self.world, role, end)
        await other.wait_for(lambda: not visible['equip_views']['dress_views'])
        self.assertNotIn('191', visible['equip_views'])
        await self.rpc(owner, 'rpc_dress_equip_view', [1115, 1116], 0, back='equips_do_event')
        await other.wait_for(lambda: '1116' in visible['equip_views'])
        self.assertIn('dyeing_param', visible['equip_views']['1116'])
        await self.rpc(owner, 'rpc_take_off_equip_view', [1115], 0, back='equips_do_event')
        await self.restart()
        owner, role = await self.resume(0)
        self.assertEqual(owner.props['equip_views']['dress_views'], {'7': 1116})
        self.assertEqual(self.snapshot(role)['equip_views']['has_views'], {1115: -1, 1116: -1})
        self.assertEqual(set(self.snapshot(role)['equip_views']['dyeing']), {1116})

    async def test_invitation_requires_received_offer_and_real_confirmation(self):
        owner, role, other, peer = await self.pair(5)
        invite = 'rpc_show_action_state_request'
        self.watch(invite)
        await owner.call('rpc_attach_action_start', other.raw.entity.id, 4)
        action, request = await self.read_event(other, invite)
        self.assertEqual(request, dict(errcode=0, data=dict(id=owner.raw.entity.id,
                                                          nickname=self.base(role)['nickname'].encode())))
        self.assertTrue(self.tw.get('action_infos', action)['couple_accept'])
        self.assertFalse(owner.props.get('attach_action'))
        await other.call('action_state_reply_disagree', request['data']['id'], action)
        await other.call('action_state_reply_agree', request['data']['id'], action)
        await other.call('time_sync', 0)
        await self.read_event(other, 'client_sync')
        self.assertFalse(other.props.get('attach_action'))
        await owner.call('rpc_attach_action_start', other.raw.entity.id, 4)
        action, request = await self.read_event(other, invite)
        await other.call('action_state_reply_agree', request['data']['id'], action)
        for who, partner in ((owner, peer), (other, role)):
            await who.wait_for(lambda: who.props.get('attach_action', {}).get('action_id') == 4)
            self.assertEqual(who.props['attach_action']['follower_id'], partner.session.entity.wire_id)
        await owner.call('attach_action_set_node', 'hold_idle')
        await other.wait_for(lambda: other.nearby[role.actor.guid]['attach_action']['node_name'] == b'hold_idle')
        await other.call('rpc_attach_action_end')
        await owner.wait_for(lambda: not owner.props['attach_action']['action_id'])

    async def test_local_chair_map_shared_toy_and_relogin(self):
        serial = 200001
        pos = self.tw.get('spaces.s5.interactPointStuff', serial)['position']
        owner, role, other, peer = await self.pair(5, pos)
        query = 'rpc_interactcom_get_spaceid_pos_multi'
        async def points(client, key):
            err, response = await self.rpc(client, query, 5, [key], back=query+'_back')
            self.assertEqual(err, 0)
            return list(response['data'][key].values())
        chairs, = await points(owner, '54_1')
        self.assertTrue(any(math.dist(p, pos) < .01 for p in chairs))
        sit = 'rpc_interactcom_sit_down_by_no'
        back = 'rpc_interactcom_sit_down_back'
        self.assertEqual(await self.rpc(owner, sit, serial, list(pos), back=back), [0])
        self.assertEqual(await self.rpc(other, sit, serial, list(pos), back=back), [209933])
        await owner.call('rpc_change_interactcom_stat', 1)
        self.assertEqual(await self.rpc(owner, 'rpc_interactcom_stand_up',
                                        back='rpc_interactcom_stand_up_back'), [0])
        await self.arrive(owner, role, 5, self.tw.get('spaces.s5.interactPointStuff', 1)['position'])
        await self.arrive(other, peer, 5, role.actor.body.position)
        # A paid personal torch is not a shared toy, even in the same AOI.
        torch = await self.grant(role, 903001)
        await owner.call('rpc_interactcom_use_stuff', torch, list(role.actor.body.position))
        def personal():
            return next((eid for kind, eid, data in owner.scene_objects.values()
                         if kind == b'InteractComEntity' and data.get('No') == b'13_1'
                         and data.get('com_serial_id') == 0), None)
        await owner.wait_for(personal)
        self.assertFalse(any(eid == personal() for _, eid, _ in other.scene_objects.values()))
        await owner.call('direct_destroy_interactcom_entity', personal())
        await owner.wait_for(lambda: not personal())
        no = 369095
        old = await self.grant(role, no)
        result, = await self.rpc(owner, 'tianji_collect_toy', no, back='tianji_toy_do_event')
        self.assertEqual(result['errcode'], 1)
        self.assertNotIn(old, self.snapshot(role)[NORMAL_BAG])
        key = next(k for k, v in item_entries(self.snapshot(role)['toy_stuffs_data']) if v['No'] == no)
        point = list(role.actor.body.position)
        await other.call('rpc_interactcom_use_toy_stuff', key, point)
        self.assertEqual(await points(other, '21035_1'), [])
        await owner.call('rpc_use_toy_stuff', key)
        await owner.call('rpc_interactcom_use_toy_stuff', key, point)
        def toy(client):
            return next((eid for kind, eid, data in client.scene_objects.values()
                         if kind == b'InteractComEntity' and data.get('No') == b'21035_1'), None)
        await other.wait_for(lambda: toy(other) and toy(owner))
        self.assertEqual(toy(owner), toy(other))
        placed, = await points(other, '21035_1')
        self.assertEqual(len(placed), 1)
        self.assertLess(math.dist(placed[0], point), .01)
        self.assertEqual(await self.rpc(owner, 'rpc_interactcom_sit_down', toy(owner), point+[0], 0,
                                        back=back), [0])
        self.assertEqual(await self.rpc(other, 'rpc_interactcom_sit_down', toy(other), point+[0], 0,
                                        back=back), [209933])
        await owner.call('rpc_change_interactcom_stat', 2)
        await owner.wait_for(lambda: owner.props['interactcom']['stat'] == 2)
        await self.restart()
        owner, role = await self.resume(0)
        self.assertIn(key, self.snapshot(role)['toy_stuffs_data'])
        self.assertFalse(owner.props['interactcom']['chair_info'])
        await self.arrive(owner, role, 5, tuple(point))
        self.assertEqual(await points(owner, '21035_1'), [])
        await owner.call('rpc_use_toy_stuff', key)
        await owner.call('rpc_interactcom_use_toy_stuff', key, point)
        await owner.wait_for(lambda: toy(owner))

    async def ride(self, client, no, slot):
        self.watch('sync_by_id')
        await client.call('rpc_dress_mount_by_No', no, slot)
        await client.call('rpc_mount_ride')
        _, _, packet = await client.wait_rpc('sync_by_id', lambda a: a[:2] == [client.raw.entity.id, 41])
        self.assertEqual(packet[0]['e_c'], 0)
        self.assertEqual(packet[0]['model_id'], self.tw.get('ride_data', no)['model'])

    async def test_saddle_from_mall_invite_leave_and_relog(self):
        owner, role, other, peer = await self.pair(5)
        await self.edit(role, lambda s: s['base'].update(diamond=10000))
        for row in (1, 16):
            await self.use(owner, await self.purchase(owner, role, 4, row))
        self.assertEqual(owner.props['mounts_data']['has_saddles'], {1: -1})
        self.assertFalse(owner.props['mounts_data']['dress_mounts'])
        await self.ride(owner, 2, 1)
        invite = 'rpc_couple_ride_invite_other'
        reply = 'rpc_couple_ride_invite_back'
        self.assertEqual(await self.rpc(owner, invite, other.raw.entity.id, back=reply), [{'e_c': 111011}])
        response = await self.rpc(owner, 'rpc_mount_equip_saddle', 2, 1, back='rpc_mount_equip_saddle_back')
        self.assertEqual(response[0], 0)
        self.watch('rpc_couple_ride_got_invitation')
        self.assertEqual(await self.rpc(owner, invite, other.raw.entity.id, back=reply), [{'e_c': 0}])
        leader, = await self.read_event(other, 'rpc_couple_ride_got_invitation')
        self.assertEqual(leader, owner.raw.entity.id)
        self.assertEqual(await self.rpc(other, 'rpc_couple_ride_reply_invitation', leader, 1,
                                        back='rpc_couple_ride_reply_back'), [{'e_c': 0}])
        self.assertEqual(other.props['mount']['couple_riding_master'], leader)
        await other.call('rpc_couple_ride_leave_riding')
        await other.wait_for(lambda: not other.props['mount']['couple_riding_master'])
        await owner.wait_for(lambda: not owner.props['mount'].get('couple_riding_followers'))
        await self.restart()
        owner, role = await self.resume(0)
        self.assertEqual(owner.props['mounts_data']['dressed_mount_saddles'], {2: 1})
        self.assertEqual(owner.props['mounts_data']['has_saddles'], {1: -1})

    async def test_water_boost_navigation_and_flight(self):
        owner, role, other, _ = await self.pair(5)
        public = other.nearby[role.actor.guid]
        for no in (206029, 206108, 206049):
            await self.use(owner, await self.grant(role, no))
        await owner.call('rpc_jump_chg_water', 2, 5)
        await owner.wait_for(lambda: owner.props['jump']['InDeepWater'])
        notice = await self.rpc(owner, 'rpc_mount_ride', back='rpc_notice_pop')
        self.assertIn('水上', notice[1][0].decode())
        await self.ride(owner, 16, 2)
        normal = owner.props['attr']['SPD_RIDE_FAST']
        method, reply = 'mount_speed_up', 'rpc_mount_speed_up'
        self.assertEqual(await self.rpc(owner, method, back=reply), [0, {}])
        boosted = owner.props['attr']['SPD_RIDE_FAST']
        self.assertGreater(boosted, normal)
        await other.wait_for(lambda: public['attr']['SPD_RIDE_FAST'] == boosted)
        self.assertNotEqual((await self.rpc(owner, method, back=reply))[0], 0)
        x, y, z = role.actor.body.position
        await asyncio.sleep(.25)
        await owner.raw.send(owner.raw.movement(x+5, y, z, speed=20))
        await owner.wait_for(lambda: math.dist(role.actor.body.position, (x+5, y, z)) < .01)
        await owner.wait_for(lambda: owner.props['attr']['SPD_RIDE_FAST'] == normal,
                             timeout=self.tw.get('ride_data', 16)['max_acc_time'] + 2)
        await other.wait_for(lambda: public['attr']['SPD_RIDE_FAST'] == normal)
        await owner.raw.send(owner.raw.movement(x+6, y, z, speed=20))
        await owner.wait_for(lambda: math.dist(role.actor.body.position, (x+6, y, z)) < .01)
        self.assertEqual(owner.transforms, [])
        await owner.call('rpc_jump_chg_water', 1, 5)
        await owner.wait_for(lambda: not owner.props['mount']['is_riding'])
        await self.ride(owner, 87, 1)
        native = owner.props['attr']['SPD_RIDE_FAST']
        await owner.call('rpc_check_change_move_speed', True)
        await owner.wait_for(lambda: owner.props['attr']['SPD_RIDE_FAST'] > native)
        await owner.raw.send(owner.raw.movement(x+7, y, z, speed=11))
        await owner.wait_for(lambda: math.dist(role.actor.body.position, (x+7, y, z)) < .01)
        await owner.call('rpc_check_change_move_speed', False)
        await owner.wait_for(lambda: owner.props['attr']['SPD_RIDE_FAST'] == native)
        self.assertEqual(owner.transforms, [])
        await owner.call('rpc_mount_down', '')
        await self.ride(owner, 43, 1)
        # Player movement is not pulled back by ground-mount height checks.
        await owner.raw.send(owner.raw.movement(x+7, y+2, z, speed=10))
        await owner.wait_for(lambda: abs(role.actor.body.position[1] - (y+2)) < .01)
        self.assertEqual(owner.transforms, [])
        await owner.call('rpc_ride_fly_up')
        await other.wait_for(lambda: public['mount'].get('is_flying'))
        for i in range(1, 5):
            await asyncio.sleep(.21)
            await owner.raw.send(owner.raw.movement(x+7, y+2*i, z, speed=10))
        await owner.wait_for(lambda: abs(role.actor.body.position[1] - y - 8) < .01)
        self.assertEqual(owner.transforms, [])
        await owner.call('rpc_ride_fly_down')
        await owner.wait_for(lambda: not owner.props['mount']['is_flying'])
