"""TW 63.1.1.79 server-only draft. One Shaolin character, disposable SQLite.

serve_lab.py --pure disables the Jinling skip, trial money and synthetic kill
rewards. auto_chapter issues the real quest instances, starting with 15229.
Only game time advances. TCP, SQLite, the AI and asyncio deadlines run normally.
"""
import asyncio
import math
import time
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.app import Server
from hjyy.protocol.entity_id import new_id
from hjyy.services import chapter_rules as rules
from hjyy.services import airborne, chapter, coach, day_play, movement, story_engine
from hjyy.services.task_items import BAG, NORMAL_BAG, item_entries
from hjyy.sync.equipment import BAG as GEAR
from hjyy.sync.equipment import WORN
from hjyy.sync.schema import View
from tests.e2e.chapter_case import ChapterCase
from tests.e2e.support import OfflineTest
from tests.integration.test_dungeon_coop import IDX_MAP
from tests.integration.test_wave1f_openworld import FieldPeer
from tests.simulator.client import CHARACTER
from tests.unit.test_generic_main_story import position_for_objective

MONDAY = datetime(2026, 12, 7, 5, tzinfo=day_play.TZ)
WALLET = ('gold', 'silver', 'free_diamond', 'diamond')


class Traveller(FieldPeer):
    """Wait for the simulator time echo behind the previous RPC or movement frame."""

    def __init__(self, raw):
        self.echo = asyncio.Event()
        self.retired = {}
        super().__init__(raw)

    def _handle(self, method, msg):
        super()._handle(method, msg)
        if method == 11:
            name, args = self.inbox[-1]
            if name == 'task_event_from_server' and args[2] == chapter.DELETE:
                # The final progress is visible to the client's DELETE handler
                # before the immediately following removal packet.
                tid = args[0].decode()
                if tid in self.props['tasks_data']:
                    self.retired[tid] = self.props['tasks_data'][tid]
            if name == 'client_sync' and args[0] == 900001:
                self.echo.set()

    async def sync(self):
        self.echo.clear()
        await self.raw.call('time_sync', time.time())
        await asyncio.wait_for(self.echo.wait(), 5)


class ShaolinJourney(OfflineTest):
    school = 2
    character_name = '少林行者'

    async def asyncSetUp(self):
        loop = asyncio.get_running_loop()
        self.addCleanup(loop.set_debug, loop.get_debug())
        loop.set_debug(False)  # Thousands of real movement frames in an isolated loop.
        self.config = replace(self.config, framework=True, share_avatars=True, travel_checks=True,
                              chat_tariff=True,
                              catalog_items=True, spaceno=74, tick_seconds=.035, auto_chapter=True,
                              jinling_trial=False, skip_intro_rewards=False,
                              trial_charge_enabled=False, draft_kill_rewards=False)
        self.now = MONDAY.timestamp()
        self.enterContext(patch.dict(IDX_MAP))
        self.enterContext(patch('time.time', lambda: self.now))
        # Travel budgets, arrival deadlines and gathering bars use monotonic seconds.
        # Never replace time.monotonic in asyncio or the TCP transport.
        clock = SimpleNamespace(time=time.time, monotonic=time.time)
        for module in ('gateway.session', 'entities.player_avatar', 'services.actions',
                       'services.runtime', 'services.visits', 'services.qinggong', 'services.combat',
                       'services.task_collection', 'services.visibility', 'services.chapter',
                       'entities.avatar_members.imp_movement', 'services.story_navigation'):
            self.enterContext(patch(f'hjyy.{module}.time', clock))
        self.completed = []
        self.boss_hits = {}
        self.custom = False

    async def boot(self, *, create=False):
        self.stack = await self.enterAsyncContext(AsyncExitStack())
        self.server = await self.stack.enter_async_context(Server(self.config))
        self.tw = self.server.world.tw
        IDX_MAP.update(self.server.gaps.names)
        raw = await self.client().__aenter__()
        try:
            roles = await raw.login(self.config.users[0])
            if create:
                self.assertEqual(roles, [])
                # Only the outgoing create_player form is changed.
                body = self.tw.get('school_show', self.school)['bodytype'][0]
                with patch.dict(CHARACTER, school=self.school, body_type=body):
                    self.pid = await raw.create(self.character_name)
            else:
                self.assertEqual([role['id'] for role in roles], [self.pid])
            await raw.enter(self.pid)
        except BaseException:
            await raw.__aexit__(None, None, None)
            raise
        raw.filter_notices = False
        self.peer = Traveller(raw)
        self.stack.push_async_callback(self.peer.close)
        self.props = self.peer.props
        self.role = self.server.world.players[raw.entity.guid]
        await self.rpc('loading_completed', {})
        await self.arrive()
        self.basic = self.tw.get('skill_panel', (self.school, 0))['default_skill']
        swings = {self.basic} | {n for n, row in self.tw.rows['avatar_skill_base'].items()
                                 if row.get('main_skill') == self.basic}
        self.cues = {n: [r['hit_point'] for r in self.tw.rows['hit_points'].values()
                         if r.get('skill_id') == n and r.get('damage_pct')] for n in swings}

    async def stop(self):
        await self.stack.aclose()  # Closes the socket, listener, watch tasks and SQLite handle.
        self.assertIsNone(self.peer._read_error)
        self.assertFalse(self.server.gaps.counts, self.server.gaps.counts)
        for name in ('unexpected_errors', 'rejected_sessions', 'rejected_moves'):
            self.assertEqual(self.server.counters[name], 0, name)

    def saved(self):
        # Compare full stored stacks, rolls, durability, skill levels and live task IDs.
        data = self.role.actor.properties.snapshot(View.STORE)
        roots = {WORN, GEAR, NORMAL_BAG, BAG, 'skills', 'tasks_data', 'tasks_finish_map', 'title'}
        roots.update(k for k in data if k.endswith('stuffs_data'))
        roots.update(('adventure', 'character', 'npcshop_data', 'npc_favor_data', 'p9_jianghu_state'))
        # A fresh connection lands at its saved public map entrance. Only
        # the last proximity sample changes when that position is reported.
        data.get('p9_jianghu_state', {}).pop('trap', None)
        totals = {k: data['base'].get(k, 0) for k in ('level', 'exp', *WALLET, 'com_token')}
        totals['bound_diamond'] = data['base'].get('festival_coins', {}).get(2000, 0)
        return totals, {k: data.get(k) for k in roots}

    async def restart(self):
        before = self.saved()
        await self.stop()
        self.assertTrue(self.config.database.is_file())
        await self.boot()
        self.assertEqual(self.saved(), before)

    async def rpc(self, name, *args, back=None):
        self.peer.inbox.clear()
        await self.peer.call(name, *args)
        await self.peer.sync()
        if back:
            return self.peer.expect_rpc(back)

    async def arrive(self):
        raw = self.peer.raw
        await raw.send(raw.movement(*raw.xyz, yaw=raw.yaw, speed=0))
        await self.peer.sync()
        self.assertFalse(self.role.pending)

    async def jump_to(self, dest, yaw):
        # StateJump:337/2113. For steep gaps the straight walk between
        # two task positions is not a ground path. Send a paid slow jump
        # with the model's actual apex, contact and two landing samples.
        body, limits = self.role.actor.body, self.role.travel.limits
        arc = airborne.slow_track(self.tw, body, 1)
        raw, origin = self.peer.raw, body.position
        self.now += airborne.RECOVERY_GRACE
        await self.rpc('rpc_jump_state_change', 337, list(origin), origin[1])
        await self.rpc('jump_change_land_state', 0)
        self.assertTrue(self.role.air.active)
        self.now += arc.duration / 2
        peak = (origin[0], origin[1] + arc.rise, origin[2])
        await raw.send(raw.movement(*peak, yaw=yaw, speed=0))
        await self.peer.sync()
        steps = math.ceil(math.dist(peak, dest) / (limits.burst * .9))
        for i in range(1, steps + 1):
            self.now += limits.burst / limits.max_speed
            xyz = [a + (b-a) * i / steps for a, b in zip(peak, dest)]
            await raw.send(raw.movement(*xyz, yaw=yaw, speed=0))
            await self.peer.sync()
        await self.rpc('rpc_jump_state_change', 2113, list(dest), dest[1])
        await self.rpc('jump_change_land_state', 1)
        self.now += movement.POSE_INTERVAL
        await raw.send(raw.movement(*dest, yaw=yaw, speed=0))
        await self.peer.sync()
        self.assertFalse(self.role.air.active)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.now += airborne.RECOVERY_GRACE

    async def walk(self, dest):
        start = self.role.actor.body.position
        length = math.dist(start, dest)
        steps = max(1, math.ceil(length / (self.role.travel.limits.burst * .95)))
        speed = self.tw.get('move_speed', 1)['run']
        yaw = math.atan2(dest[0] - start[0], dest[2] - start[2])
        raw = self.peer.raw
        rise = dest[1] - start[1]
        if abs(rise) > movement.GROUND_CLEARANCE + movement.GROUND_GRADE * math.dist(start[::2], dest[::2]):
            arc = airborne.slow_track(self.tw, self.role.actor.body, 1)
            hops = max(1, math.ceil(rise / (arc.rise - movement.ARRIVAL_RADIUS)),
                       math.ceil(length / (self.role.travel.limits.max_speed * airborne.FLIGHT_TIMEOUT / 2)))
            for i in range(1, hops+1):
                await self.jump_to(tuple(a + (b-a) * i / hops for a, b in zip(start, dest)), yaw)
            self.assertLess(math.dist(self.role.actor.body.position, dest), .01)
            return
        for i in range(1, steps + 1):
            self.now += length / steps / speed + .01
            xyz = [a + (b - a) * i / steps for a, b in zip(start, dest)]
            await raw.send(raw.movement(*xyz, yaw=yaw, speed=speed if i < steps else 0))
            await self.peer.sync()
        self.assertLess(math.dist(self.role.actor.body.position, dest), .01, (start, dest))
        self.assertEqual(self.server.counters['rejected_moves'], 0)

    async def movie(self, number):
        # CutsceneManager.start:159 / clean_up:620 echo the same client ID.
        info = {'cutscene_no': number, 'cutscene_id': new_id()}
        await ChapterCase.named(self, self.peer.raw, 'rpc_start_cutscene', **info, skill_id_interrupted=0)
        await ChapterCase.named(self, self.peer.raw, 'rpc_stop_cutscene', **info, skip=False, save=True)
        await self.peer.sync()

    async def swing(self, mob, target):
        # SkillHelper.report_to_server:283 and _sync_hit:687. Shaolin's second
        # swing has two damage cues. The server checks area, damage and credit.
        actor, combat = self.role.actor, self.role.combat
        # Walking to the next target can outlast a combo. Let the normal
        # combat tick retire it and wait out the resulting basic attack CD.
        if combat.combo and self.now >= combat.combo_until:
            await self.peer.wait_for(lambda: not combat.combo)
        self.now = max(self.now, combat.deadlines.get(self.basic, 0))
        xyz, yaw = list(actor.body.position), actor.body.yaw
        seq, skill = combat.last_tid + 1, combat.combo or self.basic
        others = [m for k, m in self.role.view.private_monsters.items()
                  if k[0] == mob.body.point.task_id and m is not mob
                  and m.guid in self.peer.scene_objects and m.body.died is None]
        if others:
            nearby = min(others, key=lambda m: math.dist(m.body.position, xyz)).body.position
            yaw = math.atan2(nearby[0] - xyz[0], nearby[2] - xyz[2])
        begin = [yaw, xyz, b'', 0, target, b'', 0, 1, skill, seq, [], b'', []]
        reply = await self.rpc('combat_skill_begin', begin, back='rpc_combat_skill_begin_succ')
        self.assertEqual(reply, [{'skill_tid': seq}])
        for cue in self.cues[skill]:
            if mob.body.died is not None:
                break
            victims = [[target]] + [[m.entity.wire_id] for m in others if m.body.died is None]
            await self.rpc('combat_hit', seq + 1, [skill, cue, xyz, yaw, victims, target],
                           {'client_hit_ts': 0, 'discard_entities_data': []})
        await self.rpc('rpc_combat_skill_end', [skill, combat.combo or 0, seq + 1])

    async def fight(self, mob):
        await self.walk(mob.body.position)
        await self.peer.wait_for(lambda: mob.guid in self.peer.scene_objects, desc=str(mob.template))
        _, target, fields = self.peer.scene_objects[mob.guid]
        boss = mob.template in (81022, 81023)
        if boss:
            self.assertEqual((fields['attr']['HP'], fields['attr']['HP_MAX']), (600000, 600000))
            self.assertEqual(self.props['base']['level'], 1)
        interval = self.tw.get('avatar_skill_base', self.basic)['cd']
        hits = 0
        while mob.body.died is None:
            self.assertLess(hits, 300, mob.template)
            self.assertFalse(self.role.combat.dead)
            if math.dist(mob.body.position, self.role.actor.body.position) > 2:
                await self.walk(mob.body.position)
            self.now += interval + .01
            # Time advances once per swing. Yield the TCP loop to the normal AI.
            await asyncio.sleep(0)
            await self.swing(mob, target)
            hits += 1
        self.assertIn(target, self.peer.deaths)
        if boss:
            self.assertLess(mob.body.died, mob.body.expires)
            self.boss_hits[mob.template] = hits

    @property
    def tasks(self):
        return self.props['tasks_data']

    async def battle(self, tid, row):
        await self.walk(row['special_monsters_pos'][0][0])
        for no, count in rules.quotas(row).items():
            def target(no=no):
                return next((m for k, m in self.role.view.private_monsters.items()
                             if k[0] == tid and m.template == no and m.body.died is None), None)
            while self.tasks[tid].get(rules.KILLS, {}).get(no, 0) < count:
                await self.peer.wait_for(target, desc=str(no))
                await self.fight(target())
        self.assertEqual(self.tasks[tid][rules.KILLS], rules.quotas(row))

    async def collect_quest(self, tid, row):
        await self.walk(row['collection_stuff_pos'])
        no, = row['need_collection_stuff_no']

        def nodes():
            return [eid for kind, eid, fields in self.peer.scene_objects.values()
                    if kind == b'CollectedEntity' and fields['No'] == no]

        await self.peer.wait_for(nodes, desc='4023 herb basket')
        eid, = nodes()
        bar = await self.rpc('collect_in_task', eid, back='rpc_start_show_collect_bar')
        self.assertEqual(bar, [str(no).encode(), eid])
        self.assertFalse(self.tasks[tid].get(rules.COLLECT))
        self.now += self.tw.get('collection_stuffs', no)['duration'] + .01
        await self.peer.wait_for(lambda: self.tasks[tid].get(rules.COLLECT))

    async def objective(self, tid, row, key):
        if key == rules.KILLS:
            return await self.battle(tid, row)
        if key == rules.COLLECT:
            return await self.collect_quest(tid, row)
        if key == rules.HAND_IN:
            # 4024 consumes the herb from 4023. 4056 takes the three beads from 4055.
            await self.walk(story_engine.npc_points(self.tw, row['receiver_space_id'], row['receiver_id'])[0])
            if row.get('need_stuffs_no'):
                # state_hand_in_item.py:97–128,167–168 sends an empty map for quick items.
                return await self.rpc('task_finish_hand_in_npc', tid.encode(), {})
            no, = row['normal_stuffs_no'][0][0]
            count, = row['normal_stuffs_num'][0][0]
            iid, = [i for i, s in item_entries(self.props[BAG]) if s['No'] == no]
            await self.rpc('task_finish_hand_in_npc', tid.encode(), {iid: {'No': no, 'count': count}})
            self.assertNotIn(iid, self.props[BAG])
            return
        if key == rules.GAMEPLAY:
            if row['no'] == 2819:
                # tasks[2819].task_play_finish and imp_tasks.finish_task_gameplay(tid, play).
                play, = row['task_play_finish']
                self.assertEqual(play, 22)
                return await self.rpc('finish_task_gameplay', tid.encode(), play)
            return await self.wear(tid, row)
        if key == rules.CUTSCENE:
            cue = await self.rpc('finish_task', tid.encode(), back='task_play_finish_animation')
            self.assertEqual(cue, [{'task_no': row['no']}])
        else:
            scene, pos = position_for_objective(self.tw, row, rules.DEBATE if key == rules.NORMAL_Q else key)
            if scene:
                await self.visit(scene, pos)
                await self.walk(pos)
        if key == rules.ENTERED:
            return  # Only a movement frame can trigger a trap.
        args = (1.0,) if key == rules.NORMAL_Q else ()
        if key == rules.DEBATE:
            choices = sorted(story_engine.valid_debate_branches(self.tw, row['ques_argue_no']))
            # Include 好心接济 before 2752. Exercise both 14839 branches.
            if row['no'] == 2815:
                self.assertIn((2816,), choices)
                branch = (2816,)
            else:
                branch = choices[-1] if row['no'] == 14839 and not self.custom else choices[0]
            args = (list(branch or [-1]), {}, [])
        name = next(name for name, field in rules.REQUESTS.items() if field == key)
        await self.rpc(name, tid.encode(), *args)

    async def finish(self, tid):
        no = self.tasks[tid]['No']
        row = self.tw.get('tasks', no)
        if no == 15259:
            await self.movie(15242)
        if row.get('seller_stuff_no'):
            await self.exchange(tid, row)
        dest = story_engine.transfer_target(self.tw, row) if row['task_type'] == 1 else None
        if dest and dest[0] != self.peer.raw.map_no:
            await self.rpc('try_transfer_to_task_inst', tid.encode())
            self.assertEqual(self.peer.raw.map_no, dest[0])
            await self.arrive()
            await self.rpc('loading_completed', {})
        automatic = (not row.get('finish_npc_no') and not row.get('receiver_id')
                     and (row.get('seller_stuff_no') or row.get('task_play_finish')))
        for key in rules.requirements(self.tw, row):
            if not (self.tasks.get(tid) or self.peer.retired[tid]).get(key):
                await self.objective(tid, row, key)
                current = self.tasks.get(tid) or self.peer.retired[tid]
                self.assertTrue(current.get(key), (no, key, self.server.gaps.counts))
        if automatic:
            await self.peer.wait_for(lambda: self.peer.has_rpc(
                'finish_task_back', lambda args: args[-1] == tid.encode()))
        else:
            await self.rpc('finish_task', tid.encode())
        if no == 15250:
            await self.movie(no)
        if self.role.pending:
            await self.arrive()
        self.assertEqual(self.peer.expect_rpc('finish_task_back'), [1, 0, {'task_no': no}, tid.encode()], no)
        self.assertEqual(self.props['tasks_finish_map'][no], 1)
        self.completed.append(no)
        if no == 15250:
            self.assertEqual(self.peer.raw.map_no, rules.school_landing(self.tw, self.school)[0])
            await self.rpc('loading_completed', {})
            await self.step_ashore()

    async def step_ashore(self):
        # Step off the arrival point to trigger the first school quest.
        await self.walk(position_for_objective(self.tw, self.tw.get('tasks', 4000), rules.DIALOG)[1])

    async def visit(self, scene, pos):
        if self.peer.raw.map_no == scene:
            return
        # Cross-map goals in the Shaolin route use public coach travel.
        station = min(coach.coaches(self.tw, scene), key=lambda c: math.dist(c['position'], pos))
        stand, _ = coach.coach_stand_point(station)
        await self.rpc('apply_enter_space', scene, b'', dict(position=list(stand),
                       call_from_client=True, not_has_map_change=True))
        self.assertEqual(self.peer.raw.map_no, scene)
        await self.arrive()
        await self.rpc('loading_completed', {})

    def active(self):
        tid = self.tasks[chapter.CURRENT][-1].decode()
        return tid, self.tasks[tid]['No']

    def experience(self):
        return self.props['base']['level'], self.props['base']['exp']

    async def equip(self, no):
        iid, = [k for k, item in item_entries(self.props[GEAR]) if item['No'] == no]
        self.assertEqual(await self.rpc('rpc_equip_stuff', iid, back='rpc_stuff_operation_back'), [3, 0, {}])
        self.assertEqual(self.props[WORN][iid]['No'], no)
        self.assertNotIn(iid, self.props[GEAR])

    async def opening(self):
        self.assertEqual(self.experience(), (1, 0))
        while self.active()[1] != 6002:
            tid, no = self.active()
            self.assertNotIn(no, self.completed)
            await self.finish(tid)
            if no == 50609:
                await self.equip(101272)
            if no == 4023:
                await self.restart()
            if no == 4070:
                self.assertEqual(self.experience(), (8, 3300))
        self.assertEqual(tuple(self.completed[:26]), rules.route(self.tw, 2))
        self.assertEqual((len(self.completed), self.completed[-2:]), (97, [4070, 6020]))
        self.assertEqual(self.completed[24:27], [15248, 15250, 4000])
        self.assertEqual(set(self.boss_hits), {81022, 81023})
        self.assertEqual(set(self.completed), set(self.props['tasks_finish_map']))
        self.assertEqual(self.experience(), (9, 3600))
        self.assertEqual(self.peer.raw.map_no, 7)

    async def exchange(self, tid, row):
        item, = row['seller_stuff_no']
        vendor = self.tw.get('goto_btn_config', row['go_to_button'])
        scene = vendor['space_id']
        pos, = story_engine.npc_points(self.tw, scene, vendor['npc_id'])
        await self.visit(scene, pos)
        await self.walk(pos)
        goods, = [g for g in self.tw.rows['npcshop_items'].values() if g['prop_equip_no'] == item]
        token, = [i for i, s in item_entries(self.props[NORMAL_BAG]) if s['No'] == goods['currency_type']]
        reply = await self.rpc('npcshop_buy', goods['goods_no'], 1, back='rpc_npcshop')
        self.assertEqual(reply[1], 0, reply)
        self.assertNotIn(token, self.props[NORMAL_BAG])
        current = self.tasks.get(tid) or self.peer.retired[tid]
        self.assertEqual(current['seller_stuff_num'][item], 1)
        # Keep the first purchase's automatic task acknowledgement in the inbox.
        await self.peer.call('npcshop_buy', goods['goods_no'], 1)
        await self.peer.sync()
        again = self.peer.expect_rpc('rpc_npcshop')
        self.assertNotEqual(again[1], 0)

    async def wear(self, tid, row):
        face, = row['task_play_finish_param']
        iid, = [i for i, item in item_entries(self.props[NORMAL_BAG])
                if self.tw.get('stuff_items', item['No']).get('face_id') == face]
        used = await self.rpc('rpc_use_stuff', iid, back='rpc_stuff_operation_back')
        self.assertEqual(used[:2], [1, 0], used)
        self.assertNotIn(iid, self.props[NORMAL_BAG])
        self.assertEqual(self.peer.expect_rpc('rpc_character_event')[0]['data'], face)
        resource = self.tw.get('character_face', face)['pic_id']
        slot = self.tw.get('character_face_resource', resource)['position']
        event, = await self.rpc('character_equip_face', slot, face, back='rpc_character_event')
        self.assertEqual((event['event'], event['error_code']), (9, 0))
        self.assertEqual(self.props['character']['equip_faces'][slot], face)
        current = self.tasks.get(tid) or self.peer.retired[tid]
        self.assertEqual(current[rules.GAMEPLAY], 1)

    async def mingge(self, preset, idx, *, custom=False):
        self.custom = custom
        guide, number = self.active()
        self.assertEqual(number, 6002)
        trap = self.tw.get('spaces.s7.trap', 16)
        self.assertEqual(trap['news_no'], self.tw.get('adventure', 8)['enter_trap_news_no'])
        self.assertEqual(trap['news_no'], 40001)
        await self.visit(7, trap['position'])
        self.peer.inbox.clear()
        speaker = self.tw.get('spaces.s7.npc', 198)
        await self.walk(speaker['position'])
        event, = self.peer.expect_rpc('adventure_do_event')
        self.assertEqual((event['event'], event['errcode'], event['data']['idx']), (1, 0, 8))
        self.assertTrue(event['data']['is_xingge_shuxing'])
        if custom:
            chosen, = await self.rpc('character_confirm_zidingyi', '遊歷江湖', preset,
                                     back='rpc_character_event')
        else:
            chosen, = await self.rpc('character_confirm_yushe', preset, back='rpc_character_event')
        self.assertEqual((chosen['event'], chosen['error_code']), (int(custom), 0))
        self.assertEqual(self.props['character']['targets'], [preset])
        if preset == 1:
            await self.restart()
            prompts = self.peer.take('adventure_do_event')
            await self.visit(7, speaker['position'])
            await self.walk(speaker['position'])
            prompts.extend(self.peer.take('adventure_do_event'))
            self.assertEqual([e['data']['idx'] for e, in prompts], [8])
        await self.rpc('adventure_finish', 8)
        events = [e for e, in self.peer.take('adventure_do_event')]
        self.assertEqual([(e['event'], e['data']['idx']) for e in events], [(2, 8), (1, idx)])
        self.assertEqual(self.peer.expect_rpc('finish_task_back'), [1, 0, {'task_no': 6002}, guide.encode()])
        self.assertEqual(self.props['tasks_finish_map'][6002], 1)
        self.completed.append(6002)
        ack, = await self.rpc('character_finish_new_progress', back='rpc_character_event')
        self.assertEqual(ack['error_code'], 0)
        self.assertEqual(self.experience(), (10, 4500))
        self.assertEqual(self.active()[1], self.tw.get('adventure', idx)['add_task_no'])
        if preset == 4:
            await self.restart()
        before = self.saved()
        await self.rpc('adventure_finish', 8)
        await self.rpc('character_finish_new_progress')
        self.assertEqual(self.saved(), before)
        chain = set(self.tw.get('adventure_tasks', idx)['task_nos'])
        while self.active()[1] != 2730:
            tid, no = self.active()
            self.assertIn(no, chain)
            self.assertNotIn(no, self.completed)
            await self.finish(tid)
            if no == 14797:
                await self.restart()
            if no == 14815:
                await self.restart()
        self.assertEqual(self.experience(), (11, 5500))
        if idx == 182:
            self.assertIn(14840 if custom else 14842, self.completed)
        self.assertEqual(self.props['character']['targets'], [])
        self.assertGreater(self.props['character']['target_finish_map'][preset], 0)
        self.assertEqual(self.props['adventure']['finally_finished'][idx], 1)
        self.assertEqual(self.peer.expect_rpc('rpc_character_event')[0]['data'], [preset])
        self.assertEqual(self.peer.expect_rpc('adventure_do_event')[0]['event'], 2)
        amounts = {}
        for number in chain.intersection(self.completed):
            row = self.tw.get('tasks', number)
            if reward := row.get('reward_table_no'):
                for attr, delta in self.tw.get('rewards', reward)['zhijie_zengjia_guding_xingge']:
                    amounts[attr] = amounts.get(attr, 0) + delta
        for attr, delta in amounts.items():
            self.assertEqual(self.props['character']['character_values'][attr], delta)
        pattern, value = self.tw.get('tasks', self.completed[-1])['like_value'][0]
        self.assertEqual(self.props['npc_favor_data']['favors'][pattern]['favor'], value)
        before = self.saved()
        await self.rpc('adventure_finish', idx)
        self.assertEqual(self.saved(), before)
