"""TW 63.1.1.79 server-only draft. Loopback RPCs with a disposable catalog and SQLite."""
from datetime import datetime
from itertools import count
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import guild, guild_sit, guild_tasks, story_engine
from hjyy.services.task_items import NORMAL_BAG, item_entries
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import game_frame, prop


class GuildLife(Loopback):
    async def found(self, force):
        self.peer, self.role = await self.new_peer(0, level=90, school=1)
        self.force = force
        name = 'rpc_guild_create_guild_back'
        coop.IDX_MAP[calculate_rpc_index(name)] = name
        self.assertEqual(await self.call('get_level_gift_bag', 90, back='rpc_get_level_gift'), [0, {}])
        # 105230 includes ten 502006 bags. Each opens rewards[10054] for 100000 copper.
        key, = [k for k, item in item_entries(self.state()[NORMAL_BAG]) if item['No'] == 502006]
        self.assertEqual((await self.call('rpc_use_stuff_multi', key, 10,
                                         back='rpc_stuff_operation_back'))[1], 0)
        cost = self.tw.get('guild_base', 1)['establish_cost']
        self.assertGreaterEqual(self.base(self.role)['gold'], cost)
        entity = self.peer.raw.entity
        packet = pb.AreaMessage(type=pb.AreaMessage.MT_CLIENT_GAME, id=entity.id, guid=entity.guid,
            method=pb.Md5OrIndex(index=calculate_rpc_index('rpc_guild_create_guild')),
            param=prop(dict(name='云中阁', intro='江海同游', force_id=self.force, gold_num=cost)))
        await self.peer.raw.send(game_frame(9, packet))
        self.assertEqual((await self.read_event(self.peer, name))[0], 0)
        self.gid = self.state()['guild']['gid']
        self.map = self.tw.get('loop_task', 5)['npc_space']
        # Move one real packet at a time, with a controlled interval only on the movement clock.
        ticks = count(time.monotonic() + 1, .5)
        self.enterContext(patch.object(player_avatar, 'time', SimpleNamespace(
            monotonic=lambda: next(ticks), time=time.time)))
        # Exercise the two-line World.candidates integration while runtime.py is owned elsewhere.
        candidates = self.world.candidates

        def scoped(scene_id=None, *, simulator=None, viewer=None):
            result = candidates(scene_id, simulator=simulator, viewer=viewer)
            if scene_id == self.map and viewer:
                result.update(guild.steward_candidates(self.world, viewer))
            return result

        self.enterContext(patch.object(self.world, 'candidates', scoped))

    def state(self):
        return self.snapshot(self.role)

    async def call(self, name, *args, back=None):
        return await self.rpc(self.peer, name, *args, back=back or name + '_back')

    async def walk(self, point):
        body = self.role.actor.body
        origin = body.position
        distance = math.dist(origin, point)
        if distance < .01:
            return
        steps = math.ceil(distance / min(1.8, self.role.travel.limits.burst * .8))
        yaw = math.atan2(point[0] - origin[0], point[2] - origin[2])
        before = self.server.counters['rejected_moves']
        for i in range(1, steps + 1):
            pos = [a + (b - a) * i / steps for a, b in zip(origin, point)]
            await self.peer.raw.send(self.peer.raw.movement(*pos, yaw=yaw, speed=0 if i == steps else 4))
        await self.peer.wait_for(lambda: math.dist(body.position, point) < .01 or
                                 self.server.counters['rejected_moves'] > before, desc=f'walk to {point}')
        self.assertEqual(self.server.counters['rejected_moves'], before, (origin, point, body.position))

    async def travel(self, scene, tid='5'):
        if self.role.actor.body.spaceno != scene:
            if scene == self.map:
                await self.peer.call('apply_enter_space', scene, self.gid, {})
            else:
                await self.peer.call('try_transfer_to_task_inst', tid)
            await self.peer.wait_for(lambda: self.peer.raw.map_no == scene,
                                     desc=f'travel to {scene}, {self.server.gaps.counts}')
            await self.peer.confirm_arrival()
            self.assertFalse(self.role.pending)

    async def npc(self, scene, no, tid='5'):
        await self.travel(scene, tid)
        point = story_engine.npc_points(self.tw, scene, no)[0]
        await self.walk(point)
        if scene == self.map:
            await self.peer.wait_for(lambda: any(fields.get('No') == no for kind, _, fields
                                     in self.peer.scene_objects.values() if kind == b'Npc'),
                                     desc=f'resident {no}')

    async def test_steward_and_tenth_chest_survive_restart(self):
        await self.found(4)
        await self.travel(self.map)
        self.assertFalse((await self.call('start_to_play_cycled_task', 5, -1,
                                          back='start_to_play_back'))[0])
        await self.npc(self.map, 10002)
        self.assertEqual(await self.call('start_to_play_cycled_task', 5, -1,
                                         back='start_to_play_back'), [True, 0])
        self.assertEqual(self.state()['tasks_data']['5']['No'], 11023)
        await self.npc(self.map, 10003)
        await self.peer.call('talk_with_other_npc', '5')
        self.assertEqual((await self.call('finish_task', '5'))[:2], [True, 0])

        await self.meditate()
        await self.restart()
        self.peer, self.role = await self.resume(0)
        self.assertEqual(self.state()['tasks_data']['5']['No'], 11024)
        self.check_chest()

    async def meditate(self):
        hall = guild_sit.hall(self.world)
        now = datetime.now(guild_sit.TW).replace(hour=19, minute=15, second=0, microsecond=0).timestamp()
        hall.clock = lambda: now
        seat, code = await self.call('rpc_guild_sit_get_pos')
        self.assertEqual(code, 0)
        await self.walk(self.tw.get('guild_sit_position', seat)['position'])
        self.assertEqual(await self.call('rpc_guild_sit_on'), [seat, 0])
        for _ in range(10):
            now += self.tw.get('guild_sit_config', 588)['reward_gap_time']
            await guild_sit.expire(self.world)
            await guild_sit.expire(self.world)
        self.check_chest()

    def check_chest(self):
        self.assertEqual(self.state()['guild']['guild_sit_rewards'], {'230094': 10, '230102': 1})
        self.assertEqual([(i['wrap_count'], i['bind']) for _, i in item_entries(self.state()[NORMAL_BAG])
                          if i['No'] == 505758], [(1, 1)])

    async def fight(self, tid, row):
        scene = row['special_monsters_world']
        await self.travel(scene, tid)
        await self.walk(row['special_monsters_pos'][0][0])
        for _ in range(150):
            task = self.state()['tasks_data'][tid]
            if guild_tasks.ring_ready(self.tw, task, row, self.role.actor.body):
                return
            def mobs():
                return [m for k, m in self.role.view.private_monsters.items()
                        if k[0] == tid and m.body.died is None and m.guid in self.role.view.members]
            if not mobs():
                await self.peer.wait_for(mobs, desc=str((task, self.server.gaps.counts, [
                    (k, m.body.attrs.get('HP'), m.body.died) for k, m in self.role.view.private_monsters.items()])))
            targets = [m.entity.wire_id for m in mobs()]
            xyz, yaw = list(self.role.actor.body.position), self.role.actor.body.yaw
            token = self.role.combat.last_tid + 1
            await self.call('combat_skill_begin',
                            [yaw, xyz, b'', 0, targets[0], b'', 0, 1, 101, token, [], b'', []],
                            back='rpc_combat_skill_begin_succ')
            await self.peer.call('combat_hit', token + 1,
                                 [101, 10101, xyz, yaw, [[e] for e in targets], targets[0]],
                                 dict(client_hit_ts=0, discard_entities_data=[]))
            await self.keyword_call(self.peer, 'combat_skill_start_cd', skill_id=[101])
            await self.peer.call('rpc_combat_skill_end', [101, 0, token + 1])
            await self.peer.wait_for(lambda: self.role.combat.cast is None, desc='skill end')
        self.fail((row['no'], self.state()['tasks_data'][tid], self.server.gaps.counts))

    async def step(self, tid):
        item = self.state()['tasks_data'][tid]
        row = self.tw.get('tasks', item['No'])
        if row.get('talk_npc_no'):
            await self.npc(row['find_space_no'], row['talk_npc_no'], tid)
            await self.peer.call('talk_with_other_npc', tid)
        elif row.get('event_npc_no'):
            await self.travel(row['event_npc_world'], tid)
            await self.walk(row['event_npc_pos'])
            result = await self.call('try_finish_task_event', tid, back='finish_task_event_back')
            self.assertEqual(result[:2], [True, 0])
        elif row.get('kill_special_monsters_no'):
            await self.fight(tid, row)
        elif row.get('normal_stuffs_no'):
            await self.npc(row['receiver_space_id'], row['receiver_id'])
            await self.bank_hand(item)
            await self.npc(row['task_npc_world'], row['finish_npc_no'])
        else:
            self.fail(item)
        self.assertEqual((await self.call('finish_task', tid))[:2], [True, 0], item)

    async def bank_hand(self, item):
        # Supply boundary: only the second member gets an unbound medicine fixture.
        # The founder has no initial assets and uses the actual shared bank RPCs.
        helper, supplier = await self.new_peer(1, level=90)
        for peer, method, params in (
                (helper, 'rpc_guild_join', {'guild_id_list': [self.gid]}),
                (self.peer, 'rpc_guild_reply_request', {'pid': helper.raw.entity.id, 'op': 1})):
            back = method + '_back'
            coop.IDX_MAP[calculate_rpc_index(back)] = back
            await self.keyword_call(peer, method, **params)
            self.assertEqual((await self.read_event(peer, back))[0], 0)
        (no, amount), = item[guild_tasks.NEED].items()
        key = await self.grant(supplier, no, amount)
        put = 'rpc_guild_add_stuff_to_bank'
        hand = 'rpc_guild_task_hand_stuff_from_bank'
        kind = self.tw.get('guild_bank_stuffs', no)['bank_type']
        slot = helper.raw.entity.id + b'_' + str(no).encode()
        self.assertEqual((await self.rpc(helper, put, key, 1, back=put + '_back'))[0], 0)
        self.assertNotEqual((await self.call(hand, slot))[0], 0)
        self.assertEqual(await self.scalar('SELECT SUM(quantity) FROM p12_bank_lots'), 1)
        self.assertEqual((await self.rpc(helper, put, key, amount - 1, back=put + '_back'))[0], 0)
        self.assertNotEqual((await self.call(hand, b'invalid'))[0], 0)
        power = self.tw.get('guild_op_permission', 100)['cangku_power']
        auth = 'rpc_guild_bank_set_authority'
        earned = self.base(self.role)['guild_dkp']
        self.assertEqual((await self.call(auth, kind, power, earned + 1))[0], 0)
        self.assertEqual((await self.call(hand, slot))[0], 162495)
        self.assertEqual(await self.scalar('SELECT SUM(quantity) FROM p12_bank_lots'), amount)
        self.assertEqual((await self.call(auth, kind, power, earned))[0], 0)
        self.assertEqual((await self.call(hand, slot))[0], 0)
        self.assertTrue(self.state()['tasks_data']['5']['finish_hand_in_npc'])
        self.assertEqual(await self.scalar('SELECT COUNT(*) FROM p12_bank_lots'), 0)
        self.assertNotEqual((await self.call(hand, slot))[0], 0)
        self.assertEqual(self.item_count(self.role, no), 0)

    async def test_rings_force_71(self):
        await self.found(14)
        await self.rings()

    async def test_rings_force_70(self):
        await self.found(4)
        await self.rings()

    async def rings(self):
        self.assertEqual((await self.call('rpc_guild_take_task'))[0], 110058)
        combat_times = count(0, .21)
        clock = SimpleNamespace(time=lambda: time.time() + next(combat_times))
        handler = self.routes.by_name['combat_hit'].handler
        self.enterContext(patch.dict(handler.__globals__, time=clock))
        for i in range(5):
            await self.npc(self.map, 10002)
            self.assertEqual(await self.call('start_to_play_cycled_task', 5, -1,
                                             back='start_to_play_back'), [True, 0])
            while '5' in self.state()['tasks_data']:
                await self.step('5')
            self.assertEqual(self.state()['cycled_tasks_data']['5']['total_cnt'], i + 1)

        take = 'rpc_guild_take_task'
        self.assertEqual((await self.call(take))[0], 0)
        tid = str(self.tw.get('forces_info', self.force)['guild_force_task'])
        self.assertEqual((await self.call(take))[0], guild_tasks.FORCE_ACTIVE)
        for _ in range(2):
            await self.step(tid)
        self.assertNotIn(tid, self.state()['tasks_data'])
        self.assertEqual(self.state()['cycled_tasks_data'][tid]['total_cnt'], 1)
        self.assertEqual(self.state()['forces']['force_task_num'], 0)
        await self.travel(self.map)
        await self.meditate()
        await self.restart()
        self.peer, self.role = await self.resume(0)
        self.check_chest()
        self.assertEqual(self.state()['forces']['forces_num'][self.force], [0, 60])
        initial = self.tw.get('forces_player_init', self.force)['new_value']
        self.assertEqual(self.state()['forces']['forces_score'][self.force], initial + 10)
        self.assertEqual(self.state()['cycled_tasks_data']['5']['total_cnt'], 5)
        self.assertEqual(await self.scalar('SELECT COUNT(*) FROM p12_bank_lots'), 0)
