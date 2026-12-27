"""TW 63.1.1.79, server-only draft. Real TCP peers and disposable SQLite."""
import asyncio
from types import SimpleNamespace
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import chapter, chapter_rules as rules, cycled_tasks as cycles, day_play
from hjyy.services import p9_guanshan as gs, story_monsters, task_materials, tasks
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.tw_contracts import sync_event
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.integration import lv129_growth
from tests.unit.test_p9b_zongpai_cap129 import face_args


class CombatWire(Loopback):
    do_task = lv129_growth.Growth.do_task

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ('sync_by_id', 'rpc_sync'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        # Fix only the formula's random rolls. HP, defense, power and
        # positions come from the archived monster/skill/placement rows.
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5

    async def encounter(self, index, school, serial=10032):
        peer, player = await self.new_peer(index, school=school, level=89)
        mob = await self.world.spawn_monster(5, serial, reservation=True)
        await self.arrive(peer, player, 5, mob.body.position)
        await self.approach(peer, player, mob)
        return peer, player, mob

    async def cast(self, peer, player, no, target=b'', *, error=False):
        tid = player.combat.last_tid + 1
        body = player.actor.body
        data = [body.yaw, list(body.position), b'', 0, target, b'', 0, 1, no, tid, [], b'', []]
        ack = 'rpc_combat_skill_begin_error' if error else 'rpc_combat_skill_begin_succ'
        self.assertEqual(await self.rpc(peer, 'combat_skill_begin', data, back=ack),
                         [{}] if error else [{'skill_tid': tid}])
        return tid

    async def cue(self, peer, player, no, point, target=b''):
        body = player.actor.body
        rows = [[target]] if target else []
        await peer.call('combat_hit', player.combat.last_tid + 1,
                        [no, point, list(body.position), body.yaw, rows, target], {})

    async def packet(self, peer, no, point, victim):
        key = f'{no}_1_{point}'.encode()
        packet = await peer.wait_rpc('sync_by_id', lambda a: (
            a[1] == sync_event('BehitPacked') and a[2][0][0][1] == key))
        attack, records = packet[2][0]
        self.assertEqual(attack[:3], [no, key, peer.raw.entity.id])
        (hit, arbiter), = records
        self.assertEqual((hit[0], arbiter), (victim, [0, []]))
        return hit

    async def field(self, school, skill, number, buff, point):
        peer, player, mob = await self.encounter(0, school)
        await self.edit(player, lambda data: data['attr'].update(SCHOOL_RES=100))
        before = mob.body.attrs['HP_MAX']
        self.assertEqual(mob.body.attrs['HP'], before)
        await self.cast(peer, player, skill)
        key = ('combat', 'combat_hit', 'invalid_hit_point')
        gaps = self.server.gaps.counts[key]
        await self.cue(peer, player, skill, point, mob.entity.wire_id)
        await peer.wait_for(lambda: self.server.gaps.counts[key] > gaps, desc='reject direct hidden hit')
        self.assertEqual(mob.body.attrs['HP'], before)
        await peer.call('combat_magic_field', [b'', number, 1, b'', b'', b'', b'', b'', b'', b'',
                                                b'create_1', 0., list(player.actor.body.position), skill, b''])
        first = await self.packet(peer, skill, point, mob.entity.wire_id)
        self.assertEqual(mob.body.effects[buff].source_guid, player.actor.guid)
        self.assertNotIn(buff, player.combat.effects)
        self.assertGreater(first[4], 0)
        second = await self.packet(peer, skill, point, mob.entity.wire_id)
        self.assertGreater(second[4], 0)
        self.assertEqual(mob.body.attrs['HP'], before - first[4] - second[4])

    async def test_shaolin_field_hits_host_each_interval(self):
        await self.field(2, 217, 217001, 540200, 21702)

    async def test_yunmeng_hostile_point_overrides_friendly_cast(self):
        await self.field(3, 314, 314002, 540213, 31402)

    async def test_field_kills_full_health_wolf_once(self):
        peer, player, mob = await self.encounter(0, 2, 10006)
        await self.edit(player, lambda data: data['attr'].update(SCHOOL_RES=100))
        before = mob.body.attrs['HP_MAX']
        self.assertEqual(mob.body.attrs['HP'], before)
        await self.cast(peer, player, 217)
        await peer.call('combat_magic_field', [b'', 217001, 1, b'', b'', b'', b'', b'', b'', b'',
                                                b'create_1', 0., list(player.actor.body.position), 217, b''])
        hit = await self.packet(peer, 217, 21702, mob.entity.wire_id)
        self.assertGreaterEqual(hit[4], before)
        await peer.wait_rpc('rpc_sync', lambda a: a[0] == sync_event('Die'))
        self.assertEqual(mob.body.attrs['HP'], 0)
        self.assertFalse(mob.body.effects)
        self.assertIsNotNone(mob.body.died)

    async def test_canghai_double_strike_and_enemy_branch(self):
        peer, player, mob = await self.encounter(0, 6)
        target = mob.entity.wire_id
        await self.cast(peer, player, 606, target)
        await self.cue(peer, player, 606, 60603, target)
        self.assertGreater((await self.packet(peer, 606, 60603, target))[4], 0)
        await peer.call('rpc_combat_skill_end', [606, 0, player.combat.last_tid + 1])
        await self.cast(peer, player, 6203, target, error=True)
        for no in (6201, 6202):
            await self.cast(peer, player, no, target)
        await self.cast(peer, player, 6205, target, error=True)
        for no in (6203, 6208):
            await self.cast(peer, player, no, target)
        await self.cue(peer, player, 6208, 620801, target)
        self.assertGreater((await self.packet(peer, 6208, 620801, target))[4], 0)
        await self.cast(peer, player, 6206)

    async def test_canghai_friendly_branch_and_anxiang_failed_combo(self):
        peer, player = await self.new_peer(0, school=6)
        friend, ally = await self.new_peer(1, school=5)
        target = ally.actor.entity.wire_id
        await peer.wait_for(lambda: ally.actor.guid in player.view.members)
        await self.cast(peer, player, 6201, target, error=True)
        await peer.call('team_create', 5)
        await peer.wait_for(lambda: peer.raw.entity.id in self.world.teams.by_member)
        await peer.call('team_invite', target, self.config.server_id)
        await friend.drain(.2)
        await friend.call('team_deal_invite', peer.raw.entity.id, '0', {})
        await peer.wait_for(lambda: target in self.world.teams.by_member)
        await self.edit(ally, lambda s: s['attr'].update(HP=1))
        for no in (6201, 6202, 6205, 6209):
            await self.cast(peer, player, no, target)
        await self.cue(peer, player, 6209, 620901, target)
        hit = await self.packet(peer, 6209, 620901, target)
        self.assertTrue(hit[7] & 32)
        self.assertGreater(ally.actor.properties.snapshot_root('attr', View.OWNER)['HP'], 1)
        own = player.actor.entity.wire_id
        await self.cue(peer, player, 6209, 620903, own)
        self.assertTrue((await self.packet(peer, 6209, 620903, own))[7] & 32)
        await self.cast(peer, player, 6207)
        await self.cast(friend, ally, 5203, error=True)
        tid = await self.cast(friend, ally, 5201)
        await friend.call('rpc_combat_skill_end', [5201, 5203, tid + 1])
        await self.cast(friend, ally, 5203)
        await self.cue(friend, ally, 5203, 520301)
        await friend.wait_for(lambda: 5001 in ally.combat.effects)
        self.assertEqual(ally.combat.effects[5001].duration, 6)
        await self.cast(friend, ally, 5203, error=True)

    async def test_jialan_server_hold_tiers(self):
        hits = []
        for i, seconds in enumerate((1.1, 2.1)):
            peer, player, mob = await self.encounter(i, 8)
            target = mob.entity.wire_id
            await self.cast(peer, player, 811, target, error=True)
            await peer.call('xuli_skill_first_use', 811)
            await peer.wait_for(lambda: 'hold' in player.b1_skill_runtime)
            await asyncio.sleep(seconds)
            await self.cast(peer, player, 811, target)
            self.assertNotIn('hold', player.b1_skill_runtime)
            await self.cue(peer, player, 811, 81101, target)
            hits.append((await self.packet(peer, 811, 81101, target))[4])
        self.assertGreater(hits[0], 0)
        # formula_player node 464 scales the skill component before flat additions.
        self.assertAlmostEqual(hits[1] / hits[0], 2., delta=.05)

    def tutorial_bridge(self):
        # Before the parent merges story_monsters, supply just its type-5 hook.
        # All spawn, range, kill-credit and task completion paths are production.
        original = story_monsters._eligible

        def eligible(tw, actor, number, row, tid):
            return original(tw, actor, number, row, tid) or (
                row.get('task_type') == 5 and gs.tutorial_eligible(tw, actor, row))

        self.enterContext(patch.object(story_monsters, '_eligible', eligible))
        original_list = task_materials._list

        def materials(row, name, level=None):
            if name == 'normal_stuffs' and cycles.is_school_supply(self.tw, row):
                return cycles.supply_materials(self.tw, row, level)
            return original_list(row, name, level)

        self.enterContext(patch.object(task_materials, '_list', materials))

    def earn_supplies(self, state):
        # Accelerated days. Fixture only the first four rings, the requested
        # materials and the ordinary coin balance. No army item or contract grant.
        tw = self.tw
        school = state['base']['school']
        tid = str(cycles.SCHOOL_LOOPS[school])
        state[cycles.CYCLED].pop(tid, None)
        state['day_play']['refresh_time'] = 0
        state['base']['gold'] = 5_000_000
        for day in range(38, -1, -1):
            now = time.time() - day * 86400
            day_play.refresh(state, tw, now)
            entry = cycles.refresh_day(state, tw, now)
            entry.update(total_cnt=4, random_result=entry['random_list'][0])
            no = cycles.fetch_task(state, tw, tid, now)
            chapter.start_cycle(state, tid, no)
            row = tw.get('tasks', no)
            self.assertTrue(cycles.is_school_supply(tw, row))
            needed = cycles.supply_materials(tw, row, state['base']['level'])
            self.assertNotEqual(task_materials.check(state, tw, tid), 0)
            stacks = {}
            for number, amount in needed.items():
                self.world.normal_items.grant(state, number, amount)
                key = next(k for k, s in item_entries(state[NORMAL_BAG]) if s['No'] == number)
                stacks[key] = {'No': number, 'count': amount}
            self.assertEqual(task_materials.hand_in(state, tw, tid, stacks,
                                                   scene=row['receiver_space_id'], npc_no=row['receiver_id']), 0)
            self.assertEqual(task_materials.settle(state, tw, tid), 0)
            self.assertTrue(cycles.finish_task(state, tw, tid, no, now, bound=True))
            self.assertIsNone(cycles.finish_task(state, tw, tid, no, now, bound=True))
            chapter._remove_cycle(state, tid)

    async def school_roundtrip(self, index, school):
        peer, player = await self.new_peer(index, level=89, school=school)
        cfg = self.tw.get('second_school_base_config', 10)

        async def fetch(name):
            self.assertEqual(await self.rpc(peer, name, 10, back=f'rpc_{name}_back'), [0])

        async def cultivate(name, *args):
            reply, = await self.rpc(peer, name, 10, *args, back='rpc_second_school_enhance_back')
            self.assertEqual(reply['errcode'], 0)

        async def close_cast(no, tid):
            await peer.call('rpc_combat_skill_end', [no, 0, tid + 1])
            await self.keyword_call(peer, 'combat_skill_start_cd', skill_id=[no])
            await peer.wait_for(lambda: player.combat.pending_cd is None)

        async def damage(no, mob):
            tid = await self.cast(peer, player, no, mob.entity.wire_id)
            point = self.tw.get('hit_points', f'{no}_1_{no}01')['hit_point']
            await self.cue(peer, player, no, point, mob.entity.wire_id)
            hit = await self.packet(peer, no, point, mob.entity.wire_id)
            self.assertGreater(hit[4], 0)
            self.assertEqual(bool(hit[7] & 128), school == 3)
            await close_cast(no, tid)
            return hit[4]

        await fetch(gs.SOLO)
        for no in cfg['normal_task_list']:
            await self.do_task(peer, player, no, [tasks.ACCESS if no == 87425 else rules.DIALOG])
            if no == 87425:
                await cultivate(gs.UNLOCK, 1)
        # An active quest alone cannot grant 301799.
        fight = cfg['fight_task']
        tid = self.active(player, fight)
        self.assertEqual(self.item_count(player, cfg['long_need_item']), 0)
        self.assertFalse((await self.rpc(peer, 'finish_task', tid, back='finish_task_back'))[0])
        mob = player.view.private_monsters[(tid, 81055)]
        await self.approach(peer, player, mob)
        attack = next(r['default_skill'] for r in self.tw.rows['skill_panel'].values()
                      if r['school_id'] == school and r['skill_slot'] == 'attack')
        t = await self.cast(peer, player, attack, mob.entity.wire_id)
        await self.cue(peer, player, attack, attack * 100 + 1, mob.entity.wire_id)
        await peer.wait_for(lambda: mob.body.died is not None, desc='tutorial defeated')
        await close_cast(attack, t)
        await self.finish(peer, tid)
        self.assertEqual(self.item_count(player, cfg['long_need_item']), 1)
        await self.do_task(peer, player, 87209, [tasks.ACCESS])
        await self.edit(player, self.earn_supplies)
        self.assertEqual(self.item_count(player, cfg['jungong_item']), 78)
        donated, = await self.rpc(peer, gs.DONATE, 10, cfg['jungong_item'], 77,
                                  back='rpc_second_school_jungong_donate')
        self.assertEqual(donated['errcode'], 0)
        for _ in range(5):
            await cultivate(gs.ENHANCE)
        self.assertEqual(self.base(player)['gold'], 0)
        self.assertEqual(self.item_count(player, cfg['jungong_item']), 1)
        target = await self.world.spawn_monster(5, 10032, reservation=True)
        await self.arrive(peer, player, 5, target.body.position)
        await self.approach(peer, player, target)
        opener, cancel = gs.second_skills(self.tw, self.base(player))[-2:]
        await close_cast(opener, await self.cast(peer, player, opener))
        sub = await damage(2001001, target)
        await close_cast(cancel, await self.cast(peer, player, cancel))
        await self.arrive(peer, player, 46)
        await peer.wait_for(lambda: not player.combat.in_battle)
        await fetch(gs.JOIN)
        first = self.tw.get('tasks', 87008)['post_task'][school - 1]
        for no in (87008, first, first + 1, first + 2, first + 3, 87045):
            await self.do_task(peer, player, no, [rules.EVENT if first < no <= first + 3 else rules.DIALOG])
        await self.do_task(peer, player, 87046, [rules.DESTINATION, rules.CUTSCENE])
        body = self.base(player)['body_type']
        back = 'rpc_change_body_type_by_stuff_back'
        self.assertEqual((await self.rpc(peer, gs.CHANGE, *face_args(10, body), back=back))[0], 0)
        self.assertEqual(self.item_count(player, cfg['long_need_item']), 0)
        peer, player = await self.reconnect(peer, player, index)
        self.assertEqual((self.base(player)['school'], self.base(player)['old_school']), (10, school))
        await self.arrive(peer, player, 5, target.body.position)
        await self.approach(peer, player, target)
        formal = await damage(1001001, target)
        await self.cast(peer, player, 1001020, target.entity.wire_id, error=True)
        x, y, z = target.body.position
        distance = self.tw.get('skill', '1001019_1')['change_start2_param'][0][0]
        await self.move_to(player, (x, y, z - distance - 1))
        t = await self.cast(peer, player, 1001020, target.entity.wire_id)
        self.assertEqual(player.combat.cast.main, 1001019)
        await self.cue(peer, player, 1001020, 100102001, target.entity.wire_id)
        self.assertGreater((await self.packet(peer, 1001020, 100102001, target.entity.wire_id))[4], 0)
        await close_cast(1001019, t)
        await self.arrive(peer, player, 46)
        await peer.wait_for(lambda: not player.combat.in_battle)
        await fetch(gs.QUIT)
        await self.do_task(peer, player, cfg['quit_get_task'], [rules.DIALOG])
        changed = self.base(player)['school_change_info']['last_change_school_time']
        with patch.object(gs, 'time', SimpleNamespace(time=lambda: changed + cfg['change_cd'])):
            self.assertEqual((await self.rpc(peer, gs.CHANGE, *face_args(school, body), back=back))[0], 0)
        peer, player = await self.reconnect(peer, player, index)
        self.assertEqual((self.base(player)['school'], self.base(player)['old_school']), (school, 0))
        return sub, formal

    async def test_guanshan_two_schools_damage_tutorial_and_formal_return(self):
        self.tutorial_bridge()
        physical = await self.school_roundtrip(0, 1)
        magical = await self.school_roundtrip(1, 3)
        # Lv89 native 1/3 have different attacks. The formal school rows
        # 10_89_1/2 mirror one another (246.7..488.4 primary, 70.7..139.4
        # secondary). A wrong primary would deal just 8 against 72001.
        self.assertEqual(physical, (75, 62))
        self.assertEqual(magical, (35, 62))
