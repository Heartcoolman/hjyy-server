"""TW 63.1.1.79 server-only draft. One Shaolin character, disposable SQLite.

serve_lab.py --pure disables the Jinling skip, trial money and synthetic kill
rewards. auto_chapter issues the real quest instances, starting with 15229.
Only game time advances. TCP, SQLite, the AI and asyncio deadlines run normally.
"""
import asyncio
import json
import math
import time
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.app import Server
from hjyy.protocol.entity_id import new_id
from hjyy.services import chapter_rules as rules
from hjyy.services import (
    coach,
    cycled_tasks,
    day_play,
    equip_upgrade,
    equipment,
    fuyuan,
    life_skills,
    piaomiaolu,
    shop,
    signin,
    story_engine,
    welfare,
)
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
        super().__init__(raw)

    def _handle(self, method, msg):
        super()._handle(method, msg)
        if method == 11:
            name, args = self.inbox[-1]
            if name == 'client_sync' and args[0] == 900001:
                self.echo.set()

    async def sync(self):
        self.echo.clear()
        await self.raw.call('time_sync', time.time())
        await asyncio.wait_for(self.echo.wait(), 5)


class PureSolo(OfflineTest):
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
        for module in ('entities.player_avatar', 'services.runtime', 'services.visits',
                       'services.task_collection', 'services.visibility', 'services.chapter',
                       'entities.avatar_members.imp_movement', 'services.story_navigation'):
            self.enterContext(patch(f'hjyy.{module}.time', clock))
        self.completed = []
        self.boss_hits = {}
        self.gifts = 0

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
                body = self.tw.get('school_show', 2)['bodytype'][0]
                with patch.dict(CHARACTER, school=2, body_type=body):
                    self.pid = await raw.create('少林行者')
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
        self.basic = self.tw.get('skill_panel', (2, 0))['default_skill']
        self.cues = {n: [r['hit_point'] for r in self.tw.rows['hit_points'].values()
                         if r.get('skill_id') == n and r.get('damage_pct')] for n in (201, 202, 203)}

    async def stop(self):
        await self.stack.aclose()  # Closes the socket, listener, watch tasks and SQLite handle.
        self.assertIsNone(self.peer._read_error)
        self.assertFalse(self.server.gaps.counts)
        for name in ('unexpected_errors', 'rejected_sessions', 'rejected_moves'):
            self.assertEqual(self.server.counters[name], 0, name)

    def saved(self):
        # Compare full stored stacks, rolls, durability, skill levels and live task IDs.
        data = self.role.actor.properties.snapshot(View.STORE)
        roots = {WORN, GEAR, NORMAL_BAG, BAG, 'skills', 'tasks_data', 'tasks_finish_map', 'title'}
        roots.update(k for k in data if k.endswith('stuffs_data'))
        return ({k: data['base'].get(k, 0) for k in ('level', 'exp', *WALLET)},
                {k: data[k] for k in roots})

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

    async def walk(self, dest):
        start = self.role.actor.body.position
        length = math.dist(start, dest)
        steps = max(1, math.ceil(length / (self.role.travel.limits.burst * .95)))
        speed = self.tw.get('move_speed', 1)['run']
        yaw = math.atan2(dest[0] - start[0], dest[2] - start[2])
        raw = self.peer.raw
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
            no, = row['normal_stuffs_no'][0][0]
            count, = row['normal_stuffs_num'][0][0]
            iid, = [i for i, s in item_entries(self.props[BAG]) if s['No'] == no]
            await self.rpc('task_finish_hand_in_npc', tid.encode(), {iid: {'No': no, 'count': count}})
            self.assertNotIn(iid, self.props[BAG])
            return
        if key == rules.CUTSCENE:
            cue = await self.rpc('finish_task', tid.encode(), back='task_play_finish_animation')
            self.assertEqual(cue, [{'task_no': row['no']}])
        else:
            scene, pos = position_for_objective(self.tw, row, key)
            if scene:
                self.assertEqual(self.peer.raw.map_no, scene, (row['no'], key))
                await self.walk(pos)
        if key == rules.ENTERED:
            return  # Only a movement frame can trigger a trap.
        args = ()
        if key == rules.DEBATE:
            choices = sorted(story_engine.valid_debate_branches(self.tw, row['ques_argue_no']))
            args = (list(next((c for c in choices if c), [-1])), {}, [])
        name = next(name for name, field in rules.REQUESTS.items() if field == key)
        await self.rpc(name, tid.encode(), *args)

    async def finish(self, tid):
        no = self.tasks[tid]['No']
        row = self.tw.get('tasks', no)
        if no == 15259:
            await self.movie(15242)
        dest = story_engine.transfer_target(self.tw, row)
        if dest and dest[0] != self.peer.raw.map_no:
            await self.rpc('try_transfer_to_task_inst', tid.encode())
            self.assertEqual(self.peer.raw.map_no, dest[0])
            await self.arrive()
            await self.rpc('loading_completed', {})
        for key in rules.requirements(self.tw, row):
            if not self.tasks[tid].get(key):
                await self.objective(tid, row, key)
                self.assertTrue(self.tasks[tid].get(key), (no, key, self.server.gaps.counts))
        await self.rpc('finish_task', tid.encode())
        if no == 15250:
            await self.movie(no)
        if self.role.pending:
            await self.arrive()
        self.assertEqual(self.peer.expect_rpc('finish_task_back'), [1, 0, {'task_no': no}, tid.encode()])
        self.assertEqual(self.props['tasks_finish_map'][no], 1)
        self.completed.append(no)
        if no == 15250:
            self.assertEqual(self.peer.raw.map_no, rules.school_landing(self.tw, 2)[0])
            await self.rpc('loading_completed', {})
            # Step off the arrival point to trigger the first school quest.
            await self.walk(position_for_objective(self.tw, self.tw.get('tasks', 4000), rules.DIALOG)[1])

    async def story(self):
        while True:
            main = [tid for tid, item in self.tasks.items() if isinstance(item, dict)
                    and self.tw.get('tasks', item['No'])['task_type'] == 1]
            if not main:
                break
            tid, = main
            no = self.tasks[tid]['No']
            self.assertNotIn(no, self.completed)
            await self.finish(tid)
            if no == 50609:
                await self.equip(101272)
            if no == 4023:
                await self.restart()
        self.assertEqual(tuple(self.completed[:26]), rules.route(self.tw, 2))
        self.assertEqual(self.completed[24:27], [15248, 15250, 4000])
        self.assertEqual(set(self.boss_hits), {81022, 81023})
        self.assertEqual((len(self.completed), self.completed[-2:]), (97, [4070, 6020]))
        self.assertEqual(set(self.completed), set(self.props['tasks_finish_map']))
        self.assertEqual((self.props['base']['level'], self.props['base']['exp']), (9, 3600))
        self.assertEqual(self.peer.raw.map_no, 7)

    async def equip(self, no):
        iid, = [k for k, item in item_entries(self.props[GEAR]) if item['No'] == no]
        self.assertEqual(await self.rpc('rpc_equip_stuff', iid, back='rpc_stuff_operation_back'), [3, 0, {}])
        self.assertEqual(self.props[WORN][iid]['No'], no)
        self.assertNotIn(iid, self.props[GEAR])

    def worn(self):
        return {self.tw.get('equips', item['No'])['subtype']: item['No']
                for _, item in equipment.iter_items(self.props[WORN])}

    async def improve(self):
        # Keep the stronger prologue staff, cap and robe. Fill empty slots with school rewards.
        for no in (103272, 104272):
            await self.equip(no)
        for _, item in list(item_entries(self.props[GEAR])):
            if self.tw.get('equips', item['No'])['subtype'] not in self.worn():
                await self.equip(item['No'])
        self.assertEqual(set(self.worn()), set(range(1, 13)))
        for no in (3391049, 339010):
            key, = [k for k, v in item_entries(self.props[NORMAL_BAG]) if v['No'] == no]
            await self.rpc('rpc_use_stuff', key)
            tid = str(self.tw.get('stuff_items', no)['tittle_id'])
            self.assertEqual(self.peer.expect_rpc('title_do_event')[0]['data']['tid'], tid.encode())
            reply, = await self.rpc('title_equip_title', 0, tid, back='title_do_event')
            self.assertEqual(reply['errcode'], 0)
        for aid in (2010101, 2010103):
            self.assertTrue(self.props['achievement']['achievements'][str(aid)]['finish'])
            reply, = await self.rpc('achievement_get_reward', aid, back='achievement_do_event')
            self.assertEqual(reply['errcode'], 0)

        self.skills = [self.tw.get('skill_panel', (2, slot))['default_skill'] for slot in range(1, 5)]
        gold = self.props['base']['gold']
        result = await self.rpc('skill_quick_enhance', self.skills, back='rpc_skill_manager')
        self.assertEqual(result, [b'quick_enhance_all', 0, {'skills': dict.fromkeys(self.skills, 9)}])
        self.assertLess(self.props['base']['gold'], gold)

    async def harvest(self, serial, times=1):
        # Positive serials are interactPointStuff. Negative ones address interactSpStuffDetail.
        row, comp, action, cooldown = life_skills._point(self.tw, 5, serial)
        await self.walk(row['position'])

        def find():
            return next((eid for kind, eid, f in self.peer.scene_objects.values()
                         if kind == b'InteractComEntity' and f.get('com_serial_id') == abs(serial)), None)

        await self.peer.wait_for(find, desc=f'Jiangnan node {serial}')
        wire = find()
        for index in range(times):
            if index:
                self.now = math.ceil(self.now + cooldown)
            start = await self.rpc('rpc_interactcom_collect', wire, '-1', back='rpc_interactcom_collect_back')
            self.assertEqual(start, [0])
            self.now += action['duration'] + .01
            end = await self.rpc('rpc_ahead_finish_collect', wire, back='rpc_interactcom_finish_collect_back')
            self.assertEqual(end, [0])
        no, amount = comp['stuff_no']
        self.assertGreaterEqual(self.count(no, 'identity_stuffs_data'), amount * times)

    def count(self, no, bag=NORMAL_BAG):
        return sum(v['wc'] for _, v in item_entries(self.props[bag]) if v['No'] == no)

    async def field(self):
        spawn = self.tw.get('spaces.s5.reservation', 11)
        station = min(coach.coaches(self.tw, 5), key=lambda r: math.dist(r['position'], spawn['position']))
        dest, _ = coach.coach_stand_point(station)
        await self.rpc('apply_enter_space', 5, b'', {'position': list(dest), 'call_from_client': True,
                                                         'not_has_map_change': True})
        self.assertEqual(self.peer.raw.map_no, 5)
        await self.arrive()
        await self.rpc('loading_completed', {})
        await self.walk(spawn['position'])
        template, = spawn['monsters_No']
        await self.peer.wait_for(lambda: len(self.peer.group(template)) == spawn['monster_num'][0])
        mob = next(m for m in self.server.world.monsters.values()
                   if m.guid in self.peer.scene_objects and m.template == template)
        self.assertTrue(self.peer.scene_objects[mob.guid][2]['base']['from_reservation'])
        self.assertNotIn('related_drop_num', self.tw.get('monsters', template))
        before = self.saved()[0]
        await self.fight(mob)
        self.assertEqual(self.saved()[0], before)
        self.now += spawn['refresh_time'] + 1
        await self.peer.wait_for(lambda: mob.guid not in self.peer.scene_objects
                                 and len(self.peer.group(template)) == spawn['monster_num'][0],
                                 desc='public respawn')

        for kind, skill in ((0, 1), (0, 2), (0, 3), (1, 3)):
            result = await self.rpc('interact_com_learn_skill', kind, skill, 1,
                                    back='interact_com_learn_skill_back')
            self.assertEqual(result[0], 0)
        await self.harvest(-1725)
        await self.harvest(100191, times=self.tw.get('com_collect_skill', '1_1')['exp'])
        self.assertEqual(self.props['interactcom_skill']['collect_skill'][1][0], 2)
        self.assertEqual(self.saved()[0]['exp'], before['exp'])
        for serial in (100224, 100225, 100226):
            await self.harvest(serial)
        # ScenePhotoService.upload_secne_photo:82. Local reference, no file upload.
        view = self.tw.get('tianjige_scenery', 20)
        await self.walk(view['target_position'])
        result = await self.rpc('tianjige_scenery_collect', view['id'], view['name'], 0, 0,
                                back='rpc_tianjimilu_info_back')
        self.assertEqual(result[1], 0)
        self.assertIn(view['id'], self.props['tianjimilu']['scenery'])

    async def workshop(self):
        self.assertEqual((await self.rpc('npcshop_buy', 197, 1, back='rpc_npcshop'))[1], 0)
        self.assertEqual(self.count(self.tw.get('npcshop_items', 197)['prop_equip_no']), 1)
        price = self.tw.get('chamber_items', 307001)['price']
        result = await self.rpc('chamber_buy', 307001, 1, price, back='chamber_event')
        self.assertEqual(result[1], 0)

        # 3011 破旧的药锄. Real ingredients, no starter furnace or recipe scroll supplied.
        recipe = self.tw.get('com_formula', 3011)
        def held(n):
            return self.count(n) + self.count(n, 'identity_stuffs_data')

        missing = [n for n, qty in zip(recipe['stuff_id_list'], recipe['stuff_num_list'], strict=True)
                   if held(n) < qty]
        self.assertEqual(missing, [341001])
        scroll = self.tw.get('recipe_to_stuff_no', 3011)['stuff_no']
        furnace = self.tw.get('life_skills_use_to_stuff', self.tw.get('life_skills_create_to_use', 5)['use_no'])
        self.assertEqual((held(scroll), held(furnace['stuff_no'])), (0, 0))
        self.assertNotIn(3011, self.props['interactcom_skill'].get('compose_formula_id_lst', ()))
        before = self.saved()
        reply = await self.rpc('rpc_formula_synthetic', 5, 3011, '-1', back='rpc_stuff_operation_back')
        self.assertEqual(reply, [13, shop.FORBIDDEN, {}])
        self.assertEqual(self.saved(), before)
        self.missing = [scroll, furnace['stuff_no'], *missing]

    async def day(self, index):
        boundary = MONDAY + timedelta(days=index)
        if index:
            self.assertLess(self.now, boundary.timestamp() - 1)
            self.now = boundary.timestamp() - 1
            self.assertEqual(day_play.game_day(self.tw, self.now), boundary.date() - timedelta(days=1))
            reply, = await self.rpc('signin_signin', back='signin_do_event')
            self.assertEqual(reply['errcode'], signin.HAS_SIGNIN)
            self.now += 1
        self.assertEqual(day_play.game_day(self.tw, self.now), boundary.date())
        reply, = await self.rpc('signin_signin', back='signin_do_event')
        self.assertEqual(reply['errcode'], 0)
        if index + 1 in {r['day_num'] for r in self.tw.rows['signin_week'].values()}:
            reply, = await self.rpc('signin_week_reward', back='signin_do_event')
            self.assertEqual(reply['errcode'], 0)

        # OnlineGift uses minutes since midnight/login, independently of the 05:00 reset.
        for no, row in sorted(self.tw.rows['online_gifts'].items()):
            self.now = max(self.now, boundary.timestamp() + row['online_time'] * 60)
            reply = await self.rpc('online_gift_fetch', no, back='rpc_online_gift')
            self.assertEqual(reply[1], 0, (index, no))
            self.gifts += 1
        loop = cycled_tasks.SCHOOL_LOOPS[2]
        pick = self.props['cycled_tasks_data'][str(loop)]['random_list'][0]
        start = await self.rpc('start_to_play_cycled_task', loop, pick, back='start_to_play_back')
        self.assertEqual(start, [False, cycled_tasks.OPEN_LEVEL])
        self.assertNotIn(str(loop), self.tasks)
        self.assertEqual(day_play.liveness(self.props), 0)
        claim = await self.rpc('rpc_dayplay_receive_reward', 1, back='rpc_dayplay_receive_reward_back')
        self.assertEqual(claim, [day_play.NOT_REWARD, 1])

    async def open_money_bags(self):
        for no in (501005, 502006, 502002):
            self.assertGreater(self.count(no), 0)
            for key, item in list(item_entries(self.props[NORMAL_BAG])):
                if item['No'] == no:
                    reply = await self.rpc('rpc_use_stuff_multi', key, item['wc'], back='rpc_stuff_operation_back')
                    self.assertEqual(reply, [1, 0, {'No': no}])
            self.assertEqual(self.count(no), 0)

    async def limits(self):
        base = self.props['base']
        self.assertEqual((base['level'], base['exp'], base['potential_point'][0]), (9, 3600, 0))
        self.assertFalse(self.tasks)
        self.assertEqual(self.tw.get('tasks', 6020)['post_task'], (6002, 2730))
        # story_engine drops the side leaf 6002 before applying 2730's level gate.
        self.assertNotIn(6002, self.props['tasks_finish_map'])
        needed = self.tw.get('tasks', 2730)['open_level']
        self.assertEqual(self.tw.level_start(needed) - base['exp'], 1900)
        potential_level = next(n for n in range(1, 21)
                               if self.tw.get('avatar_attrs', f'2_{n}_0').get('ATTR_POINT'))
        self.assertEqual(potential_level, 20)
        self.assertGreater(self.count(302003), 0)
        self.assertGreater(self.count(304001), 0)
        weapon = next(k for k, v in equipment.iter_items(self.props[WORN]) if v['No'] == 101272)
        before = self.saved()
        for rpc, args in (('rpc_enhance_equip', (weapon, 302003, 1)),
                          ('rpc_refine_equip', (weapon, 1, -1, [], 0))):
            reply = await self.rpc(rpc, *args, back=rpc + '_back')
            self.assertEqual(reply[:2], [equip_upgrade.FAILED, equip_upgrade.LEVEL])
        first_gift = min(self.tw.rows['level_gift_conf'].values(), key=lambda r: r['lv'])
        reply = await self.rpc('get_level_gift_bag', first_gift['id'], back='rpc_get_level_gift')
        self.assertEqual(reply[0], welfare.ERROR_LEVEL_GIFT_LEVEL_NOT_ENOUGH)
        self.assertEqual(self.saved(), before)
        loop = self.tw.get('loop_task', cycled_tasks.SCHOOL_LOOPS[2])
        levels = {'2730': needed, 'potential': potential_level, 'school': self.tw.get('play_index', loop['loop_task_relate_gameplay'])['open_level'],
                  'gift': first_gift['lv'], 'divination': fuyuan.level_required(self.tw),
                  'piaomiaolu': piaomiaolu.load_rules(self.tw).open_level,
                  'jifeng': self.tw.get('play_index', 274)['open_level'],
                  'armory': self.tw.get('bingqiku', 1)['open_level']}
        for rule in (2, 4, 6, 12, 125, 146):
            row = self.tw.get('gameplay_opening_rule', rule)
            levels[row['open_description']] = row['level']
        self.assertTrue(all(n > base['level'] for n in levels.values()))
        return levels

    async def test_no_automatic_offers(self):
        self.config = replace(self.config, auto_chapter=False)
        await self.boot(create=True)
        self.assertFalse(self.tasks)
        self.assertFalse(self.props['tasks_finish_map'])
        await self.stop()

    async def test_journey(self):
        await self.boot(create=True)
        base = self.props['base']
        self.assertEqual((self.peer.raw.map_no, base['school'], base['level'], base['exp']), (74, 2, 1, 0))
        self.assertFalse(self.props['tasks_finish_map'])
        self.assertFalse(getattr(self.server.world, 'banquet_trial', None))
        initial_score = self.props['attr']['XIUWEI']
        self.assertEqual([base.get(k, 0) for k in WALLET], [0, 0, 0, 0])
        await self.story()
        await self.improve()
        await self.field()
        await self.workshop()
        for index in range(7):
            await self.day(index)
            if index == 2:
                await self.restart()
        self.assertEqual(self.props['signin']['week_has_reward'], 3)
        self.assertEqual(self.gifts, 35)
        self.assertEqual(len(self.props['signin']['signin_tag']), 7)
        await self.open_money_bags()
        levels = await self.limits()
        totals = self.saved()[0]
        # 93,958 story + 10,000 achievements + 980,000 bags, less 3,016 skill costs,
        # 4,000 life skills and 11,000 for the NPC purchase and copper ingot.
        self.assertEqual([totals[k] for k in WALLET], [1065942, 7000, 0, 0])
        skills = {n: self.props['skills'][n]['_level'] for n in self.skills}
        self.assertEqual(skills, dict.fromkeys(self.skills, 9))
        self.assertGreater(self.props['attr']['XIUWEI'], initial_score)
        await self.stop()
        # Real equipment rolls and hit counts vary. Keep the actual score in the run output.
        report = {
            'status': 'server-only draft', 'days': len(self.props['signin']['signin_tag']),
            'online_gifts': self.gifts, 'weekly_rewards': self.props['signin']['week_has_reward'],
            **totals, 'xiuwei': self.props['attr']['XIUWEI'], 'equipped': self.worn(),
            'skills': {self.basic: self.props['skills'][self.basic]['_level'], **skills},
            'main': self.completed, 'boss_casts': self.boss_hits,
            'titles': sorted(self.props['title']['title']), 'scenery': list(self.props['tianjimilu']['scenery']),
            'collected': {n: self.count(n, 'identity_stuffs_data') for n in (904001, 905001, 906001)},
            'craft_3011_missing': self.missing, 'liveness': day_play.liveness(self.props),
            'exp_to_2730': self.tw.level_start(levels['2730']) - totals['exp'], 'required_levels': levels,
        }
        print(json.dumps(report, ensure_ascii=False))
